#!/usr/bin/env bash
set -euo pipefail

# ForinPrint Linux / Armbian 自动检查更新脚本
# 特点：
#   1. 多镜像自动回退（gh-proxy.com -> ghfast.top -> github.com），带超时保护
#   2. 远端无新提交时 0 操作，不重启打印服务
#   3. 检测到正在打印/排队任务时自动跳过，绝不打断打印
#   4. 保留 data/ 与 .venv/ 用户数据，依赖变更自动安装，状态灯脚本变更自动同步
#   5. 更新前语法校验 + 重启健康检查，异常时自动回滚旧版本

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${FORINPRINT_APP_DIR:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
BRANCH="${FORINPRINT_BRANCH:-main}"
REPO_URL="https://github.com/forincc/ForinPrint.git"
MIRRORS=(
  "https://gh-proxy.com/${REPO_URL}"
  "https://ghfast.top/${REPO_URL}"
  "${REPO_URL}"
)

log() {
  echo "[forinprint-update] $(date '+%Y-%m-%d %H:%M:%S') $*"
}

cd "${APP_DIR}"

if [ ! -d ".git" ]; then
  log "目录 ${APP_DIR} 不是 Git 仓库，跳过自动更新"
  exit 0
fi

# 1. 若当前有正在打印或排队中的任务，跳过本次更新
if command -v python3 >/dev/null 2>&1; then
  HAS_ACTIVE="$(python3 - <<'PY' 2>/dev/null || echo "0"
import json, urllib.request
try:
    req = urllib.request.Request("http://127.0.0.1:8899/api/jobs?limit=20", headers={"Host": "127.0.0.1:8899"})
    with urllib.request.urlopen(req, timeout=3) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    jobs = data.get("jobs") or []
    print("1" if any(j.get("status") in ("queued", "printing") for j in jobs) else "0")
except Exception:
    print("0")
PY
)"
  if [ "${HAS_ACTIVE}" = "1" ]; then
    log "检测到正在进行的打印任务，推迟到下次再更新"
    exit 0
  fi
fi

# 2. 从镜像或 GitHub 拉取最新提交信息（仅 fetch，不动工作区）
export GIT_TERMINAL_PROMPT=0
export GIT_HTTP_LOW_SPEED_LIMIT=1024
export GIT_HTTP_LOW_SPEED_TIME=20

FETCHED=0
for url in "${MIRRORS[@]}"; do
  if git -c http.version=HTTP/1.1 fetch --quiet "${url}" "${BRANCH}" 2>/dev/null; then
    FETCHED=1
    break
  fi
done

if [ "${FETCHED}" -ne 1 ]; then
  log "暂时无法连接 GitHub 及加速镜像，跳过本次更新"
  exit 0
fi

LOCAL_REV="$(git rev-parse HEAD)"
REMOTE_REV="$(git rev-parse FETCH_HEAD)"

if [ "${LOCAL_REV}" = "${REMOTE_REV}" ]; then
  log "当前已是最新版本 (${LOCAL_REV:0:7})，无需更新"
  exit 0
fi

CHANGED_FILES="$(git diff --name-only "${LOCAL_REV}" "${REMOTE_REV}" 2>/dev/null || true)"
log "发现新版本: ${LOCAL_REV:0:7} -> ${REMOTE_REV:0:7}，开始应用更新..."

# 3. 优先快进合并，若本地追踪文件有轻微冲突则以远端为准（保留未追踪的 data/ 和 .venv/）
if ! git merge --ff-only --quiet FETCH_HEAD 2>/dev/null; then
  git reset --hard --quiet FETCH_HEAD
fi

# 4. 校验 Python 语法，若异常立即回滚
PY_BIN="${APP_DIR}/.venv/bin/python"
[ -x "${PY_BIN}" ] || PY_BIN="python3"
if ! "${PY_BIN}" -m py_compile "${APP_DIR}"/run_server.py "${APP_DIR}"/server/*.py 2>/dev/null; then
  log "新版本语法校验失败，自动回滚至 ${LOCAL_REV:0:7}"
  git reset --hard --quiet "${LOCAL_REV}"
  exit 1
fi

# 5. 若依赖列表变化，自动增量安装依赖
if echo "${CHANGED_FILES}" | grep -qx "requirements.txt"; then
  if [ -x "${APP_DIR}/.venv/bin/pip" ]; then
    log "检测到 requirements.txt 变更，更新 Python 依赖..."
    "${APP_DIR}/.venv/bin/pip" install --no-cache-dir --prefer-binary -i https://pypi.tuna.tsinghua.edu.cn/simple -r "${APP_DIR}/requirements.txt" >/dev/null 2>&1 \
      || "${APP_DIR}/.venv/bin/pip" install --no-cache-dir --prefer-binary -r "${APP_DIR}/requirements.txt" >/dev/null 2>&1 \
      || log "警告：pip 增量更新未完全成功，继续使用现有环境"
  fi
fi

chmod +x "${APP_DIR}/installer/auto_update.sh" 2>/dev/null || true

# 6. 若玩客云状态灯脚本或服务配置有更新，同步到系统目录并重启状态灯服务
LED_SRC="${APP_DIR}/installer/forinprint-led-monitor.py"
LED_DST="/usr/local/bin/forinprint-led-monitor.py"
LED_SVC="/etc/systemd/system/forinprint-led.service"
LED_CHANGED=0
if [ -f "${LED_SRC}" ] && [ -f "${LED_DST}" ]; then
  if ! cmp -s "${LED_SRC}" "${LED_DST}"; then
    cp -f "${LED_SRC}" "${LED_DST}"
    chmod +x "${LED_DST}"
    LED_CHANGED=1
  fi
fi
if [ -f "${LED_SVC}" ] && ! grep -q "^After=local-fs\.target systemd-udevd\.service" "${LED_SVC}"; then
  cat > "${LED_SVC}" <<'EOF'
[Unit]
Description=ForinPrint Status LED Monitor for OneCloud
After=local-fs.target systemd-udevd.service

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/forinprint-led-monitor.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload 2>/dev/null || true
  systemctl reenable forinprint-led.service 2>/dev/null || true
  LED_CHANGED=1
fi
if [ -f "${LED_SVC}" ] && systemctl is-enabled armbian-led-state.service >/dev/null 2>&1; then
  systemctl disable --now armbian-led-state.service 2>/dev/null || true
  LED_CHANGED=1
fi
if [ -f "${LED_SVC}" ] && [ ! -f /etc/udev/rules.d/10-forinprint-led.rules ]; then
  cat > /etc/udev/rules.d/10-forinprint-led.rules <<'EOF'
ACTION=="add", SUBSYSTEM=="leds", KERNEL=="*green*", ATTR{trigger}="none", ATTR{brightness}="0"
ACTION=="add", SUBSYSTEM=="leds", KERNEL=="*blue*", ATTR{trigger}="none", ATTR{brightness}="0"
ACTION=="add", SUBSYSTEM=="leds", KERNEL=="*red*", ATTR{trigger}="none", ATTR{brightness}="1"
EOF
  udevadm control --reload-rules 2>/dev/null || true
fi
if [ "${LED_CHANGED}" -eq 1 ]; then
  systemctl restart forinprint-led.service 2>/dev/null || true
  log "已同步更新玩客云状态灯服务"
fi

# 7. 重启主服务并做健康检查，异常时自动回滚
if systemctl list-unit-files 2>/dev/null | grep -q "^forinprint\.service"; then
  systemctl restart forinprint.service
  sleep 4
  if ! systemctl is-active --quiet forinprint.service; then
    log "重启后主服务异常，自动回滚至 ${LOCAL_REV:0:7}"
    git reset --hard --quiet "${LOCAL_REV}"
    systemctl restart forinprint.service || true
    exit 1
  fi
fi

log "已成功更新至 ${REMOTE_REV:0:7} 并完成服务重启"
