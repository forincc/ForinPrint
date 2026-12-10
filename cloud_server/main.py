import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

DATA_DIR = Path(os.environ.get("FORINPRINT_CLOUD_DATA", Path(__file__).resolve().parent / "data"))
DB_PATH = DATA_DIR / "forinprint_cloud.db"
TRANSFER_DIR = DATA_DIR / "transfers"
SECRET_KEY = os.environ.get("FORINPRINT_CLOUD_SECRET", "")
MAX_UPLOAD_MB = int(os.environ.get("FORINPRINT_MAX_UPLOAD_MB", "50"))


def _init_storage() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TRANSFER_DIR.mkdir(parents=True, exist_ok=True)

    global SECRET_KEY
    if not SECRET_KEY:
        sec_file = DATA_DIR / ".secret"
        if sec_file.exists():
            SECRET_KEY = sec_file.read_text(encoding="utf-8").strip()
        else:
            SECRET_KEY = secrets.token_hex(32)
            sec_file.write_text(SECRET_KEY, encoding="utf-8")

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                username_lower TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS devices (
                device_id TEXT PRIMARY KEY,
                username_lower TEXT NOT NULL,
                device_name TEXT NOT NULL,
                port INTEGER NOT NULL DEFAULT 8899,
                lan_urls_json TEXT NOT NULL DEFAULT '[]',
                printers_json TEXT NOT NULL DEFAULT '[]',
                default_printer TEXT NOT NULL DEFAULT '',
                last_seen REAL NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()


def _hash_password(password: str, salt: str) -> str:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return dk.hex()


def _sign_token(username_lower: str) -> str:
    ts = str(int(time.time()))
    nonce = secrets.token_hex(8)
    payload = f"{username_lower}:{ts}:{nonce}"
    sig = hmac.new(SECRET_KEY.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    raw = f"{payload}:{sig}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _verify_token(token: str) -> Optional[str]:
    try:
        decoded = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
        parts = decoded.split(":")
        if len(parts) != 4:
            return None
        username_lower, ts, nonce, sig = parts
        payload = f"{username_lower}:{ts}:{nonce}"
        expected = hmac.new(SECRET_KEY.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        return username_lower
    except Exception:
        return None


class AgentConnection:
    def __init__(self, username_lower: str, device_id: str, ws: WebSocket) -> None:
        self.username_lower = username_lower
        self.device_id = device_id
        self.ws = ws
        self.pending: Dict[str, asyncio.Future] = {}
        self.lock = asyncio.Lock()

    async def call_rpc(self, action: str, params: Dict[str, Any], timeout: float = 90.0) -> Dict[str, Any]:
        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending[req_id] = fut
        try:
            async with self.lock:
                await self.ws.send_text(
                    json.dumps({"type": "rpc", "req_id": req_id, "action": action, "params": params}, ensure_ascii=False)
                )
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self.pending.pop(req_id, None)

    def resolve_rpc(self, req_id: str, response: Dict[str, Any]) -> None:
        fut = self.pending.get(req_id)
        if fut and not fut.done():
            fut.set_result(response)

    def fail_all(self, reason: str) -> None:
        for fut in list(self.pending.values()):
            if not fut.done():
                fut.set_exception(RuntimeError(reason))
        self.pending.clear()


active_agents: Dict[str, AgentConnection] = {}
transfers: Dict[str, Dict[str, Any]] = {}


def _cleanup_old_transfers() -> None:
    now = time.time()
    expired = [tid for tid, meta in list(transfers.items()) if now - meta["created_at"] > 600]
    for tid in expired:
        meta = transfers.pop(tid, None)
        if meta:
            try:
                Path(meta["path"]).unlink(missing_ok=True)
            except Exception:
                pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _init_storage()
    yield
    for conn in list(active_agents.values()):
        conn.fail_all("云中继服务关闭")


app = FastAPI(title="ForinPrint Cloud Relay Server", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_current_user(authorization: Optional[str] = Header(default=None)) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="缺少登录令牌")
    token = authorization.split(" ", 1)[1].strip()
    username_lower = _verify_token(token)
    if not username_lower:
        raise HTTPException(status_code=401, detail="登录令牌无效或已过期")
    return username_lower


def _get_user_agent(username_lower: str, device_id: str) -> AgentConnection:
    conn = active_agents.get(device_id)
    if not conn or conn.username_lower != username_lower:
        raise HTTPException(status_code=503, detail="目标 Windows 打印主机当前不在线，请确认电脑已运行 ForinPrint")
    return conn


class AuthPayload(BaseModel):
    username: str
    password: str


class ReprintPayload(BaseModel):
    printer: Optional[str] = None


@app.get("/health")
def health():
    return {"ok": True, "app": "ForinPrint Cloud Relay", "online_devices": len(active_agents)}


# ==================== 账号注册与登录 ====================


@app.post("/api/auth/register")
def register(payload: AuthPayload):
    username = payload.username.strip()
    username_lower = username.lower()
    if len(username) < 2 or len(username) > 40:
        raise HTTPException(status_code=400, detail="账号名长度需在 2 到 40 个字符之间")
    if len(payload.password) < 4:
        raise HTTPException(status_code=400, detail="密码至少需要 4 位")

    salt = secrets.token_hex(16)
    pw_hash = _hash_password(payload.password, salt)

    with sqlite3.connect(DB_PATH) as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE username_lower = ?", (username_lower,)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="该账号已存在，请直接登录")
        conn.execute(
            "INSERT INTO users (username, username_lower, password_hash, salt, created_at) VALUES (?, ?, ?, ?, ?)",
            (username, username_lower, pw_hash, salt, time.time()),
        )
        conn.commit()

    return {"ok": True, "username": username, "token": _sign_token(username_lower)}


@app.post("/api/auth/login")
def login(payload: AuthPayload):
    username_lower = payload.username.strip().lower()
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT username, password_hash, salt FROM users WHERE username_lower = ?",
            (username_lower,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="账号不存在，请先注册")
    username, stored_hash, salt = row
    if not hmac.compare_digest(_hash_password(payload.password, salt), stored_hash):
        raise HTTPException(status_code=401, detail="密码不正确")
    return {"ok": True, "username": username, "token": _sign_token(username_lower)}


@app.get("/api/auth/me")
def me(username_lower: str = Depends(get_current_user)):
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT username FROM users WHERE username_lower = ?", (username_lower,)).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="账号不存在")
    return {"username": row[0]}


# ==================== Windows 打印主机 WebSocket 长连 ====================


@app.websocket("/ws/agent")
async def agent_websocket(ws: WebSocket, token: str = "", device_id: str = ""):
    username_lower = _verify_token(token)
    if not username_lower or not device_id:
        await ws.close(code=4401)
        return

    await ws.accept()
    old = active_agents.get(device_id)
    if old:
        old.fail_all("设备重新连接")
        try:
            await old.ws.close()
        except Exception:
            pass

    agent = AgentConnection(username_lower=username_lower, device_id=device_id, ws=ws)
    active_agents[device_id] = agent

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                continue

            msg_type = msg.get("type")
            if msg_type == "presence":
                with sqlite3.connect(DB_PATH) as conn:
                    conn.execute(
                        """
                        INSERT INTO devices (
                            device_id, username_lower, device_name, port,
                            lan_urls_json, printers_json, default_printer, last_seen
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(device_id) DO UPDATE SET
                            username_lower = excluded.username_lower,
                            device_name = excluded.device_name,
                            port = excluded.port,
                            lan_urls_json = excluded.lan_urls_json,
                            printers_json = excluded.printers_json,
                            default_printer = excluded.default_printer,
                            last_seen = excluded.last_seen
                        """,
                        (
                            device_id,
                            username_lower,
                            msg.get("device_name", "ForinPrint-PC"),
                            int(msg.get("port", 8899)),
                            json.dumps(msg.get("lan_urls", []), ensure_ascii=False),
                            json.dumps(msg.get("printers", []), ensure_ascii=False),
                            msg.get("default_printer", ""),
                            time.time(),
                        ),
                    )
                    conn.commit()
            elif msg_type == "rpc_response":
                req_id = msg.get("req_id", "")
                agent.resolve_rpc(req_id, msg)
    except WebSocketDisconnect:
        pass
    finally:
        if active_agents.get(device_id) is agent:
            active_agents.pop(device_id, None)
        agent.fail_all("Windows 打印主机已断开连接")


# ==================== 设备列表与中转下载 ====================


@app.get("/api/devices")
def list_devices(username_lower: str = Depends(get_current_user)):
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT device_id, device_name, port, lan_urls_json, printers_json, default_printer, last_seen
            FROM devices
            WHERE username_lower = ?
            ORDER BY last_seen DESC
            """,
            (username_lower,),
        ).fetchall()

    devices: List[Dict[str, Any]] = []
    for row in rows:
        did, dname, port, lan_json, printers_json, def_printer, last_seen = row
        conn_obj = active_agents.get(did)
        online = bool(conn_obj and conn_obj.username_lower == username_lower)
        devices.append(
            {
                "device_id": did,
                "device_name": dname,
                "port": port,
                "lan_urls": json.loads(lan_json or "[]"),
                "printers": json.loads(printers_json or "[]"),
                "default_printer": def_printer,
                "online": online,
                "last_seen": last_seen,
            }
        )
    return {"devices": devices}


@app.get("/api/transfers/{transfer_id}")
def download_transfer(transfer_id: str, username_lower: str = Depends(get_current_user)):
    _cleanup_old_transfers()
    meta = transfers.get(transfer_id)
    if not meta or meta["username_lower"] != username_lower:
        raise HTTPException(status_code=404, detail="中转文件不存在或已过期")
    fp = Path(meta["path"])
    if not fp.exists():
        raise HTTPException(status_code=404, detail="中转文件已失效")
    content = fp.read_bytes()
    transfers.pop(transfer_id, None)
    fp.unlink(missing_ok=True)
    return Response(content=content, media_type="application/octet-stream")


def _unwrap_rpc(resp: Dict[str, Any]) -> Any:
    if not resp.get("ok"):
        raise HTTPException(
            status_code=int(resp.get("status", 400)),
            detail=resp.get("detail", "远程打印主机处理失败"),
        )
    return resp.get("data")


# ==================== 远程打印中继接口 ====================


@app.get("/api/devices/{device_id}/printers")
async def relay_printers(device_id: str, username_lower: str = Depends(get_current_user)):
    agent = _get_user_agent(username_lower, device_id)
    return _unwrap_rpc(await agent.call_rpc("printers", {}))


@app.get("/api/devices/{device_id}/jobs")
async def relay_jobs(device_id: str, limit: int = 40, username_lower: str = Depends(get_current_user)):
    agent = _get_user_agent(username_lower, device_id)
    return _unwrap_rpc(await agent.call_rpc("jobs", {"limit": limit}))


@app.get("/api/devices/{device_id}/recent-documents")
async def relay_recent_documents(device_id: str, limit: int = 20, username_lower: str = Depends(get_current_user)):
    agent = _get_user_agent(username_lower, device_id)
    return _unwrap_rpc(await agent.call_rpc("recent_documents", {"limit": limit}))


@app.post("/api/devices/{device_id}/upload")
async def relay_upload(
    device_id: str,
    file: UploadFile = File(...),
    media_type: str = Form(default=""),
    username_lower: str = Depends(get_current_user),
):
    _cleanup_old_transfers()
    agent = _get_user_agent(username_lower, device_id)
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(status_code=400, detail=f"文件超过 {MAX_UPLOAD_MB}MB 限制")

    transfer_id = uuid.uuid4().hex
    t_path = TRANSFER_DIR / transfer_id
    t_path.write_bytes(content)
    transfers[transfer_id] = {
        "username_lower": username_lower,
        "path": str(t_path),
        "created_at": time.time(),
    }

    resp = await agent.call_rpc(
        "upload_from_transfer",
        {
            "transfer_id": transfer_id,
            "filename": Path(file.filename or "document.pdf").name,
            "media_type": media_type,
        },
        timeout=120.0,
    )
    return _unwrap_rpc(resp)


@app.get("/api/devices/{device_id}/preview/{saved_name}")
async def relay_preview(
    device_id: str,
    saved_name: str,
    page: int = 0,
    username_lower: str = Depends(get_current_user),
):
    agent = _get_user_agent(username_lower, device_id)
    data = _unwrap_rpc(await agent.call_rpc("preview", {"saved_name": saved_name, "page": page}))
    png_bytes = base64.b64decode(data["png_b64"])
    return Response(content=png_bytes, media_type="image/png")


@app.post("/api/devices/{device_id}/print")
async def relay_print(
    device_id: str,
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
    source: str = Form(default="mobile_cloud"),
    username_lower: str = Depends(get_current_user),
):
    _cleanup_old_transfers()
    agent = _get_user_agent(username_lower, device_id)
    transfer_id = ""
    resolved_filename = filename

    if file is not None:
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="上传文件为空")
        if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
            raise HTTPException(status_code=400, detail=f"文件超过 {MAX_UPLOAD_MB}MB 限制")
        transfer_id = uuid.uuid4().hex
        t_path = TRANSFER_DIR / transfer_id
        t_path.write_bytes(content)
        transfers[transfer_id] = {
            "username_lower": username_lower,
            "path": str(t_path),
            "created_at": time.time(),
        }
        resolved_filename = Path(file.filename or filename or "document.pdf").name

    resp = await agent.call_rpc(
        "print_file",
        {
            "transfer_id": transfer_id,
            "saved_name": saved_name,
            "filename": resolved_filename,
            "media_type": media_type,
            "printer": printer,
            "copies": copies,
            "page_range": page_range,
            "orientation": orientation,
            "fit_mode": fit_mode,
            "grayscale": grayscale,
            "dpi": dpi,
            "margin_top": margin_top,
            "margin_bottom": margin_bottom,
            "margin_left": margin_left,
            "margin_right": margin_right,
            "source": source,
        },
        timeout=120.0,
    )
    return _unwrap_rpc(resp)


@app.post("/api/devices/{device_id}/jobs/{job_id}/reprint")
async def relay_reprint(
    device_id: str,
    job_id: str,
    payload: Optional[ReprintPayload] = None,
    username_lower: str = Depends(get_current_user),
):
    agent = _get_user_agent(username_lower, device_id)
    return _unwrap_rpc(
        await agent.call_rpc("reprint", {"job_id": job_id, "printer": payload.printer if payload else None})
    )


@app.delete("/api/devices/{device_id}/jobs/{job_id}")
async def relay_delete_job(device_id: str, job_id: str, username_lower: str = Depends(get_current_user)):
    agent = _get_user_agent(username_lower, device_id)
    return _unwrap_rpc(await agent.call_rpc("delete_job", {"job_id": job_id}))


@app.delete("/api/devices/{device_id}/jobs")
async def relay_clear_jobs(device_id: str, username_lower: str = Depends(get_current_user)):
    agent = _get_user_agent(username_lower, device_id)
    return _unwrap_rpc(await agent.call_rpc("clear_jobs", {}))
