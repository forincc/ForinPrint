import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import Optional


class _NullStream:
    """PyInstaller 无控制台模式（console=False）下的安全空输出流，避免 isatty() 报错"""

    encoding = "utf-8"

    def write(self, _data: str) -> int:
        return 0

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


def _ensure_stdio_streams() -> None:
    if sys.stdout is None:
        sys.stdout = _NullStream()
    if sys.stderr is None:
        sys.stderr = _NullStream()


_ensure_stdio_streams()

import qrcode
import uvicorn
from PIL import Image, ImageDraw

try:
    import pystray
except ImportError:
    pystray = None

from server.config import APP_NAME, LOG_FILE, get_active_port, get_lan_ips, load_config, set_active_port, setup_logging
from server.main import app as fastapi_app
from server.printer_engine import list_printers
from server.system_win import (
    acquire_single_instance_lock,
    check_firewall_allowed,
    is_autostart_enabled,
    open_data_folder,
    release_single_instance_lock,
    request_firewall_allow,
    set_autostart,
    show_error_dialog,
    tunnel_manager,
)


def create_tray_icon_image(size: int = 64) -> Image.Image:
    """绘制高清晰度 ForinPrint 系统托盘图标"""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # 圆角主题蓝底
    draw.rounded_rectangle((2, 2, size - 3, size - 3), radius=size // 4, fill=(37, 99, 235, 255))
    # 打印机顶部进纸口
    draw.rounded_rectangle(
        (int(size * 0.27), int(size * 0.16), int(size * 0.73), int(size * 0.38)),
        radius=4,
        fill=(219, 234, 254, 255),
    )
    # 打印机机身
    draw.rounded_rectangle(
        (int(size * 0.14), int(size * 0.32), int(size * 0.86), int(size * 0.64)),
        radius=7,
        fill=(255, 255, 255, 255),
    )
    # 打印机出纸纸张
    draw.rounded_rectangle(
        (int(size * 0.27), int(size * 0.52), int(size * 0.73), int(size * 0.84)),
        radius=4,
        fill=(248, 250, 252, 255),
        outline=(37, 99, 235, 255),
        width=2,
    )
    # 纸面文字线条
    line_y1 = int(size * 0.64)
    line_y2 = int(size * 0.73)
    draw.line((int(size * 0.35), line_y1, int(size * 0.65), line_y1), fill=(148, 163, 184, 255), width=2)
    draw.line((int(size * 0.35), line_y2, int(size * 0.56), line_y2), fill=(148, 163, 184, 255), width=2)
    # 绿色就绪指示灯
    draw.ellipse(
        (int(size * 0.69), int(size * 0.40), int(size * 0.78), int(size * 0.49)),
        fill=(34, 197, 94, 255),
    )
    return img


def _can_bind_port(host: str, port: int) -> bool:
    """真实探测能否绑定指定端口（Windows 独占检测；Linux 启用 SO_REUSEADDR 避免重启 TIME_WAIT 误判顺延端口）"""
    bind_host = host or "0.0.0.0"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        elif os.name != "nt":
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except OSError:
                pass
        try:
            sock.bind((bind_host, int(port)))
            return True
        except OSError:
            return False


def _is_forinprint_running_on(port: int) -> bool:
    """检测指定端口上是否已经运行着 ForinPrint 实例"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/api/system/info", timeout=1.0) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                return isinstance(data, dict) and data.get("app_name") == APP_NAME
    except Exception:
        return False
    return False


def _pick_available_port(host: str, preferred_port: int, max_tries: int = 20) -> Optional[int]:
    """优先使用配置端口；若被其他程序占用，自动顺延寻找可用端口"""
    for offset in range(max_tries):
        candidate = preferred_port + offset
        if candidate > 65535:
            break
        if _can_bind_port(host, candidate):
            return candidate
    return None


class EmbeddedServer:
    """后台线程运行 FastAPI + Uvicorn 打印服务"""

    def __init__(self, host: str, port: int, logger) -> None:
        self.host = host
        self.port = port
        self._logger = logger
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None
        self.error: Optional[str] = None

    def start(self) -> None:
        config = uvicorn.Config(
            fastapi_app,
            host=self.host,
            port=self.port,
            reload=False,
            log_level="warning",
            use_colors=False,
            access_log=False,
        )
        self._server = uvicorn.Server(config)

        def _runner() -> None:
            try:
                assert self._server is not None
                self._server.run()
            except BaseException as exc:
                self.error = str(exc)
                self._logger.exception("HTTP 服务运行异常: %s", exc)

        self._thread = threading.Thread(target=_runner, name="ForinPrintHTTP", daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float = 12.0) -> bool:
        url = f"http://127.0.0.1:{self.port}/api/auth/status"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.error:
                return False
            try:
                with urllib.request.urlopen(url, timeout=1.0) as resp:
                    if resp.status == 200:
                        return True
            except Exception:
                time.sleep(0.15)
        return False

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True


def print_headless_banner() -> None:
    cfg = load_config()
    port = get_active_port(cfg)
    ips = get_lan_ips()
    primary_url = cfg.get("public_url") or f"http://{ips[0]}:{port}"

    print("=" * 62)
    print(f"  {APP_NAME} 跨平台远程打印服务 已启动（无托盘模式）")
    print("=" * 62)
    print(f"  本机访问 : http://127.0.0.1:{port}")
    for ip in ips:
        print(f"  局域网   : http://{ip}:{port}")
    if cfg.get("public_url"):
        print(f"  公网地址 : {cfg['public_url']}")
    print(f"  密码保护 : {'已开启' if cfg.get('pin') else '未开启（可在网页“扫码与设置”中设置）'}")
    print("-" * 62)

    printers = list_printers()
    print(f"  检测到 {len(printers)} 台打印机:")
    for p in printers:
        mark = " [默认]" if p["is_default"] else ""
        print(f"    - {p['name']}{mark} ({p['status_text']})")
    print("-" * 62)
    print(f"  手机扫码直连 ({primary_url}):")
    try:
        qr = qrcode.QRCode(border=1)
        qr.add_data(primary_url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception:
        pass
    print("=" * 62)


def run_tray_app(start_minimized: bool = False) -> None:
    logger = setup_logging(console=False)
    cfg = load_config()
    port = int(cfg["port"])
    local_url = f"http://127.0.0.1:{port}"

    # 单实例检查：如果已在运行，直接打开主界面而不重复启动
    if not acquire_single_instance_lock():
        logger.info("检测到 ForinPrint 已在运行，直接打开主界面")
        if not start_minimized:
            webbrowser.open(local_url)
        return

    try:
        if not _can_bind_port(cfg["host"], port):
            # 若目标端口已运行着另一个 ForinPrint，直接打开其界面
            if _is_forinprint_running_on(port):
                logger.info("端口 %s 已运行 ForinPrint 实例，直接打开主界面", port)
                if not start_minimized:
                    webbrowser.open(local_url)
                return

            # 否则自动顺延选择空闲端口（例如 8900），避免用户手动排错
            fallback = _pick_available_port(cfg["host"], port + 1, max_tries=20)
            if fallback is None:
                msg = (
                    f"端口 {port}~{port + 20} 均已被占用，ForinPrint 无法启动。\n"
                    f"请关闭占用程序或通过环境变量 FORINPRINT_PORT 指定其他端口。"
                )
                logger.error(msg)
                show_error_dialog(APP_NAME, msg)
                return
            logger.warning("首选端口 %s 已被其他程序占用，已自动切换至端口 %s", port, fallback)
            port = fallback
            local_url = f"http://127.0.0.1:{port}"

        set_active_port(port)
        server = EmbeddedServer(host=cfg["host"], port=port, logger=logger)
        server.start()
        if not server.wait_ready():
            detail = server.error or "服务启动超时"
            msg = f"ForinPrint 打印服务启动失败：{detail}\n\n日志文件：{LOG_FILE}"
            logger.error(msg)
            show_error_dialog(APP_NAME, msg)
            server.stop()
            return

        ips = get_lan_ips()
        lan_url = f"http://{ips[0]}:{port}"
        logger.info("ForinPrint 服务已就绪: 本机=%s 局域网=%s", local_url, lan_url)

        if not start_minimized:
            webbrowser.open(local_url)

        if pystray is None:
            logger.warning("未安装 pystray，将以纯后台模式运行")
            try:
                while True:
                    time.sleep(1.0)
            except KeyboardInterrupt:
                server.stop()
            return

        def on_open_home(_icon=None, _item=None) -> None:
            webbrowser.open(local_url)

        def on_open_settings(_icon=None, _item=None) -> None:
            webbrowser.open(f"{local_url}/#settings")

        def on_toggle_autostart(icon, _item) -> None:
            try:
                next_state = not is_autostart_enabled()
                set_autostart(next_state)
                icon.update_menu()
            except Exception as exc:
                logger.exception("切换开机自启失败: %s", exc)
                show_error_dialog(APP_NAME, f"切换开机自启失败：{exc}")

        def on_allow_firewall(icon, _item) -> None:
            def _worker() -> None:
                try:
                    request_firewall_allow(port)
                except Exception as exc:
                    logger.warning("放行防火墙未完成: %s", exc)
                finally:
                    try:
                        icon.update_menu()
                    except Exception:
                        pass

            threading.Thread(target=_worker, name="ForinPrintFirewall", daemon=True).start()

        def on_open_data_dir(_icon=None, _item=None) -> None:
            try:
                open_data_folder()
            except Exception as exc:
                logger.exception("打开数据目录失败: %s", exc)

        def on_quit(icon, _item) -> None:
            logger.info("用户请求退出 ForinPrint")
            try:
                tunnel_manager.stop()
            except Exception:
                pass
            server.stop()
            try:
                icon.stop()
            except Exception:
                pass
            release_single_instance_lock()
            os._exit(0)

        def firewall_label(_item) -> str:
            return f"防火墙端口 {port}（已放行）" if check_firewall_allowed(port) else f"一键放行防火墙端口 ({port})"

        menu_items = [
            pystray.MenuItem("打开 ForinPrint 主界面", on_open_home, default=True),
            pystray.MenuItem("扫码与系统设置", on_open_settings),
            pystray.Menu.SEPARATOR,
        ]
        if os.name == "nt":
            menu_items.extend(
                [
                    pystray.MenuItem(
                        "开机自动启动",
                        on_toggle_autostart,
                        checked=lambda _item: is_autostart_enabled(),
                    ),
                    pystray.MenuItem(firewall_label, on_allow_firewall),
                ]
            )
        menu_items.extend(
            [
                pystray.MenuItem("打开日志与数据目录", on_open_data_dir),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出 ForinPrint", on_quit),
            ]
        )

        tray = pystray.Icon(
            APP_NAME,
            create_tray_icon_image(64),
            f"{APP_NAME} 运行中 ({lan_url})",
            pystray.Menu(*menu_items),
        )
        tray.run()
    finally:
        release_single_instance_lock()


def main() -> None:
    if not getattr(sys, "frozen", False):
        os.chdir(os.path.dirname(os.path.abspath(__file__)))

    parser = argparse.ArgumentParser(description=f"{APP_NAME} 跨平台远程打印服务")
    parser.add_argument("--minimized", action="store_true", help="启动后仅驻留系统托盘，不自动打开浏览器")
    parser.add_argument("--headless", action="store_true", help="仅在控制台运行打印服务（不启用系统托盘）")
    args = parser.parse_args()

    # Linux/Armbian 等非 Windows 环境默认采用无头服务模式（完美配合 systemd 后台常驻）
    if args.headless or os.name != "nt":
        setup_logging(console=True)
        cfg = load_config()
        port = int(cfg["port"])
        if not _can_bind_port(cfg["host"], port):
            fallback = _pick_available_port(cfg["host"], port + 1, max_tries=20)
            if fallback is not None:
                print(f"[提示] 端口 {port} 已被占用，已自动切换至端口 {fallback}")
                port = fallback
        set_active_port(port)
        print_headless_banner()
        uvicorn.run(
            fastapi_app,
            host=cfg["host"],
            port=port,
            reload=False,
            log_level="info",
            use_colors=False,
        )
        return

    run_tray_app(start_minimized=args.minimized)


if __name__ == "__main__":
    main()
