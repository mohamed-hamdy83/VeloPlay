"""Player view with native libmpv surface and synchronized floating OSD bars."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCursor,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QWheelEvent,
)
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
    BookmarkRecord,
    format_display_filename,
)
from src.player.adjustments import (
    NIGHT_MODE_ADJUSTMENTS,
    AudioEqualizer,
    VideoAdjustments,
)
from src.player.controls import SeekSlider, VectorIconButton, VolumeSlider
from src.player.intro_detector import (
    extract_skip_windows_from_chapters,
    resolve_active_chapter_skip_window,
)
from src.player.stats_overlay import SkipIntroPill, SpeedHoldPill, StatsOverlay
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
    VIEW_MODES,
    ZOOM_LEVELS,
    MpvController,
    MpvSurface,
    format_delay_ms,
    format_remaining_time,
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
from src.win32_utils import ensure_overlay_zorder, sync_child_hwnd_geometry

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


class _OverflowMenuButton(QPushButton):
    """Compact '⋮' overlay button with an optional subtle corner badge dot."""

    def __init__(self, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__("⋮", parent)
        self.setObjectName("overlayBtn")
        self.setFixedSize(28, 28)
        self.setToolTip(tooltip)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QPushButton#overlayBtn { padding: 0px; font-size: 16px; font-weight: 700; }"
        )
        self._badge_color: str | None = None

    def set_badge_color(self, hex_color: str | None) -> None:
        if self._badge_color != hex_color:
            self._badge_color = hex_color
            self.update()

    @property
    def has_badge_dot(self) -> bool:
        return self._badge_color is not None

    def paintEvent(self, event) -> None:  # type: ignore[override]
        super().paintEvent(event)
        if not self._badge_color:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._badge_color))
        p.drawEllipse(self.width() - 8, 3, 6, 6)
        p.end()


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
        self._drag_press_global: QPoint | None = None
        self.setCursor(
            Qt.CursorShape.SizeAllCursor if self._drag_mode != "none" else Qt.CursorShape.ArrowCursor
        )

    def set_drag_owner(self, owner_window: QWidget) -> None:
        """Retarget drag/system-move owner without reparenting this Qt.Tool window."""
        self._owner_window = owner_window

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_mode != "none" and event.button() == Qt.MouseButton.LeftButton:
            # Never start a window/PiP drag when clicking a child button/control.
            child = self.childAt(event.position().toPoint())
            if isinstance(child, QPushButton):
                super().mousePressEvent(event)
                return
            gpos = event.globalPosition().toPoint()
            self._drag_press_global = gpos
            self._drag_last_global = gpos
            self._dragging = False
            if self._drag_mode == "window":
                self._drag_offset = gpos - self._owner_window.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if (
            self._drag_mode != "none"
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and self._drag_press_global is not None
        ):
            gpos = event.globalPosition().toPoint()
            if not self._dragging and (gpos - self._drag_press_global).manhattanLength() >= 6:
                self._dragging = True
                if self._drag_mode == "window":
                    handle = self._owner_window.windowHandle()
                    if handle is not None and handle.startSystemMove():
                        self._dragging = False
                        self._drag_press_global = None
                        event.accept()
                        return
            if self._dragging:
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
        if event.button() == Qt.MouseButton.LeftButton and self._drag_mode != "none":
            self._dragging = False
            self._drag_press_global = None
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
        self._overlay_owner: QWidget | None = None
        self._top_bar: FloatingOverlayBar | None = None
        self._bottom_bar: FloatingOverlayBar | None = None
        self._mini_pip_bar: FloatingOverlayBar | None = None
        self._unlock_bar: FloatingOverlayBar | None = None
        self._video_popup: VideoAdjustmentsPopup | None = None
        self._eq_popup: AudioEqualizerPopup | None = None
        self._sleep_popup: SleepTimerPopup | None = None
        self._speed_pill: SpeedHoldPill | None = None
        self._center_osd_pill: SpeedHoldPill | None = None
        self._skip_intro_pill: SkipIntroPill | None = None
        self._stats_overlay: StatsOverlay | None = None
        self._active_popup: OverlayPopup | None = None
        self._overlays_visible = False
        self._mini_pip_bar_visible = False
        self._unlock_visible = False
        self._stats_visible = False
        self._chapter_skip_windows: list[dict[str, Any]] = []
        self._active_skip_window: dict[str, Any] | None = None
        self._bookmarks: list[BookmarkRecord] = []
        self._queue_count = 0
        self._sleep_active = False
        self._sleep_button_label = "Sleep"
        self._sleep_status_text = "No sleep timer active."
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
        self._chapters_btn: QPushButton | None = None
        self._pip_btn: QPushButton | None = None
        self._lock_btn: QPushButton | None = None
        self._top_more_btn: _OverflowMenuButton | None = None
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
        self._remaining_time_label: QLabel | None = None
        self._speed_btn: QPushButton | None = None
        self._night_mode_btn: VectorIconButton | None = None
        self._aspect_cycle_btn: VectorIconButton | None = None
        self._sub_btn: QPushButton | None = None
        self._mute_btn: VectorIconButton | None = None
        self._volume_slider: VolumeSlider | None = None
        self._volume_label: QLabel | None = None
        self._bottom_more_btn: _OverflowMenuButton | None = None
        self._fs_btn: VectorIconButton | None = None

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.setInterval(AUTO_HIDE_MS)
        self._auto_hide_timer.timeout.connect(self._on_auto_hide_timeout)

        # Dedicated lightweight hover poller for compact PiP (45ms, only runs while PiP is visible)
        self._pip_hover_timer = QTimer(self)
        self._pip_hover_timer.setInterval(45)
        self._pip_hover_timer.timeout.connect(self._poll_pip_hover)

        # Coalesces intermediate MpvSurface backbuffer resizes during live PiP corner drags
        self._pip_resize_timer = QTimer(self)
        self._pip_resize_timer.setSingleShot(True)
        self._pip_resize_timer.setInterval(24)
        self._pip_resize_timer.timeout.connect(self._flush_coalesced_pip_surface_resize)
        self._last_coalesced_pip_size: tuple[int, int] = (0, 0)

        # Short 300ms grace timer before hiding the compact PiP bar after leaving PiP rect
        self._mini_pip_hide_timer = QTimer(self)
        self._mini_pip_hide_timer.setSingleShot(True)
        self._mini_pip_hide_timer.setInterval(300)
        self._mini_pip_hide_timer.timeout.connect(self._on_mini_pip_hide_timeout)

        # Lightweight cursor watcher so mouse movement wakes overlays even over native HWND
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(120)
        self._cursor_timer.timeout.connect(self._poll_cursor)

        # Save resume timestamp every 5s during active playback
        self._save_timer = QTimer(self)
        self._save_timer.setInterval(PROGRESS_SAVE_INTERVAL_MS)
        self._save_timer.timeout.connect(self.save_current_progress)

        self._center_osd_timer = QTimer(self)
        self._center_osd_timer.setSingleShot(True)
        self._center_osd_timer.setInterval(1100)
        self._center_osd_timer.timeout.connect(self.hide_center_osd_pill)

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
    def _is_compact_pip(self) -> bool:
        return bool(self._in_mini_pip or self._is_pip)

    @property
    def compact_pip_buttons(self) -> tuple[QWidget | None, ...]:
        return (self._mini_pip_play_btn, self._mini_pip_expand_btn, self._mini_pip_close_btn)

    def set_overlay_owner(self, owner_window: QWidget | None) -> None:
        """Set the Win32 GWLP_HWNDPARENT owner & drag target for compact PiP overlays."""
        target = owner_window or self._owner_window
        self._overlay_owner = target
        if self._mini_pip_bar is not None and target is not None:
            self._mini_pip_bar.set_drag_owner(target)

    @property
    def is_actively_playing(self) -> bool:
        return bool(self.controller.current_path) and not self.controller.is_paused

    @property
    def active_skip_window(self) -> dict[str, Any] | None:
        return dict(self._active_skip_window) if self._active_skip_window is not None else None

    @property
    def skip_intro_pill_visible(self) -> bool:
        return bool(self._skip_intro_pill is not None and self._skip_intro_pill.isVisible())

    @property
    def stats_overlay_visible(self) -> bool:
        return bool(self._stats_visible and self._stats_overlay is not None and self._stats_overlay.isVisible())

    def _sync_seek_intro_highlight(self) -> None:
        if self._seek_slider is None:
            return
        chapter_intros = [w for w in self._chapter_skip_windows if w.get("kind") == "intro"]
        if chapter_intros:
            w = chapter_intros[0]
            self._seek_slider.set_intro_window(int(w["start_ms"]), int(w["end_ms"]))
            return
        self._seek_slider.set_intro_window(None, None)

    def _rebuild_chapter_skip_windows(self, chapters: list | None = None) -> None:
        dur = float(self.controller.duration or self._duration or 0.0)
        ch_list = self.controller.chapters if chapters is None else chapters
        self._chapter_skip_windows = extract_skip_windows_from_chapters(ch_list, dur)
        self._sync_seek_intro_highlight()
        self._update_skip_intro_pill()

    def _skip_pill_bottom_offset(self) -> int:
        if self._overlays_visible and self._bottom_bar is not None:
            margin = PIP_OVERLAY_MARGIN if self._is_pip else OVERLAY_MARGIN
            return self._bottom_bar.bar_height + margin + 10
        return 24

    def _update_skip_intro_pill(self, pos_sec: float | None = None) -> None:
        pill = self._skip_intro_pill
        if pill is None:
            return
        win = self._owner_window or self.window()
        can_show = (
            self._is_active_view
            and not self._in_mini_pip
            and not self._screen_locked
            and bool(self.controller.current_path)
            and (win is None or (win.isVisible() and not win.isMinimized()))
        )
        if not can_show:
            self._active_skip_window = None
            pill.hide_pill()
            return
        cur_sec = self.controller.time_pos if pos_sec is None else float(pos_sec)
        pos_ms = int(max(0.0, cur_sec) * 1000.0)
        active = resolve_active_chapter_skip_window(
            pos_ms,
            chapter_windows=self._chapter_skip_windows,
        )
        self._active_skip_window = active
        if active is None:
            pill.hide_pill()
            return
        right_margin = PIP_OVERLAY_MARGIN if self._is_pip else OVERLAY_MARGIN
        pill.show_above_bottom_right(
            self.surface,
            label=str(active.get("label") or "Skip Intro"),
            right_margin=right_margin,
            bottom_offset=self._skip_pill_bottom_offset(),
        )

    def hide_skip_intro_pill(self) -> None:
        self._active_skip_window = None
        if self._skip_intro_pill is not None:
            self._skip_intro_pill.hide_pill()

    def set_bookmarks(self, bookmarks: list[BookmarkRecord]) -> None:
        self._bookmarks = list(bookmarks or [])
        if self._seek_slider is not None:
            self._seek_slider.set_bookmarks(self._bookmarks)
        self._update_bookmark_button()

    def _update_bookmark_button(self) -> None:
        self._update_bottom_more_badge()

    def _update_chapters_button(self) -> None:
        if self._chapters_btn is not None:
            has_chapters = bool(self.controller.chapters)
            self._chapters_btn.setVisible(has_chapters and not self._is_pip)
            self._chapters_btn.setEnabled(has_chapters)
            if has_chapters:
                self._chapters_btn.setText(f"Chapters ({len(self.controller.chapters)}) ▾")
                self._chapters_btn.setToolTip(
                    f"Jump to chapter ({len(self.controller.chapters)} chapters · PageUp / PageDown)"
                )
        self._update_top_more_badge()

    def _update_top_more_badge(self) -> None:
        if self._top_more_btn is None:
            return
        if self._sleep_active:
            self._top_more_btn.set_badge_color("#F5A623")
            self._top_more_btn.setToolTip(f"More options — {self._sleep_status_text}")
        elif self._queue_count > 0:
            self._top_more_btn.set_badge_color("#1E88E5")
            self._top_more_btn.setToolTip(f"More options — Watch Later Queue ({self._queue_count})")
        else:
            self._top_more_btn.set_badge_color(None)
            self._top_more_btn.setToolTip(
                "More options (Auto-Next, Queue, Open, HW Decoder, Sleep, Stats)"
            )

    def _update_bottom_more_badge(self) -> None:
        if self._bottom_more_btn is None:
            return
        eq = self.controller.audio_equalizer
        adj = self.controller.video_adjustments
        has_active = (
            (eq.enabled and not eq.is_flat)
            or self.controller.audio_normalize
            or not adj.is_default
            or self.controller.loop_mode != LOOP_OFF
            or self.controller.ab_loop != (None, None)
            or self.controller.aspect_mode != ASPECT_RATIOS[0][0]
            or self.controller.view_mode != VIEW_MODES[0][0]
            or self.controller.crop_mode != CROP_RATIOS[0][0]
            or abs(self.controller.zoom_factor - 1.0) > 0.02
            or self.controller.audio_delay_ms != 0
            or bool(self._bookmarks)
        )
        self._bottom_more_btn.set_badge_color("#1E88E5" if has_active else None)

    def skip_intro(self) -> None:
        if not self.controller.current_path:
            return
        active = self._active_skip_window
        if active is None:
            return
        target_sec = int(active["end_ms"]) / 1000.0
        label = str(active.get("label") or "Skip Intro")
        self._active_skip_window = None
        if self._skip_intro_pill is not None:
            self._skip_intro_pill.hide_pill()
        self.controller.seek_absolute(target_sec, exact=True)
        self._update_time_labels(target_sec, self._duration)
        self.controller.show_osd(label, 900)

    def show_center_osd_pill(self, text: str, duration_ms: int = 1100) -> None:
        if self._center_osd_pill is None:
            return
        self._center_osd_pill.set_text(text)
        self._center_osd_pill.show_centered(self.surface)
        self._center_osd_timer.start(max(300, int(duration_ms)))

    def hide_center_osd_pill(self) -> None:
        self._center_osd_timer.stop()
        if self._center_osd_pill is not None and self._center_osd_pill.isVisible():
            self._center_osd_pill.hide()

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
    ) -> None:
        self._autoplay_next = bool(autoplay_next)
        self.controller.configure_defaults(
            hwdec_enabled=hwdec_enabled,
            volume=volume,
            subtitle_style=subtitle_style,
            video_adjustments=video_adjustments,
            audio_equalizer=audio_equalizer,
            audio_normalize=audio_normalize,
        )
        if self._video_popup is not None:
            self._video_popup.set_adjustments(self.controller.video_adjustments, emit_signal=False)
        if self._eq_popup is not None:
            self._eq_popup.set_equalizer(self.controller.audio_equalizer, emit_signal=False)
            self._eq_popup.set_normalize(self.controller.audio_normalize, emit_signal=False)
        self._update_hw_button_label()
        self._update_pic_button()
        self._update_eq_button()
        self._update_top_more_badge()
        self._update_bottom_more_badge()
        self._on_volume(volume)

    def attach_overlays(self, main_window: QWidget) -> None:
        """Create floating overlay bars owned by the main window."""
        if self._top_bar is not None:
            return
        self._owner_window = main_window

        # --- Clean Top Bar (← Library | Title | Chapters | PiP | Lock | ⋮) ---
        top_bar = FloatingOverlayBar(main_window, bar_height=TOP_BAR_HEIGHT)
        top_bar.wheel_volume_step.connect(self._on_wheel_volume)
        top_layout = QHBoxLayout(top_bar.card)
        top_layout.setContentsMargins(12, 6, 12, 6)
        top_layout.setSpacing(8)

        back_btn = self._make_overlay_btn("← Library", "Back to Library")
        back_btn.clicked.connect(self.back_requested.emit)

        title_label = QLabel(self._raw_title)
        title_label.setObjectName("videoTitle")
        title_label.setMinimumWidth(60)
        title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        chapters_btn = self._make_overlay_btn(
            "Chapters ▾",
            "Jump to chapter (PageUp / PageDown)",
        )
        chapters_btn.clicked.connect(self._show_chapters_menu)
        chapters_btn.setVisible(False)
        chapters_btn.setEnabled(False)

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

        top_more_btn = _OverflowMenuButton(
            "More options (Auto-Next, Queue, Open, HW Decoder, Sleep, Stats)"
        )
        top_more_btn.clicked.connect(self._show_top_more_menu)

        pip_close_btn = QPushButton("×")
        pip_close_btn.setObjectName("popupCloseBtn")
        pip_close_btn.setFixedSize(24, 24)
        pip_close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        pip_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        pip_close_btn.setToolTip("Close player")
        pip_close_btn.clicked.connect(self.close_window_requested.emit)
        pip_close_btn.setVisible(False)

        top_layout.addWidget(back_btn)
        top_layout.addWidget(title_label, 1)
        top_layout.addWidget(chapters_btn)
        top_layout.addWidget(pip_btn)
        top_layout.addWidget(lock_btn)
        top_layout.addWidget(top_more_btn)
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
        mini_expand_btn.clicked.connect(self._on_compact_pip_expand_clicked)

        mini_close_btn = QPushButton("×")
        mini_close_btn.setObjectName("popupCloseBtn")
        mini_close_btn.setFixedSize(26, 26)
        mini_close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        mini_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mini_close_btn.setToolTip("Close PiP")
        mini_close_btn.clicked.connect(self._on_compact_pip_close_clicked)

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
        controls_row.setSpacing(6)

        prev_btn = self._make_icon_btn("prev", "Previous Video (P)")
        prev_btn.clicked.connect(self.prev_requested.emit)

        play_btn = VectorIconButton("play")
        play_btn.setObjectName("playBtn")
        play_btn.setToolTip("Play / Pause (Space — hold for 2.0x)")
        play_btn.clicked.connect(self.controller.toggle_pause)

        next_btn = self._make_icon_btn("next", "Next Video (N)")
        next_btn.clicked.connect(self.next_requested.emit)

        time_label = QLabel("00:00 / 00:00")
        time_label.setObjectName("timeLabel")
        time_label.setMinimumWidth(96)

        remaining_time_label = QLabel("")
        remaining_time_label.setObjectName("remainingTimeLabel")
        remaining_time_label.setVisible(False)

        speed_btn = self._make_overlay_btn(
            "1.0x ▾",
            "Playback Speed (0.25x–4.0x, pitch corrected)\nShortcuts: [ / ] or - / +, = resets",
        )
        speed_btn.clicked.connect(self._show_speed_menu)

        night_mode_btn = self._make_icon_btn(
            "moon",
            "Picture Night Mode: Off",
        )
        night_mode_btn.setCheckable(True)
        night_mode_btn.setChecked(self.controller.video_adjustments.is_night_mode)
        night_mode_btn.toggled.connect(self._on_night_mode_toggled)

        aspect_cycle_btn = self._make_icon_btn(
            "aspect_fit",
            "Aspect Ratio: Fit to Screen (click to cycle)",
        )
        aspect_cycle_btn.setFixedSize(30, 28)
        aspect_cycle_btn.clicked.connect(self._on_cycle_view_mode_clicked)

        sub_btn = self._make_overlay_btn(
            "Sub ▾",
            "Subtitles (V), Dual Sub (Shift+V), Delay (G / H), Styling & OpenSubtitles",
        )
        sub_btn.clicked.connect(self._show_sub_menu)

        mute_btn = self._make_icon_btn("volume", "Mute / Unmute (M)")
        mute_btn.clicked.connect(self.controller.toggle_mute)

        volume_slider = VolumeSlider()
        volume_slider.setFixedWidth(84)
        volume_slider.setToolTip("Volume (0% – 200% Boost)\nUp/Down or Mouse Wheel: ±5%")
        volume_slider.valueChanged.connect(self._on_volume_slider_changed)

        volume_label = QLabel("100%")
        volume_label.setObjectName("timeLabel")
        volume_label.setFixedWidth(36)

        bottom_more_btn = _OverflowMenuButton(
            "More Controls (Audio Track, EQ, Picture, Aspect Ratio, Bookmarks, Loop, A-B Repeat, Next Frame)"
        )
        bottom_more_btn.clicked.connect(self._show_bottom_more_menu)

        fs_btn = self._make_icon_btn("fullscreen", "Toggle Fullscreen (F / Double-click)")
        fs_btn.clicked.connect(self.fullscreen_toggle_requested.emit)

        controls_row.addWidget(prev_btn)
        controls_row.addWidget(play_btn)
        controls_row.addWidget(next_btn)
        controls_row.addSpacing(4)
        controls_row.addWidget(time_label)
        controls_row.addWidget(remaining_time_label)
        controls_row.addStretch(1)
        controls_row.addWidget(speed_btn)
        controls_row.addWidget(sub_btn)
        controls_row.addSpacing(2)
        controls_row.addWidget(night_mode_btn)
        controls_row.addWidget(aspect_cycle_btn)
        controls_row.addSpacing(4)
        controls_row.addWidget(mute_btn)
        controls_row.addWidget(volume_slider)
        controls_row.addWidget(volume_label)
        controls_row.addSpacing(4)
        controls_row.addWidget(bottom_more_btn)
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
        center_osd_pill = SpeedHoldPill(main_window)
        skip_intro_pill = SkipIntroPill(main_window)
        skip_intro_pill.clicked.connect(self.skip_intro)
        stats_overlay = StatsOverlay(main_window, self.controller.get_stats_snapshot)

        self._top_bar = top_bar
        self._bottom_bar = bottom_bar
        self._mini_pip_bar = mini_pip_bar
        self._unlock_bar = unlock_bar
        self._video_popup = video_popup
        self._eq_popup = eq_popup
        self._sleep_popup = sleep_popup
        self._speed_pill = speed_pill
        self._center_osd_pill = center_osd_pill
        self._skip_intro_pill = skip_intro_pill
        self._stats_overlay = stats_overlay
        self._back_btn = back_btn
        self._title_label = title_label
        self._chapters_btn = chapters_btn
        self._pip_btn = pip_btn
        self._lock_btn = lock_btn
        self._top_more_btn = top_more_btn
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
        self._remaining_time_label = remaining_time_label
        self._speed_btn = speed_btn
        self._night_mode_btn = night_mode_btn
        self._aspect_cycle_btn = aspect_cycle_btn
        self._sub_btn = sub_btn
        self._mute_btn = mute_btn
        self._volume_slider = volume_slider
        self._volume_label = volume_label
        self._bottom_more_btn = bottom_more_btn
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
        c.view_mode_changed.connect(lambda _lbl: self._update_aspect_button())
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
        self._queue_count = max(0, int(count))
        self._update_top_more_badge()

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
        start_pos = float(start_seconds) if (start_seconds and start_seconds > 0) else 0.0
        self._update_time_labels(start_pos, 0.0)
        if self._seek_slider is not None:
            self._seek_slider.set_media_source(path, 0.0)
            self._seek_slider.set_ab_markers(None, None)
            self._seek_slider.set_chapters([])
            self._seek_slider.set_bookmarks([])
            self._sync_seek_intro_highlight()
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
        self.hide_center_osd_pill()
        self.hide_skip_intro_pill()
        self.hide_stats_overlay()
        self.controller.stop()
        self._duration = 0.0
        self._chapter_skip_windows = []
        self._bookmarks = []
        self.set_title("No video loaded")
        self._update_time_labels(0.0, 0.0)
        if self._seek_slider is not None:
            self._seek_slider.set_media_source(None, 0.0)
            self._seek_slider.set_ab_markers(None, None)
            self._seek_slider.set_chapters([])
            self._seek_slider.set_bookmarks([])
            self._seek_slider.set_intro_window(None, None)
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
            self.hide_center_osd_pill()
            self.hide_skip_intro_pill()
            self.hide_stats_overlay()
            if not self._in_mini_pip:
                self._cursor_timer.stop()
            self._auto_hide_timer.stop()
            self.surface.cancel_pending_click()
            self.hide_overlays(force=True)

    def _on_compact_pip_expand_clicked(self) -> None:
        if self._is_pip:
            self.pip_toggle_requested.emit()
        else:
            self.mini_pip_expand_requested.emit()

    def _on_compact_pip_close_clicked(self) -> None:
        if self._is_pip:
            self.close_window_requested.emit()
        else:
            self.mini_pip_close_requested.emit()

    def _surface_pos_in_owner(self, owner: QWidget) -> QPoint:
        """Compute MpvSurface's logical top-left in owner's client coords via Qt hierarchy."""
        pt = QPoint(0, 0)
        cur: QWidget | None = self.surface
        while cur is not None and cur is not owner:
            pt += cur.pos()
            cur = cur.parentWidget()
        return pt

    def _active_surface_owner(self) -> QWidget | None:
        if self._is_compact_pip and self._overlay_owner is not None:
            return self._overlay_owner
        return self._owner_window

    def _surface_global_top_left(self) -> QPoint:
        owner = self._active_surface_owner()
        if owner is not None:
            return owner.mapToGlobal(self._surface_pos_in_owner(owner))
        return self.surface.mapToGlobal(QPoint(0, 0))

    def _sync_surface_hwnd_geometry(self) -> None:
        """Synchronize MpvSurface's native Win32 child HWND with its Qt geometry."""
        owner = self._active_surface_owner()
        if owner is None or not self.surface.internalWinId():
            return
        client_pt = self._surface_pos_in_owner(owner)
        dpr = float(self.surface.devicePixelRatioF() or 1.0)
        sync_child_hwnd_geometry(
            int(self.surface.winId()),
            int(owner.winId()),
            int(round(client_pt.x() * dpr)),
            int(round(client_pt.y() * dpr)),
            max(1, int(round(self.surface.width() * dpr))),
            max(1, int(round(self.surface.height() * dpr))),
        )

    def _set_compact_pip_active(self, enabled: bool, *, is_manual: bool) -> None:
        """Shared activation/deactivation path for BOTH Auto PiP and Manual PiP."""
        outer = self.layout()
        if enabled:
            self._auto_hide_timer.stop()
            self._cursor_timer.stop()
            self.hide_speed_hold_pill()
            self.hide_center_osd_pill()
            self.hide_skip_intro_pill()
            self.hide_stats_overlay()
            self.hide_overlays(force=True)
            self._set_cursor_hidden(False)
            # PipWindow draws the single crisp 1px accent border; avoid double borders.
            self.setStyleSheet("")
            if outer is not None:
                outer.setContentsMargins(0, 0, 0, 0)
            if self._mini_pip_bar is not None:
                self._mini_pip_bar.set_drag_mode("window")
            if self._mini_pip_close_btn is not None:
                self._mini_pip_close_btn.setToolTip(
                    "Close PiP" if is_manual else "Close Mini-PiP (save & stop)"
                )
            if self._mini_pip_play_btn is not None:
                self._mini_pip_play_btn.set_icon_kind(
                    "play" if self.controller.is_paused else "pause"
                )
            self.surface.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.surface.set_drag_enabled(True, system_move=True, resize_passthrough=True)
            if self.controller.current_path:
                self._save_timer.start()
            self._pip_hover_timer.start()
            self.surface.disable_embedded_input()
            self._update_elided_title()
            self.sync_overlay_geometry()
            self._show_mini_pip_bar(auto_hide=False)
        else:
            self._pip_hover_timer.stop()
            self._mini_pip_hide_timer.stop()
            if self._mini_pip_bar is not None:
                self._mini_pip_bar.hide()
                self._mini_pip_bar.set_drag_mode("delta")
            self._mini_pip_bar_visible = False
            self.surface.set_drag_enabled(False, system_move=False, resize_passthrough=False)
            self.surface.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            if outer is not None:
                outer.setContentsMargins(0, 0, 0, 0)
            self.setStyleSheet("")
            self.surface.disable_embedded_input()
            self._sync_surface_hwnd_geometry()

    def set_mini_pip_mode(self, enabled: bool) -> None:
        """Toggle compact in-app Auto PiP mode using the shared PipWindow path."""
        enabled = bool(enabled)
        if enabled == self._in_mini_pip:
            if enabled:
                self.sync_overlay_geometry()
                self._show_mini_pip_bar(auto_hide=False)
            return
        self._in_mini_pip = enabled
        self.close_active_popup()
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()
        self.surface.cancel_pending_click()
        if enabled:
            self._is_active_view = False
            self._set_compact_pip_active(True, is_manual=False)
        else:
            self._set_compact_pip_active(False, is_manual=False)
            self._update_time_labels(self.controller.time_pos, self._duration)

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
        """Toggle topmost Manual PiP mode using the EXACT same shared PipWindow path."""
        enabled = bool(enabled)
        self._is_pip = enabled
        self.close_active_popup()
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()
        self.surface.cancel_pending_click()

        if enabled:
            self._set_compact_pip_active(True, is_manual=True)
            self.raise_overlays()
        else:
            self._set_compact_pip_active(False, is_manual=True)
            if self._top_bar is not None:
                self._top_bar.set_bar_height(TOP_BAR_HEIGHT)
                self._top_bar.set_drag_enabled(False)
            if self._bottom_bar is not None:
                self._bottom_bar.set_bar_height(BOTTOM_BAR_HEIGHT)
            self._update_chapters_button()
            self._update_top_more_badge()
            self._update_time_labels(self.controller.time_pos, self._duration)
            self.sync_overlay_geometry()
            if self._is_active_view:
                self._cursor_timer.start()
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
            self.hide_center_osd_pill()
            self.hide_skip_intro_pill()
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
                self._update_skip_intro_pill()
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
        self._sleep_active = bool(active)
        self._sleep_button_label = button_label
        self._sleep_status_text = status_text
        self._update_top_more_badge()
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
            self._center_osd_pill,
            self._skip_intro_pill,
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
    def set_pip_sizemove_active(self, active: bool) -> None:
        """Pause hover polling during native WM_ENTERSIZEMOVE..WM_EXITSIZEMOVE loop."""
        if active:
            self._pip_hover_timer.stop()
            self._mini_pip_hide_timer.stop()
            self._last_coalesced_pip_size = (self.surface.width(), self.surface.height())
        else:
            self._pip_resize_timer.stop()
            if self._is_compact_pip and self.isVisible():
                self.sync_overlay_geometry()
                self._pip_hover_timer.start()

    def _flush_coalesced_pip_surface_resize(self) -> None:
        """Apply one coalesced Win32 SetWindowPos resize to MpvSurface during live PiP drag."""
        if not self._is_compact_pip:
            return
        owner = self._active_surface_owner()
        if owner is None or not self.surface.internalWinId():
            return
        from src.player.pip_window import should_apply_coalesced_resize

        target_w = max(1, owner.width() - 2)
        target_h = max(1, owner.height() - 2)
        last_w, last_h = self._last_coalesced_pip_size
        if not should_apply_coalesced_resize(target_w, target_h, last_w, last_h):
            return
        self._last_coalesced_pip_size = (target_w, target_h)
        dpr = float(self.surface.devicePixelRatioF() or 1.0)
        sync_child_hwnd_geometry(
            int(self.surface.winId()),
            int(owner.winId()),
            int(round(1 * dpr)),
            int(round(1 * dpr)),
            max(1, int(round(target_w * dpr))),
            max(1, int(round(target_h * dpr))),
        )

    def sync_pip_bar_position_fast(self) -> None:
        """Lightweight position/size sync of the compact PiP bar during live resize/move."""
        if not self._is_compact_pip or self._mini_pip_bar is None or not self._mini_pip_bar_visible:
            return
        owner = self._active_surface_owner()
        if owner is not None and owner.isVisible():
            origin = owner.mapToGlobal(QPoint(1, 1))
            inner_w = max(1, owner.width() - 2)
            inner_h = max(1, owner.height() - 2)
            if not self._pip_resize_timer.isActive() and (inner_w, inner_h) != self._last_coalesced_pip_size:
                self._pip_resize_timer.start()
        else:
            origin = self._surface_global_top_left()
            inner_w = self.surface.width()
            inner_h = self.surface.height()
        inset = 6
        bar_w = max(180, inner_w - inset * 2)
        bar_h = self._mini_pip_bar.bar_height
        bx = origin.x() + inset
        by = origin.y() + inner_h - bar_h - inset
        import sys

        if sys.platform == "win32" and self._mini_pip_bar.internalWinId():
            import ctypes
            from ctypes import wintypes

            dpr = float(self._mini_pip_bar.devicePixelRatioF() or 1.0)
            ctypes.windll.user32.SetWindowPos(
                wintypes.HWND(int(self._mini_pip_bar.winId())),
                None,
                int(round(bx * dpr)),
                int(round(by * dpr)),
                max(1, int(round(bar_w * dpr))),
                max(1, int(round(bar_h * dpr))),
                0x0004 | 0x0010,  # SWP_NOZORDER | SWP_NOACTIVATE
            )
            return
        mini_rect = QRect(bx, by, bar_w, bar_h)
        if self._mini_pip_bar.geometry() != mini_rect:
            self._mini_pip_bar.setGeometry(mini_rect)

    def sync_overlay_geometry(self) -> None:
        if self._top_bar is None or self._bottom_bar is None:
            return
        if not self.isVisible():
            return

        if self._is_compact_pip:
            self._sync_surface_hwnd_geometry()
            if self._mini_pip_bar is None:
                return
            top_left = self._surface_global_top_left()
            inset = 6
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
        self._sync_surface_hwnd_geometry()

        margin = PIP_OVERLAY_MARGIN if self._is_pip else OVERLAY_MARGIN
        top_left = self._surface_global_top_left()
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
        if self._center_osd_pill is not None and self._center_osd_pill.isVisible():
            self._center_osd_pill.show_centered(self.surface)
        if self._skip_intro_pill is not None and self._skip_intro_pill.isVisible():
            right_margin = PIP_OVERLAY_MARGIN if self._is_pip else OVERLAY_MARGIN
            self._skip_intro_pill.position_above_bottom_right(
                self.surface,
                right_margin=right_margin,
                bottom_offset=self._skip_pill_bottom_offset(),
            )
        if self._overlays_visible or self._unlock_visible:
            self.raise_overlays()

    def raise_overlays(self) -> None:
        if self._owner_window is None:
            return
        bar_owner = self._overlay_owner if (self._is_compact_pip and self._overlay_owner is not None) else self._owner_window
        owner_hwnd = int(bar_owner.winId())
        force_topmost = True if self._is_pip else (False if self._in_mini_pip else None)
        for win in self._all_overlay_windows():
            if win.isVisible():
                ensure_overlay_zorder(
                    int(win.winId()),
                    owner_hwnd,
                    force_topmost=force_topmost,
                )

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
        if self._is_compact_pip:
            self._show_mini_pip_bar(auto_hide=True)
            return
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
            if self._skip_intro_pill is not None and self._skip_intro_pill.isVisible():
                right_margin = PIP_OVERLAY_MARGIN if self._is_pip else OVERLAY_MARGIN
                self._skip_intro_pill.position_above_bottom_right(
                    self.surface,
                    right_margin=right_margin,
                    bottom_offset=self._skip_pill_bottom_offset(),
                )
        self._restart_auto_hide()

    def _pip_outer_rect(self) -> QRect:
        """Return outer global frameGeometry of the active compact PiP window."""
        pip_win = self._overlay_owner if (self._is_compact_pip and self._overlay_owner is not None) else self.window()
        if pip_win is not None and pip_win.isVisible():
            return pip_win.frameGeometry()
        return QRect(self._surface_global_top_left(), self.surface.size())

    def _poll_pip_hover(self) -> None:
        """Lightweight ~45ms cursor poller driving instant, flicker-free PiP bar hover."""
        if not self._is_compact_pip or not self.isVisible():
            self._pip_hover_timer.stop()
            return
        pip_win = self._overlay_owner if self._overlay_owner is not None else self.window()
        if pip_win is not None and (not pip_win.isVisible() or pip_win.isMinimized()):
            self._hide_mini_pip_bar()
            self._pip_hover_timer.stop()
            return
        pos = QCursor.pos()
        if self._is_cursor_over_mini_pip(pos) or (
            self._mini_pip_bar_visible and bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        ):
            self._mini_pip_hide_timer.stop()
            self._show_mini_pip_bar(auto_hide=False)
        elif self._mini_pip_bar_visible and not self._mini_pip_hide_timer.isActive():
            self._mini_pip_hide_timer.start()

    def _show_mini_pip_bar(self, *, auto_hide: bool = False) -> None:
        if self._mini_pip_bar is None or not self._is_compact_pip or not self.isVisible():
            return
        pip_win = self._overlay_owner if self._overlay_owner is not None else self.window()
        if pip_win is not None and (pip_win.isMinimized() or not pip_win.isVisible()):
            return
        self.sync_overlay_geometry()
        if not self._mini_pip_bar_visible:
            self._mini_pip_bar.show()
            self._mini_pip_bar_visible = True
            self.raise_overlays()
        if not self._pip_hover_timer.isActive():
            self._pip_hover_timer.start()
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
        if not self._is_compact_pip or not self.isVisible():
            return False
        if self._pip_outer_rect().contains(global_pos):
            return True
        if (
            self._mini_pip_bar is not None
            and self._mini_pip_bar.isVisible()
            and self._mini_pip_bar.frameGeometry().contains(global_pos)
        ):
            return True
        return False

    def _on_mini_pip_hide_timeout(self) -> None:
        if not self._is_compact_pip:
            return
        if self._is_cursor_over_mini_pip(QCursor.pos()) or bool(
            QApplication.mouseButtons() & Qt.MouseButton.LeftButton
        ):
            self._mini_pip_hide_timer.stop()
            return
        self._hide_mini_pip_bar()

    def hide_overlays(self, force: bool = False) -> None:
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()
        if not force and (self._menu_open or self._is_compact_pip):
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
        if self._skip_intro_pill is not None and self._skip_intro_pill.isVisible():
            if force:
                self._skip_intro_pill.hide_pill()
            else:
                right_margin = PIP_OVERLAY_MARGIN if self._is_pip else OVERLAY_MARGIN
                self._skip_intro_pill.position_above_bottom_right(
                    self.surface,
                    right_margin=right_margin,
                    bottom_offset=self._skip_pill_bottom_offset(),
                )
        if force or not self._is_fullscreen or not self._is_active_view:
            self._set_cursor_hidden(False)
        else:
            self._set_cursor_hidden(True)

    def _on_surface_clicked(self) -> None:
        if self._is_compact_pip:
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
        if self._is_compact_pip:
            self._on_compact_pip_expand_clicked()
            return
        if self._screen_locked:
            self._show_unlock_chip()
            return
        self.fullscreen_toggle_requested.emit()

    def _on_surface_mouse_moved(self) -> None:
        if self._is_compact_pip:
            # Hover visibility is driven by the unified 45ms _pip_hover_timer.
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
            self.hide_skip_intro_pill()
            self.hide_stats_overlay()
            self.hide_overlays(force=True)
            return
        if self._is_compact_pip:
            if not self._is_pip and win is not None and not win.isActiveWindow():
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
        self._toggle_popup(self._video_popup, self._bottom_more_btn, direction="above")

    def _toggle_eq_popup(self) -> None:
        if self._eq_popup is not None:
            self._eq_popup.set_equalizer(self.controller.audio_equalizer, emit_signal=False)
            self._eq_popup.set_normalize(self.controller.audio_normalize, emit_signal=False)
        self._toggle_popup(self._eq_popup, self._bottom_more_btn, direction="above")

    def _toggle_sleep_popup(self) -> None:
        self._toggle_popup(self._sleep_popup, self._top_more_btn, direction="below")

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
        want = bool(enabled)
        self.controller.set_audio_normalize(want, show_osd=True)
        if self._eq_popup is not None:
            self._eq_popup.set_normalize(want, emit_signal=False)
        self._update_eq_button()
        self.audio_normalize_setting_changed.emit(want)

    def _on_night_mode_toggled(self, enabled: bool) -> None:
        target = NIGHT_MODE_ADJUSTMENTS if enabled else VideoAdjustments()
        self.controller.set_video_adjustments(target, show_osd=True)
        self._update_pic_button()
        self.video_adjustments_setting_changed.emit(target)

    def _on_cycle_view_mode_clicked(self) -> None:
        mode = self.controller.cycle_view_mode(show_osd=False)
        self._update_aspect_button()
        self.show_center_osd_pill(mode, 1100)

    def _on_chapters_changed(self, chapters: list) -> None:
        if self._seek_slider is not None:
            self._seek_slider.set_chapters(chapters)
        self._update_chapters_button()
        self._rebuild_chapter_skip_windows(chapters)

    def _compute_menu_below_pos(self, button: QPushButton, menu: QMenu) -> QPoint:
        """Compute global anchor position cleanly below a top-bar button, clamped to window/screen."""
        hint = menu.sizeHint()
        btn_bl = button.mapToGlobal(QPoint(0, button.height() + 6))
        x = btn_bl.x()
        y = btn_bl.y()

        # Clamp within owner window horizontally/vertically if available so it never clips outside player
        owner = self._owner_window
        if owner is not None and owner.isVisible():
            win_tl = owner.mapToGlobal(QPoint(0, 0))
            win_br = owner.mapToGlobal(QPoint(owner.width(), owner.height()))
            max_x = max(win_tl.x() + 6, win_br.x() - hint.width() - 6)
            x = max(win_tl.x() + 6, min(x, max_x))
            max_y = max(y, win_br.y() - hint.height() - 6)
            y = min(y, max_y)

        screen = QApplication.screenAt(btn_bl) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 6, min(x, avail.right() - hint.width() - 6))
            y = max(avail.top() + 6, min(y, avail.bottom() - hint.height() - 6))
        return QPoint(x, y)

    def _exec_menu_below(self, button: QPushButton | None, menu: QMenu) -> None:
        if button is None:
            return
        self.close_active_popup()
        if self._seek_slider is not None:
            self._seek_slider.hide_preview()
        self._menu_open = True
        self._auto_hide_timer.stop()
        try:
            anchor = self._compute_menu_below_pos(button, menu)
            menu.exec(anchor)
        finally:
            self._menu_open = False
            self._restart_auto_hide()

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

        self._exec_menu_below(self._chapters_btn, menu)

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
            x = anchor.x()
            y = anchor.y()
            owner = self._owner_window
            if owner is not None and owner.isVisible():
                win_tl = owner.mapToGlobal(QPoint(0, 0))
                win_br = owner.mapToGlobal(QPoint(owner.width(), owner.height()))
                if owner.width() >= hint.width() + 12:
                    x = max(win_tl.x() + 6, min(x, win_br.x() - hint.width() - 6))
                if owner.height() >= hint.height() + 12:
                    y = max(win_tl.y() + 6, min(y, win_br.y() - hint.height() - 6))
            # Clamp inside screen bounds horizontally/vertically
            screen = QApplication.screenAt(button.mapToGlobal(QPoint(0, 0))) or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                x = max(avail.left() + 6, min(x, avail.right() - hint.width() - 6))
                y = max(avail.top() + 6, min(y, avail.bottom() - hint.height() - 6))
            anchor = QPoint(x, y)
            menu.exec(anchor)
        finally:
            self._menu_open = False
            self._restart_auto_hide()

    def _build_top_more_menu(self) -> QMenu:
        menu = QMenu(self._owner_window or self)

        auto_act = QAction("Auto-Next", menu)
        auto_act.setCheckable(True)
        auto_act.setChecked(self._autoplay_next)
        auto_act.toggled.connect(self._on_autoplay_toggled)
        menu.addAction(auto_act)

        q_label = (
            f"Watch Later Queue ({self._queue_count})…"
            if self._queue_count > 0
            else "Watch Later Queue…"
        )
        queue_act = menu.addAction(q_label)
        queue_act.triggered.connect(self.queue_requested.emit)

        open_act = menu.addAction("Open File…   Ctrl+O")
        open_act.triggered.connect(self.open_file_requested.emit)

        if self.controller.hwdec_enabled:
            hw_detail = (
                self._hwdec_current
                if self._hwdec_current and self._hwdec_current != "no"
                else "auto-safe"
            )
            hw_text = f"HW Decoder: {hw_detail}"
        else:
            hw_text = "HW Decoder: Off (Software)"
        hw_act = QAction(hw_text, menu)
        hw_act.setCheckable(True)
        hw_act.setChecked(self.controller.hwdec_enabled)
        hw_act.triggered.connect(self._on_hw_toggle)
        menu.addAction(hw_act)

        menu.addSeparator()

        sleep_label = (
            f"Sleep Timer ({self._sleep_button_label})…"
            if self._sleep_active
            else "Sleep Timer…"
        )
        sleep_act = menu.addAction(sleep_label)
        sleep_act.triggered.connect(lambda: QTimer.singleShot(0, self._toggle_sleep_popup))

        stats_act = QAction("Stats for Nerds   I", menu)
        stats_act.setCheckable(True)
        stats_act.setChecked(self.stats_overlay_visible)
        stats_act.triggered.connect(self.toggle_stats_overlay)
        menu.addAction(stats_act)
        return menu

    def _show_top_more_menu(self) -> None:
        menu = self._build_top_more_menu()
        self._exec_menu_below(self._top_more_btn, menu)

    def _populate_audio_track_menu(self, menu: QMenu) -> None:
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

    def _build_bottom_more_menu(self) -> QMenu:
        menu = QMenu(self._owner_window or self)

        delay_ms = self.controller.audio_delay_ms
        audio_title = (
            f"Audio Track ({format_delay_ms(delay_ms)})"
            if delay_ms != 0
            else "Audio Track"
        )
        audio_menu = menu.addMenu(audio_title)
        self._populate_audio_track_menu(audio_menu)
        menu.addSeparator()

        eq = self.controller.audio_equalizer
        if self.controller.audio_normalize and eq.enabled and not eq.is_flat:
            eq_label = f"Audio Equalizer ({eq.preset_name} + Norm)…"
        elif self.controller.audio_normalize:
            eq_label = "Audio Equalizer (Normalize On)…"
        elif not eq.enabled:
            eq_label = "Audio Equalizer (Off)…"
        elif not eq.is_flat:
            eq_label = f"Audio Equalizer ({eq.preset_name})…"
        else:
            eq_label = "Audio Equalizer…"
        eq_act = menu.addAction(eq_label)
        eq_act.triggered.connect(lambda: QTimer.singleShot(0, self._toggle_eq_popup))

        adj = self.controller.video_adjustments
        if adj.is_night_mode:
            pic_label = "Picture Adjustments (Night Mode)…"
        elif not adj.is_default:
            pic_label = "Picture Adjustments (Custom)…"
        else:
            pic_label = "Picture Adjustments…"
        pic_act = menu.addAction(pic_label)
        pic_act.triggered.connect(lambda: QTimer.singleShot(0, self._toggle_video_popup))

        # Aspect Ratio / Crop / Zoom submenu
        aspect_root = menu.addMenu("Aspect Ratio / Crop / Zoom")
        aspect_menu = aspect_root.addMenu(f"Aspect Ratio ({self.controller.aspect_mode})   A")
        aspect_group = QActionGroup(aspect_menu)
        aspect_group.setExclusive(True)
        for label, _val in ASPECT_RATIOS:
            act = QAction(label, aspect_menu)
            act.setCheckable(True)
            act.setChecked(self.controller.aspect_mode == label)
            act.triggered.connect(lambda _c, lbl=label: self.controller.set_aspect_ratio(lbl))
            aspect_group.addAction(act)
            aspect_menu.addAction(act)

        crop_menu = aspect_root.addMenu(f"Crop ({self.controller.crop_mode})   C")
        crop_group = QActionGroup(crop_menu)
        crop_group.setExclusive(True)
        for label, _ratio in CROP_RATIOS:
            act = QAction(label, crop_menu)
            act.setCheckable(True)
            act.setChecked(self.controller.crop_mode == label)
            act.triggered.connect(lambda _c, lbl=label: self.controller.set_crop_mode(lbl))
            crop_group.addAction(act)
            crop_menu.addAction(act)

        zoom_menu = aspect_root.addMenu(f"Zoom ({self.controller.zoom_factor:g}x)")
        zoom_group = QActionGroup(zoom_menu)
        zoom_group.setExclusive(True)
        for factor in ZOOM_LEVELS:
            act = QAction(f"{factor:g}x", zoom_menu)
            act.setCheckable(True)
            act.setChecked(abs(self.controller.zoom_factor - factor) < 0.02)
            act.triggered.connect(lambda _c, z=factor: self.controller.set_zoom(z))
            zoom_group.addAction(act)
            zoom_menu.addAction(act)

        aspect_root.addSeparator()
        aspect_root.addAction("Cycle Zoom").triggered.connect(self.controller.cycle_zoom)
        aspect_root.addAction("Reset Aspect / Crop / Zoom").triggered.connect(
            self.controller.reset_video_geometry
        )

        # Bookmarks submenu
        bm_title = f"Bookmarks ({len(self._bookmarks)})" if self._bookmarks else "Bookmarks"
        bm_menu = menu.addMenu(bm_title)
        pos_str = format_time(max(0.0, self.controller.time_pos))
        add_act = bm_menu.addAction(f"Add Bookmark at {pos_str}…   Ctrl+B")
        add_act.setEnabled(self.controller.current_path is not None)
        add_act.triggered.connect(lambda: QTimer.singleShot(0, self.prompt_add_bookmark))
        bm_menu.addSeparator()
        if self._bookmarks:
            for bm in self._bookmarks:
                t_sec = bm.position_ms / 1000.0
                label = bm.label.strip() or format_time(t_sec)
                act = bm_menu.addAction(f"★ {format_time(t_sec)} — {label}")
                act.triggered.connect(lambda _c, sec=t_sec: self.controller.seek_absolute(sec))
            bm_menu.addSeparator()
            del_menu = bm_menu.addMenu("Delete Bookmark")
            for bm in self._bookmarks:
                t_sec = bm.position_ms / 1000.0
                label = bm.label.strip() or format_time(t_sec)
                dact = del_menu.addAction(f"Delete: {format_time(t_sec)} — {label}")
                dact.triggered.connect(
                    lambda _c, bid=bm.id: self.bookmark_delete_requested.emit(bid)
                )
            bm_menu.addAction("Clear All Bookmarks").triggered.connect(
                lambda: self.bookmarks_clear_requested.emit(self.controller.current_path or "")
            )
        else:
            empty_act = bm_menu.addAction("No bookmarks for this video")
            empty_act.setEnabled(False)

        menu.addSeparator()

        # Loop mode submenu
        cur_loop = self.controller.loop_mode
        loop_menu = menu.addMenu(f"Loop: {LOOP_LABELS.get(cur_loop, 'Off')}   L")
        loop_group = QActionGroup(loop_menu)
        loop_group.setExclusive(True)
        for mode in (LOOP_OFF, LOOP_SINGLE, LOOP_FOLDER):
            act = QAction(LOOP_LABELS[mode], loop_menu)
            act.setCheckable(True)
            act.setChecked(cur_loop == mode)
            act.triggered.connect(lambda _c, m=mode: self.controller.set_loop_mode(m))
            loop_group.addAction(act)
            loop_menu.addAction(act)

        # A-B Repeat
        a_val, b_val = self.controller.ab_loop
        if a_val is None and b_val is None:
            ab_label = "A-B Repeat: Set A   Shift+L"
        elif b_val is None:
            ab_label = f"A-B Repeat: Set B (A={format_time(a_val)})   Shift+L"
        else:
            ab_label = f"A-B Repeat: Clear ({format_time(a_val)}→{format_time(b_val)})   Shift+L"
        ab_act = menu.addAction(ab_label)
        ab_act.triggered.connect(self.controller.cycle_ab_loop)

        # Frame step (the extra button that previously sat between A-B and 1.0x)
        frame_act = menu.addAction("Next Frame   E")
        frame_act.triggered.connect(self.controller.frame_step)
        return menu

    def _show_bottom_more_menu(self) -> None:
        menu = self._build_bottom_more_menu()
        self._exec_menu_above(self._bottom_more_btn, menu)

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
        self._populate_audio_track_menu(menu)
        self._exec_menu_above(self._bottom_more_btn, menu)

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
        self._update_top_more_badge()

    def _on_seek_pressed(self) -> None:
        self._seeking = True
        self._auto_hide_timer.stop()

    def _update_time_labels(self, position: float | None, duration: float | None) -> None:
        dur = (
            float(duration)
            if (duration is not None and math.isfinite(duration) and duration > 0.0)
            else 0.0
        )
        if self._time_label is not None:
            self._time_label.setText(f"{format_time(position)} / {format_time(dur)}")
        if self._remaining_time_label is not None:
            rem = format_remaining_time(position, dur)
            if rem:
                text = f"({rem})"
                if self._remaining_time_label.text() != text:
                    self._remaining_time_label.setText(text)
                if self._remaining_time_label.isHidden():
                    self._remaining_time_label.setVisible(True)
            else:
                if self._remaining_time_label.text():
                    self._remaining_time_label.setText("")
                if not self._remaining_time_label.isHidden():
                    self._remaining_time_label.setVisible(False)

    def _on_seek_moved(self, value: int) -> None:
        if self._duration <= 0 or self._seek_slider is None:
            return
        target = (value / SEEK_SLIDER_MAX) * self._duration
        self._update_time_labels(target, self._duration)

    def _on_seek_released(self) -> None:
        self._seeking = False
        if self._duration > 0 and self._seek_slider is not None:
            target = (self._seek_slider.value() / SEEK_SLIDER_MAX) * self._duration
            self.controller.seek_absolute(target)
            self._update_time_labels(target, self._duration)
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
        if self._is_compact_pip:
            # Skip hidden SeekSlider / time label / skip pill work while in compact PiP.
            return
        self._update_skip_intro_pill(pos)
        if self._seeking:
            return
        self._update_time_labels(pos, self._duration)
        if self._seek_slider is not None and self._duration > 0:
            slider_val = int(max(0.0, min(1.0, pos / self._duration)) * SEEK_SLIDER_MAX)
            self._seek_slider.blockSignals(True)
            self._seek_slider.setValue(slider_val)
            self._seek_slider.blockSignals(False)

    def _on_duration(self, duration: float) -> None:
        self._duration = duration
        if self._seek_slider is not None:
            self._seek_slider.set_media_source(self.controller.current_path, duration)
        self._update_time_labels(self.controller.time_pos, duration)
        self._rebuild_chapter_skip_windows()

    def _on_pause(self, paused: bool) -> None:
        if self._play_btn is not None:
            self._play_btn.set_icon_kind("play" if paused else "pause")
        if self._mini_pip_play_btn is not None:
            self._mini_pip_play_btn.set_icon_kind("play" if paused else "pause")
        if paused:
            self.save_current_progress()
            if not self._is_compact_pip:
                self._update_time_labels(self.controller.time_pos, self._duration)
                self.show_overlays()
                self._auto_hide_timer.stop()
        else:
            if (self._is_active_view or self._is_compact_pip) and self.controller.current_path:
                self._save_timer.start()
            if not self._is_compact_pip:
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

    def _on_loop_mode(self, _mode: str) -> None:
        self._update_bottom_more_badge()

    def _on_ab_loop(self, a_sec: Any, b_sec: Any) -> None:
        a_val = float(a_sec) if a_sec is not None else None
        b_val = float(b_sec) if b_sec is not None else None
        if self._seek_slider is not None:
            self._seek_slider.set_ab_markers(a_val, b_val)
        self._update_bottom_more_badge()

    def _update_aspect_button(self) -> None:
        if self._aspect_cycle_btn is not None:
            mode = self.controller.view_mode
            mode_icons = {
                "Fit to Screen": "aspect_fit",
                "Stretch": "aspect_stretch",
                "Crop": "aspect_crop",
                "100%": "aspect_100",
            }
            icon_kind = mode_icons.get(mode)
            if icon_kind is not None:
                self._aspect_cycle_btn.setProperty("aspectLabel", "")
                self._aspect_cycle_btn.set_icon_kind(icon_kind)
                self._aspect_cycle_btn.setFixedSize(40 if icon_kind == "aspect_100" else 30, 28)
                self._aspect_cycle_btn.setToolTip(f"Aspect Ratio: {mode} (click to cycle)")
            else:
                self._aspect_cycle_btn.setProperty("aspectLabel", mode)
                self._aspect_cycle_btn.set_icon_kind("aspect_text")
                fm = QFontMetrics(self._aspect_cycle_btn.font())
                btn_w = max(38, fm.horizontalAdvance(mode) + 12)
                self._aspect_cycle_btn.setFixedSize(btn_w, 28)
                self._aspect_cycle_btn.setToolTip(
                    f"Aspect Ratio: {mode} (click to reset to Fit to Screen)"
                )
            is_non_default = mode != VIEW_MODES[0][0]
            self._aspect_cycle_btn.setProperty("activeState", is_non_default)
            _repolish(self._aspect_cycle_btn)
            self._aspect_cycle_btn.update()
        self._update_bottom_more_badge()

    def _on_video_adjustments_changed(self, _adj: VideoAdjustments) -> None:
        self._update_pic_button()

    def _update_pic_button(self) -> None:
        adj = self.controller.video_adjustments
        night_on = bool(adj.is_night_mode)
        if self._night_mode_btn is not None:
            self._night_mode_btn.blockSignals(True)
            self._night_mode_btn.setChecked(night_on)
            self._night_mode_btn.blockSignals(False)
            self._night_mode_btn.setProperty("activeState", night_on)
            state_lbl = "On" if night_on else "Off"
            self._night_mode_btn.setToolTip(f"Picture Night Mode: {state_lbl}")
            _repolish(self._night_mode_btn)
        if self._video_popup is not None:
            self._video_popup.set_adjustments(adj, emit_signal=False)
        self._update_bottom_more_badge()

    def _on_audio_equalizer_changed(self, _eq: AudioEqualizer) -> None:
        self._update_eq_button()

    def _update_eq_button(self) -> None:
        if self._eq_popup is not None:
            self._eq_popup.set_normalize(bool(self.controller.audio_normalize), emit_signal=False)
        self._update_bottom_more_badge()

    def _update_audio_button(self) -> None:
        self._update_bottom_more_badge()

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
        self._update_pic_button()
        self._update_aspect_button()
        self.sync_overlay_geometry()
        self.show_overlays()

    def shutdown(self) -> None:
        self.save_current_progress()
        self._save_timer.stop()
        self._cursor_timer.stop()
        self._pip_hover_timer.stop()
        self._pip_resize_timer.stop()
        self._auto_hide_timer.stop()
        self._mini_pip_hide_timer.stop()
        self.surface.cancel_pending_click()
        self._screen_locked = False
        self._in_mini_pip = False
        self.hide_speed_hold_pill()
        self.hide_center_osd_pill()
        self.hide_skip_intro_pill()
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
            self._center_osd_pill,
            self._skip_intro_pill,
            self._stats_overlay,
        ):
            if win is not None:
                win.close()
        self.controller.shutdown()
