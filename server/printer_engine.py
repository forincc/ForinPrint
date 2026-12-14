import base64
import functools
import io
import logging
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("ForinPrint")

from PIL import Image, ImageDraw, ImageFont, ImageOps

try:
    import pymupdf as fitz  # PyMuPDF

    HAS_FITZ = True
except ImportError:
    fitz = None  # type: ignore
    HAS_FITZ = False

try:
    import pythoncom
    import win32com.client
    import win32con
    import win32print
    import win32ui
    from PIL import ImageWin

    HAS_WIN32 = True
except ImportError:
    ImageWin = None  # type: ignore
    HAS_WIN32 = False


SUPPORTED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif", ".tif", ".tiff"}
SUPPORTED_PDF_EXTS = {".pdf"}
SUPPORTED_TEXT_EXTS = {".txt", ".md", ".log", ".csv", ".json", ".xml", ".py", ".ini"}
SUPPORTED_OFFICE_EXTS = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".rtf"}
ALL_SUPPORTED_EXTS = (
    SUPPORTED_IMAGE_EXTS | SUPPORTED_PDF_EXTS | SUPPORTED_TEXT_EXTS | SUPPORTED_OFFICE_EXTS
)


def decode_printer_status(status: int) -> Tuple[str, bool, str, str]:
    """
    将 Windows 打印机状态码完整归类为 4 种通用状态（兼容激光 / 喷墨 / 热敏 / 网络打印机）：
      - ready   (绿): 就绪 / 省电休眠可唤醒
      - busy    (蓝): 打印中 / 处理中 / 预热 / 传输中
      - error   (橙): 故障或需人工处理（缺纸、卡纸、缺墨/碳粉、机盖打开、已暂停等，不再细分展示）
      - offline (灰): 脱机 / 不可用 / 未连接
    返回: (简洁状态文案, 是否可提交打印, 状态级别, 底层详细说明)
    """
    if status == 0:
        return "就绪", True, "ready", "就绪"

    # 覆盖 Win32 PRINTER_STATUS_* 全部 27 个官方状态位
    detail_flags = [
        (0x00000001, "已暂停"),
        (0x00000002, "设备错误"),
        (0x00000004, "正在删除任务"),
        (0x00000008, "卡纸"),
        (0x00000010, "缺纸"),
        (0x00000020, "等待手动送纸"),
        (0x00000040, "纸张问题"),
        (0x00000080, "脱机"),
        (0x00000100, "数据传输中"),
        (0x00000200, "忙碌"),
        (0x00000400, "正在打印"),
        (0x00000800, "出纸盒满"),
        (0x00001000, "设备不可用"),
        (0x00002000, "等待中"),
        (0x00004000, "处理中"),
        (0x00008000, "初始化中"),
        (0x00010000, "预热中"),
        (0x00020000, "耗材不足"),
        (0x00040000, "缺少耗材"),
        (0x00080000, "页面无法打印"),
        (0x00100000, "需要人工处理"),
        (0x00200000, "内存不足"),
        (0x00400000, "机盖打开"),
        (0x00800000, "未连接"),
        (0x01000000, "省电休眠"),
        (0x02000000, "打印服务脱机"),
        (0x04000000, "驱动需更新"),
    ]
    matched = [label for bit, label in detail_flags if status & bit]
    detail_text = " / ".join(matched) if matched else f"状态码 0x{status:X}"

    offline_bits = 0x00000080 | 0x00001000 | 0x00800000 | 0x02000000
    error_bits = (
        0x00000001
        | 0x00000002
        | 0x00000008
        | 0x00000010
        | 0x00000020
        | 0x00000040
        | 0x00000800
        | 0x00020000
        | 0x00040000
        | 0x00080000
        | 0x00100000
        | 0x00200000
        | 0x00400000
        | 0x04000000
    )
    busy_bits = (
        0x00000004
        | 0x00000100
        | 0x00000200
        | 0x00000400
        | 0x00002000
        | 0x00004000
        | 0x00008000
        | 0x00010000
    )

    if status & offline_bits:
        return "脱机", False, "offline", detail_text
    if status & error_bits:
        return "异常", False, "error", detail_text
    if status & busy_bits:
        return "忙碌", True, "busy", detail_text
    # 其余（如 0x01000000 省电休眠）均可直接唤醒打印，归为 ready
    return "就绪", True, "ready", detail_text


_PRINTER_CACHE_LOCK = threading.Lock()
_PRINTER_CACHE_DATA: List[Dict[str, Any]] = []
_PRINTER_CACHE_TS: float = 0.0
_PRINTER_CACHE_TTL: float = 6.0
_PRINTER_REFRESHING: bool = False

_PREVIEW_CACHE_LOCK = threading.Lock()
_PREVIEW_CACHE: "OrderedDict[Tuple[str, int, int], Tuple[bytes, str]]" = OrderedDict()
_PREVIEW_CACHE_MAX = 64
# Pillow FreeTypeFont 底层共享 C FT_Face 状态，并发测量/绘制易触发异常，串行加锁确保高并发预览 100% 稳定
_TEXT_RENDER_LOCK = threading.RLock()


def _preview_cache_get(key: Tuple[str, int, int]) -> Optional[Tuple[bytes, str]]:
    with _PREVIEW_CACHE_LOCK:
        val = _PREVIEW_CACHE.get(key)
        if val is not None:
            _PREVIEW_CACHE.move_to_end(key)
        return val


def _preview_cache_set(key: Tuple[str, int, int], value: Tuple[bytes, str]) -> None:
    with _PREVIEW_CACHE_LOCK:
        _PREVIEW_CACHE[key] = value
        _PREVIEW_CACHE.move_to_end(key)
        while len(_PREVIEW_CACHE) > _PREVIEW_CACHE_MAX:
            _PREVIEW_CACHE.popitem(last=False)


def _make_preview_cache_key(file_path: Path, page_index: int) -> Tuple[str, int, int]:
    try:
        st = file_path.stat()
        mtime_ns = st.st_mtime_ns
    except OSError:
        mtime_ns = 0
    return (str(file_path.resolve()), mtime_ns, int(page_index))


_IS_LOW_POWER_ARM = os.name != "nt" and (platform.machine() or "").lower().startswith("arm")
_RESAMPLE_FILTER = Image.Resampling.BILINEAR if _IS_LOW_POWER_ARM else Image.Resampling.LANCZOS

_HAS_WEBP = False
try:
    from PIL import features as _pil_features

    # 32 位低算力 ARM (如玩客云 armv7l) 上 libwebp 编码较慢，优先用极速 libjpeg-turbo
    _HAS_WEBP = bool(_pil_features.check("webp")) and not _IS_LOW_POWER_ARM
except Exception:
    _HAS_WEBP = False


def encode_preview_pil(img: Image.Image, quality: int = 72) -> Tuple[bytes, str]:
    """将预览 PIL 图像快速压缩为极小体积 WebP（兜底 JPEG），相比 PNG 体积减少 75%~95%"""
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    if _HAS_WEBP:
        img.save(buf, format="WEBP", quality=quality, method=0)
        return buf.getvalue(), "image/webp"
    img.save(buf, format="JPEG", quality=76, subsampling=2)
    return buf.getvalue(), "image/jpeg"


def _list_printers_cups() -> List[Dict[str, Any]]:
    """通过单次 CUPS CLI（直连本地 Unix Socket）枚举打印机与 4 态状态，零 DNS/多次子进程开销"""
    lpstat_bin = shutil.which("lpstat")
    if not lpstat_bin:
        return []

    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    cmd = [lpstat_bin]
    if Path("/run/cups/cups.sock").exists():
        cmd.extend(["-h", "/run/cups/cups.sock"])
    elif Path("/var/run/cups/cups.sock").exists():
        cmd.extend(["-h", "/var/run/cups/cups.sock"])
    cmd.extend(["-p", "-d", "-o"])

    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            env=env,
        )
        out = proc.stdout or ""
    except Exception:
        return []

    default_printer = ""
    jobs_per_printer: Dict[str, int] = {}
    printers_raw: List[Dict[str, str]] = []
    in_printer_block = False

    for raw_line in out.splitlines():
        line = raw_line.strip()
        if not line:
            in_printer_block = False
            continue
        if raw_line.startswith("printer "):
            in_printer_block = True
            m = re.match(r"^printer\s+(\S+)\s+(.*)$", line)
            if m:
                printers_raw.append({"name": m.group(1), "state_line": m.group(2), "extra": ""})
            continue
        if in_printer_block and raw_line.startswith(("\t", " ")):
            if printers_raw and line not in ("-", "Alerts: none"):
                prev_extra = printers_raw[-1]["extra"]
                printers_raw[-1]["extra"] = f"{prev_extra} / {line}".strip(" /")
            continue

        in_printer_block = False
        if line.startswith("system default destination:"):
            default_printer = line.split(":", 1)[1].strip()
            continue
        if line.startswith("no system default destination"):
            continue
        # 其余非缩进行如 "HP-LaserJet-1020-15 root 1024 ..." 为排队任务
        parts = line.split()
        if len(parts) >= 3 and "-" in parts[0]:
            pname, job_num = parts[0].rsplit("-", 1)
            if job_num.isdigit():
                jobs_per_printer[pname] = jobs_per_printer.get(pname, 0) + 1

    result: List[Dict[str, Any]] = []
    for item in printers_raw:
        name = item["name"]
        st_low = item["state_line"].lower()
        extra = item["extra"]
        extra_low = extra.lower()

        if "now printing" in st_low:
            status_text, is_ready, status_level = "忙碌", True, "busy"
            status_detail = "正在打印"
        elif "disabled" in st_low or "paused" in st_low:
            if any(k in extra_low for k in ("unplugged", "offline", "turned off", "not connected", "unreachable", "waiting for printer")):
                status_text, is_ready, status_level = "脱机", False, "offline"
                status_detail = extra or "脱机"
            else:
                status_text, is_ready, status_level = "异常", False, "error"
                status_detail = extra or "打印机已暂停或停用"
        elif "is idle" in st_low:
            if any(k in extra_low for k in ("out of paper", "media-empty", "paper jam", "jam", "cover-open", "toner-empty", "ink-empty")):
                status_text, is_ready, status_level = "异常", False, "error"
                status_detail = extra
            elif any(k in extra_low for k in ("unplugged", "offline", "turned off", "not connected")):
                status_text, is_ready, status_level = "脱机", False, "offline"
                status_detail = extra
            else:
                status_text, is_ready, status_level = "就绪", True, "ready"
                status_detail = extra or "就绪"
        else:
            status_text, is_ready, status_level = "就绪", True, "ready"
            status_detail = extra or item["state_line"]

        result.append(
            {
                "name": name,
                "driver": "CUPS",
                "port": "CUPS",
                "status_text": status_text,
                "status_detail": status_detail,
                "status_level": status_level,
                "is_ready": is_ready,
                "jobs_count": jobs_per_printer.get(name, 0),
                "is_default": name == default_printer,
                "is_virtual": any(kw in name.lower() for kw in ("pdf", "cups-pdf", "fax")),
            }
        )

    result.sort(key=lambda x: (not x["is_default"], x["is_virtual"], x["name"].lower()))
    return result


def _query_printers_fresh() -> List[Dict[str, Any]]:
    if not HAS_WIN32:
        return _list_printers_cups()

    try:
        default_printer = win32print.GetDefaultPrinter()
    except Exception:
        default_printer = ""

    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    raw_printers = win32print.EnumPrinters(flags, None, 2)
    result: List[Dict[str, Any]] = []

    for p in raw_printers:
        name = p.get("pPrinterName", "")
        if not name:
            continue
        status_code = p.get("Status", 0)
        attrs = p.get("Attributes", 0)
        if attrs & 0x00000400:  # PRINTER_ATTRIBUTE_WORK_OFFLINE
            status_code |= 0x00000080
        status_text, is_ready, status_level, status_detail = decode_printer_status(status_code)
        result.append(
            {
                "name": name,
                "driver": p.get("pDriverName", ""),
                "port": p.get("pPortName", ""),
                "status_text": status_text,
                "status_detail": status_detail,
                "status_level": status_level,
                "is_ready": is_ready,
                "jobs_count": p.get("cJobs", 0),
                "is_default": name == default_printer,
                "is_virtual": any(
                    kw in name.lower()
                    for kw in ["pdf", "xps", "onenote", "fax", "printershare"]
                ),
            }
        )

    result.sort(key=lambda x: (not x["is_default"], x["is_virtual"], x["name"].lower()))
    return result


def _bg_refresh_printers() -> None:
    global _PRINTER_CACHE_DATA, _PRINTER_CACHE_TS, _PRINTER_REFRESHING
    try:
        fresh = _query_printers_fresh()
        with _PRINTER_CACHE_LOCK:
            _PRINTER_CACHE_DATA = [dict(item) for item in fresh]
            _PRINTER_CACHE_TS = time.monotonic()
    except Exception:
        pass
    finally:
        with _PRINTER_CACHE_LOCK:
            _PRINTER_REFRESHING = False


def list_printers(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """列出本机所有可用打印机（SWR 后台静默刷新：有缓存时 0.1ms 秒返，绝不阻塞网页连接）"""
    global _PRINTER_CACHE_DATA, _PRINTER_CACHE_TS, _PRINTER_REFRESHING

    now = time.monotonic()
    if not force_refresh:
        with _PRINTER_CACHE_LOCK:
            has_cache = bool(_PRINTER_CACHE_DATA)
            age = now - _PRINTER_CACHE_TS
            if has_cache:
                if age >= _PRINTER_CACHE_TTL and not _PRINTER_REFRESHING:
                    _PRINTER_REFRESHING = True
                    threading.Thread(target=_bg_refresh_printers, name="ForinPrintPrinterRefresh", daemon=True).start()
                return [dict(item) for item in _PRINTER_CACHE_DATA]

    fresh = _query_printers_fresh()
    with _PRINTER_CACHE_LOCK:
        _PRINTER_CACHE_DATA = [dict(item) for item in fresh]
        _PRINTER_CACHE_TS = time.monotonic()
    return fresh


def parse_page_range(page_range: str, total_pages: int) -> List[int]:
    """解析页码范围（1-based），返回 0-based 索引列表，如 '1-3, 5' -> [0, 1, 2, 4]"""
    if total_pages <= 0:
        return []
    spec = (page_range or "").strip()
    if not spec or spec.lower() in ("all", "全部"):
        return list(range(total_pages))

    indices: List[int] = []
    seen = set()
    parts = spec.replace("，", ",").replace(" ", "").split(",")
    for part in parts:
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-", 1)
            try:
                start = int(bounds[0]) if bounds[0] else 1
                end = int(bounds[1]) if bounds[1] else total_pages
            except ValueError:
                raise ValueError(f"无效的页码范围: {part}")
            if start > end:
                start, end = end, start
            for p in range(max(1, start), min(total_pages, end) + 1):
                if p - 1 not in seen:
                    seen.add(p - 1)
                    indices.append(p - 1)
        else:
            try:
                p = int(part)
            except ValueError:
                raise ValueError(f"无效的页码: {part}")
            if 1 <= p <= total_pages and (p - 1) not in seen:
                seen.add(p - 1)
                indices.append(p - 1)

    if not indices:
        raise ValueError(f"页码范围 '{page_range}' 超出总页数 {total_pages}")
    return indices


@functools.lru_cache(maxsize=1)
def _resolve_chinese_font_path() -> Optional[str]:
    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = [
        windir / "msyh.ttc",
        windir / "msyh.ttf",
        windir / "simhei.ttf",
        windir / "simsun.ttc",
        windir / "Deng.ttf",
        windir / "arial.ttf",
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for font_path in candidates:
        if font_path.exists():
            return str(font_path)
    # 兜底扫描 Linux 系统字体目录，避免回退到仅支持 ASCII 的点阵字体导致中文渲染报错
    linux_fonts_root = Path("/usr/share/fonts")
    if linux_fonts_root.is_dir():
        cjk_keywords = ("wqy", "noto", "cjk", "sourcehan", "han", "droid", "pingfang", "yahei")
        fallback_any: Optional[str] = None
        try:
            for p in linux_fonts_root.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in (".ttc", ".ttf", ".otf"):
                    continue
                low = p.name.lower()
                if any(k in low for k in cjk_keywords):
                    return str(p)
                if fallback_any is None:
                    fallback_any = str(p)
        except OSError:
            pass
        if fallback_any:
            return fallback_any
    return None


@functools.lru_cache(maxsize=32)
def find_chinese_font(size: int) -> ImageFont.FreeTypeFont:
    """寻找并缓存系统内置中文字体，避免重复加载字体文件"""
    font_path = _resolve_chinese_font_path()
    if font_path:
        try:
            return ImageFont.truetype(font_path, size=size)
        except Exception:
            pass
    return ImageFont.load_default()


def _wrap_text_fast(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> List[str]:
    """O(N) 快速按像素宽度折行（缓存字符宽度，比逐字 textbbox 快 15~30 倍）"""
    char_widths: Dict[str, float] = {}
    has_getlength = hasattr(font, "getlength")

    def ch_width(ch: str) -> float:
        w = char_widths.get(ch)
        if w is not None:
            return w
        try:
            if has_getlength:
                w = float(font.getlength(ch))
            else:
                bbox = font.getbbox(ch)
                w = float(bbox[2] - bbox[0]) if bbox else 8.0
        except Exception:
            w = float(getattr(font, "size", 16) or 16) * (1.0 if ord(ch) > 127 else 0.55)
        char_widths[ch] = w
        return w

    wrapped: List[str] = []
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw_line == "":
            wrapped.append("")
            continue
        buf: List[str] = []
        acc_w = 0.0
        for ch in raw_line:
            cw = ch_width(ch)
            if acc_w + cw > max_width and buf:
                wrapped.append("".join(buf))
                buf = [ch]
                acc_w = cw
            else:
                buf.append(ch)
                acc_w += cw
        if buf:
            wrapped.append("".join(buf))
    return wrapped or [" "]


def _paginate_text_layout(
    text: str,
    title: str = "",
    dpi: int = 300,
    font_size_pt: int = 12,
    margin_top_mm: float = 15.0,
    margin_bottom_mm: float = 15.0,
    margin_left_mm: float = 15.0,
    margin_right_mm: float = 15.0,
    show_footer: bool = True,
) -> Dict[str, Any]:
    """仅计算文本分页布局（不分配位图），用于毫秒级统计页数与按需单页渲染"""
    width = int(round(210.0 / 25.4 * dpi))
    height = int(round(297.0 / 25.4 * dpi))

    m_left = int(round(max(0.0, min(80.0, margin_left_mm)) / 25.4 * dpi))
    m_right = int(round(max(0.0, min(80.0, margin_right_mm)) / 25.4 * dpi))
    m_top = int(round(max(0.0, min(80.0, margin_top_mm)) / 25.4 * dpi))
    m_bottom = int(round(max(0.0, min(80.0, margin_bottom_mm)) / 25.4 * dpi))

    content_width = max(int(width * 0.2), width - m_left - m_right)
    font_px = max(18, int(font_size_pt * dpi / 72))
    title_px = int(font_px * 1.45)
    body_font = find_chinese_font(font_px)
    title_font = find_chinese_font(title_px)
    line_height = int(font_px * 1.55)
    title_line_h = int(title_px * 1.4)
    footer_reserve = int(0.35 * dpi) if show_footer else 0

    title_clean = title.strip()
    title_lines = _wrap_text_fast(title_clean, title_font, content_width) if title_clean else []
    wrapped_lines = [] if (not text.strip() and title_clean) else _wrap_text_fast(text, body_font, content_width)

    page_slices: List[Tuple[int, int]] = []
    idx = 0
    page_num = 1
    while idx < len(wrapped_lines):
        y = m_top
        if page_num == 1 and title_lines:
            y += title_line_h * len(title_lines) + int(font_px * 1.6)
        max_y = max(y + line_height, height - m_bottom - footer_reserve - line_height)
        start_idx = idx
        while idx < len(wrapped_lines) and y <= max_y:
            y += line_height
            idx += 1
        page_slices.append((start_idx, idx))
        page_num += 1
    if not page_slices:
        page_slices.append((0, 0))

    return {
        "width": width,
        "height": height,
        "m_left": m_left,
        "m_top": m_top,
        "m_bottom": m_bottom,
        "content_width": content_width,
        "font_px": font_px,
        "title_line_h": title_line_h,
        "line_height": line_height,
        "dpi": dpi,
        "show_footer": show_footer,
        "body_font": body_font,
        "title_font": title_font,
        "wrapped_lines": wrapped_lines,
        "title_lines": title_lines,
        "page_slices": page_slices,
    }


def _draw_text_page_from_layout(layout: Dict[str, Any], page_index: int) -> Image.Image:
    width = layout["width"]
    height = layout["height"]
    m_left = layout["m_left"]
    m_top = layout["m_top"]
    m_bottom = layout["m_bottom"]
    content_width = layout["content_width"]
    font_px = layout["font_px"]
    title_line_h = layout["title_line_h"]
    line_height = layout["line_height"]
    dpi = layout["dpi"]
    body_font = layout["body_font"]
    title_font = layout["title_font"]
    wrapped_lines = layout["wrapped_lines"]
    title_lines = layout["title_lines"]
    start_idx, end_idx = layout["page_slices"][page_index]

    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    y = m_top

    if page_index == 0 and title_lines:
        for t_line in title_lines:
            if t_line:
                try:
                    tb = draw.textbbox((0, 0), t_line, font=title_font)
                    tw = tb[2] - tb[0]
                except Exception:
                    tw = 0
                tx = m_left + max(0, (content_width - tw) // 2)
                draw.text((tx, y), t_line, fill="black", font=title_font)
            y += title_line_h
        y += int(font_px * 1.6)

    for line in wrapped_lines[start_idx:end_idx]:
        if line:
            draw.text((m_left, y), line, fill="black", font=body_font)
        y += line_height

    if layout["show_footer"]:
        footer_font = find_chinese_font(max(14, int(9 * dpi / 72)))
        footer_text = f"- 第 {page_index + 1} 页 -"
        fb = draw.textbbox((0, 0), footer_text, font=footer_font)
        fw = fb[2] - fb[0]
        draw.text(
            ((width - fw) // 2, height - max(int(0.4 * dpi), m_bottom // 2)),
            footer_text,
            fill="#666666",
            font=footer_font,
        )
    return img


def render_text_page(
    text: str,
    title: str = "",
    page_index: int = 0,
    dpi: int = 100,
    font_size_pt: int = 12,
    margin_top_mm: float = 15.0,
    margin_bottom_mm: float = 15.0,
    margin_left_mm: float = 15.0,
    margin_right_mm: float = 15.0,
    show_footer: bool = True,
) -> Tuple[Image.Image, int, int]:
    """按需只渲染纯文本/便签的指定单页，返回 (Image, total_pages, actual_page_index)"""
    with _TEXT_RENDER_LOCK:
        layout = _paginate_text_layout(
            text=text,
            title=title,
            dpi=dpi,
            font_size_pt=font_size_pt,
            margin_top_mm=margin_top_mm,
            margin_bottom_mm=margin_bottom_mm,
            margin_left_mm=margin_left_mm,
            margin_right_mm=margin_right_mm,
            show_footer=show_footer,
        )
        total = len(layout["page_slices"])
        idx = max(0, min(int(page_index), total - 1))
        return _draw_text_page_from_layout(layout, idx), total, idx


def render_text_to_images(
    text: str,
    title: str = "",
    dpi: int = 300,
    font_size_pt: int = 12,
    margin_top_mm: float = 15.0,
    margin_bottom_mm: float = 15.0,
    margin_left_mm: float = 15.0,
    margin_right_mm: float = 15.0,
    show_footer: bool = True,
) -> List[Image.Image]:
    """将纯文本/便签排版为标准 A4 高清图像列表"""
    with _TEXT_RENDER_LOCK:
        layout = _paginate_text_layout(
            text=text,
            title=title,
            dpi=dpi,
            font_size_pt=font_size_pt,
            margin_top_mm=margin_top_mm,
            margin_bottom_mm=margin_bottom_mm,
            margin_left_mm=margin_left_mm,
            margin_right_mm=margin_right_mm,
            show_footer=show_footer,
        )
        return [_draw_text_page_from_layout(layout, i) for i in range(len(layout["page_slices"]))]


@functools.lru_cache(maxsize=1)
def has_office_converter() -> bool:
    """快速探测本机是否安装了可用于 Office 转 PDF 的软件（不启动任何进程，结果缓存）"""
    if shutil.which("soffice") or shutil.which("libreoffice"):
        return True
    for candidate in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ):
        if Path(candidate).exists():
            return True
    if os.name == "nt":
        try:
            import winreg

            for prog_id in (
                "Word.Application",
                "KWPS.Application",
                "WPS.Application",
                "Excel.Application",
                "KET.Application",
            ):
                try:
                    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id):
                        return True
                except OSError:
                    continue
        except Exception:
            pass
    return False


def convert_office_to_pdf(input_path: Path, output_pdf: Path) -> bool:
    """将 Office 文档静默转为 PDF（Microsoft Office COM -> WPS COM -> LibreOffice CLI）"""
    ext = input_path.suffix.lower()
    abs_in = str(input_path.resolve())
    abs_out = str(output_pdf.resolve())

    if HAS_WIN32:
        pythoncom.CoInitialize()
        try:
            if ext in (".doc", ".docx", ".rtf"):
                for prog_id in ("Word.Application", "KWPS.Application", "WPS.Application"):
                    app = None
                    doc = None
                    try:
                        app = win32com.client.DispatchEx(prog_id)
                        app.Visible = False
                        app.DisplayAlerts = 0
                        doc = app.Documents.Open(abs_in, ReadOnly=True)
                        doc.ExportAsFixedFormat(abs_out, 17)
                        if output_pdf.exists() and output_pdf.stat().st_size > 0:
                            return True
                    except Exception:
                        pass
                    finally:
                        try:
                            if doc is not None:
                                doc.Close(False)
                        except Exception:
                            pass
                        try:
                            if app is not None:
                                app.Quit()
                        except Exception:
                            pass
                        doc = None
                        app = None

            elif ext in (".xls", ".xlsx"):
                for prog_id in ("Excel.Application", "KET.Application", "ET.Application"):
                    app = None
                    wb = None
                    try:
                        app = win32com.client.DispatchEx(prog_id)
                        app.Visible = False
                        app.DisplayAlerts = False
                        wb = app.Workbooks.Open(abs_in, ReadOnly=True)
                        wb.ExportAsFixedFormat(0, abs_out)
                        if output_pdf.exists() and output_pdf.stat().st_size > 0:
                            return True
                    except Exception:
                        pass
                    finally:
                        try:
                            if wb is not None:
                                wb.Close(False)
                        except Exception:
                            pass
                        try:
                            if app is not None:
                                app.Quit()
                        except Exception:
                            pass
                        wb = None
                        app = None

            elif ext in (".ppt", ".pptx"):
                for prog_id in ("PowerPoint.Application", "KWPP.Application", "WPP.Application"):
                    app = None
                    pres = None
                    try:
                        app = win32com.client.DispatchEx(prog_id)
                        pres = app.Presentations.Open(abs_in, WithWindow=False)
                        pres.SaveAs(abs_out, 32)
                        if output_pdf.exists() and output_pdf.stat().st_size > 0:
                            return True
                    except Exception:
                        pass
                    finally:
                        try:
                            if pres is not None:
                                pres.Close()
                        except Exception:
                            pass
                        try:
                            if app is not None:
                                app.Quit()
                        except Exception:
                            pass
                        pres = None
                        app = None
        finally:
            pythoncom.CoUninitialize()

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        for candidate in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
            "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        ):
            if Path(candidate).exists():
                soffice = candidate
                break

    if soffice:
        try:
            extra_kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
            subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(output_pdf.parent), abs_in],
                check=True,
                timeout=90,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **extra_kw,
            )
            generated = output_pdf.parent / f"{input_path.stem}.pdf"
            if generated.exists():
                if generated != output_pdf:
                    shutil.move(str(generated), str(output_pdf))
                return True
        except Exception:
            pass

    return False


def get_office_cached_pdf(file_path: Path) -> Optional[Path]:
    """
    将 Office 文档转换为同级缓存 PDF（供上传预览、翻页与后续打印直接复用，避免重复转换）。
    转换失败（如系统未安装 Office/WPS/LibreOffice）时返回 None。
    """
    cached_pdf = file_path.with_name(f"{file_path.name}.preview.pdf")
    if cached_pdf.is_file() and cached_pdf.stat().st_size > 0:
        return cached_pdf

    tmp_pdf = file_path.with_name(f"{file_path.name}.tmp_{os.getpid()}.pdf")
    try:
        ok = convert_office_to_pdf(file_path, tmp_pdf)
        if ok and tmp_pdf.is_file() and tmp_pdf.stat().st_size > 0:
            tmp_pdf.replace(cached_pdf)
            return cached_pdf
    except Exception:
        pass
    finally:
        try:
            if tmp_pdf.exists():
                tmp_pdf.unlink()
        except OSError:
            pass
    return None


def _inline_preview_data_url(raw_bytes: bytes, media_type: str, max_bytes: int = 240 * 1024) -> Optional[str]:
    if not raw_bytes or len(raw_bytes) > max_bytes:
        return None
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    return f"data:{media_type};base64,{b64}"


def _poppler_pdf_page_count(pdf_path: Path) -> int:
    pdfinfo_bin = shutil.which("pdfinfo")
    if not pdfinfo_bin:
        raise RuntimeError("未安装 PyMuPDF 且系统缺少 poppler-utils（请执行 sudo apt install poppler-utils）")
    proc = subprocess.run(
        [pdfinfo_bin, str(pdf_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    if proc.returncode != 0:
        raise ValueError(f"无法解析 PDF 页数: {proc.stderr.strip() or '文件已损坏'}")
    m = re.search(r"^Pages:\s*(\d+)", proc.stdout, flags=re.MULTILINE)
    if not m:
        raise ValueError("无法读取 PDF 页数")
    return int(m.group(1))


def _poppler_render_page_preview(pdf_path: Path, page_index: int = 0, dpi: int = 90) -> Tuple[bytes, str]:
    """在无 PyMuPDF 的 ARM32/Linux 设备上直接调用 pdftoppm C++ 引擎极速出图"""
    pdftoppm_bin = shutil.which("pdftoppm")
    if not pdftoppm_bin:
        raise RuntimeError("未安装 PyMuPDF 且系统缺少 pdftoppm（请执行 sudo apt install poppler-utils）")
    page_num = max(1, int(page_index) + 1)
    with tempfile.TemporaryDirectory(prefix="fp_pdf_") as td:
        out_prefix = Path(td) / "page"
        cmd = [
            pdftoppm_bin,
            "-jpeg",
            "-jpegopt",
            "quality=76",
            "-r",
            str(dpi),
            "-f",
            str(page_num),
            "-l",
            str(page_num),
            "-singlefile",
            str(pdf_path),
            str(out_prefix),
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        out_jpg = out_prefix.with_suffix(".jpg")
        if proc.returncode != 0 or not out_jpg.exists():
            raise ValueError(f"PDF 渲染预览失败: {proc.stderr.decode('utf-8', errors='replace').strip()}")
        return out_jpg.read_bytes(), "image/jpeg"


def _poppler_render_pages_pil(pdf_path: Path, indices: List[int], dpi: int = 300) -> List[Image.Image]:
    pdftoppm_bin = shutil.which("pdftoppm")
    if not pdftoppm_bin:
        raise RuntimeError("未安装 PyMuPDF 且系统缺少 pdftoppm（请执行 sudo apt install poppler-utils）")
    images: List[Image.Image] = []
    with tempfile.TemporaryDirectory(prefix="fp_pdf_print_") as td:
        for idx in indices:
            page_num = idx + 1
            out_prefix = Path(td) / f"p_{page_num}"
            cmd = [
                pdftoppm_bin,
                "-png",
                "-r",
                str(dpi),
                "-f",
                str(page_num),
                "-l",
                str(page_num),
                "-singlefile",
                str(pdf_path),
                str(out_prefix),
            ]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            out_png = out_prefix.with_suffix(".png")
            if proc.returncode != 0 or not out_png.exists():
                raise RuntimeError(f"PDF 第 {page_num} 页渲染失败: {proc.stderr.decode('utf-8', errors='replace').strip()}")
            with Image.open(out_png) as im:
                images.append(im.convert("RGB"))
            try:
                out_png.unlink()
            except OSError:
                pass
    return images


def _get_pdf_total_pages(pdf_path: Path) -> int:
    if HAS_FITZ:
        with fitz.open(str(pdf_path)) as doc:
            return len(doc)
    return _poppler_pdf_page_count(pdf_path)


def _render_pdf_page_jpeg(doc: Any, page_index: int = 0, dpi: int = 90) -> Tuple[bytes, str]:
    idx = max(0, min(page_index, len(doc) - 1))
    pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
    if _HAS_WEBP:
        im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        return encode_preview_pil(im, quality=72)
    return pix.tobytes("jpeg", jpg_quality=76), "image/jpeg"


def prewarm_preview_pages(file_path: Path, start_page: int = 1, count: int = 2) -> None:
    """后台静默预热后续几页预览图到内存缓存，提升翻页瞬时体验"""
    ext = file_path.suffix.lower()
    target_path = file_path
    if ext in SUPPORTED_OFFICE_EXTS:
        cached_pdf = get_office_cached_pdf(file_path)
        if cached_pdf is None:
            return
        target_path = cached_pdf
        ext = ".pdf"

    if ext in SUPPORTED_PDF_EXTS:
        try:
            if HAS_FITZ:
                with fitz.open(str(target_path)) as doc:
                    total = len(doc)
                    for p in range(start_page, min(total, start_page + count)):
                        key = _make_preview_cache_key(file_path, p)
                        if _preview_cache_get(key) is None:
                            _preview_cache_set(key, _render_pdf_page_jpeg(doc, p))
            else:
                total = _poppler_pdf_page_count(target_path)
                for p in range(start_page, min(total, start_page + count)):
                    key = _make_preview_cache_key(file_path, p)
                    if _preview_cache_get(key) is None:
                        _preview_cache_set(key, _poppler_render_page_preview(target_path, p))
        except Exception:
            pass
    elif ext in SUPPORTED_TEXT_EXTS:
        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
            with _TEXT_RENDER_LOCK:
                layout = _paginate_text_layout(content, title=file_path.name, dpi=90)
                total = len(layout["page_slices"])
                for p in range(start_page, min(total, start_page + count)):
                    key = _make_preview_cache_key(file_path, p)
                    if _preview_cache_get(key) is None:
                        img = _draw_text_page_from_layout(layout, p)
                        _preview_cache_set(key, encode_preview_pil(img))
        except Exception:
            pass


def get_file_info_and_preview(file_path: Path, include_first_preview: bool = False) -> Dict[str, Any]:
    """解析上传文件的格式与总页数；可选在同一 IO 中顺手生成首屏预览并写入缓存，消除二次往返"""
    ext = file_path.suffix.lower()
    if ext in SUPPORTED_PDF_EXTS:
        if HAS_FITZ:
            with fitz.open(str(file_path)) as doc:
                total = len(doc)
                res: Dict[str, Any] = {"type": "pdf", "total_pages": total, "previewable": total > 0}
                if include_first_preview and total > 0:
                    first_bytes, media = _render_pdf_page_jpeg(doc, 0)
                    _preview_cache_set(_make_preview_cache_key(file_path, 0), (first_bytes, media))
                    data_url = _inline_preview_data_url(first_bytes, media)
                    if data_url:
                        res["first_preview"] = data_url
                return res
        total = _poppler_pdf_page_count(file_path)
        res = {"type": "pdf", "total_pages": total, "previewable": total > 0}
        if include_first_preview and total > 0:
            first_bytes, media = _poppler_render_page_preview(file_path, 0)
            _preview_cache_set(_make_preview_cache_key(file_path, 0), (first_bytes, media))
            data_url = _inline_preview_data_url(first_bytes, media)
            if data_url:
                res["first_preview"] = data_url
        return res

    if ext in SUPPORTED_IMAGE_EXTS:
        with Image.open(file_path) as img:
            w, h = img.size
            try:
                orient = img.getexif().get(274, 1)
                if orient in (5, 6, 7, 8):
                    w, h = h, w
            except Exception:
                pass
            n_frames = getattr(img, "n_frames", 1) if ext in (".tif", ".tiff") else 1
            return {
                "type": "image",
                "total_pages": n_frames,
                "width": w,
                "height": h,
                "previewable": True,
            }

    if ext in SUPPORTED_TEXT_EXTS:
        content = file_path.read_text(encoding="utf-8", errors="replace")
        with _TEXT_RENDER_LOCK:
            layout = _paginate_text_layout(content, title=file_path.name, dpi=90)
            total = len(layout["page_slices"])
            res = {"type": "text", "total_pages": total, "previewable": total > 0}
            if include_first_preview and total > 0:
                img0 = _draw_text_page_from_layout(layout, 0)
                first_bytes, media = encode_preview_pil(img0)
                _preview_cache_set(_make_preview_cache_key(file_path, 0), (first_bytes, media))
                data_url = _inline_preview_data_url(first_bytes, media)
                if data_url:
                    res["first_preview"] = data_url
            return res

    if ext in SUPPORTED_OFFICE_EXTS:
        cached_pdf = get_office_cached_pdf(file_path)
        if cached_pdf is not None:
            pdf_info = get_file_info_and_preview(cached_pdf, include_first_preview=include_first_preview)
            pdf_info["type"] = "office"
            # 同步将第 0 页缓存映射到原 Office 路径
            cached0 = _preview_cache_get(_make_preview_cache_key(cached_pdf, 0))
            if cached0 is not None:
                _preview_cache_set(_make_preview_cache_key(file_path, 0), cached0)
            return pdf_info
        return {"type": "office", "total_pages": 0, "previewable": False}

    return {"type": "unknown", "total_pages": 0, "previewable": False}


def generate_preview_image(file_path: Path, page_index: int = 0) -> Tuple[bytes, str]:
    """生成指定文件某一页的轻量预览图（带内存 LRU 缓存，支持 PyMuPDF 与 Poppler 双后端）"""
    cache_key = _make_preview_cache_key(file_path, page_index)
    cached = _preview_cache_get(cache_key)
    if cached is not None:
        return cached

    ext = file_path.suffix.lower()
    if ext in SUPPORTED_PDF_EXTS:
        if HAS_FITZ:
            with fitz.open(str(file_path)) as doc:
                if len(doc) == 0:
                    raise ValueError("PDF 文件为空")
                result = _render_pdf_page_jpeg(doc, page_index)
                _preview_cache_set(cache_key, result)
                return result
        total = _poppler_pdf_page_count(file_path)
        if total == 0:
            raise ValueError("PDF 文件为空")
        idx = max(0, min(page_index, total - 1))
        result = _poppler_render_page_preview(file_path, idx)
        _preview_cache_set(cache_key, result)
        return result

    if ext in SUPPORTED_OFFICE_EXTS:
        cached_pdf = get_office_cached_pdf(file_path)
        if cached_pdf is None:
            raise ValueError("无法预览 Office 文档：本机未检测到 Microsoft Office、WPS 或 LibreOffice")
        result = generate_preview_image(cached_pdf, page_index=page_index)
        _preview_cache_set(cache_key, result)
        return result

    if ext in SUPPORTED_IMAGE_EXTS:
        with Image.open(file_path) as img:
            if ext in (".tif", ".tiff") and getattr(img, "n_frames", 1) > 1:
                img.seek(max(0, min(page_index, img.n_frames - 1)))
            elif ext in (".jpg", ".jpeg"):
                # libjpeg DCT 级快速缩略解码，大图解码快 4~8 倍
                try:
                    img.draft("RGB", (900, 1280))
                except Exception:
                    pass
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((900, 1280), Image.Resampling.BILINEAR)
            result = encode_preview_pil(img)
            _preview_cache_set(cache_key, result)
            return result

    if ext in SUPPORTED_TEXT_EXTS:
        content = file_path.read_text(encoding="utf-8", errors="replace")
        img, _, _ = render_text_page(content, title=file_path.name, page_index=page_index, dpi=90)
        result = encode_preview_pil(img)
        _preview_cache_set(cache_key, result)
        return result

    raise ValueError("该文件格式暂不支持直接预览")


def generate_preview_png(file_path: Path, page_index: int = 0) -> bytes:
    """兼容旧调用：返回预览图字节"""
    data, _ = generate_preview_image(file_path, page_index=page_index)
    return data


def load_file_as_images(
    file_path: Path,
    page_range: str = "",
    dpi: int = 300,
) -> Tuple[List[Image.Image], int]:
    """将 PDF / 图片 / 文本 / Office 文件统一转换为待打印的高清 PIL Image 列表"""
    ext = file_path.suffix.lower()

    if ext in SUPPORTED_PDF_EXTS:
        if HAS_FITZ:
            images: List[Image.Image] = []
            with fitz.open(str(file_path)) as doc:
                total = len(doc)
                indices = parse_page_range(page_range, total)
                for idx in indices:
                    pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
                    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    images.append(img)
            return images, total
        total = _poppler_pdf_page_count(file_path)
        indices = parse_page_range(page_range, total)
        return _poppler_render_pages_pil(file_path, indices, dpi=dpi), total

    if ext in SUPPORTED_IMAGE_EXTS:
        images = []
        with Image.open(file_path) as img:
            if ext in (".tif", ".tiff") and getattr(img, "n_frames", 1) > 1:
                total = img.n_frames
                indices = parse_page_range(page_range, total)
                for idx in indices:
                    img.seek(idx)
                    frame = ImageOps.exif_transpose(img.copy()).convert("RGB")
                    images.append(frame)
            else:
                total = 1
                fixed = ImageOps.exif_transpose(img).convert("RGB")
                images.append(fixed)
        return images, total

    if ext in SUPPORTED_TEXT_EXTS:
        content = file_path.read_text(encoding="utf-8", errors="replace")
        all_pages = render_text_to_images(
            content,
            title=file_path.name,
            dpi=dpi,
            margin_top_mm=0.0,
            margin_bottom_mm=0.0,
            margin_left_mm=0.0,
            margin_right_mm=0.0,
            show_footer=True,
        )
        total = len(all_pages)
        indices = parse_page_range(page_range, total)
        return [all_pages[i] for i in indices], total

    if ext in SUPPORTED_OFFICE_EXTS:
        cached_pdf = get_office_cached_pdf(file_path)
        if cached_pdf is not None:
            return load_file_as_images(cached_pdf, page_range=page_range, dpi=dpi)
        raise RuntimeError(
            "无法转换 Office 文档：本机未检测到 Microsoft Office、WPS 或 LibreOffice。"
            "建议先导出为 PDF 后再打印。"
        )

    raise ValueError(f"不支持的文件格式: {ext}")


def compute_margin_box(
    printable_w: int,
    printable_h: int,
    dpi_x: float = 300.0,
    dpi_y: float = 300.0,
    phys_w: Optional[int] = None,
    phys_h: Optional[int] = None,
    phys_offset_x: int = 0,
    phys_offset_y: int = 0,
    margin_top_mm: float = 10.0,
    margin_bottom_mm: float = 10.0,
    margin_left_mm: float = 10.0,
    margin_right_mm: float = 10.0,
) -> Tuple[int, int, int, int]:
    """根据打印机物理尺寸、DPI 以及上下左右独立边距（毫米）计算可打印矩形 (left, top, width, height)"""
    dpi_x = max(72.0, float(dpi_x or 300.0))
    dpi_y = max(72.0, float(dpi_y or 300.0))

    full_w = phys_w if (phys_w and phys_w >= printable_w) else printable_w
    full_h = phys_h if (phys_h and phys_h >= printable_h) else printable_h
    right_hw_margin = max(0, full_w - phys_offset_x - printable_w)
    bottom_hw_margin = max(0, full_h - phys_offset_y - printable_h)

    req_left = int(round(max(0.0, min(80.0, float(margin_left_mm))) / 25.4 * dpi_x))
    req_right = int(round(max(0.0, min(80.0, float(margin_right_mm))) / 25.4 * dpi_x))
    req_top = int(round(max(0.0, min(80.0, float(margin_top_mm))) / 25.4 * dpi_y))
    req_bottom = int(round(max(0.0, min(80.0, float(margin_bottom_mm))) / 25.4 * dpi_y))

    left = max(0, req_left - phys_offset_x)
    right = max(0, req_right - right_hw_margin)
    top = max(0, req_top - phys_offset_y)
    bottom = max(0, req_bottom - bottom_hw_margin)

    min_w = max(20, int(printable_w * 0.12))
    min_h = max(20, int(printable_h * 0.12))

    if left + right > printable_w - min_w:
        scale = (printable_w - min_w) / max(1, left + right)
        left = int(left * scale)
        right = int(right * scale)

    if top + bottom > printable_h - min_h:
        scale = (printable_h - min_h) / max(1, top + bottom)
        top = int(top * scale)
        bottom = int(bottom * scale)

    box_w = max(1, printable_w - left - right)
    box_h = max(1, printable_h - top - bottom)
    return left, top, box_w, box_h


def prepare_image_for_box(
    raw_img: Image.Image,
    box_left: int,
    box_top: int,
    box_w: int,
    box_h: int,
    paper_is_landscape: bool,
    orientation: str = "auto",
    fit_mode: str = "fit",
    grayscale: bool = True,
) -> Tuple[Image.Image, Tuple[int, int, int, int]]:
    """按纸张方向、灰度模式、缩放模式与四边边距矩形处理单页图像"""
    img = raw_img.copy()

    img_is_landscape = img.width > img.height
    if orientation == "landscape":
        if not paper_is_landscape:
            img = img.rotate(90, expand=True)
    elif orientation == "portrait":
        if paper_is_landscape:
            img = img.rotate(90, expand=True)
    else:  # auto
        if img_is_landscape != paper_is_landscape:
            img = img.rotate(90, expand=True)

    if grayscale:
        img = img.convert("L").convert("RGB")
    elif img.mode != "RGB":
        img = img.convert("RGB")

    if fit_mode == "fill":
        scale = max(box_w / img.width, box_h / img.height)
        scaled_w = max(1, int(round(img.width * scale)))
        scaled_h = max(1, int(round(img.height * scale)))
        img = img.resize((scaled_w, scaled_h), _RESAMPLE_FILTER)
        crop_x = max(0, (scaled_w - box_w) // 2)
        crop_y = max(0, (scaled_h - box_h) // 2)
        img = img.crop((crop_x, crop_y, crop_x + box_w, crop_y + box_h))
        return img, (box_left, box_top, box_left + box_w, box_top + box_h)

    scale = min(box_w / img.width, box_h / img.height)
    target_w = max(1, int(round(img.width * scale)))
    target_h = max(1, int(round(img.height * scale)))
    offset_x = box_left + (box_w - target_w) // 2
    offset_y = box_top + (box_h - target_h) // 2

    if img.width > target_w * 1.2 or img.height > target_h * 1.2:
        img = img.resize((target_w, target_h), _RESAMPLE_FILTER)

    return img, (offset_x, offset_y, offset_x + target_w, offset_y + target_h)


def _cups_socket_args() -> List[str]:
    if Path("/run/cups/cups.sock").exists():
        return ["-h", "/run/cups/cups.sock"]
    if Path("/var/run/cups/cups.sock").exists():
        return ["-h", "/var/run/cups/cups.sock"]
    return []


def _wait_cups_job_done(printer_name: str, lp_stdout: str, timeout_sec: float = 180.0) -> None:
    """
    等待 CUPS 后台真正完成渲染与下发打印（避免 lp 刚入队就返回，导致队列提前几十秒显示“已完成”）。
    通过本地 Unix Socket 轻量轮询 lpstat -W not-completed -o，待该作业离开未完成队列即返回。
    """
    m = re.search(r"request id is\s+(\S+)", lp_stdout or "")
    if not m:
        return
    cups_job_id = m.group(1).strip()
    lpstat_bin = shutil.which("lpstat")
    if not cups_job_id or not lpstat_bin:
        return

    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    cmd = [lpstat_bin, *_cups_socket_args(), "-W", "not-completed", "-o", printer_name]
    deadline = time.monotonic() + max(10.0, float(timeout_sec))

    # 稍等 0.4s 让 CUPS 登记队列，再每秒轮询直到作业真正打印/下发结束
    time.sleep(0.4)
    while time.monotonic() < deadline:
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                env=env,
            )
            if proc.returncode != 0:
                return
            still_active = any(
                line.strip().startswith(f"{cups_job_id} ") or line.strip() == cups_job_id
                for line in (proc.stdout or "").splitlines()
            )
            if not still_active:
                return
        except Exception:
            return
        time.sleep(1.0)


_FOO2ZJS_PROFILE_CACHE: Dict[str, Optional[Dict[str, Any]]] = {}


def _detect_foo2zjs_profile(printer_name: str) -> Optional[Dict[str, Any]]:
    """
    自动检测 CUPS 打印机是否为 foo2zjs 机型（如 HP LaserJet 1018/1020/1020 Plus），
    并从 /etc/cups/ppd/<name>.ppd 读取精确的 -z 型号与 -P 开关。
    """
    if printer_name in _FOO2ZJS_PROFILE_CACHE:
        return _FOO2ZJS_PROFILE_CACHE[printer_name]

    foo2zjs_bin = shutil.which("foo2zjs")
    ppd_path = Path("/etc/cups/ppd") / f"{printer_name}.ppd"
    if not foo2zjs_bin or not ppd_path.is_file():
        _FOO2ZJS_PROFILE_CACHE[printer_name] = None
        return None

    try:
        head_text = ppd_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        _FOO2ZJS_PROFILE_CACHE[printer_name] = None
        return None

    m_cmd = re.search(r'\*FoomaticRIPCommandLine:\s*"([^"]+)"', head_text)
    if not m_cmd or "foo2zjs" not in m_cmd.group(1):
        _FOO2ZJS_PROFILE_CACHE[printer_name] = None
        return None

    cmd_tpl = m_cmd.group(1)
    m_z = re.search(r"-z(\d+)", cmd_tpl)
    profile = {
        "bin": foo2zjs_bin,
        "z_model": m_z.group(1) if m_z else "1",
        "no_start_plane": (" -P" in f" {cmd_tpl}"),
    }
    _FOO2ZJS_PROFILE_CACHE[printer_name] = profile
    return profile


def _image_to_a4_600dpi_pbm_bytes(img: Image.Image) -> bytes:
    """将任意单页 A4 图像快速转为标准 600x600 DPI (4960x7016) 1-bit P4 raw PBM"""
    target_w, target_h = 4960, 7016
    work = img
    if work.mode == "1":
        b1 = work
    else:
        if work.mode != "L":
            work = work.convert("L")
        # 若原图比目标小（如 200/300 DPI），先在低分辨率做误差扩散半色调（极快且层次细腻），再近邻整数级放大到 600 DPI
        b1 = work.convert("1")

    if b1.size == (target_w, target_h):
        final_pbm = b1
    elif abs(b1.width - target_w) <= 8 and abs(b1.height - target_h) <= 8:
        # 仅差 1~8 像素（例如 4961 vs 4960），直接裁剪/贴齐，零缩放开销
        final_pbm = Image.new("1", (target_w, target_h), 1)
        crop_w = min(b1.width, target_w)
        crop_h = min(b1.height, target_h)
        final_pbm.paste(b1.crop((0, 0, crop_w, crop_h)), (0, 0))
    else:
        scale = min(target_w / b1.width, target_h / b1.height)
        nw = max(1, int(round(b1.width * scale)))
        nh = max(1, int(round(b1.height * scale)))
        resized = b1.resize((nw, nh), Image.Resampling.NEAREST)
        if resized.size == (target_w, target_h):
            final_pbm = resized
        else:
            final_pbm = Image.new("1", (target_w, target_h), 1)
            final_pbm.paste(resized, ((target_w - nw) // 2, (target_h - nh) // 2))

    buf = io.BytesIO()
    final_pbm.save(buf, format="PPM")
    return buf.getvalue()


def _parse_pbm_header_size(pbm_path: Path) -> Optional[Tuple[int, int]]:
    """0 毫秒读取 P4 PBM 头部宽高，避免用 Pillow 解码 3500 万像素整图"""
    try:
        with open(pbm_path, "rb") as fp:
            head = fp.read(128)
        if not head.startswith(b"P4"):
            return None
        tokens: List[bytes] = []
        i = 2
        n = len(head)
        while i < n and len(tokens) < 2:
            b = head[i : i + 1]
            if b in b" \t\r\n":
                i += 1
                continue
            if b == b"#":
                nl = head.find(b"\n", i)
                if nl < 0:
                    break
                i = nl + 1
                continue
            j = i
            while j < n and head[j : j + 1] not in b" \t\r\n#":
                j += 1
            tokens.append(head[i:j])
            i = j
        if len(tokens) == 2:
            return int(tokens[0]), int(tokens[1])
    except Exception:
        pass
    return None


def _send_pbm_pages_via_foo2zjs(
    printer_name: str,
    profile: Dict[str, Any],
    pbm_sources: List[Any],
    copies: int,
    job_title: str,
) -> bool:
    """将多页 P4 PBM（bytes 或 Path 零拷贝流）直接通过 foo2zjs 编码并经 CUPS raw 秒发打印机"""
    lp_bin = shutil.which("lp")
    if not lp_bin or not pbm_sources:
        return False

    foo_cmd = [
        profile["bin"],
        f"-z{profile['z_model']}",
        "-p9",
        "-r600x600",
        "-g4960x7016",
        "-n1",
    ]
    if profile.get("no_start_plane"):
        foo_cmd.append("-P")

    t_enc0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="fp_zjs_") as td:
        zjs_path = Path(td) / "job.zjs"
        with open(zjs_path, "wb") as out_fp:
            proc_enc = subprocess.Popen(
                foo_cmd,
                stdin=subprocess.PIPE,
                stdout=out_fp,
                stderr=subprocess.PIPE,
            )
            assert proc_enc.stdin is not None
            try:
                for src in pbm_sources:
                    if isinstance(src, Path):
                        with open(src, "rb") as in_fp:
                            shutil.copyfileobj(in_fp, proc_enc.stdin, 256 * 1024)
                    else:
                        proc_enc.stdin.write(src)
                proc_enc.stdin.close()
            except Exception:
                proc_enc.kill()
                return False
            _, _enc_err = proc_enc.communicate(timeout=90)
            if proc_enc.returncode != 0:
                return False

        zjs_size = zjs_path.stat().st_size if zjs_path.is_file() else 0
        if zjs_size < 64:
            return False
        t_enc = time.perf_counter() - t_enc0

        safe_title = re.sub(r"[\r\n]+", " ", (job_title or "ForinPrint")).strip()[:80] or "ForinPrint"
        lp_cmd = [
            lp_bin,
            *_cups_socket_args(),
            "-d",
            printer_name,
            "-n",
            str(max(1, min(99, int(copies)))),
            "-o",
            "raw",
            "-t",
            safe_title,
            str(zjs_path),
        ]
        t_lp0 = time.perf_counter()
        proc_lp = subprocess.run(
            lp_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        if proc_lp.returncode != 0:
            return False
        _wait_cups_job_done(printer_name, proc_lp.stdout or "")
        t_lp = time.perf_counter() - t_lp0
        logger.info(
            "foo2zjs 极速直通完成 (%s, %d页, %.1fKB): 编码=%.2fs, 出纸等待=%.2fs",
            printer_name,
            len(pbm_sources),
            zjs_size / 1024.0,
            t_enc,
            t_lp,
        )
        return True


def _try_print_pdf_foo2zjs(
    printer_name: str,
    pdf_path: Path,
    indices: List[int],
    copies: int,
    orientation: str,
    job_title: str,
) -> bool:
    """针对 foo2zjs 机型用 pdftoppm -mono 直接输出 600 DPI 点阵并零拷贝送入 foo2zjs，彻底跳过 Ghostscript 与 Pillow"""
    profile = _detect_foo2zjs_profile(printer_name)
    pdftoppm_bin = shutil.which("pdftoppm")
    if not profile or not pdftoppm_bin:
        return False

    try:
        t0 = time.perf_counter()
        pbm_sources: List[Any] = []
        with tempfile.TemporaryDirectory(prefix="fp_pbm_") as td:
            for idx in indices:
                page_num = idx + 1
                out_prefix = Path(td) / f"p_{page_num}"
                proc = subprocess.run(
                    [
                        pdftoppm_bin,
                        "-mono",
                        "-r",
                        "600",
                        "-f",
                        str(page_num),
                        "-l",
                        str(page_num),
                        "-singlefile",
                        str(pdf_path),
                        str(out_prefix),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=60,
                )
                out_pbm = out_prefix.with_suffix(".pbm")
                if proc.returncode != 0 or not out_pbm.is_file():
                    return False

                dims = _parse_pbm_header_size(out_pbm)
                need_rot = False
                if dims is not None:
                    pw, ph = dims
                    if orientation == "landscape":
                        need_rot = True
                    elif orientation == "auto" and pw > ph:
                        need_rot = True
                    # 标准竖版 A4 (如 4960x7016 / 4961x7016) 零拷贝直通给 foo2zjs，彻底跳过 Pillow 3500万像素重绘
                    if not need_rot and 4930 <= pw <= 4990 and 6990 <= ph <= 7040:
                        pbm_sources.append(out_pbm)
                        continue

                with Image.open(out_pbm) as raw_pbm:
                    work = raw_pbm.rotate(90, expand=True) if need_rot else raw_pbm
                    pbm_sources.append(_image_to_a4_600dpi_pbm_bytes(work))
                try:
                    out_pbm.unlink()
                except OSError:
                    pass

            logger.info("foo2zjs PDF 点阵准备完成 (%d页): 耗时=%.2fs", len(pbm_sources), time.perf_counter() - t0)
            return _send_pbm_pages_via_foo2zjs(printer_name, profile, pbm_sources, copies, job_title)
    except Exception as exc:
        logger.warning("foo2zjs PDF 直通异常，回退标准 CUPS: %s", exc)
        return False


def print_pdf_direct_cups(
    printer_name: str,
    pdf_path: Path,
    copies: int = 1,
    page_range: str = "",
    orientation: str = "auto",
    job_title: str = "ForinPrint",
) -> Tuple[int, int]:
    """
    CUPS 原生 PDF 快车道：
    - 若目标为 foo2zjs 机型（如 HP LaserJet 1020），优先用 pdftoppm -mono + foo2zjs 零 Ghostscript 直出；
    - 其他机型直接将原始矢量 PDF 交由 CUPS 处理。
    返回: (实打页数, 文档总页数)
    """
    lp_bin = shutil.which("lp")
    if not lp_bin:
        raise RuntimeError("当前系统未安装 CUPS 客户端（缺少 lp 命令），请确认 CUPS 已正确安装。")

    copies = max(1, min(99, int(copies)))
    total_pages = _get_pdf_total_pages(pdf_path)
    indices = parse_page_range(page_range, total_pages)

    if _try_print_pdf_foo2zjs(printer_name, pdf_path, indices, copies, orientation, job_title):
        return len(indices) * copies, total_pages

    safe_title = re.sub(r"[\r\n]+", " ", (job_title or "ForinPrint")).strip()[:80] or "ForinPrint"
    cmd = [
        lp_bin,
        *_cups_socket_args(),
        "-d",
        printer_name,
        "-n",
        str(copies),
        "-t",
        safe_title,
        "-o",
        "media=A4",
        "-o",
        "fit-to-page",
    ]
    if orientation == "landscape":
        cmd.extend(["-o", "orientation-requested=4"])
    elif orientation == "portrait":
        cmd.extend(["-o", "orientation-requested=3"])

    # 仅在用户指定了子页码范围时传递 page-ranges（压缩连续页码如 1-3,5）
    if len(indices) < total_pages:
        ranges: List[str] = []
        start = prev = indices[0] + 1
        for idx in indices[1:]:
            p = idx + 1
            if p == prev + 1:
                prev = p
            else:
                ranges.append(f"{start}-{prev}" if start != prev else str(start))
                start = prev = p
        ranges.append(f"{start}-{prev}" if start != prev else str(start))
        cmd.extend(["-o", f"page-ranges={','.join(ranges)}"])

    cmd.append(str(pdf_path))
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"CUPS 提交打印失败: {err or f'退出码 {proc.returncode}'}")
    _wait_cups_job_done(printer_name, proc.stdout or "")
    return len(indices) * copies, total_pages


def print_images_cups(
    printer_name: str,
    images: List[Image.Image],
    copies: int = 1,
    orientation: str = "auto",
    fit_mode: str = "fit",
    grayscale: bool = True,
    margin_top: float = 10.0,
    margin_bottom: float = 10.0,
    margin_left: float = 10.0,
    margin_right: float = 10.0,
    job_title: str = "ForinPrint",
    output_file: Optional[str] = None,
    dpi: int = 300,
) -> int:
    """Linux / macOS CUPS 打印引擎：按 A4 精确边距/方向/缩放/灰度合成紧凑 PDF 并通过 lp 提交 CUPS"""
    if not images:
        raise ValueError("没有可打印的页面")

    lp_bin = shutil.which("lp")
    if not output_file and not lp_bin:
        raise RuntimeError("当前系统未安装 CUPS 客户端（缺少 lp 命令），请确认 CUPS 已正确安装。")

    copies = max(1, min(99, int(copies)))
    if not output_file:
        all_names = [p["name"] for p in list_printers()]
        if all_names and printer_name not in all_names:
            all_names = [p["name"] for p in list_printers(force_refresh=True)]
        if printer_name not in all_names:
            raise RuntimeError(f"找不到 CUPS 打印机 '{printer_name}'，请检查打印机连接或 CUPS 配置。")

    req_dpi = int(dpi or 300)
    if _IS_LOW_POWER_ARM:
        # 玩客云等 32 位 ARM 上默认 200 DPI（清晰度高且渲染+CUPS处理快 3~4 倍）；用户显式选 600 DPI 时升至 300 DPI
        render_dpi = 300 if req_dpi >= 600 else min(200, max(150, req_dpi))
    else:
        render_dpi = max(150, min(300, req_dpi))

    page_w = int(round(210.0 / 25.4 * render_dpi))
    page_h = int(round(297.0 / 25.4 * render_dpi))
    paper_is_landscape = False
    target_mode = "L" if grayscale else "RGB"
    bg_color: Any = 255 if grayscale else (255, 255, 255)

    composed_pages: List[Image.Image] = []
    for raw_img in images:
        if orientation == "landscape":
            page_is_landscape = True
        elif orientation == "portrait":
            page_is_landscape = False
        else:
            page_is_landscape = raw_img.width > raw_img.height

        need_rotate = page_is_landscape != paper_is_landscape
        if need_rotate:
            eff_top, eff_bottom, eff_left, eff_right = (
                margin_right,
                margin_left,
                margin_top,
                margin_bottom,
            )
        else:
            eff_top, eff_bottom, eff_left, eff_right = (
                margin_top,
                margin_bottom,
                margin_left,
                margin_right,
            )

        box_left, box_top, box_w, box_h = compute_margin_box(
            printable_w=page_w,
            printable_h=page_h,
            dpi_x=float(render_dpi),
            dpi_y=float(render_dpi),
            phys_w=page_w,
            phys_h=page_h,
            phys_offset_x=0,
            phys_offset_y=0,
            margin_top_mm=eff_top,
            margin_bottom_mm=eff_bottom,
            margin_left_mm=eff_left,
            margin_right_mm=eff_right,
        )

        # 一次性在目标色彩模式上旋转并缩放，消除冗余的 L <-> RGB 与二次 resize
        work = raw_img
        if need_rotate:
            work = work.rotate(90, expand=True)
        if work.mode != target_mode:
            work = work.convert(target_mode)

        if fit_mode == "fill":
            scale = max(box_w / work.width, box_h / work.height)
            scaled_w = max(1, int(round(work.width * scale)))
            scaled_h = max(1, int(round(work.height * scale)))
            if work.size != (scaled_w, scaled_h):
                work = work.resize((scaled_w, scaled_h), _RESAMPLE_FILTER)
            crop_x = max(0, (scaled_w - box_w) // 2)
            crop_y = max(0, (scaled_h - box_h) // 2)
            work = work.crop((crop_x, crop_y, crop_x + box_w, crop_y + box_h))
            paste_xy = (box_left, box_top)
        else:
            scale = min(box_w / work.width, box_h / work.height)
            target_w = max(1, int(round(work.width * scale)))
            target_h = max(1, int(round(work.height * scale)))
            if work.size != (target_w, target_h):
                work = work.resize((target_w, target_h), _RESAMPLE_FILTER)
            paste_xy = (box_left + (box_w - target_w) // 2, box_top + (box_h - target_h) // 2)

        if paste_xy == (0, 0) and work.size == (page_w, page_h):
            composed_pages.append(work)
        else:
            sheet = Image.new(target_mode, (page_w, page_h), bg_color)
            sheet.paste(work, paste_xy)
            composed_pages.append(sheet)

    def _save_pdf(target_pdf: Path) -> None:
        first, rest = composed_pages[0], composed_pages[1:]
        first.save(
            str(target_pdf),
            format="PDF",
            resolution=float(render_dpi),
            save_all=True,
            append_images=rest,
        )

    if output_file:
        out_path = Path(output_file)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        _save_pdf(out_path)
        return len(composed_pages) * copies

    # 若目标为 foo2zjs 机型（如 HP LaserJet 1020），直接跳过 PDF + Ghostscript，半色调转 PBM 经 foo2zjs 秒发
    foo_profile = _detect_foo2zjs_profile(printer_name)
    if foo_profile is not None:
        try:
            pbm_chunks = [_image_to_a4_600dpi_pbm_bytes(pg) for pg in composed_pages]
            if _send_pbm_pages_via_foo2zjs(printer_name, foo_profile, pbm_chunks, copies, job_title):
                return len(composed_pages) * copies
        except Exception:
            pass

    with tempfile.TemporaryDirectory(prefix="fp_cups_") as td:
        tmp_pdf = Path(td) / "job.pdf"
        _save_pdf(tmp_pdf)
        safe_title = re.sub(r"[\r\n]+", " ", (job_title or "ForinPrint")).strip()[:80] or "ForinPrint"
        cmd = [
            lp_bin,
            *_cups_socket_args(),
            "-d",
            printer_name,
            "-n",
            str(copies),
            "-t",
            safe_title,
            "-o",
            "media=A4",
            str(tmp_pdf),
        ]
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"CUPS 提交打印失败: {err or f'退出码 {proc.returncode}'}")
        _wait_cups_job_done(printer_name, proc.stdout or "")
    return len(composed_pages) * copies


def print_images_gdi(
    printer_name: str,
    images: List[Image.Image],
    copies: int = 1,
    orientation: str = "auto",
    fit_mode: str = "fit",
    grayscale: bool = True,
    margin_top: float = 10.0,
    margin_bottom: float = 10.0,
    margin_left: float = 10.0,
    margin_right: float = 10.0,
    job_title: str = "ForinPrint",
    output_file: Optional[str] = None,
    dpi: int = 300,
) -> int:
    """跨平台打印入口：Windows 走原生 GDI，Linux/macOS 自动走 CUPS"""
    if not HAS_WIN32:
        return print_images_cups(
            printer_name=printer_name,
            images=images,
            copies=copies,
            orientation=orientation,
            fit_mode=fit_mode,
            grayscale=grayscale,
            margin_top=margin_top,
            margin_bottom=margin_bottom,
            margin_left=margin_left,
            margin_right=margin_right,
            job_title=job_title,
            output_file=output_file,
            dpi=dpi,
        )
    if not images:
        raise ValueError("没有可打印的页面")

    copies = max(1, min(99, int(copies)))
    all_names = [p["name"] for p in list_printers()]
    if printer_name not in all_names:
        raise RuntimeError(f"找不到打印机 '{printer_name}'，请检查连接或刷新打印机列表。")

    hDC = win32ui.CreateDC()
    hDC.CreatePrinterDC(printer_name)
    printed_pages = 0
    doc_started = False
    try:
        printable_w = hDC.GetDeviceCaps(win32con.HORZRES)
        printable_h = hDC.GetDeviceCaps(win32con.VERTRES)
        if printable_w <= 0 or printable_h <= 0:
            raise RuntimeError(f"打印机 '{printer_name}' 返回了无效的页面尺寸。")

        dpi_x = hDC.GetDeviceCaps(win32con.LOGPIXELSX) or 300
        dpi_y = hDC.GetDeviceCaps(win32con.LOGPIXELSY) or 300
        phys_w = hDC.GetDeviceCaps(win32con.PHYSICALWIDTH) or printable_w
        phys_h = hDC.GetDeviceCaps(win32con.PHYSICALHEIGHT) or printable_h
        phys_ox = hDC.GetDeviceCaps(win32con.PHYSICALOFFSETX) or 0
        phys_oy = hDC.GetDeviceCaps(win32con.PHYSICALOFFSETY) or 0
        paper_is_landscape = printable_w > printable_h

        if output_file:
            hDC.StartDoc(job_title, output_file)
        else:
            hDC.StartDoc(job_title)
        doc_started = True

        for _ in range(copies):
            for raw_img in images:
                if orientation == "landscape":
                    page_is_landscape = True
                elif orientation == "portrait":
                    page_is_landscape = False
                else:  # auto
                    page_is_landscape = raw_img.width > raw_img.height

                need_rotate = page_is_landscape != paper_is_landscape
                if need_rotate:
                    # 图像逆时针旋转 90° 后：原顶边->物理左、原底边->物理右、原左边->物理底、原右边->物理顶
                    eff_top, eff_bottom, eff_left, eff_right = (
                        margin_right,
                        margin_left,
                        margin_top,
                        margin_bottom,
                    )
                else:
                    eff_top, eff_bottom, eff_left, eff_right = (
                        margin_top,
                        margin_bottom,
                        margin_left,
                        margin_right,
                    )

                box_left, box_top, box_w, box_h = compute_margin_box(
                    printable_w=printable_w,
                    printable_h=printable_h,
                    dpi_x=dpi_x,
                    dpi_y=dpi_y,
                    phys_w=phys_w,
                    phys_h=phys_h,
                    phys_offset_x=phys_ox,
                    phys_offset_y=phys_oy,
                    margin_top_mm=eff_top,
                    margin_bottom_mm=eff_bottom,
                    margin_left_mm=eff_left,
                    margin_right_mm=eff_right,
                )

                prepared, rect = prepare_image_for_box(
                    raw_img=raw_img,
                    box_left=box_left,
                    box_top=box_top,
                    box_w=box_w,
                    box_h=box_h,
                    paper_is_landscape=paper_is_landscape,
                    orientation=orientation,
                    fit_mode=fit_mode,
                    grayscale=grayscale,
                )
                hDC.StartPage()
                dib = ImageWin.Dib(prepared)
                dib.draw(hDC.GetHandleOutput(), rect)
                hDC.EndPage()
                printed_pages += 1

        hDC.EndDoc()
        doc_started = False
        return printed_pages
    except Exception:
        if doc_started:
            try:
                hDC.AbortDoc()
            except Exception:
                pass
        raise
    finally:
        try:
            hDC.DeleteDC()
        except Exception:
            pass
