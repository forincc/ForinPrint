import argparse
import os
import sys

import uvicorn

from server.config import APP_NAME, get_lan_ips, load_config
from server.main import app
from server.printer_engine import list_printers


def print_headless_banner() -> None:
    cfg = load_config()
    port = cfg["port"]
    ips = get_lan_ips()
    acc_user = cfg.get("account_username") or "未绑定"
    cloud_url = cfg.get("cloud_server_url") or "仅局域网自动发现"

    print("=" * 64)
    print(f"  {APP_NAME} 跨平台打印服务 已启动 (无界面模式)")
    print("=" * 64)
    print(f"  本机界面 : http://127.0.0.1:{port}")
    for ip in ips:
        print(f"  局域网   : http://{ip}:{port}")
    print(f"  绑定账号 : {acc_user}")
    print(f"  连接模式 : {cloud_url}")
    print("-" * 64)

    printers = list_printers()
    print(f"  检测到 {len(printers)} 台打印机:")
    for p in printers:
        mark = " [默认]" if p["is_default"] else ""
        print(f"    - {p['name']}{mark} ({p['status_text']})")
    print("=" * 64)


def main() -> None:
    if not getattr(sys, "frozen", False):
        os.chdir(os.path.dirname(os.path.abspath(__file__)))

    parser = argparse.ArgumentParser(description=f"{APP_NAME} 跨平台打印程序")
    parser.add_argument("--headless", action="store_true", help="仅启动后台打印服务（不打开桌面窗口）")
    parser.add_argument("--minimized", action="store_true", help="启动后最小化到系统托盘")
    args = parser.parse_args()

    if args.headless:
        cfg = load_config()
        print_headless_banner()
        uvicorn.run(
            app,
            host=cfg["host"],
            port=int(cfg["port"]),
            reload=False,
            log_level="info",
        )
        return

    from desktop.app import launch_desktop_app

    launch_desktop_app(start_minimized=args.minimized)


if __name__ == "__main__":
    main()
