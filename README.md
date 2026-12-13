# ForinPrint — 简洁可靠的跨平台远程打印助手

**ForinPrint** 是一款轻量、开箱即用的跨平台本地与远程打印程序，针对连接在 Windows 电脑上的各类打印机（含 **HP LaserJet 1020 Plus** 等老旧 USB GDI 机型）深度优化。

---

## 核心特性

- **绿色免安装，目标电脑无需安装 Python**：解压 `ForinPrint_Windows_Portable.zip` 到任意普通目录，双击 `ForinPrint.exe` 即可运行。
- **无黑框系统托盘常驻 + 统一图形设置页**：
  - 静默驻留 Windows 右下角系统托盘，自动用系统浏览器打开统一管理与打印界面（不依赖 Edge WebView2，完美兼容各版本 Win10/Win11）。
  - 重复双击 `ForinPrint.exe` 自动唤起界面，不会冲突启动多个实例；运行日志自动落盘至 `data/forinprint.log`。
- **彻底告别手动 `.bat` 脚本**：
  - **防火墙状态自动检测 + 一键放行**：检测到 8899 端口未放行时页面顶部自动提醒，一键完成 UAC 放行。
  - **一键开机自启**：直写当前用户注册表（免管理员权限），开机后静默常驻系统托盘。
  - **一键临时公网穿透**：内置 Cloudflare Tunnel 管理，无需自建服务器即可在 4G/5G 外网远程打印，公网链接自动生成二维码。
- **全平台免驱动，扫码即打**：
  - 手机（Android / iPhone）、Mac、其他 Windows 电脑浏览器扫码即用，支持「添加到主屏幕」作为 PWA 应用使用。
- **专业且顺手的打印体验**：
  - 支持 **PDF、图片（JPG/PNG/WebP/BMP/GIF/TIFF）、TXT/MD** 及本机装有 Office / WPS / LibreOffice 时的 **Word / Excel / PPT**。
  - 支持 **快速文字便签**（自动排版为标准 A4 中文文档）。
  - 支持 **纸张边距预设与上下左右四边独立设置 (mm)**，配合 A4 画布实时可视化预览。
  - 支持 **顺序打印队列、一键重打、访问密码 (PIN) 保护、监控文件夹自动打印**。

---

## 快速开始（部署到连接打印机的 Windows 电脑）

### 方式一：绿色免安装版（推荐，无需安装 Python）
1. 从 GitHub Releases 下载 **`ForinPrint_Windows_Portable.zip`** 并解压到任意目录（例如 `D:\ForinPrint`）。
2. 双击 **`ForinPrint.exe`**，程序将在系统托盘常驻并自动打开浏览器主界面。
3. 若页面顶部提示防火墙未放行，点击 **「一键放行防火墙」** 完成授权。
4. 在「扫码与设置」中按需开启 **「开机自动启动」**，用手机扫描二维码即可直接打印。

### 方式二：从源码运行 / 本地重新打包
> 仅开发者在本机修改源码或本地打包时需要 Python 3.10+。

- **源码直接运行**：双击 [启动ForinPrint.bat](启动ForinPrint.bat)（或运行 `python run_server.py`；加 `--headless` 可在终端前台运行）。
- **本地打包绿色版**：双击 [installer/build_windows.bat](installer/build_windows.bat)，将自动生成 `dist\ForinPrint\ForinPrint.exe` 和 `dist\ForinPrint_Windows_Portable.zip`。

---

## 目录结构

```text
ForinPrint/
├── server/
│   ├── config.py           # 安全数据目录探测、配置读写与滚动文件日志
│   ├── system_win.py       # 单实例锁、winreg 开机自启、防火墙检测/放行、Cloudflare 隧道
│   ├── printer_engine.py   # Windows GDI 高清渲染引擎（支持四边边距与 Office/PDF/图片/文本）
│   ├── job_manager.py      # 顺序打印队列与历史记录管理
│   ├── folder_watcher.py   # 监控文件夹自动打印
│   └── main.py             # FastAPI 服务与 PWA 静态托管
├── web/                    # 简洁现代的 Web / PWA 前端与统一系统设置页
├── clients/print_cli.py    # 零依赖跨平台命令行客户端（macOS / Linux / Windows）
├── installer/              # 应用图标生成与 Windows 绿色版构建脚本
├── ForinPrint.spec         # PyInstaller 无黑框打包配置
└── run_server.py           # 系统托盘与服务主入口
```

---

## 命令行快速打印（Mac / Linux / Windows）

将 `clients/print_cli.py` 拷到任意电脑（零第三方依赖）：

```bash
# 首次保存打印服务地址与密码
python3 print_cli.py --server http://192.168.1.10:8899 --pin 你的密码 --save

# 查看远程打印机
python3 print_cli.py --list

# 一行命令发送打印
python3 print_cli.py 报告.pdf --copies 2 --pages 1-3 --margin 10
```
