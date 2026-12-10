# ForinPrint 跨平台账号绑定打印系统

**ForinPrint** 是一款跨平台本地与远程打印系统，针对连接在 Windows 电脑上的各类打印机（含 **HP LaserJet 1020 Plus** 等老旧 USB GDI 机型）深度优化，提供 **Windows 图形桌面端与安装程序**、**原生 Android 客户端**、**轻量级云中继服务** 以及 **Web 端**。

## 核心特性

- **账号绑定，免扫码、免记网址**：
  - 在 Windows 端和手机端登录同一个 **ForinPrint 账号**即可自动关联打印主机。
  - **同 Wi-Fi 局域网**：自动通过 UDP 广播按账号发现并直连打印主机（无需扫码、无需记 IP，无需部署云服务器）。
  - **外网 4G/5G 远程**：填入自建轻量云中继地址（`cloud_server/`），自动通过 WebSocket 反向隧道远程打印，同 Wi-Fi 下仍优先走局域网直连。
- **Windows 桌面端与安装程序**：
  - 提供独立图形界面与系统托盘常驻（`desktop/app.py`），内置账号绑定、默认打印机、开机自启、防火墙放行、监控目录等完整设置界面。
  - **Windows 本身即可直接打印**文档和图片，支持实时 A4 边距可视化预览。
  - 提供 **Inno Setup 安装程序脚本**（`installer/ForinPrint.iss` + `installer/build_windows.bat`），一键打包 `ForinPrint_Setup.exe`。
- **文件打印分为两大专用模式（已移除文字便签）**：
  - **文档打印**：支持 PDF、Word（`.doc/.docx`）、Excel（`.xls/.xlsx`）、PPT（`.ppt/.pptx`）、TXT/MD/RTF，手机端自动列出本机**最近文档**（标注微信、QQ、下载等来源目录）。
  - **图片打印**：支持 JPG / PNG / WebP / BMP / GIF / TIFF，手机端可直接打开**相册与相关图片文件夹**（全部图片、相机、微信、截屏、QQ、下载等）或调用系统相册。
- **上下左右四边独立边距设置**：
  - 支持对 **上边距、下边距、左边距、右边距**（单位 `mm`，0–80mm）分别独立设置，支持四边同步开关与常用快捷预设（无边距 / 窄 / 标准 / 宽）。
  - 打印前在 A4 纸张画布上**实时可视化预览边距位置**，Windows GDI 渲染引擎按物理 DPI 与硬件不可打印区域精确输出。

---

## 目录结构

```text
ForinPrint/
├── server/                 # Windows 本机打印核心引擎、API、局域网自动发现与云中继客户端
├── desktop/                # Windows 桌面图形界面与系统托盘常驻应用
├── web/                    # Web 端与 Windows WebView 共用的现代前端界面
├── cloud_server/           # 轻量级账号与外网 WebSocket 中继服务器（支持 Docker 一键部署）
├── android/                # 原生 Android 客户端（Kotlin + Jetpack Compose + Material 3）
├── installer/              # Windows 安装包（Inno Setup）与图标/一键打包脚本
├── clients/print_cli.py    # macOS / Linux / Windows 命令行客户端（支持账号自动发现与四边边距）
├── ForinPrint.spec         # PyInstaller 打包配置
└── run_server.py           # 桌面客户端与打印服务启动入口
```

---

## 快速上手

### 1. Windows 端运行与构建安装程序

- **源码直接运行**：双击 `启动ForinPrint.bat`（或运行 `python run_server.py`），打开 ForinPrint 桌面界面。
- **构建 Windows 安装程序（`ForinPrint_Setup_2.0.0.exe`）**：
  1. 在 Windows 电脑上安装 Python 3.10+ 与 [Inno Setup 6](https://jrsoftware.org/isinfo.php)。
  2. 双击运行 **`installer\build_windows.bat`**，自动生成图标、打包 `dist\ForinPrint\ForinPrint.exe` 并编译安装程序至 `installer\Output\`。
- **首次使用**：打开 ForinPrint 后切换到「账号与设置」，设置本机名称并登录/绑定一个 ForinPrint 账号（纯局域网使用时云中继地址留空即可）。

### 2. Android 手机客户端

1. 使用 Android Studio 打开 `android/` 目录并编译安装 APK（详见 [android/README.md](android/README.md)）。
2. 打开 App，输入与 Windows 端相同的 **ForinPrint 账号和密码**（无需扫码、无需记网址），自动发现并连接已绑定的 Windows 打印机。
3. 在底部导航切换：
   - **最近文档**：直接选择最近接收/下载的 PDF、Word、Excel、PPT 等文档，或点击「浏览手机全部文档」。
   - **相册图片**：按相册文件夹（相机、微信、截屏、QQ、下载等）浏览选图，或打开系统相册。
4. 在打印确认页独立设置 **上 / 下 / 左 / 右边距 (mm)** 并实时预览 A4 排版效果，点击「立即发送到打印机」。

### 3. 外网 4G/5G 远程打印（部署轻量云中继）

如需在外出时通过 4G/5G 远程打印，可在任意公网服务器一键运行 `cloud_server/`（详见 [cloud_server/README.md](cloud_server/README.md)）：

```bash
cd cloud_server
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8900
```

随后在 Windows 端与 Android 端的「云中继服务器地址」中填入该服务器地址，注册/登录同一账号即可实现公网远程打印（同 Wi-Fi 下依然自动优先走局域网直连）。
