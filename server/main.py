import hashlib
import hmac
import os
import platform
import subprocess
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .account_bridge import (
    AccountBridge,
    cloud_login,
    cloud_register,
    hash_local_password,
    make_client_session_token,
    verify_local_password,
)
from .config import (
    APP_NAME,
    UPLOAD_DIR,
    WEB_DIR,
    clamp_margin_mm,
    ensure_dirs,
    get_lan_ips,
    load_config,
    save_config,
)
from .folder_watcher import FolderWatcher
from .job_manager import JobManager
from .printer_engine import (
    ALL_SUPPORTED_EXTS,
    SUPPORTED_DOCUMENT_EXTS,
    SUPPORTED_IMAGE_EXTS,
    classify_media_type,
    generate_preview_png,
    get_file_info_and_preview,
    list_printers,
)

job_manager = JobManager()
folder_watcher = FolderWatcher(job_manager)
account_bridge = AccountBridge(job_manager)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_dirs()
    job_manager.start()
    folder_watcher.start()
    account_bridge.start()
    yield
    account_bridge.stop()
    folder_watcher.stop()
    job_manager.stop()


app = FastAPI(title=f"{APP_NAME} - 跨平台远程与本地打印服务", lifespan=lifespan)


def _is_localhost(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


def _make_pin_token(pin: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), f"forinprint-pin:{pin}".encode("utf-8"), hashlib.sha256).hexdigest()


def verify_auth(
    request: Request,
    x_print_pin: Optional[str] = Header(default=None, alias="X-Print-Pin"),
    x_forinprint_token: Optional[str] = Header(default=None, alias="X-ForinPrint-Token"),
) -> None:
    # 本机桌面端访问始终放行
    if _is_localhost(request):
        return

    cfg = load_config()
    bound_user = (cfg.get("account_username") or "").strip()
    pin = (cfg.get("pin") or "").strip()

    # 若未绑定账号也未设置 PIN，则局域网免密放行
    if not bound_user and not pin:
        return

    # 1. 客户端账号令牌校验（手机 App / CLI 局域网直连）
    if bound_user and x_forinprint_token:
        expected_client = make_client_session_token(bound_user, cfg["secret_key"])
        if hmac.compare_digest(x_forinprint_token.strip(), expected_client):
            return
        cloud_token = (cfg.get("account_token") or "").strip()
        if cloud_token and hmac.compare_digest(x_forinprint_token.strip(), cloud_token):
            return

    # 2. 兼容 Header PIN
    if pin and x_print_pin and hmac.compare_digest(x_print_pin.strip(), pin):
        return

    # 3. 浏览器 Cookie 校验
    cookie_token = request.cookies.get("forinprint_token", "")
    if cookie_token:
        if bound_user:
            expected_client = make_client_session_token(bound_user, cfg["secret_key"])
            if hmac.compare_digest(cookie_token, expected_client):
                return
        if pin:
            expected_pin = _make_pin_token(pin, cfg["secret_key"])
            if hmac.compare_digest(cookie_token, expected_pin):
                return

    raise HTTPException(status_code=401, detail="请先使用绑定的 ForinPrint 账号登录")


def verify_localhost_only(request: Request) -> None:
    if not _is_localhost(request):
        raise HTTPException(status_code=403, detail="此操作仅允许在 Windows 本机客户端上执行")


class LoginPayload(BaseModel):
    username: str = ""
    password: str = ""
    pin: str = ""


class AccountBindPayload(BaseModel):
    mode: str = "login"  # login | register
    username: str
    password: str
    cloud_server_url: str = ""
    device_name: Optional[str] = None


class ClientVerifyPayload(BaseModel):
    username: str
    password: str


class SettingsPayload(BaseModel):
    device_name: Optional[str] = None
    pin: Optional[str] = None
    default_printer: Optional[str] = None
    default_dpi: Optional[int] = None
    default_grayscale: Optional[bool] = None
    default_margin_top_mm: Optional[float] = None
    default_margin_bottom_mm: Optional[float] = None
    default_margin_left_mm: Optional[float] = None
    default_margin_right_mm: Optional[float] = None
    lan_discovery_enabled: Optional[bool] = None
    watch_folder_enabled: Optional[bool] = None
    watch_folder_path: Optional[str] = None
    cloud_server_url: Optional[str] = None


class ReprintPayload(BaseModel):
    printer: Optional[str] = None


class AutostartPayload(BaseModel):
    enabled: bool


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


# ==================== 鉴权与账号绑定接口 ====================


@app.get("/api/auth/status")
def auth_status(request: Request):
    cfg = load_config()
    bound_user = (cfg.get("account_username") or "").strip()
    pin = (cfg.get("pin") or "").strip()
    is_local = _is_localhost(request)

    if is_local or (not bound_user and not pin):
        return {
            "auth_required": False,
            "authenticated": True,
            "is_localhost": is_local,
            "account_bound": bool(bound_user),
            "account_username": bound_user,
        }

    cookie_token = request.cookies.get("forinprint_token", "")
    ok = False
    if cookie_token:
        if bound_user and hmac.compare_digest(
            cookie_token, make_client_session_token(bound_user, cfg["secret_key"])
        ):
            ok = True
        elif pin and hmac.compare_digest(cookie_token, _make_pin_token(pin, cfg["secret_key"])):
            ok = True

    return {
        "auth_required": True,
        "authenticated": ok,
        "is_localhost": False,
        "account_bound": bool(bound_user),
        "account_username": bound_user,
    }


@app.post("/api/auth/login")
def auth_login(payload: LoginPayload, response: Response):
    cfg = load_config()
    bound_user = (cfg.get("account_username") or "").strip()
    pin = (cfg.get("pin") or "").strip()

    if bound_user:
        if payload.username.strip().lower() != bound_user.lower():
            raise HTTPException(status_code=401, detail="账号与该打印主机绑定的账号不一致")
        if not verify_local_password(bound_user, payload.password, cfg.get("account_password_hash", "")):
            raise HTTPException(status_code=401, detail="账号密码不正确")
        token = make_client_session_token(bound_user, cfg["secret_key"])
        response.set_cookie(
            key="forinprint_token",
            value=token,
            httponly=True,
            samesite="lax",
            max_age=30 * 24 * 3600,
        )
        return {"ok": True, "token": token, "username": bound_user}

    if pin:
        if not hmac.compare_digest(payload.pin.strip() or payload.password.strip(), pin):
            raise HTTPException(status_code=401, detail="访问密码不正确")
        token = _make_pin_token(pin, cfg["secret_key"])
        response.set_cookie(
            key="forinprint_token",
            value=token,
            httponly=True,
            samesite="lax",
            max_age=30 * 24 * 3600,
        )
        return {"ok": True, "token": token}

    return {"ok": True}


@app.post("/api/auth/logout")
def auth_logout(response: Response):
    response.delete_cookie("forinprint_token")
    return {"ok": True}


@app.post("/api/account/verify-client")
def api_verify_client(payload: ClientVerifyPayload):
    """供手机客户端在局域网自动发现主机后，使用同一 ForinPrint 账号自动换取本地直连令牌"""
    cfg = load_config()
    bound_user = (cfg.get("account_username") or "").strip()
    if not bound_user:
        return {
            "ok": True,
            "token": "",
            "device_id": cfg.get("device_id", ""),
            "device_name": cfg.get("device_name", ""),
        }
    if payload.username.strip().lower() != bound_user.lower():
        raise HTTPException(status_code=401, detail="此电脑绑定的是其他 ForinPrint 账号")
    if not verify_local_password(bound_user, payload.password, cfg.get("account_password_hash", "")):
        raise HTTPException(status_code=401, detail="账号密码验证失败")
    token = make_client_session_token(bound_user, cfg["secret_key"])
    return {
        "ok": True,
        "token": token,
        "username": bound_user,
        "device_id": cfg.get("device_id", ""),
        "device_name": cfg.get("device_name", ""),
    }


@app.get("/api/account/status", dependencies=[Depends(verify_auth)])
def api_account_status():
    return account_bridge.get_status()


@app.post("/api/account/bind", dependencies=[Depends(verify_auth)])
def api_account_bind(payload: AccountBindPayload):
    username = payload.username.strip()
    password = payload.password
    if len(username) < 2:
        raise HTTPException(status_code=400, detail="账号名至少需要 2 个字符")
    if len(password) < 4:
        raise HTTPException(status_code=400, detail="密码至少需要 4 位")

    cfg = load_config()
    cloud_url = payload.cloud_server_url.strip().rstrip("/")
    cloud_token = ""

    if cloud_url:
        try:
            if payload.mode == "register":
                res = cloud_register(cloud_url, username, password)
            else:
                res = cloud_login(cloud_url, username, password)
            cloud_token = res.get("token", "")
            username = res.get("username", username)
            if not cloud_token:
                raise RuntimeError("云中继服务器未返回有效登录令牌")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    cfg["account_username"] = username
    cfg["account_password_hash"] = hash_local_password(username, password)
    cfg["cloud_server_url"] = cloud_url
    cfg["account_token"] = cloud_token
    if payload.device_name is not None and payload.device_name.strip():
        cfg["device_name"] = payload.device_name.strip()
    save_config(cfg)
    account_bridge.trigger_reconnect()

    return {
        "ok": True,
        "status": account_bridge.get_status(),
    }


@app.post("/api/account/unbind", dependencies=[Depends(verify_auth)])
def api_account_unbind():
    cfg = load_config()
    cfg["account_username"] = ""
    cfg["account_password_hash"] = ""
    cfg["account_token"] = ""
    save_config(cfg)
    account_bridge.trigger_reconnect()
    return {"ok": True, "status": account_bridge.get_status()}


@app.get("/api/system/info", dependencies=[Depends(verify_auth)])
def system_info(request: Request):
    cfg = load_config()
    ips = get_lan_ips()
    port = cfg["port"]
    lan_urls = [f"http://{ip}:{port}" for ip in ips]
    return {
        "app_name": APP_NAME,
        "hostname": platform.node(),
        "device_id": cfg.get("device_id", ""),
        "device_name": cfg.get("device_name", platform.node()),
        "os": f"{platform.system()} {platform.release()}",
        "is_windows": os.name == "nt",
        "is_localhost": _is_localhost(request),
        "port": port,
        "lan_urls": lan_urls,
        "supported_image_exts": sorted(SUPPORTED_IMAGE_EXTS),
        "supported_document_exts": sorted(SUPPORTED_DOCUMENT_EXTS),
        "supported_exts": sorted(ALL_SUPPORTED_EXTS),
        "max_upload_mb": cfg.get("max_upload_mb", 50),
        "account": account_bridge.get_status(),
    }


# ==================== Windows 桌面本机系统辅助接口 ====================


def _windows_startup_lnk() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "ForinPrint.lnk"


@app.get("/api/system/windows-status", dependencies=[Depends(verify_localhost_only)])
def api_windows_status():
    is_win = os.name == "nt"
    return {
        "is_windows": is_win,
        "autostart_enabled": _windows_startup_lnk().exists() if is_win else False,
    }


@app.post("/api/system/autostart", dependencies=[Depends(verify_localhost_only)])
def api_set_autostart(payload: AutostartPayload):
    if os.name != "nt":
        raise HTTPException(status_code=400, detail="开机自启设置仅支持 Windows 系统")
    lnk = _windows_startup_lnk()
    if payload.enabled:
        if getattr(sys, "frozen", False):
            target = str(Path(sys.executable).resolve())
            workdir = str(Path(sys.executable).resolve().parent)
            args = "--minimized"
        else:
            root = Path(__file__).resolve().parent.parent
            target = str(root / "启动ForinPrint.bat")
            workdir = str(root)
            args = ""
        ps = (
            f"$ws = New-Object -ComObject WScript.Shell; "
            f"$s = $ws.CreateShortcut('{lnk}'); "
            f"$s.TargetPath = '{target}'; "
            f"$s.Arguments = '{args}'; "
            f"$s.WorkingDirectory = '{workdir}'; "
            f"$s.Save()"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    else:
        if lnk.exists():
            lnk.unlink()
    return {"ok": True, "autostart_enabled": lnk.exists()}


@app.post("/api/system/firewall", dependencies=[Depends(verify_localhost_only)])
def api_allow_firewall():
    if os.name != "nt":
        raise HTTPException(status_code=400, detail="防火墙规则设置仅支持 Windows 系统")
    cfg = load_config()
    port = int(cfg.get("port", 8899))
    cmd = (
        f'netsh advfirewall firewall delete rule name="ForinPrint Print Server" >nul 2>&1 & '
        f'netsh advfirewall firewall add rule name="ForinPrint Print Server" dir=in action=allow protocol=TCP localport={port} profile=private,domain,public & '
        f'netsh advfirewall firewall delete rule name="ForinPrint LAN Discovery" >nul 2>&1 & '
        f'netsh advfirewall firewall add rule name="ForinPrint LAN Discovery" dir=in action=allow protocol=UDP localport=18899 profile=private,domain,public'
    )
    subprocess.Popen(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            f"Start-Process cmd -ArgumentList '/c {cmd}' -Verb RunAs",
        ]
    )
    return {"ok": True, "message": "已发起管理员权限请求，请在弹出的 UAC 窗口点击“是”完成放行"}


# ==================== 打印机、上传、预览与打印任务接口 ====================


@app.get("/api/printers", dependencies=[Depends(verify_auth)])
def api_list_printers():
    cfg = load_config()
    printers = list_printers()
    return {
        "printers": printers,
        "default_printer": cfg.get("default_printer")
        or next((p["name"] for p in printers if p["is_default"]), printers[0]["name"] if printers else ""),
    }


@app.post("/api/upload", dependencies=[Depends(verify_auth)])
async def api_upload_preview(
    file: UploadFile = File(...),
    media_type: str = Form(default=""),  # "" | "image" | "document"
):
    """上传图片或文档并返回文件 ID、分类、页数，用于打印前预览确认"""
    cfg = load_config()
    max_bytes = int(cfg.get("max_upload_mb", 50)) * 1024 * 1024
    orig_name = Path(file.filename or "document.pdf").name
    ext = Path(orig_name).suffix.lower()

    if media_type == "image" and ext not in SUPPORTED_IMAGE_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"图片打印模式不支持该格式 ({ext})，请选择 JPG/PNG/WebP/BMP/GIF/TIFF 图片",
        )
    if media_type == "document" and ext not in SUPPORTED_DOCUMENT_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"文档打印模式不支持该格式 ({ext})，请选择 PDF/Word/Excel/PPT/TXT 文档",
        )
    if ext not in ALL_SUPPORTED_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件格式 ({ext})。支持图片与常见文档（PDF/Word/Excel/PPT/TXT）",
        )

    content = await file.read()
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="上传的文件为空")
    if len(content) > max_bytes:
        raise HTTPException(status_code=400, detail=f"文件超过限制（最大 {cfg.get('max_upload_mb', 50)} MB）")

    file_id = uuid.uuid4().hex[:14]
    saved_name = f"{file_id}{ext}"
    saved_path = UPLOAD_DIR / saved_name
    saved_path.write_bytes(content)

    info = get_file_info_and_preview(saved_path)
    return {
        "file_id": file_id,
        "saved_name": saved_name,
        "filename": orig_name,
        "size": len(content),
        **info,
    }


@app.get("/api/preview/{saved_name}", dependencies=[Depends(verify_auth)])
def api_preview_file(saved_name: str, page: int = 0):
    safe = Path(saved_name).name
    target = UPLOAD_DIR / safe
    if not target.exists():
        raise HTTPException(status_code=404, detail="文件不存在")
    try:
        png_bytes = generate_preview_png(target, page_index=page)
        return Response(content=png_bytes, media_type="image/png")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/recent-documents", dependencies=[Depends(verify_auth)])
def api_recent_documents(limit: int = 20):
    return {"documents": job_manager.list_recent_documents(limit=limit)}


@app.post("/api/print/file", dependencies=[Depends(verify_auth)])
async def api_print_file(
    file: Optional[UploadFile] = File(default=None),
    saved_name: str = Form(default=""),
    filename: str = Form(default=""),
    media_type: str = Form(default=""),
    printer: str = Form(default=""),
    copies: int = Form(default=1),
    page_range: str = Form(default=""),
    orientation: str = Form(default="auto"),
    fit_mode: str = Form(default="fit"),
    grayscale: bool = Form(default=True),
    dpi: int = Form(default=300),
    margin_top: Optional[float] = Form(default=None),
    margin_bottom: Optional[float] = Form(default=None),
    margin_left: Optional[float] = Form(default=None),
    margin_right: Optional[float] = Form(default=None),
    source: str = Form(default="web"),
    output_file: str = Form(default=""),
):
    """提交图片或文档打印任务，支持上下左右四边独立边距（mm）"""
    cfg = load_config()
    target_printer = _pick_printer(printer, cfg)

    if file is not None:
        max_bytes = int(cfg.get("max_upload_mb", 50)) * 1024 * 1024
        orig_name = Path(file.filename or "document.pdf").name
        ext = Path(orig_name).suffix.lower()
        if ext not in ALL_SUPPORTED_EXTS:
            raise HTTPException(status_code=400, detail=f"不支持的文件格式: {ext}")
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="上传文件为空")
        if len(content) > max_bytes:
            raise HTTPException(status_code=400, detail="文件超出大小限制")
        fid = uuid.uuid4().hex[:14]
        saved_path = UPLOAD_DIR / f"{fid}{ext}"
        saved_path.write_bytes(content)
    elif saved_name:
        safe = Path(saved_name).name
        saved_path = UPLOAD_DIR / safe
        if not saved_path.exists():
            raise HTTPException(status_code=404, detail="找不到已上传的文件，请重新选择")
        orig_name = filename or safe
    else:
        raise HTTPException(status_code=400, detail="请提供要打印的图片或文档")

    resolved_media = media_type if media_type in ("image", "document") else classify_media_type(saved_path)

    job = job_manager.submit_file_job(
        file_path=saved_path,
        original_name=orig_name,
        printer_name=target_printer,
        media_type=resolved_media,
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
    return {
        "device_id": cfg.get("device_id", ""),
        "device_name": cfg.get("device_name", platform.node()),
        "pin_enabled": bool((cfg.get("pin") or "").strip()),
        "default_printer": cfg.get("default_printer", ""),
        "default_dpi": cfg.get("default_dpi", 300),
        "default_grayscale": cfg.get("default_grayscale", True),
        "default_margin_top_mm": cfg.get("default_margin_top_mm", 10.0),
        "default_margin_bottom_mm": cfg.get("default_margin_bottom_mm", 10.0),
        "default_margin_left_mm": cfg.get("default_margin_left_mm", 10.0),
        "default_margin_right_mm": cfg.get("default_margin_right_mm", 10.0),
        "lan_discovery_enabled": cfg.get("lan_discovery_enabled", True),
        "watch_folder_enabled": cfg.get("watch_folder_enabled", False),
        "watch_folder_path": cfg.get("watch_folder_path", ""),
        "cloud_server_url": cfg.get("cloud_server_url", ""),
        "port": cfg.get("port", 8899),
    }


@app.post("/api/settings", dependencies=[Depends(verify_auth)])
def api_update_settings(payload: SettingsPayload, response: Response):
    cfg = load_config()
    reconnect_needed = False

    if payload.device_name is not None and payload.device_name.strip():
        cfg["device_name"] = payload.device_name.strip()
        reconnect_needed = True

    if payload.pin is not None:
        cfg["pin"] = payload.pin.strip()
        if cfg["pin"]:
            token = _make_pin_token(cfg["pin"], cfg["secret_key"])
            response.set_cookie(
                key="forinprint_token",
                value=token,
                httponly=True,
                samesite="lax",
                max_age=30 * 24 * 3600,
            )

    if payload.default_printer is not None:
        cfg["default_printer"] = payload.default_printer.strip()
        reconnect_needed = True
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
    if payload.lan_discovery_enabled is not None:
        cfg["lan_discovery_enabled"] = bool(payload.lan_discovery_enabled)
    if payload.watch_folder_enabled is not None:
        cfg["watch_folder_enabled"] = bool(payload.watch_folder_enabled)
    if payload.watch_folder_path is not None:
        cfg["watch_folder_path"] = payload.watch_folder_path.strip()
    if payload.cloud_server_url is not None:
        cfg["cloud_server_url"] = payload.cloud_server_url.strip().rstrip("/")
        reconnect_needed = True

    save_config(cfg)
    if reconnect_needed:
        account_bridge.trigger_reconnect()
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
