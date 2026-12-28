"""Embedded libmpv video surface and thread-safe Qt controller."""

from __future__ import annotations

import logging
import math
import sys
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPalette, QWheelEvent
from PySide6.QtWidgets import QWidget

from src.config import register_bin_directory
from src.player.adjustments import (
    EQ_FILTER_LABEL,
    NORM_FILTER_ENTRY,
    NORM_FILTER_LABEL,
    AudioEqualizer,
    VideoAdjustments,
)
from src.player.subtitles import (
    SubtitleStyle,
    discover_matching_subtitles,
    guess_subtitle_lang,
)
from src.win32_utils import disable_child_hwnd_input

# Register ./bin BEFORE importing python-mpv so libmpv-2.dll resolves cleanly.
register_bin_directory()

log = logging.getLogger(__name__)

# Winning embedded libmpv Windows rendering options from 1080p A/B resize benchmark:
# - vo=gpu + d3d11-flip=yes + d3d11-sync-interval=1 (default) + hwdec=auto-safe (d3d11va):
#   avg=2.24ms / max=3.79ms / drops=0 (d3d11-flip=no was 2.3x slower; dxinterop 13x slower;
#   angle crashed with 0xC0000005; gpu-next tied at avg=2.30ms).
# - keepaspect-window="no": prevents libmpv from fighting the host PiP window's WM_SIZING aspect lock.
EMBEDDED_MPV_OPTIONS: dict[str, Any] = {
    "vo": "gpu",
    "keepaspect_window": "no",
}

# Video geometry presets
# MX Player-style cycling view modes: (label, keepaspect, panscan, video_unscaled)
VIEW_MODES: list[tuple[str, bool, float, bool]] = [
    ("Fit to Screen", True, 0.0, False),
    ("Stretch", False, 0.0, False),
    ("Crop", True, 1.0, False),
    ("100%", True, 0.0, True),
]

ASPECT_RATIOS: list[tuple[str, str]] = [
    ("Auto", "no"),
    ("16:9", "16:9"),
    ("4:3", "4:3"),
    ("21:9", "21:9"),
    ("16:10", "16:10"),
    ("2.35:1", "2.35:1"),
    ("1:1", "1:1"),
]

CROP_RATIOS: list[tuple[str, float | None]] = [
    ("Default", None),
    ("16:9", 16.0 / 9.0),
    ("4:3", 4.0 / 3.0),
    ("21:9", 21.0 / 9.0),
    ("16:10", 16.0 / 10.0),
    ("2.35:1", 2.35),
    ("1:1", 1.0),
]

ZOOM_LEVELS: list[float] = [1.0, 1.1, 1.25, 1.5, 2.0]

# Playback speed range & presets
SPEED_MIN = 0.25
SPEED_MAX = 4.0
SPEED_STEP = 0.25
SPEED_PRESETS: list[float] = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 3.5, 4.0]

# Loop modes
LOOP_OFF = "off"
LOOP_SINGLE = "single"
LOOP_FOLDER = "folder"
LOOP_MODES: list[str] = [LOOP_OFF, LOOP_SINGLE, LOOP_FOLDER]
LOOP_LABELS: dict[str, str] = {
    LOOP_OFF: "Off",
    LOOP_SINGLE: "Single",
    LOOP_FOLDER: "Folder",
}

# Audio/subtitle sync delay bounds (milliseconds)
DELAY_STEP_MS = 50
DELAY_MIN_MS = -30000
DELAY_MAX_MS = 30000


def format_time(seconds: float | None) -> str:
    """Format seconds as H:MM:SS or MM:SS."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "00:00"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_remaining_time(
    position: float | None,
    duration: float | None,
) -> str:
    """Format remaining unscaled media time as '-MM:SS' or '-H:MM:SS'.

    Returns '' when duration is unknown, non-finite, or <= 0.
    Clamps to '-00:00' when position is at or past duration.
    """
    if duration is None or not math.isfinite(duration) or duration <= 0.0:
        return ""
    pos = (
        0.0
        if (position is None or not math.isfinite(position) or position < 0.0)
        else float(position)
    )
    remaining = max(0.0, float(duration) - pos)
    return f"-{format_time(remaining)}"


def format_delay_ms(delay_ms: int) -> str:
    """Format integer millisecond delay with explicit sign when non-zero."""
    if delay_ms > 0:
        return f"+{delay_ms} ms"
    if delay_ms < 0:
        return f"{delay_ms} ms"
    return "0 ms"


def format_speed(speed: float) -> str:
    """Format playback speed concisely (e.g. '1.0x', '1.25x', '0.5x')."""
    if abs(speed - round(speed, 1)) < 0.001:
        return f"{speed:.1f}x"
    return f"{speed:.2f}x"


def compute_crop_geometry(w: int, h: int, par: float, target_ratio: float | None) -> str:
    """Compute a centered, even-aligned mpv video-crop string ('WxH+X+Y').

    Returns '' when target_ratio is None, dimensions are invalid, or the source
    display aspect ratio already matches target_ratio.
    """
    if target_ratio is None or target_ratio <= 0 or w <= 2 or h <= 2:
        return ""
    eff_par = par if (par and par > 0) else 1.0
    display_ratio = (w * eff_par) / h
    if abs(display_ratio - target_ratio) / target_ratio < 0.005:
        return ""

    if display_ratio > target_ratio:
        crop_h = h & ~1
        crop_w = int(round((crop_h * target_ratio) / eff_par)) & ~1
    else:
        crop_w = w & ~1
        crop_h = int(round((crop_w * eff_par) / target_ratio)) & ~1

    crop_w = max(2, min(w & ~1, crop_w))
    crop_h = max(2, min(h & ~1, crop_h))
    crop_x = max(0, (w - crop_w) // 2)
    crop_y = max(0, (h - crop_h) // 2)
    return f"{crop_w}x{crop_h}+{crop_x}+{crop_y}"


def format_track_label(track: dict[str, Any]) -> str:
    """Build a readable label for an audio or subtitle track entry."""
    tid = track.get("id", "?")
    title = str(track.get("title") or "").strip()
    lang = str(track.get("lang") or "").strip()
    codec = str(track.get("codec") or "").upper().strip()
    channels = track.get("demux-channel-count") or track.get("audio-channels")
    external = bool(track.get("external"))

    name_parts: list[str] = []
    if title:
        name_parts.append(title)
    if lang and lang.casefold() not in title.casefold():
        name_parts.append(lang.upper() if len(lang) <= 3 else lang)

    label = f"Track {tid}"
    if name_parts:
        label = f"{label}: {' · '.join(name_parts)}"

    meta: list[str] = []
    if track.get("type") == "audio" and channels:
        ch_int = int(channels) if isinstance(channels, (int, float)) else 0
        if ch_int == 1:
            meta.append("Mono")
        elif ch_int == 2:
            meta.append("Stereo")
        elif ch_int == 6:
            meta.append("5.1")
        elif ch_int == 8:
            meta.append("7.1")
        elif ch_int > 0:
            meta.append(f"{ch_int}ch")
    if codec:
        meta.append(codec)
    if external:
        meta.append("EXT")
    if meta:
        label = f"{label} ({', '.join(meta)})"
    return label


def _normalize_track_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None or value == "no" or value == "auto":
        return None
    try:
        tid = int(value)
        return tid if tid > 0 else None
    except (TypeError, ValueError):
        return None


def _normalize_ab_point(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or value == "no":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ISO 639-1 / 639-2 language equivalence groups for matching track languages across files
_LANG_ALIAS_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"en", "eng", "english"}),
    frozenset({"ja", "jpn", "jp", "japanese"}),
    frozenset({"es", "spa", "spanish"}),
    frozenset({"fr", "fra", "fre", "french"}),
    frozenset({"de", "deu", "ger", "german"}),
    frozenset({"it", "ita", "italian"}),
    frozenset({"pt", "por", "portuguese"}),
    frozenset({"ru", "rus", "russian"}),
    frozenset({"zh", "zho", "chi", "chinese"}),
    frozenset({"ko", "kor", "korean"}),
    frozenset({"ar", "ara", "arabic"}),
    frozenset({"hi", "hin", "hindi"}),
    frozenset({"nl", "nld", "dut", "dutch"}),
    frozenset({"pl", "pol", "polish"}),
    frozenset({"tr", "tur", "turkish"}),
    frozenset({"sv", "swe", "swedish"}),
    frozenset({"no", "nor", "nob", "nno", "norwegian"}),
    frozenset({"da", "dan", "danish"}),
    frozenset({"fi", "fin", "finnish"}),
    frozenset({"uk", "ukr", "ukrainian"}),
    frozenset({"cs", "ces", "cze", "czech"}),
    frozenset({"el", "ell", "gre", "greek"}),
    frozenset({"he", "heb", "hebrew"}),
    frozenset({"th", "tha", "thai"}),
    frozenset({"vi", "vie", "vietnamese"}),
    frozenset({"id", "ind", "indonesian"}),
    frozenset({"ro", "ron", "rum", "romanian"}),
    frozenset({"hu", "hun", "hungarian"}),
)
_LANG_TO_GROUP: dict[str, frozenset[str]] = {
    code: grp for grp in _LANG_ALIAS_GROUPS for code in grp
}


def find_matching_track_id(
    tracks: list[dict[str, Any]], preferred_lang: str | None
) -> int | None:
    """Return the first track id whose language matches preferred_lang (with ISO aliases)."""
    if not preferred_lang:
        return None
    target = str(preferred_lang).strip().lower()
    if not target or target == "off":
        return None
    # Pass 1: exact normalized match on track['lang']
    for track in tracks:
        tid = track.get("id")
        if tid is None:
            continue
        t_lang = str(track.get("lang") or "").strip().lower()
        if t_lang and t_lang == target:
            return int(tid)
    # Pass 2: ISO 639-1/2 alias equivalence match
    target_group = _LANG_TO_GROUP.get(target)
    if target_group:
        for track in tracks:
            tid = track.get("id")
            if tid is None:
                continue
            t_lang = str(track.get("lang") or "").strip().lower()
            if t_lang and t_lang in target_group:
                return int(tid)
    return None


def _normalize_chapter_list(raw: Any) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return chapters
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        try:
            t_sec = max(0.0, float(item.get("time") or 0.0))
        except (TypeError, ValueError):
            t_sec = 0.0
        title = str(item.get("title") or "").strip()
        if not title:
            title = f"Chapter {idx + 1}"
        chapters.append({"title": title, "time": t_sec})
    return chapters


def _safe_mpv_get(player: Any, attr: str, default: Any = None) -> Any:
    try:
        val = getattr(player, attr)
        return default if val is None else val
    except Exception:
        return default


# Debounce single left-click so double-click fullscreen never triggers an OSD toggle
SINGLE_CLICK_DEBOUNCE_MS = 220


class MpvSurface(QWidget):
    """Native child HWND surface dedicated to libmpv rendering.

    Mouse clicks, double-clicks, wheel scrolling, and cursor motion are handled
    natively by Qt on the main thread by disabling input on libmpv's embedded
    child HWND so Windows routes pointer events directly here.
    """

    clicked = Signal()
    double_clicked = Signal()
    wheel_scrolled = Signal(int)  # +1 up, -1 down
    mouse_moved = Signal()
    drag_delta = Signal(int, int)  # dx, dy while dragging in Mini-PiP mode

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(240, 135)

        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor("#000000"))
        self.setPalette(palette)
        self.setAutoFillBackground(True)

        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.setInterval(SINGLE_CLICK_DEBOUNCE_MS)
        self._single_click_timer.timeout.connect(self.clicked.emit)

        self._drag_enabled = False
        self._use_system_move = False
        self._resize_border_passthrough = False
        self._dragging = False
        self._drag_press_global: QPoint | None = None
        self._drag_last_global: QPoint | None = None

    def paintEngine(self):  # type: ignore[override]
        # Let libmpv own rendering completely once embedded.
        return None

    def set_drag_enabled(
        self,
        enabled: bool,
        *,
        system_move: bool = False,
        resize_passthrough: bool = False,
    ) -> None:
        self._drag_enabled = bool(enabled)
        self._use_system_move = bool(enabled and system_move)
        self._resize_border_passthrough = bool(enabled and resize_passthrough)
        self._dragging = False
        self._drag_press_global = None
        self._drag_last_global = None
        self.setCursor(
            Qt.CursorShape.OpenHandCursor if self._drag_enabled else Qt.CursorShape.ArrowCursor
        )

    def nativeEvent(self, eventType, message):  # type: ignore[override]
        if (
            self._resize_border_passthrough
            and sys.platform == "win32"
            and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG")
        ):
            try:
                import ctypes
                from ctypes import wintypes

                from src.player.pip_window import (
                    HTCLIENT,
                    HTTRANSPARENT,
                    PIP_RESIZE_BORDER,
                    WM_NCHITTEST,
                    compute_nchittest_code,
                )

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_NCHITTEST:
                    lp = int(msg.lParam)
                    sx = ctypes.c_short(lp & 0xFFFF).value
                    sy = ctypes.c_short((lp >> 16) & 0xFFFF).value
                    user32 = ctypes.windll.user32
                    pt = wintypes.POINT(sx, sy)
                    crect = wintypes.RECT()
                    hwnd = wintypes.HWND(int(self.winId()))
                    if (
                        user32.GetClientRect(hwnd, ctypes.byref(crect))
                        and user32.ScreenToClient(hwnd, ctypes.byref(pt))
                    ):
                        dpr = float(self.devicePixelRatioF() or 1.0)
                        border = max(6, int(round(PIP_RESIZE_BORDER * dpr)))
                        code = compute_nchittest_code(
                            pt.x,
                            pt.y,
                            crect.right - crect.left,
                            crect.bottom - crect.top,
                            border=border,
                        )
                        if code != HTCLIENT:
                            # Pass outer border hits straight up to the parent PipWindow HWND.
                            return True, HTTRANSPARENT
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def cancel_pending_click(self) -> None:
        self._single_click_timer.stop()

    def disable_embedded_input(self) -> tuple[list[int], list[int]]:
        """Disable input on any embedded libmpv child HWND via EnumChildWindows."""
        if not self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            return [], []
        all_children, still_enabled = disable_child_hwnd_input(int(self.winId()))
        if still_enabled:
            log.warning(
                "libmpv child HWND remained enabled after EnableWindow(False): %s",
                still_enabled,
            )
        return all_children, still_enabled

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._single_click_timer.stop()
        self._dragging = False
        self._drag_press_global = None
        self._drag_last_global = None
        super().hideEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            if self.cursor().shape() == Qt.CursorShape.BlankCursor:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            if self._drag_enabled:
                gpos = event.globalPosition().toPoint()
                self._drag_press_global = gpos
                self._drag_last_global = gpos
                self._dragging = False
                event.accept()
                return
            self._single_click_timer.start()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._drag_enabled:
            was_dragging = self._dragging
            self._dragging = False
            self._drag_press_global = None
            self._drag_last_global = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if not was_dragging:
                self._single_click_timer.start()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._single_click_timer.stop()
            self._dragging = False
            self._drag_press_global = None
            self._drag_last_global = None
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]
        delta = event.angleDelta().y()
        if delta != 0:
            self.wheel_scrolled.emit(1 if delta > 0 else -1)
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if (
            self._drag_enabled
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and self._drag_press_global is not None
            and self._drag_last_global is not None
        ):
            cur = event.globalPosition().toPoint()
            if not self._dragging and (cur - self._drag_press_global).manhattanLength() >= 6:
                self._dragging = True
                self._single_click_timer.stop()
                if self._use_system_move:
                    win = self.window()
                    handle = win.windowHandle() if win is not None else None
                    if handle is not None and handle.startSystemMove():
                        self._dragging = False
                        self._drag_press_global = None
                        self._drag_last_global = None
                        self.setCursor(Qt.CursorShape.OpenHandCursor)
                        event.accept()
                        return
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._dragging:
                dx = cur.x() - self._drag_last_global.x()
                dy = cur.y() - self._drag_last_global.y()
                self._drag_last_global = cur
                if dx or dy:
                    self.drag_delta.emit(dx, dy)
                event.accept()
                return
        self.mouse_moved.emit()
        event.accept()


class MpvController(QObject):
    """Thread-safe wrapper around python-mpv emitting Qt signals."""

    time_pos_changed = Signal(float)
    duration_changed = Signal(float)
    pause_changed = Signal(bool)
    volume_changed = Signal(float)
    mute_changed = Signal(bool)
    speed_changed = Signal(float)
    hwdec_enabled_changed = Signal(bool)
    hwdec_current_changed = Signal(str)
    aspect_changed = Signal(str)
    view_mode_changed = Signal(str)
    crop_changed = Signal(str)
    zoom_changed = Signal(float)
    loop_mode_changed = Signal(str)
    ab_loop_changed = Signal(object, object)  # float | None, float | None
    tracks_changed = Signal(list, list)  # audio_tracks, sub_tracks
    audio_delay_changed = Signal(int)  # integer ms
    sub_delay_changed = Signal(int)  # integer ms
    subtitle_loaded = Signal(str)  # external subtitle path
    subtitle_style_changed = Signal(object)  # SubtitleStyle
    video_adjustments_changed = Signal(object)  # VideoAdjustments
    audio_equalizer_changed = Signal(object)  # AudioEqualizer
    audio_normalize_changed = Signal(bool)
    chapters_changed = Signal(list)  # list[{"title": str, "time": float}]
    chapter_index_changed = Signal(int)
    user_audio_lang_changed = Signal(str)  # normalized lang code or ""
    user_sub_lang_changed = Signal(str)  # normalized lang code or "off"
    user_speed_changed = Signal(float)  # non-temporary user speed change
    media_title_changed = Signal(str)
    file_loaded = Signal()
    stopped = Signal()
    vo_configured = Signal()
    eof_reached = Signal()
    error_occurred = Signal(str)
    _crop_reapply_requested = Signal()
    _auto_subs_requested = Signal(str)
    _folder_prefs_apply_requested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._mpv: Any = None
        self._shutting_down = False
        self._hwdec_enabled = True
        self._current_path: str | None = None
        self._last_duration = 0.0
        self._last_time_pos = 0.0
        self._last_paused = True
        self._last_volume = 100.0
        self._last_speed = 1.0
        self._last_mute = False
        self._loading = False

        # Video geometry state
        self._aspect_mode = ASPECT_RATIOS[0][0]
        self._view_mode = VIEW_MODES[0][0]
        self._crop_mode = CROP_RATIOS[0][0]
        self._zoom_factor = 1.0
        self._video_w = 0
        self._video_h = 0
        self._video_par = 1.0

        # Loop / A-B repeat state
        self._loop_mode = LOOP_OFF
        self._ab_a: float | None = None
        self._ab_b: float | None = None

        # Tracks & sync delays
        self._audio_tracks: list[dict[str, Any]] = []
        self._sub_tracks: list[dict[str, Any]] = []
        self._active_aid: int | None = None
        self._active_sid: int | None = None
        self._active_secondary_sid: int | None = None
        self._audio_delay_ms = 0
        self._sub_delay_ms = 0
        self._sub_style = SubtitleStyle()
        self._video_adjustments = VideoAdjustments()
        self._audio_equalizer = AudioEqualizer()
        self._audio_normalize = False
        self._chapters: list[dict[str, Any]] = []
        self._current_chapter = -1
        self._pending_audio_lang: str | None = None
        self._pending_sub_lang: str | None = None
        self._has_folder_sub_pref: bool = False
        self._pending_folder_speed: float | None = None
        self._pending_subs_for_path: str | None = None
        self._pending_external_subs: list[Path] = []
        self._crop_reapply_requested.connect(self._apply_crop_geometry, Qt.ConnectionType.QueuedConnection)
        self._auto_subs_requested.connect(self._apply_pending_external_subs, Qt.ConnectionType.QueuedConnection)
        self._folder_prefs_apply_requested.connect(
            self._apply_pending_folder_track_prefs, Qt.ConnectionType.QueuedConnection
        )

    @property
    def is_initialized(self) -> bool:
        return self._mpv is not None

    @property
    def hwdec_enabled(self) -> bool:
        return self._hwdec_enabled

    @property
    def current_path(self) -> str | None:
        return self._current_path

    @property
    def duration(self) -> float:
        return self._last_duration

    @property
    def time_pos(self) -> float:
        return self._last_time_pos

    @property
    def is_paused(self) -> bool:
        return self._last_paused

    @property
    def volume(self) -> float:
        return self._last_volume

    @property
    def is_muted(self) -> bool:
        return self._last_mute

    @property
    def speed(self) -> float:
        return self._last_speed

    @property
    def video_aspect_ratio(self) -> float:
        from src.player.pip_window import compute_pip_aspect_ratio  # noqa: PLC0415

        return compute_pip_aspect_ratio(self._video_w, self._video_h, self._video_par)

    @property
    def aspect_mode(self) -> str:
        return self._aspect_mode

    @property
    def view_mode(self) -> str:
        return self._view_mode

    @property
    def crop_mode(self) -> str:
        return self._crop_mode

    @property
    def zoom_factor(self) -> float:
        return self._zoom_factor

    @property
    def loop_mode(self) -> str:
        return self._loop_mode

    @property
    def ab_loop(self) -> tuple[float | None, float | None]:
        return self._ab_a, self._ab_b

    @property
    def audio_tracks(self) -> list[dict[str, Any]]:
        return list(self._audio_tracks)

    @property
    def sub_tracks(self) -> list[dict[str, Any]]:
        return list(self._sub_tracks)

    @property
    def active_audio_id(self) -> int | None:
        return self._active_aid

    @property
    def active_sub_id(self) -> int | None:
        return self._active_sid

    @property
    def active_secondary_sub_id(self) -> int | None:
        return self._active_secondary_sid

    @property
    def audio_delay_ms(self) -> int:
        return self._audio_delay_ms

    @property
    def sub_delay_ms(self) -> int:
        return self._sub_delay_ms

    @property
    def subtitle_style(self) -> SubtitleStyle:
        return self._sub_style.normalized()

    @property
    def video_adjustments(self) -> VideoAdjustments:
        return self._video_adjustments.normalized()

    @property
    def audio_equalizer(self) -> AudioEqualizer:
        return self._audio_equalizer.normalized()

    @property
    def audio_normalize(self) -> bool:
        return self._audio_normalize

    @property
    def chapters(self) -> list[dict[str, Any]]:
        return [dict(ch) for ch in self._chapters]

    @property
    def current_chapter(self) -> int:
        return self._current_chapter

    def configure_defaults(
        self,
        hwdec_enabled: bool = True,
        volume: float = 100.0,
        subtitle_style: SubtitleStyle | None = None,
        video_adjustments: VideoAdjustments | None = None,
        audio_equalizer: AudioEqualizer | None = None,
        audio_normalize: bool = False,
    ) -> None:
        """Set initial decoding, volume, subtitle, video picture, EQ, and normalization defaults."""
        self._hwdec_enabled = bool(hwdec_enabled)
        self._last_volume = max(0.0, min(200.0, float(volume)))
        self._audio_normalize = bool(audio_normalize)
        if subtitle_style is not None:
            self._sub_style = subtitle_style.normalized()
        if video_adjustments is not None:
            self._video_adjustments = video_adjustments.normalized()
        if audio_equalizer is not None:
            self._audio_equalizer = audio_equalizer.normalized()
        if self._mpv is not None:
            self.set_hwdec(self._hwdec_enabled, show_osd=False)
            self.set_volume(self._last_volume)
            self.apply_subtitle_style(self._sub_style, show_osd=False)
            self.set_video_adjustments(self._video_adjustments, show_osd=False)
            self.set_audio_equalizer(self._audio_equalizer, show_osd=False)
            self.set_audio_normalize(self._audio_normalize, show_osd=False)

    def initialize(self, wid: int) -> None:
        """Create and bind the libmpv instance to the target HWND."""
        if self._mpv is not None:
            return
        try:
            import mpv  # noqa: PLC0415
        except OSError as exc:
            msg = (
                f"Failed to load libmpv-2.dll from ./bin/. "
                f"Ensure the Windows 64-bit DLL is placed in bin/. Details: {exc}"
            )
            log.error(msg)
            self.error_occurred.emit(msg)
            return

        def _mpv_log(loglevel: str, component: str, message: str) -> None:
            if loglevel in ("error", "fatal"):
                log.error("[mpv/%s] %s", component, message.rstrip())
            elif loglevel == "warn":
                log.warning("[mpv/%s] %s", component, message.rstrip())

        hwdec_mode = "auto-safe" if self._hwdec_enabled else "no"
        player = mpv.MPV(
            wid=str(int(wid)),
            hwdec=hwdec_mode,
            keep_open="yes",
            osc=False,
            osd_level=1,
            osd_font="Segoe UI",
            osd_font_size=26,
            osd_bar=False,
            input_default_bindings=False,
            input_vo_keyboard=False,
            input_cursor=False,
            cursor_autohide="no",
            volume=self._last_volume,
            volume_max=200,
            audio_pitch_correction=True,
            sub_auto="no",
            secondary_sub_pos=0.0,
            log_handler=_mpv_log,
            loglevel="warn",
            **EMBEDDED_MPV_OPTIONS,
        )
        self._mpv = player
        self.apply_subtitle_style(self._sub_style, show_osd=False)
        self.set_video_adjustments(self._video_adjustments, show_osd=False)
        self.set_audio_equalizer(self._audio_equalizer, show_osd=False)
        self.set_audio_normalize(self._audio_normalize, show_osd=False)
        self._setup_observers()
        log.info("libmpv initialized with wid=%s hwdec=%s vol=%.0f", wid, hwdec_mode, self._last_volume)

    def _setup_observers(self) -> None:
        p = self._mpv
        if p is None:
            return

        @p.property_observer("time-pos")
        def _on_time_pos(_name: str, value: float | None) -> None:
            if self._shutting_down or value is None:
                return
            self._last_time_pos = float(value)
            self.time_pos_changed.emit(self._last_time_pos)

        @p.property_observer("duration")
        def _on_duration(_name: str, value: float | None) -> None:
            if self._shutting_down or value is None:
                return
            self._last_duration = float(value)
            self.duration_changed.emit(self._last_duration)

        @p.property_observer("pause")
        def _on_pause(_name: str, value: bool | None) -> None:
            if self._shutting_down or value is None:
                return
            self._last_paused = bool(value)
            self.pause_changed.emit(self._last_paused)

        @p.property_observer("volume")
        def _on_volume(_name: str, value: float | None) -> None:
            if self._shutting_down or value is None:
                return
            self._last_volume = float(value)
            self.volume_changed.emit(self._last_volume)

        @p.property_observer("mute")
        def _on_mute(_name: str, value: bool | None) -> None:
            if self._shutting_down or value is None:
                return
            self._last_mute = bool(value)
            self.mute_changed.emit(self._last_mute)

        @p.property_observer("speed")
        def _on_speed(_name: str, value: float | None) -> None:
            if self._shutting_down or value is None:
                return
            self._last_speed = float(value)
            self.speed_changed.emit(self._last_speed)

        @p.property_observer("hwdec-current")
        def _on_hwdec(_name: str, value: str | None) -> None:
            if self._shutting_down:
                return
            self.hwdec_current_changed.emit(str(value or "no"))

        @p.property_observer("media-title")
        def _on_title(_name: str, value: str | None) -> None:
            if self._shutting_down or value is None:
                return
            self.media_title_changed.emit(str(value))

        @p.property_observer("track-list")
        def _on_track_list(_name: str, value: list[dict[str, Any]] | None) -> None:
            if self._shutting_down:
                return
            raw = value or []
            audio: list[dict[str, Any]] = []
            subs: list[dict[str, Any]] = []
            for track in raw:
                if not isinstance(track, dict):
                    continue
                t_type = track.get("type")
                if t_type == "audio":
                    audio.append(dict(track))
                elif t_type == "sub":
                    subs.append(dict(track))
            self._audio_tracks = audio
            self._sub_tracks = subs
            self.tracks_changed.emit(audio, subs)
            if not self._loading and (self._pending_audio_lang or self._pending_sub_lang):
                self._folder_prefs_apply_requested.emit()

        @p.property_observer("aid")
        def _on_aid(_name: str, value: Any) -> None:
            if self._shutting_down:
                return
            self._active_aid = _normalize_track_id(value)
            self.tracks_changed.emit(list(self._audio_tracks), list(self._sub_tracks))

        @p.property_observer("sid")
        def _on_sid(_name: str, value: Any) -> None:
            if self._shutting_down:
                return
            self._active_sid = _normalize_track_id(value)
            self.tracks_changed.emit(list(self._audio_tracks), list(self._sub_tracks))

        @p.property_observer("secondary-sid")
        def _on_secondary_sid(_name: str, value: Any) -> None:
            if self._shutting_down:
                return
            self._active_secondary_sid = _normalize_track_id(value)
            self.tracks_changed.emit(list(self._audio_tracks), list(self._sub_tracks))

        @p.property_observer("chapter-list")
        def _on_chapter_list(_name: str, value: list[dict[str, Any]] | None) -> None:
            if self._shutting_down:
                return
            self._chapters = _normalize_chapter_list(value)
            self.chapters_changed.emit([dict(ch) for ch in self._chapters])

        @p.property_observer("chapter")
        def _on_chapter(_name: str, value: Any) -> None:
            if self._shutting_down:
                return
            if value is None or isinstance(value, bool):
                idx = -1
            else:
                try:
                    idx = int(value)
                except (TypeError, ValueError):
                    idx = -1
            self._current_chapter = idx
            self.chapter_index_changed.emit(idx)

        @p.property_observer("video-params")
        def _on_video_params(_name: str, value: dict[str, Any] | None) -> None:
            if self._shutting_down or not isinstance(value, dict):
                return
            w = int(value.get("w") or 0)
            h = int(value.get("h") or 0)
            par = float(value.get("par") or 1.0)
            dims_changed = w != self._video_w or h != self._video_h or abs(par - self._video_par) > 0.001
            self._video_w = w
            self._video_h = h
            self._video_par = par
            if dims_changed and self._crop_mode != CROP_RATIOS[0][0]:
                self._crop_reapply_requested.emit()

        @p.property_observer("eof-reached")
        def _on_eof(_name: str, value: bool | None) -> None:
            if self._shutting_down or not value:
                return
            if self._loading or self._current_path is None:
                return
            if self._loop_mode == LOOP_SINGLE:
                return
            self.eof_reached.emit()

        @p.property_observer("vo-configured")
        def _on_vo_configured(_name: str, value: bool | None) -> None:
            if self._shutting_down or not value:
                return
            self.vo_configured.emit()

        @p.event_callback("file-loaded")
        def _on_file_loaded(_event: Any) -> None:
            if self._shutting_down:
                return
            self._loading = False
            if self._current_path:
                self._auto_subs_requested.emit(self._current_path)
            if self._pending_audio_lang or self._pending_sub_lang:
                self._folder_prefs_apply_requested.emit()
            self.file_loaded.emit()

    # ------------------------------------------------------------------
    # Playback Lifecycle
    # ------------------------------------------------------------------
    def load_file(
        self,
        path: str,
        start_seconds: float | None = None,
        audio_delay_ms: int = 0,
        sub_delay_ms: int = 0,
        pref_audio_lang: str | None = None,
        pref_sub_lang: str | None = None,
        pref_speed: float | None = None,
    ) -> None:
        if self._mpv is None:
            return
        file_path = str(Path(path).resolve())
        self._loading = True
        self._current_path = file_path
        self._last_time_pos = float(start_seconds) if (start_seconds and start_seconds > 0) else 0.0
        self._last_duration = 0.0
        self._video_w = 0
        self._video_h = 0
        self._video_par = 1.0
        self._audio_tracks = []
        self._sub_tracks = []
        self._active_aid = None
        self._active_sid = None
        self._active_secondary_sid = None
        self._chapters = []
        self._current_chapter = -1
        self._pending_audio_lang = str(pref_audio_lang).strip().lower() if pref_audio_lang else None
        self._pending_sub_lang = str(pref_sub_lang).strip().lower() if pref_sub_lang else None
        self._has_folder_sub_pref = bool(self._pending_sub_lang)
        self._pending_folder_speed = float(pref_speed) if pref_speed is not None else None
        self._pending_subs_for_path = file_path
        self._pending_external_subs = discover_matching_subtitles(file_path)
        self.clear_ab_loop(show_osd=False)
        self.chapters_changed.emit([])
        self.chapter_index_changed.emit(-1)

        try:
            if start_seconds is not None and start_seconds > 0.5:
                opts = f"start={start_seconds:.2f}"
            else:
                opts = "start=none"
            try:
                # mpv 0.38+ signature: loadfile <url> <flags> <index> <options>
                self._mpv.command("loadfile", file_path, "replace", -1, opts)
            except Exception:
                # Fallback for older mpv signatures without <index>
                self._mpv.command("loadfile", file_path, "replace", opts)

            self._mpv.pause = False
            self._last_paused = False
            self._mpv.loop_file = "inf" if self._loop_mode == LOOP_SINGLE else "no"
            self.set_audio_delay_ms(audio_delay_ms, show_osd=False, emit_signal=False)
            self.set_sub_delay_ms(sub_delay_ms, show_osd=False, emit_signal=False)
            if self._pending_folder_speed is not None:
                self.set_speed(
                    self._pending_folder_speed,
                    show_osd=False,
                    user_initiated=False,
                    temporary=False,
                )
            # Clear crop momentarily until new video's dimensions arrive
            if self._crop_mode != CROP_RATIOS[0][0]:
                self._mpv.video_crop = ""
        except Exception as exc:
            self._loading = False
            log.exception("Failed to load file %s", file_path)
            self.error_occurred.emit(f"Failed to play file: {exc}")

    def update_current_path(self, new_path: str) -> None:
        """Update tracked path after an in-place rename."""
        self._current_path = str(Path(new_path).resolve())

    def stop(self) -> None:
        if self._mpv is None:
            return
        try:
            self._loading = False
            self.clear_ab_loop(show_osd=False)
            self._mpv.command("stop")
            self._current_path = None
            self._last_time_pos = 0.0
            self._last_duration = 0.0
            self._last_paused = True
            self._audio_tracks = []
            self._sub_tracks = []
            self._active_aid = None
            self._active_sid = None
            self._active_secondary_sid = None
            self._chapters = []
            self._current_chapter = -1
            self._pending_audio_lang = None
            self._pending_sub_lang = None
            self._has_folder_sub_pref = False
            self._pending_folder_speed = None
            self._pending_subs_for_path = None
            self._pending_external_subs = []
            self.chapters_changed.emit([])
            self.chapter_index_changed.emit(-1)
            self.tracks_changed.emit([], [])
            self.stopped.emit()
        except Exception:
            pass

    def toggle_pause(self) -> None:
        if self._mpv is None:
            return
        try:
            paused = bool(self._mpv.pause)
            self._mpv.pause = not paused
            self.show_osd("Paused" if not paused else "Playing", 900)
        except Exception:
            pass

    def set_pause(self, paused: bool) -> None:
        if self._mpv is None:
            return
        try:
            self._mpv.pause = paused
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Seeking & Frame Step
    # ------------------------------------------------------------------
    def seek_relative(self, seconds: float) -> None:
        if self._mpv is None or not self._current_path:
            return
        try:
            # Use exact relative seek so wide-GOP x265 MKVs jump ±10s instead of snapping to keyframes.
            self._mpv.command("seek", seconds, "relative+exact")
            sign = "+" if seconds >= 0 else ""
            self.show_osd(f"Seek {sign}{int(seconds)}s", 900)
        except Exception:
            pass

    def seek_absolute(self, seconds: float, *, exact: bool = False) -> None:
        if self._mpv is None or not self._current_path:
            return
        try:
            clamped = max(0.0, min(seconds, self._last_duration or seconds))
            mode = "absolute+exact" if exact else "absolute"
            self._mpv.command("seek", clamped, mode)
            self._last_time_pos = float(clamped)
            self.time_pos_changed.emit(self._last_time_pos)
        except Exception:
            pass

    def frame_step(self) -> None:
        """Advance playback by exactly one video frame (pauses playback)."""
        if self._mpv is None or not self._current_path:
            return
        try:
            self._mpv.command("frame-step")
            self._last_paused = True
            self.show_osd("Next Frame", 900)
        except Exception as exc:
            log.warning("frame-step failed: %s", exc)

    def frame_back_step(self) -> None:
        """Step backward by one video frame (pauses playback)."""
        if self._mpv is None or not self._current_path:
            return
        try:
            self._mpv.command("frame-back-step")
            self._last_paused = True
            self.show_osd("Previous Frame", 900)
        except Exception as exc:
            log.warning("frame-back-step failed: %s", exc)

    # ------------------------------------------------------------------
    # Volume & Mute (up to 200% boost)
    # ------------------------------------------------------------------
    def set_volume(self, value: float, show_osd: bool = False) -> None:
        if self._mpv is None:
            return
        try:
            vol = max(0.0, min(200.0, float(value)))
            self._mpv.volume = vol
            self._last_volume = vol
            if vol > 0 and self._mpv.mute:
                self._mpv.mute = False
            if show_osd:
                boost = " (Boost)" if vol > 100.0 else ""
                self.show_osd(f"Volume: {int(round(vol))}%{boost}", 900)
        except Exception:
            pass

    def adjust_volume(self, delta: float) -> None:
        if self._mpv is None:
            return
        try:
            cur = float(self._mpv.volume or 0.0)
            new_vol = max(0.0, min(200.0, cur + delta))
            self._mpv.volume = new_vol
            self._last_volume = new_vol
            if new_vol > 0 and self._mpv.mute:
                self._mpv.mute = False
            boost = " (Boost)" if new_vol > 100.0 else ""
            self.show_osd(f"Volume: {int(round(new_vol))}%{boost}", 900)
        except Exception:
            pass

    def toggle_mute(self) -> None:
        if self._mpv is None:
            return
        try:
            muted = not bool(self._mpv.mute)
            self._mpv.mute = muted
            self._last_mute = muted
            self.show_osd("Muted" if muted else f"Volume: {int(round(self._mpv.volume or 0))}%", 900)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Chapters (MKV / Embedded Chapter Markers)
    # ------------------------------------------------------------------
    def seek_chapter(self, index: int, show_osd: bool = True) -> bool:
        if self._mpv is None or not self._chapters:
            return False
        clamped = max(0, min(len(self._chapters) - 1, int(index)))
        try:
            self._mpv.chapter = clamped
            self._current_chapter = clamped
            self.chapter_index_changed.emit(clamped)
            raw_time = self._chapters[clamped].get("time")
            if raw_time is not None:
                ch_time = max(0.0, float(raw_time))
                if self._last_duration > 0.0:
                    ch_time = min(ch_time, self._last_duration)
                self._last_time_pos = ch_time
                self.time_pos_changed.emit(ch_time)
            if show_osd:
                title = str(self._chapters[clamped].get("title") or f"Chapter {clamped + 1}")
                self.show_osd(f"Chapter {clamped + 1}/{len(self._chapters)}: {title}", 1200)
            return True
        except Exception as exc:
            log.warning("Failed to seek chapter %d: %s", clamped, exc)
            return False

    def prev_chapter(self) -> bool:
        if not self._chapters:
            return False
        if self._current_chapter > 0:
            target = self._current_chapter - 1
        else:
            target = 0
        return self.seek_chapter(target)

    def next_chapter(self) -> bool:
        if not self._chapters:
            return False
        if self._current_chapter + 1 < len(self._chapters):
            target = self._current_chapter + 1
            return self.seek_chapter(target)
        return False

    def chapter_at_time(self, seconds: float) -> dict[str, Any] | None:
        if not self._chapters:
            return None
        match: dict[str, Any] | None = None
        for ch in self._chapters:
            if float(ch.get("time", 0.0)) <= seconds + 0.05:
                match = ch
            else:
                break
        return match

    # ------------------------------------------------------------------
    # Playback Speed (0.25x – 4.0x with pitch correction)
    # ------------------------------------------------------------------
    def set_speed(
        self,
        speed: float,
        *,
        show_osd: bool = True,
        user_initiated: bool = True,
        temporary: bool = False,
    ) -> None:
        if self._mpv is None:
            return
        try:
            clamped = max(SPEED_MIN, min(SPEED_MAX, round(float(speed), 2)))
            self._mpv.audio_pitch_correction = True
            self._mpv.speed = clamped
            self._last_speed = clamped
            if show_osd:
                self.show_osd(f"Speed: {format_speed(clamped)}", 900)
            if user_initiated and not temporary:
                self.user_speed_changed.emit(clamped)
        except Exception:
            pass

    def adjust_speed(self, delta: float) -> None:
        self.set_speed(self._last_speed + delta)

    def reset_speed(self) -> None:
        self.set_speed(1.0)

    # ------------------------------------------------------------------
    # Aspect Ratio / Crop / Zoom
    # ------------------------------------------------------------------
    def set_view_mode(self, label: str, show_osd: bool = True) -> None:
        """Apply one of the 4 MX Player-style core view modes to libmpv."""
        spec = next((item for item in VIEW_MODES if item[0] == label), None)
        if spec is None:
            return
        name, keepaspect, panscan, unscaled = spec
        self._view_mode = name
        self._aspect_mode = ASPECT_RATIOS[0][0]
        if self._mpv is not None:
            try:
                self._mpv.keepaspect = "yes" if keepaspect else "no"
                self._mpv.panscan = float(panscan)
                self._mpv.video_unscaled = "yes" if unscaled else "no"
                self._mpv.video_aspect_override = "no"
            except Exception as exc:
                log.warning("Failed to set view mode %s: %s", name, exc)
        self.aspect_changed.emit(self._aspect_mode)
        self.view_mode_changed.emit(name)
        if show_osd:
            self.show_osd(name, 1100)

    def cycle_view_mode(self, show_osd: bool = True) -> str:
        """Cycle Fit to Screen -> Stretch -> Crop -> 100% (resetting manual ratio to Fit to Screen)."""
        labels = [name for name, _, _, _ in VIEW_MODES]
        if self._view_mode in labels:
            nxt = labels[(labels.index(self._view_mode) + 1) % len(labels)]
        else:
            nxt = labels[0]
        self.set_view_mode(nxt, show_osd=show_osd)
        return nxt

    def set_aspect_ratio(self, label: str, show_osd: bool = True) -> None:
        mapping = dict(ASPECT_RATIOS)
        if label not in mapping:
            return
        self._aspect_mode = label
        if label == ASPECT_RATIOS[0][0]:
            self._view_mode = VIEW_MODES[0][0]
        else:
            self._view_mode = label
        if self._mpv is not None:
            try:
                self._mpv.keepaspect = "yes"
                self._mpv.panscan = 0.0
                self._mpv.video_unscaled = "no"
                self._mpv.video_aspect_override = mapping[label]
            except Exception as exc:
                log.warning("Failed to set aspect ratio %s: %s", label, exc)
        self.aspect_changed.emit(label)
        self.view_mode_changed.emit(self._view_mode)
        if show_osd:
            self.show_osd(f"Aspect Ratio: {label}", 1000)

    def cycle_aspect_ratio(self) -> str:
        labels = [name for name, _ in ASPECT_RATIOS]
        idx = labels.index(self._aspect_mode) if self._aspect_mode in labels else -1
        nxt = labels[(idx + 1) % len(labels)]
        self.set_aspect_ratio(nxt)
        return nxt

    def _apply_crop_geometry(self) -> None:
        if self._mpv is None:
            return
        ratio = dict(CROP_RATIOS).get(self._crop_mode)
        geom = compute_crop_geometry(self._video_w, self._video_h, self._video_par, ratio)
        try:
            self._mpv.video_crop = geom
        except Exception as exc:
            log.warning("Failed to set video-crop=%r: %s", geom, exc)

    def set_crop_mode(self, label: str, show_osd: bool = True) -> None:
        mapping = dict(CROP_RATIOS)
        if label not in mapping:
            return
        self._crop_mode = label
        if self._mpv is not None:
            # Refresh current video dimensions if cached values are missing
            if self._video_w <= 0 or self._video_h <= 0:
                try:
                    params = self._mpv.video_params
                    if isinstance(params, dict):
                        self._video_w = int(params.get("w") or 0)
                        self._video_h = int(params.get("h") or 0)
                        self._video_par = float(params.get("par") or 1.0)
                except Exception:
                    pass
            self._apply_crop_geometry()
        self.crop_changed.emit(label)
        if show_osd:
            self.show_osd(f"Crop: {label}", 1000)

    def cycle_crop_mode(self) -> str:
        labels = [name for name, _ in CROP_RATIOS]
        idx = labels.index(self._crop_mode) if self._crop_mode in labels else -1
        nxt = labels[(idx + 1) % len(labels)]
        self.set_crop_mode(nxt)
        return nxt

    def set_zoom(self, factor: float, show_osd: bool = True) -> None:
        clamped = max(0.5, min(3.0, float(factor)))
        self._zoom_factor = clamped
        zoom_log = 0.0 if abs(clamped - 1.0) < 0.001 else math.log2(clamped)
        if self._mpv is not None:
            try:
                self._mpv.video_zoom = zoom_log
            except Exception as exc:
                log.warning("Failed to set video-zoom=%.4f: %s", zoom_log, exc)
        self.zoom_changed.emit(clamped)
        if show_osd:
            self.show_osd(f"Zoom: {clamped:g}x", 1000)

    def cycle_zoom(self) -> float:
        idx = -1
        for i, level in enumerate(ZOOM_LEVELS):
            if abs(level - self._zoom_factor) < 0.02:
                idx = i
                break
        nxt = ZOOM_LEVELS[(idx + 1) % len(ZOOM_LEVELS)]
        self.set_zoom(nxt)
        return nxt

    def reset_video_geometry(self) -> None:
        """Reset aspect ratio, view mode, crop, and zoom back to defaults."""
        self.set_view_mode(VIEW_MODES[0][0], show_osd=False)
        self.set_crop_mode(CROP_RATIOS[0][0], show_osd=False)
        self.set_zoom(1.0, show_osd=False)
        self.show_osd("Aspect / Crop / Zoom Reset", 1100)

    # ------------------------------------------------------------------
    # Loop Modes & A-B Repeat
    # ------------------------------------------------------------------
    def set_loop_mode(self, mode: str, show_osd: bool = True) -> None:
        if mode not in LOOP_MODES:
            return
        self._loop_mode = mode
        if self._mpv is not None:
            try:
                self._mpv.loop_file = "inf" if mode == LOOP_SINGLE else "no"
            except Exception as exc:
                log.warning("Failed to set loop-file for mode=%s: %s", mode, exc)
        self.loop_mode_changed.emit(mode)
        if show_osd:
            self.show_osd(f"Loop: {LOOP_LABELS[mode]}", 1000)

    def cycle_loop_mode(self) -> str:
        idx = LOOP_MODES.index(self._loop_mode) if self._loop_mode in LOOP_MODES else -1
        nxt = LOOP_MODES[(idx + 1) % len(LOOP_MODES)]
        self.set_loop_mode(nxt)
        return nxt

    def set_ab_loop(self, a_sec: float | None, b_sec: float | None, show_osd: bool = True) -> None:
        if a_sec is not None and b_sec is not None and b_sec < a_sec:
            a_sec, b_sec = b_sec, a_sec
        self._ab_a = a_sec
        self._ab_b = b_sec
        if self._mpv is not None:
            try:
                self._mpv.ab_loop_a = "no" if a_sec is None else float(a_sec)
                self._mpv.ab_loop_b = "no" if b_sec is None else float(b_sec)
            except Exception as exc:
                log.warning("Failed to set A-B loop (%s, %s): %s", a_sec, b_sec, exc)
        self.ab_loop_changed.emit(self._ab_a, self._ab_b)
        if show_osd:
            if a_sec is None and b_sec is None:
                self.show_osd("A-B Repeat: Off", 1000)
            elif b_sec is None:
                self.show_osd(f"A-B Repeat: A = {format_time(a_sec)}", 1200)
            else:
                self.show_osd(
                    f"A-B Repeat: {format_time(a_sec)} → {format_time(b_sec)}",
                    1400,
                )

    def clear_ab_loop(self, show_osd: bool = True) -> None:
        if self._ab_a is None and self._ab_b is None:
            return
        self.set_ab_loop(None, None, show_osd=show_osd)

    def cycle_ab_loop(self) -> None:
        """VLC-style A-B repeat toggle: Set A -> Set B -> Clear."""
        if not self._current_path:
            return
        now = max(0.0, self._last_time_pos)
        if self._ab_a is None:
            self.set_ab_loop(now, None)
        elif self._ab_b is None:
            if abs(now - self._ab_a) < 0.1:
                self.show_osd("A-B Repeat: Move further from A to set B", 1200)
                return
            self.set_ab_loop(self._ab_a, now)
        else:
            self.clear_ab_loop()

    # ------------------------------------------------------------------
    # Multi-Track Audio & Sync Delay
    # ------------------------------------------------------------------
    def set_audio_track(
        self, track_id: int | None, *, user_initiated: bool = True, show_osd: bool = True
    ) -> None:
        if self._mpv is None:
            return
        try:
            self._mpv.aid = "no" if track_id is None else int(track_id)
            self._active_aid = track_id
            if track_id is None:
                if show_osd:
                    self.show_osd("Audio: Disabled", 1100)
            else:
                match = next((t for t in self._audio_tracks if t.get("id") == track_id), None)
                if show_osd:
                    label = format_track_label(match) if match else f"Track {track_id}"
                    self.show_osd(f"Audio: {label}", 1400)
                if user_initiated and match is not None:
                    self._pending_audio_lang = None
                    lang = str(match.get("lang") or "").strip().lower()
                    if lang:
                        self.user_audio_lang_changed.emit(lang)
        except Exception as exc:
            log.warning("Failed to set audio track %s: %s", track_id, exc)

    def cycle_audio_track(self) -> int | None:
        if not self._audio_tracks:
            self.show_osd("Audio: No tracks available", 1100)
            return None
        ids = [int(t["id"]) for t in self._audio_tracks if "id" in t]
        if not ids:
            return None
        if self._active_aid in ids:
            nxt = ids[(ids.index(self._active_aid) + 1) % len(ids)]
        else:
            nxt = ids[0]
        self.set_audio_track(nxt)
        return nxt

    def set_audio_delay_ms(
        self, delay_ms: int, show_osd: bool = True, emit_signal: bool = True
    ) -> None:
        clamped = max(DELAY_MIN_MS, min(DELAY_MAX_MS, int(delay_ms)))
        self._audio_delay_ms = clamped
        if self._mpv is not None:
            try:
                self._mpv.audio_delay = clamped / 1000.0
            except Exception as exc:
                log.warning("Failed to set audio-delay=%dms: %s", clamped, exc)
        if emit_signal:
            self.audio_delay_changed.emit(clamped)
        if show_osd:
            self.show_osd(f"Audio Delay: {format_delay_ms(clamped)}", 1000)

    def adjust_audio_delay_ms(self, delta_ms: int) -> None:
        self.set_audio_delay_ms(self._audio_delay_ms + delta_ms)

    # ------------------------------------------------------------------
    # Subtitle Track Cycling & Sync Delay (V, Shift+V, G, H)
    # ------------------------------------------------------------------
    def set_sub_track(
        self, track_id: int | None, *, user_initiated: bool = True, show_osd: bool = True
    ) -> None:
        if self._mpv is None:
            return
        try:
            # Avoid primary and secondary referencing the same track ID
            if track_id is not None and self._active_secondary_sid == track_id:
                self._mpv.secondary_sid = "no"
                self._active_secondary_sid = None
            self._mpv.sid = "no" if track_id is None else int(track_id)
            self._active_sid = track_id
            if track_id is None:
                if show_osd:
                    self.show_osd("Subtitle: Off", 1100)
                if user_initiated:
                    self._pending_sub_lang = None
                    self.user_sub_lang_changed.emit("off")
            else:
                match = next((t for t in self._sub_tracks if t.get("id") == track_id), None)
                if show_osd:
                    label = format_track_label(match) if match else f"Track {track_id}"
                    self.show_osd(f"Subtitle: {label}", 1400)
                if user_initiated and match is not None:
                    self._pending_sub_lang = None
                    lang = str(match.get("lang") or "").strip().lower()
                    if lang:
                        self.user_sub_lang_changed.emit(lang)
        except Exception as exc:
            log.warning("Failed to set subtitle track %s: %s", track_id, exc)

    def cycle_primary_sub_track(self) -> int | None:
        if not self._sub_tracks:
            self.show_osd("Subtitle: No tracks available", 1100)
            return None
        choices: list[int | None] = [None] + [int(t["id"]) for t in self._sub_tracks if "id" in t]
        cur_idx = choices.index(self._active_sid) if self._active_sid in choices else 0
        nxt = choices[(cur_idx + 1) % len(choices)]
        self.set_sub_track(nxt)
        return nxt

    def set_secondary_sub_track(self, track_id: int | None) -> None:
        if self._mpv is None:
            return
        try:
            self._mpv.secondary_sid = "no" if track_id is None else int(track_id)
            self._active_secondary_sid = track_id
            if track_id is None:
                self.show_osd("Secondary Sub: Off", 1100)
            else:
                match = next((t for t in self._sub_tracks if t.get("id") == track_id), None)
                label = format_track_label(match) if match else f"Track {track_id}"
                self.show_osd(f"Secondary Sub: {label}", 1400)
        except Exception as exc:
            log.warning("Failed to set secondary subtitle track %s: %s", track_id, exc)

    def cycle_secondary_sub_track(self) -> int | None:
        if not self._sub_tracks:
            self.show_osd("Secondary Sub: No tracks available", 1100)
            return None
        all_ids = [int(t["id"]) for t in self._sub_tracks if "id" in t]
        # Skip active primary track when multiple subtitle tracks exist
        candidates = [tid for tid in all_ids if tid != self._active_sid] if len(all_ids) > 1 else all_ids
        choices: list[int | None] = [None] + candidates
        cur_idx = (
            choices.index(self._active_secondary_sid)
            if self._active_secondary_sid in choices
            else 0
        )
        nxt = choices[(cur_idx + 1) % len(choices)]
        self.set_secondary_sub_track(nxt)
        return nxt

    def set_sub_delay_ms(
        self, delay_ms: int, show_osd: bool = True, emit_signal: bool = True
    ) -> None:
        clamped = max(DELAY_MIN_MS, min(DELAY_MAX_MS, int(delay_ms)))
        self._sub_delay_ms = clamped
        if self._mpv is not None:
            try:
                self._mpv.sub_delay = clamped / 1000.0
            except Exception as exc:
                log.warning("Failed to set sub-delay=%dms: %s", clamped, exc)
        if emit_signal:
            self.sub_delay_changed.emit(clamped)
        if show_osd:
            self.show_osd(f"Sub Delay: {format_delay_ms(clamped)}", 1000)

    def adjust_sub_delay_ms(self, delta_ms: int) -> None:
        self.set_sub_delay_ms(self._sub_delay_ms + delta_ms)

    def _apply_pending_external_subs(self, loaded_path: str) -> None:
        """Auto-load matching external .srt/.ass/.vtt tracks on the main thread after file-loaded."""
        if self._shutting_down or self._mpv is None:
            return
        if not loaded_path or self._pending_subs_for_path != loaded_path:
            return
        if self._current_path != loaded_path:
            return
        pending = self._pending_external_subs
        self._pending_external_subs = []
        self._pending_subs_for_path = None
        if not pending:
            return
        loaded_count = 0
        for idx, sub_path in enumerate(pending):
            lang = guess_subtitle_lang(loaded_path, sub_path)
            ok = self.add_external_subtitle(
                sub_path,
                select=(idx == 0 and not self._has_folder_sub_pref),
                lang=lang,
                show_osd=False,
            )
            if ok:
                loaded_count += 1
        if loaded_count == 1:
            self.show_osd(f"Subtitle auto-loaded: {pending[0].name}", 1600)
        elif loaded_count > 1:
            self.show_osd(f"Auto-loaded {loaded_count} external subtitles", 1600)
        if self._pending_sub_lang or self._pending_audio_lang:
            self._folder_prefs_apply_requested.emit()

    def _apply_pending_folder_track_prefs(self) -> None:
        """Apply saved per-folder audio/subtitle language preferences after file & track load."""
        if self._shutting_down or self._mpv is None:
            return
        if self._pending_audio_lang:
            aid = find_matching_track_id(self._audio_tracks, self._pending_audio_lang)
            if aid is not None:
                self.set_audio_track(aid, user_initiated=False, show_osd=False)
                self._pending_audio_lang = None
        if self._pending_sub_lang:
            if self._pending_sub_lang == "off":
                self.set_sub_track(None, user_initiated=False, show_osd=False)
                self._pending_sub_lang = None
            else:
                sid = find_matching_track_id(self._sub_tracks, self._pending_sub_lang)
                if sid is not None:
                    self.set_sub_track(sid, user_initiated=False, show_osd=False)
                    self._pending_sub_lang = None

    def add_external_subtitle(
        self,
        path: str | Path,
        select: bool = True,
        lang: str | None = None,
        show_osd: bool = True,
    ) -> bool:
        """Load an external subtitle file via libmpv sub-add (deduplicating repeats)."""
        if self._mpv is None or not self._current_path:
            return False
        sub_path = Path(path).resolve()
        if not sub_path.is_file():
            if show_osd:
                self.show_osd(f"Subtitle not found: {sub_path.name}", 1400)
            return False

        # Avoid duplicate tracks if the same external file is already attached
        target_cf = str(sub_path).casefold()
        for track in self._sub_tracks:
            ext_fn = str(track.get("external-filename") or "")
            if ext_fn:
                try:
                    ext_norm = str(Path(ext_fn).resolve()).casefold()
                except OSError:
                    ext_norm = ext_fn.casefold()
                if ext_norm == target_cf:
                    if select and "id" in track:
                        self.set_sub_track(int(track["id"]))
                    return True

        mode = "select" if select else "auto"
        title = sub_path.name
        try:
            if lang:
                self._mpv.command("sub-add", str(sub_path), mode, title, lang)
            else:
                self._mpv.command("sub-add", str(sub_path), mode, title)
            self.subtitle_loaded.emit(str(sub_path))
            if show_osd and select:
                self.show_osd(f"Subtitle loaded: {sub_path.name}", 1600)
            return True
        except Exception as exc:
            log.warning("Failed to add external subtitle %s: %s", sub_path, exc)
            if show_osd:
                self.show_osd(f"Failed to load subtitle: {sub_path.name}", 1600)
            return False

    def apply_subtitle_style(self, style: SubtitleStyle, show_osd: bool = False) -> None:
        """Apply SubtitleStyle live to libmpv without reloading playback."""
        norm = style.normalized()
        self._sub_style = norm
        if self._mpv is not None:
            props = norm.to_mpv_properties()
            for key, value in props.items():
                try:
                    setattr(self._mpv, key, value)
                except Exception as exc:
                    log.warning("Failed to apply mpv property %s=%r: %s", key, value, exc)
            if show_osd:
                self.show_osd("Subtitle style updated", 1000)
        self.subtitle_style_changed.emit(norm)

    # ------------------------------------------------------------------
    # Video Picture Adjustments (Brightness, Contrast, Saturation, Gamma)
    # ------------------------------------------------------------------
    def set_video_adjustments(
        self, adjustments: VideoAdjustments, show_osd: bool = False
    ) -> None:
        """Apply brightness/contrast/saturation/gamma live to libmpv."""
        norm = adjustments.normalized()
        self._video_adjustments = norm
        if self._mpv is not None:
            for key, value in norm.to_mpv_properties().items():
                try:
                    setattr(self._mpv, key, value)
                except Exception as exc:
                    log.warning("Failed to set mpv %s=%r: %s", key, value, exc)
            if show_osd:
                if norm.is_night_mode:
                    self.show_osd("Picture: Night Mode", 1100)
                elif norm.is_default:
                    self.show_osd("Picture: Reset", 1000)
                else:
                    self.show_osd("Picture adjustments updated", 900)
        self.video_adjustments_changed.emit(norm)

    def reset_video_adjustments(self, show_osd: bool = True) -> None:
        self.set_video_adjustments(VideoAdjustments(), show_osd=show_osd)

    # ------------------------------------------------------------------
    # Multi-Band Audio Equalizer (labeled @velo_eq lavfi filter)
    # ------------------------------------------------------------------
    def set_audio_equalizer(
        self, equalizer: AudioEqualizer, show_osd: bool = False
    ) -> None:
        """Atomically apply/update/remove labeled `@velo_eq` without clobbering other filters."""
        norm = equalizer.normalized()
        self._audio_equalizer = norm
        if self._mpv is not None:
            try:
                entry = norm.build_af_entry()
                if entry is not None:
                    # `af pre` replaces an existing @velo_eq entry in place with zero duplicate
                    # and zero intermediate removal stutter, while ordering EQ before @velo_norm.
                    self._mpv.command("af", "pre", entry)
                else:
                    existing_af = self._mpv.af or []
                    has_eq = any(
                        isinstance(item, dict) and item.get("label") == EQ_FILTER_LABEL
                        for item in existing_af
                    )
                    if has_eq:
                        self._mpv.command("af", "remove", f"@{EQ_FILTER_LABEL}")
                if show_osd:
                    label = "Off" if not norm.enabled else norm.preset_name
                    self.show_osd(f"EQ: {label}", 1100)
            except Exception as exc:
                log.warning("Failed to apply audio equalizer (%s): %s", norm.preset_name, exc)
        self.audio_equalizer_changed.emit(norm)

    def reset_audio_equalizer(self, show_osd: bool = True) -> None:
        self.set_audio_equalizer(AudioEqualizer(), show_osd=show_osd)

    # ------------------------------------------------------------------
    # Dialogue / Loudness Normalization (labeled @velo_norm dynaudnorm filter)
    # ------------------------------------------------------------------
    def set_audio_normalize(self, enabled: bool, show_osd: bool = False) -> None:
        """Toggle `@velo_norm:lavfi=[dynaudnorm=f=150:g=15]` without disturbing @velo_eq / @mx_eq."""
        want = bool(enabled)
        self._audio_normalize = want
        if self._mpv is not None:
            try:
                existing_af = list(self._mpv.af or [])
                has_norm = any(
                    isinstance(item, dict) and item.get("label") == NORM_FILTER_LABEL
                    for item in existing_af
                )
                if want:
                    if not has_norm:
                        # Append after any @velo_eq / @mx_eq filter so EQ runs first.
                        self._mpv.command("af", "add", NORM_FILTER_ENTRY)
                else:
                    if has_norm:
                        self._mpv.command("af", "remove", f"@{NORM_FILTER_LABEL}")
                if show_osd:
                    self.show_osd(
                        "Normalize Audio: On" if want else "Normalize Audio: Off", 1100
                    )
            except Exception as exc:
                log.warning("Failed to toggle audio normalization (%s): %s", want, exc)
        self.audio_normalize_changed.emit(want)

    # ------------------------------------------------------------------
    # Hardware / Software Decoding
    # ------------------------------------------------------------------
    def set_hwdec(self, enabled: bool, show_osd: bool = True) -> None:
        self._hwdec_enabled = bool(enabled)
        self.hwdec_enabled_changed.emit(self._hwdec_enabled)
        if self._mpv is None:
            return
        mode = "auto-safe" if self._hwdec_enabled else "no"
        try:
            self._mpv.hwdec = mode
            if show_osd:
                label = "HW Decoding (auto-safe)" if self._hwdec_enabled else "SW Decoding"
                self.show_osd(label, 1200)
        except Exception as exc:
            log.warning("Failed to set hwdec=%s: %s", mode, exc)

    def toggle_hwdec(self) -> bool:
        self.set_hwdec(not self._hwdec_enabled)
        return self._hwdec_enabled

    # ------------------------------------------------------------------
    # Diagnostics & Cleanup
    # ------------------------------------------------------------------
    def get_snapshot(self) -> dict[str, Any]:
        """Return diagnostic playback state (safe for verification tests)."""
        if self._mpv is None:
            return {"initialized": False}
        try:
            raw_hwdec = self._mpv.hwdec
            if isinstance(raw_hwdec, list):
                hwdec_str = str(raw_hwdec[0]) if raw_hwdec else ""
            else:
                hwdec_str = str(raw_hwdec or "")
            raw_vo = self._mpv.vo
            if isinstance(raw_vo, list):
                vo_str = str(raw_vo[0]) if raw_vo else ""
            else:
                vo_str = str(raw_vo or "")
            return {
                "initialized": True,
                "path": self._mpv.path,
                "pause": bool(self._mpv.pause),
                "time_pos": float(self._mpv.time_pos or 0.0),
                "duration": float(self._mpv.duration or 0.0),
                "hwdec": hwdec_str,
                "hwdec_current": str(self._mpv.hwdec_current or ""),
                "vo": vo_str,
                "volume": float(self._mpv.volume or 0.0),
                "mute": bool(self._mpv.mute),
                "speed": float(self._mpv.speed or 1.0),
                "audio_pitch_correction": bool(self._mpv.audio_pitch_correction),
                "aspect_mode": self._aspect_mode,
                "video_aspect_override": self._mpv.video_aspect_override,
                "crop_mode": self._crop_mode,
                "video_crop": str(self._mpv.video_crop or ""),
                "zoom_factor": self._zoom_factor,
                "video_zoom": float(self._mpv.video_zoom or 0.0),
                "loop_mode": self._loop_mode,
                "loop_file": self._mpv.loop_file,
                "ab_loop_a": _normalize_ab_point(self._mpv.ab_loop_a),
                "ab_loop_b": _normalize_ab_point(self._mpv.ab_loop_b),
                "audio_delay_ms": self._audio_delay_ms,
                "audio_delay_mpv": float(self._mpv.audio_delay or 0.0),
                "sub_delay_ms": self._sub_delay_ms,
                "sub_delay_mpv": float(self._mpv.sub_delay or 0.0),
                "aid": _normalize_track_id(self._mpv.aid),
                "sid": _normalize_track_id(self._mpv.sid),
                "secondary_sid": _normalize_track_id(self._mpv.secondary_sid),
                "audio_track_count": len(self._audio_tracks),
                "sub_track_count": len(self._sub_tracks),
                "sub_font": str(self._mpv.sub_font or ""),
                "sub_font_size": float(self._mpv.sub_font_size or 0.0),
                "sub_color": str(self._mpv.sub_color or ""),
                "sub_border_style": str(self._mpv.sub_border_style or ""),
                "sub_back_color": str(self._mpv.sub_back_color or ""),
                "sub_border_size": float(self._mpv.sub_border_size or 0.0),
                "sub_shadow_offset": float(self._mpv.sub_shadow_offset or 0.0),
                "sub_margin_y": int(self._mpv.sub_margin_y or 0),
                "sub_ass_override": str(self._mpv.sub_ass_override or ""),
                "brightness": float(self._mpv.brightness or 0.0),
                "contrast": float(self._mpv.contrast or 0.0),
                "saturation": float(self._mpv.saturation or 0.0),
                "gamma": float(self._mpv.gamma or 0.0),
                "video_adjustments": self._video_adjustments.to_dict(),
                "eq_enabled": self._audio_equalizer.enabled,
                "eq_preset": self._audio_equalizer.preset_name,
                "eq_gains": list(self._audio_equalizer.gains),
                "audio_normalize": self._audio_normalize,
                "chapters": [dict(ch) for ch in self._chapters],
                "chapter": self._current_chapter,
                "af": list(self._mpv.af or []),
                "video_codec": str(self._mpv.video_codec or ""),
                "width": int(self._mpv.width or 0),
                "height": int(self._mpv.height or 0),
            }
        except Exception as exc:
            return {"initialized": True, "error": str(exc)}

    def get_stats_snapshot(self) -> dict[str, Any]:
        """Collect lightweight telemetry for the Stats for Nerds overlay (~2 Hz)."""
        if self._mpv is None:
            return {"initialized": False}
        p = self._mpv
        vparams = _safe_mpv_get(p, "video_params", {})
        if not isinstance(vparams, dict):
            vparams = {}
        aparams = _safe_mpv_get(p, "audio_params", {})
        if not isinstance(aparams, dict):
            aparams = {}
        af_raw = _safe_mpv_get(p, "af", [])
        af_labels: list[str] = []
        if isinstance(af_raw, list):
            for item in af_raw:
                if isinstance(item, dict):
                    lbl = str(item.get("label") or "").strip()
                    name = str(item.get("name") or "").strip()
                    if lbl:
                        af_labels.append(f"@{lbl}")
                    elif name:
                        af_labels.append(name)

        width = int(vparams.get("w") or _safe_mpv_get(p, "width", 0) or 0)
        height = int(vparams.get("h") or _safe_mpv_get(p, "height", 0) or 0)
        fps = float(
            _safe_mpv_get(p, "estimated_vf_fps", 0.0)
            or _safe_mpv_get(p, "container_fps", 0.0)
            or 0.0
        )
        bitrate = float(_safe_mpv_get(p, "video_bitrate", 0.0) or 0.0)
        dropped_vo = int(_safe_mpv_get(p, "frame_drop_count", 0) or 0)
        dropped_dec = int(_safe_mpv_get(p, "decoder_frame_drop_count", 0) or 0)
        hwdec_cur = str(_safe_mpv_get(p, "hwdec_current", "") or "") or "no"
        pix_fmt = str(vparams.get("pixelformat") or "")
        primaries = str(vparams.get("primaries") or "")
        gamma = str(vparams.get("gamma") or "")
        sig_peak = float(vparams.get("sig-peak") or 0.0)
        gamma_lc = gamma.lower()
        if "pq" in gamma_lc or "2084" in gamma_lc:
            hdr_status = "HDR10 (PQ)"
        elif "hlg" in gamma_lc:
            hdr_status = "HLG"
        elif sig_peak > 1.05:
            hdr_status = f"HDR (peak {sig_peak:.1f})"
        elif gamma:
            hdr_status = "SDR"
        else:
            hdr_status = "—"

        audio_codec = str(
            _safe_mpv_get(p, "audio_codec_name", "")
            or _safe_mpv_get(p, "audio_codec", "")
            or ""
        )
        audio_channels = str(
            aparams.get("hr-channels")
            or aparams.get("channels")
            or (f"{aparams.get('channel-count')}ch" if aparams.get("channel-count") else "")
            or ""
        )
        sample_rate = int(aparams.get("samplerate") or 0)

        return {
            "initialized": True,
            "video_codec": str(_safe_mpv_get(p, "video_codec_name", "") or _safe_mpv_get(p, "video_codec", "") or "—"),
            "width": width,
            "height": height,
            "fps": fps,
            "video_bitrate": bitrate,
            "dropped_frames": dropped_vo,
            "decoder_dropped_frames": dropped_dec,
            "hwdec_current": hwdec_cur,
            "pixel_format": pix_fmt or "—",
            "color_space": primaries or "—",
            "gamma": gamma or "—",
            "hdr_status": hdr_status,
            "audio_codec": audio_codec or "—",
            "audio_channels": audio_channels or "—",
            "sample_rate": sample_rate,
            "audio_filters": af_labels,
        }

    def show_osd(self, text: str, duration_ms: int = 1200) -> None:
        if self._mpv is None:
            return
        try:
            self._mpv.command("show-text", text, duration_ms)
        except Exception:
            pass

    def shutdown(self) -> None:
        """Stop playback (releasing WASAPI cleanly) and terminate libmpv without hanging."""
        self._shutting_down = True
        player = self._mpv
        self._mpv = None
        if player is not None:
            try:
                if self._current_path is not None:
                    player.pause = True
                    player.command("stop")
                    time.sleep(0.15)
            except Exception as exc:
                log.debug("mpv stop-before-terminate error: %s", exc)
            try:
                player.terminate()
            except Exception as exc:
                log.debug("mpv terminate error: %s", exc)
