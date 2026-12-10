#!/usr/bin/env python3
"""
ForinPrint 跨平台命令行客户端（零第三方依赖，支持 macOS / Linux / Windows）

用法示例:
  1. 使用账号自动发现局域网打印主机并保存默认配置（免记 IP/网址）:
     python3 print_cli.py --username 你的账号 --password 你的密码 --save

  2. 查看远程打印机列表:
     python3 print_cli.py --list

  3. 发送图片或文档打印（支持上下左右独立边距，单位 mm）:
     python3 print_cli.py 报告.pdf --copies 2 --pages 1-3 --margin-top 12 --margin-bottom 12 --margin-left 15 --margin-right 10
     python3 print_cli.py 照片.jpg --margin-top 5 --margin-bottom 5 --margin-left 5 --margin-right 5 --color
"""

import argparse
import hashlib
import json
import mimetypes
import socket
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

CONFIG_PATH = Path.home() / ".forinprint_cli.json"
LAN_DISCOVERY_PORT = 18899


def load_cli_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_cli_config(data: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已保存 ForinPrint 默认配置到: {CONFIG_PATH}")


def discover_lan_host(username: str = "", timeout: float = 1.6):
    """通过局域网 UDP 广播按账号自动发现 Windows ForinPrint 主机"""
    account_hash = hashlib.sha256(username.strip().lower().encode("utf-8")).hexdigest() if username.strip() else ""
    payload = json.dumps(
        {"type": "forinprint_discover", "account_hash": account_hash, "nonce": uuid.uuid4().hex[:8]}
    ).encode("utf-8")

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.35)
    try:
        for _ in range(2):
            try:
                sock.sendto(payload, ("255.255.255.255", LAN_DISCOVERY_PORT))
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(8192)
                msg = json.loads(data.decode("utf-8", errors="ignore"))
                if msg.get("type") == "forinprint_offer":
                    port = int(msg.get("port", 8899))
                    return f"http://{addr[0]}:{port}", msg.get("device_name", "ForinPrint-PC")
            except socket.timeout:
                continue
    finally:
        sock.close()
    return "", ""


def build_multipart(fields: dict, file_field: str, file_path: Path):
    boundary = f"----ForinPrintBoundary{uuid.uuid4().hex}"
    lines = []
    for k, v in fields.items():
        if v is None:
            continue
        lines.append(f"--{boundary}\r\n".encode("utf-8"))
        lines.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        lines.append(f"{v}\r\n".encode("utf-8"))

    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    lines.append(f"--{boundary}\r\n".encode("utf-8"))
    lines.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{file_path.name}"\r\n'.encode("utf-8")
    )
    lines.append(f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"))
    lines.append(file_path.read_bytes())
    lines.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    body = b"".join(lines)
    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


def api_request(url: str, token: str = "", method: str = "GET", data=None, content_type=None):
    headers = {}
    if token:
        headers["X-ForinPrint-Token"] = token
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(body).get("detail", body)
        except Exception:
            detail = body
        print(f"[错误] HTTP {exc.code}: {detail}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"[错误] 无法连接到 ForinPrint 服务 ({url}): {exc}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    saved = load_cli_config()
    parser = argparse.ArgumentParser(description="ForinPrint 跨平台远程打印命令行客户端")
    parser.add_argument("files", nargs="*", help="要打印的一个或多个图片/文档路径")
    parser.add_argument("--server", default=saved.get("server", ""), help="可选：手动指定服务地址（留空则自动发现）")
    parser.add_argument("--username", default=saved.get("username", ""), help="ForinPrint 账号名")
    parser.add_argument("--password", default=saved.get("password", ""), help="ForinPrint 账号密码")
    parser.add_argument("--printer", default=saved.get("printer", ""), help="目标打印机名称（留空使用服务端默认）")
    parser.add_argument("--copies", type=int, default=1, help="打印份数 (默认 1)")
    parser.add_argument("--pages", default="", help="页码范围，如 1-3,5")
    parser.add_argument("--orientation", choices=["auto", "portrait", "landscape"], default="auto", help="纸张方向")
    parser.add_argument("--fit", choices=["fit", "fill"], default="fit", help="缩放模式")
    parser.add_argument("--margin-top", type=float, default=10.0, help="上边距 (mm，默认 10)")
    parser.add_argument("--margin-bottom", type=float, default=10.0, help="下边距 (mm，默认 10)")
    parser.add_argument("--margin-left", type=float, default=10.0, help="左边距 (mm，默认 10)")
    parser.add_argument("--margin-right", type=float, default=10.0, help="右边距 (mm，默认 10)")
    parser.add_argument("--color", action="store_true", help="使用彩色模式（默认黑白优化）")
    parser.add_argument("--list", action="store_true", help="列出远程打印机")
    parser.add_argument("--save", action="store_true", help="保存当前账号/服务器/打印机为默认配置")
    args = parser.parse_args()

    server = (args.server or "").strip().rstrip("/")
    if not server:
        discovered, dev_name = discover_lan_host(args.username)
        if discovered:
            server = discovered
            print(f"已自动发现局域网打印主机: {dev_name} ({server})")
        else:
            print("未自动发现局域网内的 ForinPrint 主机，请确认电脑已启动服务或通过 --server 指定地址。", file=sys.stderr)
            sys.exit(1)

    token = ""
    if args.username and args.password:
        verify_body = json.dumps({"username": args.username, "password": args.password}).encode("utf-8")
        res = api_request(
            f"{server}/api/account/verify-client",
            method="POST",
            data=verify_body,
            content_type="application/json",
        )
        token = res.get("token", "")

    if args.save:
        save_cli_config(
            {
                "server": args.server.strip().rstrip("/"),
                "username": args.username,
                "password": args.password,
                "printer": args.printer,
            }
        )
        if not args.list and not args.files:
            return

    if args.list:
        res = api_request(f"{server}/api/printers", token=token)
        print("远程打印机列表:")
        for p in res.get("printers", []):
            tag = " [默认]" if p["name"] == res.get("default_printer") else ""
            print(f"  - {p['name']}{tag} | 状态: {p['status_text']} | 队列: {p['jobs_count']}")
        return

    if not args.files:
        parser.print_help()
        return

    for file_str in args.files:
        fp = Path(file_str).expanduser().resolve()
        if not fp.exists() or not fp.is_file():
            print(f"[跳过] 文件不存在: {file_str}", file=sys.stderr)
            continue

        fields = {
            "printer": args.printer,
            "copies": str(args.copies),
            "page_range": args.pages,
            "orientation": args.orientation,
            "fit_mode": args.fit,
            "grayscale": "false" if args.color else "true",
            "margin_top": str(args.margin_top),
            "margin_bottom": str(args.margin_bottom),
            "margin_left": str(args.margin_left),
            "margin_right": str(args.margin_right),
            "source": "cli",
        }
        body, ctype = build_multipart(fields, "file", fp)
        print(f"正在发送 {fp.name} 到 {server} ...")
        res = api_request(f"{server}/api/print/file", token=token, method="POST", data=body, content_type=ctype)
        job = res.get("job", {})
        print(
            f"  ✓ 已提交任务 {job.get('id')} -> 打印机: {job.get('printer')} "
            f"({job.get('copies')} 份, 边距 上{job.get('margin_top')}/下{job.get('margin_bottom')}/左{job.get('margin_left')}/右{job.get('margin_right')}mm)"
        )


if __name__ == "__main__":
    main()
