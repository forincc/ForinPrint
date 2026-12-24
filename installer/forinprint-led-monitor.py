#!/usr/bin/env python3
"""ForinPrint 玩客云 (OneCloud) 前面板 4 态智能状态灯守护程序。

状态定义（逐级就绪）：
  - 红灯常亮 (error)   : 默认状态（开机初始化中）、网线断开、已开启公网穿透但 Cloudflare 未连通，或主服务异常
  - 黄灯常亮 (warn)    : 网络已通（网线已连且 Cloudflare 已连通，若未开启穿透则仅需局域网），但未连接打印机或打印机脱机/故障
  - 绿灯常亮 (ready)   : 网络已通且打印机在线就绪，随时可打印
  - 蓝灯闪烁 (printing): 正在打印或有排队打印任务
"""

import json
import time
import urllib.request
from pathlib import Path

BASE_URL = "http://127.0.0.1:8899"
POLL_SEC = 5.0
FAST_POLL_SEC = 1.5
ERROR_CONFIRM_COUNT = 2
TUNNEL_RECONNECT_CONFIRM_COUNT = 4

STATE_LED_MAP = {
    "ready":    ("off", "on",  "off"),
    "printing": ("off", "off", "blink"),
    "warn":     ("on",  "on",  "off"),
    "error":    ("on",  "off", "off"),
}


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


def read_brightness(path):
    if path is None:
        return None
    try:
        return (path / "brightness").read_text().strip()
    except OSError:
        return None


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
    with urllib.request.urlopen(req, timeout=5.0) as resp:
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
    # 1. 无物理网络连接 -> 红灯
    if not has_network_link():
        return "error"

    # 2. ForinPrint 主服务尚未就绪或无响应 -> 红灯
    try:
        boot = fetch_json("/api/bootstrap")
    except Exception:
        return "error"

    jobs = boot.get("jobs") or []
    printers = (boot.get("printers") or {}).get("printers") or []
    host = boot.get("host_status") or {}
    tunnel = host.get("tunnel") or {}

    # 3. 正在打印或有排队任务 -> 蓝灯闪烁
    if any(j.get("status") in ("queued", "printing") for j in jobs):
        return "printing"
    if any(p.get("status_level") == "busy" for p in printers):
        return "printing"

    # 4. 若已开启公网穿透，必须连通 Cloudflare (phase == "running") 才算网络就绪，否则红灯
    tunnel_phase = str(tunnel.get("phase") or "idle").lower()
    tunnel_required = bool(
        tunnel.get("enabled")
        or tunnel.get("starting")
        or tunnel_phase in ("downloading", "starting", "error")
    )
    if tunnel_required and tunnel_phase != "running":
        return "error_tunnel" if tunnel_phase in ("downloading", "starting") else "error"

    # 5. 网络（及已开启的 Cloudflare）已连通，但未连接打印机或打印机非就绪 -> 黄灯
    if not printers or not any(p.get("status_level") == "ready" for p in printers):
        return "warn"

    # 6. 网络已通 + 打印机就绪 -> 绿灯
    return "ready"


def apply_state(leds, st):
    r, g, b = STATE_LED_MAP.get(st, ("on", "off", "off"))
    set_led(leds["red"], r)
    set_led(leds["green"], g)
    hw_blink = set_led(leds["blue"], b)
    return st == "printing" and not hw_blink


def led_needs_reapply(leds, st):
    """检查非闪烁态下 LED 是否被系统其他启动脚本改写，若有漂移则自动纠正"""
    if st is None or st == "printing":
        return False
    expected = STATE_LED_MAP.get(st, ("on", "off", "off"))
    for color, mode in zip(("red", "green", "blue"), expected):
        path = leds.get(color)
        if path is None:
            continue
        cur = read_brightness(path)
        if cur is None:
            continue
        is_on = cur != "0"
        if (mode == "on") != is_on:
            return True
    return False


def main():
    leds = find_leds()
    last_state = "error"
    ever_online = False
    error_streak = 0
    sw_blink = False
    blink_on = True
    next_poll = 0.0

    # 默认红灯：若启动时 LED 节点已就绪立即接管；若驱动尚未加载完，循环中会自动重扫并在节点出现瞬间切红灯
    if any(leds.values()):
        apply_state(leds, "error")

    while True:
        # 容错重扫：防止开机极早期 /sys/class/leds 尚未由 udev/内核注册完成导致 leds 全为 None 空转
        if not all(leds.values()):
            fresh = find_leds()
            if fresh != leds:
                leds = fresh
                if any(leds.values()):
                    sw_blink = apply_state(leds, last_state)
                    blink_on = True

        now = time.monotonic()
        if now >= next_poll:
            raw_st = detect_state()
            is_err = raw_st in ("error", "error_tunnel")
            if is_err:
                error_streak += 1
                confirm_need = (
                    TUNNEL_RECONNECT_CONFIRM_COUNT if raw_st == "error_tunnel" else ERROR_CONFIRM_COUNT
                )
                # 已正常运行后再遇到偶发单次超时或 Cloudflare 短暂重连时，连续确认达阈值才切红灯，避免瞬时抖动回闪红灯
                if ever_online and last_state != "error" and error_streak < confirm_need:
                    st = last_state
                else:
                    st = "error"
            else:
                error_streak = 0
                ever_online = True
                st = raw_st

            if any(leds.values()) and (st != last_state or led_needs_reapply(leds, st)):
                sw_blink = apply_state(leds, st)
                last_state = st
                blink_on = True
            elif not any(leds.values()):
                last_state = st

            # 启动等待连通、打印中或异常确认中采用 1.5s 快速轮询，加快切灯响应
            confirm_need = (
                TUNNEL_RECONNECT_CONFIRM_COUNT if raw_st == "error_tunnel" else ERROR_CONFIRM_COUNT
            )
            fast = (not ever_online) or (st == "printing") or (is_err and error_streak < confirm_need)
            next_poll = now + (FAST_POLL_SEC if fast else POLL_SEC)

        if sw_blink and leds["blue"] is not None:
            blink_on = not blink_on
            try:
                (leds["blue"] / "brightness").write_text(get_max_b(leds["blue"]) if blink_on else "0")
            except OSError:
                pass
            time.sleep(0.35)
        else:
            time.sleep(0.3 if not any(leds.values()) else 0.5)


if __name__ == "__main__":
    main()
