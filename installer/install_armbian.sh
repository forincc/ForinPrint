#!/usr/bin/env bash
set -euo pipefail

# ForinPrint Armbian / 玩客云 (CUPS) 全家桶一键部署脚本
# 自动完成：
#   1. 北京时间 (Asia/Shanghai) + 国内阿里云/腾讯云 NTP 开机自动校时
#   2. CUPS 打印服务 + foo2zjs 驱动 (含 HP 1020 固件自动下发 & 600dpi/A4/gs 提速参数)
#   3. 系统预编译 Pillow / poppler-utils / 中文字体 + Python 轻量虚拟环境 (零编译)
#   4. Cloudflare 公网穿透组件 (自动匹配 armhf / arm64 / amd64)
#   5. ForinPrint systemd 开机自启 + 玩客云前面板 4 态智能状态灯 (绿常亮/蓝闪/黄/红)
#
# 用法：
#   sudo bash installer/install_armbian.sh
#   sudo bash installer/install_armbian.sh --with-office   # 额外安装 LibreOffice

WITH_OFFICE=0
for arg in "$@"; do
  case "$arg" in
    --with-office) WITH_OFFICE=1 ;;
  esac
done

if [ "$(id -u)" -ne 0 ]; then
  echo "[错误] 请使用 root 或 sudo 运行此脚本：sudo bash installer/install_armbian.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ARCH="$(uname -m)"

echo "============================================================"
echo "  ForinPrint Armbian / 玩客云 (CUPS) 全家桶一键部署"
echo "  安装目录: ${APP_DIR}"
echo "  CPU 架构: ${ARCH}"
echo "============================================================"

# ==================== 1. 时区与国内 NTP 自动校时 ====================
echo "[1/7] 配置北京时间与国内 NTP 开机自动校时..."
if command -v timedatectl >/dev/null 2>&1; then
  timedatectl set-timezone Asia/Shanghai 2>/dev/null || true
  mkdir -p /etc/systemd/timesyncd.conf.d
  cat > /etc/systemd/timesyncd.conf.d/cn-ntp.conf <<'EOF'
[Time]
NTP=ntp.aliyun.com time1.cloud.tencent.com cn.pool.ntp.org
FallbackNTP=ntp1.aliyun.com time2.cloud.tencent.com
EOF
  timedatectl set-ntp true 2>/dev/null || true
  systemctl enable --now systemd-timesyncd 2>/dev/null || true
  systemctl restart systemd-timesyncd 2>/dev/null || true
fi

# ==================== 2. 系统组件、CUPS 与打印机驱动 ====================
echo "[2/7] 安装基础组件、CUPS 服务、foo2zjs 驱动与中文字体..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
PKGS=(
  python3
  python3-venv
  python3-pip
  python3-pil
  poppler-utils
  cups
  cups-client
  printer-driver-foo2zjs
  fonts-wqy-zenhei
  curl
  ca-certificates
  usbutils
)
if [ "${WITH_OFFICE}" -eq 1 ]; then
  PKGS+=(libreoffice-writer libreoffice-calc libreoffice-impress)
fi
apt-get install -y --no-install-recommends "${PKGS[@]}"

systemctl enable --now cups

# 开启 CUPS 局域网管理界面 (631 端口)，便于按需添加其他品牌打印机
if command -v cupsctl >/dev/null 2>&1; then
  cupsctl --remote-admin --remote-any --share-printers 2>/dev/null || true
fi

# ==================== 3. HP LaserJet 1020 固件与自动下发配置 ====================
echo "[3/7] 检查 HP LaserJet 1020 固件并配置开机/热插拔自动下发..."
FW_DIR="/usr/share/foo2zjs/firmware"
FW_FILE="${FW_DIR}/sihp1020.dl"
mkdir -p "${FW_DIR}"

if [ ! -s "${FW_FILE}" ]; then
  # 优先尝试系统自带的 getweb 脚本或国内镜像下载 HP 1020 固件
  if command -v getweb >/dev/null 2>&1; then
    (cd /tmp && getweb 1020 >/dev/null 2>&1 || true)
    if [ -s /tmp/sihp1020.img ] && command -v arm2hpdl >/dev/null 2>&1; then
      arm2hpdl /tmp/sihp1020.img > "${FW_FILE}" 2>/dev/null || true
      rm -f /tmp/sihp1020.img
    fi
  fi
  if [ ! -s "${FW_FILE}" ]; then
    echo "  -> [提示] 若使用 HP LaserJet 1020，可从第一台玩客云拷贝 ${FW_FILE} 或执行 getweb 1020"
  fi
fi

# 若检测到 USB 已连接 HP LaserJet 1020 (03f0:2b17) 且 CUPS 尚未添加，则自动添加并设为默认 + 600dpi + A4 + gs
if lsusb 2>/dev/null | grep -qi "03f0:2b17"; then
  if ! lpstat -p HP-LaserJet-1020 >/dev/null 2>&1; then
    HP_URI="$(lpinfo -v 2>/dev/null | awk '/usb:\/\/HP\/LaserJet.*1020/{print $2; exit}')"
    HP_PPD="$(lpinfo -m 2>/dev/null | awk '/HP-LaserJet_1020.*foo2zjs-z1/{print $1; exit}')"
    if [ -n "${HP_URI}" ] && [ -n "${HP_PPD}" ]; then
      lpadmin -p HP-LaserJet-1020 -E -v "${HP_URI}" -m "${HP_PPD}" \
        -o Resolution=600x600dpi -o PageSize=A4 -o pdftops-renderer-default=gs -o printer-is-shared=true 2>/dev/null || true
      lpadmin -d HP-LaserJet-1020 2>/dev/null || true
      echo "  -> 已自动添加并优化 HP-LaserJet-1020 (600x600dpi / A4 / gs)"
    fi
  else
    lpadmin -p HP-LaserJet-1020 -o Resolution=600x600dpi -o PageSize=A4 -o pdftops-renderer-default=gs 2>/dev/null || true
    lpadmin -d HP-LaserJet-1020 2>/dev/null || true
  fi
fi

# 无论当前是否插着 HP 1020，都预置开机 & USB 热插拔自动下发固件服务（先检测 FWVER 防止重复灌入导致黄绿灯交替闪）
cat > /usr/local/bin/hp1020-load-fw.sh <<'EOF'
#!/usr/bin/env bash
sleep 3
FW="/usr/share/foo2zjs/firmware/sihp1020.dl"
[ -s "$FW" ] || exit 0
lsusb 2>/dev/null | grep -qi "03f0:2b17" || exit 0
# 若打印机已存在 FWVER 说明固件已在内存中，切勿重复下发（重复下发会导致 HP 1020 黄绿灯交替报错）
if lpinfo -l -v 2>/dev/null | grep -A 8 -i "LaserJet.*1020" | grep -qi "FWVER:"; then
  exit 0
fi
PRN="$(lpstat -v 2>/dev/null | awk '/LaserJet.*1020/{sub(/:$/, "", $3); print $3; exit}')"
PRN="${PRN:-HP-LaserJet-1020}"
/usr/bin/lp -d "$PRN" -o raw "$FW" >/dev/null 2>&1 || true
EOF
chmod +x /usr/local/bin/hp1020-load-fw.sh

cat > /etc/udev/rules.d/99-hp1020-fw.rules <<'EOF'
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="03f0", ATTR{idProduct}=="2b17", RUN+="/usr/local/bin/hp1020-load-fw.sh"
EOF
udevadm control --reload-rules 2>/dev/null || true

cat > /etc/systemd/system/hp1020-fw.service <<'EOF'
[Unit]
Description=Load HP LaserJet 1020 Firmware via CUPS
After=cups.service
Wants=cups.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/hp1020-load-fw.sh

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable hp1020-fw.service
# 仅在打印机未加载固件时自动灌一次，避免重复下发
/usr/local/bin/hp1020-load-fw.sh >/dev/null 2>&1 || true

# ==================== 4. Python 虚拟环境与轻量依赖 ====================
echo "[4/7] 创建 Python 虚拟环境并安装轻量依赖（复用系统预编译 Pillow，免编译）..."
cd "${APP_DIR}"
if [ ! -d ".venv" ]; then
  python3 -m venv --system-site-packages .venv
fi

PIP_MIRROR="https://pypi.tuna.tsinghua.edu.cn/simple"
if ! .venv/bin/pip install --no-cache-dir --prefer-binary -i "${PIP_MIRROR}" -r requirements.txt; then
  echo "[提示] 清华源安装受限，回退官方 PyPI 源..."
  .venv/bin/pip install --no-cache-dir --prefer-binary -r requirements.txt
fi

# ==================== 5. Cloudflare 公网穿透组件 ====================
echo "[5/7] 准备 Cloudflare 公网穿透组件 (cloudflared)..."
NEED_CF=1
if command -v cloudflared >/dev/null 2>&1; then
  if cloudflared --version >/dev/null 2>&1; then
    echo "  -> 已检测到可用 $(command -v cloudflared)"
    NEED_CF=0
  else
    echo "  -> 检测到现有 cloudflared 无法在当前架构执行，将重新下载匹配版本..."
  fi
fi

if [ "${NEED_CF}" -eq 1 ]; then
  case "${ARCH}" in
    aarch64|arm64) CF_BIN="cloudflared-linux-arm64" ;;
    armv7l|armv7|armhf) CF_BIN="cloudflared-linux-armhf" ;;
    arm*) CF_BIN="cloudflared-linux-arm" ;;
    x86_64|amd64) CF_BIN="cloudflared-linux-amd64" ;;
    *) CF_BIN="cloudflared-linux-386" ;;
  esac
  CF_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/${CF_BIN}"
  TMP_CF="/tmp/cloudflared.downloading"
  echo "  -> 下载 ${CF_BIN} ..."
  if curl -fL --connect-timeout 20 -o "${TMP_CF}" "https://ghfast.top/${CF_URL}" \
    || curl -fL --connect-timeout 25 -o "${TMP_CF}" "${CF_URL}"; then
    mv -f "${TMP_CF}" /usr/local/bin/cloudflared
    chmod +x /usr/local/bin/cloudflared
    echo "  -> cloudflared 已安装至 /usr/local/bin/cloudflared ($(/usr/local/bin/cloudflared --version 2>&1 | head -n 1))"
  else
    rm -f "${TMP_CF}"
    echo "  -> [警告] 暂时未能下载 cloudflared（不影响局域网打印，稍后可在网页开关自动重试）"
  fi
fi

# ==================== 6. ForinPrint 主服务开机自启 ====================
echo "[6/7] 配置 ForinPrint systemd 开机自启服务..."
cat > /etc/systemd/system/forinprint.service <<EOF
[Unit]
Description=ForinPrint Cross-Platform Remote Print Server
After=network-online.target cups.service
Wants=network-online.target cups.service

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
ExecStart=${APP_DIR}/.venv/bin/python ${APP_DIR}/run_server.py --headless
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1
Environment=LC_ALL=C.UTF-8
Environment=LANG=C.UTF-8

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable forinprint.service
systemctl restart forinprint.service

# ==================== 7. 玩客云前面板 4 态智能状态灯 ====================
echo "[7/7] 配置玩客云前面板 4 态智能状态灯 (绿常亮=就绪 / 蓝闪=打印中 / 黄=需注意 / 红=异常)..."
if ls /sys/class/leds/ 2>/dev/null | grep -qiE "red|green|blue"; then
  systemctl disable --now onecloud-led-green.service 2>/dev/null || true

  cat > /usr/local/bin/forinprint-led-monitor.py <<'EOF'
#!/usr/bin/env python3
import json
import time
import urllib.request
from pathlib import Path

BASE_URL = "http://127.0.0.1:8899"
POLL_SEC = 5.0


def find_leds():
    leds = {"red": None, "green": None, "blue": None}
    root = Path("/sys/class/leds")
    if not root.is_dir():
        return leds
    for p in sorted(root.iterdir()):
        if not p.is_dir():
            continue
        low = p.name.lower()
        for color in ("red", "green", "blue"):
            if color in low and leds[color] is None:
                leds[color] = p
    return leds


def get_max_b(path):
    try:
        return (path / "max_brightness").read_text().strip() or "1"
    except OSError:
        return "1"


def set_led(path, mode):
    if path is None:
        return False
    trig = path / "trigger"
    bright = path / "brightness"
    max_b = get_max_b(path)
    try:
        if mode == "blink":
            triggers = trig.read_text() if trig.exists() else ""
            if "timer" in triggers:
                trig.write_text("timer")
                d_on = path / "delay_on"
                d_off = path / "delay_off"
                if d_on.exists():
                    d_on.write_text("350")
                if d_off.exists():
                    d_off.write_text("350")
                return True
            trig.write_text("none")
            bright.write_text(max_b)
            return False
        elif mode == "on":
            trig.write_text("none")
            bright.write_text(max_b)
        else:
            trig.write_text("none")
            bright.write_text("0")
    except OSError:
        pass
    return False


def fetch_json(endpoint):
    req = urllib.request.Request(f"{BASE_URL}{endpoint}", headers={"Host": "127.0.0.1:8899"})
    with urllib.request.urlopen(req, timeout=2.5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def has_network_link():
    """仅检测真实物理网卡（eth*/en*/wlan*/wl*）的链路 carrier 状态，过滤虚拟隧道接口"""
    net_root = Path("/sys/class/net")
    if not net_root.is_dir():
        return True
    checked_any = False
    for iface in net_root.iterdir():
        name = iface.name
        if not name.startswith(("eth", "en", "wlan", "wl")):
            continue
        carrier_file = iface / "carrier"
        oper_file = iface / "operstate"
        checked_any = True
        try:
            if carrier_file.exists():
                if carrier_file.read_text().strip() == "1":
                    return True
                continue
            if oper_file.exists() and oper_file.read_text().strip() == "up":
                return True
        except OSError:
            continue
    return not checked_any


def detect_state():
    # 0. 物理网线断开 / 无网络链路 -> 立即红灯
    if not has_network_link():
        return "error"

    try:
        boot = fetch_json("/api/bootstrap")
    except Exception:
        return "error"

    jobs = boot.get("jobs") or []
    printers = (boot.get("printers") or {}).get("printers") or []
    host = boot.get("host_status") or {}
    tunnel = host.get("tunnel") or {}

    if any(j.get("status") in ("queued", "printing") for j in jobs):
        return "printing"
    if any(p.get("status_level") == "busy" for p in printers):
        return "printing"
    if tunnel.get("phase") == "error":
        return "error"
    if tunnel.get("starting") or (tunnel.get("enabled") and tunnel.get("phase") != "running"):
        return "warn"
    if not printers or not any(p.get("status_level") == "ready" for p in printers):
        return "warn"
    return "ready"


def apply_state(leds, st):
    mapping = {
        "ready":    ("off", "on",  "off"),
        "printing": ("off", "off", "blink"),
        "warn":     ("on",  "on",  "off"),
        "error":    ("on",  "off", "off"),
    }
    r, g, b = mapping.get(st, ("on", "off", "off"))
    set_led(leds["red"], r)
    set_led(leds["green"], g)
    hw_blink = set_led(leds["blue"], b)
    return st == "printing" and not hw_blink


def main():
    leds = find_leds()
    last_state = None
    sw_blink = False
    blink_on = True
    next_poll = 0.0

    while True:
        now = time.monotonic()
        if now >= next_poll:
            st = detect_state()
            if st != last_state:
                sw_blink = apply_state(leds, st)
                last_state = st
                blink_on = True
            next_poll = now + (1.5 if st == "printing" else POLL_SEC)

        if sw_blink and leds["blue"] is not None:
            blink_on = not blink_on
            try:
                (leds["blue"] / "brightness").write_text(get_max_b(leds["blue"]) if blink_on else "0")
            except OSError:
                pass
            time.sleep(0.35)
        else:
            time.sleep(0.5)


if __name__ == "__main__":
    main()
EOF
  chmod +x /usr/local/bin/forinprint-led-monitor.py

  cat > /etc/systemd/system/forinprint-led.service <<'EOF'
[Unit]
Description=ForinPrint Status LED Monitor for OneCloud
After=forinprint.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/forinprint-led-monitor.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable forinprint-led.service
  systemctl restart forinprint-led.service
  echo "  -> 玩客云智能状态灯服务已启动"
else
  echo "  -> 未检测到 RGB 前面板 LED，跳过状态灯配置"
fi

# ==================== 汇总输出 ====================
sleep 2
LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
LAN_IP="${LAN_IP:-127.0.0.1}"

echo ""
echo "============================================================"
echo "  ForinPrint 玩客云全家桶部署完成！"
echo "  当前时间: $(date '+%Y-%m-%d %H:%M:%S (%Z)')"
echo "  打印与管理地址: http://${LAN_IP}:8899"
echo "  CUPS 驱动管理 : https://${LAN_IP}:631"
echo "------------------------------------------------------------"
echo "  提示灯说明: 绿常亮=就绪 | 蓝闪烁=打印中 | 黄=脱机/重连 | 红=异常"
echo "  查看主服务: systemctl status forinprint"
echo "  查看状态灯: systemctl status forinprint-led"
echo "============================================================"
echo ""
echo "当前 CUPS 检测到的打印机："
lpstat -p -d 2>/dev/null || echo "  (暂未检测到打印机，请插上打印机后访问 https://${LAN_IP}:631 添加)"
