import json
import logging
import queue
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import APP_NAME, JOBS_FILE, UPLOAD_DIR, clamp_margin_mm, ensure_dirs, load_config
from .printer_engine import (
    HAS_WIN32,
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_OFFICE_EXTS,
    SUPPORTED_PDF_EXTS,
    _IS_LOW_POWER_ARM,
    get_office_cached_pdf,
    load_file_as_images,
    print_images_gdi,
    print_pdf_direct_cups,
    render_text_to_images,
)

logger = logging.getLogger(APP_NAME)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class JobManager:
    """线程安全的顺序打印队列管理器，支持文件打印、快速便签与四边独立边距"""

    def __init__(self) -> None:
        ensure_dirs()
        self._lock = threading.RLock()
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self._stop_event = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._load_history()

    def start(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._stop_event.clear()
        self._worker = threading.Thread(target=self._run_worker, name="ForinPrintWorker", daemon=True)
        self._worker.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._queue.put("")

    def _load_history(self) -> None:
        if not JOBS_FILE.exists():
            return
        try:
            data = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for item in data[:200]:
                    jid = item.get("id")
                    if not jid:
                        continue
                    if item.get("status") in ("queued", "printing"):
                        item["status"] = "failed"
                        item["error"] = "服务重启，任务未完成，可点击重打"
                    self._jobs[jid] = item
                    self._order.append(jid)
        except Exception:
            pass

    def _save_history(self) -> None:
        with self._lock:
            records = [self._jobs[jid] for jid in self._order[:200] if jid in self._jobs]
            try:
                JOBS_FILE.write_text(
                    json.dumps(records, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

    def submit_file_job(
        self,
        file_path: Path,
        original_name: str,
        printer_name: str,
        copies: int = 1,
        page_range: str = "",
        orientation: str = "auto",
        fit_mode: str = "fit",
        grayscale: bool = True,
        dpi: int = 300,
        margin_top: Optional[float] = None,
        margin_bottom: Optional[float] = None,
        margin_left: Optional[float] = None,
        margin_right: Optional[float] = None,
        source: str = "web",
        output_file: Optional[str] = None,
    ) -> Dict[str, Any]:
        cfg = load_config()
        is_image = file_path.suffix.lower() in SUPPORTED_IMAGE_EXTS
        fallback_margin = 10.0 if is_image else 0.0
        m_top = clamp_margin_mm(
            fallback_margin if margin_top is None else margin_top,
            default=fallback_margin,
        )
        m_bottom = clamp_margin_mm(
            fallback_margin if margin_bottom is None else margin_bottom,
            default=fallback_margin,
        )
        m_left = clamp_margin_mm(
            fallback_margin if margin_left is None else margin_left,
            default=fallback_margin,
        )
        m_right = clamp_margin_mm(
            fallback_margin if margin_right is None else margin_right,
            default=fallback_margin,
        )

        job_id = uuid.uuid4().hex[:12]
        job: Dict[str, Any] = {
            "id": job_id,
            "kind": "file",
            "filename": original_name,
            "file_path": str(file_path),
            "printer": printer_name,
            "copies": max(1, min(99, int(copies))),
            "page_range": page_range.strip(),
            "orientation": orientation,
            "fit_mode": fit_mode,
            "grayscale": bool(grayscale),
            "dpi": int(dpi),
            "margin_top": m_top,
            "margin_bottom": m_bottom,
            "margin_left": m_left,
            "margin_right": m_right,
            "source": source,
            "output_file": output_file,
            "status": "queued",
            "printed_pages": 0,
            "total_pages": 0,
            "error": "",
            "created_at": now_str(),
            "finished_at": "",
        }
        with self._lock:
            self._jobs[job_id] = job
            self._order.insert(0, job_id)
            self._save_history()
        self._queue.put(job_id)
        logger.info("已入队文件打印任务 %s: %s -> %s", job_id, original_name, printer_name)
        return self._public_job(job)

    def submit_text_job(
        self,
        text: str,
        title: str,
        printer_name: str,
        copies: int = 1,
        font_size: int = 12,
        grayscale: bool = True,
        dpi: int = 300,
        source: str = "web",
        output_file: Optional[str] = None,
    ) -> Dict[str, Any]:
        raw_title = (title or "").strip()[:40]
        display_title = raw_title or "快速便签"
        job_id = uuid.uuid4().hex[:12]
        saved_path = UPLOAD_DIR / f"{job_id}_note.txt"
        saved_path.write_text(text, encoding="utf-8")

        job: Dict[str, Any] = {
            "id": job_id,
            "kind": "text",
            "filename": f"{display_title}.txt",
            "note_title": raw_title,
            "file_path": str(saved_path),
            "printer": printer_name,
            "copies": max(1, min(99, int(copies))),
            "font_size": max(8, min(36, int(font_size))),
            "page_range": "",
            "orientation": "portrait",
            "fit_mode": "fit",
            "grayscale": bool(grayscale),
            "dpi": int(dpi),
            "margin_top": 0.0,
            "margin_bottom": 0.0,
            "margin_left": 0.0,
            "margin_right": 0.0,
            "source": source,
            "output_file": output_file,
            "status": "queued",
            "printed_pages": 0,
            "total_pages": 0,
            "error": "",
            "created_at": now_str(),
            "finished_at": "",
        }
        with self._lock:
            self._jobs[job_id] = job
            self._order.insert(0, job_id)
            self._save_history()
        self._queue.put(job_id)
        logger.info("已入队便签打印任务 %s: %s -> %s", job_id, display_title, printer_name)
        return self._public_job(job)

    def reprint_job(self, job_id: str, printer_override: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            old = self._jobs.get(job_id)
            if not old:
                raise KeyError("任务不存在")
            file_path = Path(old.get("file_path", ""))
            if not file_path.exists():
                raise FileNotFoundError("原始文件已被清理，无法重打")

            printer = printer_override or old["printer"]
            if old.get("kind") == "text":
                text = file_path.read_text(encoding="utf-8", errors="replace")
                return self.submit_text_job(
                    text=text,
                    title=old.get("note_title", ""),
                    printer_name=printer,
                    copies=old.get("copies", 1),
                    font_size=old.get("font_size", 12),
                    grayscale=old.get("grayscale", True),
                    dpi=old.get("dpi", 300),
                    source="reprint",
                )
            return self.submit_file_job(
                file_path=file_path,
                original_name=old["filename"],
                printer_name=printer,
                copies=old.get("copies", 1),
                page_range=old.get("page_range", ""),
                orientation=old.get("orientation", "auto"),
                fit_mode=old.get("fit_mode", "fit"),
                grayscale=old.get("grayscale", True),
                dpi=old.get("dpi", 300),
                margin_top=old.get("margin_top", 10.0),
                margin_bottom=old.get("margin_bottom", 10.0),
                margin_left=old.get("margin_left", 10.0),
                margin_right=old.get("margin_right", 10.0),
                source="reprint",
            )

    def list_jobs(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                self._public_job(self._jobs[jid])
                for jid in self._order[:limit]
                if jid in self._jobs
            ]

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return self._public_job(job) if job else None

    def delete_job(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.pop(job_id, None)
            if not job:
                return False
            if job_id in self._order:
                self._order.remove(job_id)
            self._save_history()
            return True

    def clear_history(self) -> int:
        with self._lock:
            keep_ids = [
                jid
                for jid in self._order
                if jid in self._jobs and self._jobs[jid].get("status") in ("queued", "printing")
            ]
            removed = len(self._order) - len(keep_ids)
            self._jobs = {jid: self._jobs[jid] for jid in keep_ids}
            self._order = keep_ids
            self._save_history()
            return removed

    def _public_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: v for k, v in job.items() if k not in ("file_path", "output_file")}
        fp = Path(job.get("file_path", ""))
        out["can_reprint"] = fp.exists()
        return out

    def _run_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                job_id = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if not job_id:
                continue

            with self._lock:
                job = self._jobs.get(job_id)
                if not job:
                    continue
                job["status"] = "printing"
                job["error"] = ""
                self._save_history()

            try:
                cfg = load_config()
                dpi = int(job.get("dpi") or cfg.get("default_dpi", 300))
                eff_dpi = (300 if dpi >= 600 else min(200, max(150, dpi))) if _IS_LOW_POWER_ARM else dpi
                file_path = Path(job["file_path"])
                job_title = f"{APP_NAME} - {job['filename']}"

                # Linux/CUPS 下 PDF 原生直通快车道：无自定义边距且缩放适配时，跳过光栅化 0 秒直传 CUPS
                m_top = float(job.get("margin_top", 10.0))
                m_bottom = float(job.get("margin_bottom", 10.0))
                m_left = float(job.get("margin_left", 10.0))
                m_right = float(job.get("margin_right", 10.0))
                zero_margins = (m_top == 0.0 and m_bottom == 0.0 and m_left == 0.0 and m_right == 0.0)
                ext = file_path.suffix.lower()
                direct_pdf: Optional[Path] = None
                if (
                    not HAS_WIN32
                    and job.get("kind") != "text"
                    and not job.get("output_file")
                    and zero_margins
                    and job.get("fit_mode", "fit") == "fit"
                ):
                    if ext in SUPPORTED_PDF_EXTS:
                        direct_pdf = file_path
                    elif ext in SUPPORTED_OFFICE_EXTS:
                        direct_pdf = get_office_cached_pdf(file_path)

                if direct_pdf is not None:
                    printed_pages, total_pages = print_pdf_direct_cups(
                        printer_name=job["printer"],
                        pdf_path=direct_pdf,
                        copies=job.get("copies", 1),
                        page_range=job.get("page_range", ""),
                        orientation=job.get("orientation", "auto"),
                        job_title=job_title,
                    )
                    with self._lock:
                        job["total_pages"] = total_pages
                else:
                    if job.get("kind") == "text":
                        content = file_path.read_text(encoding="utf-8", errors="replace")
                        images = render_text_to_images(
                            content,
                            title=job.get("note_title", ""),
                            dpi=eff_dpi,
                            font_size_pt=int(job.get("font_size", 12)),
                            margin_top_mm=16.0,
                            margin_bottom_mm=16.0,
                            margin_left_mm=18.0,
                            margin_right_mm=18.0,
                            show_footer=True,
                        )
                        total_pages = len(images)
                        m_top = m_bottom = m_left = m_right = 0.0
                    else:
                        images, total_pages = load_file_as_images(
                            file_path,
                            page_range=job.get("page_range", ""),
                            dpi=eff_dpi,
                        )

                    with self._lock:
                        job["total_pages"] = total_pages
                        self._save_history()

                    printed_pages = print_images_gdi(
                        printer_name=job["printer"],
                        images=images,
                        copies=job.get("copies", 1),
                        orientation=job.get("orientation", "auto"),
                        fit_mode=job.get("fit_mode", "fit"),
                        grayscale=job.get("grayscale", True),
                        margin_top=m_top,
                        margin_bottom=m_bottom,
                        margin_left=m_left,
                        margin_right=m_right,
                        job_title=job_title,
                        output_file=job.get("output_file"),
                        dpi=eff_dpi,
                    )

                with self._lock:
                    job["status"] = "completed"
                    job["printed_pages"] = printed_pages
                    job["finished_at"] = now_str()
                    self._save_history()
                logger.info("打印任务 %s 完成 (%s 页)", job_id, printed_pages)
            except Exception as exc:
                logger.exception("打印任务 %s 失败: %s", job_id, exc)
                with self._lock:
                    job["status"] = "failed"
                    job["error"] = str(exc)
                    job["finished_at"] = now_str()
                    self._save_history()
            finally:
                self._queue.task_done()
