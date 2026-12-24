# ForinPrint — 极速跨平台远程打印助手（Windows + Linux / Armbian）

**ForinPrint** 是一款轻量、开箱即用的跨平台本地与公网远程打印服务，同时支持 **Windows 10/11** 与 **Linux / Armbian（玩客云、树莓派、各类 ARM/x86 盒子与服务器）**，并对 **HP LaserJet 1020 / 1020 Plus** 等经典 USB 打印机以及 **Epson 照片喷墨机、彩色双面办公机** 做了深度适配与性能优化。

---

## 核心特性

- **双平台双引擎架构**：
  - **Windows 端**：原生 GDI + `DEVMODE` 驱动引擎，兼容几乎所有已安装 Windows 驱动的黑白/彩色/网络打印机；无黑框系统托盘常驻、支持一键防火墙放行与一键开机自启。
  - **Linux / Armbian 端（CUPS）**：轻量无桌面后台服务，专为玩客云（`armv7l` 32 位 ARM / 1 GB 内存）等低功耗迷你主机深度优化；对 `foo2zjs` 机型（如 HP 1020）内置 **零 Ghostscript 极速直通引擎**，实测约 9 秒开始出纸。
- **按打印机硬件能力自动适配**：
  - 自动读取 CUPS PPD / Windows 驱动真实能力（内存缓存，零额外延迟），动态适配 **纸张大小（全量分组可搜索，默认 A4）**、**纸张类型（全量分组，默认普通纸）**、**真实硬件打印精度（如 HP 1020 最高 `1200×600 DPI`、Epson R330 最高 `5760×1440 DPI`）**、**彩色/黑白模式** 与 **自动双面打印**。
  - 纯黑白机自动隐藏无效色彩选项，单面机自动隐藏双面选项，仅接入 1 台打印机时自动隐藏目标打印机下拉框，界面极简清爽。
- **浏览器本地离线极速预览（服务器无需装 Office）**：
  - 前端自托管离线引擎，**图片、PDF、Word (`.docx`)、Excel (`.xlsx/.xls`)** 均可在手机或电脑浏览器本地秒开预览，不消耗玩客云 CPU。
  - 多页大 PDF 指定页码范围时自动取消整份预传，仅在本地抽取或高速渲染目标页发送，公网打印速度提升数倍。
- **开箱即用的公网远程打印与安全隔离**：
  - 内置 **Cloudflare Tunnel** 管理，支持免费临时链接与绑定自定义域名的固定隧道（强制 IPv4 + HTTP/2 抗国内宽带丢包自动重连）。
  - 局域网 / 本机可打开「扫码与设置」进行管理，通过公网域名访问时严格隐藏管理页，并支持访问密码（PIN）保护。
- **丰富实用的日常体验**：
  - 支持 **快速文字便签**（支持按任意所选纸张尺寸实时排版与预览）、**四边独立边距 (mm)** 可视化预览、**顺序打印队列**（真实追踪 CUPS 完成状态）、**一键重打（完整记忆纸张/介质/精度/双面参数）**、**监控文件夹自动打印**。
  - 手机（iPhone / Android）、Mac、Windows 浏览器扫码即打，支持「添加到主屏幕」PWA 模式。

---

## 快速开始一：Linux / Armbian（玩客云、树莓派、Debian / Ubuntu）

### 1. 一键安装部署
通过 SSH 登录你的 Armbian / Linux 设备（`root` 用户），执行下面任一命令：

```bash
# 方式 A：国内网络推荐（自动拉取并运行一键安装脚本）
apt-get update && apt-get install -y git && \
git clone https://gh-proxy.com/https://github.com/forincc/ForinPrint.git /opt/ForinPrint && \
bash /opt/ForinPrint/installer/install_armbian.sh
```

```bash
# 方式 B：直连 GitHub
apt-get update && apt-get install -y git && \
git clone https://github.com/forincc/ForinPrint.git /opt/ForinPrint && \
bash /opt/ForinPrint/installer/install_armbian.sh
```

> **提示**：建议先插好打印机 USB 线并开启打印机电源后再运行脚本；若装完后才插打印机，再执行一次 `bash /opt/ForinPrint/installer/install_armbian.sh` 即可自动识别添加（脚本支持重复执行且带固件防重复灌入保护）。

### 2. 一键脚本自动完成的全部配置
1. **北京时间与开机自动校时**：设置时区 `Asia/Shanghai` 并配置国内 NTP（阿里云/腾讯云），解决玩客云无 RTC 电池重启后时间错乱问题。
2. **安装 CUPS 与打印组件**：自动安装 `cups`、`foo2zjs`、`poppler-utils`、Debian 预编译 `python3-pil`（零编译）、中文字体 `fonts-wqy-zenhei`，并开启 `631` 端口局域网管理。
3. **HP LaserJet 1020 自动配置与固件守护**：自动识别添加 `HP-LaserJet-1020` 为默认打印机并调优为 `600×600 DPI / A4`，自动配置开机服务（`hp1020-fw.service`）与 USB 热插拔规则（`99-hp1020-fw.rules`），灌固件前自动检查 `FWVER:` 防止重复灌入。
4. **创建轻量 Python 虚拟环境**：复用系统预编译二进制包安装依赖，适配 32 位 ARM 无报错。
5. **自动匹配下载 `cloudflared`**：自动识别 `armv7l` (`armhf`) / `aarch64` (`arm64`) / `x86_64` (`amd64`) 架构。
6. **配置开机自启主服务**：创建并启动 `forinprint.service`，默认监听 `8899` 端口。
7. **玩客云智能 4 态状态灯**（`forinprint-led.service`，仅检测到 RGB LED 时自动启用）：

| 指示灯颜色 | 亮灯方式 | 含义 |
| :--- | :--- | :--- |
| **红灯** | 常亮（默认） | 开机启动中、网线断开、已开启公网穿透但 Cloudflare 未连通，或主服务异常 |
| **黄灯** | 常亮 | 网络（含已开启的 Cloudflare 穿透）已连通，但未连接打印机或打印机脱机/故障 |
| **绿灯** | 常亮 | 网络已连通且打印机在线就绪，随时可打印 |
| **蓝灯** | 闪烁 | 正在打印或处理打印任务 |

8. **低频自动更新**（`forinprint-update.timer`）：开机 2 分钟后检查一次 + 每天早 07:00（随机错峰 15 分钟）定时检查一次；若正在打印会自动跳过，无新提交不重启，语法检查或重启异常时自动回滚旧版本。

### 3. 访问与开启公网穿透
- 安装完成后，在同局域网浏览器打开 **`http://<设备IP>:8899`** 即可使用。
- 如需外网远程打印，在局域网页面点击 **「扫码与设置」**：
  - **临时公网链接**：直接打开「开启公网穿透」开关即可自动生成随机公网地址。
  - **固定自定义域名（推荐）**：在 Cloudflare Zero Trust 新建一条 Tunnel，填入 Token 与自定义公网地址（如 `https://print.forin.cc`），并在 Cloudflare 隧道的「已发布的应用路由」中添加 Service URL：**`http://127.0.0.1:8899`**。
  - **多台设备提示**：若同时在线运行多台玩客云，请为每台设备在 Cloudflare 各自创建一条隧道和独立子域名（如 `print.forin.cc`、`print2.forin.cc`），切勿同时共用同一个 Token。

### 4. 添加其它品牌打印机（Epson / Canon / Brother / HP 等）
- **免驱 Wi-Fi / 网口 / 新款 USB 打印机**：打开 `https://<设备IP>:631/admin` → **Add Printer** → 选择带 `driverless` / `IPP Everywhere` 的驱动即可。
- **爱普生 / 佳能经典喷墨机**（如 Epson Stylus Photo R330）：
  ```bash
  apt-get update && apt-get install -y printer-driver-gutenprint
  ```
  安装后在 `631` 后台添加对应型号（如 `CUPS+Gutenprint`），ForinPrint 会自动识别其全部相纸、介质与最高精度。
- **其他常见开源驱动按需安装**：惠普多数机型 `apt-get install -y hplip`、兄弟激光机 `printer-driver-brlaser`、三星/施乐 `printer-driver-splix`。

### 5. Linux 日常更新与常用运维命令
```bash
# 一行拉取最新代码并重启服务（不重装依赖，几秒完成）
cd /opt/ForinPrint && (git pull https://gh-proxy.com/https://github.com/forincc/ForinPrint.git main || git pull https://ghfast.top/https://github.com/forincc/ForinPrint.git main || git pull https://github.com/forincc/ForinPrint.git main) && systemctl restart forinprint

# 立即手动触发一次自动更新检查（等同定时任务，支持镜像回退与异常回滚）
systemctl start forinprint-update.service && journalctl -u forinprint-update -n 20 --no-pager

# 查看主服务、状态灯与自动更新定时器状态
systemctl status forinprint forinprint-led
systemctl list-timers forinprint-update.timer

# 如需临时关闭自动更新
systemctl disable --now forinprint-update.timer

# 查看实时运行日志
journalctl -u forinprint -f
```

---

## 快速开始二：Windows 10 / 11

### 方式一：绿色免安装版（推荐，目标电脑无需安装 Python）
1. 下载或构建 **`ForinPrint_Windows_Portable.zip`** 并解压到任意目录（例如 `D:\ForinPrint`）。
2. 双击 **`ForinPrint.exe`**，程序将静默常驻右下角系统托盘并自动打开浏览器主界面（重复双击自动唤起，不冲突）。
3. 若页面顶部提示防火墙未放行，点击 **「一键放行防火墙」** 完成授权。
4. 在「扫码与设置」中按需开启 **「开机自启动」** 与 **「开启公网穿透」**，扫码即可打印。

### 方式二：从源码运行 / 本地重新打包
> 需要 Python 3.10+。

- **源码直接运行**：双击 [启动ForinPrint.bat](启动ForinPrint.bat)（或运行 `python run_server.py`；加 `--headless` 可无托盘纯后台运行）。
- **本地打包绿色版**：双击 [installer/build_windows.bat](installer/build_windows.bat)，自动生成 `dist\ForinPrint\ForinPrint.exe` 和 `dist\ForinPrint_Windows_Portable.zip`。

---

## 目录结构

```text
ForinPrint/
├── server/
│   ├── config.py             # 安全数据目录探测、配置缓存读写与滚动日志
│   ├── system_win.py         # Windows 托盘/自启/防火墙 & 跨平台 Cloudflare 隧道管理
│   ├── printer_engine.py     # Win32 GDI + Linux CUPS/foo2zjs 双引擎与硬件能力自动探测
│   ├── job_manager.py        # 顺序打印队列、历史持久化与完整参数重打
│   ├── folder_watcher.py     # 监控文件夹自动打印
│   └── main.py               # FastAPI 接口、流式上传与 PWA 静态托管
├── web/
│   ├── index.html            # 响应式 Web / PWA 主界面
│   ├── app.js                # 本地离线预览、智能预上传与打印机自适应前端逻辑
│   ├── styles.css            # 明暗主题与移动端/桌面端自适应样式
│   ├── sw.js                 # Service Worker 离线引擎缓存
│   └── vendor/               # 自托管离线引擎（pdf.js / pdf-lib / docx-preview / SheetJS）
├── clients/
│   └── print_cli.py          # 零依赖跨平台命令行打印客户端（macOS / Linux / Windows）
├── installer/
│   ├── install_armbian.sh    # Armbian / 玩客云一键全自动部署脚本
│   ├── auto_update.sh        # Linux / Armbian 低频自动更新与异常回滚脚本
│   ├── forinprint-led-monitor.py  # 玩客云 4 态智能状态灯守护程序
│   ├── build_windows.bat     # Windows 绿色便携版一键构建脚本
│   └── make_icon.py          # 应用图标生成脚本
├── ForinPrint.spec           # PyInstaller 无黑框打包配置
└── run_server.py             # 服务与托盘主入口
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
