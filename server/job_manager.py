import json
import queue
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import JOBS_FILE, clamp_margin_mm, ensure_dirs, load_config
from .printer_engine import (
    classify_media_type,
    load_file_as_images,
    print_images_gdi,
)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class JobManager:
    """线程安全的顺序打印队列管理器，支持图片与文档分类及四边独立边距"""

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
        media_type: str = "",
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
        resolved_media = media_type if media_type in ("image", "document") else classify_media_type(file_path)
        if resolved_media == "unknown":
            resolved_media = "document"

        m_top = clamp_margin_mm(
            cfg.get("default_margin_top_mm", 10.0) if margin_top is None else margin_top
        )
        m_bottom = clamp_margin_mm(
            cfg.get("default_margin_bottom_mm", 10.0) if margin_bottom is None else margin_bottom
        )
        m_left = clamp_margin_mm(
            cfg.get("default_margin_left_mm", 10.0) if margin_left is None else margin_left
        )
        m_right = clamp_margin_mm(
            cfg.get("default_margin_right_mm", 10.0) if margin_right is None else margin_right
        )

        job_id = uuid.uuid4().hex[:12]
        job: Dict[str, Any] = {
            "id": job_id,
            "media_type": resolved_media,  # image | document
            "filename": original_name,
            "saved_name": file_path.name,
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
            "status": "queued",  # queued | printing | completed | failed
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
            return self.submit_file_job(
                file_path=file_path,
                original_name=old["filename"],
                printer_name=printer,
                media_type=old.get("media_type", ""),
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

    def list_recent_documents(self, limit: int = 20) -> List[Dict[str, Any]]:
        """返回最近打印过的可用文档列表（去重）"""
        with self._lock:
            seen_files = set()
            docs: List[Dict[str, Any]] = []
            for jid in self._order:
                job = self._jobs.get(jid)
                if not job:
                    continue
                if job.get("media_type") != "document":
                    continue
                fp = Path(job.get("file_path", ""))
                if not fp.exists():
                    continue
                key = fp.name
                if key in seen_files:
                    continue
                seen_files.add(key)
                try:
                    size = fp.stat().st_size
                except OSError:
                    size = 0
                docs.append(
                    {
                        "saved_name": fp.name,
                        "filename": job.get("filename", fp.name),
                        "size": size,
                        "total_pages": job.get("total_pages", 0),
                        "last_printed_at": job.get("created_at", ""),
                    }
                )
                if len(docs) >= limit:
                    break
            return docs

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
                jid for jid in self._order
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
                file_path = Path(job["file_path"])

                images, total_pages = load_file_as_images(
                    file_path,
                    page_range=job.get("page_range", ""),
                    dpi=dpi,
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
                    margin_top=float(job.get("margin_top", 10.0)),
                    margin_bottom=float(job.get("margin_bottom", 10.0)),
                    margin_left=float(job.get("margin_left", 10.0)),
                    margin_right=float(job.get("margin_right", 10.0)),
                    job_title=f"ForinPrint - {job['filename']}",
                    output_file=job.get("output_file"),
                )

                with self._lock:
                    job["status"] = "completed"
                    job["printed_pages"] = printed_pages
                    job["finished_at"] = now_str()
                    self._save_history()
            except Exception as exc:
                with self._lock:
                    job["status"] = "failed"
                    job["error"] = str(exc)
                    job["finished_at"] = now_str()
                    self._save_history()
            finally:
                self._queue.task_done()
                time.sleep(0.3)
