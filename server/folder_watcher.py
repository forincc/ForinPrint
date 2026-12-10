import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from .config import UPLOAD_DIR, load_config
from .job_manager import JobManager
from .printer_engine import ALL_SUPPORTED_EXTS, classify_media_type, list_printers


class FolderWatcher:
    """
    自动监控目录打印（配合 OneDrive / 坚果云 / 局域网共享文件夹使用）：
    发现新文件稳定后自动加入打印队列，并归档至 Printed 子目录。
    """

    def __init__(self, job_manager: JobManager) -> None:
        self._job_manager = job_manager
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="ForinPrintWatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _is_file_stable(self, p: Path) -> bool:
        try:
            s1 = p.stat().st_size
            if s1 <= 0:
                return False
            time.sleep(0.6)
            s2 = p.stat().st_size
            return s1 == s2
        except Exception:
            return False

    def _resolve_target_printer(self, cfg: dict) -> str:
        target = (cfg.get("default_printer") or "").strip()
        printers = list_printers()
        names = [p["name"] for p in printers]
        if target and target in names:
            return target
        for p in printers:
            if p["is_default"]:
                return p["name"]
        return names[0] if names else ""

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                cfg = load_config()
                enabled = bool(cfg.get("watch_folder_enabled"))
                folder_str = (cfg.get("watch_folder_path") or "").strip()
                if enabled and folder_str:
                    watch_dir = Path(folder_str)
                    if watch_dir.exists() and watch_dir.is_dir():
                        printed_dir = watch_dir / "Printed"
                        printed_dir.mkdir(exist_ok=True)

                        for item in list(watch_dir.iterdir()):
                            if not item.is_file():
                                continue
                            if item.name.startswith(".") or item.name.startswith("~$"):
                                continue
                            if item.suffix.lower() not in ALL_SUPPORTED_EXTS:
                                continue
                            if not self._is_file_stable(item):
                                continue

                            printer = self._resolve_target_printer(cfg)
                            if not printer:
                                continue

                            copy_name = f"watch_{uuid.uuid4().hex[:8]}_{item.name}"
                            saved_copy = UPLOAD_DIR / copy_name
                            shutil.copy2(str(item), str(saved_copy))

                            dest_archive = printed_dir / item.name
                            if dest_archive.exists():
                                dest_archive = printed_dir / f"{item.stem}_{int(time.time())}{item.suffix}"
                            shutil.move(str(item), str(dest_archive))

                            self._job_manager.submit_file_job(
                                file_path=saved_copy,
                                original_name=item.name,
                                printer_name=printer,
                                media_type=classify_media_type(saved_copy),
                                copies=1,
                                grayscale=bool(cfg.get("default_grayscale", True)),
                                dpi=int(cfg.get("default_dpi", 300)),
                                margin_top=float(cfg.get("default_margin_top_mm", 10.0)),
                                margin_bottom=float(cfg.get("default_margin_bottom_mm", 10.0)),
                                margin_left=float(cfg.get("default_margin_left_mm", 10.0)),
                                margin_right=float(cfg.get("default_margin_right_mm", 10.0)),
                                source="watch_folder",
                            )
            except Exception:
                pass

            self._stop_event.wait(3.0)
