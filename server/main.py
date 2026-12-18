import asyncio
import hashlib
import hmac
import io
import ipaddress
import os
import platform
import re
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import qrcode
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import (
    APP_NAME,
    DATA_DIR,
    LOG_FILE,
    UPLOAD_DIR,
    WEB_DIR,
    clamp_margin_mm,
    ensure_dirs,
    get_active_port,
    get_lan_ips,
    load_config,
    save_config,
)
from .folder_watcher import FolderWatcher
from .job_manager import JobManager
from .printer_engine import (
    ALL_SUPPORTED_EXTS,
    encode_preview_pil,
    generate_preview_image,
    get_file_info_and_preview,
    has_office_converter,
    list_printers,
    prewarm_preview_pages,
    render_text_page,
    resolve_printer_paper_dims,
)
from .system_win import (
    awake_keeper,
    build_manual_firewall_command,
    get_firewall_status,
    is_autostart_enabled,
    normalize_cloudflared_token,
    open_data_folder,
    request_firewall_allow,
    request_firewall_revoke,
    set_autostart,
    tunnel_manager,
)

job_manager = JobManager()
folder_watcher = FolderWatcher(job_manager)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_dirs()
    awake_keeper.start()
    job_manager.start()
    folder_watcher.start()
    # 启动时后台预热局域网 IP 与打印机列表缓存，让首个页面访问毫秒级响应
    asyncio.create_task(asyncio.to_thread(get_lan_ips))
    asyncio.create_task(asyncio.to_thread(list_printers, True))
    cfg = load_config()
    if cfg.get("tunnel_enabled"):
        try:
            tunnel_manager.start(
                get_active_port(cfg),
                token=cfg.get("cloudflared_token", ""),
                fixed_url=cfg.get("public_url", ""),
            )
        except Exception:
            pass
    yield
    tunnel_manager.stop()
    folder_watcher.stop()
    job_manager.stop()
    awake_keeper.stop()


app = FastAPI(title=f"{APP_NAME} - 跨平台远程打印服务", lifespan=lifespan)


class _TextOnlyGZipMiddleware:
    """仅对文本/JSON/JS/CSS/SVG 等响应启用 GZip，跳过已压缩的图片二进制避免浪费 CPU"""

    def __init__(self, asgi_app, minimum_size: int = 500):
        self.raw_app = asgi_app
        self.gzip_app = GZipMiddleware(asgi_app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path", "")
            if path.startswith("/api/preview/") or path == "/api/preview/text" or path == "/api/qrcode":
                await self.raw_app(scope, receive, send)
                return
        await self.gzip_app(scope, receive, send)


app.add_middleware(_TextOnlyGZipMiddleware, minimum_size=500)


async def _stream_save_upload(upload: UploadFile, target_path: Path, max_bytes: int) -> int:
    """分块异步流式落盘上传文件，降低内存峰值并避免一次性读入阻塞事件循环"""
    total = 0
    chunk_size = 256 * 1024
    try:
        with open(target_path, "wb") as fp:
            while True:
                chunk = await upload.read(chunk_size)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status_code=400,
                        detail=f"文件超过限制（最大 {max_bytes // (1024 * 1024)} MB）",
                    )
                fp.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="上传的文件为空")
        return total
    except Exception:
        try:
            if target_path.exists():
                target_path.unlink()
        except OSError:
            pass
        raise


def _has_proxy_headers(request: Request) -> bool:
    proxy_headers = ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "x-real-ip", "forwarded")
    return any(request.headers.get(h) for h in proxy_headers)


def _is_localhost(request: Request) -> bool:
    """
    判断是否为打印主机本机直接访问：
    1. 源 IP 必须为回环地址；
    2. 不得携带反向代理/Cloudflare 穿透转发头（防止外网穿透流量被误判为本机）；
    3. Host 头主机名须为 127.0.0.1 / localhost / [::1]。
    """
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        return False

    if _has_proxy_headers(request):
        return False

    req_host = (request.headers.get("host") or "").strip().lower()
    if req_host:
        if req_host.startswith("["):
            hostname = req_host.split("]", 1)[0] + "]"
        else:
            hostname = req_host.split(":", 1)[0]
        if hostname not in ("127.0.0.1", "localhost", "[::1]", "testserver"):
            return False
    return True


def _is_private_lan_ip(ip_str: str) -> bool:
    if not ip_str:
        return False
    if ip_str in ("localhost", "testclient"):
        return True
    try:
        addr = ipaddress.ip_address(ip_str.split("%", 1)[0])
        return addr.is_loopback or addr.is_private or addr.is_link_local
    except ValueError:
        return False


def _is_direct_lan(request: Request) -> bool:
    """判断是否为打印主机本机或同局域网直连（任何经过 Cloudflare / 反向代理的外网流量一律返回 False）"""
    if _has_proxy_headers(request):
        return False
    if _is_localhost(request):
        return True
    client_ip = request.client.host if request.client else ""
    return _is_private_lan_ip(client_ip)


def _can_manage_host(request: Request) -> bool:
    """
    判断是否允许打开「扫码与设置」及修改服务配置：
    - Windows：仅打印主机本机浏览器（127.0.0.1）可管理；
    - Linux/Armbian 无桌面主机：允许同局域网直连管理，通过 Cloudflare/公网访问一律禁止。
    """
    if _has_proxy_headers(request):
        return False
    if _is_localhost(request):
        return True
    if os.name != "nt":
        client_ip = request.client.host if request.client else ""
        return _is_private_lan_ip(client_ip)
    return False


def _make_token(pin: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), f"forinprint:{pin}".encode("utf-8"), hashlib.sha256).hexdigest()


def verify_auth(
    request: Request,
    x_print_pin: Optional[str] = Header(default=None, alias="X-Print-Pin"),
) -> None:
    # 本机与同局域网直连设备免密放行，仅公网远程访问需要校验密码
    if _is_direct_lan(request):
        return

    cfg = load_config()
    pin = (cfg.get("pin") or "").strip()
    if not pin:
        return

    if isinstance(x_print_pin, str) and x_print_pin and hmac.compare_digest(x_print_pin.strip(), pin):
        return

    cookie_token = request.cookies.get("forinprint_token", "")
    expected = _make_token(pin, cfg["secret_key"])
    if cookie_token and hmac.compare_digest(cookie_token, expected):
        return

    raise HTTPException(status_code=401, detail="需要输入访问密码（PIN）")


def verify_localhost_only(
    request: Request,
    x_print_pin: Optional[str] = Header(default=None, alias="X-Print-Pin"),
) -> None:
    if not _can_manage_host(request):
        msg = (
            "此系统操作仅允许在打印主机本机浏览器中执行"
            if os.name == "nt"
            else "此系统操作仅允许在局域网内访问时执行，公网访问已禁用管理权限"
        )
        raise HTTPException(status_code=403, detail=msg)
    verify_auth(request, x_print_pin=x_print_pin)


class LoginPayload(BaseModel):
    pin: str


class TextPrintPayload(BaseModel):
    title: str = ""
    text: str = ""
    printer: str = ""
    copies: int = 1
    font_size: int = 12
    grayscale: bool = True
    paper_size: str = ""
    media_type: str = ""
    resolution: str = ""
    duplex: str = "one-sided"
    output_file: Optional[str] = None


class TextPreviewPayload(BaseModel):
    title: str = ""
    text: str = ""
    font_size: int = 12
    page: int = 0
    printer: str = ""
    paper_size: str = ""
    paper_width_mm: Optional[float] = None
    paper_height_mm: Optional[float] = None


class SettingsPayload(BaseModel):
    pin: Optional[str] = None
    default_printer: Optional[str] = None
    default_resolution: Optional[str] = None
    default_dpi: Optional[int] = None
    default_grayscale: Optional[bool] = None
    default_margin_top_mm: Optional[float] = None
    default_margin_bottom_mm: Optional[float] = None
    default_margin_left_mm: Optional[float] = None
    default_margin_right_mm: Optional[float] = None
    watch_folder_enabled: Optional[bool] = None
    watch_folder_path: Optional[str] = None
    public_url: Optional[str] = None
    cloudflared_token: Optional[str] = None


class ReprintPayload(BaseModel):
    printer: Optional[str] = None


class AutostartPayload(BaseModel):
    enabled: bool


class TogglePayload(BaseModel):
    enabled: bool = True


def _pick_printer(requested: str, cfg: Dict[str, Any]) -> str:
    printers = list_printers()
    names = [p["name"] for p in printers]
    if not names:
        raise HTTPException(status_code=400, detail="本机未检测到任何可用打印机")
    if requested and requested in names:
        return requested
    if cfg.get("default_printer") and cfg["default_printer"] in names:
        return cfg["default_printer"]
    for p in printers:
        if p["is_default"]:
            return p["name"]
    return names[0]


def _effective_public_url(cfg: Dict[str, Any]) -> str:
    tunnel_url = tunnel_manager.get_status().get("url", "")
    if tunnel_url:
        return tunnel_url
    return (cfg.get("public_url") or "").strip().rstrip("/")


# ==================== 鉴权与基础信息接口 ====================


@app.get("/api/auth/status")
def auth_status(request: Request):
    cfg = load_config()
    pin = (cfg.get("pin") or "").strip()
    is_lan = _is_direct_lan(request)
    can_manage = _can_manage_host(request)
    if is_lan or not pin:
        return {"pin_enabled": bool(pin), "authenticated": True, "is_localhost": can_manage}

    cookie_token = request.cookies.get("forinprint_token", "")
    expected = _make_token(pin, cfg["secret_key"])
    ok = bool(cookie_token and hmac.compare_digest(cookie_token, expected))
    return {"pin_enabled": True, "authenticated": ok, "is_localhost": can_manage}


@app.post("/api/auth/login")
def auth_login(payload: LoginPayload, response: Response):
    cfg = load_config()
    pin = (cfg.get("pin") or "").strip()
    if not pin:
        return {"ok": True}
    if not hmac.compare_digest(payload.pin.strip(), pin):
        raise HTTPException(status_code=401, detail="访问密码不正确")
    token = _make_token(pin, cfg["secret_key"])
    response.set_cookie(
        key="forinprint_token",
        value=token,
        httponly=True,
        samesite="lax",
        max_age=30 * 24 * 3600,
    )
    return {"ok": True}


@app.post("/api/auth/logout")
def auth_logout(response: Response):
    response.delete_cookie("forinprint_token")
    return {"ok": True}


def _format_short_os() -> str:
    """生成简洁易读的系统名称（如 Win11 / Win10 / Win7 / WinServer / macOS / Linux）"""
    sys_name = platform.system()
    rel = (platform.release() or "").strip()

    if sys_name == "Windows":
        if "server" in rel.lower():
            year = "".join(ch for ch in rel if ch.isdigit())
            return f"WinServer{year}" if year else "WinServer"
        if rel == "10":
            try:
                if sys.getwindowsversion().build >= 22000:
                    return "Win11"
            except Exception:
                pass
            return "Win10"
        return f"Win{rel}" if rel else "Windows"

    if sys_name == "Darwin":
        mac_ver = (platform.mac_ver()[0] or "").split(".")[0]
        return f"macOS {mac_ver}" if mac_ver else "macOS"

    if sys_name == "Linux":
        if Path("/etc/armbian-release").is_file():
            return "Armbian"
        return "Linux"

    return f"{sys_name} {rel}".strip()


def _build_system_info_dict(cfg: Dict[str, Any], is_local: bool) -> Dict[str, Any]:
    ips = get_lan_ips()
    port = get_active_port(cfg)
    lan_urls = [f"http://{ip}:{port}" for ip in ips]
    eff_public = _effective_public_url(cfg)
    return {
        "app_name": APP_NAME,
        "hostname": platform.node(),
        "os": _format_short_os(),
        "is_windows": os.name == "nt",
        "is_localhost": is_local,
        "port": port,
        "lan_urls": lan_urls,
        "primary_url": eff_public or lan_urls[0],
        "public_url": eff_public,
        "configured_public_url": cfg.get("public_url", ""),
        "supported_exts": sorted(ALL_SUPPORTED_EXTS),
        "max_upload_mb": cfg.get("max_upload_mb", 50),
        "has_office_converter": has_office_converter(),
    }


def _resolution_to_dpi(resolution: str, fallback: int = 300) -> int:
    text = (resolution or "").strip()
    m = re.search(r"(\d{2,4})\s*[xX×]\s*(\d{2,4})", text)
    if m:
        hi = max(int(m.group(1)), int(m.group(2)))
        if hi >= 1200:
            return 600
        if hi >= 300:
            return 300
        return 150
    m2 = re.search(r"(\d{2,4})", text)
    if m2:
        hi = int(m2.group(1))
        if hi >= 1200:
            return 600
        if hi >= 300:
            return 300
        return 150
    return max(150, min(600, int(fallback or 300)))


def _build_settings_dict(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "pin_enabled": bool((cfg.get("pin") or "").strip()),
        "default_printer": cfg.get("default_printer", ""),
        "default_resolution": cfg.get("default_resolution", ""),
        "default_dpi": cfg.get("default_dpi", 300),
        "default_grayscale": cfg.get("default_grayscale", True),
        "default_margin_top_mm": cfg.get("default_margin_top_mm", 0.0),
        "default_margin_bottom_mm": cfg.get("default_margin_bottom_mm", 0.0),
        "default_margin_left_mm": cfg.get("default_margin_left_mm", 0.0),
        "default_margin_right_mm": cfg.get("default_margin_right_mm", 0.0),
        "watch_folder_enabled": cfg.get("watch_folder_enabled", False),
        "watch_folder_path": cfg.get("watch_folder_path", ""),
        "public_url": cfg.get("public_url", ""),
        "cloudflared_token_set": bool((cfg.get("cloudflared_token") or "").strip()),
        "port": get_active_port(cfg),
    }


def _build_host_status_dict(cfg: Dict[str, Any]) -> Dict[str, Any]:
    port = get_active_port(cfg)
    is_win = os.name == "nt"
    fw_status = get_firewall_status(port) if is_win else {"firewall_enabled": False, "allowed": True, "reason": ""}
    fw_switch = bool(cfg.get("firewall_auto_allow")) or (bool(fw_status["firewall_enabled"]) and bool(fw_status["allowed"]))
    return {
        "is_windows": is_win,
        "port": port,
        "autostart_enabled": is_autostart_enabled() if is_win else False,
        "firewall_switch": fw_switch,
        "firewall_allowed": bool(fw_status["allowed"]),
        "firewall_enabled": bool(fw_status["firewall_enabled"]),
        "firewall_reason": fw_status["reason"],
        "firewall_manual_cmd": build_manual_firewall_command(port) if is_win else "",
        "data_dir": str(DATA_DIR),
        "log_file": str(LOG_FILE),
        "tunnel": tunnel_manager.get_status(),
    }


@app.get("/api/bootstrap")
def api_bootstrap(request: Request):
    """首屏合并初始化接口：一次请求返回鉴权、系统信息、打印机、设置与任务队列，大幅减少公网 RTT"""
    cfg = load_config()
    pin = (cfg.get("pin") or "").strip()
    is_lan = _is_direct_lan(request)
    can_manage = _can_manage_host(request)
    if is_lan or not pin:
        authenticated = True
    else:
        cookie_token = request.cookies.get("forinprint_token", "")
        expected = _make_token(pin, cfg["secret_key"])
        authenticated = bool(cookie_token and hmac.compare_digest(cookie_token, expected))

    auth = {"pin_enabled": bool(pin), "authenticated": authenticated, "is_localhost": can_manage}
    if not authenticated:
        return {"auth": auth}

    printers = list_printers()
    default_printer = cfg.get("default_printer") or next(
        (p["name"] for p in printers if p["is_default"]),
        printers[0]["name"] if printers else "",
    )
    payload: Dict[str, Any] = {
        "auth": auth,
        "system_info": _build_system_info_dict(cfg, can_manage),
        "printers": {"printers": printers, "default_printer": default_printer},
        "settings": _build_settings_dict(cfg),
        "jobs": job_manager.list_jobs(limit=40),
    }
    if can_manage:
        payload["host_status"] = _build_host_status_dict(cfg)
    return payload


@app.get("/api/system/info", dependencies=[Depends(verify_auth)])
def system_info(request: Request):
    cfg = load_config()
    return _build_system_info_dict(cfg, _can_manage_host(request))


@app.get("/api/qrcode", dependencies=[Depends(verify_auth)])
def get_qrcode(url: Optional[str] = None):
    cfg = load_config()
    ips = get_lan_ips()
    port = get_active_port(cfg)
    target_url = (url or _effective_public_url(cfg) or f"http://{ips[0]}:{port}").strip()
    qr = qrcode.QRCode(border=2, box_size=8)
    qr.add_data(target_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png")


# ==================== 本机 Windows 系统管理接口 ====================


@app.get("/api/system/host-status", dependencies=[Depends(verify_localhost_only)])
def api_host_status():
    cfg = load_config()
    return _build_host_status_dict(cfg)


@app.post("/api/system/autostart", dependencies=[Depends(verify_localhost_only)])
def api_set_autostart(payload: AutostartPayload):
    try:
        enabled = set_autostart(payload.enabled)
        return {"ok": True, "autostart_enabled": enabled}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/system/firewall", dependencies=[Depends(verify_localhost_only)])
async def api_set_firewall(payload: Optional[TogglePayload] = None):
    enabled = True if payload is None else bool(payload.enabled)
    cfg = load_config()
    port = get_active_port(cfg)
    try:
        if enabled:
            fw_status = await asyncio.to_thread(request_firewall_allow, port)
            cfg["firewall_auto_allow"] = True
            save_config(cfg)
            msg = (
                "系统防火墙当前已关闭，无需额外放行"
                if not fw_status["firewall_enabled"]
                else f"已放行防火墙端口 {port}"
            )
            return {
                "ok": True,
                "firewall_switch": True,
                "firewall_allowed": bool(fw_status["allowed"]),
                "firewall_enabled": bool(fw_status["firewall_enabled"]),
                "message": msg,
            }
        else:
            fw_status = await asyncio.to_thread(request_firewall_revoke, port)
            cfg["firewall_auto_allow"] = False
            save_config(cfg)
            return {
                "ok": True,
                "firewall_switch": False,
                "firewall_allowed": bool(fw_status["allowed"]),
                "firewall_enabled": bool(fw_status["firewall_enabled"]),
                "message": "已关闭防火墙放行",
            }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/system/open-data-dir", dependencies=[Depends(verify_localhost_only)])
def api_open_data_dir():
    try:
        open_data_folder()
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/system/tunnel", dependencies=[Depends(verify_localhost_only)])
def api_toggle_tunnel(payload: TogglePayload):
    cfg = load_config()
    try:
        if payload.enabled:
            cfg["tunnel_enabled"] = True
            save_config(cfg)
            status = tunnel_manager.start(
                get_active_port(cfg),
                token=cfg.get("cloudflared_token", ""),
                fixed_url=cfg.get("public_url", ""),
            )
        else:
            cfg["tunnel_enabled"] = False
            save_config(cfg)
            status = tunnel_manager.stop()
        return {"ok": True, "tunnel": status}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/system/tunnel/start", dependencies=[Depends(verify_localhost_only)])
def api_start_tunnel():
    return api_toggle_tunnel(TogglePayload(enabled=True))


@app.post("/api/system/tunnel/stop", dependencies=[Depends(verify_localhost_only)])
def api_stop_tunnel():
    return api_toggle_tunnel(TogglePayload(enabled=False))


# ==================== 打印机与打印任务接口 ====================


@app.get("/api/printers", dependencies=[Depends(verify_auth)])
def api_list_printers(force: bool = False):
    cfg = load_config()
    printers = list_printers(force_refresh=force)
    return {
        "printers": printers,
        "default_printer": cfg.get("default_printer")
        or next((p["name"] for p in printers if p["is_default"]), printers[0]["name"] if printers else ""),
    }


@app.post("/api/upload", dependencies=[Depends(verify_auth)])
async def api_upload_preview(file: UploadFile = File(...), inline_preview: bool = True):
    cfg = load_config()
    max_bytes = int(cfg.get("max_upload_mb", 50)) * 1024 * 1024
    orig_name = Path(file.filename or "document.pdf").name
    ext = Path(orig_name).suffix.lower()
    if ext not in ALL_SUPPORTED_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件格式 ({ext})。支持：PDF、图片、TXT、Word/Excel/PPT",
        )

    file_id = uuid.uuid4().hex[:14]
    saved_name = f"{file_id}{ext}"
    saved_path = UPLOAD_DIR / saved_name
    size = await _stream_save_upload(file, saved_path, max_bytes)

    info = await asyncio.to_thread(get_file_info_and_preview, saved_path, inline_preview)
    if inline_preview and info.get("total_pages", 0) > 1 and info.get("type") in ("pdf", "office", "text"):
        # 仅在需要服务端预览时才后台预热第 2~3 页，前端本地预览预上传时零 CPU 消耗
        asyncio.create_task(asyncio.to_thread(prewarm_preview_pages, saved_path, 1, 2))

    return {
        "file_id": file_id,
        "saved_name": saved_name,
        "filename": orig_name,
        "size": size,
        **info,
    }


@app.get("/api/preview/{saved_name}", dependencies=[Depends(verify_auth)])
async def api_preview_file(saved_name: str, page: int = 0):
    safe = Path(saved_name).name
    target = UPLOAD_DIR / safe
    if not target.exists():
        raise HTTPException(status_code=404, detail="文件不存在")
    try:
        img_bytes, media_type = await asyncio.to_thread(generate_preview_image, target, page)
        if page >= 0 and target.suffix.lower() in (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".rtf", ".txt", ".md"):
            asyncio.create_task(asyncio.to_thread(prewarm_preview_pages, target, page + 1, 1))
        return Response(
            content=img_bytes,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=86400, immutable"},
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/print/file", dependencies=[Depends(verify_auth)])
async def api_print_file(
    file: Optional[UploadFile] = File(default=None),
    saved_name: str = Form(default=""),
    filename: str = Form(default=""),
    printer: str = Form(default=""),
    copies: int = Form(default=1),
    page_range: str = Form(default=""),
    orientation: str = Form(default="auto"),
    fit_mode: str = Form(default="fit"),
    grayscale: bool = Form(default=True),
    dpi: int = Form(default=300),
    paper_size: str = Form(default=""),
    media_type: str = Form(default=""),
    resolution: str = Form(default=""),
    duplex: str = Form(default="one-sided"),
    margin_top: Optional[float] = Form(default=None),
    margin_bottom: Optional[float] = Form(default=None),
    margin_left: Optional[float] = Form(default=None),
    margin_right: Optional[float] = Form(default=None),
    source: str = Form(default="web"),
    output_file: str = Form(default=""),
):
    cfg = load_config()
    target_printer = _pick_printer(printer, cfg)

    if file is not None:
        max_bytes = int(cfg.get("max_upload_mb", 50)) * 1024 * 1024
        raw_upload_name = Path(file.filename or "document.pdf").name
        ext = Path(raw_upload_name).suffix.lower()
        if ext not in ALL_SUPPORTED_EXTS:
            raise HTTPException(status_code=400, detail=f"不支持的文件格式: {ext}")
        fid = uuid.uuid4().hex[:14]
        saved_path = UPLOAD_DIR / f"{fid}{ext}"
        await _stream_save_upload(file, saved_path, max_bytes)
        orig_name = (filename or "").strip() or raw_upload_name
    elif saved_name:
        safe = Path(saved_name).name
        saved_path = UPLOAD_DIR / safe
        if not saved_path.exists():
            raise HTTPException(status_code=404, detail="找不到已上传的文件，请重新选择")
        orig_name = filename or safe
    else:
        raise HTTPException(status_code=400, detail="请提供要打印的文件")

    eff_res = (resolution or "").strip() or (cfg.get("default_resolution") or "").strip()
    job = job_manager.submit_file_job(
        file_path=saved_path,
        original_name=orig_name,
        printer_name=target_printer,
        copies=copies,
        page_range=page_range,
        orientation=orientation,
        fit_mode=fit_mode,
        grayscale=grayscale,
        dpi=dpi,
        margin_top=margin_top,
        margin_bottom=margin_bottom,
        margin_left=margin_left,
        margin_right=margin_right,
        source=source,
        output_file=output_file.strip() or None,
        paper_size=paper_size,
        media_type=media_type,
        resolution=eff_res,
        duplex=duplex,
    )
    return {"ok": True, "job": job, "saved_name": saved_path.name}


@app.post("/api/preview/text", dependencies=[Depends(verify_auth)])
async def api_preview_text(payload: TextPreviewPayload):
    """按实际打印纸张尺寸与排版参数实时渲染文字便签单页预览图，响应头 X-Total-Pages 返回总页数"""
    if not payload.text.strip() and not payload.title.strip():
        raise HTTPException(status_code=400, detail="请输入标题或正文内容")
    font_size = max(8, min(36, int(payload.font_size)))
    if payload.paper_width_mm and payload.paper_height_mm:
        pw_mm = float(payload.paper_width_mm)
        ph_mm = float(payload.paper_height_mm)
    else:
        pw_mm, ph_mm, _ = resolve_printer_paper_dims(payload.printer, payload.paper_size)

    def _render_one() -> Tuple[bytes, str, int, int]:
        page_img, total_pages, actual_idx = render_text_page(
            payload.text,
            title=payload.title.strip(),
            page_index=int(payload.page),
            dpi=90,
            font_size_pt=font_size,
            margin_top_mm=16.0,
            margin_bottom_mm=16.0,
            margin_left_mm=18.0,
            margin_right_mm=18.0,
            show_footer=True,
            paper_width_mm=pw_mm,
            paper_height_mm=ph_mm,
        )
        img_bytes, media = encode_preview_pil(page_img)
        return img_bytes, media, total_pages, actual_idx

    try:
        img_bytes, media, total, idx = await asyncio.to_thread(_render_one)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成预览失败: {exc}")
    return Response(
        content=img_bytes,
        media_type=media,
        headers={"X-Total-Pages": str(total), "X-Current-Page": str(idx)},
    )


@app.post("/api/print/text", dependencies=[Depends(verify_auth)])
def api_print_text(payload: TextPrintPayload):
    if not payload.text.strip() and not payload.title.strip():
        raise HTTPException(status_code=400, detail="打印内容不能为空")
    cfg = load_config()
    target_printer = _pick_printer(payload.printer, cfg)
    eff_res = (payload.resolution or "").strip() or (cfg.get("default_resolution") or "").strip()
    eff_dpi = _resolution_to_dpi(eff_res, int(cfg.get("default_dpi", 300)))
    job = job_manager.submit_text_job(
        text=payload.text,
        title=payload.title,
        printer_name=target_printer,
        copies=payload.copies,
        font_size=payload.font_size,
        grayscale=payload.grayscale,
        dpi=eff_dpi,
        source="web_note",
        output_file=(payload.output_file or "").strip() or None,
        paper_size=payload.paper_size,
        media_type=payload.media_type,
        resolution=eff_res,
        duplex=payload.duplex,
    )
    return {"ok": True, "job": job}


@app.get("/api/jobs", dependencies=[Depends(verify_auth)])
def api_list_jobs(limit: int = 40):
    return {"jobs": job_manager.list_jobs(limit=limit)}


@app.get("/api/jobs/{job_id}", dependencies=[Depends(verify_auth)])
def api_get_job(job_id: str):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"job": job}


@app.post("/api/jobs/{job_id}/reprint", dependencies=[Depends(verify_auth)])
def api_reprint_job(job_id: str, payload: Optional[ReprintPayload] = None):
    try:
        new_job = job_manager.reprint_job(job_id, printer_override=payload.printer if payload else None)
        return {"ok": True, "job": new_job}
    except KeyError:
        raise HTTPException(status_code=404, detail="原任务不存在")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=410, detail=str(exc))


@app.delete("/api/jobs/{job_id}", dependencies=[Depends(verify_auth)])
def api_delete_job(job_id: str):
    ok = job_manager.delete_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"ok": True}


@app.delete("/api/jobs", dependencies=[Depends(verify_auth)])
def api_clear_jobs():
    removed = job_manager.clear_history()
    return {"ok": True, "removed": removed}


# ==================== 系统设置接口 ====================


@app.get("/api/settings", dependencies=[Depends(verify_auth)])
def api_get_settings():
    cfg = load_config()
    return _build_settings_dict(cfg)


@app.post("/api/settings", dependencies=[Depends(verify_localhost_only)])
def api_update_settings(payload: SettingsPayload, response: Response):
    cfg = load_config()
    if payload.pin is not None:
        cfg["pin"] = payload.pin.strip()
        if cfg["pin"]:
            token = _make_token(cfg["pin"], cfg["secret_key"])
            response.set_cookie(
                key="forinprint_token",
                value=token,
                httponly=True,
                samesite="lax",
                max_age=30 * 24 * 3600,
            )
        else:
            response.delete_cookie("forinprint_token")

    if payload.default_printer is not None:
        cfg["default_printer"] = payload.default_printer.strip()
    if payload.default_resolution is not None:
        cfg["default_resolution"] = payload.default_resolution.strip()
        if cfg["default_resolution"] and payload.default_dpi is None:
            cfg["default_dpi"] = _resolution_to_dpi(cfg["default_resolution"], int(cfg.get("default_dpi", 300)))
    if payload.default_dpi is not None:
        cfg["default_dpi"] = max(150, min(600, int(payload.default_dpi)))
    if payload.default_grayscale is not None:
        cfg["default_grayscale"] = bool(payload.default_grayscale)
    if payload.default_margin_top_mm is not None:
        cfg["default_margin_top_mm"] = clamp_margin_mm(payload.default_margin_top_mm)
    if payload.default_margin_bottom_mm is not None:
        cfg["default_margin_bottom_mm"] = clamp_margin_mm(payload.default_margin_bottom_mm)
    if payload.default_margin_left_mm is not None:
        cfg["default_margin_left_mm"] = clamp_margin_mm(payload.default_margin_left_mm)
    if payload.default_margin_right_mm is not None:
        cfg["default_margin_right_mm"] = clamp_margin_mm(payload.default_margin_right_mm)
    if payload.watch_folder_enabled is not None:
        cfg["watch_folder_enabled"] = bool(payload.watch_folder_enabled)
    if payload.watch_folder_path is not None:
        cfg["watch_folder_path"] = payload.watch_folder_path.strip()
    token_changed = False
    if payload.public_url is not None:
        cfg["public_url"] = payload.public_url.strip().rstrip("/")
    if payload.cloudflared_token is not None:
        new_tok = normalize_cloudflared_token(payload.cloudflared_token)
        if new_tok != (cfg.get("cloudflared_token") or ""):
            cfg["cloudflared_token"] = new_tok
            token_changed = True

    save_config(cfg)

    # 若穿透正在运行且用户更新了固定隧道 Token，自动无缝切换重启
    if token_changed and cfg.get("tunnel_enabled"):
        tunnel_manager.stop()
        tunnel_manager.start(
            get_active_port(cfg),
            token=cfg.get("cloudflared_token", ""),
            fixed_url=cfg.get("public_url", ""),
        )
    return {"ok": True}


# ==================== Web 前端与 PWA 静态托管 ====================


@app.get("/manifest.json")
def serve_manifest():
    return FileResponse(WEB_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
def serve_sw():
    return FileResponse(WEB_DIR / "sw.js", media_type="application/javascript")


@app.get("/")
def serve_index():
    return FileResponse(WEB_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
