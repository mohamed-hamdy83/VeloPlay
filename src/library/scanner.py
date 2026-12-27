"""Background folder scanner, QFileSystemWatcher, ffprobe metadata, and ffmpeg thumbnails."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, QObject, QRunnable, QThreadPool, QTimer, Signal, Slot

from src.config import VIDEO_EXTENSIONS, find_media_tool, get_thumbs_dir
from src.library.models import normalize_fs_path
from src.win32_utils import subprocess_no_window_kwargs

log = logging.getLogger(__name__)


def thumb_cache_path(video_path: str, thumbs_dir: Path | None = None) -> Path:
    """Return deterministic .jpg cache path for a video file."""
    target_dir = thumbs_dir if thumbs_dir is not None else get_thumbs_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(os.path.normcase(normalize_fs_path(video_path)).encode("utf-8")).hexdigest()[:24]
    return target_dir / f"{digest}.jpg"


def probe_video_file(path: str, ffprobe_exe: str | None = None) -> tuple[int, int, int]:
    """Return (duration_ms, width, height) using ffprobe."""
    tool = ffprobe_exe or find_media_tool("ffprobe.exe")
    if not tool:
        return (0, 0, 0)
    cmd = [
        tool,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        path,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            **subprocess_no_window_kwargs(),
        )
        if proc.returncode != 0 or not proc.stdout:
            return (0, 0, 0)
        data = json.loads(proc.stdout)
        duration_ms = 0
        fmt = data.get("format") or {}
        raw_dur = fmt.get("duration")
        if raw_dur is not None:
            try:
                duration_ms = max(0, int(float(raw_dur) * 1000))
            except (ValueError, TypeError):
                pass

        width = 0
        height = 0
        for stream in data.get("streams") or []:
            if stream.get("codec_type") == "video":
                width = int(stream.get("width") or 0)
                height = int(stream.get("height") or 0)
                if duration_ms <= 0 and stream.get("duration") is not None:
                    try:
                        duration_ms = max(0, int(float(stream["duration"]) * 1000))
                    except (ValueError, TypeError):
                        pass
                break
        return (duration_ms, width, height)
    except Exception as exc:
        log.debug("ffprobe failed for %s: %s", path, exc)
        return (0, 0, 0)


def generate_thumbnail(
    video_path: str,
    duration_ms: int,
    out_path: Path,
    ffmpeg_exe: str | None = None,
) -> bool:
    """Extract a 320px-wide JPEG thumbnail via ffmpeg."""
    tool = ffmpeg_exe or find_media_tool("ffmpeg.exe")
    if not tool:
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Seek to 15% (clamped between 0s and 120s) for a representative frame
    if duration_ms > 2000:
        seek_sec = min(120.0, max(1.0, (duration_ms / 1000.0) * 0.15))
    else:
        seek_sec = 0.0

    cmd = [
        tool,
        "-y",
        "-ss",
        f"{seek_sec:.2f}",
        "-i",
        video_path,
        "-frames:v",
        "1",
        "-vf",
        "scale='min(360,iw)':-2",
        "-q:v",
        "4",
        "-loglevel",
        "error",
        str(out_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=20,
            **subprocess_no_window_kwargs(),
        )
        if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
            return True
        # Fallback to frame 0 if seek landed past EOF
        if seek_sec > 0.0:
            cmd[3] = "0.00"
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=20,
                **subprocess_no_window_kwargs(),
            )
            return proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0
        return False
    except Exception as exc:
        log.debug("ffmpeg thumbnail failed for %s: %s", video_path, exc)
        return False


class _WorkerSignals(QObject):
    scan_completed = Signal(str, list, list)  # root_path, discovered_videos, all_dirs
    single_folder_completed = Signal(str, list)  # folder_path, discovered_videos
    metadata_ready = Signal(str, int, int, int, int)  # path, duration_ms, width, height, file_size
    thumbnail_ready = Signal(str, str)  # path, thumb_path
    meta_task_done = Signal(str)  # normcase video path
    task_finished = Signal()


def scan_folder_immediate(folder_path: str) -> list[dict[str, Any]]:
    """Non-recursively list supported video files directly inside folder_path."""
    folder = Path(folder_path)
    if not folder.is_dir():
        return []
    norm_dir = normalize_fs_path(folder)
    folder_name = Path(norm_dir).name or norm_dir
    discovered: list[dict[str, Any]] = []
    try:
        for entry in os.scandir(folder):
            if not entry.is_file():
                continue
            ext = os.path.splitext(entry.name)[1].lower()
            if ext not in VIDEO_EXTENSIONS:
                continue
            try:
                st = entry.stat()
                file_size = int(st.st_size)
                added_at = int(st.st_ctime or st.st_mtime)
            except OSError:
                continue
            discovered.append(
                {
                    "path": normalize_fs_path(entry.path),
                    "folder_path": norm_dir,
                    "folder_name": folder_name,
                    "filename": entry.name,
                    "file_size": file_size,
                    "added_at": added_at,
                }
            )
    except Exception as exc:
        log.warning("Error scanning single folder %s: %s", folder_path, exc)
    return discovered


class _SingleFolderScanRunnable(QRunnable):
    """Non-recursively scans one immediate folder for video files (used by Explorer/IPC opens)."""

    def __init__(self, folder_path: str, signals: _WorkerSignals) -> None:
        super().__init__()
        self._folder_path = folder_path
        self._signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:
        folder = Path(self._folder_path)
        if not folder.is_dir():
            self._signals.task_finished.emit()
            return
        norm_dir = normalize_fs_path(folder)
        discovered = scan_folder_immediate(norm_dir)
        self._signals.single_folder_completed.emit(norm_dir, discovered)
        self._signals.task_finished.emit()


class _FolderScanRunnable(QRunnable):
    """Walks a root folder off the UI thread and collects video file records."""

    def __init__(self, root_path: str, signals: _WorkerSignals) -> None:
        super().__init__()
        self._root_path = root_path
        self._signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:
        root = Path(self._root_path)
        if not root.is_dir():
            self._signals.task_finished.emit()
            return

        discovered: list[dict[str, Any]] = []
        all_dirs: list[str] = [normalize_fs_path(root)]
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                # Skip hidden / system directories
                dirnames[:] = [
                    d
                    for d in dirnames
                    if not d.startswith(".") and d.lower() not in {"$recycle.bin", "system volume information"}
                ]
                norm_dir = normalize_fs_path(dirpath)
                all_dirs.append(norm_dir)
                folder_name = Path(norm_dir).name or norm_dir
                for fname in filenames:
                    ext = os.path.splitext(fname)[1].lower()
                    if ext not in VIDEO_EXTENSIONS:
                        continue
                    full_path = os.path.join(dirpath, fname)
                    try:
                        st = os.stat(full_path)
                        file_size = int(st.st_size)
                        added_at = int(st.st_ctime or st.st_mtime)
                    except OSError:
                        continue
                    discovered.append(
                        {
                            "path": normalize_fs_path(full_path),
                            "folder_path": norm_dir,
                            "folder_name": folder_name,
                            "filename": fname,
                            "file_size": file_size,
                            "added_at": added_at,
                        }
                    )
        except Exception as exc:
            log.warning("Error scanning root folder %s: %s", self._root_path, exc)
        finally:
            self._signals.scan_completed.emit(self._root_path, discovered, all_dirs)
            self._signals.task_finished.emit()


class _MetadataThumbRunnable(QRunnable):
    """Runs ffprobe metadata extraction and ffmpeg thumbnail generation."""

    def __init__(
        self,
        video_path: str,
        need_probe: bool,
        need_thumb: bool,
        thumbs_dir: Path,
        signals: _WorkerSignals,
    ) -> None:
        super().__init__()
        self._video_path = video_path
        self._need_probe = need_probe
        self._need_thumb = need_thumb
        self._thumbs_dir = thumbs_dir
        self._signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            if not os.path.isfile(self._video_path):
                return
            duration_ms = 0
            width = 0
            height = 0
            file_size = 0
            try:
                file_size = int(os.path.getsize(self._video_path))
            except OSError:
                pass

            if self._need_probe or self._need_thumb:
                duration_ms, width, height = probe_video_file(self._video_path)
                if self._need_probe:
                    self._signals.metadata_ready.emit(
                        self._video_path, duration_ms, width, height, file_size
                    )

            if self._need_thumb:
                out_path = thumb_cache_path(self._video_path, self._thumbs_dir)
                if out_path.is_file() and out_path.stat().st_size > 0:
                    self._signals.thumbnail_ready.emit(self._video_path, str(out_path))
                elif generate_thumbnail(self._video_path, duration_ms, out_path):
                    self._signals.thumbnail_ready.emit(self._video_path, str(out_path))
        except Exception as exc:
            log.debug("Metadata worker failed for %s: %s", self._video_path, exc)
        finally:
            self._signals.meta_task_done.emit(os.path.normcase(normalize_fs_path(self._video_path)))
            self._signals.task_finished.emit()


class LibraryScanner(QObject):
    """Coordinates QThreadPool scanning, thumbnail workers, and QFileSystemWatcher."""

    scan_started = Signal()
    scan_progress = Signal(int)  # remaining active tasks
    scan_idle = Signal()

    # Forwarded signals routed strictly to LibraryDatabase slots on main thread
    scan_results_ready = Signal(str, list)
    single_folder_results_ready = Signal(str, list)
    metadata_ready = Signal(str, int, int, int, int)
    thumbnail_ready = Signal(str, str)

    def __init__(
        self,
        thumbs_dir: Path | None = None,
        max_threads: int = 3,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._thumbs_dir = thumbs_dir if thumbs_dir is not None else get_thumbs_dir()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, max_threads))

        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_directory_changed)

        self._signals = _WorkerSignals(self)
        self._signals.scan_completed.connect(self._on_scan_completed)
        self._signals.single_folder_completed.connect(self.single_folder_results_ready.emit)
        self._signals.metadata_ready.connect(self.metadata_ready.emit)
        self._signals.thumbnail_ready.connect(self.thumbnail_ready.emit)
        self._signals.meta_task_done.connect(self._on_meta_task_done)
        self._signals.task_finished.connect(self._on_task_finished)

        self._root_paths: list[str] = []
        self._watched_dirs: set[str] = set()
        self._pending_rescan_roots: set[str] = set()
        self._in_flight_meta: set[str] = set()
        self._active_tasks = 0

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(700)
        self._debounce_timer.timeout.connect(self._flush_pending_rescans)

    @property
    def is_busy(self) -> bool:
        return self._active_tasks > 0

    def set_root_paths(self, roots: list[str]) -> None:
        self._root_paths = [normalize_fs_path(r) for r in roots if os.path.isdir(r)]
        self._sync_watcher_dirs(set(self._root_paths))

    def _sync_watcher_dirs(self, desired_dirs: set[str], replace: bool = False) -> None:
        existing = set(self._watcher.directories())
        if replace:
            to_remove = [d for d in existing if d not in desired_dirs]
            if to_remove:
                self._watcher.removePaths(to_remove)
            self._watched_dirs -= set(to_remove)
        # Qt's QFileSystemWatcher on Windows handles hundreds of paths cleanly; cap at 500
        to_add = [d for d in desired_dirs if d not in existing and os.path.isdir(d)]
        if to_add:
            available = max(0, 500 - len(self._watcher.directories()))
            if available > 0:
                self._watcher.addPaths(to_add[:available])
                self._watched_dirs.update(to_add[:available])

    def scan_all(self, roots: list[str]) -> None:
        self.set_root_paths(roots)
        for root in self._root_paths:
            self.scan_root(root)

    def scan_root(self, root_path: str) -> None:
        norm = normalize_fs_path(root_path)
        if not os.path.isdir(norm):
            return
        if norm not in self._root_paths:
            self._root_paths.append(norm)
        self._sync_watcher_dirs({norm})
        self._enqueue_task(_FolderScanRunnable(norm, self._signals))

    def scan_single_folder(self, folder_path: str) -> None:
        """Non-recursively scan a single parent folder without adding it as a recursive root."""
        norm = normalize_fs_path(folder_path)
        if not os.path.isdir(norm):
            return
        self._enqueue_task(_SingleFolderScanRunnable(norm, self._signals))

    @Slot(list)
    def queue_metadata(self, items: list[tuple[str, bool, bool]]) -> None:
        """Queue ffprobe/ffmpeg tasks for videos needing metadata or thumbnails."""
        for video_path, need_probe, need_thumb in items:
            key = os.path.normcase(normalize_fs_path(video_path))
            if key in self._in_flight_meta:
                continue
            self._in_flight_meta.add(key)
            self._enqueue_task(
                _MetadataThumbRunnable(
                    video_path=video_path,
                    need_probe=need_probe,
                    need_thumb=need_thumb,
                    thumbs_dir=self._thumbs_dir,
                    signals=self._signals,
                )
            )

    def _enqueue_task(self, runnable: QRunnable) -> None:
        if self._active_tasks == 0:
            self.scan_started.emit()
        self._active_tasks += 1
        self.scan_progress.emit(self._active_tasks)
        self._pool.start(runnable)

    @Slot(str, list, list)
    def _on_scan_completed(self, root_path: str, discovered: list[dict[str, Any]], all_dirs: list[str]) -> None:
        self._sync_watcher_dirs(set(all_dirs))
        self.scan_results_ready.emit(root_path, discovered)

    @Slot(str)
    def _on_meta_task_done(self, norm_key: str) -> None:
        self._in_flight_meta.discard(norm_key)

    @Slot()
    def _on_task_finished(self) -> None:
        self._active_tasks = max(0, self._active_tasks - 1)
        self.scan_progress.emit(self._active_tasks)
        if self._active_tasks == 0:
            self._in_flight_meta.clear()
            self.scan_idle.emit()

    @Slot(str)
    def _on_directory_changed(self, changed_path: str) -> None:
        norm = os.path.normcase(os.path.normpath(changed_path))
        for root in self._root_paths:
            root_norm = os.path.normcase(os.path.normpath(root))
            try:
                if os.path.commonpath([norm, root_norm]) == root_norm:
                    self._pending_rescan_roots.add(root)
            except ValueError:
                continue
        if self._pending_rescan_roots:
            self._debounce_timer.start()

    def _flush_pending_rescans(self) -> None:
        roots = list(self._pending_rescan_roots)
        self._pending_rescan_roots.clear()
        for root in roots:
            self.scan_root(root)

    def shutdown(self) -> None:
        self._debounce_timer.stop()
        dirs = self._watcher.directories()
        if dirs:
            self._watcher.removePaths(dirs)
        self._pool.clear()
        self._pool.waitForDone(3000)
