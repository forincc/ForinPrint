import io
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf as fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageWin

try:
    import pythoncom
    import win32api
    import win32com.client
    import win32con
    import win32print
    import win32ui

    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


SUPPORTED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif", ".tif", ".tiff"}
SUPPORTED_PDF_EXTS = {".pdf"}
SUPPORTED_TEXT_EXTS = {".txt", ".md", ".log", ".csv", ".json", ".xml", ".py", ".ini"}
SUPPORTED_OFFICE_EXTS = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".rtf"}
SUPPORTED_DOCUMENT_EXTS = SUPPORTED_PDF_EXTS | SUPPORTED_OFFICE_EXTS | SUPPORTED_TEXT_EXTS
ALL_SUPPORTED_EXTS = SUPPORTED_IMAGE_EXTS | SUPPORTED_DOCUMENT_EXTS


def classify_media_type(file_path: Path) -> str:
    """区分文件类型：image（图片）或 document（文档）"""
    ext = file_path.suffix.lower()
    if ext in SUPPORTED_IMAGE_EXTS:
        return "image"
    if ext in SUPPORTED_DOCUMENT_EXTS:
        return "document"
    return "unknown"


def decode_printer_status(status: int) -> Tuple[str, bool]:
    """将 Windows 打印机状态码转换为中文说明及是否就绪"""
    if status == 0:
        return "就绪", True
    flags = [
        (0x00000001, "已暂停"),
        (0x00000002, "错误"),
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
        (0x00001000, "不可用"),
        (0x00002000, "等待中"),
        (0x00004000, "处理中"),
        (0x00008000, "初始化中"),
        (0x00010000, "预热中"),
        (0x00020000, "碳粉不足"),
        (0x00040000, "无碳粉"),
        (0x00400000, "机盖打开"),
        (0x00800000, "脱机/未连接"),
    ]
    matched = [label for bit, label in flags if status & bit]
    if not matched:
        return f"状态码 0x{status:X}", True
    fatal_bits = 0x00000002 | 0x00000008 | 0x00000010 | 0x00000080 | 0x00001000 | 0x00040000 | 0x00400000
    is_ready = not bool(status & fatal_bits)
    return " / ".join(matched), is_ready


def list_printers() -> List[Dict[str, Any]]:
    """列出本机所有可用 Windows 打印机"""
    if not HAS_WIN32:
        return []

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
        # PRINTER_ATTRIBUTE_WORK_OFFLINE = 0x400
        if attrs & 0x00000400:
            status_code |= 0x00000080
        status_text, is_ready = decode_printer_status(status_code)
        result.append(
            {
                "name": name,
                "driver": p.get("pDriverName", ""),
                "port": p.get("pPortName", ""),
                "status_text": status_text,
                "is_ready": is_ready,
                "jobs_count": p.get("cJobs", 0),
                "is_default": name == default_printer,
                "is_virtual": any(
                    kw in name.lower()
                    for kw in ["pdf", "xps", "onenote", "fax", "printershare"]
                ),
            }
        )

    # 优先把非虚拟实体打印机和默认打印机排在前面（例如 HP LaserJet 1020 Plus）
    result.sort(key=lambda x: (not x["is_default"], x["is_virtual"], x["name"].lower()))
    return result


def parse_page_range(page_range: str, total_pages: int) -> List[int]:
    """
    解析页码范围（1-based），返回 0-based 索引列表。
    例如: "1-3, 5" -> [0, 1, 2, 4]
    """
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


def find_chinese_font(size: int) -> ImageFont.FreeTypeFont:
    """寻找系统内置的中文字体，确保中文文本文档排版清晰无方块"""
    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = [
        windir / "msyh.ttc",
        windir / "msyh.ttf",
        windir / "simhei.ttf",
        windir / "simsun.ttc",
        windir / "Deng.ttf",
        windir / "arial.ttf",
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/System/Library/Fonts/STHeiti Light.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    ]
    for font_path in candidates:
        if font_path.exists():
            try:
                return ImageFont.truetype(str(font_path), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def render_text_document_to_images(
    text: str,
    title: str = "",
    dpi: int = 300,
    font_size_pt: int = 12,
    margin_top_mm: float = 15.0,
    margin_bottom_mm: float = 15.0,
    margin_left_mm: float = 15.0,
    margin_right_mm: float = 15.0,
) -> List[Image.Image]:
    """将纯文本文档（.txt/.md 等）排版为标准 A4 高清图像列表，支持上下左右独立边距"""
    width = int(round(210.0 / 25.4 * dpi))
    height = int(round(297.0 / 25.4 * dpi))

    m_left = int(round(max(0.0, min(80.0, margin_left_mm)) / 25.4 * dpi))
    m_right = int(round(max(0.0, min(80.0, margin_right_mm)) / 25.4 * dpi))
    m_top = int(round(max(0.0, min(80.0, margin_top_mm)) / 25.4 * dpi))
    m_bottom = int(round(max(0.0, min(80.0, margin_bottom_mm)) / 25.4 * dpi))

    content_width = max(int(width * 0.2), width - m_left - m_right)
    font_px = max(18, int(font_size_pt * dpi / 72))
    title_px = int(font_px * 1.4)
    body_font = find_chinese_font(font_px)
    title_font = find_chinese_font(title_px)
    line_height = int(font_px * 1.55)

    dummy_img = Image.new("RGB", (10, 10), "white")
    dummy_draw = ImageDraw.Draw(dummy_img)

    wrapped_lines: List[str] = []
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw_line == "":
            wrapped_lines.append("")
            continue
        current = ""
        for ch in raw_line:
            test = current + ch
            bbox = dummy_draw.textbbox((0, 0), test, font=body_font)
            if (bbox[2] - bbox[0]) > content_width and current:
                wrapped_lines.append(current)
                current = ch
            else:
                current = test
        if current:
            wrapped_lines.append(current)

    if not wrapped_lines:
        wrapped_lines = [" "]

    pages: List[Image.Image] = []
    idx = 0
    page_num = 1
    while idx < len(wrapped_lines):
        img = Image.new("RGB", (width, height), "white")
        draw = ImageDraw.Draw(img)
        y = m_top

        if page_num == 1 and title.strip():
            draw.text((m_left, y), title.strip(), fill="black", font=title_font)
            y += int(title_px * 1.55)
            draw.line((m_left, y, m_left + content_width, y), fill="#444444", width=max(2, dpi // 150))
            y += int(font_px * 0.8)

        max_y = max(y + line_height, height - m_bottom - line_height)
        while idx < len(wrapped_lines) and y <= max_y:
            draw.text((m_left, y), wrapped_lines[idx], fill="black", font=body_font)
            y += line_height
            idx += 1

        pages.append(img)
        page_num += 1

    return pages


def convert_office_to_pdf(input_path: Path, output_pdf: Path) -> bool:
    """
    将 Office 文档（Word / Excel / PowerPoint）静默转换为 PDF。
    依次尝试：Microsoft Office COM -> WPS COM -> LibreOffice CLI。
    """
    ext = input_path.suffix.lower()
    abs_in = str(input_path.resolve())
    abs_out = str(output_pdf.resolve())

    if HAS_WIN32:
        pythoncom.CoInitialize()
        try:
            if ext in (".doc", ".docx", ".rtf"):
                for prog_id in ("Word.Application", "KWPS.Application"):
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

            elif ext in (".xls", ".xlsx"):
                for prog_id in ("Excel.Application", "KET.Application"):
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

            elif ext in (".ppt", ".pptx"):
                for prog_id in ("PowerPoint.Application", "KWPP.Application"):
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
            subprocess.run(
                [
                    soffice,
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(output_pdf.parent),
                    abs_in,
                ],
                check=True,
                timeout=90,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            generated = output_pdf.parent / f"{input_path.stem}.pdf"
            if generated.exists():
                if generated != output_pdf:
                    shutil.move(str(generated), str(output_pdf))
                return True
        except Exception:
            pass

    return False


def get_file_info_and_preview(file_path: Path) -> Dict[str, Any]:
    """解析上传文件的分类（image/document）、具体格式与总页数"""
    ext = file_path.suffix.lower()
    media_type = classify_media_type(file_path)
    if ext in SUPPORTED_PDF_EXTS:
        with fitz.open(str(file_path)) as doc:
            return {"media_type": media_type, "type": "pdf", "total_pages": len(doc)}
    if ext in SUPPORTED_IMAGE_EXTS:
        with Image.open(file_path) as img:
            img = ImageOps.exif_transpose(img)
            n_frames = getattr(img, "n_frames", 1) if ext in (".tif", ".tiff") else 1
            return {
                "media_type": media_type,
                "type": "image",
                "total_pages": n_frames,
                "width": img.width,
                "height": img.height,
            }
    if ext in SUPPORTED_TEXT_EXTS:
        content = file_path.read_text(encoding="utf-8", errors="replace")
        pages = render_text_document_to_images(content, title=file_path.name, dpi=100)
        return {"media_type": media_type, "type": "text", "total_pages": len(pages)}
    if ext in SUPPORTED_OFFICE_EXTS:
        return {"media_type": media_type, "type": "office", "total_pages": 0}
    return {"media_type": "unknown", "type": "unknown", "total_pages": 0}


def generate_preview_png(file_path: Path, page_index: int = 0) -> bytes:
    """生成指定文件某一页的 PNG 预览图"""
    ext = file_path.suffix.lower()
    if ext in SUPPORTED_PDF_EXTS:
        with fitz.open(str(file_path)) as doc:
            if len(doc) == 0:
                raise ValueError("PDF 文件为空")
            idx = max(0, min(page_index, len(doc) - 1))
            pix = doc[idx].get_pixmap(dpi=120, alpha=False)
            return pix.tobytes("png")

    if ext in SUPPORTED_IMAGE_EXTS:
        with Image.open(file_path) as img:
            if ext in (".tif", ".tiff") and getattr(img, "n_frames", 1) > 1:
                img.seek(max(0, min(page_index, img.n_frames - 1)))
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((1100, 1500), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()

    if ext in SUPPORTED_TEXT_EXTS:
        content = file_path.read_text(encoding="utf-8", errors="replace")
        pages = render_text_document_to_images(content, title=file_path.name, dpi=120)
        idx = max(0, min(page_index, len(pages) - 1))
        buf = io.BytesIO()
        pages[idx].save(buf, format="PNG")
        return buf.getvalue()

    raise ValueError("该文件格式暂不支持直接预览，打印时将自动转换")


def load_file_as_images(
    file_path: Path,
    page_range: str = "",
    dpi: int = 300,
) -> Tuple[List[Image.Image], int]:
    """将图片 / PDF / 文本 / Office 文件统一转换为待打印的高清 PIL Image 列表"""
    ext = file_path.suffix.lower()

    if ext in SUPPORTED_PDF_EXTS:
        images: List[Image.Image] = []
        with fitz.open(str(file_path)) as doc:
            total = len(doc)
            indices = parse_page_range(page_range, total)
            for idx in indices:
                pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                images.append(img)
        return images, total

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
        all_pages = render_text_document_to_images(
            content,
            title=file_path.name,
            dpi=dpi,
            margin_top_mm=0.0,
            margin_bottom_mm=0.0,
            margin_left_mm=0.0,
            margin_right_mm=0.0,
        )
        total = len(all_pages)
        indices = parse_page_range(page_range, total)
        return [all_pages[i] for i in indices], total

    if ext in SUPPORTED_OFFICE_EXTS:
        with tempfile.TemporaryDirectory(prefix="forinprint_office_") as tmp_dir:
            out_pdf = Path(tmp_dir) / "converted.pdf"
            ok = convert_office_to_pdf(file_path, out_pdf)
            if not ok:
                raise RuntimeError(
                    "无法转换 Office 文档：本机未检测到 Microsoft Office、WPS 或 LibreOffice。"
                    "建议先将文档导出为 PDF 后再打印。"
                )
            return load_file_as_images(out_pdf, page_range=page_range, dpi=dpi)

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
    """
    根据打印机物理尺寸、DPI 以及用户设置的上下左右独立边距（毫米），
    计算在可打印 DC 坐标系内的目标矩形区域 (left, top, width, height)。
    """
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

    # 保护最小内容区域，避免用户输入过大边距导致宽度/高度为 0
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
    """
    按纸张方向、灰度模式、缩放模式与四边边距矩形区域处理单页图像，
    返回 (处理后的 PIL 图像, 绘制矩形 (x1, y1, x2, y2))。
    """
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
        # 铺满边距区域：等比放大并居中裁切，确保绝不越出上下左右边距
        scale = max(box_w / img.width, box_h / img.height)
        scaled_w = max(1, int(round(img.width * scale)))
        scaled_h = max(1, int(round(img.height * scale)))
        img = img.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
        crop_x = max(0, (scaled_w - box_w) // 2)
        crop_y = max(0, (scaled_h - box_h) // 2)
        img = img.crop((crop_x, crop_y, crop_x + box_w, crop_y + box_h))
        return img, (box_left, box_top, box_left + box_w, box_top + box_h)

    # fit 模式：完整适应边距矩形内部并居中
    scale = min(box_w / img.width, box_h / img.height)
    target_w = max(1, int(round(img.width * scale)))
    target_h = max(1, int(round(img.height * scale)))
    offset_x = box_left + (box_w - target_w) // 2
    offset_y = box_top + (box_h - target_h) // 2

    if img.width > target_w * 1.2 or img.height > target_h * 1.2:
        img = img.resize((target_w, target_h), Image.Resampling.LANCZOS)

    return img, (offset_x, offset_y, offset_x + target_w, offset_y + target_h)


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
) -> int:
    """
    通过 Windows 原生 GDI 引擎直接向打印机输出高清图像。
    支持精确到毫米的上下左右独立边距设置，完美兼容 HP LaserJet 1020 Plus 等 GDI 打印机。
    """
    if not HAS_WIN32:
        raise RuntimeError("当前运行环境缺少 pywin32，无法调用 Windows 打印机。")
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

        box_left, box_top, box_w, box_h = compute_margin_box(
            printable_w=printable_w,
            printable_h=printable_h,
            dpi_x=dpi_x,
            dpi_y=dpi_y,
            phys_w=phys_w,
            phys_h=phys_h,
            phys_offset_x=phys_ox,
            phys_offset_y=phys_oy,
            margin_top_mm=margin_top,
            margin_bottom_mm=margin_bottom,
            margin_left_mm=margin_left,
            margin_right_mm=margin_right,
        )
        paper_is_landscape = printable_w > printable_h

        if output_file:
            hDC.StartDoc(job_title, output_file)
        else:
            hDC.StartDoc(job_title)
        doc_started = True

        for _ in range(copies):
            for raw_img in images:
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
