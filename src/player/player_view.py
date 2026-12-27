"""Player view with native libmpv surface and synchronized floating OSD bars."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QCursor, QFontMetrics, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.library.models import (
    DEFAULT_SKIP_INTRO_SECONDS,
    BookmarkRecord,
    format_display_filename,
)
from src.player.adjustments import AudioEqualizer, VideoAdjustments
from src.player.controls import SeekSlider, VectorIconButton, VolumeSlider
from src.player.stats_overlay import SpeedHoldPill, StatsOverlay
from src.player.mpv_widget import (
    ASPECT_RATIOS,
    CROP_RATIOS,
    DELAY_STEP_MS,
    LOOP_FOLDER,
    LOOP_LABELS,
    LOOP_OFF,
    LOOP_SINGLE,
    SPEED_PRESETS,
    SPEED_STEP,
    ZOOM_LEVELS,
    MpvController,
    MpvSurface,
    format_delay_ms,
    format_speed,
    format_time,
    format_track_label,
)
from src.player.popups import (
    AudioEqualizerPopup,
    OverlayPopup,
    SleepTimerPopup,
    VideoAdjustmentsPopup,
)
from src.player.subtitles import SubtitleStyle, guess_subtitle_lang
from src.win32_utils import ensure_overlay_zorder

SEEK_SLIDER_MAX = 10000
OVERLAY_MARGIN = 14
PIP_OVERLAY_MARGIN = 8
TOP_BAR_HEIGHT = 48
BOTTOM_BAR_HEIGHT = 92
PIP_TOP_BAR_HEIGHT = 38
PIP_BOTTOM_BAR_HEIGHT = 76
MINI_PIP_BAR_HEIGHT = 38
UNLOCK_BAR_HEIGHT = 36
AUTO_HIDE_MS = 1500
PROGRESS_SAVE_INTERVAL_MS = 5000


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


class FloatingOverlayBar(QWidget):
    """Frameless translucent overlay window synced above libmpv's native HWND."""

    wheel_volume_step = Signal(int)  # +1 up, -1 down
    drag_delta = Signal(int, int)  # dx, dy for in-window Mini-PiP dragging

    def __init__(self, parent_window: QWidget, bar_height: int) -> None:
        super().__init__(
            parent_window,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self._owner_window = parent_window
        self._bar_height = bar_height
        self._drag_mode = "none"  # "none" | "window" | "delta"
        self._dragging = False
        self._drag_offset = QPoint()
        self._drag_last_global = QPoint()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("overlayBar")
        self.card.setMouseTracking(True)
        outer.addWidget(self.card)

        self.setFixedHeight(bar_height)

    @property
    def bar_height(self) -> int:
        return self._bar_height

    def set_bar_height(self, height: int) -> None:
        if self._bar_height != height:
            self._bar_height = height
            self.setFixedHeight(height)

    def set_drag_enabled(self, enabled: bool) -> None:
        self.set_drag_mode("window" if enabled else "none")

    def set_drag_mode(self, mode: str) -> None:
        self._drag_mode = mode if mode in ("none", "window", "delta") else "none"
        self._dragging = False
        self.setCursor(
            Qt.CursorShape.SizeAllCursor if self._drag_mode != "none" else Qt.CursorShape.ArrowCursor
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_mode != "none" and event.button() == Qt.MouseButton.LeftButton:
            if self._drag_mode == "window":
                handle = self._owner_window.windowHandle()
                if handle is not None and handle.startSystemMove():
                    event.accept()
                    return
                self._dragging = True
                self._drag_offset = (
                    event.globalPosition().toPoint() - self._owner_window.frameGeometry().topLeft()
                )
            else:
                self._dragging = True
                self._drag_last_global = event.globalPosition().toPoint()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            gpos = event.globalPosition().toPoint()
            if self._drag_mode == "window":
                self._owner_window.move(gpos - self._drag_offset)
            elif self._drag_mode == "delta":
                dx = gpos.x() - self._drag_last_global.x()
                dy = gpos.y() - self._drag_last_global.y()
                self._drag_last_global = gpos
                if dx or dy:
                    self.drag_delta.emit(dx, dy)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]
        delta = event.angleDelta().y()
        if delta != 0:
            self.wheel_volume_step.emit(1 if delta > 0 else -1)
        event.accept()


class PlayerView(QWidget):
    """Full-window libmpv playback surface with auto-hiding floating controls."""

    back_requested = Signal()
    open_file_requested = Signal()
    queue_requested = Signal()
    fullscreen_toggle_requested = Signal()
    pip_toggle_requested = Signal()
    mini_pip_expand_requested = Signal()
    mini_pip_close_requested = Signal()
    mini_pip_drag_requested = Signal(int, int)  # dx, dy
    close_window_requested = Signal()
    screen_lock_changed = Signal(bool)
    sleep_timer_duration_requested = Signal(int, str)  # minutes, action
    sleep_timer_end_of_episode_requested = Signal(str)  # action
    sleep_timer_action_changed = Signal(str)  # action
    sleep_timer_cancel_requested = Signal()
    prev_requested = Signal()
    next_requested = Signal()
    video_finished = Signal()
    subtitle_style_requested = Signal()
    opensubtitles_requested = Signal()
    load_subtitle_file_requested = Signal()
    error_occurred = Signal(str)
    progress_save_requested = Signal(str, int, int)  # path, position_ms, duration_ms
    audio_delay_save_requested = Signal(str, int)  # path, delay_ms
    sub_delay_save_requested = Signal(str, int)  # path, delay_ms
    hwdec_setting_changed = Signal(bool)
    autoplay_setting_changed = Signal(bool)
    volume_setting_changed = Signal(float)
    video_adjustments_setting_changed = Signal(object)  # VideoAdjustments
    audio_equalizer_setting_changed = Signal(object)  # AudioEqualizer
    audio_normalize_setting_changed = Signal(bool)
    bookmark_add_requested = Signal(str, int, str)  # path, position_ms, label
    bookmark_delete_requested = Signal(int)  # bookmark_id
    bookmarks_clear_requested = Signal(str)  # path
    user_audio_lang_changed = Signal(str)
    user_sub_lang_changed = Signal(str)
    user_speed_changed = Signal(float)

    def __init__(self, parent: QWidget | None = None, thumbs_dir: Path | None = None) -> None:
        super().__init__(parent)
        self._thumbs_dir = thumbs_dir
        self.controller = MpvController(self)
        self.surface = MpvSurface(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.surface)

        self._owner_window: QWidget | None = None
        self._top_bar: FloatingOverlayBar | None = None
        self._bottom_bar: FloatingOverlayBar | None = None
        self._mini_pip_bar: FloatingOverlayBar | None = None
        self._unlock_bar: FloatingOverlayBar | None = None
        self._video_popup: VideoAdjustmentsPopup | None = None
        self._eq_popup: AudioEqualizerPopup | None = None
        self._sleep_popup: SleepTimerPopup | None = None
        self._speed_pill: SpeedHoldPill | None = None
        self._stats_overlay: StatsOverlay | None = None
        self._active_popup: OverlayPopup | None = None
        self._overlays_visible = False
        self._mini_pip_bar_visible = False
        self._unlock_visible = False
        self._stats_visible = False
        self._skip_intro_seconds = DEFAULT_SKIP_INTRO_SECONDS
        self._bookmarks: list[BookmarkRecord] = []
        self._menu_open = False
        self._seeking = False
        self._duration = 0.0
        self._is_fullscreen = False
        self._is_pip = False
        self._in_mini_pip = False
        self._screen_locked = False
        self._is_active_view = False
        self._cursor_hidden = False
        self._autoplay_next = True
        self._raw_title = "No video loaded"
        self._last_cursor_pos = QPoint(-1, -1)
        self._hwdec_current = "auto-safe"

        # Overlay widgets (created in attach_overlays)
        self._back_btn: QPushButton | None = None
        self._title_label: QLabel | None = None
        self._autoplay_btn: QPushButton | None = None
        self._queue_btn: QPushButton | None = None
        self._open_btn: QPushButton | None = None
        self._hw_btn: QPushButton | None = None
        self._sleep_btn: QPushButton | None = None
        self._pip_btn: QPushButton | None = None
        self._lock_btn: QPushButton | None = None
        self._pip_close_btn: QPushButton | None = None
        self._mini_pip_play_btn: VectorIconButton | None = None
        self._mini_pip_title_lbl: QLabel | None = None
        self._mini_pip_expand_btn: VectorIconButton | None = None
        self._mini_pip_close_btn: QPushButton | None = None
        self._unlock_btn: QPushButton | None = None
        self._prev_btn: VectorIconButton | None = None
        self._play_btn: VectorIconButton | None = None
        self._next_btn: VectorIconButton | None = None
        self._seek_slider: SeekSlider | None = None
        self._time_label: QLabel | None = None
        self._loop_btn: QPushButton | None = None
        self._ab_btn: QPushButton | None = None
        self._frame_btn: VectorIconButton | None = None
        self._speed_btn: QPushButton | None = None
        self._aspect_btn: QPushButton | None = None
        self._chapters_btn: QPushButton | None = None
        self._skip_intro_btn: QPushButton | None = None
        self._bookmark_btn: QPushButton | None = None
        self._pic_btn: QPushButton | None = None
        self._eq_btn: QPushButton | None = None
        self._audio_btn: QPushButton | None = None
        self._sub_btn: QPushButton | None = None
        self._mute_btn: VectorIconButton | None = None
        self._volume_slider: VolumeSlider | None = None
        self._volume_label: QLabel | None = None
        self._fs_btn: VectorIconButton | None = None

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.setInterval(AUTO_HIDE_MS)
        self._auto_hide_timer.timeout.connect(self._on_auto_hide_timeout)

        self._mini_pip_hide_timer = QTimer(self)
        self._mini_pip_hide_timer.setSingleShot(True)
        self._mini_pip_hide_timer.setInterval(AUTO_HIDE_MS)
        self._mini_pip_hide_timer.timeout.connect(self._on_mini_pip_hide_timeout)

        # Lightweight cursor watcher so mouse movement wakes overlays even over native HWND
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(120)
        self._cursor_timer.timeout.connect(self._poll_cursor)

        # Save resume timestamp every 5s during active playback
        self._save_timer = QTimer(self)
        self._save_timer.setInterval(PROGRESS_SAVE_INTERVAL_MS)
        self._save_timer.timeout.connect(self.save_current_progress)

        self._connect_controller()

    @property
    def autoplay_next(self) -> bool:
        return self._autoplay_next

    @property
    def is_screen_locked(self) -> bool:
        return self._screen_locked

    @property
    def is_pip_mode(self) -> bool:
        return self._is_pip

    @property
    def is_mini_pip_mode(self) -> bool:
        return self._in_mini_pip

    @property
    def is_actively_playing(self) -> bool:
        return bool(self.controller.current_path) and not self.controller.is_paused

    @property
    def skip_intro_seconds(self) -> int:
        return self._skip_intro_seconds

    @property
    def stats_overlay_visible(self) -> bool:
        return bool(self._stats_visible and self._stats_overlay is not None and self._stats_overlay.isVisible())

    def set_skip_intro_seconds(self, seconds: int) -> None:
        self._skip_intro_seconds = max(5, min(600, int(seconds)))
        if self._skip_intro_btn is not None:
            self._skip_intro_btn.setText(f"Skip +{self._skip_intro_seconds}s")
            self._skip_intro_btn.setToolTip(
                f"Skip Intro / Jump forward {self._skip_intro_seconds}s (Tab)"
            )

    def set_bookmarks(self, bookmarks: list[BookmarkRecord]) -> None:
        self._bookmarks = list(bookmarks or [])
        if self._seek_slider is not None:
            self._seek_slider.set_bookmarks(self._bookmarks)
        self._update_bookmark_button()

    def _update_bookmark_button(self) -> None:
        if self._bookmark_btn is None:
            return
        count = len(self._bookmarks)
        self._bookmark_btn.setText(f"BM:{count} ▾" if count > 0 else "BM ▾")
        self._bookmark_btn.setProperty("activeState", count > 0)
        self._bookmark_btn.setToolTip(
            f"Scene Bookmarks ({count}) — Ctrl+B to add" if count > 0 else "Scene Bookmarks (Ctrl+B)"
        )
        _repolish(self._bookmark_btn)

    def _update_chapters_button(self) -> None:
        if self._chapters_btn is None:
            return
        has_chapters = bool(self.controller.chapters)
        self._chapters_btn.setVisible(has_chapters and not self._is_pip)
        if has_chapters:
            self._chapters_btn.setText(f"Ch:{len(self.controller.chapters)} ▾")
            self._chapters_btn.setToolTip(
                f"Chapters ({len(self.controller.chapters)}) — PageUp / PageDown"
            )

    def skip_intro(self) -> None:
        if not self.controller.current_path:
            return
        sec = self._skip_intro_seconds
        self.controller.seek_relative(sec)
        self.controller.show_osd(f"Skip Intro (+{sec}s)", 1000)

    def show_speed_hold_pill(self, text: str = "2.0x ▸▸") -> None:
        if self._speed_pill is None:
            return
        self._speed_pill.set_text(text)
        top_offset = (
            TOP_BAR_HEIGHT + OVERLAY_MARGIN + 10
            if self._overlays_visible
            else OVERLAY_MARGIN + 8
        )
        self._speed_pill.show_centered_near_top(self.surface, top_offset=top_offset)

    def hide_speed_hold_pill(self) -> None:
        if self._speed_pill is not None and self._speed_pill.isVisible():
            self._speed_pill.hide()

    def toggle_stats_overlay(self) -> bool:
        if self._stats_overlay is None:
            return False
        if self._stats_visible:
            self.hide_stats_overlay()
            return False
        if not self._is_active_view or self._in_mini_pip:
            return False
        win = self._owner_window or self.window()
        if win is not None and (win.isMinimized() or not win.isVisible()):
            return False
        self._stats_visible = True
        top_offset = (
            TOP_BAR_HEIGHT + OVERLAY_MARGIN + 10
            if self._overlays_visible
            else OVERLAY_MARGIN + 8
        )
        self._stats_overlay.show_at_top_left(
            self.surface,
            left_offset=OVERLAY_MARGIN,
            top_offset=top_offset,
        )
        return True

    def hide_stats_overlay(self) -> None:
        self._stats_visible = False
        if self._stats_overlay is not None:
            self._stats_overlay.hide_overlay()

    def configure_defaults(
        self,
        hwdec_enabled: bool = True,
        autoplay_next: bool = True,
        volume: float = 100.0,
        subtitle_style: SubtitleStyle | None = None,
        video_adjustments: VideoAdjustments | None = None,
        audio_equalizer: AudioEqualizer | None = None,
        audio_normalize: bool = False,
        skip_intro_seconds: int = DEFAULT_SKIP_INTRO_SECONDS,
    ) -> None:
        self._autoplay_next = bool(autoplay_next)
        self.set_skip_intro_seconds(skip_intro_seconds)
        self.controller.configure_defaults(
            hwdec_enabled=hwdec_enabled,
            volume=volume,
            subtitle_style=subtitle_style,
            video_adjustments=video_adjustments,
            audio_equalizer=audio_equalizer,
            audio_normalize=audio_normalize,
        )
        if self._autoplay_btn is not None:
            self._autoplay_btn.setChecked(self._autoplay_next)
        if self._video_popup is not None:
            self._video_popup.set_adjustments(self.controller.video_adjustments, emit_signal=False)
        if self._eq_popup is not None:
            self._eq_popup.set_equalizer(self.controller.audio_equalizer, emit_signal=False)
            self._eq_popup.set_normalize(self.controller.audio_normalize, emit_signal=False)
        self._update_hw_button_label()
        self._update_pic_button()
        self._update_eq_button()
        self._on_volume(volume)

    def attach_overlays(self, main_window: QWidget) -> None:
        """Create floating overlay bars owned by the main window."""
        if self._top_bar is not None:
            return
        self._owner_window = main_window

        # --- Top Bar ---
        top_bar = FloatingOverlayBar(main_window, bar_height=TOP_BAR_HEIGHT)
        top_bar.wheel_volume_step.connect(self._on_wheel_volume)
        top_layout = QHBoxLayout(top_bar.card)
        top_layout.setContentsMargins(10, 6, 10, 6)
        top_layout.setSpacing(6)

        back_btn = self._make_overlay_btn("← Library", "Back to Library")
        back_btn.clicked.connect(self.back_requested.emit)

        title_label = QLabel(self._raw_title)
        title_label.setObjectName("videoTitle")
        title_label.setMinimumWidth(60)
        title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        autoplay_btn = self._make_overlay_btn(
            "Auto-Next",
            "Auto-play next episode when current finishes",
            checkable=True,
            checked=self._autoplay_next,
        )
        autoplay_btn.toggled.connect(self._on_autoplay_toggled)

        queue_btn = self._make_overlay_btn(
            "Queue",
            "Watch Later / Up Next Queue",
        )
        queue_btn.clicked.connect(self.queue_requested.emit)

        open_btn = self._make_overlay_btn("Open", "Open video file (Ctrl+O)")
        open_btn.clicked.connect(self.open_file_requested.emit)

        hw_btn = self._make_overlay_btn(
            "HW",
            "Toggle GPU Hardware Decoding (auto-safe / software)",
            checkable=True,
            checked=self.controller.hwdec_enabled,
        )
        hw_btn.clicked.connect(self._on_hw_toggle)

        sleep_btn = self._make_overlay_btn(
            "Sleep",
            "Sleep Timer (15/30/45/60m, custom, or end of episode)",
        )
        sleep_btn.clicked.connect(self._toggle_sleep_popup)

        pip_btn = self._make_overlay_btn(
            "PiP",
            "Picture-in-Picture / Always-on-Top mini-player (Alt+P)",
        )
        pip_btn.clicked.connect(self.pip_toggle_requested.emit)

        lock_btn = self._make_overlay_btn(
            "Lock",
            "Lock screen controls to prevent accidental clicks/seeks",
        )
        lock_btn.clicked.connect(lambda: self.set_screen_locked(True))

        pip_close_btn = QPushButton("×")
        pip_close_btn.setObjectName("popupCloseBtn")
        pip_close_btn.setFixedSize(24, 24)
        pip_close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        pip_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        pip_close_btn.setToolTip("Close player")
        pip_close_btn.clicked.connect(self.close_window_requested.emit)
        pip_close_btn.setVisible(False)

        chapters_btn = self._make_overlay_btn(
            "Ch ▾",
            "MKV Chapters (PageUp / PageDown)",
        )
        chapters_btn.clicked.connect(self._show_chapters_menu)
        chapters_btn.setVisible(False)

        skip_intro_btn = self._make_overlay_btn(
            f"Skip +{self._skip_intro_seconds}s",
            f"Skip Intro / Jump forward {self._skip_intro_seconds}s (Tab)",
        )
        skip_intro_btn.clicked.connect(self.skip_intro)

        top_layout.addWidget(back_btn)
        top_layout.addWidget(title_label, 1)
        top_layout.addWidget(chapters_btn)
        top_layout.addWidget(skip_intro_btn)
        top_layout.addWidget(autoplay_btn)
        top_layout.addWidget(queue_btn)
        top_layout.addWidget(open_btn)
        top_layout.addWidget(hw_btn)
        top_layout.addWidget(sleep_btn)
        top_layout.addWidget(pip_btn)
        top_layout.addWidget(lock_btn)
        top_layout.addWidget(pip_close_btn)

        # --- Screen Lock Single Unobtrusive Unlock Chip ---
        unlock_bar = FloatingOverlayBar(main_window, bar_height=UNLOCK_BAR_HEIGHT)
        unlock_layout = QHBoxLayout(unlock_bar.card)
        unlock_layout.setContentsMargins(6, 4, 6, 4)
        unlock_layout.setSpacing(0)
        unlock_btn = self._make_overlay_btn(
            "Unlock",
            "Unlock player controls",
        )
        unlock_btn.setProperty("warnState", True)
        unlock_btn.clicked.connect(lambda: self.set_screen_locked(False))
        unlock_layout.addWidget(unlock_btn)
        unlock_bar.setFixedWidth(96)

        # --- In-Window Mini-PiP Compact Hover Bar (Play/Pause, Title, Expand, Close) ---
        mini_pip_bar = FloatingOverlayBar(main_window, bar_height=MINI_PIP_BAR_HEIGHT)
        mini_pip_bar.set_drag_mode("delta")
        mini_pip_bar.drag_delta.connect(self.mini_pip_drag_requested.emit)
        mini_pip_bar.wheel_volume_step.connect(self._on_wheel_volume)
        mini_layout = QHBoxLayout(mini_pip_bar.card)
        mini_layout.setContentsMargins(6, 4, 6, 4)
        mini_layout.setSpacing(6)

        mini_play_btn = self._make_icon_btn("play", "Play / Pause")
        mini_play_btn.clicked.connect(self.controller.toggle_pause)

        mini_title_lbl = QLabel(self._raw_title)
        mini_title_lbl.setObjectName("mutedLabel")
        mini_title_lbl.setMinimumWidth(40)
        mini_title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        mini_expand_btn = self._make_icon_btn("fullscreen", "Expand to full player")
        mini_expand_btn.clicked.connect(self.mini_pip_expand_requested.emit)

        mini_close_btn = QPushButton("×")
        mini_close_btn.setObjectName("popupCloseBtn")
        mini_close_btn.setFixedSize(26, 26)
        mini_close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        mini_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mini_close_btn.setToolTip("Close Mini-PiP (save & stop)")
        mini_close_btn.clicked.connect(self.mini_pip_close_requested.emit)

        mini_layout.addWidget(mini_play_btn)
        mini_layout.addWidget(mini_title_lbl, 1)
        mini_layout.addWidget(mini_expand_btn)
        mini_layout.addWidget(mini_close_btn)

        # --- Bottom Bar ---
        bottom_bar = FloatingOverlayBar(main_window, bar_height=BOTTOM_BAR_HEIGHT)
        bottom_bar.wheel_volume_step.connect(self._on_wheel_volume)
        bottom_outer = QVBoxLayout(bottom_bar.card)
        bottom_outer.setContentsMargins(10, 8, 10, 10)
        bottom_outer.setSpacing(6)
        self._bottom_outer = bottom_outer

        seek_slider = SeekSlider(owner_window=main_window, thumbs_dir=self._thumbs_dir)
        seek_slider.setRange(0, SEEK_SLIDER_MAX)
        seek_slider.setValue(0)
        seek_slider.sliderPressed.connect(self._on_seek_pressed)
        seek_slider.sliderMoved.connect(self._on_seek_moved)
        seek_slider.sliderReleased.connect(self._on_seek_released)
        seek_slider.wheel_volume_step.connect(self._on_wheel_volume)
        bottom_outer.addWidget(seek_slider)

        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(4)

        prev_btn = self._make_icon_btn("prev", "Previous Video (P)")
        prev_btn.clicked.connect(self.prev_requested.emit)

        play_btn = VectorIconButton("play")
        play_btn.setObjectName("playBtn")
        play_btn.setToolTip("Play / Pause (Space)")
        play_btn.clicked.connect(self.controller.toggle_pause)

        next_btn = self._make_icon_btn("next", "Next Video (N)")
        next_btn.clicked.connect(self.next_requested.emit)

        time_label = QLabel("00:00 / 00:00")
        time_label.setObjectName("timeLabel")
        time_label.setMinimumWidth(90)

        loop_btn = self._make_overlay_btn("Loop", "Loop Mode: Off / Single / Folder (L)")
        loop_btn.clicked.connect(self.controller.cycle_loop_mode)

        ab_btn = self._make_overlay_btn("A-B", "A-B Repeat: Set A → Set B → Clear (Shift+L)")
        ab_btn.clicked.connect(self.controller.cycle_ab_loop)

        frame_btn = self._make_icon_btn("frame_step", "Next Frame (E)")
        frame_btn.clicked.connect(self.controller.frame_step)

        speed_btn = self._make_overlay_btn(
            "1.0x ▾",
            "Playback Speed (0.25x–4.0x, pitch corrected)\nShortcuts: [ / ] or - / +, = resets",
        )
        speed_btn.clicked.connect(self._show_speed_menu)

        aspect_btn = self._make_overlay_btn(
            "Aspect ▾",
            "Aspect Ratio (A), Crop (C), and Zoom",
        )
        aspect_btn.clicked.connect(self._show_aspect_menu)

        bookmark_btn = self._make_overlay_btn(
            "BM ▾",
            "Scene Bookmarks (Ctrl+B)",
        )
        bookmark_btn.clicked.connect(self._show_bookmarks_menu)

        pic_btn = self._make_overlay_btn(
            "Pic",
            "Video Picture Adjustments (Brightness, Contrast, Saturation, Gamma, Night Mode)",
        )
        pic_btn.clicked.connect(self._toggle_video_popup)

        eq_btn = self._make_overlay_btn(
            "EQ",
            "Audio Equalizer & Presets (Flat, Movie, Voice Clarity, Bass Boost)",
        )
        eq_btn.clicked.connect(self._toggle_eq_popup)

        audio_btn = self._make_overlay_btn(
            "Audio ▾",
            "Audio Track (B) and Audio Sync Delay (J / K)",
        )
        audio_btn.clicked.connect(self._show_audio_menu)

        sub_btn = self._make_overlay_btn(
            "Sub ▾",
            "Subtitles (V), Dual Sub (Shift+V), Delay (G / H), Styling & OpenSubtitles",
        )
        sub_btn.clicked.connect(self._show_sub_menu)

        mute_btn = self._make_icon_btn("volume", "Mute / Unmute (M)")
        mute_btn.clicked.connect(self.controller.toggle_mute)

        volume_slider = VolumeSlider()
        volume_slider.setFixedWidth(72)
        volume_slider.setToolTip("Volume (0% – 200% Boost)\nUp/Down or Mouse Wheel: ±5%")
        volume_slider.valueChanged.connect(self._on_volume_slider_changed)

        volume_label = QLabel("100%")
        volume_label.setObjectName("timeLabel")
        volume_label.setFixedWidth(34)

        fs_btn = self._make_icon_btn("fullscreen", "Toggle Fullscreen (F / Double-click)")
        fs_btn.clicked.connect(self.fullscreen_toggle_requested.emit)

        controls_row.addWidget(prev_btn)
        controls_row.addWidget(play_btn)
        controls_row.addWidget(next_btn)
        controls_row.addSpacing(2)
        controls_row.addWidget(time_label)
        controls_row.addStretch(1)
        controls_row.addWidget(loop_btn)
        controls_row.addWidget(ab_btn)
        controls_row.addWidget(frame_btn)
        controls_row.addWidget(speed_btn)
        controls_row.addWidget(bookmark_btn)
        controls_row.addWidget(aspect_btn)
        controls_row.addWidget(pic_btn)
        controls_row.addWidget(eq_btn)
        controls_row.addWidget(audio_btn)
        controls_row.addWidget(sub_btn)
        controls_row.addWidget(mute_btn)
        controls_row.addWidget(volume_slider)
        controls_row.addWidget(volume_label)
        controls_row.addWidget(fs_btn)

        bottom_outer.addLayout(controls_row)

        # Upward-opening floating popups owned by main_window (above libmpv HWND)
        video_popup = VideoAdjustmentsPopup(main_window, initial=self.controller.video_adjustments)
        video_popup.adjustments_changed.connect(self._on_video_popup_changed)
        video_popup.closed.connect(self._on_popup_closed)

        eq_popup = AudioEqualizerPopup(
            main_window,
            initial=self.controller.audio_equalizer,
            initial_normalize=self.controller.audio_normalize,
        )
        eq_popup.equalizer_changed.connect(self._on_eq_popup_changed)
        eq_popup.normalize_toggled.connect(self._on_normalize_toggled)
        eq_popup.closed.connect(self._on_popup_closed)

        sleep_popup = SleepTimerPopup(main_window)
        sleep_popup.timer_duration_selected.connect(self.sleep_timer_duration_requested.emit)
        sleep_popup.timer_end_of_episode_selected.connect(self.sleep_timer_end_of_episode_requested.emit)
        sleep_popup.timer_action_changed.connect(self.sleep_timer_action_changed.emit)
        sleep_popup.timer_cancelled.connect(self.sleep_timer_cancel_requested.emit)
        sleep_popup.closed.connect(self._on_popup_closed)

        speed_pill = SpeedHoldPill(main_window)
        stats_overlay = StatsOverlay(main_window, self.controller.get_stats_snapshot)

        self._top_bar = top_bar
        self._bottom_bar = bottom_bar
        self._mini_pip_bar = mini_pip_bar
        self._unlock_bar = unlock_bar
        self._video_popup = video_popup
        self._eq_popup = eq_popup
        self._sleep_popup = sleep_popup
        self._speed_pill = speed_pill
        self._stats_overlay = stats_overlay
        self._back_btn = back_btn
        self._title_label = title_label
        self._autoplay_btn = autoplay_btn
        self._queue_btn = queue_btn
        self._open_btn = open_btn
        self._hw_btn = hw_btn
        self._sleep_btn = sleep_btn
        self._pip_btn = pip_btn
        self._lock_btn = lock_btn
        self._pip_close_btn = pip_close_btn
        self._mini_pip_play_btn = mini_play_btn
        self._mini_pip_title_lbl = mini_title_lbl
        self._mini_pip_expand_btn = mini_expand_btn
        self._mini_pip_close_btn = mini_close_btn
        self._unlock_btn = unlock_btn
        self._prev_btn = prev_btn
        self._play_btn = play_btn
        self._next_btn = next_btn
        self._seek_slider = seek_slider
        self._time_label = time_label
        self._loop_btn = loop_btn
        self._ab_btn = ab_btn
        self._frame_btn = frame_btn
        self._speed_btn = speed_btn
        self._aspect_btn = aspect_btn
        self._chapters_btn = chapters_btn
        self._skip_intro_btn = skip_intro_btn
        self._bookmark_btn = bookmark_btn
        self._pic_btn = pic_btn
        self._eq_btn = eq_btn
        self._audio_btn = audio_btn
        self._sub_btn = sub_btn
        self._mute_btn = mute_btn
        self._volume_slider = volume_slider
        self._volume_label = volume_label
        self._fs_btn = fs_btn

        self._update_hw_button_label()
        self._on_volume(self.controller.volume)
        self._on_loop_mode(self.controller.loop_mode)
        self._on_ab_loop(*self.controller.ab_loop)
        self._on_speed(self.controller.speed)
        self._update_aspect_button()
        self._update_chapters_button()
        self._update_bookmark_button()
        self._update_pic_button()
        self._update_eq_button()
        self._update_audio_button()
        self._update_sub_button()

    @staticmethod
    def _make_overlay_btn(
        text: str,
        tooltip: str,
        *,
        checkable: bool = False,
        checked: bool = False,
    ) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName("overlayBtn")
        btn.setToolTip(tooltip)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if checkable:
            btn.setCheckable(True)
            btn.setChecked(checked)
        return btn

    @staticmethod
    def _make_icon_btn(icon_kind: str, tooltip: str) -> VectorIconButton:
        btn = VectorIconButton(icon_kind)
        btn.setObjectName("overlayIconBtn")
        btn.setToolTip(tooltip)
        btn.setFixedSize(28, 28)
        return btn

    def _connect_controller(self) -> None:
        c = self.controller
        c.time_pos_changed.connect(self._on_time_pos)
        c.duration_changed.connect(self._on_duration)
        c.pause_changed.connect(self._on_pause)
        c.volume_changed.connect(self._on_volume)
        c.mute_changed.connect(self._on_mute)
        c.speed_changed.connect(self._on_speed)
        c.hwdec_enabled_changed.connect(self._on_hwdec_enabled_changed)
        c.hwdec_current_changed.connect(self._on_hwdec_current)
        c.aspect_changed.connect(lambda _lbl: self._update_aspect_button())
        c.crop_changed.connect(lambda _lbl: self._update_aspect_button())
        c.zoom_changed.connect(lambda _z: self._update_aspect_button())
        c.video_adjustments_changed.connect(self._on_video_adjustments_changed)
        c.audio_equalizer_changed.connect(self._on_audio_equalizer_changed)
        c.audio_normalize_changed.connect(lambda _en: self._update_eq_button())
        c.chapters_changed.connect(self._on_chapters_changed)
        c.chapter_index_changed.connect(lambda _idx: self._update_chapters_button())
        c.user_audio_lang_changed.connect(self.user_audio_lang_changed.emit)
        c.user_sub_lang_changed.connect(self.user_sub_lang_changed.emit)
        c.user_speed_changed.connect(self.user_speed_changed.emit)
        c.loop_mode_changed.connect(self._on_loop_mode)
        c.ab_loop_changed.connect(self._on_ab_loop)
        c.tracks_changed.connect(self._on_tracks_changed)
        c.audio_delay_changed.connect(self._on_audio_delay_changed)
        c.sub_delay_changed.connect(self._on_sub_delay_changed)
        c.file_loaded.connect(self._on_file_loaded)
        c.vo_configured.connect(self._on_vo_configured, Qt.ConnectionType.QueuedConnection)
        c.eof_reached.connect(self._on_eof_reached)
        c.error_occurred.connect(self.error_occurred.emit)

        self.surface.clicked.connect(self._on_surface_clicked)
        self.surface.double_clicked.connect(self._on_surface_double_clicked)
        self.surface.wheel_scrolled.connect(self._on_wheel_volume)
        self.surface.mouse_moved.connect(self._on_surface_mouse_moved)
        self.surface.drag_delta.connect(self.mini_pip_drag_requested.emit)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def set_title(self, text: str, *, tooltip: str | None = None) -> None:
        self._raw_title = text
        self._title_tooltip = tooltip if tooltip is not None else text
        self._update_elided_title()

    def set_playlist_nav_state(self, has_prev: bool, has_next: bool) -> None:
        if self._prev_btn is not None:
            self._prev_btn.setEnabled(has_prev)
        if self._next_btn is not None:
            self._next_btn.setEnabled(has_next)

    def update_queue_count(self, count: int) -> None:
        if self._queue_btn is not None:
            self._queue_btn.setText(f"Q:{count}" if count > 0 else "Queue")
            self._queue_btn.setProperty("activeState", count > 0)
            self._queue_btn.setToolTip(
                f"Watch Later Queue ({count} queued)" if count > 0 else "Watch Later / Up Next Queue"
            )
            _repolish(self._queue_btn)

    def ensure_initialized(self) -> None:
        if not self.controller.is_initialized:
            self.controller.initialize(int(self.surface.winId()))
            self.surface.disable_embedded_input()
            QTimer.singleShot(200, self.surface.disable_embedded_input)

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
        # Flush resume timestamp for previously playing video before switching
        self.save_current_progress()
        self.ensure_initialized()
        self.set_title(format_display_filename(path), tooltip=Path(path).name)
        self._duration = 0.0
        self._bookmarks = []
        if self._seek_slider is not None:
            self._seek_slider.set_media_source(path, 0.0)
            self._seek_slider.set_ab_markers(None, None)
            self._seek_slider.set_chapters([])
            self._seek_slider.set_bookmarks([])
        self._update_bookmark_button()
        self._update_chapters_button()
        self.controller.load_file(
            path,
            start_seconds=start_seconds,
            audio_delay_ms=audio_delay_ms,
            sub_delay_ms=sub_delay_ms,
            pref_audio_lang=pref_audio_lang,
            pref_sub_lang=pref_sub_lang,
            pref_speed=pref_speed,
        )
        self._update_audio_button()
        self._update_sub_button()
        self._save_timer.start()
        self.show_overlays()

    def load_external_subtitle(self, path: str, select: bool = True) -> bool:
        """Load an external subtitle file onto the currently playing video."""
        cur = self.controller.current_path
        if not cur:
            return False
        lang = guess_subtitle_lang(cur, path)
        ok = self.controller.add_external_subtitle(path, select=select, lang=lang, show_osd=True)
        self.show_overlays()
        return ok

    def save_current_progress(self) -> None:
        path = self.controller.current_path
        if not path:
            return
        pos_ms = int(max(0.0, self.controller.time_pos) * 1000)
        dur_ms = int(max(0.0, self.controller.duration or self._duration) * 1000)
        if pos_ms > 0 or dur_ms > 0:
            self.progress_save_requested.emit(path, pos_ms, dur_ms)

    def stop_and_clear(self) -> None:
        self._save_timer.stop()
        self.hide_speed_hold_pill()
        self.hide_stats_overlay()
        self.controller.stop()
        self._duration = 0.0
        self._bookmarks = []
        self.set_title("No video loaded")
        if self._time_label is not None:
            self._time_label.setText("00:00 / 00:00")
        if self._seek_slider is not None:
            self._seek_slider.set_media_source(None, 0.0)
            self._seek_slider.set_ab_markers(None, None)
            self._seek_slider.set_chapters([])
            self._seek_slider.set_bookmarks([])
            self._seek_slider.blockSignals(True)
            self._seek_slider.setValue(0)
            self._seek_slider.blockSignals(False)
        self._update_bookmark_button()
        self._update_chapters_button()

    def set_active(self, active: bool) -> None:
        self._is_active_view = active
        if active:
            self._last_cursor_pos = QCursor.pos()
            self._cursor_timer.start()
            if self.controller.current_path:
                self._save_timer.start()
            self.show_overlays()
        else:
            self.save_current_progress()
            self._save_timer.stop()
            self.hide_speed_hold_pill()
            self.hide_stats_overlay()
            if not self._in_mini_pip:
                self._cursor_timer.stop()
            self._auto_hide_timer.stop()
            self.surface.cancel_pending_click()
            self.hide_overlays(force=True)

    def set_mini_pip_mode(self, enabled: bool) -> None:
        """Toggle in-window bottom-right Mini-PiP presentation without reparenting the HWND."""
        enabled = bool(enabled)
        if enabled == self._in_mini_pip:
            if enabled:
                self.sync_overlay_geometry()
                self._show_mini_pip_bar(auto_hide=True)
            return
        self._in_mini_pip = enabled
        self.close_active_popup()
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()
        self.surface.cancel_pending_click()
        outer = self.layout()
        if enabled:
            self._is_active_view = False
            self._auto_hide_timer.stop()
            self.hide_speed_hold_pill()
            self.hide_stats_overlay()
            self.hide_overlays(force=True)
            self._set_cursor_hidden(False)
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setStyleSheet("PlayerView { border: 2px solid #1E88E5; background-color: #0B0D11; }")
            if outer is not None:
                outer.setContentsMargins(2, 2, 2, 2)
            self.surface.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.surface.set_drag_enabled(True)
            if self._mini_pip_play_btn is not None:
                self._mini_pip_play_btn.set_icon_kind(
                    "play" if self.controller.is_paused else "pause"
                )
            self._last_cursor_pos = QCursor.pos()
            if self.controller.current_path:
                self._save_timer.start()
            self._cursor_timer.start()
            self.surface.disable_embedded_input()
            self._update_elided_title()
            self.sync_overlay_geometry()
            self._show_mini_pip_bar(auto_hide=True)
        else:
            self._mini_pip_hide_timer.stop()
            if self._mini_pip_bar is not None:
                self._mini_pip_bar.hide()
            self._mini_pip_bar_visible = False
            self.surface.set_drag_enabled(False)
            self.surface.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            if outer is not None:
                outer.setContentsMargins(0, 0, 0, 0)
            self.setStyleSheet("")
            if not self._is_active_view:
                self._cursor_timer.stop()
            self.surface.disable_embedded_input()

    def set_fullscreen_state(self, is_fullscreen: bool) -> None:
        self._is_fullscreen = is_fullscreen
        if not is_fullscreen:
            self._set_cursor_hidden(False)
        elif not self._overlays_visible and not self._unlock_visible and not self._menu_open:
            self._set_cursor_hidden(True)
        if self._fs_btn is not None:
            self._fs_btn.set_icon_kind("exit_fullscreen" if is_fullscreen else "fullscreen")
            self._fs_btn.setToolTip(
                "Exit Fullscreen (F / Esc / Double-click)"
                if is_fullscreen
                else "Toggle Fullscreen (F / Double-click)"
            )
        self.sync_overlay_geometry()
        self.surface.disable_embedded_input()

    def set_pip_mode(self, enabled: bool) -> None:
        """Toggle compact draggable Picture-in-Picture overlay layout."""
        enabled = bool(enabled)
        self._is_pip = enabled
        self.close_active_popup()
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()

        if self._top_bar is not None:
            self._top_bar.set_bar_height(PIP_TOP_BAR_HEIGHT if enabled else TOP_BAR_HEIGHT)
            self._top_bar.set_drag_enabled(enabled)
        if self._bottom_bar is not None:
            self._bottom_bar.set_bar_height(PIP_BOTTOM_BAR_HEIGHT if enabled else BOTTOM_BAR_HEIGHT)
        if hasattr(self, "_bottom_outer") and self._bottom_outer is not None:
            if enabled:
                self._bottom_outer.setContentsMargins(10, 5, 10, 7)
                self._bottom_outer.setSpacing(4)
            else:
                self._bottom_outer.setContentsMargins(10, 8, 10, 10)
                self._bottom_outer.setSpacing(6)

        # Top bar compact vs full controls
        for w in (
            self._back_btn,
            self._chapters_btn,
            self._skip_intro_btn,
            self._autoplay_btn,
            self._queue_btn,
            self._open_btn,
            self._hw_btn,
            self._sleep_btn,
            self._lock_btn,
        ):
            if w is not None:
                w.setVisible(not enabled)
        if not enabled:
            self._update_chapters_button()
        if self._pip_close_btn is not None:
            self._pip_close_btn.setVisible(enabled)
        if self._pip_btn is not None:
            self._pip_btn.setText("Expand" if enabled else "PiP")
            self._pip_btn.setProperty("activeState", enabled)
            self._pip_btn.setToolTip(
                "Return to normal window (Alt+P / Esc)"
                if enabled
                else "Picture-in-Picture / Always-on-Top mini-player (Alt+P)"
            )
            _repolish(self._pip_btn)

        # Bottom bar compact vs full controls (SeekSlider, Play/Pause, time, Mute stay visible)
        desktop_only = (
            self._prev_btn,
            self._next_btn,
            self._loop_btn,
            self._ab_btn,
            self._frame_btn,
            self._speed_btn,
            self._bookmark_btn,
            self._aspect_btn,
            self._pic_btn,
            self._eq_btn,
            self._audio_btn,
            self._sub_btn,
            self._volume_slider,
            self._volume_label,
            self._fs_btn,
        )
        for w in desktop_only:
            if w is not None:
                w.setVisible(not enabled)

        self.sync_overlay_geometry()
        self.surface.disable_embedded_input()
        if self._is_active_view:
            self.show_overlays()
        self.raise_overlays()

    def set_screen_locked(self, locked: bool) -> None:
        """Lock/unlock accidental player interactions, showing a single unlock chip on hover."""
        locked = bool(locked)
        if locked == self._screen_locked:
            return
        self._screen_locked = locked
        if locked:
            self.close_active_popup()
            if self._seek_slider is not None:
                self._seek_slider.hide_preview()
            if self._top_bar is not None:
                self._top_bar.hide()
            if self._bottom_bar is not None:
                self._bottom_bar.hide()
            self._overlays_visible = False
            self._show_unlock_chip()
        else:
            if self._unlock_bar is not None:
                self._unlock_bar.hide()
            self._unlock_visible = False
            if self._is_active_view:
                self.show_overlays()
        self.screen_lock_changed.emit(locked)

    def update_sleep_timer_ui(
        self,
        *,
        active: bool,
        button_label: str,
        badge_text: str,
        status_text: str,
        action: str = "pause",
        active_minutes: int | None = None,
        end_of_episode: bool = False,
    ) -> None:
        if self._sleep_btn is not None:
            self._sleep_btn.setText(button_label)
            self._sleep_btn.setProperty("warnState", active)
            self._sleep_btn.setToolTip(status_text if active else "Sleep Timer")
            _repolish(self._sleep_btn)
        if self._sleep_popup is not None:
            self._sleep_popup.update_state(
                active=active,
                badge_text=badge_text,
                status_text=status_text,
                action=action,
                active_minutes=active_minutes,
                end_of_episode=end_of_episode,
            )

    def _all_overlay_windows(self) -> list[QWidget]:
        windows: list[QWidget] = []
        for win in (
            self._top_bar,
            self._bottom_bar,
            self._mini_pip_bar,
            self._unlock_bar,
            self._video_popup,
            self._eq_popup,
            self._sleep_popup,
            self._speed_pill,
            self._stats_overlay,
        ):
            if win is not None:
                windows.append(win)
        if self._seek_slider is not None:
            windows.append(self._seek_slider.preview_popup)
        return windows

    # ------------------------------------------------------------------
    # Synchronized Frameless Overlay Positioning & Z-Order
    # ------------------------------------------------------------------
    def sync_overlay_geometry(self) -> None:
        if self._top_bar is None or self._bottom_bar is None:
            return
        if not self.isVisible():
            return

        if self._in_mini_pip:
            if self._mini_pip_bar is None:
                return
            top_left = self.surface.mapToGlobal(QPoint(0, 0))
            inset = 8
            bar_w = max(180, self.surface.width() - inset * 2)
            mini_rect = QRect(
                top_left.x() + inset,
                top_left.y() + self.surface.height() - self._mini_pip_bar.bar_height - inset,
                bar_w,
                self._mini_pip_bar.bar_height,
            )
            if self._mini_pip_bar.geometry() != mini_rect:
                self._mini_pip_bar.setGeometry(mini_rect)
            self._update_elided_title()
            if self._mini_pip_bar_visible:
                self.raise_overlays()
            return

        if not self._is_active_view:
            return

        margin = PIP_OVERLAY_MARGIN if self._is_pip else OVERLAY_MARGIN
        top_left = self.surface.mapToGlobal(QPoint(0, 0))
        width = max(240, self.surface.width() - margin * 2)
        height = self.surface.height()

        top_rect = QRect(
            top_left.x() + margin,
            top_left.y() + margin,
            width,
            self._top_bar.bar_height,
        )
        bot_rect = QRect(
            top_left.x() + margin,
            top_left.y() + height - self._bottom_bar.bar_height - margin,
            width,
            self._bottom_bar.bar_height,
        )

        # Only call setGeometry when changed to eliminate resize/move flicker
        if self._top_bar.geometry() != top_rect:
            self._top_bar.setGeometry(top_rect)
        if self._bottom_bar.geometry() != bot_rect:
            self._bottom_bar.setGeometry(bot_rect)
        if self._unlock_bar is not None:
            unlock_rect = QRect(
                top_left.x() + self.surface.width() - self._unlock_bar.width() - margin,
                top_left.y() + margin,
                self._unlock_bar.width(),
                self._unlock_bar.bar_height,
            )
            if self._unlock_bar.geometry() != unlock_rect:
                self._unlock_bar.setGeometry(unlock_rect)

        self._update_elided_title()
        if self._active_popup is not None and self._active_popup.isVisible():
            self._active_popup.reposition()
        if self._stats_visible and self._stats_overlay is not None and self._stats_overlay.isVisible():
            top_off = (
                TOP_BAR_HEIGHT + OVERLAY_MARGIN + 10
                if self._overlays_visible
                else OVERLAY_MARGIN + 8
            )
            self._stats_overlay.reposition(self.surface, left_offset=OVERLAY_MARGIN, top_offset=top_off)
        if self._speed_pill is not None and self._speed_pill.isVisible():
            top_off = (
                TOP_BAR_HEIGHT + OVERLAY_MARGIN + 10
                if self._overlays_visible
                else OVERLAY_MARGIN + 8
            )
            self._speed_pill.show_centered_near_top(self.surface, top_offset=top_off)
        if self._overlays_visible or self._unlock_visible:
            self.raise_overlays()

    def raise_overlays(self) -> None:
        if self._owner_window is None:
            return
        owner_hwnd = int(self._owner_window.winId())
        for win in self._all_overlay_windows():
            if win.isVisible():
                ensure_overlay_zorder(int(win.winId()), owner_hwnd)

    def has_active_popup_or_overlay(self) -> bool:
        """Return True if any floating bar, unlock chip, menu, or popup is active/open."""
        if (
            self._menu_open
            or QApplication.activePopupWidget() is not None
            or QApplication.activeModalWidget() is not None
        ):
            return True
        for win in self._all_overlay_windows():
            if win.isVisible() and win.isActiveWindow():
                return True
        return False

    def close_active_popup(self) -> bool:
        """Close the currently open Video/EQ/Sleep popup if visible; return True if one closed."""
        if self._active_popup is not None and self._active_popup.isVisible():
            self._active_popup.dismiss()
            return True
        return False

    def _set_cursor_hidden(self, hidden: bool) -> None:
        want_hidden = bool(
            hidden
            and self._is_fullscreen
            and self._is_active_view
            and not self._is_pip
            and not self._menu_open
        )
        if want_hidden == self._cursor_hidden and (
            self.surface.cursor().shape() == (
                Qt.CursorShape.BlankCursor if want_hidden else Qt.CursorShape.ArrowCursor
            )
        ):
            return
        self._cursor_hidden = want_hidden
        cursor_shape = Qt.CursorShape.BlankCursor if want_hidden else Qt.CursorShape.ArrowCursor
        self.surface.setCursor(cursor_shape)
        self.setCursor(cursor_shape)

    def _show_unlock_chip(self) -> None:
        if self._unlock_bar is None or not self._is_active_view:
            return
        win = self._owner_window or self.window()
        if win is not None and (win.isMinimized() or not win.isVisible()):
            return
        self._set_cursor_hidden(False)
        self.sync_overlay_geometry()
        if not self._unlock_visible:
            self._unlock_bar.show()
            self._unlock_visible = True
            self.raise_overlays()
        self._auto_hide_timer.start()

    def show_overlays(self) -> None:
        if self._top_bar is None or self._bottom_bar is None or not self._is_active_view:
            return
        win = self._owner_window or self.window()
        if win is not None and (win.isMinimized() or not win.isVisible()):
            return
        if self._screen_locked:
            self._show_unlock_chip()
            return
        self._set_cursor_hidden(False)
        self.sync_overlay_geometry()
        if not self._overlays_visible:
            self._top_bar.show()
            self._bottom_bar.show()
            self._overlays_visible = True
            self.raise_overlays()
        self._restart_auto_hide()

    def _show_mini_pip_bar(self, *, auto_hide: bool = False) -> None:
        if self._mini_pip_bar is None or not self._in_mini_pip or not self.isVisible():
            return
        win = self._owner_window or self.window()
        if win is not None and (win.isMinimized() or not win.isVisible()):
            return
        self.sync_overlay_geometry()
        if not self._mini_pip_bar_visible:
            self._mini_pip_bar.show()
            self._mini_pip_bar_visible = True
            self.raise_overlays()
        if auto_hide:
            self._mini_pip_hide_timer.start()
        else:
            self._mini_pip_hide_timer.stop()

    def _hide_mini_pip_bar(self) -> None:
        self._mini_pip_hide_timer.stop()
        if self._mini_pip_bar is not None:
            self._mini_pip_bar.hide()
        self._mini_pip_bar_visible = False

    def _is_cursor_over_mini_pip(self, global_pos: QPoint) -> bool:
        if not self._in_mini_pip or not self.isVisible():
            return False
        surf_rect = QRect(self.surface.mapToGlobal(QPoint(0, 0)), self.surface.size())
        if surf_rect.contains(global_pos):
            return True
        if (
            self._mini_pip_bar is not None
            and self._mini_pip_bar.isVisible()
            and self._mini_pip_bar.frameGeometry().contains(global_pos)
        ):
            return True
        return False

    def _on_mini_pip_hide_timeout(self) -> None:
        if not self._in_mini_pip:
            return
        if self._is_cursor_over_mini_pip(QCursor.pos()):
            self._mini_pip_hide_timer.start()
            return
        self._hide_mini_pip_bar()

    def hide_overlays(self, force: bool = False) -> None:
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()
        if not force and self._menu_open:
            return
        self._auto_hide_timer.stop()
        self._mini_pip_hide_timer.stop()
        if force and self._active_popup is not None and self._active_popup.isVisible():
            self._active_popup.hide()
            self._active_popup = None
            self._menu_open = False
        if self._top_bar is not None:
            self._top_bar.hide()
        if self._bottom_bar is not None:
            self._bottom_bar.hide()
        if self._mini_pip_bar is not None:
            self._mini_pip_bar.hide()
        if self._unlock_bar is not None:
            self._unlock_bar.hide()
        self._overlays_visible = False
        self._mini_pip_bar_visible = False
        self._unlock_visible = False
        if force or not self._is_fullscreen or not self._is_active_view:
            self._set_cursor_hidden(False)
        else:
            self._set_cursor_hidden(True)

    def _on_surface_clicked(self) -> None:
        if self._in_mini_pip:
            if self._mini_pip_bar_visible:
                self._hide_mini_pip_bar()
            else:
                self._show_mini_pip_bar(auto_hide=True)
            return
        if self._screen_locked:
            self._show_unlock_chip()
            return
        if self.close_active_popup():
            self.show_overlays()
            return
        if self._overlays_visible:
            self.hide_overlays()
        else:
            self.show_overlays()

    def _on_surface_double_clicked(self) -> None:
        if self._in_mini_pip:
            self.mini_pip_expand_requested.emit()
            return
        if self._screen_locked:
            self._show_unlock_chip()
            return
        self.fullscreen_toggle_requested.emit()

    def _on_surface_mouse_moved(self) -> None:
        if self._in_mini_pip:
            win = self._owner_window or self.window()
            if win is None or (win.isActiveWindow() and not win.isMinimized()):
                self._show_mini_pip_bar(auto_hide=True)
            return
        if not self._is_active_view or self._menu_open:
            return
        if (
            QApplication.activePopupWidget() is not None
            or QApplication.activeModalWidget() is not None
        ):
            return
        win = self._owner_window or self.window()
        if not self._is_pip and win is not None and not win.isActiveWindow():
            return
        pos = QCursor.pos()
        if pos == self._last_cursor_pos and (self._overlays_visible or self._unlock_visible):
            return
        self._last_cursor_pos = pos
        self.show_overlays()

    def _update_elided_title(self) -> None:
        if self._title_label is not None:
            avail = max(48, self._title_label.width())
            metrics = QFontMetrics(self._title_label.font())
            elided = metrics.elidedText(self._raw_title, Qt.TextElideMode.ElideMiddle, avail)
            self._title_label.setText(elided)
            self._title_label.setToolTip(getattr(self, "_title_tooltip", self._raw_title))
        if self._mini_pip_title_lbl is not None:
            avail_m = max(36, self._mini_pip_title_lbl.width())
            metrics_m = QFontMetrics(self._mini_pip_title_lbl.font())
            elided_m = metrics_m.elidedText(self._raw_title, Qt.TextElideMode.ElideMiddle, avail_m)
            self._mini_pip_title_lbl.setText(elided_m)
            self._mini_pip_title_lbl.setToolTip(getattr(self, "_title_tooltip", self._raw_title))

    def _restart_auto_hide(self) -> None:
        if self._screen_locked:
            self._auto_hide_timer.start()
        elif not self.controller.is_paused and not self._menu_open:
            self._auto_hide_timer.start()
        else:
            self._auto_hide_timer.stop()

    def _is_cursor_over_controls(self, global_pos: QPoint) -> bool:
        if self._screen_locked:
            return bool(
                self._unlock_bar is not None
                and self._unlock_bar.isVisible()
                and self._unlock_bar.frameGeometry().contains(global_pos)
            )
        if self._seeking or self._menu_open:
            return True
        if self._volume_slider is not None and self._volume_slider.isSliderDown():
            return True
        if QApplication.activePopupWidget() is not None:
            return True
        for bar in (self._top_bar, self._bottom_bar, self._active_popup):
            if bar is not None and bar.isVisible() and bar.frameGeometry().contains(global_pos):
                return True
        return False

    def _on_auto_hide_timeout(self) -> None:
        if not self._is_active_view:
            return
        if not self._screen_locked and (self.controller.is_paused or self._menu_open):
            return
        if self._is_cursor_over_controls(QCursor.pos()):
            self._auto_hide_timer.start()
            return
        self.hide_overlays()

    def _poll_cursor(self) -> None:
        if not self.isVisible():
            return
        win = self._owner_window or self.window()
        if win is not None and win.isMinimized():
            self.hide_speed_hold_pill()
            self.hide_stats_overlay()
            self.hide_overlays(force=True)
            return
        if self._in_mini_pip:
            if win is not None and not win.isActiveWindow():
                self._hide_mini_pip_bar()
                return
            pos = QCursor.pos()
            if self._is_cursor_over_mini_pip(pos):
                self._show_mini_pip_bar(auto_hide=False)
            elif self._mini_pip_bar_visible and not self._mini_pip_hide_timer.isActive():
                self._mini_pip_hide_timer.start()
            return
        if not self._is_active_view:
            return
        # Never hide overlays while a popup menu, Video/EQ popup, or modal dialog belongs to the app
        if (
            self._menu_open
            or QApplication.activePopupWidget() is not None
            or QApplication.activeModalWidget() is not None
        ):
            return
        # Hide overlays if app lost focus completely (e.g. Alt-Tab),
        # while allowing hover-wake on an unfocused Always-on-Top PiP mini-player.
        pos = QCursor.pos()
        surface_rect = QRect(self.surface.mapToGlobal(QPoint(0, 0)), self.surface.size())
        if win is not None and not win.isActiveWindow():
            if not self._is_pip:
                if not self.has_active_popup_or_overlay():
                    self.hide_overlays()
                    return
            elif not surface_rect.contains(pos) and not self._is_cursor_over_controls(pos):
                if self._overlays_visible and not self.controller.is_paused:
                    self.hide_overlays()
                return

        if pos != self._last_cursor_pos:
            self._last_cursor_pos = pos
            if surface_rect.contains(pos):
                self.show_overlays()

    # ------------------------------------------------------------------
    # Floating Popups (Video Picture Adjustments, Audio EQ, Sleep Timer)
    # ------------------------------------------------------------------
    def _toggle_popup(
        self,
        popup: OverlayPopup | None,
        button: QPushButton | None,
        *,
        direction: str = "above",
    ) -> None:
        if popup is None or button is None or self._screen_locked:
            return
        if self._active_popup is popup and popup.isVisible():
            popup.dismiss()
            return
        if self._active_popup is not None and self._active_popup.isVisible():
            self._active_popup.hide()
            self._active_popup = None
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()
        self.show_overlays()
        self._active_popup = popup
        self._menu_open = True
        self._auto_hide_timer.stop()
        if direction == "below":
            popup.open_below(button)
        else:
            popup.open_above(button)

    def _toggle_video_popup(self) -> None:
        if self._video_popup is not None:
            self._video_popup.set_adjustments(self.controller.video_adjustments, emit_signal=False)
        self._toggle_popup(self._video_popup, self._pic_btn, direction="above")

    def _toggle_eq_popup(self) -> None:
        if self._eq_popup is not None:
            self._eq_popup.set_equalizer(self.controller.audio_equalizer, emit_signal=False)
            self._eq_popup.set_normalize(self.controller.audio_normalize, emit_signal=False)
        self._toggle_popup(self._eq_popup, self._eq_btn, direction="above")

    def _toggle_sleep_popup(self) -> None:
        self._toggle_popup(self._sleep_popup, self._sleep_btn, direction="below")

    def _on_popup_closed(self) -> None:
        if self._active_popup is None or not self._active_popup.isVisible():
            self._active_popup = None
            self._menu_open = False
            self._restart_auto_hide()

    def _on_video_popup_changed(self, adj: VideoAdjustments) -> None:
        self.controller.set_video_adjustments(adj, show_osd=False)
        self.video_adjustments_setting_changed.emit(adj)

    def _on_eq_popup_changed(self, eq: AudioEqualizer) -> None:
        self.controller.set_audio_equalizer(eq, show_osd=False)
        self.audio_equalizer_setting_changed.emit(eq)

    def _on_normalize_toggled(self, enabled: bool) -> None:
        self.controller.set_audio_normalize(enabled, show_osd=True)
        self.audio_normalize_setting_changed.emit(bool(enabled))

    def _on_chapters_changed(self, chapters: list) -> None:
        if self._seek_slider is not None:
            self._seek_slider.set_chapters(chapters)
        self._update_chapters_button()

    def _show_chapters_menu(self) -> None:
        chapters = self.controller.chapters
        if not chapters:
            return
        menu = QMenu(self._owner_window or self)
        prev_act = menu.addAction("Previous Chapter   PageUp")
        prev_act.triggered.connect(self.controller.prev_chapter)
        next_act = menu.addAction("Next Chapter   PageDown")
        next_act.triggered.connect(self.controller.next_chapter)
        menu.addSeparator()

        group = QActionGroup(menu)
        group.setExclusive(True)
        cur_idx = self.controller.current_chapter
        for idx, ch in enumerate(chapters):
            t_str = format_time(float(ch.get("time", 0.0)))
            title = str(ch.get("title") or f"Chapter {idx + 1}")
            act = QAction(f"{t_str} — {title}", menu)
            act.setCheckable(True)
            act.setChecked(idx == cur_idx)
            act.triggered.connect(lambda _c, i=idx: self.controller.seek_chapter(i))
            group.addAction(act)
            menu.addAction(act)

        self._exec_menu_above(self._chapters_btn, menu)

    def default_bookmark_label(self) -> str:
        pos = max(0.0, self.controller.time_pos)
        ch = self.controller.chapter_at_time(pos)
        if ch is not None and str(ch.get("title") or "").strip():
            return f"{str(ch['title']).strip()} ({format_time(pos)})"
        return format_time(pos)

    def prompt_add_bookmark(self) -> None:
        cur_path = self.controller.current_path
        if not cur_path:
            return
        from PySide6.QtWidgets import QInputDialog  # noqa: PLC0415

        default_label = self.default_bookmark_label()
        pos_ms = int(max(0.0, self.controller.time_pos) * 1000)
        label, ok = QInputDialog.getText(
            self._owner_window or self,
            "Add Bookmark",
            f"Label for bookmark at {format_time(pos_ms / 1000.0)}:",
            text=default_label,
        )
        if not ok:
            return
        final_label = label.strip() or default_label
        self.bookmark_add_requested.emit(cur_path, pos_ms, final_label)
        self.controller.show_osd(f"Bookmarked: {final_label}", 1200)

    def _show_bookmarks_menu(self) -> None:
        menu = QMenu(self._owner_window or self)
        pos_str = format_time(max(0.0, self.controller.time_pos))
        add_act = menu.addAction(f"Add Bookmark at {pos_str}…   Ctrl+B")
        add_act.setEnabled(self.controller.current_path is not None)
        add_act.triggered.connect(self.prompt_add_bookmark)
        menu.addSeparator()

        if self._bookmarks:
            for bm in self._bookmarks:
                t_sec = bm.position_ms / 1000.0
                label = bm.label.strip() or format_time(t_sec)
                act = menu.addAction(f"★ {format_time(t_sec)} — {label}")
                act.triggered.connect(
                    lambda _c, sec=t_sec: self.controller.seek_absolute(sec)
                )
            menu.addSeparator()
            del_menu = menu.addMenu("Delete Bookmark")
            for bm in self._bookmarks:
                t_sec = bm.position_ms / 1000.0
                label = bm.label.strip() or format_time(t_sec)
                dact = del_menu.addAction(f"Delete: {format_time(t_sec)} — {label}")
                dact.triggered.connect(
                    lambda _c, bid=bm.id: self.bookmark_delete_requested.emit(bid)
                )
            clear_act = menu.addAction("Clear All Bookmarks")
            clear_act.triggered.connect(
                lambda: self.bookmarks_clear_requested.emit(self.controller.current_path or "")
            )
        else:
            empty_act = menu.addAction("No bookmarks for this video")
            empty_act.setEnabled(False)

        self._exec_menu_above(self._bookmark_btn, menu)

    # ------------------------------------------------------------------
    # Popup Menus (Speed, Aspect/Crop/Zoom, Audio Tracks & Delay)
    # ------------------------------------------------------------------
    def _exec_menu_above(self, button: QPushButton | None, menu: QMenu) -> None:
        if button is None:
            return
        self.close_active_popup()
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()
        self._menu_open = True
        self._auto_hide_timer.stop()
        try:
            hint = menu.sizeHint()
            anchor = button.mapToGlobal(QPoint(0, -hint.height() - 6))
            # Clamp inside screen bounds horizontally/vertically
            screen = QApplication.screenAt(button.mapToGlobal(QPoint(0, 0)))
            if screen is not None:
                avail = screen.availableGeometry()
                x = max(avail.left() + 6, min(anchor.x(), avail.right() - hint.width() - 6))
                y = max(avail.top() + 6, min(anchor.y(), avail.bottom() - hint.height() - 6))
                anchor = QPoint(x, y)
            menu.exec(anchor)
        finally:
            self._menu_open = False
            self._restart_auto_hide()

    def _show_speed_menu(self) -> None:
        menu = QMenu(self._owner_window or self)
        dec_act = menu.addAction(f"Slower (-{SPEED_STEP:g}x)   [")
        dec_act.triggered.connect(lambda: self.controller.adjust_speed(-SPEED_STEP))
        inc_act = menu.addAction(f"Faster (+{SPEED_STEP:g}x)   ]")
        inc_act.triggered.connect(lambda: self.controller.adjust_speed(SPEED_STEP))
        reset_act = menu.addAction("Reset to 1.0x   =")
        reset_act.triggered.connect(self.controller.reset_speed)
        menu.addSeparator()

        group = QActionGroup(menu)
        group.setExclusive(True)
        cur_speed = self.controller.speed
        for preset in SPEED_PRESETS:
            act = QAction(format_speed(preset), menu)
            act.setCheckable(True)
            act.setChecked(abs(preset - cur_speed) < 0.01)
            act.triggered.connect(lambda _checked, s=preset: self.controller.set_speed(s))
            group.addAction(act)
            menu.addAction(act)

        self._exec_menu_above(self._speed_btn, menu)

    def _show_aspect_menu(self) -> None:
        menu = QMenu(self._owner_window or self)

        aspect_menu = menu.addMenu(f"Aspect Ratio ({self.controller.aspect_mode})   A")
        aspect_group = QActionGroup(aspect_menu)
        aspect_group.setExclusive(True)
        for label, _val in ASPECT_RATIOS:
            act = QAction(label, aspect_menu)
            act.setCheckable(True)
            act.setChecked(self.controller.aspect_mode == label)
            act.triggered.connect(lambda _checked, lbl=label: self.controller.set_aspect_ratio(lbl))
            aspect_group.addAction(act)
            aspect_menu.addAction(act)

        crop_menu = menu.addMenu(f"Crop ({self.controller.crop_mode})   C")
        crop_group = QActionGroup(crop_menu)
        crop_group.setExclusive(True)
        for label, _ratio in CROP_RATIOS:
            act = QAction(label, crop_menu)
            act.setCheckable(True)
            act.setChecked(self.controller.crop_mode == label)
            act.triggered.connect(lambda _checked, lbl=label: self.controller.set_crop_mode(lbl))
            crop_group.addAction(act)
            crop_menu.addAction(act)

        zoom_menu = menu.addMenu(f"Zoom ({self.controller.zoom_factor:g}x)")
        zoom_group = QActionGroup(zoom_menu)
        zoom_group.setExclusive(True)
        for factor in ZOOM_LEVELS:
            act = QAction(f"{factor:g}x", zoom_menu)
            act.setCheckable(True)
            act.setChecked(abs(self.controller.zoom_factor - factor) < 0.02)
            act.triggered.connect(lambda _checked, z=factor: self.controller.set_zoom(z))
            zoom_group.addAction(act)
            zoom_menu.addAction(act)

        menu.addSeparator()
        cycle_zoom_act = menu.addAction("Cycle Zoom")
        cycle_zoom_act.triggered.connect(self.controller.cycle_zoom)
        reset_act = menu.addAction("Reset Aspect / Crop / Zoom")
        reset_act.triggered.connect(self.controller.reset_video_geometry)

        self._exec_menu_above(self._aspect_btn, menu)

    def _show_audio_menu(self) -> None:
        menu = QMenu(self._owner_window or self)

        header = menu.addAction("Audio Track   B")
        header.setEnabled(False)

        audio_tracks = self.controller.audio_tracks
        active_aid = self.controller.active_audio_id
        group = QActionGroup(menu)
        group.setExclusive(True)

        disable_act = QAction("Disable Audio", menu)
        disable_act.setCheckable(True)
        disable_act.setChecked(active_aid is None and bool(audio_tracks))
        disable_act.triggered.connect(lambda: self.controller.set_audio_track(None))
        group.addAction(disable_act)
        menu.addAction(disable_act)

        if audio_tracks:
            for track in audio_tracks:
                tid = int(track["id"])
                act = QAction(format_track_label(track), menu)
                act.setCheckable(True)
                act.setChecked(active_aid == tid)
                act.triggered.connect(lambda _checked, track_id=tid: self.controller.set_audio_track(track_id))
                group.addAction(act)
                menu.addAction(act)
        else:
            empty_act = menu.addAction("No audio tracks detected")
            empty_act.setEnabled(False)

        menu.addSeparator()
        delay_ms = self.controller.audio_delay_ms
        delay_hdr = menu.addAction(f"Audio Sync Delay: {format_delay_ms(delay_ms)}")
        delay_hdr.setEnabled(False)

        minus_act = menu.addAction(f"Delay -{DELAY_STEP_MS} ms   J")
        minus_act.triggered.connect(lambda: self.controller.adjust_audio_delay_ms(-DELAY_STEP_MS))
        plus_act = menu.addAction(f"Delay +{DELAY_STEP_MS} ms   K")
        plus_act.triggered.connect(lambda: self.controller.adjust_audio_delay_ms(DELAY_STEP_MS))
        reset_act = menu.addAction("Reset Delay (0 ms)")
        reset_act.setEnabled(delay_ms != 0)
        reset_act.triggered.connect(lambda: self.controller.set_audio_delay_ms(0))

        self._exec_menu_above(self._audio_btn, menu)

    def _show_sub_menu(self) -> None:
        menu = QMenu(self._owner_window or self)

        sub_tracks = self.controller.sub_tracks
        active_sid = self.controller.active_sub_id
        active_sec = self.controller.active_secondary_sub_id

        # Primary subtitle tracks
        primary_hdr = menu.addAction("Primary Subtitle   V")
        primary_hdr.setEnabled(False)

        primary_group = QActionGroup(menu)
        primary_group.setExclusive(True)

        off_act = QAction("Off", menu)
        off_act.setCheckable(True)
        off_act.setChecked(active_sid is None)
        off_act.triggered.connect(lambda: self.controller.set_sub_track(None))
        primary_group.addAction(off_act)
        menu.addAction(off_act)

        if sub_tracks:
            for track in sub_tracks:
                tid = int(track["id"])
                act = QAction(format_track_label(track), menu)
                act.setCheckable(True)
                act.setChecked(active_sid == tid)
                act.triggered.connect(
                    lambda _checked, track_id=tid: self.controller.set_sub_track(track_id)
                )
                primary_group.addAction(act)
                menu.addAction(act)
        else:
            empty_act = menu.addAction("No subtitle tracks loaded")
            empty_act.setEnabled(False)

        # Secondary (dual) subtitle submenu
        sec_menu = menu.addMenu("Secondary Subtitle (Dual)   Shift+V")
        sec_group = QActionGroup(sec_menu)
        sec_group.setExclusive(True)

        sec_off_act = QAction("Off", sec_menu)
        sec_off_act.setCheckable(True)
        sec_off_act.setChecked(active_sec is None)
        sec_off_act.triggered.connect(lambda: self.controller.set_secondary_sub_track(None))
        sec_group.addAction(sec_off_act)
        sec_menu.addAction(sec_off_act)

        if sub_tracks:
            for track in sub_tracks:
                tid = int(track["id"])
                act = QAction(format_track_label(track), sec_menu)
                act.setCheckable(True)
                act.setChecked(active_sec == tid)
                # Prevent selecting identical track as primary when multiple tracks exist
                if len(sub_tracks) > 1 and tid == active_sid:
                    act.setEnabled(False)
                act.triggered.connect(
                    lambda _checked, track_id=tid: self.controller.set_secondary_sub_track(track_id)
                )
                sec_group.addAction(act)
                sec_menu.addAction(act)
        else:
            sec_empty = sec_menu.addAction("No subtitle tracks loaded")
            sec_empty.setEnabled(False)

        # Sync delay controls (G / H)
        menu.addSeparator()
        delay_ms = self.controller.sub_delay_ms
        delay_hdr = menu.addAction(f"Subtitle Sync Delay: {format_delay_ms(delay_ms)}")
        delay_hdr.setEnabled(False)

        minus_act = menu.addAction(f"Delay -{DELAY_STEP_MS} ms   G")
        minus_act.triggered.connect(lambda: self.controller.adjust_sub_delay_ms(-DELAY_STEP_MS))
        plus_act = menu.addAction(f"Delay +{DELAY_STEP_MS} ms   H")
        plus_act.triggered.connect(lambda: self.controller.adjust_sub_delay_ms(DELAY_STEP_MS))
        reset_act = menu.addAction("Reset Delay (0 ms)")
        reset_act.setEnabled(delay_ms != 0)
        reset_act.triggered.connect(lambda: self.controller.set_sub_delay_ms(0))

        # External file, Styling & OpenSubtitles actions
        menu.addSeparator()
        load_act = menu.addAction("Load Subtitle File…")
        load_act.setEnabled(self.controller.current_path is not None)
        load_act.triggered.connect(self.load_subtitle_file_requested.emit)

        style_act = menu.addAction("Subtitle Styling & Placement…")
        style_act.triggered.connect(self.subtitle_style_requested.emit)

        online_act = menu.addAction("Search OpenSubtitles…")
        online_act.setEnabled(self.controller.current_path is not None)
        online_act.triggered.connect(self.opensubtitles_requested.emit)

        self._exec_menu_above(self._sub_btn, menu)

    # ------------------------------------------------------------------
    # UI Slot Handlers
    # ------------------------------------------------------------------
    def _on_wheel_volume(self, direction: int) -> None:
        if self._in_mini_pip:
            self.controller.adjust_volume(5.0 if direction > 0 else -5.0)
            self._show_mini_pip_bar(auto_hide=True)
            return
        if self._screen_locked:
            self._show_unlock_chip()
            return
        self.controller.adjust_volume(5.0 if direction > 0 else -5.0)
        self.show_overlays()

    def _on_autoplay_toggled(self, checked: bool) -> None:
        self._autoplay_next = checked
        self.autoplay_setting_changed.emit(checked)
        self.controller.show_osd(f"Auto-Play Next: {'On' if checked else 'Off'}", 1000)

    def _on_hw_toggle(self, checked: bool) -> None:
        self.controller.set_hwdec(checked)

    def _on_hwdec_enabled_changed(self, enabled: bool) -> None:
        self.hwdec_setting_changed.emit(enabled)
        self._update_hw_button_label()

    def _update_hw_button_label(self) -> None:
        if self._hw_btn is None:
            return
        if self.controller.hwdec_enabled:
            suffix = (
                f" ({self._hwdec_current})"
                if self._hwdec_current and self._hwdec_current != "no"
                else ""
            )
            self._hw_btn.setText(f"HW{suffix}")
            self._hw_btn.setChecked(True)
        else:
            self._hw_btn.setText("SW")
            self._hw_btn.setChecked(False)

    def _on_seek_pressed(self) -> None:
        self._seeking = True
        self._auto_hide_timer.stop()

    def _on_seek_moved(self, value: int) -> None:
        if self._duration <= 0 or self._seek_slider is None:
            return
        target = (value / SEEK_SLIDER_MAX) * self._duration
        if self._time_label is not None:
            self._time_label.setText(f"{format_time(target)} / {format_time(self._duration)}")

    def _on_seek_released(self) -> None:
        self._seeking = False
        if self._duration > 0 and self._seek_slider is not None:
            target = (self._seek_slider.value() / SEEK_SLIDER_MAX) * self._duration
            self.controller.seek_absolute(target)
        self._restart_auto_hide()

    def _on_volume_slider_changed(self, value: int) -> None:
        self.controller.set_volume(float(value), show_osd=False)
        self._update_volume_label(value)
        self.volume_setting_changed.emit(float(value))

    def _update_volume_label(self, vol_int: int) -> None:
        if self._volume_label is None:
            return
        self._volume_label.setText(f"{vol_int}%")
        target_name = "volumeBoostLabel" if vol_int > 100 else "timeLabel"
        if self._volume_label.objectName() != target_name:
            self._volume_label.setObjectName(target_name)
            _repolish(self._volume_label)

    # ------------------------------------------------------------------
    # Controller Signal Handlers
    # ------------------------------------------------------------------
    def _on_time_pos(self, pos: float) -> None:
        if self._seeking:
            return
        if self._time_label is not None:
            self._time_label.setText(f"{format_time(pos)} / {format_time(self._duration)}")
        if self._seek_slider is not None and self._duration > 0:
            slider_val = int(max(0.0, min(1.0, pos / self._duration)) * SEEK_SLIDER_MAX)
            self._seek_slider.blockSignals(True)
            self._seek_slider.setValue(slider_val)
            self._seek_slider.blockSignals(False)

    def _on_duration(self, duration: float) -> None:
        self._duration = duration
        if self._seek_slider is not None:
            self._seek_slider.set_media_source(self.controller.current_path, duration)
        if self._time_label is not None:
            self._time_label.setText(
                f"{format_time(self.controller.time_pos)} / {format_time(duration)}"
            )

    def _on_pause(self, paused: bool) -> None:
        if self._play_btn is not None:
            self._play_btn.set_icon_kind("play" if paused else "pause")
        if self._mini_pip_play_btn is not None:
            self._mini_pip_play_btn.set_icon_kind("play" if paused else "pause")
        if paused:
            self.save_current_progress()
            if not self._in_mini_pip:
                self.show_overlays()
                self._auto_hide_timer.stop()
        else:
            if (self._is_active_view or self._in_mini_pip) and self.controller.current_path:
                self._save_timer.start()
            if not self._in_mini_pip:
                self._restart_auto_hide()

    def _on_eof_reached(self) -> None:
        path = self.controller.current_path
        dur_ms = int(max(0.0, self.controller.duration or self._duration) * 1000)
        if path and dur_ms > 0:
            self.progress_save_requested.emit(path, dur_ms, dur_ms)
        self.video_finished.emit()

    def _on_volume(self, volume: float) -> None:
        vol_int = int(round(volume))
        if self._volume_slider is not None:
            self._volume_slider.blockSignals(True)
            self._volume_slider.setValue(vol_int)
            self._volume_slider.blockSignals(False)
        self._update_volume_label(vol_int)
        self.volume_setting_changed.emit(float(vol_int))

    def _on_mute(self, muted: bool) -> None:
        if self._mute_btn is not None:
            self._mute_btn.set_icon_kind("mute" if muted else "volume")

    def _on_speed(self, speed: float) -> None:
        if self._speed_btn is not None:
            self._speed_btn.setText(f"{format_speed(speed)} ▾")

    def _on_loop_mode(self, mode: str) -> None:
        if self._loop_btn is None:
            return
        labels = {LOOP_OFF: "Loop", LOOP_SINGLE: "Loop 1", LOOP_FOLDER: "Loop All"}
        self._loop_btn.setText(labels.get(mode, "Loop"))
        self._loop_btn.setToolTip(f"Loop Mode: {LOOP_LABELS.get(mode, 'Off')} (L)")
        self._loop_btn.setProperty("activeState", mode != LOOP_OFF)
        _repolish(self._loop_btn)

    def _on_ab_loop(self, a_sec: Any, b_sec: Any) -> None:
        a_val = float(a_sec) if a_sec is not None else None
        b_val = float(b_sec) if b_sec is not None else None
        if self._seek_slider is not None:
            self._seek_slider.set_ab_markers(a_val, b_val)
        if self._ab_btn is None:
            return
        if a_val is None and b_val is None:
            self._ab_btn.setText("A-B")
            self._ab_btn.setProperty("warnState", False)
            self._ab_btn.setToolTip("A-B Repeat: Off (Shift+L)")
        elif b_val is None:
            self._ab_btn.setText("A→")
            self._ab_btn.setProperty("warnState", True)
            self._ab_btn.setToolTip(f"A-B Repeat: A = {format_time(a_val)} — press Shift+L to set B")
        else:
            self._ab_btn.setText("A⇄B")
            self._ab_btn.setProperty("warnState", True)
            self._ab_btn.setToolTip(
                f"A-B Repeat: {format_time(a_val)} → {format_time(b_val)} (Shift+L to clear)"
            )
        _repolish(self._ab_btn)

    def _update_aspect_button(self) -> None:
        if self._aspect_btn is None:
            return
        active = (
            self.controller.aspect_mode != ASPECT_RATIOS[0][0]
            or self.controller.crop_mode != CROP_RATIOS[0][0]
            or abs(self.controller.zoom_factor - 1.0) > 0.02
        )
        if self.controller.aspect_mode != ASPECT_RATIOS[0][0]:
            text = f"{self.controller.aspect_mode} ▾"
        elif self.controller.crop_mode != CROP_RATIOS[0][0]:
            text = f"C:{self.controller.crop_mode} ▾"
        elif abs(self.controller.zoom_factor - 1.0) > 0.02:
            text = f"Z:{self.controller.zoom_factor:g}x ▾"
        else:
            text = "Aspect ▾"
        self._aspect_btn.setText(text)
        self._aspect_btn.setProperty("activeState", active)
        _repolish(self._aspect_btn)

    def _on_video_adjustments_changed(self, _adj: VideoAdjustments) -> None:
        self._update_pic_button()

    def _update_pic_button(self) -> None:
        if self._pic_btn is None:
            return
        adj = self.controller.video_adjustments
        if adj.is_night_mode:
            self._pic_btn.setText("Night")
            self._pic_btn.setProperty("warnState", True)
            self._pic_btn.setProperty("activeState", False)
            self._pic_btn.setToolTip("Video Picture Adjustments — Night Mode active")
        elif not adj.is_default:
            self._pic_btn.setText("Pic*")
            self._pic_btn.setProperty("warnState", False)
            self._pic_btn.setProperty("activeState", True)
            self._pic_btn.setToolTip(
                f"Video Picture Adjustments (B:{adj.brightness:+d} C:{adj.contrast:+d} "
                f"S:{adj.saturation:+d} G:{adj.gamma:+d})"
            )
        else:
            self._pic_btn.setText("Pic")
            self._pic_btn.setProperty("warnState", False)
            self._pic_btn.setProperty("activeState", False)
            self._pic_btn.setToolTip(
                "Video Picture Adjustments (Brightness, Contrast, Saturation, Gamma, Night Mode)"
            )
        _repolish(self._pic_btn)

    def _on_audio_equalizer_changed(self, _eq: AudioEqualizer) -> None:
        self._update_eq_button()

    def _update_eq_button(self) -> None:
        if self._eq_btn is None:
            return
        eq = self.controller.audio_equalizer
        norm = self.controller.audio_normalize
        eq_active = eq.enabled and not eq.is_flat
        if norm and eq_active:
            self._eq_btn.setText("EQ+N")
            self._eq_btn.setProperty("activeState", True)
            preamp_note = f", preamp {eq.preamp_db:g} dB" if eq.preamp_db < 0 else ""
            self._eq_btn.setToolTip(f"Audio Equalizer ({eq.preset_name}{preamp_note}) + Normalize Audio")
        elif norm:
            self._eq_btn.setText("EQ·N")
            self._eq_btn.setProperty("activeState", True)
            self._eq_btn.setToolTip("Normalize Audio active (dynaudnorm)")
        elif not eq.enabled:
            self._eq_btn.setText("EQ Off")
            self._eq_btn.setProperty("activeState", False)
            self._eq_btn.setToolTip(f"Audio Equalizer bypassed ({eq.preset_name})")
        elif eq.is_flat:
            self._eq_btn.setText("EQ")
            self._eq_btn.setProperty("activeState", False)
            self._eq_btn.setToolTip("Audio Equalizer (Flat)")
        else:
            self._eq_btn.setText("EQ*")
            self._eq_btn.setProperty("activeState", True)
            preamp_note = f", preamp {eq.preamp_db:g} dB" if eq.preamp_db < 0 else ""
            self._eq_btn.setToolTip(f"Audio Equalizer ({eq.preset_name}{preamp_note})")
        _repolish(self._eq_btn)

    def _update_audio_button(self) -> None:
        if self._audio_btn is None:
            return
        delay = self.controller.audio_delay_ms
        has_delay = delay != 0
        self._audio_btn.setText(f"Audio ▾" if not has_delay else f"A {delay:+d}ms")
        self._audio_btn.setProperty("warnState", has_delay)
        _repolish(self._audio_btn)

    def _on_tracks_changed(self, _audio: list, _subs: list) -> None:
        self._update_audio_button()
        self._update_sub_button()

    def _update_sub_button(self) -> None:
        if self._sub_btn is None:
            return
        delay = self.controller.sub_delay_ms
        dual_active = self.controller.active_secondary_sub_id is not None
        if delay != 0:
            self._sub_btn.setText(f"S {delay:+d}ms")
            self._sub_btn.setProperty("warnState", True)
            self._sub_btn.setProperty("activeState", False)
        elif dual_active:
            self._sub_btn.setText("Sub ×2 ▾")
            self._sub_btn.setProperty("warnState", False)
            self._sub_btn.setProperty("activeState", True)
        else:
            self._sub_btn.setText("Sub ▾")
            self._sub_btn.setProperty("warnState", False)
            self._sub_btn.setProperty("activeState", False)
        _repolish(self._sub_btn)

    def _on_audio_delay_changed(self, delay_ms: int) -> None:
        self._update_audio_button()
        path = self.controller.current_path
        if path:
            self.audio_delay_save_requested.emit(path, delay_ms)

    def _on_sub_delay_changed(self, delay_ms: int) -> None:
        self._update_sub_button()
        path = self.controller.current_path
        if path:
            self.sub_delay_save_requested.emit(path, delay_ms)

    def _on_hwdec_current(self, hwdec: str) -> None:
        self._hwdec_current = hwdec
        self._update_hw_button_label()

    def _on_vo_configured(self) -> None:
        self.surface.disable_embedded_input()

    def _on_file_loaded(self) -> None:
        self.surface.disable_embedded_input()
        QTimer.singleShot(150, self.surface.disable_embedded_input)
        self.sync_overlay_geometry()
        self.show_overlays()

    def shutdown(self) -> None:
        self.save_current_progress()
        self._save_timer.stop()
        self._cursor_timer.stop()
        self._auto_hide_timer.stop()
        self._mini_pip_hide_timer.stop()
        self.surface.cancel_pending_click()
        self._screen_locked = False
        self._in_mini_pip = False
        self.hide_speed_hold_pill()
        self.hide_stats_overlay()
        self.hide_overlays(force=True)
        if self._seek_slider is not None:
            self._seek_slider.shutdown()
        for win in (
            self._top_bar,
            self._bottom_bar,
            self._mini_pip_bar,
            self._unlock_bar,
            self._video_popup,
            self._eq_popup,
            self._sleep_popup,
            self._speed_pill,
            self._stats_overlay,
        ):
            if win is not None:
                win.close()
        self.controller.shutdown()
