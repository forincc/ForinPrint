import ctypes
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .config import APP_NAME, DATA_DIR

if os.name == "nt":
    from ctypes import wintypes
    import winreg
else:
    wintypes = None  # type: ignore
    winreg = None  # type: ignore

logger = logging.getLogger(APP_NAME)

FIREWALL_RULE_NAME = "ForinPrint Print Server"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = APP_NAME
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_HIDE = 0
SW_SHOWNORMAL = 1
ASFW_ANY = 0xFFFFFFFF
COINIT_APARTMENTTHREADED = 0x2
ERROR_CANCELLED = 1223
INFINITE_WAIT_MS = 15000
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


if os.name == "nt":
    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]
else:
    _SHELLEXECUTEINFOW = None  # type: ignore

_SINGLE_INSTANCE_HANDLE = None


def show_error_dialog(title: str, message: str) -> None:
    """在无控制台 Windows 环境下弹出友好错误提示框"""
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
            return
        except Exception:
            pass
    if sys.stderr is not None:
        print(f"[{title}] {message}", file=sys.stderr)


def acquire_single_instance_lock() -> bool:
    """
    Windows 下基于命名互斥锁防止重复启动多个 ForinPrint 实例。
    返回 True 表示当前是唯一主实例；False 表示已有实例在运行。
    """
    global _SINGLE_INSTANCE_HANDLE
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, f"Local\\{APP_NAME}_SingleInstance")
        if not handle:
            return True
        last_err = kernel32.GetLastError()
        if last_err == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        _SINGLE_INSTANCE_HANDLE = handle
        return True
    except Exception:
        return True


def release_single_instance_lock() -> None:
    global _SINGLE_INSTANCE_HANDLE
    if os.name == "nt" and _SINGLE_INSTANCE_HANDLE:
        try:
            ctypes.windll.kernel32.CloseHandle(_SINGLE_INSTANCE_HANDLE)
        except Exception:
            pass
        _SINGLE_INSTANCE_HANDLE = None


# ==================== 1. 开机自启（winreg，免管理员权限） ====================


def _legacy_startup_lnk() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / f"{APP_NAME}.lnk"


def _build_autostart_command() -> str:
    if getattr(sys, "frozen", False):
        exe_path = str(Path(sys.executable).resolve())
        return f'"{exe_path}" --minimized'

    root = Path(__file__).resolve().parent.parent
    script = str((root / "run_server.py").resolve())
    py_exe = Path(sys.executable).resolve()
    pythonw = py_exe.with_name("pythonw.exe")
    runner = str(pythonw if pythonw.exists() else py_exe)
    return f'"{runner}" "{script}" --minimized'


def is_autostart_enabled() -> bool:
    if os.name != "nt" or winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            if isinstance(val, str) and val.strip():
                return True
    except FileNotFoundError:
        pass
    except OSError:
        pass
    return _legacy_startup_lnk().exists()


def set_autostart(enabled: bool) -> bool:
    if os.name != "nt" or winreg is None:
        raise RuntimeError("开机自启设置仅支持 Windows 系统")

    # 清理旧版 Startup 快捷方式，避免重复启动
    lnk = _legacy_startup_lnk()
    if lnk.exists():
        try:
            lnk.unlink()
        except OSError:
            pass

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            cmd = _build_autostart_command()
            winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
            logger.info("已开启开机自启: %s", cmd)
        else:
            try:
                winreg.DeleteValue(key, RUN_REG_NAME)
                logger.info("已关闭开机自启")
            except FileNotFoundError:
                pass
    return is_autostart_enabled()


# ==================== 2. Windows 防火墙状态检测与一键放行 ====================


def _firewall_rule_name_for_port(port: int) -> str:
    # 使用无空格、无括号的纯 ASCII 规则名，彻底避免 netsh 命令行转义与解析差异
    return f"{APP_NAME}_TCP_{int(port)}"


def _netsh_exe() -> str:
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = Path(sys_root) / "System32" / "netsh.exe"
    return str(candidate) if candidate.is_file() else "netsh.exe"


def _is_user_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _decode_win_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    for enc in ("gbk", "utf-8", "mbcs"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def _ports_spec_contains(spec: Optional[str], port: int) -> bool:
    """判断防火墙规则的 LocalPorts 字符串（如 '8899'、'8890-8900'、'*'）是否包含目标端口"""
    if not spec:
        return False
    cleaned = str(spec).strip()
    if cleaned == "*" or cleaned.lower() == "any":
        return True
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            try:
                lo, hi = token.split("-", 1)
                if int(lo) <= port <= int(hi):
                    return True
            except ValueError:
                continue
        else:
            try:
                if int(token) == port:
                    return True
            except ValueError:
                continue
    return False


def _inspect_firewall_com(port: int) -> Optional[Dict[str, Any]]:
    """
    通过 Windows 原生 COM (HNetCfg.FwPolicy2) 免管理员权限精确查询：
    1. Windows 防火墙当前是否开启（域/专用/公用任意开启即为 True）；
    2. 是否已有生效的 TCP 入站放行规则覆盖目标端口或当前 exe。
    """
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None

    pythoncom.CoInitialize()
    fw = None
    rule = None
    try:
        fw = win32com.client.Dispatch("HNetCfg.FwPolicy2")
        any_enabled = False
        for profile_id in (1, 2, 4):  # 1=Domain, 2=Private, 4=Public
            try:
                if bool(fw.FirewallEnabled(profile_id)):
                    any_enabled = True
            except Exception:
                continue

        if not any_enabled:
            return {
                "firewall_enabled": False,
                "allowed": True,
                "reason": "Windows 防火墙当前已关闭（无需额外放行）",
            }

        cur_exe = str(Path(sys.executable).resolve()).lower() if getattr(sys, "frozen", False) else ""
        port_num = int(port)
        for rule in fw.Rules:
            try:
                if not getattr(rule, "Enabled", False):
                    continue
                # Direction: 1 = NET_FW_RULE_DIR_IN, Action: 1 = NET_FW_ACTION_ALLOW
                if getattr(rule, "Direction", 0) != 1 or getattr(rule, "Action", 0) != 1:
                    continue
                # Protocol: 6 = TCP, 256 = ANY
                proto = getattr(rule, "Protocol", 0)
                if proto not in (6, 256):
                    continue
                local_ports = getattr(rule, "LocalPorts", "") or ""
                app_name = (getattr(rule, "ApplicationName", "") or "").lower()
                if _ports_spec_contains(local_ports, port_num):
                    return {
                        "firewall_enabled": True,
                        "allowed": True,
                        "reason": f"防火墙已放行 TCP {port_num} 端口",
                    }
                if cur_exe and app_name and app_name == cur_exe and (not local_ports or local_ports == "*"):
                    return {
                        "firewall_enabled": True,
                        "allowed": True,
                        "reason": "防火墙已放行 ForinPrint 程序",
                    }
            except Exception:
                continue

        return {
            "firewall_enabled": True,
            "allowed": False,
            "reason": f"Windows 防火墙尚未放行 TCP {port_num} 端口",
        }
    except Exception as exc:
        logger.debug("COM 查询防火墙状态失败，回退 netsh: %s", exc)
        return None
    finally:
        rule = None
        fw = None
        pythoncom.CoUninitialize()


def _query_firewall_rule_netsh(rule_name: str, port: int) -> bool:
    try:
        res = subprocess.run(
            [_netsh_exe(), "advfirewall", "firewall", "show", "rule", f"name={rule_name}"],
            capture_output=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            return False
        text = _decode_win_bytes(res.stdout or b"")
        if not text:
            return False
        has_port = bool(re.search(rf"(?<!\d){int(port)}(?!\d)", text))
        has_enabled = ("是" in text) or ("Yes" in text)
        return has_port and has_enabled
    except Exception:
        return False


def get_firewall_status(port: int) -> Dict[str, Any]:
    """返回详细的防火墙状态信息（兼容防火墙关闭、COM 精确查询与 netsh 兜底）"""
    if os.name != "nt":
        return {"firewall_enabled": False, "allowed": True, "reason": "非 Windows 系统无需配置"}

    com_res = _inspect_firewall_com(port)
    if com_res is not None:
        return com_res

    allowed = (
        _query_firewall_rule_netsh(_firewall_rule_name_for_port(port), port)
        or _query_firewall_rule_netsh(f"{FIREWALL_RULE_NAME} (TCP {int(port)})", port)
        or _query_firewall_rule_netsh(FIREWALL_RULE_NAME, port)
    )
    return {
        "firewall_enabled": True,
        "allowed": allowed,
        "reason": f"防火墙已放行 TCP {int(port)} 端口" if allowed else f"Windows 防火墙尚未放行 TCP {int(port)} 端口",
    }


def check_firewall_allowed(port: int) -> bool:
    """免管理员权限检测防火墙是否已放行（或防火墙本身已关闭）"""
    return bool(get_firewall_status(port)["allowed"])


def build_manual_firewall_command(port: int) -> str:
    rule_name = _firewall_rule_name_for_port(port)
    return (
        f"netsh advfirewall firewall add rule name={rule_name} "
        f"dir=in action=allow protocol=TCP localport={int(port)} profile=any"
    )


def _run_elevated_netsh_lines(commands: list[str]) -> tuple[Optional[int], str]:
    """以最小打扰方式提权静默执行 netsh 命令并捕获退出码与输出"""
    import tempfile

    tmp_dir = Path(tempfile.gettempdir())
    uid = f"{os.getpid()}_{int(time.time() * 1000)}"
    bat_file = tmp_dir / f"forinprint_fw_{uid}.bat"
    out_file = tmp_dir / f"forinprint_fw_{uid}.txt"
    rc_file = tmp_dir / f"forinprint_fw_{uid}.rc"

    bat_lines = [
        "@echo off",
        "chcp 65001 >nul",
        *commands[:-1],
        f'{commands[-1]} > "{out_file}" 2>&1',
        f'echo %errorlevel%> "{rc_file}"',
    ]
    bat_file.write_bytes(("\r\n".join(bat_lines) + "\r\n").encode("utf-8"))

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32

    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    com_hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    com_inited = com_hr in (0, 1)
    netsh_rc: Optional[int] = None
    netsh_output = ""
    try:
        try:
            user32.AllowSetForegroundWindow(ASFW_ANY)
        except Exception:
            pass

        sei = _SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.hwnd = None
        sei.lpVerb = "runas"
        sei.lpFile = str(bat_file)
        sei.lpParameters = None
        sei.lpDirectory = str(tmp_dir)
        sei.nShow = SW_HIDE

        ok = shell32.ShellExecuteExW(ctypes.byref(sei))
        if not ok:
            err_code = ctypes.get_last_error() or kernel32.GetLastError()
            if err_code == ERROR_CANCELLED:
                raise RuntimeError("您取消了管理员授权，操作未执行")
            raise RuntimeError(f"无法请求管理员权限（错误码 {err_code}）")

        if sei.hProcess:
            try:
                kernel32.WaitForSingleObject(sei.hProcess, INFINITE_WAIT_MS)
            finally:
                kernel32.CloseHandle(sei.hProcess)

        if rc_file.exists():
            try:
                netsh_rc = int(rc_file.read_text(encoding="ascii", errors="ignore").strip())
            except ValueError:
                netsh_rc = None
        if out_file.exists():
            netsh_output = _decode_win_bytes(out_file.read_bytes()).strip()
        return netsh_rc, netsh_output
    finally:
        if com_inited:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass
        for f in (bat_file, out_file, rc_file):
            try:
                if f.exists():
                    f.unlink()
            except OSError:
                pass


def request_firewall_allow(port: int) -> Dict[str, Any]:
    """
    开启防火墙放行：
    - 若系统防火墙当前已关闭：无需任何操作，直接返回；
    - 若系统防火墙已开启且未放行：自动后台静默添加放行规则。
    """
    if os.name != "nt":
        return {"firewall_enabled": False, "allowed": True, "reason": "非 Windows 系统无需配置"}

    port_num = int(port)
    st = get_firewall_status(port_num)
    if not st["firewall_enabled"] or st["allowed"]:
        return st

    rule_name = _firewall_rule_name_for_port(port_num)
    netsh_path = _netsh_exe()

    if _is_user_admin():
        subprocess.run(
            [netsh_path, "advfirewall", "firewall", "delete", "rule", f"name={rule_name}"],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        res = subprocess.run(
            [
                netsh_path,
                "advfirewall",
                "firewall",
                "add",
                "rule",
                f"name={rule_name}",
                "dir=in",
                "action=allow",
                "protocol=TCP",
                f"localport={port_num}",
                "profile=any",
            ],
            capture_output=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (_decode_win_bytes(res.stdout) + " " + _decode_win_bytes(res.stderr)).strip()
        if res.returncode != 0:
            logger.error("添加防火墙规则失败 (rc=%s): %s", res.returncode, out)
            raise RuntimeError(f"防火墙放行失败：{out or f'错误码 {res.returncode}'}")
        logger.info("已静默添加防火墙放行规则 (TCP %s)", port_num)
        return get_firewall_status(port_num)

    netsh_rc, netsh_output = _run_elevated_netsh_lines(
        [
            f'"{netsh_path}" advfirewall firewall delete rule name={rule_name} >nul 2>&1',
            (
                f'"{netsh_path}" advfirewall firewall add rule name={rule_name} '
                f"dir=in action=allow protocol=TCP localport={port_num} profile=any"
            ),
        ]
    )
    logger.info("后台执行防火墙放行完成 (TCP %s, rc=%s, out=%s)", port_num, netsh_rc, netsh_output)
    if netsh_rc is not None and netsh_rc != 0:
        raise RuntimeError(f"防火墙放行失败：{netsh_output or f'错误码 {netsh_rc}'}")

    for _ in range(3):
        cur = get_firewall_status(port_num)
        if cur["allowed"]:
            return cur
        time.sleep(0.25)

    if netsh_rc == 0:
        return {"firewall_enabled": True, "allowed": True, "reason": f"防火墙已放行 TCP {port_num} 端口"}
    raise RuntimeError(f"防火墙放行未能生效{f'（{netsh_output}）' if netsh_output else ''}")


def request_firewall_revoke(port: int) -> Dict[str, Any]:
    """
    关闭防火墙放行：
    - 若系统防火墙已关闭，或不存在 ForinPrint 添加的规则：无需任何系统操作，直接返回；
    - 否则静默移除 ForinPrint 创建的入站规则。
    """
    if os.name != "nt":
        return {"firewall_enabled": False, "allowed": True, "reason": "非 Windows 系统无需配置"}

    port_num = int(port)
    st = get_firewall_status(port_num)
    if not st["firewall_enabled"]:
        return st

    rule_name = _firewall_rule_name_for_port(port_num)
    has_own_rule = (
        _query_firewall_rule_netsh(rule_name, port_num)
        or _query_firewall_rule_netsh(f"{FIREWALL_RULE_NAME} (TCP {port_num})", port_num)
        or _query_firewall_rule_netsh(FIREWALL_RULE_NAME, port_num)
    )
    if not has_own_rule:
        return st

    netsh_path = _netsh_exe()
    targets = [rule_name, f"{FIREWALL_RULE_NAME} (TCP {port_num})", FIREWALL_RULE_NAME]
    if _is_user_admin():
        for name in targets:
            subprocess.run(
                [netsh_path, "advfirewall", "firewall", "delete", "rule", f"name={name}"],
                capture_output=True,
                timeout=10,
                creationflags=CREATE_NO_WINDOW,
            )
        logger.info("已静默移除防火墙放行规则 (TCP %s)", port_num)
        return get_firewall_status(port_num)

    cmds = [f'"{netsh_path}" advfirewall firewall delete rule name="{name}" >nul 2>&1' for name in targets[:-1]]
    cmds.append(f'"{netsh_path}" advfirewall firewall delete rule name="{targets[-1]}"')
    _run_elevated_netsh_lines(cmds)
    logger.info("后台移除防火墙放行规则完成 (TCP %s)", port_num)
    return get_firewall_status(port_num)


def open_data_folder() -> None:
    """在系统资源管理器中打开数据与日志目录"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(DATA_DIR))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(DATA_DIR)])
    else:
        subprocess.Popen(["xdg-open", str(DATA_DIR)])


# ==================== 3. Cloudflare 公网穿透全自动管理 ====================


def _persistent_cloudflared_path() -> Path:
    """将自动下载的 cloudflared 存放在用户级持久化缓存目录，升级/重解压绿色版无需重复下载"""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_NAME / "bin" / "cloudflared.exe"
    return DATA_DIR / "bin" / ("cloudflared.exe" if os.name == "nt" else "cloudflared")


_CLOUDFLARED_BIN_CACHE: Optional[str] = None


def find_cloudflared() -> Optional[str]:
    global _CLOUDFLARED_BIN_CACHE
    if _CLOUDFLARED_BIN_CACHE and Path(_CLOUDFLARED_BIN_CACHE).is_file():
        return _CLOUDFLARED_BIN_CACHE

    exe_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else DATA_DIR.parent
    exe_name = "cloudflared.exe" if os.name == "nt" else "cloudflared"

    # 1. 优先使用随绿色包内置的 cloudflared（0 秒即用）及持久缓存目录
    priority_candidates = [
        exe_dir / exe_name,
        _persistent_cloudflared_path(),
        DATA_DIR / "bin" / exe_name,
        DATA_DIR.parent / exe_name,
    ]
    for c in priority_candidates:
        if c.is_file() and c.stat().st_size > 1024 * 1024:
            _CLOUDFLARED_BIN_CACHE = str(c)
            return _CLOUDFLARED_BIN_CACHE

    # 2. 系统 PATH
    found = shutil.which("cloudflared")
    if found:
        _CLOUDFLARED_BIN_CACHE = found
        return found

    # 3. 系统常见安装路径
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
            Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
            Path(local_app) / "Microsoft" / "WinGet" / "Links" / "cloudflared.exe",
        ]
    else:
        candidates = [
            Path("/usr/local/bin/cloudflared"),
            Path("/usr/bin/cloudflared"),
        ]
    for c in candidates:
        if c.is_file():
            _CLOUDFLARED_BIN_CACHE = str(c)
            return _CLOUDFLARED_BIN_CACHE
    return None


def normalize_cloudflared_token(raw: str) -> str:
    """支持用户直接整行粘贴 `cloudflared.exe service install eyJ...`，自动提取其中的 Token"""
    s = (raw or "").strip()
    if not s:
        return ""
    tokens = s.split()
    for tok in reversed(tokens):
        clean = tok.strip('"\'')
        if clean.startswith("eyJ") and len(clean) > 20:
            return clean
    return tokens[-1].strip('"\'')


class CloudflareTunnelManager:
    """后台全自动管理 cloudflared 公网穿透：支持免费临时隧道与自定义域名固定隧道（Token）"""

    URL_PATTERN = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
    RELEASE_BASE = "https://github.com/cloudflare/cloudflared/releases/latest/download"
    DOWNLOAD_URL_AMD64 = f"{RELEASE_BASE}/cloudflared-windows-amd64.exe"
    DOWNLOAD_URL_386 = f"{RELEASE_BASE}/cloudflared-windows-386.exe"

    @classmethod
    def _resolve_download_url(cls) -> str:
        arch = (platform.machine() or "").lower()
        if os.name == "nt":
            is_64 = "64" in arch or sys.maxsize > 2**32
            return cls.DOWNLOAD_URL_AMD64 if is_64 else cls.DOWNLOAD_URL_386
        if arch in ("aarch64", "arm64"):
            return f"{cls.RELEASE_BASE}/cloudflared-linux-arm64"
        if arch in ("armv7l", "armv7", "armhf"):
            return f"{cls.RELEASE_BASE}/cloudflared-linux-armhf"
        if arch.startswith("arm"):
            return f"{cls.RELEASE_BASE}/cloudflared-linux-arm"
        if arch in ("x86_64", "amd64"):
            return f"{cls.RELEASE_BASE}/cloudflared-linux-amd64"
        return f"{cls.RELEASE_BASE}/cloudflared-linux-386"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._cancel_event = threading.Event()
        self._desired_enabled: bool = False
        self._phase: str = "idle"  # idle | downloading | starting | running | error
        self._mode: str = "quick"  # quick | named
        self._progress: int = 0
        self._url: str = ""
        self._error: str = ""

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            proc_alive = self._proc is not None and self._proc.poll() is None
            if not proc_alive and self._proc is not None:
                self._proc = None
                if self._phase in ("running", "starting") and not self._desired_enabled:
                    self._phase = "idle"
                    self._url = ""
            active = self._desired_enabled or proc_alive or self._phase in ("downloading", "starting", "running")
            return {
                "installed": bool(find_cloudflared()),
                "enabled": active and self._phase != "error",
                "running": proc_alive or self._phase in ("downloading", "starting"),
                "mode": self._mode,
                "phase": self._phase,
                "progress": self._progress,
                "starting": self._phase in ("downloading", "starting"),
                "url": self._url if proc_alive else "",
                "error": self._error,
            }

    def start(self, port: int, token: str = "", fixed_url: str = "") -> Dict[str, Any]:
        clean_token = normalize_cloudflared_token(token)
        clean_fixed = (fixed_url or "").strip().rstrip("/")
        mode = "named" if clean_token else "quick"

        with self._lock:
            if self._phase in ("downloading", "starting", "running") and self._desired_enabled:
                return self.get_status()
            self._cancel_event.clear()
            self._desired_enabled = True
            self._mode = mode
            self._url = ""
            self._error = ""
            self._progress = 0
            self._phase = "starting" if find_cloudflared() else "downloading"
            self._worker_thread = threading.Thread(
                target=self._bootstrap_and_run,
                args=(int(port), clean_token, clean_fixed),
                name="ForinPrintTunnelWorker",
                daemon=True,
            )
            self._worker_thread.start()

        if find_cloudflared():
            deadline = time.monotonic() + 3.5
            while time.monotonic() < deadline:
                st = self.get_status()
                if st["phase"] in ("running", "error", "idle"):
                    break
                time.sleep(0.2)
        return self.get_status()

    def _build_ssl_context(self):
        """构建兼容老旧 Win10 的 TLS 校验上下文（融合系统根证书与 certifi 最新权威 CA 根证书）"""
        import ssl

        ctx = ssl.create_default_context()
        try:
            import certifi

            cafile = certifi.where()
            if cafile and Path(cafile).is_file():
                ctx.load_verify_locations(cafile=cafile)
        except Exception:
            pass
        return ctx

    def _download_via_system_curl(self, url: str, tmp_file: Path) -> bool:
        """回退使用系统原生 curl（兼容老旧 Win10 Schannel 及 Linux）"""
        curl_bin = shutil.which("curl.exe") or shutil.which("curl")
        if not curl_bin:
            return False
        extra_kw = {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}
        res = subprocess.run(
            [curl_bin, "-fL", "--silent", "--show-error", "--connect-timeout", "20", "-o", str(tmp_file), url],
            capture_output=True,
            timeout=180,
            **extra_kw,
        )
        return res.returncode == 0 and tmp_file.is_file() and tmp_file.stat().st_size >= 1024 * 1024

    def _download_cloudflared(self) -> str:
        import ssl
        import urllib.error
        import urllib.request

        target = _persistent_cloudflared_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = target.with_name(f"{target.name}.downloading")

        official_url = self._resolve_download_url()
        # 优先尝试国内可用镜像加速，失败自动回退 GitHub 官方直链
        urls = [
            f"https://ghfast.top/{official_url}",
            official_url,
        ]
        ssl_ctx = self._build_ssl_context()
        last_exc: Optional[Exception] = None
        try:
            downloaded_ok = False
            for url in urls:
                if self._cancel_event.is_set():
                    raise RuntimeError("用户已取消开启公网穿透")
                logger.info("本机未找到 cloudflared，尝试下载: %s", url)
                req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/2.0"})
                try:
                    with urllib.request.urlopen(req, timeout=25, context=ssl_ctx) as resp:
                        total_len = int(resp.headers.get("Content-Length") or 0)
                        downloaded = 0
                        with open(tmp_file, "wb") as f:
                            while True:
                                if self._cancel_event.is_set():
                                    raise RuntimeError("用户已取消开启公网穿透")
                                chunk = resp.read(256 * 1024)
                                if not chunk:
                                    break
                                f.write(chunk)
                                downloaded += len(chunk)
                                if total_len > 0:
                                    pct = min(99, int(downloaded * 100 / total_len))
                                    with self._lock:
                                        self._progress = pct
                    if tmp_file.is_file() and tmp_file.stat().st_size >= 1024 * 1024:
                        downloaded_ok = True
                        break
                except (ssl.SSLError, urllib.error.URLError, TimeoutError, OSError) as exc:
                    last_exc = exc
                    logger.warning("下载源异常 (%s)，尝试下一方案: %s", url, exc)
                    continue

            if not downloaded_ok:
                if self._cancel_event.is_set():
                    raise RuntimeError("用户已取消开启公网穿透")
                if not self._download_via_system_curl(official_url, tmp_file):
                    raise last_exc or RuntimeError("无法下载 cloudflared 组件")

            if tmp_file.stat().st_size < 1024 * 1024:
                raise RuntimeError("下载的穿透组件文件不完整")
            tmp_file.replace(target)
            if os.name != "nt":
                try:
                    os.chmod(target, 0o755)
                except OSError:
                    pass
            with self._lock:
                self._progress = 100
            logger.info("cloudflared 自动下载完成: %s", target)
            return str(target)
        except Exception:
            try:
                if tmp_file.exists():
                    tmp_file.unlink()
            except OSError:
                pass
            raise

    def _bootstrap_and_run(self, port: int, token: str, fixed_url: str) -> None:
        retry_delay = 3
        while not self._cancel_event.is_set():
            try:
                binary = find_cloudflared()
                if not binary:
                    with self._lock:
                        self._phase = "downloading"
                        self._progress = 1
                        self._error = ""
                    binary = self._download_cloudflared()

                if os.name != "nt":
                    try:
                        os.chmod(binary, 0o755)
                    except OSError:
                        pass

                if self._cancel_event.is_set():
                    return

                # 强制 --edge-ip-version 4（避开国内家宽常见的 IPv6 半通/丢包）+ --protocol http2 + 更高内部重试次数
                if token:
                    cmd = [
                        binary,
                        "tunnel",
                        "--no-autoupdate",
                        "--edge-ip-version",
                        "4",
                        "--protocol",
                        "http2",
                        "--retries",
                        "10",
                        "run",
                        "--token",
                        token,
                    ]
                else:
                    cmd = [
                        binary,
                        "tunnel",
                        "--no-autoupdate",
                        "--edge-ip-version",
                        "4",
                        "--protocol",
                        "http2",
                        "--retries",
                        "10",
                        "--url",
                        f"http://127.0.0.1:{port}",
                    ]

                with self._lock:
                    self._phase = "starting"
                    self._url = ""
                    self._error = ""
                    popen_kw = {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        **popen_kw,
                    )
                    self._proc = proc

                connected_once, fatal_error = self._watch_output(
                    proc, is_named=bool(token), fixed_url=fixed_url
                )
                if fatal_error:
                    logger.error("公网穿透致命错误，停止重试: %s", fatal_error)
                    with self._lock:
                        self._desired_enabled = False
                        self._phase = "error"
                        self._error = fatal_error
                    return
                if connected_once:
                    retry_delay = 3
            except Exception as exc:
                if self._cancel_event.is_set():
                    return
                logger.warning("公网穿透运行异常，将在 %s 秒后自动重试: %s", retry_delay, exc)
                with self._lock:
                    self._phase = "starting"
                    self._error = f"网络连接异常，{retry_delay} 秒后自动重连：{exc}"

            if self._cancel_event.is_set():
                return

            with self._lock:
                if self._phase != "downloading":
                    self._phase = "starting"
                    if not self._error:
                        self._error = f"隧道连接断开，{retry_delay} 秒后自动重连..."
            logger.info("公网穿透已断开，%s 秒后自动重连...", retry_delay)
            self._cancel_event.wait(retry_delay)
            retry_delay = min(10, retry_delay + 2)

    def _watch_output(
        self, proc: subprocess.Popen, is_named: bool = False, fixed_url: str = ""
    ) -> Tuple[bool, str]:
        connected_once = False
        fatal_error = ""
        last_err_line = ""
        last_any_line = ""
        active_conns = set()
        conn_idx_re = re.compile(r"connindex=(\d+)", re.IGNORECASE)
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if self._cancel_event.is_set():
                    break
                line = raw_line.decode("utf-8", errors="ignore").strip()
                if not line:
                    continue
                last_any_line = line[:160]
                low = line.lower()

                # 记录关键日志便于排错（隐藏 Token）
                if any(k in low for k in (" err ", "error=", "failed", "invalid", "unauthorized", "registered", "unregister")):
                    logger.info("[cloudflared] %s", line[:240])

                if any(
                    k in low
                    for k in (
                        "tunnel token is not valid",
                        "invalid token",
                        "failed to parse tunnel token",
                        "unauthorized",
                    )
                ):
                    fatal_error = "固定隧道 Token 无效，请重新粘贴 eyJ... 开头的 Tunnel Token 并保存"
                    continue

                if " err " in low or "error=" in low or "failed to dial" in low or "timeout" in low:
                    last_err_line = line[:160]

                if is_named:
                    m_idx = conn_idx_re.search(line)
                    idx_key = m_idx.group(1) if m_idx else "0"
                    if "registered tunnel connection" in low or "connection registered" in low:
                        connected_once = True
                        active_conns.add(idx_key)
                        with self._lock:
                            self._phase = "running"
                            self._url = fixed_url
                            self._error = ""
                        logger.info("Cloudflare 固定隧道已连接 (%s)", fixed_url or "未填固定域名")
                    elif any(
                        k in low
                        for k in (
                            "unregistering connection",
                            "unregistered tunnel connection",
                            "serve tunnel error",
                            "lost connection",
                            "connection terminated",
                            "retrying connection",
                            "failed to serve",
                        )
                    ):
                        active_conns.discard(idx_key)
                        if not active_conns:
                            with self._lock:
                                if self._phase == "running":
                                    self._phase = "starting"
                                    self._error = "网络波动，正在自动重连公网隧道..."
                else:
                    match = self.URL_PATTERN.search(line)
                    if match:
                        connected_once = True
                        url = match.group(0)
                        with self._lock:
                            self._url = url
                            self._phase = "running"
                            self._error = ""
                        logger.info("Cloudflare 临时公网穿透已就绪: %s", url)
                    elif any(
                        k in low
                        for k in (
                            "unregistering connection",
                            "unregistered tunnel connection",
                            "serve tunnel error",
                            "lost connection",
                            "retrying connection",
                        )
                    ):
                        with self._lock:
                            if self._phase == "running":
                                self._phase = "starting"
                                self._error = "网络波动，正在自动重连公网隧道..."
        except Exception as exc:
            if not self._cancel_event.is_set():
                last_err_line = str(exc)
        finally:
            rc = proc.poll()
            if rc is None:
                try:
                    rc = proc.wait(timeout=1.0)
                except Exception:
                    rc = proc.poll()
            if rc not in (None, 0) and not self._cancel_event.is_set():
                logger.warning(
                    "cloudflared 进程退出 (rc=%s, last_err=%s, last_line=%s)",
                    rc,
                    last_err_line,
                    last_any_line,
                )
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    self._url = ""
                    if not fatal_error:
                        detail = last_err_line or last_any_line
                        if detail:
                            self._error = f"连接异常 (rc={rc})，正在重试：{detail}"
                        elif rc not in (None, 0):
                            self._error = f"cloudflared 异常退出 (退出码 {rc})，请检查架构版本或日志"
        return connected_once, fatal_error

    def stop(self) -> Dict[str, Any]:
        self._cancel_event.set()
        with self._lock:
            proc = self._proc
            self._proc = None
            self._desired_enabled = False
            self._phase = "idle"
            self._progress = 0
            self._url = ""
            self._error = ""

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            logger.info("已关闭 Cloudflare 公网穿透")
        return self.get_status()


tunnel_manager = CloudflareTunnelManager()


class SystemAwakeKeeper:
    """
    防止 Windows 在锁屏/空闲后自动进入睡眠导致网卡断开、Cloudflare 隧道掉线。
    仅设置 ES_SYSTEM_REQUIRED（不阻止锁屏与显示器息屏省电），无需管理员权限，退出时自动恢复。
    """

    def __init__(self) -> None:
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _apply_state(self, flags: int) -> bool:
        if os.name != "nt":
            return False
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
            kernel32.SetThreadExecutionState.restype = wintypes.DWORD
            return bool(kernel32.SetThreadExecutionState(flags))
        except Exception:
            return False

    def start(self) -> None:
        if os.name != "nt":
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="ForinPrintAwakeKeeper", daemon=True)
        self._thread.start()
        logger.info("已开启防系统睡眠保活（允许锁屏与息屏，防止锁屏后断网掉线）")

    def _loop(self) -> None:
        # 必须在调用线程上持续维护 ES_CONTINUOUS，并每 60 秒续期一次
        self._apply_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        while not self._stop_event.wait(60.0):
            self._apply_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        self._apply_state(ES_CONTINUOUS)

    def stop(self) -> None:
        if os.name != "nt":
            return
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)


awake_keeper = SystemAwakeKeeper()
