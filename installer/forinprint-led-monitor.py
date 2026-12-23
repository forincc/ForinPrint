#!/usr/bin/env python3
"""ForinPrint 玩客云 (OneCloud) 前面板 4 态智能状态灯守护程序。

状态定义：
  - 绿灯常亮 (ready)   : 网络正常、ForinPrint 运行正常、打印机就绪
  - 蓝灯闪烁 (printing): 正在打印或有排队任务
  - 黄灯常亮 (warn)    : 打印机脱机/缺纸/未连接，或公网穿透正在重连
  - 红灯常亮 (error)   : 物理网线断开、ForinPrint 服务未就绪/异常或隧道报错
"""

import json
import time
import urllib.request
from pathlib import Path

BASE_URL = "http://127.0.0.1:8899"
POLL_SEC = 5.0
FAST_POLL_SEC = 1.5
ERROR_CONFIRM_COUNT = 2
BOOT_NET_GRACE_SEC = 8.0
BOOT_API_GRACE_SEC = 35.0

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
    # 0. 物理网线断开 / 无网络链路
    if not has_network_link():
        return "error_net"

    try:
        boot = fetch_json("/api/bootstrap")
    except Exception:
        return "error_api"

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
        return "warn_tunnel"
    if not printers or not any(p.get("status_level") == "ready" for p in printers):
        return "warn"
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
    started_at = time.monotonic()
    last_state = None
    ever_connected = False
    error_streak = 0
    sw_blink = False
    blink_on = True
    next_poll = 0.0

    while True:
        now = time.monotonic()
        if now >= next_poll:
            elapsed = now - started_at
            raw_st = detect_state()
            is_err = raw_st in ("error", "error_net", "error_api")

            if is_err:
                error_streak += 1
                # 开机冷启动宽限：内核通常已点亮绿灯，等待 8899 服务/网卡完成初始化前暂不切红灯，消除红->绿->红->绿闪跳
                if not ever_connected:
                    grace = BOOT_NET_GRACE_SEC if raw_st == "error_net" else BOOT_API_GRACE_SEC
                    st = None if elapsed < grace else "error"
                elif last_state is not None and error_streak < ERROR_CONFIRM_COUNT:
                    # 已正常运行后偶发单次超时/闪断，连续确认 2 次才切红灯
                    st = last_state
                else:
                    st = "error"
            else:
                error_streak = 0
                if raw_st == "warn_tunnel":
                    # 开机刚启动时隧道重连需要几秒，在冷启动宽限期内暂不闪黄灯，超时未连上再切黄灯
                    if not ever_connected and elapsed < BOOT_API_GRACE_SEC:
                        st = None
                    else:
                        ever_connected = True
                        st = "warn"
                else:
                    ever_connected = True
                    st = raw_st

            if st is not None and (st != last_state or led_needs_reapply(leds, st)):
                sw_blink = apply_state(leds, st)
                last_state = st
                blink_on = True

            # 启动等待阶段、打印中或正在二次确认异常时缩短轮询间隔，加快状态收敛
            fast = (not ever_connected) or (st == "printing") or (is_err and error_streak < ERROR_CONFIRM_COUNT)
            next_poll = now + (FAST_POLL_SEC if fast else POLL_SEC)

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
