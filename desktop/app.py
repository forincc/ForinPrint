import os
import threading
import time
import urllib.request
import webbrowser
from typing import Optional

import uvicorn
from PIL import Image, ImageDraw

from server.config import APP_NAME, load_config
from server.main import app as fastapi_app

try:
    import webview
except ImportError:
    webview = None

try:
    import pystray
except ImportError:
    pystray = None


def create_tray_icon_image(size: int = 64) -> Image.Image:
    """绘制 ForinPrint 托盘图标（无需外部 ico 文件即可运行）"""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((2, 2, size - 3, size - 3), radius=size // 4, fill=(37, 99, 235, 255))
    draw.rectangle((size * 0.28, size * 0.18, size * 0.72, size * 0.36), fill=(219, 234, 254, 255))
    draw.rounded_rectangle(
        (size * 0.16, size * 0.33, size * 0.84, size * 0.64), radius=6, fill=(255, 255, 255, 255)
    )
    draw.rectangle((size * 0.28, size * 0.52, size * 0.72, size * 0.80), fill=(239, 246, 255, 255), outline=(37, 99, 235, 255), width=2)
    draw.ellipse((size * 0.68, size * 0.41, size * 0.76, size * 0.49), fill=(34, 197, 94, 255))
    return img


class EmbeddedServer:
    """后台线程运行 FastAPI + Uvicorn 打印服务"""

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        config = uvicorn.Config(
            fastapi_app,
            host=self.host,
            port=self.port,
            reload=False,
            log_level="warning",
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, name="ForinPrintHTTP", daemon=True)
        self._thread.start()

    def wait_ready(self, timeout: float = 12.0) -> bool:
        url = f"http://127.0.0.1:{self.port}/api/auth/status"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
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


def _run_tk_fallback(local_url: str, server: EmbeddedServer) -> None:
    """当系统缺少 Edge WebView2 或 pywebview 时，提供原生 Tkinter 图形界面（支持打印、边距与账号绑定）"""
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    from server.account_bridge import cloud_login, cloud_register, hash_local_password
    from server.config import clamp_margin_mm, load_config, save_config
    from server.main import account_bridge, job_manager
    from server.printer_engine import classify_media_type, list_printers
    from pathlib import Path

    root = tk.Tk()
    root.title(f"{APP_NAME} - 跨平台打印客户端")
    root.geometry("760x600")
    root.minsize(680, 540)

    style = ttk.Style()
    try:
        style.theme_use("vista" if os.name == "nt" else "clam")
    except Exception:
        pass

    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=12, pady=12)

    # ---- Tab 1: 本地打印（区分图片与文档 + 上下左右边距） ----
    tab_print = ttk.Frame(nb, padding=14)
    nb.add(tab_print, text="本机打印 (图片 / 文档)")

    selected_path = tk.StringVar(value="")
    selected_kind = tk.StringVar(value="document")

    def choose_document():
        p = filedialog.askopenfilename(
            title="选择要打印的文档",
            filetypes=[
                ("文档文件", "*.pdf *.doc *.docx *.xls *.xlsx *.ppt *.pptx *.rtf *.txt *.md"),
                ("所有文件", "*.*"),
            ],
        )
        if p:
            selected_path.set(p)
            selected_kind.set("document")

    def choose_image():
        p = filedialog.askopenfilename(
            title="选择要打印的图片",
            filetypes=[
                ("图片文件", "*.jpg *.jpeg *.png *.bmp *.webp *.gif *.tif *.tiff"),
                ("所有文件", "*.*"),
            ],
        )
        if p:
            selected_path.set(p)
            selected_kind.set("image")

    btn_frame = ttk.Frame(tab_print)
    btn_frame.pack(fill="x", pady=(0, 10))
    ttk.Button(btn_frame, text="选择文档 (PDF/Office/TXT)", command=choose_document).pack(side="left", padx=(0, 8))
    ttk.Button(btn_frame, text="选择图片 (相册/图片文件夹)", command=choose_image).pack(side="left", padx=(0, 8))
    ttk.Button(btn_frame, text="在浏览器中打开高级预览", command=lambda: webbrowser.open(local_url)).pack(side="right")

    ttk.Label(tab_print, textvariable=selected_path, foreground="#2563eb", wraplength=700).pack(anchor="w", pady=(0, 12))

    cfg = load_config()
    printers = [p["name"] for p in list_printers()]
    printer_var = tk.StringVar(value=cfg.get("default_printer") or (printers[0] if printers else ""))
    copies_var = tk.StringVar(value="1")
    pages_var = tk.StringVar(value="")
    m_top = tk.StringVar(value=str(cfg.get("default_margin_top_mm", 10.0)))
    m_bottom = tk.StringVar(value=str(cfg.get("default_margin_bottom_mm", 10.0)))
    m_left = tk.StringVar(value=str(cfg.get("default_margin_left_mm", 10.0)))
    m_right = tk.StringVar(value=str(cfg.get("default_margin_right_mm", 10.0)))
    gray_var = tk.BooleanVar(value=bool(cfg.get("default_grayscale", True)))

    form = ttk.Frame(tab_print)
    form.pack(fill="x")
    ttk.Label(form, text="目标打印机:").grid(row=0, column=0, sticky="w", pady=6)
    printer_cb = ttk.Combobox(form, textvariable=printer_var, values=printers, width=48)
    printer_cb.grid(row=0, column=1, columnspan=3, sticky="we", pady=6)

    ttk.Label(form, text="打印份数:").grid(row=1, column=0, sticky="w", pady=6)
    ttk.Entry(form, textvariable=copies_var, width=10).grid(row=1, column=1, sticky="w", pady=6)
    ttk.Label(form, text="页码范围:").grid(row=1, column=2, sticky="w", pady=6)
    ttk.Entry(form, textvariable=pages_var, width=20).grid(row=1, column=3, sticky="we", pady=6)

    margin_box = ttk.LabelFrame(tab_print, text="纸张边距设置 (mm，上下左右可独立设置)", padding=10)
    margin_box.pack(fill="x", pady=12)
    for idx, (lbl, var) in enumerate(
        [("上边距", m_top), ("下边距", m_bottom), ("左边距", m_left), ("右边距", m_right)]
    ):
        ttk.Label(margin_box, text=f"{lbl} (mm):").grid(row=0, column=idx * 2, padx=(0, 4))
        ttk.Entry(margin_box, textvariable=var, width=7).grid(row=0, column=idx * 2 + 1, padx=(0, 14))

    ttk.Checkbutton(tab_print, text="黑白优化（适配黑白激光打印机）", variable=gray_var).pack(anchor="w", pady=4)

    def do_local_print():
        fp_str = selected_path.get().strip()
        if not fp_str or not Path(fp_str).exists():
            messagebox.showwarning(APP_NAME, "请先选择要打印的图片或文档")
            return
        target_printer = printer_var.get().strip()
        if not target_printer:
            messagebox.showwarning(APP_NAME, "未检测到可用打印机")
            return
        fp = Path(fp_str)
        try:
            job_manager.submit_file_job(
                file_path=fp,
                original_name=fp.name,
                printer_name=target_printer,
                media_type=selected_kind.get() or classify_media_type(fp),
                copies=int(copies_var.get() or 1),
                page_range=pages_var.get().strip(),
                grayscale=gray_var.get(),
                margin_top=clamp_margin_mm(m_top.get()),
                margin_bottom=clamp_margin_mm(m_bottom.get()),
                margin_left=clamp_margin_mm(m_left.get()),
                margin_right=clamp_margin_mm(m_right.get()),
                source="windows_desktop",
            )
            messagebox.showinfo(APP_NAME, f"已将「{fp.name}」加入打印队列！")
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"提交打印失败：{exc}")

    ttk.Button(tab_print, text="立即发送到打印机", command=do_local_print).pack(fill="x", pady=14)

    # ---- Tab 2: 账号绑定与设置 ----
    tab_acc = ttk.Frame(nb, padding=14)
    nb.add(tab_acc, text="账号绑定与设置")

    acc_user = tk.StringVar(value=cfg.get("account_username", ""))
    acc_pass = tk.StringVar(value="")
    acc_cloud = tk.StringVar(value=cfg.get("cloud_server_url", ""))
    acc_dev = tk.StringVar(value=cfg.get("device_name", ""))
    status_var = tk.StringVar(
        value=f"当前绑定账号: {cfg.get('account_username') or '未绑定'}"
    )

    ttk.Label(tab_acc, textvariable=status_var, font=("Microsoft YaHei", 10, "bold")).pack(anchor="w", pady=(0, 10))
    acc_form = ttk.Frame(tab_acc)
    acc_form.pack(fill="x")
    fields = [
        ("设备名称:", acc_dev, False),
        ("ForinPrint 账号:", acc_user, False),
        ("账号密码:", acc_pass, True),
        ("云中继地址 (选填):", acc_cloud, False),
    ]
    for r, (label, var, is_pw) in enumerate(fields):
        ttk.Label(acc_form, text=label).grid(row=r, column=0, sticky="w", pady=6)
        ttk.Entry(acc_form, textvariable=var, show="*" if is_pw else "", width=45).grid(
            row=r, column=1, sticky="we", pady=6
        )

    def bind_account(mode: str):
        u = acc_user.get().strip()
        pw = acc_pass.get()
        c_url = acc_cloud.get().strip().rstrip("/")
        if len(u) < 2 or len(pw) < 4:
            messagebox.showwarning(APP_NAME, "请输入至少 2 位账号名与 4 位密码")
            return
        token = ""
        if c_url:
            try:
                res = cloud_register(c_url, u, pw) if mode == "register" else cloud_login(c_url, u, pw)
                token = res.get("token", "")
                u = res.get("username", u)
            except Exception as exc:
                messagebox.showerror(APP_NAME, str(exc))
                return
        cur = load_config()
        cur["account_username"] = u
        cur["account_password_hash"] = hash_local_password(u, pw)
        cur["cloud_server_url"] = c_url
        cur["account_token"] = token
        if acc_dev.get().strip():
            cur["device_name"] = acc_dev.get().strip()
        save_config(cur)
        account_bridge.trigger_reconnect()
        status_var.set(f"当前绑定账号: {u}")
        acc_pass.set("")
        messagebox.showinfo(APP_NAME, "账号绑定成功！手机客户端登录同一账号即可自动连接打印。")

    btn_bar = ttk.Frame(tab_acc)
    btn_bar.pack(fill="x", pady=14)
    ttk.Button(btn_bar, text="登录并绑定账号", command=lambda: bind_account("login")).pack(side="left", padx=(0, 8))
    ttk.Button(btn_bar, text="注册并绑定新账号", command=lambda: bind_account("register")).pack(side="left")

    def on_close():
        server.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


def launch_desktop_app(start_minimized: bool = False) -> None:
    cfg = load_config()
    port = int(cfg["port"])
    local_url = f"http://127.0.0.1:{port}"

    server = EmbeddedServer(host=cfg["host"], port=port)
    server.start()
    server.wait_ready()

    if webview is None:
        _run_tk_fallback(local_url, server)
        return

    exiting = {"flag": False}
    tray_holder = {"icon": None}

    window = webview.create_window(
        title=f"{APP_NAME} - 跨平台打印与管理",
        url=local_url,
        width=1160,
        height=780,
        min_size=(880, 600),
        hidden=start_minimized,
    )

    def show_window(_icon=None, _item=None):
        try:
            window.show()
            window.restore()
        except Exception:
            pass

    def open_browser(_icon=None, _item=None):
        webbrowser.open(local_url)

    def quit_app(_icon=None, _item=None):
        exiting["flag"] = True
        if tray_holder["icon"] is not None:
            try:
                tray_holder["icon"].stop()
            except Exception:
                pass
        server.stop()
        try:
            window.destroy()
        except Exception:
            pass
        os._exit(0)

    def on_closing():
        if exiting["flag"] or pystray is None:
            server.stop()
            return True
        # 点关闭按钮时最小化到系统托盘，确保后台持续响应手机远程打印
        window.hide()
        return False

    window.events.closing += on_closing

    if pystray is not None:
        menu = pystray.Menu(
            pystray.MenuItem("打开 ForinPrint 主界面", show_window, default=True),
            pystray.MenuItem("在浏览器中打开", open_browser),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 ForinPrint", quit_app),
        )
        tray = pystray.Icon(APP_NAME, create_tray_icon_image(), f"{APP_NAME} 打印服务运行中", menu)
        tray_holder["icon"] = tray
        threading.Thread(target=tray.run, name="ForinPrintTray", daemon=True).start()

    try:
        webview.start(debug=False)
    except Exception:
        # 若 Edge WebView2 运行时缺失，自动降级到原生 Tkinter 界面
        _run_tk_fallback(local_url, server)
    finally:
        server.stop()
