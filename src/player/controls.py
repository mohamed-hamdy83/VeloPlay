"""Custom painted seek/volume sliders and async timeline hover thumbnail previews."""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from src.config import find_media_tool, get_thumbs_dir
from src.library.models import BookmarkRecord
from src.player.mpv_widget import format_time
from src.theme import ACCENT_BLUE, ACCENT_BLUE_LIGHT, TEXT_MUTED, TEXT_PRIMARY, WARNING_AMBER
from src.win32_utils import ensure_overlay_zorder, subprocess_no_window_kwargs

log = logging.getLogger(__name__)

# Timeline thumbnail preview constants
PREVIEW_IMAGE_W = 168
PREVIEW_IMAGE_H = 95
PREVIEW_DEBOUNCE_MS = 110
PREVIEW_MAX_CACHE_ITEMS = 128
PREVIEW_FFMPEG_TIMEOUT_S = 8.0


def scrub_bucket_step(duration_sec: float) -> int:
    """Choose a cache-friendly timestamp bucket interval (seconds) based on duration."""
    if duration_sec <= 120.0:
        return 1
    if duration_sec <= 600.0:
        return 2
    if duration_sec <= 3600.0:
        return 5
    if duration_sec <= 10800.0:
        return 10
    return 15


def scrub_bucket_second(seconds: float, duration_sec: float) -> int:
    """Snap a hover timestamp into a stable cache bucket clamped inside [0, duration)."""
    if duration_sec <= 0.0:
        return 0
    step = scrub_bucket_step(duration_sec)
    safe_max = max(0.0, duration_sec - 0.1)
    clamped = max(0.0, min(safe_max, float(seconds)))
    bucket = int(round(clamped / step)) * step
    return max(0, min(int(safe_max), bucket))


def compute_video_cache_key(video_path: str) -> str:
    """Return a short deterministic hash incorporating path, size, and mtime."""
    resolved = str(Path(video_path).resolve())
    norm_path = os.path.normcase(resolved)
    try:
        st = os.stat(resolved)
        sig = f"{norm_path}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        sig = norm_path
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]


def scrub_thumb_cache_path(video_key: str, bucket_sec: int, thumbs_dir: Path) -> Path:
    """Return deterministic .jpg cache path strictly under thumbs_dir."""
    return thumbs_dir / f"scrub_{video_key}_{bucket_sec:06d}.jpg"


class _ThumbSignals(QObject):
    ready = Signal(str, int, str)  # video_key, bucket_sec, image_path
    finished = Signal(str)  # cache_path_key


class _ScrubThumbRunnable(QRunnable):
    """Extract a single low-latency preview frame via ffmpeg on QThreadPool."""

    def __init__(
        self,
        video_path: str,
        video_key: str,
        bucket_sec: int,
        seek_sec: float,
        out_path: Path,
        ffmpeg_exe: str,
        cancel_event: threading.Event,
        proc_lock: threading.Lock,
        active_procs: set[subprocess.Popen[bytes]],
        signals: _ThumbSignals,
    ) -> None:
        super().__init__()
        self._video_path = video_path
        self._video_key = video_key
        self._bucket_sec = bucket_sec
        self._seek_sec = max(0.0, float(seek_sec))
        self._out_path = out_path
        self._ffmpeg_exe = ffmpeg_exe
        self._cancel_event = cancel_event
        self._proc_lock = proc_lock
        self._active_procs = active_procs
        self._signals = signals
        self.setAutoDelete(True)

    def _extract_once(self, seek_sec: float, tmp_path: Path) -> bool:
        if self._cancel_event.is_set():
            return False
        cmd = [
            self._ffmpeg_exe,
            "-y",
            "-nostdin",
            "-skip_frame",
            "nokey",
            "-ss",
            f"{seek_sec:.2f}",
            "-i",
            self._video_path,
            "-an",
            "-sn",
            "-dn",
            "-frames:v",
            "1",
            "-vf",
            "scale='min(240,iw)':-2",
            "-q:v",
            "5",
            "-loglevel",
            "error",
            str(tmp_path),
        ]
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **subprocess_no_window_kwargs(),
            )
            with self._proc_lock:
                if self._cancel_event.is_set():
                    proc.terminate()
                    return False
                self._active_procs.add(proc)
            proc.communicate(timeout=PREVIEW_FFMPEG_TIMEOUT_S)
            return (
                not self._cancel_event.is_set()
                and proc.returncode == 0
                and tmp_path.is_file()
                and tmp_path.stat().st_size > 0
            )
        except subprocess.TimeoutExpired:
            if proc is not None:
                try:
                    proc.kill()
                    proc.communicate(timeout=2.0)
                except Exception:
                    pass
            return False
        except Exception as exc:
            log.debug("Timeline thumbnail extraction failed for %s: %s", self._video_path, exc)
            return False
        finally:
            if proc is not None:
                with self._proc_lock:
                    self._active_procs.discard(proc)

    def run(self) -> None:
        cache_key = str(self._out_path)
        tmp_path = self._out_path.with_name(
            f".{self._out_path.stem}.{os.getpid()}.{threading.get_ident()}.tmp.jpg"
        )
        try:
            if self._cancel_event.is_set():
                return
            if self._out_path.is_file() and self._out_path.stat().st_size > 0:
                self._signals.ready.emit(self._video_key, self._bucket_sec, str(self._out_path))
                return
            if not os.path.isfile(self._video_path):
                return
            self._out_path.parent.mkdir(parents=True, exist_ok=True)
            ok = self._extract_once(self._seek_sec, tmp_path)
            if not ok and self._seek_sec > 0.0 and not self._cancel_event.is_set():
                # Retry near the start/earlier frame if input seek landed past the last keyframe
                fallback_seek = max(0.0, self._seek_sec - 2.0) if self._seek_sec > 2.5 else 0.0
                ok = self._extract_once(fallback_seek, tmp_path)
            if ok and not self._cancel_event.is_set():
                os.replace(tmp_path, self._out_path)
                self._signals.ready.emit(self._video_key, self._bucket_sec, str(self._out_path))
        except Exception as exc:
            log.debug("Timeline thumbnail worker error: %s", exc)
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            if not self._cancel_event.is_set():
                self._signals.finished.emit(cache_key)


class TimelineThumbProvider(QObject):
    """Debounced async thumbnail extractor + LRU/disk cache for SeekSlider previews."""

    thumbnail_ready = Signal(str, int, QPixmap)  # video_key, bucket_sec, pixmap

    def __init__(
        self,
        thumbs_dir: Path | None = None,
        debounce_ms: int = PREVIEW_DEBOUNCE_MS,
        max_threads: int = 2,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._thumbs_dir = Path(thumbs_dir) if thumbs_dir is not None else get_thumbs_dir()
        self._thumbs_dir.mkdir(parents=True, exist_ok=True)
        self._ffmpeg_exe: str | None = find_media_tool("ffmpeg.exe")
        self._shutting_down = False
        self._cancel_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._active_procs: set[subprocess.Popen[bytes]] = set()

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, max_threads))

        self._signals = _ThumbSignals(self)
        self._signals.ready.connect(self._on_worker_ready)
        self._signals.finished.connect(self._on_worker_finished)

        self._mem_cache: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
        self._in_flight: set[str] = set()
        self._pending_request: tuple[str, str, int, float] | None = None

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(max(20, int(debounce_ms)))
        self._debounce_timer.timeout.connect(self._dispatch_pending)

    @property
    def thumbs_dir(self) -> Path:
        return self._thumbs_dir

    @property
    def ffmpeg_available(self) -> bool:
        return self._ffmpeg_exe is not None

    def set_thumbs_dir(self, thumbs_dir: Path) -> None:
        self._thumbs_dir = Path(thumbs_dir)
        self._thumbs_dir.mkdir(parents=True, exist_ok=True)
        self._mem_cache.clear()

    def get_cached_pixmap(self, video_key: str, bucket_sec: int) -> QPixmap | None:
        """Return a cached QPixmap from memory LRU or disk cache without spawning ffmpeg."""
        if not video_key:
            return None
        mem_key = (video_key, bucket_sec)
        pix = self._mem_cache.get(mem_key)
        if pix is not None and not pix.isNull():
            self._mem_cache.move_to_end(mem_key)
            return pix

        disk_path = scrub_thumb_cache_path(video_key, bucket_sec, self._thumbs_dir)
        if disk_path.is_file() and disk_path.stat().st_size > 0:
            loaded = QPixmap(str(disk_path))
            if not loaded.isNull():
                self._store_mem(mem_key, loaded)
                return loaded
        return None

    def request_thumbnail(
        self, video_path: str, video_key: str, bucket_sec: int, seek_sec: float
    ) -> QPixmap | None:
        """Return cached pixmap immediately if available, else schedule debounced extraction."""
        if self._shutting_down or not video_path or not video_key:
            return None
        cached = self.get_cached_pixmap(video_key, bucket_sec)
        if cached is not None:
            # Cancel stale pending debounce since we already satisfied current hover position
            self._pending_request = None
            self._debounce_timer.stop()
            return cached
        if not self._ffmpeg_exe:
            self._ffmpeg_exe = find_media_tool("ffmpeg.exe")
        if not self._ffmpeg_exe:
            return None

        self._pending_request = (video_path, video_key, bucket_sec, seek_sec)
        self._debounce_timer.start()
        return None

    def cancel_pending(self) -> None:
        self._pending_request = None
        self._debounce_timer.stop()

    def _store_mem(self, key: tuple[str, int], pixmap: QPixmap) -> None:
        self._mem_cache[key] = pixmap
        self._mem_cache.move_to_end(key)
        while len(self._mem_cache) > PREVIEW_MAX_CACHE_ITEMS:
            self._mem_cache.popitem(last=False)

    def _dispatch_pending(self) -> None:
        if self._shutting_down or self._pending_request is None or not self._ffmpeg_exe:
            return
        video_path, video_key, bucket_sec, seek_sec = self._pending_request
        self._pending_request = None

        out_path = scrub_thumb_cache_path(video_key, bucket_sec, self._thumbs_dir)
        cache_key = str(out_path)
        if cache_key in self._in_flight:
            return
        if out_path.is_file() and out_path.stat().st_size > 0:
            pix = self.get_cached_pixmap(video_key, bucket_sec)
            if pix is not None:
                self.thumbnail_ready.emit(video_key, bucket_sec, pix)
            return

        self._in_flight.add(cache_key)
        runnable = _ScrubThumbRunnable(
            video_path=video_path,
            video_key=video_key,
            bucket_sec=bucket_sec,
            seek_sec=seek_sec,
            out_path=out_path,
            ffmpeg_exe=self._ffmpeg_exe,
            cancel_event=self._cancel_event,
            proc_lock=self._proc_lock,
            active_procs=self._active_procs,
            signals=self._signals,
        )
        self._pool.start(runnable)

    @Slot(str, int, str)
    def _on_worker_ready(self, video_key: str, bucket_sec: int, image_path: str) -> None:
        if self._shutting_down:
            return
        pix = QPixmap(image_path)
        if pix.isNull():
            return
        self._store_mem((video_key, bucket_sec), pix)
        self.thumbnail_ready.emit(video_key, bucket_sec, pix)

    @Slot(str)
    def _on_worker_finished(self, cache_key: str) -> None:
        self._in_flight.discard(cache_key)

    def shutdown(self) -> None:
        """Stop debouncing, cancel queued jobs, kill active ffmpeg processes, and drain pool."""
        self._shutting_down = True
        self._cancel_event.set()
        self._debounce_timer.stop()
        self._pending_request = None
        self._pool.clear()
        with self._proc_lock:
            procs = list(self._active_procs)
        for proc in procs:
            try:
                proc.terminate()
            except Exception:
                pass
        self._pool.waitForDone(2000)
        with self._proc_lock:
            remaining = list(self._active_procs)
        for proc in remaining:
            try:
                proc.kill()
            except Exception:
                pass
        self._in_flight.clear()
        self._mem_cache.clear()


class ThumbnailPreviewPopup(QWidget):
    """Floating non-activating thumbnail + timestamp preview window above SeekSlider."""

    def __init__(self, owner_window: QWidget | None = None) -> None:
        super().__init__(
            owner_window,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._owner_window = owner_window

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("thumbPreviewCard")
        outer.addWidget(self.card)

        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        self.image_label = QLabel()
        self.image_label.setObjectName("thumbPreviewImage")
        self.image_label.setFixedSize(PREVIEW_IMAGE_W, PREVIEW_IMAGE_H)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.time_label = QLabel("00:00")
        self.time_label.setObjectName("thumbPreviewTime")
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("tinyMuted")
        self.meta_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.meta_label.setMaximumWidth(PREVIEW_IMAGE_W)
        self.meta_label.setVisible(False)

        layout.addWidget(self.image_label)
        layout.addWidget(self.time_label)
        layout.addWidget(self.meta_label)
        self.adjustSize()

    def set_owner_window(self, owner_window: QWidget | None) -> None:
        if owner_window is None or owner_window is self._owner_window:
            return
        was_visible = self.isVisible()
        self._owner_window = owner_window
        if was_visible:
            self.raise_above_owner()

    def set_timestamp(self, text: str) -> None:
        self.time_label.setText(text)

    def set_meta_text(self, text: str) -> None:
        clean = str(text or "").strip()
        if clean:
            metrics = self.meta_label.fontMetrics()
            elided = metrics.elidedText(clean, Qt.TextElideMode.ElideRight, PREVIEW_IMAGE_W)
            self.meta_label.setText(elided)
            self.meta_label.setVisible(True)
        else:
            self.meta_label.setText("")
            self.meta_label.setVisible(False)

    def set_pixmap(self, pixmap: QPixmap | None, placeholder: str = "Loading preview…") -> None:
        if pixmap is not None and not pixmap.isNull():
            scaled = pixmap.scaled(
                PREVIEW_IMAGE_W,
                PREVIEW_IMAGE_H,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.image_label.setText("")
            self.image_label.setPixmap(scaled)
        else:
            self.image_label.clear()
            self.image_label.setText(placeholder)

    def show_at(self, global_anchor_x: int, slider_top_global_y: int) -> None:
        self.adjustSize()
        popup_w = self.width()
        popup_h = self.height()
        x = global_anchor_x - popup_w // 2
        y = slider_top_global_y - popup_h - 12

        screen = QApplication.screenAt(QPoint(global_anchor_x, slider_top_global_y)) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 6, min(x, avail.right() - popup_w - 6))
            y = max(avail.top() + 6, min(y, avail.bottom() - popup_h - 6))

        if self.pos() != QPoint(x, y):
            self.move(x, y)
        if not self.isVisible():
            self.show()
        self.raise_above_owner()

    def raise_above_owner(self) -> None:
        if self._owner_window is not None:
            ensure_overlay_zorder(int(self.winId()), int(self._owner_window.winId()))


class VectorIconButton(QPushButton):
    """Crisp flat vector icon button avoiding Windows color-emoji mismatches."""

    def __init__(self, icon_kind: str, parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self._icon_kind = icon_kind
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def icon_kind(self) -> str:
        return self._icon_kind

    def set_icon_kind(self, icon_kind: str) -> None:
        if self._icon_kind != icon_kind:
            self._icon_kind = icon_kind
            self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        is_active = bool(self.isChecked() or self.property("activeState"))
        color = QColor("#FFFFFF") if (self.objectName() == "playBtn" or is_active) else (
            QColor(TEXT_PRIMARY) if self.isEnabled() else QColor(TEXT_MUTED)
        )
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        kind = self._icon_kind

        if kind == "play":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawPolygon(QPolygonF([QPointF(cx - 4.5, cy - 6.5), QPointF(cx + 6.5, cy), QPointF(cx - 4.5, cy + 6.5)]))
        elif kind == "pause":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(cx - 5.5, cy - 6.5, 3.8, 13.0), 1.0, 1.0)
            p.drawRoundedRect(QRectF(cx + 1.7, cy - 6.5, 3.8, 13.0), 1.0, 1.0)
        elif kind == "prev":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(cx - 6.0, cy - 5.5, 2.2, 11.0), 0.7, 0.7)
            p.drawPolygon(QPolygonF([QPointF(cx + 5.8, cy - 5.5), QPointF(cx - 2.6, cy), QPointF(cx + 5.8, cy + 5.5)]))
        elif kind == "next":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawPolygon(QPolygonF([QPointF(cx - 5.8, cy - 5.5), QPointF(cx + 2.6, cy), QPointF(cx - 5.8, cy + 5.5)]))
            p.drawRoundedRect(QRectF(cx + 3.8, cy - 5.5, 2.2, 11.0), 0.7, 0.7)
        elif kind == "frame_step":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawPolygon(QPolygonF([QPointF(cx - 6.0, cy - 5.0), QPointF(cx + 1.2, cy), QPointF(cx - 6.0, cy + 5.0)]))
            p.drawRoundedRect(QRectF(cx + 3.0, cy - 5.0, 2.2, 10.0), 0.7, 0.7)
            p.drawRect(QRectF(cx - 1.0, cy - 5.0, 1.2, 10.0))
        elif kind in ("volume", "mute"):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawPolygon(
                QPolygonF(
                    [
                        QPointF(cx - 6.5, cy - 2.5),
                        QPointF(cx - 3.2, cy - 2.5),
                        QPointF(cx + 0.8, cy - 6.0),
                        QPointF(cx + 0.8, cy + 6.0),
                        QPointF(cx - 3.2, cy + 2.5),
                        QPointF(cx - 6.5, cy + 2.5),
                    ]
                )
            )
            pen = QPen(color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            if kind == "volume":
                p.drawArc(QRectF(cx - 1.0, cy - 3.5, 5.2, 7.0), -60 * 16, 120 * 16)
                p.drawArc(QRectF(cx - 1.5, cy - 6.0, 8.8, 12.0), -58 * 16, 116 * 16)
            else:
                xpen = QPen(QColor("#FF8A8D"), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                p.setPen(xpen)
                p.drawLine(QPointF(cx + 3.0, cy - 3.0), QPointF(cx + 7.2, cy + 3.0))
                p.drawLine(QPointF(cx + 7.2, cy - 3.0), QPointF(cx + 3.0, cy + 3.0))
        elif kind == "moon":
            from PySide6.QtGui import QPainterPath  # noqa: PLC0415

            outer_path = QPainterPath()
            outer_path.addEllipse(QPointF(cx - 0.5, cy), 6.2, 6.2)
            inner_path = QPainterPath()
            inner_path.addEllipse(QPointF(cx + 2.6, cy - 2.0), 5.2, 5.2)
            crescent = outer_path.subtracted(inner_path)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawPath(crescent)
        elif kind == "aspect_fit":
            # Outer rounded monitor frame with a smaller centered video box showing fit margins
            pen = QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(cx - 8.2, cy - 5.5, 16.4, 11.0), 1.8, 1.8)
            fill = QColor(color)
            fill.setAlpha(60)
            p.setPen(QPen(color, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(cx - 4.4, cy - 2.9, 8.8, 5.8), 0.8, 0.8)
        elif kind == "aspect_stretch":
            # Monitor frame with bold outward double-arrows pressing toward the left/right edges
            pen = QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(cx - 8.2, cy - 5.5, 16.4, 11.0), 1.8, 1.8)
            arrow_pen = QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(arrow_pen)
            p.drawLine(QPointF(cx - 5.4, cy), QPointF(cx + 5.4, cy))
            p.drawPolyline(QPolygonF([QPointF(cx - 3.0, cy - 2.5), QPointF(cx - 5.6, cy), QPointF(cx - 3.0, cy + 2.5)]))
            p.drawPolyline(QPolygonF([QPointF(cx + 3.0, cy - 2.5), QPointF(cx + 5.6, cy), QPointF(cx + 3.0, cy + 2.5)]))
        elif kind == "aspect_crop":
            # Interlocking crop-corner L-brackets with extending corner tails
            pen = QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(QPolygonF([QPointF(cx - 4.2, cy - 7.0), QPointF(cx - 4.2, cy + 4.2), QPointF(cx + 7.0, cy + 4.2)]))
            p.drawPolyline(QPolygonF([QPointF(cx - 7.0, cy - 4.2), QPointF(cx + 4.2, cy - 4.2), QPointF(cx + 4.2, cy + 7.0)]))
        elif kind == "aspect_100":
            # Crisp bold "100%" badge glyph styled to match the control bar height
            from PySide6.QtGui import QFont  # noqa: PLC0415

            font = QFont("Segoe UI", 8)
            font.setBold(True)
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRectF(0.0, 0.0, float(self.width()), float(self.height())), Qt.AlignmentFlag.AlignCenter, "100%")
        elif kind == "aspect_text":
            # Compact fixed manual ratio label (e.g. "16:9", "4:3")
            from PySide6.QtGui import QFont  # noqa: PLC0415

            ratio_text = str(self.property("aspectLabel") or "")
            font = QFont("Segoe UI", 8)
            font.setBold(True)
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRectF(0.0, 0.0, float(self.width()), float(self.height())), Qt.AlignmentFlag.AlignCenter, ratio_text)
        elif kind == "aspect_ratio":
            pen = QPen(color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            # Horizontal frame distinct from the four-corner fullscreen brackets
            p.drawRoundedRect(QRectF(cx - 7.5, cy - 5.2, 15.0, 10.4), 1.8, 1.8)
            # Inner ratio side bars / scaling ticks
            bar_pen = QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(bar_pen)
            p.drawLine(QPointF(cx - 4.4, cy - 2.2), QPointF(cx - 4.4, cy + 2.2))
            p.drawLine(QPointF(cx + 4.4, cy - 2.2), QPointF(cx + 4.4, cy + 2.2))
            p.drawLine(QPointF(cx - 2.3, cy), QPointF(cx + 2.3, cy))
        elif kind == "fullscreen":
            pen = QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            d = 5.6
            arm = 3.6
            p.drawPolyline(QPolygonF([QPointF(cx - d, cy - d + arm), QPointF(cx - d, cy - d), QPointF(cx - d + arm, cy - d)]))
            p.drawPolyline(QPolygonF([QPointF(cx + d - arm, cy - d), QPointF(cx + d, cy - d), QPointF(cx + d, cy - d + arm)]))
            p.drawPolyline(QPolygonF([QPointF(cx - d, cy + d - arm), QPointF(cx - d, cy + d), QPointF(cx - d + arm, cy + d)]))
            p.drawPolyline(QPolygonF([QPointF(cx + d - arm, cy + d), QPointF(cx + d, cy + d), QPointF(cx + d, cy + d - arm)]))
        elif kind == "exit_fullscreen":
            pen = QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            d = 2.6
            arm = 3.4
            p.drawPolyline(QPolygonF([QPointF(cx - d - arm, cy - d), QPointF(cx - d, cy - d), QPointF(cx - d, cy - d - arm)]))
            p.drawPolyline(QPolygonF([QPointF(cx + d, cy - d - arm), QPointF(cx + d, cy - d), QPointF(cx + d + arm, cy - d)]))
            p.drawPolyline(QPolygonF([QPointF(cx - d - arm, cy + d), QPointF(cx - d, cy + d), QPointF(cx - d, cy + d + arm)]))
            p.drawPolyline(QPolygonF([QPointF(cx + d, cy + d + arm), QPointF(cx + d, cy + d), QPointF(cx + d + arm, cy + d)]))
        p.end()


class SeekSlider(QSlider):
    """Click-to-seek timeline slider with A-B markers and async hover thumbnail previews."""

    wheel_volume_step = Signal(int)  # +1 up, -1 down

    def __init__(
        self,
        parent: QWidget | None = None,
        owner_window: QWidget | None = None,
        thumbs_dir: Path | None = None,
    ) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setMouseTracking(True)
        self.setFixedHeight(20)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._duration = 0.0
        self._video_path: str | None = None
        self._video_key: str = ""
        self._ab_a: float | None = None
        self._ab_b: float | None = None
        self._intro_start_ms: int | None = None
        self._intro_end_ms: int | None = None
        self._chapters: list[dict] = []
        self._bookmarks: list[BookmarkRecord] = []
        self._hovered = False
        self._active_bucket: int | None = None
        self._hover_x: float | None = None
        self._shutting_down = False

        self._owner_window = owner_window
        self.thumb_provider = TimelineThumbProvider(thumbs_dir=thumbs_dir, parent=self)
        self.thumb_provider.thumbnail_ready.connect(self._on_thumbnail_ready)
        self.preview_popup = ThumbnailPreviewPopup(owner_window=owner_window)

    def set_owner_window(self, owner_window: QWidget) -> None:
        self._owner_window = owner_window
        self.preview_popup.set_owner_window(owner_window)

    def set_thumbs_dir(self, thumbs_dir: Path) -> None:
        self.thumb_provider.set_thumbs_dir(thumbs_dir)

    def set_media_source(self, video_path: str | None, duration: float = 0.0) -> None:
        """Bind the currently playing video file so hover previews resolve/cache thumbnails."""
        resolved = str(Path(video_path).resolve()) if video_path and os.path.isfile(video_path) else None
        if resolved != self._video_path:
            self._video_path = resolved
            self._video_key = compute_video_cache_key(resolved) if resolved else ""
            self._active_bucket = None
            self.thumb_provider.cancel_pending()
            self.hide_preview()
        self.set_duration(duration)

    def set_duration(self, duration: float) -> None:
        self._duration = max(0.0, float(duration))
        if self._duration <= 0.0:
            self.hide_preview()
        self.update()

    def set_ab_markers(self, a_sec: float | None, b_sec: float | None) -> None:
        self._ab_a = a_sec
        self._ab_b = b_sec
        self.update()

    def set_intro_window(self, start_ms: int | None, end_ms: int | None) -> None:
        if (
            start_ms is not None
            and end_ms is not None
            and int(end_ms) > int(start_ms)
        ):
            self._intro_start_ms = max(0, int(start_ms))
            self._intro_end_ms = int(end_ms)
        else:
            self._intro_start_ms = None
            self._intro_end_ms = None
        self.update()

    @property
    def intro_window(self) -> tuple[int | None, int | None]:
        return (self._intro_start_ms, self._intro_end_ms)

    def compute_intro_rect(self) -> QRectF | None:
        """Compute the painted highlight QRectF for the active intro window, or None."""
        if (
            self._duration <= 0.0
            or self._intro_start_ms is None
            or self._intro_end_ms is None
            or self._intro_end_ms <= self._intro_start_ms
        ):
            return None
        sx = self._time_to_x(self._intro_start_ms / 1000.0)
        ex = self._time_to_x(self._intro_end_ms / 1000.0)
        if sx is None or ex is None:
            return None
        cy = self.height() / 2.0
        track_h = 5.0 if self._hovered or self.isSliderDown() else 4.0
        left_x = min(sx, ex)
        span_w = max(3.0, abs(ex - sx))
        return QRectF(left_x, cy - track_h / 2.0, span_w, track_h)

    def set_chapters(self, chapters: list[dict]) -> None:
        self._chapters = [dict(ch) for ch in (chapters or [])]
        self.update()

    @property
    def chapters(self) -> list[dict]:
        return [dict(ch) for ch in self._chapters]

    def set_bookmarks(self, bookmarks: list[BookmarkRecord]) -> None:
        self._bookmarks = list(bookmarks or [])
        self.update()

    @property
    def bookmarks(self) -> list[BookmarkRecord]:
        return list(self._bookmarks)

    def chapter_at_time(self, seconds: float) -> dict | None:
        if not self._chapters:
            return None
        match: dict | None = None
        for ch in self._chapters:
            if float(ch.get("time", 0.0)) <= seconds + 0.05:
                match = ch
            else:
                break
        return match

    def bookmark_near_x(self, local_x: float, tolerance_px: float = 8.0) -> BookmarkRecord | None:
        if not self._bookmarks or self._duration <= 0.0:
            return None
        best: BookmarkRecord | None = None
        best_dist = tolerance_px + 1.0
        for bm in self._bookmarks:
            bx = self._time_to_x(bm.position_ms / 1000.0)
            if bx is None:
                continue
            dist = abs(bx - local_x)
            if dist <= tolerance_px and dist < best_dist:
                best = bm
                best_dist = dist
        return best

    def hide_preview(self) -> None:
        self._active_bucket = None
        self._hover_x = None
        self.thumb_provider.cancel_pending()
        if self.preview_popup.isVisible():
            self.preview_popup.hide()

    def _x_to_value(self, x: float) -> int:
        pad = 7.0
        usable = max(1.0, self.width() - pad * 2)
        ratio = max(0.0, min(1.0, (x - pad) / usable))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def _value_to_x(self, value: float) -> float:
        pad = 7.0
        usable = max(1.0, self.width() - pad * 2)
        span = max(1.0, float(self.maximum() - self.minimum()))
        ratio = max(0.0, min(1.0, (value - self.minimum()) / span))
        return pad + ratio * usable

    def _time_to_x(self, seconds: float) -> float | None:
        if self._duration <= 0:
            return None
        pad = 7.0
        usable = max(1.0, self.width() - pad * 2)
        ratio = max(0.0, min(1.0, seconds / self._duration))
        return pad + ratio * usable

    def _update_hover_preview(self, local_x: float) -> None:
        if self._shutting_down or self._duration <= 0.0 or not self.isVisible():
            self.hide_preview()
            return
        pad = 7.0
        clamped_x = max(pad, min(self.width() - pad, float(local_x)))
        ratio = (self._x_to_value(clamped_x) - self.minimum()) / max(1, self.maximum() - self.minimum())
        hover_sec = max(0.0, min(self._duration, ratio * self._duration))
        self._hover_x = clamped_x

        self.preview_popup.set_timestamp(format_time(hover_sec))

        meta_parts: list[str] = []
        chapter = self.chapter_at_time(hover_sec)
        if chapter is not None:
            ch_title = str(chapter.get("title") or "").strip()
            if ch_title:
                meta_parts.append(ch_title)
        near_bm = self.bookmark_near_x(clamped_x)
        if near_bm is not None:
            bm_label = near_bm.label.strip() or format_time(near_bm.position_ms / 1000.0)
            meta_parts.append(f"★ {bm_label}")
        meta_text = " · ".join(meta_parts)
        self.preview_popup.set_meta_text(meta_text)
        tip = f"{format_time(hover_sec)} — {meta_text}" if meta_text else format_time(hover_sec)
        self.setToolTip(tip)

        if self._video_path and self._video_key:
            bucket = scrub_bucket_second(hover_sec, self._duration)
            bucket_changed = bucket != self._active_bucket
            self._active_bucket = bucket
            pix = self.thumb_provider.request_thumbnail(
                video_path=self._video_path,
                video_key=self._video_key,
                bucket_sec=bucket,
                seek_sec=float(bucket),
            )
            if pix is not None:
                self.preview_popup.set_pixmap(pix)
            elif bucket_changed or not self.preview_popup.isVisible():
                placeholder = "Loading preview…" if self.thumb_provider.ffmpeg_available else "Preview unavailable"
                self.preview_popup.set_pixmap(None, placeholder=placeholder)
        else:
            self._active_bucket = None
            self.preview_popup.set_pixmap(None, placeholder="No preview")

        global_pt = self.mapToGlobal(QPoint(int(round(clamped_x)), 0))
        self.preview_popup.show_at(global_pt.x(), global_pt.y())

    @Slot(str, int, QPixmap)
    def _on_thumbnail_ready(self, video_key: str, bucket_sec: int, pixmap: QPixmap) -> None:
        if self._shutting_down or not self.preview_popup.isVisible():
            return
        if video_key == self._video_key and bucket_sec == self._active_bucket:
            self.preview_popup.set_pixmap(pixmap)
            self.preview_popup.raise_above_owner()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        if not self.isSliderDown():
            self.hide_preview()
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self.hide_preview()
        super().hideEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            x = event.position().x()
            val = self._x_to_value(x)
            self.setSliderDown(True)
            self.setValue(val)
            self.sliderPressed.emit()
            self.sliderMoved.emit(val)
            self._update_hover_preview(x)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        x = event.position().x()
        if self.isSliderDown():
            val = self._x_to_value(x)
            self.setValue(val)
            self.sliderMoved.emit(val)
        if self._duration > 0:
            self._update_hover_preview(x)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            x = event.position().x()
            val = self._x_to_value(x)
            self.setValue(val)
            self.setSliderDown(False)
            self.sliderReleased.emit()
            if not self.rect().contains(event.position().toPoint()):
                self.hide_preview()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]
        delta = event.angleDelta().y()
        if delta != 0:
            self.wheel_volume_step.emit(1 if delta > 0 else -1)
        event.accept()

    def shutdown(self) -> None:
        self._shutting_down = True
        self.hide_preview()
        self.thumb_provider.shutdown()
        self.preview_popup.close()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cy = self.height() / 2.0
        track_h = 5.0 if self._hovered or self.isSliderDown() else 4.0
        pad = 7.0
        track_w = max(1.0, self.width() - pad * 2)
        track_rect = QRectF(pad, cy - track_h / 2.0, track_w, track_h)

        # Base groove
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 58))
        p.drawRoundedRect(track_rect, track_h / 2.0, track_h / 2.0)

        # Subtle hover indicator line along the track
        if self._hover_x is not None and self._duration > 0:
            p.setBrush(QColor(255, 255, 255, 42))
            p.drawRoundedRect(
                QRectF(pad, cy - track_h / 2.0, max(0.0, self._hover_x - pad), track_h),
                track_h / 2.0,
                track_h / 2.0,
            )

        # Played fill
        handle_x = self._value_to_x(self.value())
        if handle_x > pad:
            played_rect = QRectF(pad, cy - track_h / 2.0, handle_x - pad, track_h)
            p.setBrush(QColor(ACCENT_BLUE_LIGHT))
            p.drawRoundedRect(played_rect, track_h / 2.0, track_h / 2.0)

        # Faint accent-tinted range highlight for the video's intro window
        intro_rect = self.compute_intro_rect()
        if intro_rect is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(44, 230, 197, 92))
            p.drawRoundedRect(intro_rect, track_h / 2.0, track_h / 2.0)
            edge_pen = QPen(QColor(95, 240, 213, 185), 1.0)
            p.setPen(edge_pen)
            p.drawLine(int(round(intro_rect.left())), int(cy - 5), int(round(intro_rect.left())), int(cy + 5))
            p.drawLine(int(round(intro_rect.right())), int(cy - 5), int(round(intro_rect.right())), int(cy + 5))

        # Subtle MKV chapter tick marks
        if self._chapters and self._duration > 0.0:
            ch_pen = QPen(QColor(255, 255, 255, 130), 1.0)
            p.setPen(ch_pen)
            for ch in self._chapters:
                t_sec = float(ch.get("time", 0.0))
                if t_sec <= 0.1 or t_sec >= self._duration - 0.1:
                    continue
                cx_tick = self._time_to_x(t_sec)
                if cx_tick is not None:
                    p.drawLine(int(round(cx_tick)), int(cy - 5), int(round(cx_tick)), int(cy + 5))

        # Per-video scene bookmark pins (teal/cyan diamond dots)
        if self._bookmarks and self._duration > 0.0:
            bm_color = QColor("#2CE6C5")
            bm_outline = QColor("#0E2A26")
            p.setPen(QPen(bm_outline, 1.0))
            p.setBrush(bm_color)
            for bm in self._bookmarks:
                bx = self._time_to_x(bm.position_ms / 1000.0)
                if bx is None:
                    continue
                pin = QPolygonF([
                    QPointF(bx, cy - 8.5),
                    QPointF(bx + 3.2, cy - 5.2),
                    QPointF(bx, cy - 1.9),
                    QPointF(bx - 3.2, cy - 5.2),
                ])
                p.drawPolygon(pin)

        # A-B repeat range highlight & marker pins
        ax = self._time_to_x(self._ab_a) if self._ab_a is not None else None
        bx = self._time_to_x(self._ab_b) if self._ab_b is not None else None
        if ax is not None and bx is not None:
            left_x = min(ax, bx)
            span_w = max(2.0, abs(bx - ax))
            ab_rect = QRectF(left_x, cy - track_h / 2.0, span_w, track_h)
            p.setBrush(QColor(245, 166, 35, 190))
            p.drawRoundedRect(ab_rect, track_h / 2.0, track_h / 2.0)

        pin_pen = QPen(QColor(WARNING_AMBER), 2.0)
        p.setPen(pin_pen)
        if ax is not None:
            p.drawLine(int(round(ax)), int(cy - 8), int(round(ax)), int(cy + 8))
        if bx is not None:
            p.drawLine(int(round(bx)), int(cy - 8), int(round(bx)), int(cy + 8))

        # Handle thumb
        radius = 7.0 if (self._hovered or self.isSliderDown()) else 6.0
        p.setPen(QPen(QColor(ACCENT_BLUE if not self._hovered else "#FFFFFF"), 2.0))
        p.setBrush(QColor("#FFFFFF" if not self._hovered else ACCENT_BLUE_LIGHT))
        p.drawEllipse(QRectF(handle_x - radius, cy - radius, radius * 2, radius * 2))
        p.end()


class VolumeSlider(QSlider):
    """Click-to-set 0–200% volume slider with 100% tick and amber boost region."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(0, 200)
        self.setValue(100)
        self.setFixedWidth(92)
        self.setFixedHeight(20)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hovered = False

    def _x_to_value(self, x: float) -> int:
        pad = 6.0
        usable = max(1.0, self.width() - pad * 2)
        ratio = max(0.0, min(1.0, (x - pad) / usable))
        return int(round(ratio * 200))

    def _value_to_x(self, value: float) -> float:
        pad = 6.0
        usable = max(1.0, self.width() - pad * 2)
        ratio = max(0.0, min(1.0, value / 200.0))
        return pad + ratio * usable

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.setValue(self._x_to_value(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self.isSliderDown():
            self.setValue(self._x_to_value(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setValue(self._x_to_value(event.position().x()))
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]
        delta = event.angleDelta().y()
        if delta != 0:
            step = 5 if delta > 0 else -5
            self.setValue(max(0, min(200, self.value() + step)))
        event.accept()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cy = self.height() / 2.0
        pad = 6.0
        track_h = 4.0
        track_w = max(1.0, self.width() - pad * 2)
        p.setPen(Qt.PenStyle.NoPen)

        # Base track
        p.setBrush(QColor(255, 255, 255, 58))
        p.drawRoundedRect(QRectF(pad, cy - track_h / 2.0, track_w, track_h), 2.0, 2.0)

        # 0–100% fill (accent blue)
        x_100 = self._value_to_x(100)
        val_x = self._value_to_x(self.value())
        if val_x > pad:
            blue_end = min(val_x, x_100)
            p.setBrush(QColor(ACCENT_BLUE_LIGHT))
            p.drawRoundedRect(QRectF(pad, cy - track_h / 2.0, blue_end - pad, track_h), 2.0, 2.0)

        # 100–200% boost fill (Amber)
        if val_x > x_100:
            p.setBrush(QColor(WARNING_AMBER))
            p.drawRoundedRect(QRectF(x_100, cy - track_h / 2.0, val_x - x_100, track_h), 2.0, 2.0)

        # Subtle 100% detent tick
        p.setPen(QPen(QColor(255, 255, 255, 130), 1.0))
        p.drawLine(int(round(x_100)), int(cy - 6), int(round(x_100)), int(cy + 6))

        # Thumb
        r = 6.0 if (self._hovered or self.isSliderDown()) else 5.0
        accent = WARNING_AMBER if self.value() > 100 else ACCENT_BLUE
        p.setPen(QPen(QColor(accent), 1.8))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(val_x - r, cy - r, r * 2, r * 2))
        p.end()
