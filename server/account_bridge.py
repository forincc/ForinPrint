import asyncio
import base64
import hashlib
import hmac
import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

try:
    import websockets
except ImportError:
    websockets = None

from .config import (
    LAN_DISCOVERY_PORT,
    UPLOAD_DIR,
    get_lan_ips,
    load_config,
    save_config,
)
from .job_manager import JobManager
from .printer_engine import (
    ALL_SUPPORTED_EXTS,
    classify_media_type,
    generate_preview_png,
    get_file_info_and_preview,
    list_printers,
)


def account_username_hash(username: str) -> str:
    return hashlib.sha256(username.strip().lower().encode("utf-8")).hexdigest()


def hash_local_password(username: str, password: str) -> str:
    salt = hashlib.sha256(f"forinprint:{username.strip().lower()}".encode("utf-8")).digest()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return dk.hex()


def verify_local_password(username: str, password: str, stored_hash: str) -> bool:
    if not stored_hash:
        return False
    expected = hash_local_password(username, password)
    return hmac.compare_digest(expected, stored_hash)


def make_client_session_token(username: str, secret_key: str) -> str:
    return hmac.new(
        secret_key.encode("utf-8"),
        f"forinprint-client:{username.strip().lower()}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _cloud_http_json(
    cloud_url: str,
    path: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    token: str = "",
    timeout: int = 15,
) -> Dict[str, Any]:
    base = cloud_url.strip().rstrip("/")
    url = f"{base}{path}"
    headers = {"Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(body).get("detail", body)
        except Exception:
            detail = body or f"HTTP {exc.code}"
        raise RuntimeError(str(detail))
    except Exception as exc:
        raise RuntimeError(f"无法连接云中继服务器 ({base}): {exc}")


def _cloud_download_transfer(cloud_url: str, transfer_id: str, token: str) -> bytes:
    base = cloud_url.strip().rstrip("/")
    url = f"{base}/api/transfers/{urllib.parse.quote(transfer_id)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}, method="GET")
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def cloud_register(cloud_url: str, username: str, password: str) -> Dict[str, Any]:
    return _cloud_http_json(
        cloud_url,
        "/api/auth/register",
        method="POST",
        payload={"username": username.strip(), "password": password},
    )


def cloud_login(cloud_url: str, username: str, password: str) -> Dict[str, Any]:
    return _cloud_http_json(
        cloud_url,
        "/api/auth/login",
        method="POST",
        payload={"username": username.strip(), "password": password},
    )


def _http_to_ws(url: str) -> str:
    clean = url.strip().rstrip("/")
    if clean.startswith("https://"):
        return "wss://" + clean[len("https://") :]
    if clean.startswith("http://"):
        return "ws://" + clean[len("http://") :]
    return "ws://" + clean


class AccountBridge:
    """
    统一管理：
    1. 局域网 UDP 自动发现（同 Wi-Fi 下通过账号自动发现 Windows 打印机，免扫码免记网址）
    2. 云中继 WebSocket 反向隧道（外网 4G/5G 场景下按账号远程打印）
    """

    def __init__(self, job_manager: JobManager) -> None:
        self._job_manager = job_manager
        self._stop_event = threading.Event()
        self._lan_thread: Optional[threading.Thread] = None
        self._cloud_thread: Optional[threading.Thread] = None
        self._reconnect_trigger = threading.Event()

        self._status_lock = threading.Lock()
        self._cloud_connected = False
        self._cloud_last_error = ""
        self._lan_active = False

    def start(self) -> None:
        self._stop_event.clear()
        if not self._lan_thread or not self._lan_thread.is_alive():
            self._lan_thread = threading.Thread(
                target=self._run_lan_discovery, name="ForinPrintLanDiscovery", daemon=True
            )
            self._lan_thread.start()

        if not self._cloud_thread or not self._cloud_thread.is_alive():
            self._cloud_thread = threading.Thread(
                target=self._run_cloud_loop, name="ForinPrintCloudRelay", daemon=True
            )
            self._cloud_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._reconnect_trigger.set()

    def trigger_reconnect(self) -> None:
        """账号或云地址变更时立即触发重连"""
        self._reconnect_trigger.set()

    def get_status(self) -> Dict[str, Any]:
        cfg = load_config()
        with self._status_lock:
            return {
                "bound": bool((cfg.get("account_username") or "").strip()),
                "username": cfg.get("account_username", ""),
                "device_id": cfg.get("device_id", ""),
                "device_name": cfg.get("device_name", ""),
                "cloud_server_url": cfg.get("cloud_server_url", ""),
                "cloud_connected": self._cloud_connected,
                "cloud_error": self._cloud_last_error,
                "lan_discovery_enabled": bool(cfg.get("lan_discovery_enabled", True)),
                "lan_discovery_active": self._lan_active,
                "mode": (
                    "cloud+lan"
                    if (cfg.get("cloud_server_url") and cfg.get("account_token"))
                    else ("lan_only" if cfg.get("account_username") else "unbound")
                ),
            }

    # ==================== 1. 局域网自动发现 ====================

    def _run_lan_discovery(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except OSError:
                pass
            sock.bind(("", LAN_DISCOVERY_PORT))
            sock.settimeout(1.0)
            with self._status_lock:
                self._lan_active = True
        except OSError:
            with self._status_lock:
                self._lan_active = False
            sock.close()
            return

        try:
            while not self._stop_event.is_set():
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break

                cfg = load_config()
                if not cfg.get("lan_discovery_enabled", True):
                    continue

                try:
                    msg = json.loads(data.decode("utf-8", errors="ignore"))
                except Exception:
                    continue

                if not isinstance(msg, dict) or msg.get("type") != "forinprint_discover":
                    continue

                bound_user = (cfg.get("account_username") or "").strip()
                req_hash = (msg.get("account_hash") or "").strip().lower()

                # 如果客户端指定了账号哈希，则仅响应同一账号的主机（防止发现别人电脑）
                if req_hash:
                    if not bound_user:
                        continue
                    if account_username_hash(bound_user) != req_hash:
                        continue

                ips = get_lan_ips()
                port = int(cfg.get("port", 8899))
                printers = list_printers()
                reply = {
                    "type": "forinprint_offer",
                    "app": "ForinPrint",
                    "device_id": cfg.get("device_id", ""),
                    "device_name": cfg.get("device_name", "ForinPrint-PC"),
                    "account_username": bound_user,
                    "account_bound": bool(bound_user),
                    "port": port,
                    "lan_urls": [f"http://{ip}:{port}" for ip in ips],
                    "printers": [
                        {
                            "name": p["name"],
                            "status_text": p["status_text"],
                            "is_ready": p["is_ready"],
                            "is_default": p["is_default"],
                        }
                        for p in printers
                    ],
                    "default_printer": cfg.get("default_printer")
                    or next((p["name"] for p in printers if p["is_default"]), printers[0]["name"] if printers else ""),
                    "nonce": msg.get("nonce", ""),
                }
                try:
                    sock.sendto(json.dumps(reply, ensure_ascii=False).encode("utf-8"), addr)
                except OSError:
                    pass
        finally:
            with self._status_lock:
                self._lan_active = False
            sock.close()

    # ==================== 2. 云中继 WebSocket 隧道 ====================

    def _run_cloud_loop(self) -> None:
        while not self._stop_event.is_set():
            self._reconnect_trigger.clear()
            cfg = load_config()
            cloud_url = (cfg.get("cloud_server_url") or "").strip()
            token = (cfg.get("account_token") or "").strip()

            if not cloud_url or not token:
                with self._status_lock:
                    self._cloud_connected = False
                    self._cloud_last_error = ""
                self._reconnect_trigger.wait(timeout=3.0)
                continue

            if websockets is None:
                with self._status_lock:
                    self._cloud_connected = False
                    self._cloud_last_error = "缺少 websockets 依赖，无法连接云中继"
                self._reconnect_trigger.wait(timeout=10.0)
                continue

            try:
                asyncio.run(self._cloud_session(cloud_url, token))
            except Exception as exc:
                with self._status_lock:
                    self._cloud_connected = False
                    self._cloud_last_error = str(exc)

            if not self._stop_event.is_set():
                self._reconnect_trigger.wait(timeout=5.0)

    def _build_device_presence(self) -> Dict[str, Any]:
        cfg = load_config()
        ips = get_lan_ips()
        port = int(cfg.get("port", 8899))
        printers = list_printers()
        default_printer = cfg.get("default_printer") or next(
            (p["name"] for p in printers if p["is_default"]),
            printers[0]["name"] if printers else "",
        )
        return {
            "device_id": cfg.get("device_id", ""),
            "device_name": cfg.get("device_name", "ForinPrint-PC"),
            "port": port,
            "lan_urls": [f"http://{ip}:{port}" for ip in ips],
            "printers": printers,
            "default_printer": default_printer,
        }

    async def _cloud_session(self, cloud_url: str, token: str) -> None:
        cfg = load_config()
        ws_base = _http_to_ws(cloud_url)
        device_id = cfg.get("device_id", "")
        qs = urllib.parse.urlencode({"token": token, "device_id": device_id})
        ws_url = f"{ws_base}/ws/agent?{qs}"

        async with websockets.connect(
            ws_url,
            ping_interval=20,
            ping_timeout=20,
            max_size=25 * 1024 * 1024,
        ) as ws:
            with self._status_lock:
                self._cloud_connected = True
                self._cloud_last_error = ""

            # 注册主机信息与打印机列表
            await ws.send(json.dumps({"type": "presence", **self._build_device_presence()}, ensure_ascii=False))

            last_heartbeat = time.monotonic()
            while not self._stop_event.is_set() and not self._reconnect_trigger.is_set():
                if time.monotonic() - last_heartbeat >= 20.0:
                    await ws.send(
                        json.dumps({"type": "presence", **self._build_device_presence()}, ensure_ascii=False)
                    )
                    last_heartbeat = time.monotonic()

                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1.5)
                except asyncio.TimeoutError:
                    continue

                try:
                    msg = json.loads(raw)
                except Exception:
                    continue

                if msg.get("type") == "rpc":
                    req_id = msg.get("req_id", "")
                    action = msg.get("action", "")
                    params = msg.get("params") or {}
                    response = await asyncio.to_thread(
                        self._handle_rpc, action, params, cloud_url, token
                    )
                    await ws.send(
                        json.dumps(
                            {"type": "rpc_response", "req_id": req_id, **response},
                            ensure_ascii=False,
                        )
                    )

        with self._status_lock:
            self._cloud_connected = False

    def _pick_printer(self, requested: str, cfg: Dict[str, Any]) -> str:
        printers = list_printers()
        names = [p["name"] for p in printers]
        if not names:
            raise RuntimeError("Windows 主机未检测到任何可用打印机")
        if requested and requested in names:
            return requested
        if cfg.get("default_printer") and cfg["default_printer"] in names:
            return cfg["default_printer"]
        for p in printers:
            if p["is_default"]:
                return p["name"]
        return names[0]

    def _handle_rpc(
        self,
        action: str,
        params: Dict[str, Any],
        cloud_url: str,
        token: str,
    ) -> Dict[str, Any]:
        try:
            cfg = load_config()
            if action == "printers":
                printers = list_printers()
                return {
                    "ok": True,
                    "data": {
                        "printers": printers,
                        "default_printer": cfg.get("default_printer")
                        or next(
                            (p["name"] for p in printers if p["is_default"]),
                            printers[0]["name"] if printers else "",
                        ),
                    },
                }

            if action == "jobs":
                limit = int(params.get("limit", 40))
                return {"ok": True, "data": {"jobs": self._job_manager.list_jobs(limit=limit)}}

            if action == "recent_documents":
                limit = int(params.get("limit", 20))
                return {
                    "ok": True,
                    "data": {"documents": self._job_manager.list_recent_documents(limit=limit)},
                }

            if action == "reprint":
                job = self._job_manager.reprint_job(
                    params["job_id"], printer_override=params.get("printer")
                )
                return {"ok": True, "data": {"ok": True, "job": job}}

            if action == "delete_job":
                ok = self._job_manager.delete_job(params["job_id"])
                if not ok:
                    return {"ok": False, "status": 404, "detail": "任务不存在"}
                return {"ok": True, "data": {"ok": True}}

            if action == "clear_jobs":
                removed = self._job_manager.clear_history()
                return {"ok": True, "data": {"ok": True, "removed": removed}}

            if action == "upload_from_transfer":
                transfer_id = params["transfer_id"]
                orig_name = Path(params.get("filename") or "document.pdf").name
                ext = Path(orig_name).suffix.lower()
                if ext not in ALL_SUPPORTED_EXTS:
                    return {"ok": False, "status": 400, "detail": f"不支持的文件格式 ({ext})"}
                content = _cloud_download_transfer(cloud_url, transfer_id, token)
                file_id = uuid.uuid4().hex[:14]
                saved_name = f"{file_id}{ext}"
                saved_path = UPLOAD_DIR / saved_name
                saved_path.write_bytes(content)
                info = get_file_info_and_preview(saved_path)
                return {
                    "ok": True,
                    "data": {
                        "file_id": file_id,
                        "saved_name": saved_name,
                        "filename": orig_name,
                        "size": len(content),
                        **info,
                    },
                }

            if action == "preview":
                safe = Path(params["saved_name"]).name
                target = UPLOAD_DIR / safe
                if not target.exists():
                    return {"ok": False, "status": 404, "detail": "文件不存在"}
                page = int(params.get("page", 0))
                png_bytes = generate_preview_png(target, page_index=page)
                return {
                    "ok": True,
                    "data": {
                        "png_b64": base64.b64encode(png_bytes).decode("ascii"),
                    },
                }

            if action == "print_file":
                target_printer = self._pick_printer(params.get("printer", ""), cfg)
                saved_name = params.get("saved_name", "")
                orig_name = params.get("filename", "")
                transfer_id = params.get("transfer_id", "")

                if transfer_id:
                    orig_name = Path(orig_name or "document.pdf").name
                    ext = Path(orig_name).suffix.lower()
                    if ext not in ALL_SUPPORTED_EXTS:
                        return {"ok": False, "status": 400, "detail": f"不支持的文件格式 ({ext})"}
                    content = _cloud_download_transfer(cloud_url, transfer_id, token)
                    fid = uuid.uuid4().hex[:14]
                    saved_path = UPLOAD_DIR / f"{fid}{ext}"
                    saved_path.write_bytes(content)
                elif saved_name:
                    safe = Path(saved_name).name
                    saved_path = UPLOAD_DIR / safe
                    if not saved_path.exists():
                        return {"ok": False, "status": 404, "detail": "找不到已上传的文件，请重新选择"}
                    orig_name = orig_name or safe
                else:
                    return {"ok": False, "status": 400, "detail": "请提供要打印的文件"}

                job = self._job_manager.submit_file_job(
                    file_path=saved_path,
                    original_name=orig_name,
                    printer_name=target_printer,
                    media_type=params.get("media_type") or classify_media_type(saved_path),
                    copies=int(params.get("copies", 1)),
                    page_range=params.get("page_range", ""),
                    orientation=params.get("orientation", "auto"),
                    fit_mode=params.get("fit_mode", "fit"),
                    grayscale=bool(params.get("grayscale", True)),
                    dpi=int(params.get("dpi", cfg.get("default_dpi", 300))),
                    margin_top=params.get("margin_top"),
                    margin_bottom=params.get("margin_bottom"),
                    margin_left=params.get("margin_left"),
                    margin_right=params.get("margin_right"),
                    source=params.get("source", "mobile_cloud"),
                )
                return {"ok": True, "data": {"ok": True, "job": job}}

            return {"ok": False, "status": 400, "detail": f"未知 RPC 操作: {action}"}
        except Exception as exc:
            return {"ok": False, "status": 400, "detail": str(exc)}
