import json
import os
import platform
import secrets
import socket
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List

APP_NAME = "ForinPrint"

if getattr(sys, "frozen", False):
    # PyInstaller 独立打包运行：静态资源在 _MEIPASS，用户配置与上传数据存放在 exe 同级或 AppData 目录
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    exe_dir = Path(sys.executable).resolve().parent
    # 若安装在 Program Files 等只读目录，自动将 data 写入 %APPDATA%\ForinPrint
    if os.name == "nt" and not os.access(str(exe_dir), os.W_OK):
        appdata = os.environ.get("APPDATA") or str(Path.home())
        BASE_DIR = Path(appdata) / APP_NAME
    else:
        BASE_DIR = exe_dir
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = BASE_DIR

DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
CONFIG_FILE = DATA_DIR / "config.json"
JOBS_FILE = DATA_DIR / "jobs.json"
WEB_DIR = BUNDLE_DIR / "web"

LAN_DISCOVERY_PORT = 18899

DEFAULT_CONFIG: Dict[str, Any] = {
    "host": "0.0.0.0",
    "port": 8899,
    "pin": "",
    "secret_key": "",
    "device_id": "",
    "device_name": "",
    # 账号绑定与云中继配置
    "cloud_server_url": "",
    "account_username": "",
    "account_token": "",
    "account_password_hash": "",  # 纯局域网自动发现模式下的账号口令哈希
    "lan_discovery_enabled": True,
    # 默认打印参数
    "default_printer": "",
    "default_dpi": 300,
    "default_grayscale": True,
    "default_margin_top_mm": 10.0,
    "default_margin_bottom_mm": 10.0,
    "default_margin_left_mm": 10.0,
    "default_margin_right_mm": 10.0,
    "max_upload_mb": 50,
    # 自动监控文件夹
    "watch_folder_enabled": False,
    "watch_folder_path": "",
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def clamp_margin_mm(value: Any, default: float = 10.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return round(max(0.0, min(80.0, v)), 1)


def load_config() -> Dict[str, Any]:
    ensure_dirs()
    cfg = DEFAULT_CONFIG.copy()
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass

    dirty = False
    if not cfg.get("secret_key"):
        cfg["secret_key"] = secrets.token_hex(24)
        dirty = True
    if not cfg.get("device_id"):
        cfg["device_id"] = uuid.uuid4().hex[:16]
        dirty = True
    if not cfg.get("device_name"):
        cfg["device_name"] = platform.node() or "ForinPrint-PC"
        dirty = True

    if dirty:
        save_config(cfg)

    # 环境变量覆盖
    env_port = os.environ.get("FORINPRINT_PORT")
    if env_port:
        try:
            cfg["port"] = int(env_port)
        except ValueError:
            pass
    env_pin = os.environ.get("FORINPRINT_PIN")
    if env_pin:
        cfg["pin"] = env_pin
    env_cloud = os.environ.get("FORINPRINT_CLOUD_URL")
    if env_cloud is not None and env_cloud.strip():
        cfg["cloud_server_url"] = env_cloud.strip().rstrip("/")

    return cfg


def save_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    ensure_dirs()
    clean = DEFAULT_CONFIG.copy()
    clean.update(cfg)
    if not clean.get("secret_key"):
        clean["secret_key"] = secrets.token_hex(24)
    if not clean.get("device_id"):
        clean["device_id"] = uuid.uuid4().hex[:16]
    if not clean.get("device_name"):
        clean["device_name"] = platform.node() or "ForinPrint-PC"
    clean["default_margin_top_mm"] = clamp_margin_mm(clean.get("default_margin_top_mm", 10.0))
    clean["default_margin_bottom_mm"] = clamp_margin_mm(clean.get("default_margin_bottom_mm", 10.0))
    clean["default_margin_left_mm"] = clamp_margin_mm(clean.get("default_margin_left_mm", 10.0))
    clean["default_margin_right_mm"] = clamp_margin_mm(clean.get("default_margin_right_mm", 10.0))

    CONFIG_FILE.write_text(
        json.dumps(clean, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return clean


def get_lan_ips() -> List[str]:
    """获取本机所有可用的局域网 IPv4 地址（优先返回活跃路由对应的 IP）"""
    ips: List[str] = []

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        primary_ip = s.getsockname()[0]
        s.close()
        if primary_ip and not primary_ip.startswith("127."):
            ips.append(primary_ip)
    except Exception:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass

    if not ips:
        ips.append("127.0.0.1")
    return ips
