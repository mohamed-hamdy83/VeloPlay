"""Main application window wiring LibraryDatabase, LibraryScanner, Views, and Player."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QIcon, QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFileDialog,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from send2trash import send2trash

from src.config import APP_NAME, SUBTITLE_EXTENSIONS, VIDEO_EXTENSIONS, get_app_icon_path
from src.database.db import LibraryDatabase
from src.library.models import (
    REMEMBER_FOLDER_PREFS_SETTING_KEY,
    FolderRecord,
    VideoRecord,
    format_display_filename,
    format_display_folder_name,
    format_file_size,
    normalize_fs_path,
)
from src.library.scanner import LibraryScanner, scan_folder_immediate
from src.player.adjustments import (
    AUTO_PIP_ON_MINIMIZE_SETTING_KEY,
    BACKGROUND_AUDIO_SETTING_KEY,
    AudioEqualizer,
    VideoAdjustments,
    load_audio_equalizer,
    load_audio_normalize,
    load_video_adjustments,
    save_audio_equalizer,
    save_audio_normalize,
    save_video_adjustments,
)
from src.player.mpv_widget import DELAY_STEP_MS, LOOP_FOLDER, LOOP_OFF, LOOP_SINGLE, SPEED_STEP
from src.player.pip_window import (
    PIP_CLAMP_MARGIN,
    PIP_DEFAULT_HEIGHT,
    PIP_DEFAULT_MARGIN,
    PIP_DEFAULT_WIDTH,
    PIP_MAX_WIDTH_RATIO,
    PIP_MIN_WIDTH,
    PipWindow,
    clamp_rect_within_bounds,
    compute_pip_size_for_width,
)
from src.player.player_view import PlayerView
from src.player.smtc import (
    MEDIA_ACTION_DEBOUNCE_SEC,
    STATUS_CLOSED,
    STATUS_PAUSED,
    STATUS_PLAYING,
    STATUS_STOPPED,
    SmtcController,
)
from src.player.subtitles import load_subtitle_style, save_subtitle_style
from src.services.single_instance import SingleInstanceServer
from src.ui.dialogs import (
    BatchDeleteConfirmDialog,
    FolderDropDialog,
    LibraryStatsDialog,
    RenameVideoDialog,
    RootFoldersDialog,
    WatchLaterDialog,
)
from src.ui.folder_detail_view import FolderDetailView
from src.ui.library_view import LibraryView
from src.ui.subtitle_dialogs import (
    OpenSubtitlesDialog,
    SettingsDialog,
    SubtitleStyleDialog,
)
from src.win32_utils import (
    apply_dark_titlebar,
    bring_window_to_front,
    move_to_recycle_bin,
    open_in_explorer,
)

log = logging.getLogger(__name__)

# Keep strong references to any background update download QThread detached during
# shutdown so Python/Qt never destroy a running thread (Velopack has no cancel token).
_DETACHED_UPDATE_THREADS: set[object] = set()

# Win32 WM_NCHITTEST constants for borderless PiP edge/corner resizing
_WM_NCHITTEST = 0x0084
_HTLEFT = 10
_HTRIGHT = 11
_HTTOP = 12
_HTTOPLEFT = 13
_HTTOPRIGHT = 14
_HTBOTTOM = 15
_HTBOTTOMLEFT = 16
_HTBOTTOMRIGHT = 17
_PIP_RESIZE_BORDER = 6

# Win32 WM_APPCOMMAND media constants (fallback when SMTC is unavailable)
_WM_APPCOMMAND = 0x0319
_APPCOMMAND_MASK = 0x0FFF
_APPCOMMAND_MEDIA_MAP: dict[int, str] = {
    11: "next",      # APPCOMMAND_MEDIA_NEXTTRACK
    12: "previous",  # APPCOMMAND_MEDIA_PREVIOUSTRACK
    13: "stop",      # APPCOMMAND_MEDIA_STOP
    14: "toggle",    # APPCOMMAND_MEDIA_PLAY_PAUSE
    46: "play",      # APPCOMMAND_MEDIA_PLAY
    47: "pause",     # APPCOMMAND_MEDIA_PAUSE
}
_QT_MEDIA_KEY_MAP: dict[Qt.Key, str] = {
    Qt.Key.Key_MediaTogglePlayPause: "toggle",
    Qt.Key.Key_MediaPlay: "play",
    Qt.Key.Key_MediaPause: "pause",
    Qt.Key.Key_MediaNext: "next",
    Qt.Key.Key_MediaPrevious: "previous",
    Qt.Key.Key_MediaStop: "stop",
}
_MINI_PIP_W = PIP_DEFAULT_WIDTH
_MINI_PIP_H = PIP_DEFAULT_HEIGHT
_MINI_PIP_MARGIN = PIP_DEFAULT_MARGIN
_MINI_PIP_CLAMP_MARGIN = PIP_CLAMP_MARGIN
_PIP_DEFAULT_W = PIP_DEFAULT_WIDTH
_PIP_DEFAULT_H = PIP_DEFAULT_HEIGHT
_PIP_MIN_W = PIP_MIN_WIDTH
_PIP_MIN_H = 146
_NORMAL_MIN_W = 940
_NORMAL_MIN_H = 560
SPACE_HOLD_THRESHOLD_MS = 250
SPACE_HOLD_SPEED = 2.0


def _is_text_input_widget(widget: QWidget | None) -> bool:
    """Return True if focus currently sits inside a text-entry or spin/combo control."""
    cur = widget
    while cur is not None:
        if isinstance(
            cur,
            (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox),
        ):
            return True
        cur = cur.parentWidget()
    return False


class _LayeredHost(QWidget):
    """Central container keeping PlayerView layered over QStackedWidget without reparenting."""

    def __init__(self, on_resized, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_resized = on_resized

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._on_resized()


def _format_sleep_countdown(seconds: int) -> str:
    rem = max(0, int(seconds))
    hours, r = divmod(rem, 3600)
    mins, secs = divmod(r, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


class MainWindow(QMainWindow):
    """Top-level window hosting Library View, Folder Detail View, and Player View."""

    PAGE_LIBRARY = 0
    PAGE_FOLDER = 1
    PAGE_PLAYER = 2

    def __init__(
        self,
        initial_video: str | None = None,
        db_path: Path | str | None = None,
        thumbs_dir: Path | None = None,
        ipc_server: SingleInstanceServer | None = None,
        smtc: SmtcController | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        icon_path = get_app_icon_path()
        self._app_icon = QIcon(str(icon_path)) if icon_path is not None else QIcon()
        if not self._app_icon.isNull():
            self.setWindowIcon(self._app_icon)
        self.resize(1280, 780)
        self.setMinimumSize(_NORMAL_MIN_W, _NORMAL_MIN_H)
        self.setAcceptDrops(True)

        self._initial_video = initial_video
        self._ipc_server = ipc_server
        self._is_fullscreen = False
        self._is_pip = False
        self._in_mini_pip = False
        self._mini_pip_pos: QPoint | None = None
        self._auto_pip_size: QSize | None = None
        self._toggling_pip = False
        self._entering_auto_pip = False
        self._normal_window_flags = self.windowFlags()
        self._last_normal_geometry: QRect | None = None
        self._pre_pip_geometry: QRect | None = None
        self._pre_pip_maximized = False
        self._last_pip_geometry: QRect | None = None
        self._background_audio_enabled = False
        self._auto_pip_on_minimize = True
        self._remember_folder_prefs = True
        self._was_minimized = False
        self._paused_for_minimize = False

        # Hold-Space 2.0x state (player-scoped eventFilter)
        self._space_pressed = False
        self._space_hold_active = False
        self._space_hold_elapsed = False
        self._space_press_ts: float | None = None
        self._space_saved_speed: float | None = None
        self._space_hold_timer = QTimer(self)
        self._space_hold_timer.setSingleShot(True)
        self._space_hold_timer.setInterval(SPACE_HOLD_THRESHOLD_MS)
        self._space_hold_timer.timeout.connect(self._on_space_hold_timeout)
        self._event_filter_installed = False
        self._global_shortcuts: list[QShortcut] = []
        self._player_shortcuts: list[QShortcut] = []
        self._return_page = self.PAGE_LIBRARY
        self._playlist: list[VideoRecord] = []
        self._playlist_index = -1
        self._had_media_playback = False
        self._last_media_action_ts: dict[str, float] = {}
        self._closing = False
        self._signals_disconnected = False

        # Sleep Timer state (monotonic deadline avoids clock-drift issues)
        self._sleep_mode: str = ""  # "" | "duration" | "episode"
        self._sleep_action: str = "pause"  # "pause" | "close"
        self._sleep_deadline: float | None = None
        self._sleep_preset_minutes: int | None = None
        self._sleep_timer = QTimer(self)
        self._sleep_timer.setInterval(1000)
        self._sleep_timer.timeout.connect(self._on_sleep_timer_tick)

        # Core services: main-thread SQLite DB + background QThreadPool scanner
        self.db = LibraryDatabase(db_path=db_path, parent=self)
        self.scanner = LibraryScanner(thumbs_dir=thumbs_dir, parent=self)
        self._connect_db_and_scanner()

        # Debounce rapid slider persistence so dragging never hammers SQLite
        self._pending_volume: float | None = None
        self._volume_save_timer = QTimer(self)
        self._volume_save_timer.setSingleShot(True)
        self._volume_save_timer.setInterval(400)
        self._volume_save_timer.timeout.connect(self._flush_volume_setting)

        self._pending_video_adj: VideoAdjustments | None = None
        self._video_adj_save_timer = QTimer(self)
        self._video_adj_save_timer.setSingleShot(True)
        self._video_adj_save_timer.setInterval(250)
        self._video_adj_save_timer.timeout.connect(self._flush_video_adj_setting)

        self._pending_eq: AudioEqualizer | None = None
        self._eq_save_timer = QTimer(self)
        self._eq_save_timer.setSingleShot(True)
        self._eq_save_timer.setInterval(250)
        self._eq_save_timer.timeout.connect(self._flush_eq_setting)

        # Layered central host keeps PlayerView parented inside MainWindow permanently
        # so switching between Full Player View and Library Mini-PiP never recreates the HWND.
        self._central_host = _LayeredHost(self._sync_player_view_geometry, self)
        self.setCentralWidget(self._central_host)

        host_layout = QVBoxLayout(self._central_host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(0)

        self.stack = QStackedWidget(self._central_host)
        host_layout.addWidget(self.stack)

        self.library_view = LibraryView(self.db, self.stack)
        self.folder_view = FolderDetailView(self.db, self.stack)
        self._player_slot = QWidget(self.stack)
        self._player_slot.setStyleSheet("background-color: #000000;")

        self.stack.addWidget(self.library_view)  # PAGE_LIBRARY (0)
        self.stack.addWidget(self.folder_view)   # PAGE_FOLDER (1)
        self.stack.addWidget(self._player_slot)  # PAGE_PLAYER (2)

        self.player_view = PlayerView(self._central_host, thumbs_dir=thumbs_dir)
        self.player_view.hide()
        self._load_player_defaults()
        self.player_view.attach_overlays(self)

        self._pip_window = PipWindow(
            self,
            aspect_provider=lambda: self.player_view.controller.video_aspect_ratio,
            interactive_widgets_provider=lambda: self.player_view.compact_pip_buttons,
            max_width_provider=(
                lambda: self._manual_pip_max_width() if self._is_pip else self._auto_pip_max_width()
            ),
        )
        self._pip_window.geometry_changed.connect(self._on_auto_pip_window_geometry_changed)
        self._pip_window.sizemove_started.connect(
            lambda: self.player_view.set_pip_sizemove_active(True)
        )
        self._pip_window.sizemove_finished.connect(self._on_pip_sizemove_finished)
        self._pip_window.live_rect_changed.connect(self.player_view.sync_pip_bar_position_fast)
        self._pip_window.close_requested.connect(self._on_pip_window_close_requested)

        self._connect_views()

        self._update_worker = None
        self._update_download_worker = None
        self._update_progress_dialog = None
        self._update_download_cancelled = False
        self._startup_update_check_done = False
        self._update_startup_timer = QTimer(self)
        self._update_startup_timer.setSingleShot(True)
        self._update_startup_timer.timeout.connect(lambda: self.start_update_check(is_manual=False))
        self._apply_saved_theme()
        self._setup_shortcuts()
        self._set_player_shortcuts_enabled(False)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._event_filter_installed = True
        self._on_queue_changed()
        self._update_playlist_nav()
        self._refresh_sleep_timer_ui()
        self._smtc = smtc if smtc is not None else SmtcController(parent=self)
        self._connect_smtc()
        self._connect_ipc_server()
        self.library_view.refresh()
        self._schedule_startup_update_check()

    def _load_player_defaults(self) -> None:
        hwdec_enabled = self.db.get_setting("hwdec_enabled", "1") != "0"
        autoplay_next = self.db.get_setting("autoplay_next", "1") != "0"
        self._background_audio_enabled = self.db.get_setting(BACKGROUND_AUDIO_SETTING_KEY, "0") != "0"
        self._auto_pip_on_minimize = self.db.get_setting(AUTO_PIP_ON_MINIMIZE_SETTING_KEY, "1") != "0"
        self._remember_folder_prefs = self.db.get_setting(REMEMBER_FOLDER_PREFS_SETTING_KEY, "1") != "0"
        try:
            saved_vol = float(self.db.get_setting("volume", "100"))
        except ValueError:
            saved_vol = 100.0
        saved_sub_style = load_subtitle_style(self.db)
        saved_video_adj = load_video_adjustments(self.db)
        saved_eq = load_audio_equalizer(self.db)
        saved_norm = load_audio_normalize(self.db)
        self.player_view.configure_defaults(
            hwdec_enabled=hwdec_enabled,
            autoplay_next=autoplay_next,
            volume=saved_vol,
            subtitle_style=saved_sub_style,
            video_adjustments=saved_video_adj,
            audio_equalizer=saved_eq,
            audio_normalize=saved_norm,
        )

    def _schedule_volume_save(self, volume: float) -> None:
        self._pending_volume = max(0.0, min(200.0, float(volume)))
        self._volume_save_timer.start()

    def _flush_volume_setting(self) -> None:
        if self._pending_volume is not None:
            self.db.set_setting("volume", f"{int(round(self._pending_volume))}")
            self._pending_volume = None

    def _schedule_video_adj_save(self, adj: VideoAdjustments) -> None:
        self._pending_video_adj = adj.normalized()
        self._video_adj_save_timer.start()

    def _flush_video_adj_setting(self) -> None:
        if self._pending_video_adj is not None:
            save_video_adjustments(self.db, self._pending_video_adj)
            self._pending_video_adj = None

    def _schedule_eq_save(self, eq: AudioEqualizer) -> None:
        self._pending_eq = eq.normalized()
        self._eq_save_timer.start()

    def _flush_eq_setting(self) -> None:
        if self._pending_eq is not None:
            save_audio_equalizer(self.db, self._pending_eq)
            self._pending_eq = None

    def _connect_db_and_scanner(self) -> None:
        # All DB writes routed strictly through Qt signals/slots on the main thread
        self.scanner.scan_results_ready.connect(self.db.apply_scan_results)
        self.scanner.single_folder_results_ready.connect(self.db.apply_single_folder_results)
        self.scanner.metadata_ready.connect(self.db.on_metadata_ready)
        self.scanner.thumbnail_ready.connect(self.db.on_thumbnail_ready)
        self.db.metadata_needed.connect(self.scanner.queue_metadata)

        # UI refresh signals
        self.db.library_changed.connect(self._on_library_changed)
        self.db.folders_changed.connect(self._on_library_changed)
        self.db.video_updated.connect(lambda _vid: self._on_library_changed())
        self.db.roots_changed.connect(self._on_library_changed)
        self.db.queue_changed.connect(self._on_queue_changed)
        self.db.bookmarks_changed.connect(self._on_bookmarks_changed)

        self.scanner.scan_started.connect(lambda: self.library_view.set_scan_status(True, 1))
        self.scanner.scan_progress.connect(
            lambda rem: self.library_view.set_scan_status(rem > 0, rem)
        )
        self.scanner.scan_idle.connect(lambda: self.library_view.set_scan_status(False, 0))

    def _connect_ipc_server(self) -> None:
        if self._ipc_server is None:
            return
        self._ipc_server.open_file_requested.connect(self.open_external_video)
        self._ipc_server.activate_requested.connect(self._bring_to_front)

    def _connect_views(self) -> None:
        # Library View
        self.library_view.add_root_requested.connect(self.add_root_folder_dialog)
        self.library_view.manage_roots_requested.connect(self.open_root_folders_dialog)
        self.library_view.queue_requested.connect(self.open_watch_later_dialog)
        self.library_view.stats_requested.connect(self.open_stats_dialog)
        self.library_view.settings_requested.connect(self.open_settings_dialog)
        self.library_view.set_update_action_handler(self._prompt_for_update)
        self.library_view.rescan_requested.connect(self.rescan_all_roots)
        self.library_view.open_file_requested.connect(self.open_file_dialog)
        self.library_view.return_to_player_requested.connect(self.show_player_view)
        self.library_view.folder_opened.connect(self.show_folder_view)
        self.library_view.folder_resume_requested.connect(self.resume_folder)
        self.library_view.video_play_requested.connect(self._play_video_record)
        self.library_view.explorer_requested.connect(open_in_explorer)
        self.library_view.delete_folders_batch_requested.connect(self.delete_folders_to_recycle_bin)

        # Folder Detail View
        self.folder_view.back_requested.connect(self.show_library_view)
        self.folder_view.play_video_requested.connect(self._play_video_record_with_playlist)
        self.folder_view.rename_video_requested.connect(self.rename_video)
        self.folder_view.delete_video_requested.connect(self.delete_video_to_recycle_bin)
        self.folder_view.delete_videos_batch_requested.connect(self.delete_videos_to_recycle_bin)
        self.folder_view.explorer_requested.connect(open_in_explorer)

        # Player View
        self.player_view.back_requested.connect(self._on_player_back)
        self.player_view.open_file_requested.connect(self.open_file_dialog)
        self.player_view.queue_requested.connect(self.open_watch_later_dialog)
        self.player_view.fullscreen_toggle_requested.connect(self.toggle_fullscreen)
        self.player_view.pip_toggle_requested.connect(self.toggle_pip)
        self.player_view.mini_pip_expand_requested.connect(self.show_player_view)
        self.player_view.mini_pip_close_requested.connect(self._on_mini_pip_close)
        self.player_view.mini_pip_drag_requested.connect(self._on_mini_pip_drag)
        self.player_view.close_window_requested.connect(self.close)
        self.player_view.sleep_timer_duration_requested.connect(self.set_sleep_timer_minutes)
        self.player_view.sleep_timer_end_of_episode_requested.connect(self.set_sleep_timer_end_of_episode)
        self.player_view.sleep_timer_action_changed.connect(self.set_sleep_timer_action)
        self.player_view.sleep_timer_cancel_requested.connect(self.cancel_sleep_timer)
        self.player_view.prev_requested.connect(self.play_prev_in_playlist)
        self.player_view.next_requested.connect(self.play_next_in_playlist)
        self.player_view.video_finished.connect(self._on_video_finished)
        self.player_view.subtitle_style_requested.connect(self.open_subtitle_style_dialog)
        self.player_view.opensubtitles_requested.connect(self.open_opensubtitles_dialog)
        self.player_view.load_subtitle_file_requested.connect(self.open_subtitle_file_dialog)
        self.player_view.error_occurred.connect(self._on_player_error)
        self.player_view.progress_save_requested.connect(self.db.on_playback_progress)
        self.player_view.audio_delay_save_requested.connect(self.db.on_audio_delay_changed)
        self.player_view.sub_delay_save_requested.connect(self.db.on_sub_delay_changed)
        self.player_view.hwdec_setting_changed.connect(
            lambda enabled: self.db.set_setting("hwdec_enabled", "1" if enabled else "0")
        )
        self.player_view.autoplay_setting_changed.connect(
            lambda enabled: self.db.set_setting("autoplay_next", "1" if enabled else "0")
        )
        self.player_view.volume_setting_changed.connect(self._schedule_volume_save)
        self.player_view.video_adjustments_setting_changed.connect(self._schedule_video_adj_save)
        self.player_view.audio_equalizer_setting_changed.connect(self._schedule_eq_save)
        self.player_view.audio_normalize_setting_changed.connect(
            lambda enabled: save_audio_normalize(self.db, enabled)
        )
        self.player_view.bookmark_add_requested.connect(self._on_bookmark_add_requested)
        self.player_view.bookmark_delete_requested.connect(self.db.delete_bookmark)
        self.player_view.bookmarks_clear_requested.connect(self._on_bookmarks_clear_requested)
        self.player_view.user_audio_lang_changed.connect(self._on_user_audio_lang_changed)
        self.player_view.user_sub_lang_changed.connect(self._on_user_sub_lang_changed)
        self.player_view.user_speed_changed.connect(self._on_user_speed_changed)
        self.player_view.screen_lock_changed.connect(self._on_screen_lock_changed)
        self.player_view.controller.loop_mode_changed.connect(lambda _m: self._update_playlist_nav())
        self.player_view.controller.pause_changed.connect(
            lambda _paused: self._sync_smtc_status(),
            Qt.ConnectionType.QueuedConnection,
        )
        self.player_view.controller.stopped.connect(
            self._sync_smtc_status,
            Qt.ConnectionType.QueuedConnection,
        )

    def _connect_smtc(self) -> None:
        self._smtc.play_requested.connect(lambda: self._handle_media_action("play"))
        self._smtc.pause_requested.connect(lambda: self._handle_media_action("pause"))
        self._smtc.next_requested.connect(lambda: self._handle_media_action("next"))
        self._smtc.previous_requested.connect(lambda: self._handle_media_action("previous"))
        self._smtc.stop_requested.connect(lambda: self._handle_media_action("stop"))

    def _sync_smtc_status(self) -> None:
        c = self.player_view.controller
        if not c.current_path:
            self._smtc.set_status(STATUS_STOPPED if self._had_media_playback else STATUS_CLOSED)
            return
        self._smtc.set_status(STATUS_PAUSED if c.is_paused else STATUS_PLAYING)

    def _handle_media_action(self, action: str, *, from_fallback: bool = False) -> bool:
        """Dispatch SMTC or fallback media-key action with ~150 ms bounce protection."""
        if from_fallback and self._smtc.is_available:
            return False

        bucket = "play_pause" if action in ("toggle", "play", "pause") else action
        now = time.monotonic()
        last = self._last_media_action_ts.get(bucket)
        if last is not None and (now - last) < MEDIA_ACTION_DEBOUNCE_SEC:
            return False
        self._last_media_action_ts[bucket] = now

        c = self.player_view.controller
        if action == "toggle":
            if c.current_path:
                c.toggle_pause()
                self._sync_smtc_status()
        elif action == "play":
            if c.current_path:
                c.set_pause(False)
                c.show_osd("Playing", 900)
                self._sync_smtc_status()
        elif action == "pause":
            if c.current_path:
                c.set_pause(True)
                c.show_osd("Paused", 900)
                self._sync_smtc_status()
        elif action == "next":
            self.play_next_in_playlist()
        elif action == "previous":
            self.play_prev_in_playlist()
        elif action == "stop":
            if c.current_path:
                self.player_view.save_current_progress()
                self._mini_pip_pos = None
                self._exit_mini_pip(hide_player=True)
                self.player_view.stop_and_clear()
                self.library_view.return_btn.setVisible(False)
                if self.stack.currentIndex() == self.PAGE_PLAYER:
                    self._on_player_back()
                self._smtc.set_status(STATUS_STOPPED)
            elif self._had_media_playback:
                self._smtc.set_status(STATUS_STOPPED)
        else:
            return False
        return True

    def _apply_saved_theme(self) -> None:
        from src.theme import apply_app_theme, load_theme_settings  # noqa: PLC0415

        theme_id, accent_id = load_theme_settings(self.db)
        self._apply_theme(theme_id, accent_id)

    def _apply_theme(self, theme_id: str, accent_id: str) -> None:
        from src.theme import apply_app_theme  # noqa: PLC0415

        tokens = apply_app_theme(QApplication.instance(), theme_id, accent_id)
        if hasattr(self, "_pip_window") and self._pip_window is not None:
            self._pip_window.apply_accent_color(tokens["accent_light"])

    def _schedule_startup_update_check(self) -> None:
        from src.update_checker import CHECK_UPDATES_SETTING_KEY  # noqa: PLC0415

        if self._startup_update_check_done:
            return
        if self.db.get_setting(CHECK_UPDATES_SETTING_KEY, "1") == "0":
            return
        self._update_startup_timer.start(2500)

    def start_update_check(self, *, is_manual: bool = False) -> None:
        from src.update_checker import UpdateCheckWorker  # noqa: PLC0415

        if not is_manual:
            if self._startup_update_check_done:
                return
            self._startup_update_check_done = True
        if self._update_worker is not None and self._update_worker.isRunning():
            return
        if self._update_download_worker is not None and self._update_download_worker.isRunning():
            if is_manual:
                QMessageBox.information(
                    self,
                    "Check for Updates",
                    "An update download is still finishing in the background. Please try again shortly.",
                )
            return
        worker = UpdateCheckWorker(is_manual=is_manual, parent=self)
        worker.update_checked.connect(self._on_update_checked)
        self._update_worker = worker
        worker.start()

    def _on_update_checked(self, info: object | None, is_manual: bool) -> None:
        if info is not None and getattr(info, "is_update_available", False):
            self.library_view.set_available_update(info)
            if is_manual:
                self._prompt_for_update(info)
        elif is_manual:
            if info is None:
                QMessageBox.information(
                    self,
                    "Check for Updates",
                    "Could not check for updates right now. Please try again later.",
                )
            else:
                QMessageBox.information(
                    self,
                    "Up to Date",
                    f"You are running the latest version (v{info.current_version}).",
                )

    def _open_update_release_url(self, info: object) -> None:
        from PySide6.QtCore import QUrl  # noqa: PLC0415
        from PySide6.QtGui import QDesktopServices  # noqa: PLC0415

        url = str(getattr(info, "release_url", "") or "").strip()
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _prompt_for_update(self, info: object) -> None:
        can_in_app = bool(
            getattr(info, "can_in_app_update", False)
            and getattr(info, "velopack_update", None) is not None
        )
        latest = getattr(info, "latest_version", "")
        current = getattr(info, "current_version", "")
        if not can_in_app:
            reply = QMessageBox.information(
                self,
                "Update Available",
                f"VeloPlay v{latest} is available (current: v{current}).\n\n"
                "Open the release page in your browser?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._open_update_release_url(info)
            return

        size_bytes = int(getattr(info, "package_size", 0) or 0)
        size_line = (
            f"\nDownload size: ~{size_bytes / (1024 * 1024):.1f} MiB"
            if size_bytes > 0
            else ""
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Update Available")
        box.setText(f"VeloPlay v{latest} is available (current: v{current}).{size_line}")
        box.setInformativeText("Would you like to download and install this update now?")
        download_btn = box.addButton(
            "Download && Install", QMessageBox.ButtonRole.AcceptRole
        )
        notes_btn = box.addButton("Release Notes", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(download_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked == download_btn:
            self._start_update_download(info)
        elif clicked == notes_btn:
            self._open_update_release_url(info)

    def _start_update_download(self, info: object) -> None:
        from PySide6.QtWidgets import QProgressDialog  # noqa: PLC0415

        from src.update_checker import UpdateDownloadWorker  # noqa: PLC0415

        if self._update_download_worker is not None and self._update_download_worker.isRunning():
            return

        self._update_download_cancelled = False
        latest = getattr(info, "latest_version", "")
        dlg = QProgressDialog(
            f"Downloading VeloPlay v{latest}…",
            "Cancel",
            0,
            100,
            self,
        )
        dlg.setWindowTitle("Updating VeloPlay")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setValue(0)
        dlg.canceled.connect(self._on_update_download_cancelled)
        self._update_progress_dialog = dlg
        dlg.show()

        worker = UpdateDownloadWorker(info, parent=self)  # type: ignore[arg-type]
        worker.progress.connect(dlg.setValue)
        worker.download_finished.connect(self._on_update_downloaded)
        worker.finished.connect(lambda w=worker: self._on_update_download_worker_finished(w))
        self._update_download_worker = worker
        worker.start()

    def _on_update_download_worker_finished(self, worker: object) -> None:
        if self._update_download_worker is worker:
            self._update_download_worker = None
        if hasattr(worker, "deleteLater"):
            worker.deleteLater()  # type: ignore[attr-defined]

    def _on_update_download_cancelled(self) -> None:
        # Velopack's download_updates has no cancellation token, so we hide the dialog
        # and ignore completion rather than force-terminating the background QThread.
        self._update_download_cancelled = True
        if self._update_progress_dialog is not None:
            self._update_progress_dialog.hide()

    def _on_update_downloaded(self, success: bool, info: object, error_msg: str) -> None:
        from src.update_checker import apply_velopack_update  # noqa: PLC0415

        # Capture cancellation before close(): PySide6's QProgressDialog.close() emits
        # `canceled` synchronously, which would otherwise flip our flag to True.
        was_cancelled = self._update_download_cancelled
        dlg = self._update_progress_dialog
        self._update_progress_dialog = None
        if dlg is not None:
            dlg.blockSignals(True)
            dlg.close()
            dlg.deleteLater()
        self._update_download_cancelled = False

        if was_cancelled:
            return

        if not success:
            reply = QMessageBox.warning(
                self,
                "Update Download Failed",
                f"Could not download the update: {error_msg}\n\n"
                "Open the release page in your browser instead?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._open_update_release_url(info)
            return

        latest = getattr(info, "latest_version", "")
        reply = QMessageBox.question(
            self,
            "Restart to Update",
            f"VeloPlay v{latest} has been downloaded and is ready to install.\n\n"
            "Restart VeloPlay now to finish updating?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._flush_volume_setting()
            self._flush_video_adj_setting()
            self._flush_eq_setting()
            self.player_view.save_current_progress()
            dl_worker = self._update_download_worker
            if dl_worker is not None and dl_worker.isRunning():
                dl_worker.wait(500)
            if not apply_velopack_update(info):  # type: ignore[arg-type]
                fallback_reply = QMessageBox.warning(
                    self,
                    "Update Failed",
                    "Could not launch the updater automatically.\n\n"
                    "Open the release page in your browser instead?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if fallback_reply == QMessageBox.StandardButton.Yes:
                    self._open_update_release_url(info)

    def _build_shortcut_handlers(self) -> dict[str, object]:
        c = self.player_view.controller
        return {
            "fullscreen": self.toggle_fullscreen,
            "pip": self.toggle_pip,
            "screen_lock": lambda: self.player_view.set_screen_locked(
                not self.player_view.is_screen_locked
            ),
            "play_pause": c.toggle_pause,
            "seek_back": lambda: c.seek_relative(-10),
            "seek_forward": lambda: c.seek_relative(10),
            "seek_back_fine": lambda: c.seek_relative(-3),
            "seek_forward_fine": lambda: c.seek_relative(3),
            "seek_back_long": lambda: c.seek_relative(-60),
            "seek_forward_long": lambda: c.seek_relative(60),
            "prev_chapter": c.prev_chapter,
            "next_chapter": c.next_chapter,
            "prev_video": self.play_prev_in_playlist,
            "next_video": self.play_next_in_playlist,
            "volume_up": lambda: c.adjust_volume(5),
            "volume_down": lambda: c.adjust_volume(-5),
            "mute": c.toggle_mute,
            "night_mode": lambda: (
                self.player_view._night_mode_btn.click()
                if self.player_view._night_mode_btn is not None
                else None
            ),
            "cycle_aspect": c.cycle_aspect_ratio,
            "cycle_crop": c.cycle_crop_mode,
            "speed_down": lambda: c.adjust_speed(-SPEED_STEP),
            "speed_up": lambda: c.adjust_speed(SPEED_STEP),
            "speed_reset": c.reset_speed,
            "cycle_audio": c.cycle_audio_track,
            "cycle_sub": c.cycle_primary_sub_track,
            "cycle_sub_sec": c.cycle_secondary_sub_track,
            "sub_delay_down": lambda: c.adjust_sub_delay_ms(-DELAY_STEP_MS),
            "sub_delay_up": lambda: c.adjust_sub_delay_ms(DELAY_STEP_MS),
            "audio_delay_down": lambda: c.adjust_audio_delay_ms(-DELAY_STEP_MS),
            "audio_delay_up": lambda: c.adjust_audio_delay_ms(DELAY_STEP_MS),
            "add_bookmark": self.player_view.prompt_add_bookmark,
            "toggle_stats": self._on_toggle_stats_hud,
            "frame_step": c.frame_step,
            "cycle_loop": c.cycle_loop_mode,
            "cycle_ab_loop": c.cycle_ab_loop,
        }

    def _setup_shortcuts(self) -> None:
        sc_open = QShortcut(QKeySequence("Ctrl+O"), self)
        sc_open.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_open.activated.connect(self.open_file_dialog)
        self._global_shortcuts.append(sc_open)
        self._reload_player_shortcuts()

    def _reload_player_shortcuts(self) -> None:
        from src.player.shortcuts import load_shortcut_config, resolve_shortcuts  # noqa: PLC0415

        for sc in self._player_shortcuts:
            sc.setEnabled(False)
            sc.deleteLater()
        self._player_shortcuts.clear()

        preset_id, overrides = load_shortcut_config(self.db)
        bindings = resolve_shortcuts(preset_id, overrides)
        handlers = self._build_shortcut_handlers()
        enabled_now = self.stack.currentIndex() == self.PAGE_PLAYER

        def bind_player(key: str | Qt.Key, callback) -> None:
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
            sc.setEnabled(enabled_now)
            sc.activated.connect(lambda fn=callback: self._if_playing(fn))
            self._player_shortcuts.append(sc)

        # Escape stays always bound for fullscreen/popup/PiP exit
        bind_player("Escape", self._on_escape)

        for action_id, key_str in bindings.items():
            if not key_str or action_id not in handlers:
                continue
            # Stats HUD handles its own locked/active checks cleanly
            if action_id == "toggle_stats":
                sc_s = QShortcut(QKeySequence(key_str), self)
                sc_s.setContext(Qt.ShortcutContext.ApplicationShortcut)
                sc_s.setEnabled(enabled_now)
                sc_s.activated.connect(handlers[action_id])
                self._player_shortcuts.append(sc_s)
            else:
                bind_player(key_str, handlers[action_id])

        # Extra VLC convenience aliases for speed when in VLC preset
        if preset_id == "vlc":
            c = self.player_view.controller
            if bindings.get("speed_down") == "[":
                bind_player("-", lambda: c.adjust_speed(-SPEED_STEP))
            if bindings.get("speed_up") == "]":
                bind_player("+", lambda: c.adjust_speed(SPEED_STEP))
                bind_player("Shift+=", lambda: c.adjust_speed(SPEED_STEP))

    def _set_player_shortcuts_enabled(self, enabled: bool) -> None:
        for sc in self._player_shortcuts:
            sc.setEnabled(enabled)

    def _if_playing(self, fn) -> None:
        if self.stack.currentIndex() != self.PAGE_PLAYER:
            return
        if QApplication.activeModalWidget() is not None:
            return
        if self.player_view.is_screen_locked:
            self.player_view.show_overlays()
            return
        fn()
        self.player_view.show_overlays()

    def _on_escape(self) -> None:
        if self.player_view.close_active_popup():
            return
        if self._is_fullscreen:
            self.toggle_fullscreen()
            return
        if self._is_pip:
            self.toggle_pip()

    def _on_toggle_stats_hud(self) -> None:
        if self.stack.currentIndex() != self.PAGE_PLAYER:
            return
        if QApplication.activeModalWidget() is not None:
            return
        if _is_text_input_widget(QApplication.focusWidget()):
            return
        if self.player_view.is_screen_locked:
            self.player_view.show_overlays()
            return
        self.player_view.toggle_stats_overlay()

    def _on_screen_lock_changed(self, locked: bool) -> None:
        if locked:
            self._cancel_space_hold()

    # ------------------------------------------------------------------
    # Player-Scoped eventFilter (Hold Space for 2.0x + Tab Skip Intro)
    # ------------------------------------------------------------------
    def _is_player_key_event_eligible(self, obj) -> bool:
        if self.stack.currentIndex() != self.PAGE_PLAYER:
            return False
        if QApplication.activeModalWidget() is not None:
            return False
        if QApplication.activePopupWidget() is not None:
            return False
        if _is_text_input_widget(QApplication.focusWidget()):
            return False
        if isinstance(obj, QWidget):
            win = obj.window()
            if win is not self and win not in self.player_view._all_overlay_windows():
                return False
        return True

    def _on_space_hold_timeout(self) -> None:
        if not self._space_pressed:
            return
        self._space_hold_elapsed = True
        if self.stack.currentIndex() != self.PAGE_PLAYER or self.player_view.is_screen_locked:
            self._cancel_space_hold()
            return
        c = self.player_view.controller
        if not c.current_path or c.is_paused:
            # Do NOT accidentally unpause when holding Space while paused.
            return
        self._space_saved_speed = float(c.speed)
        self._space_hold_active = True
        c.set_speed(
            SPACE_HOLD_SPEED,
            show_osd=False,
            user_initiated=False,
            temporary=True,
        )
        self.player_view.show_speed_hold_pill(f"{SPACE_HOLD_SPEED:.1f}x ▸▸")

    def _cancel_space_hold(self) -> None:
        self._space_hold_timer.stop()
        was_holding = self._space_hold_active
        saved_speed = self._space_saved_speed
        self._space_pressed = False
        self._space_hold_active = False
        self._space_hold_elapsed = False
        self._space_press_ts = None
        self._space_saved_speed = None
        if was_holding:
            self.player_view.hide_speed_hold_pill()
            if saved_speed is not None and self.player_view.controller.is_initialized:
                self.player_view.controller.set_speed(
                    saved_speed,
                    show_osd=False,
                    user_initiated=False,
                    temporary=True,
                )

    def eventFilter(self, obj, event):  # type: ignore[override]
        etype = event.type()
        if etype == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            key = event.key()
            if key == Qt.Key.Key_Space:
                if not self._is_player_key_event_eligible(obj):
                    return super().eventFilter(obj, event)
                if event.isAutoRepeat():
                    return True
                if self.player_view.is_screen_locked:
                    self.player_view.show_overlays()
                    return True
                if event.modifiers() != Qt.KeyboardModifier.NoModifier:
                    return super().eventFilter(obj, event)
                if not self._space_pressed:
                    self._space_pressed = True
                    self._space_hold_active = False
                    self._space_hold_elapsed = False
                    self._space_press_ts = time.monotonic()
                    self._space_saved_speed = None
                    self._space_hold_timer.start()
                return True
            if key == Qt.Key.Key_Tab and event.modifiers() == Qt.KeyboardModifier.NoModifier:
                if not self._is_player_key_event_eligible(obj):
                    return super().eventFilter(obj, event)
                if event.isAutoRepeat():
                    return True
                if self.player_view.is_screen_locked:
                    self.player_view.show_overlays()
                    return True
                if self.player_view.skip_intro_pill_visible:
                    self.player_view.skip_intro()
                    self.player_view.show_overlays()
                return True
        elif etype == QEvent.Type.KeyRelease and isinstance(event, QKeyEvent):
            if event.key() == Qt.Key.Key_Space and (self._space_pressed or self._space_hold_active):
                if event.isAutoRepeat():
                    return True
                was_holding = self._space_hold_active
                hold_elapsed = self._space_hold_elapsed or (
                    self._space_press_ts is not None
                    and (time.monotonic() - self._space_press_ts) >= (SPACE_HOLD_THRESHOLD_MS / 1000.0)
                )
                saved_speed = self._space_saved_speed
                self._space_hold_timer.stop()
                self._space_pressed = False
                self._space_hold_active = False
                self._space_hold_elapsed = False
                self._space_press_ts = None
                self._space_saved_speed = None
                if was_holding:
                    self.player_view.hide_speed_hold_pill()
                    if saved_speed is not None:
                        self.player_view.controller.set_speed(
                            saved_speed,
                            show_osd=False,
                            user_initiated=False,
                            temporary=True,
                        )
                elif (
                    not hold_elapsed
                    and self.stack.currentIndex() == self.PAGE_PLAYER
                    and not self.player_view.is_screen_locked
                    and QApplication.activeModalWidget() is None
                    and not _is_text_input_widget(QApplication.focusWidget())
                ):
                    self.player_view.controller.toggle_pause()
                    self.player_view.show_overlays()
                return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # Bookmarks & Per-Folder Playback Preference Slots
    # ------------------------------------------------------------------
    def _refresh_current_bookmarks(self, path: str | None = None) -> None:
        target = path if path is not None else self.player_view.controller.current_path
        if not target:
            self.player_view.set_bookmarks([])
            return
        db_video = self.db.get_video_by_path(target)
        if db_video is None:
            self.player_view.set_bookmarks([])
            return
        self.player_view.set_bookmarks(self.db.get_bookmarks(db_video.id))

    def _on_bookmarks_changed(self, video_id: int) -> None:
        cur = self.player_view.controller.current_path
        if not cur:
            return
        db_video = self.db.get_video_by_path(cur)
        if db_video is not None and db_video.id == int(video_id):
            self.player_view.set_bookmarks(self.db.get_bookmarks(db_video.id))

    def _on_bookmark_add_requested(self, path: str, position_ms: int, label: str) -> None:
        if not path:
            return
        db_video = self.db.get_video_by_path(path)
        if db_video is None and Path(path).is_file():
            db_video = self.db.register_external_video(path)
        if db_video is None:
            return
        self.db.add_bookmark(db_video.id, position_ms, label)

    def _on_bookmarks_clear_requested(self, path: str) -> None:
        if not path:
            return
        db_video = self.db.get_video_by_path(path)
        if db_video is not None:
            self.db.clear_bookmarks(db_video.id)

    def _current_folder_id_for_prefs(self) -> int | None:
        if not self._remember_folder_prefs:
            return None
        cur = self.player_view.controller.current_path
        if not cur:
            return None
        db_video = self.db.get_video_by_path(cur)
        if db_video is None:
            return None
        return db_video.folder_id

    def _on_user_audio_lang_changed(self, lang: str) -> None:
        fid = self._current_folder_id_for_prefs()
        if fid is not None and lang:
            self.db.set_folder_audio_lang(fid, lang)

    def _on_user_sub_lang_changed(self, lang: str) -> None:
        fid = self._current_folder_id_for_prefs()
        if fid is not None and lang:
            self.db.set_folder_sub_lang(fid, lang)

    def _on_user_speed_changed(self, speed: float) -> None:
        fid = self._current_folder_id_for_prefs()
        if fid is not None and not self._space_hold_active:
            self.db.set_folder_speed(fid, speed)

    def _on_library_changed(self) -> None:
        self.library_view.schedule_refresh()
        if self.folder_view.folder_id is not None:
            self.folder_view.schedule_refresh()

    def _on_queue_changed(self) -> None:
        count = self.db.get_watch_later_count()
        self.library_view.update_queue_count(count)
        self.player_view.update_queue_count(count)
        if self.folder_view.folder_id is not None:
            self.folder_view.schedule_refresh()
        self._update_playlist_nav()

    # ------------------------------------------------------------------
    # Window Events
    # ------------------------------------------------------------------
    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))
        # Trigger initial auto-scan shortly after window renders
        if not hasattr(self, "_did_startup_scan"):
            self._did_startup_scan = True
            QTimer.singleShot(150, self.rescan_all_roots)
        if self._initial_video:
            video = self._initial_video
            self._initial_video = None
            QTimer.singleShot(60, lambda v=video: self.open_external_video(v))

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        action = _QT_MEDIA_KEY_MAP.get(Qt.Key(event.key()))
        if action is not None and not self._smtc.is_available:
            if QApplication.activeModalWidget() is None:
                if not event.isAutoRepeat():
                    self._handle_media_action(action, from_fallback=True)
                event.accept()
                return
        super().keyPressEvent(event)

    def nativeEvent(self, eventType, message):  # type: ignore[override]
        if sys.platform == "win32" and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == _WM_APPCOMMAND and not self._smtc.is_available:
                    app_cmd = (int(msg.lParam) >> 16) & _APPCOMMAND_MASK
                    action = _APPCOMMAND_MEDIA_MAP.get(app_cmd)
                    if action is not None and QApplication.activeModalWidget() is None:
                        self._handle_media_action(action, from_fallback=True)
                        return True, 1
                if self._is_pip and msg.message == _WM_NCHITTEST:
                    lp = msg.lParam
                    x = ctypes.c_short(lp & 0xFFFF).value
                    y = ctypes.c_short((lp >> 16) & 0xFFFF).value
                    rect = wintypes.RECT()
                    ctypes.windll.user32.GetWindowRect(wintypes.HWND(int(self.winId())), ctypes.byref(rect))
                    b = max(_PIP_RESIZE_BORDER, int(round(_PIP_RESIZE_BORDER * self.devicePixelRatioF())))
                    left = x - rect.left < b
                    right = rect.right - x < b
                    top = y - rect.top < b
                    bottom = rect.bottom - y < b
                    if top and left:
                        return True, _HTTOPLEFT
                    if top and right:
                        return True, _HTTOPRIGHT
                    if bottom and left:
                        return True, _HTBOTTOMLEFT
                    if bottom and right:
                        return True, _HTBOTTOMRIGHT
                    if left:
                        return True, _HTLEFT
                    if right:
                        return True, _HTRIGHT
                    if top:
                        return True, _HTTOP
                    if bottom:
                        return True, _HTBOTTOM
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def _record_normal_geometry(self) -> None:
        if (
            self.isVisible()
            and not self.isMinimized()
            and not self.isMaximized()
            and not self._is_fullscreen
            and not self._is_pip
        ):
            self._last_normal_geometry = QRect(self.geometry())

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        self._record_normal_geometry()
        if self._in_mini_pip:
            self._sync_player_view_geometry()
        self.player_view.sync_overlay_geometry()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._record_normal_geometry()
        self._sync_player_view_geometry()
        self.player_view.sync_overlay_geometry()

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            is_min = self.isMinimized()
            old_state = event.oldState()
            if is_min and not self._was_minimized:
                self._was_minimized = True
                self._cancel_space_hold()
                self.player_view.hide_stats_overlay()
                if not self._is_pip:
                    self.player_view.hide_overlays(force=True)
                if (
                    not self._is_pip
                    and not self._entering_auto_pip
                    and self.player_view.is_actively_playing
                    and not self._background_audio_enabled
                ):
                    if self._auto_pip_on_minimize:
                        was_max = bool(old_state & Qt.WindowState.WindowMaximized)
                        pre_geo = (
                            QRect(self._last_normal_geometry)
                            if self._last_normal_geometry is not None
                            else QRect(self.normalGeometry())
                        )
                        self._entering_auto_pip = True
                        QTimer.singleShot(
                            0,
                            lambda m=was_max, g=pre_geo: self._enter_pip_from_minimize(m, g),
                        )
                    elif self.stack.currentIndex() == self.PAGE_PLAYER or self._in_mini_pip:
                        self._paused_for_minimize = True
                        self.player_view.controller.set_pause(True)
                if self._in_mini_pip and self._pip_window.isVisible():
                    self._pip_window.hide()
            elif not is_min and self._was_minimized:
                self._was_minimized = False
                if self._in_mini_pip and not self._pip_window.isVisible():
                    self._pip_window.show()
                    self._pip_window.sync_ownership(force_topmost=False)
                    self._sync_player_view_geometry()
                if self._paused_for_minimize:
                    self._paused_for_minimize = False
                    if (
                        (self.stack.currentIndex() == self.PAGE_PLAYER or self._in_mini_pip)
                        and self.player_view.controller.current_path
                    ):
                        self.player_view.controller.set_pause(False)
                if self.stack.currentIndex() == self.PAGE_PLAYER:
                    QTimer.singleShot(30, self.player_view.show_overlays)
                elif self._in_mini_pip:
                    QTimer.singleShot(30, self.player_view.sync_overlay_geometry)
            elif not is_min and (self.stack.currentIndex() == self.PAGE_PLAYER or self._in_mini_pip):
                QTimer.singleShot(30, self.player_view.sync_overlay_geometry)
        elif event.type() == QEvent.Type.ActivationChange:
            if not self.isActiveWindow():
                self._cancel_space_hold()
                if (
                    not self._in_mini_pip
                    and not self._is_pip
                    and not self.player_view.has_active_popup_or_overlay()
                ):
                    self.player_view.hide_overlays()
            elif (
                (self.stack.currentIndex() == self.PAGE_PLAYER or self._in_mini_pip)
                and not self.isMinimized()
            ):
                QTimer.singleShot(20, self.player_view.sync_overlay_geometry)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        if not self._toggling_pip and not self._is_pip:
            self.player_view.hide_overlays(force=True)
        super().hideEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            allowed = VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS
            for url in event.mimeData().urls():
                if not url.isLocalFile():
                    continue
                local = Path(url.toLocalFile())
                if local.is_dir() or local.suffix.lower() in allowed:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        folder_paths: list[str] = []
        video_paths: list[str] = []
        sub_paths: list[str] = []
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = url.toLocalFile()
            target = Path(path)
            if target.is_dir():
                folder_paths.append(path)
                continue
            ext = target.suffix.lower()
            if ext in VIDEO_EXTENSIONS:
                video_paths.append(path)
            elif ext in SUBTITLE_EXTENSIONS:
                sub_paths.append(path)

        if not folder_paths and not video_paths and not sub_paths:
            event.ignore()
            return

        if video_paths:
            self._play_dropped_video(video_paths[0])
            for idx, sub_path in enumerate(sub_paths):
                self.player_view.load_external_subtitle(sub_path, select=(idx == 0))
            event.acceptProposedAction()
            return

        if folder_paths:
            self._handle_dropped_folder(folder_paths[0])
            event.acceptProposedAction()
            return

        if self.player_view.controller.current_path is None:
            QMessageBox.information(
                self,
                APP_NAME,
                "Open a video first before dropping a subtitle file.",
            )
            event.acceptProposedAction()
            return

        if self.stack.currentIndex() != self.PAGE_PLAYER:
            self.show_player_view()
        for idx, sub_path in enumerate(sub_paths):
            self.player_view.load_external_subtitle(sub_path, select=(idx == 0))
        event.acceptProposedAction()

    def _play_dropped_video(self, path: str) -> None:
        target = Path(path)
        if not target.is_file():
            self._on_player_error(f"File not found:\n{path}")
            return
        resolved = str(target.resolve())
        if self.player_view.is_screen_locked:
            self.player_view.set_screen_locked(False)
        existing = self.db.get_video_by_path(resolved)
        if existing is None:
            self.db.register_external_video(resolved)
        self.scanner.scan_single_folder(str(target.parent))
        self.play_file(resolved)
        self.player_view.show_overlays()

    def _prompt_dropped_folder_action(self, folder_path: str) -> str:
        dlg = FolderDropDialog(folder_path, parent=self)
        if dlg.exec() == FolderDropDialog.DialogCode.Accepted:
            return dlg.choice
        return ""

    def _handle_dropped_folder(self, folder_path: str) -> None:
        norm_folder = normalize_fs_path(folder_path)
        if not os.path.isdir(norm_folder):
            return
        action = self._prompt_dropped_folder_action(norm_folder)
        if action == FolderDropDialog.ACTION_ADD_ROOT:
            self.add_root_folder(norm_folder)
            if self.stack.currentIndex() != self.PAGE_LIBRARY:
                self.show_library_view()
        elif action == FolderDropDialog.ACTION_OPEN:
            discovered = scan_folder_immediate(norm_folder)
            if not discovered:
                QMessageBox.information(
                    self,
                    APP_NAME,
                    "No supported video files were found directly in this folder.\n\n"
                    "Try adding it as a Library root folder to scan nested subfolders.",
                )
                return
            self.db.apply_single_folder_results(norm_folder, discovered)
            folder = self.db.get_folder_by_path(norm_folder)
            if folder is not None:
                self.show_folder_view(folder.id)

    # ------------------------------------------------------------------
    # Root Folder Actions
    # ------------------------------------------------------------------
    def add_root_folder_dialog(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Video Root Folder")
        if not chosen:
            return
        self.add_root_folder(chosen)

    def add_root_folder(self, path: str) -> None:
        root_id = self.db.add_root_folder(path)
        if root_id is not None:
            self.scanner.scan_root(path)

    def open_root_folders_dialog(self) -> None:
        dlg = RootFoldersDialog(
            db=self.db,
            on_rescan_all=self.rescan_all_roots,
            on_root_added=self.scanner.scan_root,
            parent=self,
        )
        dlg.exec()

    def open_watch_later_dialog(self) -> None:
        dlg = WatchLaterDialog(
            db=self.db,
            on_play_video=self._play_queued_video,
            parent=self,
        )
        dlg.exec()

    def open_stats_dialog(self) -> None:
        dlg = LibraryStatsDialog(
            db=self.db,
            include_hidden=self.library_view._show_hidden,
            parent=self,
        )
        dlg.exec()

    def _play_queued_video(self, video: VideoRecord) -> None:
        fresh = self.db.get_video_by_id(video.id) or video
        self.play_file(fresh.path)

    def open_shortcuts_dialog(self) -> None:
        from src.player.shortcuts import ShortcutsDialog  # noqa: PLC0415

        dlg = ShortcutsDialog(self.db, parent=self)
        if dlg.exec() == ShortcutsDialog.DialogCode.Accepted:
            self._reload_player_shortcuts()

    def open_settings_dialog(self) -> None:
        from src.theme import load_theme_settings  # noqa: PLC0415

        prev_theme, prev_accent = load_theme_settings(self.db)
        dlg = SettingsDialog(
            db=self.db,
            on_open_subtitle_style=self.open_subtitle_style_dialog,
            on_theme_changed=self._apply_theme,
            on_open_shortcuts=self.open_shortcuts_dialog,
            on_check_updates=lambda: self.start_update_check(is_manual=True),
            parent=self,
        )
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            self._background_audio_enabled = (
                self.db.get_setting(BACKGROUND_AUDIO_SETTING_KEY, "0") != "0"
            )
            self._auto_pip_on_minimize = (
                self.db.get_setting(AUTO_PIP_ON_MINIMIZE_SETTING_KEY, "1") != "0"
            )
            self._remember_folder_prefs = (
                self.db.get_setting(REMEMBER_FOLDER_PREFS_SETTING_KEY, "1") != "0"
            )
            self._apply_saved_theme()
            self.library_view.refresh()
        else:
            # Revert live theme preview if cancelled
            self._apply_theme(prev_theme, prev_accent)

    def open_subtitle_style_dialog(self) -> None:
        c = self.player_view.controller
        dlg = SubtitleStyleDialog(
            initial_style=c.subtitle_style,
            on_live_change=lambda style: c.apply_subtitle_style(style, show_osd=False),
            parent=self,
        )
        if dlg.exec() == SubtitleStyleDialog.DialogCode.Accepted:
            final_style = dlg.selected_style
            save_subtitle_style(self.db, final_style)
            c.apply_subtitle_style(final_style, show_osd=True)

    def open_subtitle_file_dialog(self) -> None:
        if self.player_view.controller.current_path is None:
            return
        start_dir = str(Path(self.player_view.controller.current_path).parent)
        ext_filter = " ".join(f"*{ext}" for ext in sorted(SUBTITLE_EXTENSIONS))
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Load Subtitle File",
            start_dir,
            f"Subtitle Files ({ext_filter});;All Files (*.*)",
        )
        if path:
            self.player_view.load_external_subtitle(path, select=True)

    def open_opensubtitles_dialog(self) -> None:
        cur_path = self.player_view.controller.current_path
        if not cur_path:
            return
        dlg = OpenSubtitlesDialog(
            db=self.db,
            video_path=cur_path,
            on_subtitle_downloaded=lambda sub_path: self.player_view.load_external_subtitle(
                sub_path, select=True
            ),
            on_open_settings=self.open_settings_dialog,
            parent=self,
        )
        dlg.exec()

    def rescan_all_roots(self) -> None:
        if self._closing:
            return
        roots = [r.path for r in self.db.get_root_folders()]
        if roots:
            self.scanner.scan_all(roots)
        else:
            self.library_view.refresh()

    # ------------------------------------------------------------------
    # File / Video Context Actions
    # ------------------------------------------------------------------
    def rename_video(self, video: VideoRecord) -> None:
        dlg = RenameVideoDialog(video.path, parent=self)
        if dlg.exec() != RenameVideoDialog.DialogCode.Accepted or not dlg.new_filename:
            return
        old_path = Path(video.path)
        new_path = old_path.with_name(dlg.new_filename)
        try:
            os.rename(old_path, new_path)
        except OSError as exc:
            QMessageBox.critical(self, "Rename Failed", f"Could not rename file:\n{exc}")
            return

        # Keep active player and playlist tracking aligned if user renamed the video
        for i, item in enumerate(self._playlist):
            if item.id == video.id:
                self._playlist[i].path = str(new_path)
                self._playlist[i].filename = new_path.name
                break
        cur_playing = self.player_view.controller.current_path
        if cur_playing and os.path.normcase(cur_playing) == os.path.normcase(str(old_path)):
            self.player_view.controller.update_current_path(str(new_path))
            clean_name = format_display_filename(new_path.name)
            self.player_view.set_title(clean_name, tooltip=new_path.name)
            self._smtc.set_media_path(str(new_path))
            if self.stack.currentIndex() == self.PAGE_PLAYER:
                self.setWindowTitle(f"{clean_name} — {APP_NAME}")

        self.db.rename_video(video.id, str(new_path), new_path.name)

    def delete_video_to_recycle_bin(self, video: VideoRecord) -> None:
        ans = QMessageBox.question(
            self,
            "Delete to Recycle Bin",
            f"Move this video to the Recycle Bin?\n\n{video.filename}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        target = Path(video.path)
        cur_playing = self.player_view.controller.current_path
        is_current = bool(
            cur_playing and os.path.normcase(cur_playing) == os.path.normcase(str(target))
        )
        if is_current:
            self._mini_pip_pos = None
            self._exit_mini_pip(hide_player=True)
            self.player_view.stop_and_clear()
            self.library_view.return_btn.setVisible(False)
            if self.stack.currentIndex() == self.PAGE_PLAYER:
                self._on_player_back()

        if target.exists():
            try:
                send2trash(str(target))
            except Exception as exc:
                QMessageBox.critical(self, "Delete Failed", f"Could not move file to Recycle Bin:\n{exc}")
                return

        self.db.delete_video_record(video.id)

    def _unload_active_player(self) -> None:
        self._mini_pip_pos = None
        self._exit_mini_pip(hide_player=True)
        self.player_view.stop_and_clear()
        self.library_view.return_btn.setVisible(False)
        if self.stack.currentIndex() == self.PAGE_PLAYER:
            self._on_player_back()

    @staticmethod
    def _is_path_in_folders(candidate_path: str, folder_paths: list[str]) -> bool:
        cand_norm = os.path.normcase(os.path.normpath(candidate_path))
        for folder in folder_paths:
            f_norm = os.path.normcase(os.path.normpath(folder))
            try:
                if os.path.commonpath([cand_norm, f_norm]) == f_norm:
                    return True
            except ValueError:
                continue
        return False

    def _confirm_batch_delete(
        self,
        title: str,
        summary_text: str,
        item_lines: list[str],
        warning_text: str = "",
    ) -> bool:
        dlg = BatchDeleteConfirmDialog(
            title=title,
            summary_text=summary_text,
            item_lines=item_lines,
            warning_text=warning_text,
            parent=self,
        )
        return dlg.exec() == BatchDeleteConfirmDialog.DialogCode.Accepted

    def delete_videos_to_recycle_bin(self, videos: list[VideoRecord]) -> None:
        if not videos:
            return
        total_size = sum(max(0, int(v.file_size)) for v in videos)
        noun = "video" if len(videos) == 1 else "videos"
        preview = [
            f"{v.filename}  ({format_file_size(v.file_size)})" for v in videos
        ]
        confirmed = self._confirm_batch_delete(
            title="Delete Videos to Recycle Bin",
            summary_text=f"Move {len(videos)} {noun} ({format_file_size(total_size)}) to the Recycle Bin?",
            item_lines=preview,
        )
        if not confirmed:
            return

        target_keys = {os.path.normcase(os.path.normpath(v.path)) for v in videos}
        cur_playing = self.player_view.controller.current_path
        if cur_playing and os.path.normcase(os.path.normpath(cur_playing)) in target_keys:
            self._unload_active_player()

        ok, code, aborted = move_to_recycle_bin(
            [v.path for v in videos], hwnd=int(self.winId())
        )
        deleted_ids = [v.id for v in videos if not Path(v.path).exists()]
        failed = [v.filename for v in videos if Path(v.path).exists()]
        if deleted_ids:
            self.db.delete_videos_batch(deleted_ids)
        self.folder_view.clear_selection()
        if (not ok or failed) and not aborted:
            detail = "\n".join(failed[:10]) if failed else f"Win32 error code: {code}"
            QMessageBox.warning(
                self,
                "Delete Incomplete",
                f"Some files could not be moved to the Recycle Bin:\n{detail}",
            )

    def delete_folders_to_recycle_bin(self, folders: list[FolderRecord]) -> None:
        if not folders:
            return
        total_videos = sum(max(0, int(f.video_count)) for f in folders)
        total_size = sum(max(0, int(f.total_size)) for f in folders)
        f_noun = "folder" if len(folders) == 1 else "folders"
        v_noun = "video" if total_videos == 1 else "videos"
        preview = [
            f"{format_display_folder_name(f.name)}  ({f.video_count} videos · {format_file_size(f.total_size)})"
            for f in folders
        ]
        confirmed = self._confirm_batch_delete(
            title="Delete Folders to Recycle Bin",
            summary_text=(
                f"Move {len(folders)} {f_noun} ({total_videos} {v_noun}, "
                f"{format_file_size(total_size)}) to the Recycle Bin?"
            ),
            item_lines=preview,
            warning_text="All videos and subfolders inside the selected folders will be moved to the Recycle Bin.",
        )
        if not confirmed:
            return

        cur_playing = self.player_view.controller.current_path
        if cur_playing and self._is_path_in_folders(cur_playing, [f.path for f in folders]):
            self._unload_active_player()

        ok, code, aborted = move_to_recycle_bin(
            [f.path for f in folders], hwnd=int(self.winId())
        )
        deleted_ids = [f.id for f in folders if not Path(f.path).exists()]
        failed = [f.name for f in folders if Path(f.path).exists()]
        if deleted_ids:
            self.db.delete_folders_batch(deleted_ids)
        self.library_view.clear_selection()
        if (not ok or failed) and not aborted:
            detail = "\n".join(failed[:10]) if failed else f"Win32 error code: {code}"
            QMessageBox.warning(
                self,
                "Delete Incomplete",
                f"Some folders could not be moved to the Recycle Bin:\n{detail}",
            )

    # ------------------------------------------------------------------
    # Navigation & Playback
    # ------------------------------------------------------------------
    def open_file_dialog(self) -> None:
        ext_filter = " ".join(f"*{ext}" for ext in sorted(VIDEO_EXTENSIONS))
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Video File",
            "",
            f"Video Files ({ext_filter});;All Files (*.*)",
        )
        if path:
            self.play_file(path)

    def _auto_pip_max_width(self) -> int:
        host_w = max(PIP_MIN_WIDTH, self._central_host.width())
        return max(PIP_MIN_WIDTH, int(round(host_w * PIP_MAX_WIDTH_RATIO)))

    def _manual_pip_max_width(self) -> int:
        screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
        if screen is not None:
            return max(PIP_MIN_WIDTH, int(round(screen.availableGeometry().width() * PIP_MAX_WIDTH_RATIO)))
        return 1024

    def _compute_mini_pip_rect(self) -> QRect:
        """Return Auto PiP rect in MainWindow client-local coords, clamped cleanly."""
        host_rect = self._central_host.rect()
        host_w = max(PIP_MIN_WIDTH, host_rect.width())
        host_h = max(146, host_rect.height())
        aspect = self.player_view.controller.video_aspect_ratio
        max_w = self._auto_pip_max_width()
        desired_w = (
            self._auto_pip_size.width()
            if self._auto_pip_size is not None
            else PIP_DEFAULT_WIDTH
        )
        mini_w, mini_h = compute_pip_size_for_width(desired_w, aspect, max_width=max_w)
        if self._mini_pip_pos is None:
            x = host_w - mini_w - _MINI_PIP_MARGIN
            y = host_h - mini_h - _MINI_PIP_MARGIN
        else:
            x = self._mini_pip_pos.x()
            y = self._mini_pip_pos.y()
        return clamp_rect_within_bounds(
            QRect(x, y, mini_w, mini_h),
            QRect(0, 0, host_w, host_h),
            margin=_MINI_PIP_CLAMP_MARGIN,
        )

    def _on_pip_sizemove_finished(self) -> None:
        self._on_auto_pip_window_geometry_changed()
        self.player_view.set_pip_sizemove_active(False)

    def _on_auto_pip_window_geometry_changed(self) -> None:
        if not self._pip_window.isVisible() or self._pip_window.in_native_sizemove:
            return
        geo = self._pip_window.geometry()
        if self._is_pip:
            self._last_pip_geometry = QRect(geo)
        elif self._in_mini_pip:
            host_origin = self._central_host.mapToGlobal(QPoint(0, 0))
            self._mini_pip_pos = QPoint(geo.x() - host_origin.x(), geo.y() - host_origin.y())
            self._auto_pip_size = geo.size()
        self.player_view.sync_overlay_geometry()

    def _on_pip_window_close_requested(self) -> None:
        if self._is_pip:
            self.set_pip_mode(False)
            self.close()
        else:
            self._on_mini_pip_close()

    def _sync_player_view_geometry(self) -> None:
        if self._pip_window.in_native_sizemove:
            return
        if self._in_mini_pip:
            target_local = self._compute_mini_pip_rect()
            host_origin = self._central_host.mapToGlobal(QPoint(0, 0))
            target_global = QRect(host_origin + target_local.topLeft(), target_local.size())
            self._pip_window.set_suppress_geometry_signal(True)
            try:
                if self._pip_window.geometry() != target_global:
                    self._pip_window.setGeometry(target_global)
            finally:
                self._pip_window.set_suppress_geometry_signal(False)
            self.player_view.sync_overlay_geometry()
        elif self._is_pip:
            self.player_view.sync_overlay_geometry()
        elif self.stack.currentIndex() == self.PAGE_PLAYER:
            full_rect = self._central_host.rect()
            if self.player_view.geometry() != full_rect:
                self.player_view.setGeometry(full_rect)
            self.player_view.sync_overlay_geometry()

    def _enter_mini_pip(self) -> None:
        self._in_mini_pip = True
        self._pip_window.set_mode("auto")
        self._pip_window.attach_player_view(self.player_view)
        self.player_view.set_overlay_owner(self._pip_window)
        self.player_view.set_mini_pip_mode(True)
        self._sync_player_view_geometry()
        if not self._pip_window.isVisible():
            self._pip_window.show()
        self._pip_window.sync_ownership(force_topmost=False)
        self._pip_window.raise_()
        self.player_view.sync_overlay_geometry()
        self.player_view.show_overlays()
        self.player_view.raise_overlays()

    def _exit_mini_pip(self, *, hide_player: bool) -> None:
        was_mini = self._in_mini_pip
        if was_mini and self._pip_window.isVisible():
            self._auto_pip_size = self._pip_window.size()
            host_origin = self._central_host.mapToGlobal(QPoint(0, 0))
            self._mini_pip_pos = QPoint(
                self._pip_window.x() - host_origin.x(),
                self._pip_window.y() - host_origin.y(),
            )
        self._in_mini_pip = False
        if not self._is_pip:
            if self._pip_window.isVisible():
                self._pip_window.hide()
            self._pip_window.detach_player_view(self.player_view, self._central_host)
            self.player_view.set_overlay_owner(self)
        if was_mini or self.player_view.is_mini_pip_mode:
            self.player_view.set_mini_pip_mode(False)
        if hide_player and not self._is_pip:
            self.player_view.set_active(False)
            self.player_view.hide()

    def _on_mini_pip_drag(self, dx: int, dy: int) -> None:
        if self._is_pip:
            self._pip_window.move(self._pip_window.x() + dx, self._pip_window.y() + dy)
            self._last_pip_geometry = self._pip_window.geometry()
            self.player_view.sync_overlay_geometry()
            return
        if not self._in_mini_pip:
            return
        cur = self._compute_mini_pip_rect()
        self._mini_pip_pos = QPoint(cur.x() + dx, cur.y() + dy)
        clamped = self._compute_mini_pip_rect()
        self._mini_pip_pos = clamped.topLeft()
        self._sync_player_view_geometry()
        self._pip_window.sync_ownership(force_topmost=False)
        self.player_view.sync_overlay_geometry()

    def _on_mini_pip_close(self) -> None:
        self.player_view.save_current_progress()
        self._mini_pip_pos = None
        self._exit_mini_pip(hide_player=True)
        self.player_view.stop_and_clear()
        self.library_view.return_btn.setVisible(False)
        self.library_view.schedule_refresh()
        if self.folder_view.folder_id is not None:
            self.folder_view.schedule_refresh()

    def _prepare_for_non_player_view(self) -> None:
        self._cancel_space_hold()
        self.player_view.hide_stats_overlay()
        leaving_player = self.stack.currentIndex() == self.PAGE_PLAYER
        was_actively_playing = self.player_view.is_actively_playing
        keep_mini_pip = self._in_mini_pip or (leaving_player and was_actively_playing)
        if self._is_pip:
            self.set_pip_mode(False)
        if self._is_fullscreen:
            self.toggle_fullscreen()
        self.player_view.set_screen_locked(False)
        self._paused_for_minimize = False
        self._set_player_shortcuts_enabled(False)
        if keep_mini_pip and self.player_view.controller.current_path is not None:
            self._enter_mini_pip()
        else:
            self.player_view.save_current_progress()
            self._exit_mini_pip(hide_player=True)

    def show_library_view(self) -> None:
        self._prepare_for_non_player_view()
        self.folder_view.clear_selection()
        self.stack.setCurrentIndex(self.PAGE_LIBRARY)
        self.setWindowTitle(APP_NAME)
        self.library_view.return_btn.setVisible(self.player_view.controller.current_path is not None)
        self.library_view.refresh()
        if self._in_mini_pip:
            self.player_view.raise_()
            self.player_view.sync_overlay_geometry()

    def show_folder_view(self, folder_id: int) -> None:
        self._prepare_for_non_player_view()
        self.library_view.clear_selection()
        self.folder_view.open_folder(folder_id)
        self.stack.setCurrentIndex(self.PAGE_FOLDER)
        folder = self.db.get_folder_by_id(folder_id)
        self.setWindowTitle(
            f"{format_display_folder_name(folder.name)} — {APP_NAME}" if folder else APP_NAME
        )
        if self._in_mini_pip:
            self.player_view.raise_()
            self.player_view.sync_overlay_geometry()

    def show_player_view(self) -> None:
        if self.player_view.controller.current_path is None:
            return
        if self._is_pip:
            self.set_pip_mode(False)
            return
        cur = self.stack.currentIndex()
        if cur != self.PAGE_PLAYER:
            self._return_page = cur
        self.library_view.clear_selection()
        self.folder_view.clear_selection()
        self._exit_mini_pip(hide_player=False)
        self.stack.setCurrentIndex(self.PAGE_PLAYER)
        self._sync_player_view_geometry()
        if not self.player_view.isVisible():
            self.player_view.show()
        self.player_view.raise_()
        self._paused_for_minimize = False
        self._set_player_shortcuts_enabled(True)
        self.player_view.set_active(True)
        self.player_view.sync_overlay_geometry()
        self.setWindowTitle(f"{format_display_filename(self.player_view.controller.current_path)} — {APP_NAME}")

    def _on_player_back(self) -> None:
        if self._return_page == self.PAGE_FOLDER and self.folder_view.folder_id is not None:
            self.show_folder_view(self.folder_view.folder_id)
        else:
            self.show_library_view()

    def resume_folder(self, folder_id: int) -> None:
        folder = self.db.get_folder_by_id(folder_id)
        if folder is None:
            return
        playlist = self.db.get_videos_in_folder(
            folder_id,
            sort_field=self.db.get_setting("sort_field", "name"),
            sort_desc=self.db.get_setting("sort_desc", "0") == "1",
        )
        target: VideoRecord | None = None
        if folder.last_played_video_id is not None:
            target = self.db.get_video_by_id(folder.last_played_video_id)
        if target is None and playlist:
            target = playlist[0]
        if target is not None:
            self.folder_view.open_folder(folder_id)
            self._play_video_record_with_playlist(target, target.can_resume, playlist)

    def _play_video_record(self, video: VideoRecord, resume: bool) -> None:
        playlist = self.db.get_videos_in_folder(
            video.folder_id,
            sort_field=self.db.get_setting("sort_field", "name"),
            sort_desc=self.db.get_setting("sort_desc", "0") == "1",
        )
        self._play_video_record_with_playlist(video, resume, playlist)

    def _play_video_record_with_playlist(
        self, video: VideoRecord, resume: bool, playlist: list[VideoRecord]
    ) -> None:
        self._playlist = list(playlist)
        self._playlist_index = next(
            (i for i, v in enumerate(self._playlist) if v.id == video.id), -1
        )
        start_sec = (video.last_position_ms / 1000.0) if (resume and video.can_resume) else None
        self.play_file(video.path, start_seconds=start_sec)

    def _bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        if not self.isVisible():
            self.show()
        self.raise_()
        self.activateWindow()
        bring_window_to_front(int(self.winId()))

    def open_external_video(self, path: str) -> None:
        """Handle File Explorer double-click / CLI / single-instance IPC launch.

        Reuses the running window, exits Library/Folder view cleanly into Player View,
        registers & scans the parent folder if not yet in SQLite, and logs Last Played
        and exact resume timestamps via main-thread signals.
        """
        target = Path(path)
        if not target.is_file():
            self._on_player_error(f"File not found:\n{path}")
            return
        resolved = str(target.resolve())
        self._bring_to_front()
        if self.player_view.is_screen_locked:
            self.player_view.set_screen_locked(False)

        # Immediately ensure parent folder + video row exist before playing so Last Played
        # and exact resume timestamps log synchronously even before background scan finishes.
        existing = self.db.get_video_by_path(resolved)
        if existing is None:
            self.db.register_external_video(resolved)
        # Non-recursively discover sibling episodes in the parent folder without adding a recursive root.
        self.scanner.scan_single_folder(str(target.parent))

        self.play_file(resolved)
        self.player_view.show_overlays()

    def play_file(self, path: str, start_seconds: float | None = None) -> None:
        if not Path(path).is_file():
            self._on_player_error(f"File not found:\n{path}")
            return

        # Look up in DB to auto-resume when opening from drag-drop/CLI if start not specified
        db_video = self.db.get_video_by_path(path)
        if start_seconds is None and db_video is not None and db_video.can_resume:
            start_seconds = db_video.last_position_ms / 1000.0

        cur = self.stack.currentIndex()
        if cur != self.PAGE_PLAYER:
            self._return_page = cur

        # If playing a standalone file outside the current playlist, build playlist from DB folder
        in_playlist = any(
            os.path.normcase(v.path) == os.path.normcase(str(Path(path).resolve()))
            for v in self._playlist
        )
        if not in_playlist:
            if db_video is not None:
                self._playlist = self.db.get_videos_in_folder(
                    db_video.folder_id,
                    sort_field=self.db.get_setting("sort_field", "name"),
                    sort_desc=self.db.get_setting("sort_desc", "0") == "1",
                )
                self._playlist_index = next(
                    (i for i, v in enumerate(self._playlist) if v.id == db_video.id), -1
                )
            else:
                self._playlist = []
                self._playlist_index = -1

        audio_delay_ms = db_video.audio_delay_ms if db_video is not None else 0
        sub_delay_ms = db_video.sub_delay_ms if db_video is not None else 0
        pref_audio_lang: str | None = None
        pref_sub_lang: str | None = None
        pref_speed: float | None = None
        if db_video is not None:
            if self._remember_folder_prefs:
                pref_audio_lang, pref_sub_lang, pref_speed = self.db.get_folder_playback_prefs(
                    db_video.folder_id
                )

        self._cancel_space_hold()
        self.library_view.clear_selection()
        self.folder_view.clear_selection()
        self._exit_mini_pip(hide_player=False)
        self.stack.setCurrentIndex(self.PAGE_PLAYER)
        self._sync_player_view_geometry()
        if not self.player_view.isVisible():
            self.player_view.show()
        self.player_view.raise_()
        self._paused_for_minimize = False
        self._set_player_shortcuts_enabled(True)
        self.player_view.set_active(True)
        self.player_view.load_file(
            path,
            start_seconds=start_seconds,
            audio_delay_ms=audio_delay_ms,
            sub_delay_ms=sub_delay_ms,
            pref_audio_lang=pref_audio_lang,
            pref_sub_lang=pref_sub_lang,
            pref_speed=pref_speed,
        )
        self._refresh_current_bookmarks(path)
        self._update_playlist_nav()
        if self.player_view.controller.current_path:
            self._had_media_playback = True
            self._smtc.set_media_path(path)
            self._smtc.set_status(STATUS_PLAYING)
        if db_video is not None:
            self.db.mark_video_played(path)
        self.setWindowTitle(f"{format_display_filename(path)} — {APP_NAME}")
        self.library_view.return_btn.setVisible(True)

    def _lookup_queue_advance(self, current_path: str | None) -> tuple[bool, int | None, VideoRecord | None]:
        """Return (is_in_queue, current_video_id, next_valid_queued_video)."""
        if not current_path:
            return (False, None, None)
        cur_video = self.db.get_video_by_path(current_path)
        if cur_video is None:
            return (False, None, None)
        queue = self.db.get_watch_later_queue()
        idx = next((i for i, v in enumerate(queue) if v.id == cur_video.id), -1)
        if idx < 0:
            return (False, cur_video.id, None)
        for nxt in queue[idx + 1 :]:
            if Path(nxt.path).is_file():
                return (True, cur_video.id, nxt)
        return (True, cur_video.id, None)

    def _update_playlist_nav(self) -> None:
        total = len(self._playlist)
        idx = self._playlist_index
        folder_loop = self.player_view.controller.loop_mode == LOOP_FOLDER
        _in_queue, _cur_vid, next_queued = self._lookup_queue_advance(
            self.player_view.controller.current_path
        )
        has_queue_next = next_queued is not None
        if total <= 0 or idx < 0:
            self.player_view.set_playlist_nav_state(False, has_queue_next)
            return
        if folder_loop:
            self.player_view.set_playlist_nav_state(True, True)
        else:
            self.player_view.set_playlist_nav_state(idx > 0, (idx + 1 < total) or has_queue_next)

    def _on_video_finished(self) -> None:
        if self._sleep_mode == "episode":
            self._trigger_sleep_timer(reason="End of episode")
            return
        loop_mode = self.player_view.controller.loop_mode
        if self.player_view.autoplay_next and loop_mode != LOOP_SINGLE:
            in_queue, cur_vid, next_queued = self._lookup_queue_advance(
                self.player_view.controller.current_path
            )
            if in_queue and cur_vid is not None:
                self.db.remove_from_watch_later(cur_vid)
                if next_queued is not None:
                    fresh = self.db.get_video_by_id(next_queued.id) or next_queued
                    self.play_file(fresh.path, start_seconds=0.0)
                    return
                # Queue finished: fall through to normal folder auto-next / loop-folder
        if loop_mode == LOOP_FOLDER and self._playlist and self._playlist_index >= 0:
            next_idx = (self._playlist_index + 1) % len(self._playlist)
            self._playlist_index = next_idx
            nxt = self._playlist[next_idx]
            fresh = self.db.get_video_by_id(nxt.id) or nxt
            self.play_file(fresh.path, start_seconds=0.0)
            return
        if (
            self.player_view.autoplay_next
            and self._playlist
            and 0 <= self._playlist_index + 1 < len(self._playlist)
        ):
            self.play_next_in_playlist()

    def play_next_in_playlist(self) -> None:
        in_queue, _cur_vid, next_queued = self._lookup_queue_advance(
            self.player_view.controller.current_path
        )
        if in_queue and next_queued is not None:
            fresh = self.db.get_video_by_id(next_queued.id) or next_queued
            self.play_file(fresh.path, start_seconds=0.0)
            return
        if not self._playlist or self._playlist_index < 0:
            return
        folder_loop = self.player_view.controller.loop_mode == LOOP_FOLDER
        next_idx = self._playlist_index + 1
        if next_idx >= len(self._playlist):
            if folder_loop:
                next_idx = 0
            else:
                return
        self._playlist_index = next_idx
        nxt = self._playlist[next_idx]
        fresh = self.db.get_video_by_id(nxt.id) or nxt
        self.play_file(fresh.path, start_seconds=0.0)

    def play_prev_in_playlist(self) -> None:
        if not self._playlist or self._playlist_index < 0:
            return
        folder_loop = self.player_view.controller.loop_mode == LOOP_FOLDER
        prev_idx = self._playlist_index - 1
        if prev_idx < 0:
            if folder_loop:
                prev_idx = len(self._playlist) - 1
            else:
                return
        self._playlist_index = prev_idx
        prv = self._playlist[prev_idx]
        fresh = self.db.get_video_by_id(prv.id) or prv
        self.play_file(fresh.path, start_seconds=0.0)

    def toggle_fullscreen(self) -> None:
        if self._is_pip:
            self.set_pip_mode(False)
        if self._is_fullscreen:
            self.showNormal()
            self._is_fullscreen = False
        else:
            self.showFullScreen()
            self._is_fullscreen = True
        self.player_view.set_fullscreen_state(self._is_fullscreen)
        QTimer.singleShot(50, self.player_view.sync_overlay_geometry)
        QTimer.singleShot(180, self.player_view.sync_overlay_geometry)

    # ------------------------------------------------------------------
    # Picture-in-Picture / Always-on-Top Mini-Player (Feature 28)
    # ------------------------------------------------------------------
    def _enter_pip_from_minimize(self, was_maximized: bool, pre_geo: QRect) -> None:
        try:
            if (
                self._is_pip
                or not self.isMinimized()
                or not self.player_view.is_actively_playing
                or self._background_audio_enabled
                or not self._auto_pip_on_minimize
            ):
                return
            self._paused_for_minimize = False
            self.set_pip_mode(True, pre_maximized=was_maximized, pre_geometry=pre_geo)
        finally:
            self._entering_auto_pip = False

    def toggle_pip(self) -> None:
        self.set_pip_mode(not self._is_pip)

    def set_pip_mode(
        self,
        enabled: bool,
        *,
        pre_maximized: bool | None = None,
        pre_geometry: QRect | None = None,
    ) -> None:
        """Toggle Manual topmost PiP using the EXACT same standalone PipWindow as Auto PiP."""
        enabled = bool(enabled)
        if enabled == self._is_pip:
            return
        if enabled:
            if self.player_view.controller.current_path is None:
                return
            if self._in_mini_pip:
                self._in_mini_pip = False
                self.player_view.set_mini_pip_mode(False)
            self.player_view.close_active_popup()
            self.player_view.hide_overlays(force=True)
            if self._is_fullscreen:
                self.showNormal()
                self._is_fullscreen = False
                self.player_view.set_fullscreen_state(False)

            aspect = self.player_view.controller.video_aspect_ratio
            max_w = self._manual_pip_max_width()
            target_geo = self._last_pip_geometry
            if target_geo is None:
                pip_w, pip_h = compute_pip_size_for_width(
                    PIP_DEFAULT_WIDTH, aspect, max_width=max_w
                )
                screen = QApplication.screenAt(self.geometry().center()) or QApplication.primaryScreen()
                if screen is not None:
                    avail = screen.availableGeometry()
                    target_geo = QRect(
                        avail.right() - pip_w - 24,
                        avail.bottom() - pip_h - 24,
                        pip_w,
                        pip_h,
                    )
                else:
                    target_geo = QRect(100, 100, pip_w, pip_h)
            else:
                pip_w, pip_h = compute_pip_size_for_width(
                    target_geo.width(), aspect, max_width=max_w
                )
                target_geo = QRect(target_geo.x(), target_geo.y(), pip_w, pip_h)

            self._is_pip = True
            self._pip_window.set_suppress_geometry_signal(True)
            try:
                self._pip_window.attach_player_view(self.player_view)
                self.player_view.set_overlay_owner(self._pip_window)
                self._pip_window.setGeometry(target_geo)
                if not self._pip_window.isVisible():
                    self._pip_window.show()
                self._pip_window.set_mode("manual")
                self._pip_window.raise_()
                self._pip_window.activateWindow()
            finally:
                self._pip_window.set_suppress_geometry_signal(False)

            # Switch MainWindow cleanly to Library/return view without changing its window flags
            self._set_player_shortcuts_enabled(False)
            self.stack.setCurrentIndex(self._return_page if self._return_page != self.PAGE_PLAYER else self.PAGE_LIBRARY)
            self.library_view.return_btn.setVisible(True)
            self.player_view.set_pip_mode(True)
            self.player_view.sync_overlay_geometry()
            self.player_view.show_overlays()
            self.player_view.raise_overlays()
        else:
            if self._pip_window.isVisible():
                self._last_pip_geometry = QRect(self._pip_window.geometry())
            self._is_pip = False
            self.player_view.set_pip_mode(False)
            if self._pip_window.isVisible():
                self._pip_window.hide()
            self._pip_window.set_mode("auto")
            self._pip_window.detach_player_view(self.player_view, self._central_host)
            self.player_view.set_overlay_owner(self)
            self.stack.setCurrentIndex(self.PAGE_PLAYER)
            self._sync_player_view_geometry()
            if not self.player_view.isVisible():
                self.player_view.show()
            self.player_view.raise_()
            self.player_view.set_active(True)
            self._set_player_shortcuts_enabled(True)
            if self.isMinimized():
                self.showNormal()
            self.raise_()
            self.activateWindow()
            QTimer.singleShot(40, self.player_view.sync_overlay_geometry)
            QTimer.singleShot(140, self.player_view.raise_overlays)

    # ------------------------------------------------------------------
    # Sleep Timer (Feature 30)
    # ------------------------------------------------------------------
    def set_sleep_timer_minutes(self, minutes: int, action: str = "pause") -> None:
        mins = max(1, min(720, int(minutes)))
        self._sleep_mode = "duration"
        self._sleep_action = "close" if action == "close" else "pause"
        self._sleep_preset_minutes = mins
        self._sleep_deadline = time.monotonic() + mins * 60.0
        self._sleep_timer.start()
        self._refresh_sleep_timer_ui()
        act_lbl = "close app" if self._sleep_action == "close" else "pause"
        self.player_view.controller.show_osd(f"Sleep Timer: {mins}m ({act_lbl})", 1400)

    def set_sleep_timer_end_of_episode(self, action: str = "pause") -> None:
        self._sleep_timer.stop()
        self._sleep_mode = "episode"
        self._sleep_action = "close" if action == "close" else "pause"
        self._sleep_deadline = None
        self._sleep_preset_minutes = None
        if self.player_view.controller.loop_mode == LOOP_SINGLE:
            self.player_view.controller.set_loop_mode(LOOP_OFF, show_osd=False)
        self._refresh_sleep_timer_ui()
        act_lbl = "close app" if self._sleep_action == "close" else "pause"
        self.player_view.controller.show_osd(f"Sleep Timer: End of episode ({act_lbl})", 1500)

    def set_sleep_timer_action(self, action: str) -> None:
        self._sleep_action = "close" if action == "close" else "pause"
        self._refresh_sleep_timer_ui()

    def cancel_sleep_timer(self) -> None:
        if not self._sleep_mode:
            return
        self._sleep_timer.stop()
        self._sleep_mode = ""
        self._sleep_deadline = None
        self._sleep_preset_minutes = None
        self._refresh_sleep_timer_ui()
        self.player_view.controller.show_osd("Sleep Timer cancelled", 1100)

    def _on_sleep_timer_tick(self) -> None:
        if self._sleep_mode != "duration" or self._sleep_deadline is None:
            self._sleep_timer.stop()
            return
        remaining = self._sleep_deadline - time.monotonic()
        if remaining <= 0.0:
            self._trigger_sleep_timer(reason="Time elapsed")
            return
        self._refresh_sleep_timer_ui()

    def _trigger_sleep_timer(self, *, reason: str) -> None:
        action = self._sleep_action
        self._sleep_timer.stop()
        self._sleep_mode = ""
        self._sleep_deadline = None
        self._sleep_preset_minutes = None
        self._refresh_sleep_timer_ui()
        if action == "close":
            self.player_view.controller.show_osd(f"Sleep Timer ({reason}) — Closing", 1000)
            QTimer.singleShot(0, self.close)
        else:
            self.player_view.controller.set_pause(True)
            self.player_view.controller.show_osd(f"Sleep Timer ({reason}) — Paused", 1800)

    def _refresh_sleep_timer_ui(self) -> None:
        verb = "Closing app" if self._sleep_action == "close" else "Pausing"
        if self._sleep_mode == "duration" and self._sleep_deadline is not None:
            rem_sec = max(0, int(round(self._sleep_deadline - time.monotonic())))
            formatted = _format_sleep_countdown(rem_sec)
            self.player_view.update_sleep_timer_ui(
                active=True,
                button_label=f"Sleep {formatted}",
                badge_text=formatted,
                status_text=f"{verb} in {formatted}",
                action=self._sleep_action,
                active_minutes=self._sleep_preset_minutes,
                end_of_episode=False,
            )
        elif self._sleep_mode == "episode":
            self.player_view.update_sleep_timer_ui(
                active=True,
                button_label="Sleep: End",
                badge_text="End",
                status_text=f"{verb} at end of current episode",
                action=self._sleep_action,
                active_minutes=None,
                end_of_episode=True,
            )
        else:
            self.player_view.update_sleep_timer_ui(
                active=False,
                button_label="Sleep",
                badge_text="Off",
                status_text="No sleep timer active.",
                action=self._sleep_action,
                active_minutes=None,
                end_of_episode=False,
            )

    def _on_player_error(self, message: str) -> None:
        QMessageBox.critical(self, APP_NAME, message)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._closing = True
        self._cancel_space_hold()
        if self._event_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._event_filter_installed = False
        self._sleep_timer.stop()
        self._volume_save_timer.stop()
        self._video_adj_save_timer.stop()
        self._eq_save_timer.stop()
        self._flush_volume_setting()
        self._flush_video_adj_setting()
        self._flush_eq_setting()
        self._smtc.close()
        self._update_startup_timer.stop()
        if self._update_progress_dialog is not None:
            self._update_progress_dialog.blockSignals(True)
            self._update_progress_dialog.close()
            self._update_progress_dialog.deleteLater()
            self._update_progress_dialog = None
        if self._update_worker is not None and self._update_worker.isRunning():
            self._update_worker.wait(1000)
        dl_worker = self._update_download_worker
        if dl_worker is not None and dl_worker.isRunning():
            try:
                dl_worker.progress.disconnect()
                dl_worker.download_finished.disconnect()
            except Exception:
                pass
            if not dl_worker.wait(3000):
                # Avoid destroying a running QThread (no cancellation token in Velopack).
                _DETACHED_UPDATE_THREADS.add(dl_worker)
                dl_worker.finished.connect(
                    lambda w=dl_worker: _DETACHED_UPDATE_THREADS.discard(w)
                )
                dl_worker.setParent(None)
                self._update_download_worker = None
        self.player_view.shutdown()
        self._pip_window.shutdown()
        self.scanner.shutdown()
        if self._ipc_server is not None:
            self._ipc_server.shutdown()
        if hasattr(self.library_view, "_refresh_timer"):
            self.library_view._refresh_timer.stop()
        if hasattr(self.folder_view, "_refresh_timer"):
            self.folder_view._refresh_timer.stop()
        if not self._signals_disconnected:
            self._signals_disconnected = True
            try:
                self.scanner.scan_results_ready.disconnect(self.db.apply_scan_results)
                self.scanner.single_folder_results_ready.disconnect(self.db.apply_single_folder_results)
                self.scanner.metadata_ready.disconnect(self.db.on_metadata_ready)
                self.scanner.thumbnail_ready.disconnect(self.db.on_thumbnail_ready)
                self.db.metadata_needed.disconnect(self.scanner.queue_metadata)
                self.player_view.progress_save_requested.disconnect(self.db.on_playback_progress)
            except Exception:
                pass
        self.db.close()
        super().closeEvent(event)
