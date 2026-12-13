#!/usr/bin/env python3
"""
ForinPrint 跨平台命令行客户端（零第三方依赖，支持 macOS / Linux / Windows）

用法示例:
  1. 首次保存服务器地址与密码:
     python3 print_cli.py --server http://192.168.1.10:8899 --pin 1234 --save

  2. 查看远程打印机列表:
     python3 print_cli.py --list

  3. 发送文件远程打印:
     python3 print_cli.py 文档.pdf
     python3 print_cli.py 报告.pdf --copies 2 --pages 1-3 --margin 10
"""

import argparse
import json
import mimetypes
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

CONFIG_PATH = Path.home() / ".forinprint_cli.json"


def load_cli_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_cli_config(server: str, pin: str, printer: str) -> None:
    data = {"server": server.rstrip("/"), "pin": pin, "printer": printer}
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已保存默认配置到: {CONFIG_PATH}")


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


def api_request(url: str, pin: str = "", method: str = "GET", data=None, content_type=None):
    headers = {}
    if pin:
        headers["X-Print-Pin"] = pin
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
        print(f"[错误] 无法连接到打印服务 ({url}): {exc}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    saved = load_cli_config()
    parser = argparse.ArgumentParser(description="ForinPrint 跨平台远程打印命令行客户端")
    parser.add_argument("files", nargs="*", help="要打印的一个或多个文件路径")
    parser.add_argument("--server", default=saved.get("server", ""), help="打印服务地址，如 http://192.168.1.10:8899")
    parser.add_argument("--pin", default=saved.get("pin", ""), help="访问密码（若服务端开启了 PIN）")
    parser.add_argument("--printer", default=saved.get("printer", ""), help="目标打印机名称（留空使用服务端默认）")
    parser.add_argument("--copies", type=int, default=1, help="打印份数 (默认 1)")
    parser.add_argument("--pages", default="", help="页码范围，如 1-3,5")
    parser.add_argument("--orientation", choices=["auto", "portrait", "landscape"], default="auto", help="纸张方向")
    parser.add_argument("--margin", type=float, default=None, help="统一设置四边边距 (mm，默认沿用服务端配置)")
    parser.add_argument("--color", action="store_true", help="使用彩色模式（默认黑白优化）")
    parser.add_argument("--list", action="store_true", help="列出远程打印机")
    parser.add_argument("--save", action="store_true", help="将当前 --server / --pin / --printer 保存为默认")
    args = parser.parse_args()

    server = (args.server or "").strip().rstrip("/")
    if not server:
        print("请先指定服务端地址，例如：\n  python3 print_cli.py --server http://192.168.1.10:8899 --save", file=sys.stderr)
        sys.exit(1)

    if args.save:
        save_cli_config(server, args.pin, args.printer)
        if not args.list and not args.files:
            return

    if args.list:
        res = api_request(f"{server}/api/printers", pin=args.pin)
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
            "fit_mode": "fit",
            "grayscale": "false" if args.color else "true",
            "source": "cli",
        }
        if args.margin is not None:
            m = str(args.margin)
            fields["margin_top"] = m
            fields["margin_bottom"] = m
            fields["margin_left"] = m
            fields["margin_right"] = m

        body, ctype = build_multipart(fields, "file", fp)
        print(f"正在发送 {fp.name} 到 {server} ...")
        res = api_request(f"{server}/api/print/file", pin=args.pin, method="POST", data=body, content_type=ctype)
        job = res.get("job", {})
        print(f"  ✓ 已提交任务 {job.get('id')} -> 打印机: {job.get('printer')} ({job.get('copies')} 份)")


if __name__ == "__main__":
    main()
