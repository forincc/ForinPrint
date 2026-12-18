import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_NAME = "ForinPrint"


def _is_protected_windows_dir(path: Path) -> bool:
    """判断路径是否位于 Windows 受保护的系统目录（如 Program Files / Windows）"""
    if os.name != "nt":
        return False
    try:
        norm_target = os.path.normcase(os.path.abspath(str(path)))
    except Exception:
        return False

    protected_roots = []
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "SystemRoot", "WINDIR"):
        val = os.environ.get(env_key)
        if val:
            protected_roots.append(val)

    for root in protected_roots:
        try:
            norm_root = os.path.normcase(os.path.abspath(root))
            if os.path.commonpath([norm_target, norm_root]) == norm_root:
                return True
        except ValueError:
            continue
    return False


def _is_dir_writable(path: Path) -> bool:
    """
    真实探测目录是否具备创建子目录与写入文件的权限。
    Windows 下 os.access(dir, os.W_OK) 不检查 NTFS ACL，且 tempfile.TemporaryDirectory
    在遇到 PermissionError 时会重试 10000 次，因此直接单次创建并清理临时目录。
    """
    probe_dir: Optional[Path] = None
    try:
        if not path.exists() or not path.is_dir():
            return False
        probe_dir = path / f".forinprint_probe_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        probe_dir.mkdir(exist_ok=False)
        probe_file = probe_dir / "probe.tmp"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        probe_dir.rmdir()
        probe_dir = None
        return True
    except OSError:
        return False
    finally:
        if probe_dir is not None and probe_dir.exists():
            try:
                shutil.rmtree(probe_dir, ignore_errors=True)
            except OSError:
                pass


def _can_use_base_dir(base_dir: Path) -> bool:
    data_dir = base_dir / "data"
    if data_dir.exists():
        return _is_dir_writable(data_dir)
    return _is_dir_writable(base_dir)


def _get_user_data_base_dir() -> Path:
    candidates: List[Path] = []
    if os.name == "nt":
        for env_key in ("APPDATA", "LOCALAPPDATA"):
            val = os.environ.get(env_key)
            if val:
                candidates.append(Path(val) / APP_NAME)
        candidates.append(Path.home() / APP_NAME)
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        if xdg:
            candidates.append(Path(xdg) / APP_NAME)
        candidates.append(Path.home() / ".local" / "share" / APP_NAME)
        candidates.append(Path.home() / f".{APP_NAME.lower()}")

    candidates.append(Path(tempfile.gettempdir()) / APP_NAME)

    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            if _can_use_base_dir(candidate):
                return candidate
        except OSError:
            continue

    return candidates[0]


def _migrate_legacy_config_if_needed(src_base: Path, dst_base: Path) -> None:
    try:
        if src_base.resolve() == dst_base.resolve():
            return
        old_cfg = src_base / "data" / "config.json"
        new_cfg = dst_base / "data" / "config.json"
        if old_cfg.is_file() and not new_cfg.exists():
            new_cfg.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(old_cfg), str(new_cfg))
    except OSError:
        pass


if getattr(sys, "frozen", False):
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    exe_dir = Path(sys.executable).resolve().parent
    if _is_protected_windows_dir(exe_dir) or not _can_use_base_dir(exe_dir):
        BASE_DIR = _get_user_data_base_dir()
        _migrate_legacy_config_if_needed(exe_dir, BASE_DIR)
    else:
        BASE_DIR = exe_dir
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = BASE_DIR

_env_data_dir = (os.environ.get("FORINPRINT_DATA_DIR") or "").strip()
DATA_DIR = Path(_env_data_dir).expanduser().resolve() if _env_data_dir else (BASE_DIR / "data")
UPLOAD_DIR = DATA_DIR / "uploads"
CONFIG_FILE = DATA_DIR / "config.json"
JOBS_FILE = DATA_DIR / "jobs.json"
LOG_FILE = DATA_DIR / "forinprint.log"
WEB_DIR = BUNDLE_DIR / "web"

_ACTIVE_PORT: Optional[int] = None


def set_active_port(port: int) -> None:
    """记录当前服务实际监听的端口（用于端口冲突自动顺延时同步全局地址/二维码/防火墙）"""
    global _ACTIVE_PORT
    _ACTIVE_PORT = int(port)


def get_active_port(cfg: Optional[Dict[str, Any]] = None) -> int:
    if _ACTIVE_PORT is not None:
        return _ACTIVE_PORT
    data = cfg if cfg is not None else load_config()
    return int(data.get("port", 8899))

DEFAULT_CONFIG: Dict[str, Any] = {
    "host": "0.0.0.0",
    "port": 8899,
    "pin": "",
    "secret_key": "",
    "default_printer": "",
    "default_resolution": "",
    "default_dpi": 300,
    "default_grayscale": True,
    "default_margin_top_mm": 0.0,
    "default_margin_bottom_mm": 0.0,
    "default_margin_left_mm": 0.0,
    "default_margin_right_mm": 0.0,
    "max_upload_mb": 50,
    "watch_folder_enabled": False,
    "watch_folder_path": "",
    "public_url": "",
    "cloudflared_token": "",
    "firewall_auto_allow": False,
    "tunnel_enabled": False,
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def setup_logging(console: bool = False) -> logging.Logger:
    """配置滚动文件日志，确保无黑框模式下所有启动与运行日志可追溯"""
    ensure_dirs()
    logger = logging.getLogger(APP_NAME)
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    try:
        fh = RotatingFileHandler(
            str(LOG_FILE),
            maxBytes=2 * 1024 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except OSError:
        pass

    if console and sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(sh)

    return logger


def clamp_margin_mm(value: Any, default: float = 10.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return round(max(0.0, min(80.0, v)), 1)


_CONFIG_LOCK = threading.Lock()
_CONFIG_CACHE_DATA: Optional[Dict[str, Any]] = None
_CONFIG_CACHE_MTIME: int = -1

_LAN_IPS_LOCK = threading.Lock()
_LAN_IPS_CACHE: List[str] = []
_LAN_IPS_TS: float = 0.0
_LAN_IPS_TTL: float = 30.0


def load_config() -> Dict[str, Any]:
    global _CONFIG_CACHE_DATA, _CONFIG_CACHE_MTIME
    ensure_dirs()
    try:
        mtime = CONFIG_FILE.stat().st_mtime_ns if CONFIG_FILE.exists() else 0
    except OSError:
        mtime = 0

    with _CONFIG_LOCK:
        if _CONFIG_CACHE_DATA is not None and _CONFIG_CACHE_MTIME == mtime:
            return dict(_CONFIG_CACHE_DATA)

    cfg = DEFAULT_CONFIG.copy()
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass

    if not cfg.get("secret_key"):
        cfg["secret_key"] = secrets.token_hex(24)
        save_config(cfg)

    env_port = os.environ.get("FORINPRINT_PORT") or os.environ.get("RPS_PORT")
    if env_port:
        try:
            cfg["port"] = int(env_port)
        except ValueError:
            pass
    env_pin = os.environ.get("FORINPRINT_PIN") or os.environ.get("RPS_PIN")
    if env_pin:
        cfg["pin"] = env_pin

    with _CONFIG_LOCK:
        try:
            _CONFIG_CACHE_MTIME = CONFIG_FILE.stat().st_mtime_ns if CONFIG_FILE.exists() else 0
        except OSError:
            _CONFIG_CACHE_MTIME = mtime
        _CONFIG_CACHE_DATA = dict(cfg)

    return cfg


def save_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    global _CONFIG_CACHE_DATA, _CONFIG_CACHE_MTIME
    ensure_dirs()
    clean = DEFAULT_CONFIG.copy()
    clean.update(cfg)
    if not clean.get("secret_key"):
        clean["secret_key"] = secrets.token_hex(24)
    clean["default_margin_top_mm"] = clamp_margin_mm(clean.get("default_margin_top_mm", 0.0))
    clean["default_margin_bottom_mm"] = clamp_margin_mm(clean.get("default_margin_bottom_mm", 0.0))
    clean["default_margin_left_mm"] = clamp_margin_mm(clean.get("default_margin_left_mm", 0.0))
    clean["default_margin_right_mm"] = clamp_margin_mm(clean.get("default_margin_right_mm", 0.0))

    CONFIG_FILE.write_text(
        json.dumps(clean, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    with _CONFIG_LOCK:
        _CONFIG_CACHE_DATA = None
        _CONFIG_CACHE_MTIME = -1
    return clean


def _linux_local_ipv4s() -> List[str]:
    """Linux 下直接通过内核 ip 命令读取本机 IPv4，绝不触发主机名 DNS 解析阻塞"""
    ip_bin = shutil.which("ip")
    if not ip_bin:
        return []
    try:
        proc = subprocess.run(
            [ip_bin, "-4", "-o", "addr", "show", "scope", "global"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=1.5,
        )
        found: List[str] = []
        for m in re.finditer(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/", proc.stdout or ""):
            addr = m.group(1)
            if addr and not addr.startswith("127.") and not addr.startswith("169.254.") and addr not in found:
                found.append(addr)
        return found
    except Exception:
        return []


def get_lan_ips(force_refresh: bool = False) -> List[str]:
    """获取本机可用的局域网 IPv4 地址（带 30 秒缓存且避免 Linux DNS 超时阻塞）"""
    global _LAN_IPS_CACHE, _LAN_IPS_TS
    now = time.monotonic()
    if not force_refresh:
        with _LAN_IPS_LOCK:
            if _LAN_IPS_CACHE and (now - _LAN_IPS_TS) < _LAN_IPS_TTL:
                return list(_LAN_IPS_CACHE)

    ips: List[str] = []

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("8.8.8.8", 80))
        primary_ip = s.getsockname()[0]
        s.close()
        if primary_ip and not primary_ip.startswith("127."):
            ips.append(primary_ip)
    except Exception:
        pass

    if os.name != "nt":
        for addr in _linux_local_ipv4s():
            if addr not in ips:
                ips.append(addr)
    else:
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

    with _LAN_IPS_LOCK:
        _LAN_IPS_CACHE = list(ips)
        _LAN_IPS_TS = time.monotonic()
    return ips
