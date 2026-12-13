#!/usr/bin/env bash
set -euo pipefail

# ForinPrint Armbian / Debian / Ubuntu (CUPS) 一键部署与开机自启脚本
# 特别针对玩客云 (armv7l)、树莓派、N1 (aarch64) 等低功耗盒子优化：零 C++ 编译、低内存占用
#
# 用法：
#   sudo bash installer/install_armbian.sh
#   sudo bash installer/install_armbian.sh --with-office   # 额外安装 LibreOffice 支持 Word/Excel/PPT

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
echo "  ForinPrint Armbian / Linux (CUPS) 一键部署"
echo "  安装目录: ${APP_DIR}"
echo "  CPU 架构: ${ARCH}"
echo "============================================================"

echo "[1/5] 安装系统基础组件 (poppler-utils / python3-pil / 中文字体 / CUPS 客户端)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
PKGS=(
  python3
  python3-venv
  python3-pip
  python3-pil
  poppler-utils
  cups-client
  fonts-wqy-zenhei
  curl
  ca-certificates
)
if [ "${WITH_OFFICE}" -eq 1 ]; then
  PKGS+=(libreoffice-writer libreoffice-calc libreoffice-impress)
fi
apt-get install -y --no-install-recommends "${PKGS[@]}"

echo "[2/5] 创建 Python 虚拟环境并安装轻量依赖（复用系统预编译 Pillow，免编译）..."
cd "${APP_DIR}"
if [ ! -d ".venv" ]; then
  python3 -m venv --system-site-packages .venv
fi

PIP_MIRROR="https://pypi.tuna.tsinghua.edu.cn/simple"
if ! .venv/bin/pip install --no-cache-dir --prefer-binary -i "${PIP_MIRROR}" -r requirements.txt; then
  echo "[提示] 清华源安装受限，回退官方 PyPI 源..."
  .venv/bin/pip install --no-cache-dir --prefer-binary -r requirements.txt
fi

echo "[3/5] 准备 Cloudflare 公网穿透组件 (cloudflared)..."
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

echo "[4/5] 配置 systemd 开机自启服务 (forinprint.service)..."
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

echo "[5/5] 校验服务状态与 CUPS 打印机..."
sleep 2
LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
LAN_IP="${LAN_IP:-127.0.0.1}"

echo ""
echo "============================================================"
echo "  ForinPrint 部署完成！"
echo "  局域网管理与打印地址: http://${LAN_IP}:8899"
echo "  打开后在「扫码与设置」即可配置公网穿透 Token 与访问密码"
echo "------------------------------------------------------------"
echo "  常用运维命令："
echo "    查看状态: systemctl status forinprint"
echo "    查看日志: journalctl -u forinprint -f"
echo "    重启服务: systemctl restart forinprint"
echo "============================================================"
echo ""
echo "当前 CUPS 检测到的打印机："
lpstat -p -d 2>/dev/null || echo "  (暂未检测到 CUPS 打印机，请确认 CUPS 已添加打印机)"
