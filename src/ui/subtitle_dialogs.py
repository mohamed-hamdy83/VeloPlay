"""Dialogs for Settings (OpenSubtitles API), Subtitle Styling, and OpenSubtitles search."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Slot
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFontComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStyle,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.config import get_app_icon_path
from src.database.db import LibraryDatabase
from src.library.models import (
    CONTINUE_WATCHING_GROUP_BY_FOLDER_KEY,
    REMEMBER_FOLDER_PREFS_SETTING_KEY,
    format_display_folder_name,
)
from src.player.adjustments import (
    AUTO_PIP_ON_MINIMIZE_SETTING_KEY,
    BACKGROUND_AUDIO_SETTING_KEY,
)
from src.player.subtitles import (
    SubtitleStyle,
    build_subtitle_save_path,
    sanitize_hex_color,
)
from src.services.opensubtitles import (
    OpenSubtitlesDownloadWorker,
    OpenSubtitlesResult,
    OpenSubtitlesSearchWorker,
    compute_moviehash,
    parse_episode_query,
)
from src.theme import BG_ELEVATED, BORDER_COLOR
from src.win32_utils import apply_dark_titlebar

# Keep explicit strong references to active network QThreads so PySide6 never
# garbage-collects a worker mid-request (even if the dialog closes early).
class _WorkerRegistry(QObject):
    def __init__(self) -> None:
        super().__init__()
        self._workers: set[QThread] = set()

    def track(self, worker: QThread) -> None:
        self._workers.add(worker)
        worker.finished.connect(
            lambda w=worker: self._release(w),
            Qt.ConnectionType.QueuedConnection,
        )

    @Slot(object)
    def _release(self, worker: QThread) -> None:
        self._workers.discard(worker)
        worker.deleteLater()

    @property
    def active_count(self) -> int:
        return len(self._workers)


_WORKER_REGISTRY: _WorkerRegistry | None = None


def _get_worker_registry() -> _WorkerRegistry:
    global _WORKER_REGISTRY
    if _WORKER_REGISTRY is None:
        _WORKER_REGISTRY = _WorkerRegistry()
    return _WORKER_REGISTRY

COLOR_PRESETS = [
    ("White", "#FFFFFF"),
    ("Yellow", "#FFE066"),
    ("Cyan", "#66E3FF"),
    ("Soft Gray", "#D0D7E2"),
]

REQUEST_WATCHDOG_MS = 15_000


class _PaddedCodeSpinBox(QSpinBox):
    """QSpinBox formatting positive values with two-digit zero padding (e.g. S06, E01)."""

    def textFromValue(self, value: int) -> str:  # type: ignore[override]
        return f"{int(value):02d}"


class SettingsDialog(QDialog):
    """Application settings dialog (Appearance, Playback, Shortcuts, Portability, Updates, OpenSubtitles)."""

    def __init__(
        self,
        db: LibraryDatabase,
        on_open_subtitle_style: Callable[[], None] | None = None,
        on_theme_changed: Callable[[str, str], None] | None = None,
        on_open_shortcuts: Callable[[], None] | None = None,
        on_check_updates: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        from src.config import APP_VERSION, is_portable_mode  # noqa: PLC0415
        from src.theme import (  # noqa: PLC0415
            ACCENT_PRESETS,
            BASE_THEMES,
            load_theme_settings,
        )
        from src.update_checker import CHECK_UPDATES_SETTING_KEY  # noqa: PLC0415

        self.setWindowTitle("Settings")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self._initial_size_applied = False
        self._db = db
        self._on_open_subtitle_style = on_open_subtitle_style
        self._on_theme_changed = on_theme_changed
        self._on_open_shortcuts = on_open_shortcuts
        self._on_check_updates = on_check_updates
        self._check_updates_key = CHECK_UPDATES_SETTING_KEY

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)
        self._root_layout = root_layout

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_host = QWidget()
        layout = QVBoxLayout(scroll_host)
        layout.setContentsMargins(2, 2, 6, 2)
        layout.setSpacing(12)
        scroll.setWidget(scroll_host)
        root_layout.addWidget(scroll, 1)
        self._scroll = scroll
        self._scroll_host = scroll_host

        # Appearance card (Theme & Accent live presets)
        app_card = QFrame()
        app_card.setObjectName("card")
        app_layout = QVBoxLayout(app_card)
        app_layout.setContentsMargins(14, 12, 14, 12)
        app_layout.setSpacing(8)
        app_title = QLabel("Appearance")
        app_title.setObjectName("sectionTitle")
        app_layout.addWidget(app_title)

        cur_theme, cur_accent = load_theme_settings(self._db)
        theme_row = QHBoxLayout()
        theme_row.setSpacing(10)
        theme_row.addWidget(QLabel("Theme:"))
        self.theme_combo = QComboBox()
        for tid, base in BASE_THEMES.items():
            self.theme_combo.addItem(base.label, tid)
        t_idx = self.theme_combo.findData(cur_theme)
        if t_idx >= 0:
            self.theme_combo.setCurrentIndex(t_idx)
        theme_row.addWidget(self.theme_combo, 1)

        theme_row.addSpacing(8)
        theme_row.addWidget(QLabel("Accent:"))
        self.accent_combo = QComboBox()
        for aid, acc in ACCENT_PRESETS.items():
            self.accent_combo.addItem(acc.label, aid)
        a_idx = self.accent_combo.findData(cur_accent)
        if a_idx >= 0:
            self.accent_combo.setCurrentIndex(a_idx)
        theme_row.addWidget(self.accent_combo, 1)
        app_layout.addLayout(theme_row)

        self.theme_combo.currentIndexChanged.connect(self._emit_live_theme)
        self.accent_combo.currentIndexChanged.connect(self._emit_live_theme)
        layout.addWidget(app_card)

        # Playback preferences card
        pb_card = QFrame()
        pb_card.setObjectName("card")
        pb_layout = QVBoxLayout(pb_card)
        pb_layout.setContentsMargins(14, 14, 14, 14)
        pb_layout.setSpacing(8)

        pb_title = QLabel("Playback")
        pb_title.setObjectName("sectionTitle")
        pb_layout.addWidget(pb_title)

        self.background_audio_cb = QCheckBox(
            "Continue audio playback when minimized (Background Audio)"
        )
        self.background_audio_cb.setChecked(
            self._db.get_setting(BACKGROUND_AUDIO_SETTING_KEY, "0") != "0"
        )
        pb_layout.addWidget(self.background_audio_cb)

        self.auto_pip_cb = QCheckBox(
            "Auto-enter PiP when minimizing while playing"
        )
        self.auto_pip_cb.setChecked(
            self._db.get_setting(AUTO_PIP_ON_MINIMIZE_SETTING_KEY, "1") != "0"
        )
        pb_layout.addWidget(self.auto_pip_cb)

        pb_hint = QLabel(
            "When Background Audio is enabled, minimizing keeps audio playing in the background "
            "instead of entering PiP. When both are disabled, playback pauses on minimize and "
            "resumes when restored."
        )
        pb_hint.setObjectName("mutedLabel")
        pb_hint.setWordWrap(True)
        pb_layout.addWidget(pb_hint)

        self.cw_group_by_folder_cb = QCheckBox(
            "Group Continue Watching by folder (one card per series)"
        )
        self.cw_group_by_folder_cb.setChecked(
            self._db.get_setting(CONTINUE_WATCHING_GROUP_BY_FOLDER_KEY, "1") != "0"
        )
        pb_layout.addWidget(self.cw_group_by_folder_cb)

        self.remember_folder_prefs_cb = QCheckBox(
            "Remember audio language, subtitle language, and speed per folder"
        )
        self.remember_folder_prefs_cb.setChecked(
            self._db.get_setting(REMEMBER_FOLDER_PREFS_SETTING_KEY, "1") != "0"
        )
        pb_layout.addWidget(self.remember_folder_prefs_cb)
        layout.addWidget(pb_card)

        # Hidden Folders card (Feature 8)
        hf_card = QFrame()
        hf_card.setObjectName("card")
        hf_layout = QVBoxLayout(hf_card)
        hf_layout.setContentsMargins(14, 12, 14, 12)
        hf_layout.setSpacing(8)

        hf_title = QLabel("Hidden Folders")
        hf_title.setObjectName("sectionTitle")
        hf_layout.addWidget(hf_title)

        self.hidden_empty_lbl = QLabel("No hidden folders.")
        self.hidden_empty_lbl.setObjectName("mutedLabel")
        hf_layout.addWidget(self.hidden_empty_lbl)

        self.hidden_scroll = QScrollArea()
        self.hidden_scroll.setWidgetResizable(True)
        self.hidden_scroll.setMaximumHeight(120)
        self.hidden_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hidden_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self.hidden_host = QWidget()
        self.hidden_host.setStyleSheet("background: transparent;")
        self.hidden_rows = QVBoxLayout(self.hidden_host)
        self.hidden_rows.setContentsMargins(0, 0, 0, 0)
        self.hidden_rows.setSpacing(6)
        self.hidden_scroll.setWidget(self.hidden_host)
        hf_layout.addWidget(self.hidden_scroll)

        layout.addWidget(hf_card)
        self._reload_hidden_folders()

        # OpenSubtitles card
        os_card = QFrame()
        os_card.setObjectName("card")
        os_layout = QVBoxLayout(os_card)
        os_layout.setContentsMargins(14, 14, 14, 14)
        os_layout.setSpacing(10)

        os_title = QLabel("OpenSubtitles REST API")
        os_title.setObjectName("sectionTitle")
        os_layout.addWidget(os_title)

        os_hint = QLabel(
            "Add your API consumer key from opensubtitles.com (Profile → API Consumers). "
            "Username/password are optional and used only if you want your account download quota."
        )
        os_hint.setObjectName("mutedLabel")
        os_hint.setWordWrap(True)
        os_layout.addWidget(os_hint)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        self.api_key_input = QLineEdit(self._db.get_setting("opensubtitles_api_key", ""))
        self.api_key_input.setPlaceholderText("Paste your OpenSubtitles Api-Key")
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.show_key_btn = QPushButton("Show")
        self.show_key_btn.setCheckable(True)
        self.show_key_btn.setFixedWidth(60)
        self.show_key_btn.toggled.connect(self._toggle_api_key_visibility)
        key_row.addWidget(self.api_key_input, 1)
        key_row.addWidget(self.show_key_btn)
        form.addRow("API Key:", key_row)

        self.langs_input = QLineEdit(self._db.get_setting("opensubtitles_languages", "en"))
        self.langs_input.setPlaceholderText("e.g. en, es, fr")
        form.addRow("Default Languages:", self.langs_input)

        self.username_input = QLineEdit(self._db.get_setting("opensubtitles_username", ""))
        self.username_input.setPlaceholderText("Optional username for JWT login")
        form.addRow("Username (optional):", self.username_input)

        self.password_input = QLineEdit(self._db.get_setting("opensubtitles_password", ""))
        self.password_input.setPlaceholderText("Optional password")
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Password (optional):", self.password_input)

        os_layout.addLayout(form)
        layout.addWidget(os_card)

        if self._on_open_subtitle_style is not None:
            style_row = QHBoxLayout()
            style_lbl = QLabel("Subtitles appearance & vertical placement:")
            style_lbl.setObjectName("mutedLabel")
            style_btn = QPushButton("Subtitle Styling…")
            style_btn.clicked.connect(self._on_open_subtitle_style)
            style_row.addWidget(style_lbl, 1)
            style_row.addWidget(style_btn)
            layout.addLayout(style_row)

        # Keyboard Shortcuts card
        sc_card = QFrame()
        sc_card.setObjectName("card")
        sc_layout = QHBoxLayout(sc_card)
        sc_layout.setContentsMargins(14, 12, 14, 12)
        sc_layout.setSpacing(10)
        sc_info = QVBoxLayout()
        sc_info.setSpacing(2)
        sc_title = QLabel("Keyboard Shortcuts")
        sc_title.setObjectName("sectionTitle")
        sc_sub = QLabel("Switch VLC / YouTube / mpv presets or remap individual keys.")
        sc_sub.setObjectName("mutedLabel")
        sc_info.addWidget(sc_title)
        sc_info.addWidget(sc_sub)
        sc_layout.addLayout(sc_info, 1)
        self.shortcuts_btn = QPushButton("Customize Shortcuts…")
        self.shortcuts_btn.clicked.connect(self._open_shortcuts_dialog)
        sc_layout.addWidget(self.shortcuts_btn)
        layout.addWidget(sc_card)

        # Portability & Watch-History Backup card
        port_card = QFrame()
        port_card.setObjectName("card")
        port_layout = QVBoxLayout(port_card)
        port_layout.setContentsMargins(14, 12, 14, 12)
        port_layout.setSpacing(8)
        port_hdr = QHBoxLayout()
        port_title = QLabel("Portability & Backup")
        port_title.setObjectName("sectionTitle")
        port_hdr.addWidget(port_title)
        port_hdr.addStretch(1)
        self.portable_badge = QLabel("Portable Mode active")
        self.portable_badge.setObjectName("badgePortable")
        self.portable_badge.setVisible(is_portable_mode())
        port_hdr.addWidget(self.portable_badge)
        port_layout.addLayout(port_hdr)

        port_btns = QHBoxLayout()
        port_btns.setSpacing(8)
        self.export_history_btn = QPushButton("Export Watch History (JSON)…")
        self.export_history_btn.clicked.connect(self._on_export_history)
        self.import_history_btn = QPushButton("Import Watch History (JSON)…")
        self.import_history_btn.clicked.connect(self._on_import_history)
        port_btns.addWidget(self.export_history_btn)
        port_btns.addWidget(self.import_history_btn)
        port_btns.addStretch(1)
        port_layout.addLayout(port_btns)
        self.backup_status_lbl = QLabel("")
        self.backup_status_lbl.setObjectName("mutedLabel")
        self.backup_status_lbl.setWordWrap(True)
        self.backup_status_lbl.setVisible(False)
        port_layout.addWidget(self.backup_status_lbl)
        layout.addWidget(port_card)

        # Updates card
        upd_card = QFrame()
        upd_card.setObjectName("card")
        upd_layout = QVBoxLayout(upd_card)
        upd_layout.setContentsMargins(14, 12, 14, 12)
        upd_layout.setSpacing(8)
        upd_hdr = QHBoxLayout()
        upd_title = QLabel("Updates")
        upd_title.setObjectName("sectionTitle")
        upd_hdr.addWidget(upd_title)
        upd_hdr.addStretch(1)
        upd_ver = QLabel(f"v{APP_VERSION}")
        upd_ver.setObjectName("mutedLabel")
        upd_hdr.addWidget(upd_ver)
        upd_layout.addLayout(upd_hdr)

        upd_row = QHBoxLayout()
        self.check_updates_cb = QCheckBox("Check for updates on startup")
        self.check_updates_cb.setChecked(self._db.get_setting(self._check_updates_key, "1") != "0")
        upd_row.addWidget(self.check_updates_cb, 1)
        self.check_updates_btn = QPushButton("Check for Updates")
        self.check_updates_btn.clicked.connect(self._on_manual_check_updates)
        upd_row.addWidget(self.check_updates_btn)
        upd_layout.addLayout(upd_row)
        layout.addWidget(upd_card)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Settings")
        save_btn.setObjectName("primaryBtn")
        save_btn.clicked.connect(self._save_and_accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        self._btn_row = btn_row
        root_layout.addLayout(btn_row)

        self._fit_initial_size()

    def _available_screen_geometry(self):
        parent = self.parentWidget()
        screen = (
            parent.screen()
            if parent is not None and parent.screen() is not None
            else self.screen()
        )
        if screen is None:
            screen = QApplication.primaryScreen()
        return screen.availableGeometry() if screen is not None else None

    def _fit_initial_size(self) -> None:
        self.ensurePolished()
        self._scroll_host.ensurePolished()
        host_layout = self._scroll_host.layout()
        if host_layout is not None:
            host_layout.invalidate()
            host_layout.activate()
        self._root_layout.invalidate()
        self._root_layout.activate()

        host_hint = self._scroll_host.sizeHint()
        host_min_hint = self._scroll_host.minimumSizeHint()
        content_w = max(host_hint.width(), host_min_hint.width())
        content_min_w = host_min_hint.width()
        content_h = max(host_hint.height(), host_min_hint.height())

        vsb = self._scroll.verticalScrollBar()
        sb_extent = self._scroll.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        sb_w = max(vsb.sizeHint().width(), sb_extent)
        frame_w = 2 * self._scroll.frameWidth()
        frame_h = 2 * self._scroll.frameWidth()

        margins = self._root_layout.contentsMargins()
        margin_w = margins.left() + margins.right()
        margin_h = margins.top() + margins.bottom()
        btn_hint = self._btn_row.sizeHint()

        required_min_w = max(content_min_w + sb_w + frame_w, btn_hint.width()) + margin_w
        ideal_w = max(content_w + sb_w + frame_w + 16, btn_hint.width()) + margin_w
        ideal_h = (
            content_h
            + frame_h
            + btn_hint.height()
            + self._root_layout.spacing()
            + margin_h
            + 8
        )

        avail = self._available_screen_geometry()
        if avail is not None and avail.isValid():
            max_w = max(320, avail.width() - 32)
            max_h = max(320, avail.height() - 64)
            target_h_cap = max(min(680, max_h), min(max_h, int(avail.height() * 0.82)))
            min_w = min(required_min_w, max_w)
            target_w = min(max(ideal_w, min_w), max_w)
            target_h = min(max(ideal_h, min(520, max_h)), target_h_cap)
        else:
            min_w = required_min_w
            target_w = max(ideal_w, min_w)
            target_h = min(max(ideal_h, 520), 780)

        self.setMinimumWidth(min_w)
        self.resize(target_w, target_h)

    def _emit_live_theme(self) -> None:
        if self._on_theme_changed is not None:
            tid = str(self.theme_combo.currentData() or "dark_slate")
            aid = str(self.accent_combo.currentData() or "blue")
            self._on_theme_changed(tid, aid)

    def _open_shortcuts_dialog(self) -> None:
        if self._on_open_shortcuts is not None:
            self._on_open_shortcuts()
            return
        from src.player.shortcuts import ShortcutsDialog  # noqa: PLC0415

        dlg = ShortcutsDialog(self._db, parent=self)
        dlg.exec()

    def _on_export_history(self) -> None:
        from PySide6.QtWidgets import QFileDialog  # noqa: PLC0415

        from src.database.backup import export_watch_history  # noqa: PLC0415

        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Watch History",
            "veloplay_watch_history.json",
            "JSON Files (*.json)",
        )
        if not path:
            return
        try:
            payload = export_watch_history(self._db, path)
            self.backup_status_lbl.setText(
                f"Exported {len(payload['videos'])} videos, {len(payload['bookmarks'])} bookmarks."
            )
            self.backup_status_lbl.setVisible(True)
        except Exception as exc:
            self.backup_status_lbl.setText(f"Export failed: {exc}")
            self.backup_status_lbl.setVisible(True)

    def _on_import_history(self) -> None:
        from PySide6.QtWidgets import QFileDialog  # noqa: PLC0415

        from src.database.backup import import_watch_history  # noqa: PLC0415

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Watch History",
            "",
            "JSON Files (*.json)",
        )
        if not path:
            return
        try:
            res = import_watch_history(self._db, path)
            self.backup_status_lbl.setText(
                f"Merged: {res['videos_updated']} videos, {res['bookmarks_added']} bookmarks, "
                f"{res['queue_added']} queue items."
            )
            self.backup_status_lbl.setVisible(True)
        except Exception as exc:
            self.backup_status_lbl.setText(f"Import failed: {exc}")
            self.backup_status_lbl.setVisible(True)

    def _on_manual_check_updates(self) -> None:
        if self._on_check_updates is not None:
            self._on_check_updates()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._initial_size_applied:
            self._initial_size_applied = True
            self._fit_initial_size()
        apply_dark_titlebar(int(self.winId()))

    def _reload_hidden_folders(self) -> None:
        while self.hidden_rows.count():
            item = self.hidden_rows.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        hidden = self._db.get_hidden_folders()
        self.hidden_empty_lbl.setVisible(not hidden)
        self.hidden_scroll.setVisible(bool(hidden))
        for folder in hidden:
            row_w = QWidget()
            row_w.setStyleSheet("background: transparent;")
            row = QHBoxLayout(row_w)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)

            info = QVBoxLayout()
            info.setContentsMargins(0, 0, 0, 0)
            info.setSpacing(1)
            name_lbl = QLabel(format_display_folder_name(folder.name))
            name_lbl.setObjectName("cardTitle")
            name_lbl.setToolTip(f"{folder.name}\n{folder.path}")
            path_lbl = QLabel(folder.path)
            path_lbl.setObjectName("tinyMuted")
            path_lbl.setToolTip(folder.path)
            info.addWidget(name_lbl)
            info.addWidget(path_lbl)
            row.addLayout(info, 1)

            unhide_btn = QPushButton("Unhide")
            unhide_btn.setFixedWidth(74)
            unhide_btn.clicked.connect(lambda _c, fid=folder.id: self._unhide_folder(fid))
            row.addWidget(unhide_btn)
            self.hidden_rows.addWidget(row_w)

    def _unhide_folder(self, folder_id: int) -> None:
        # Calls main-thread DB slot which emits library_changed to refresh Library View.
        self._db.set_folder_hidden(folder_id, False)
        self._reload_hidden_folders()

    def _toggle_api_key_visibility(self, checked: bool) -> None:
        self.api_key_input.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )
        self.show_key_btn.setText("Hide" if checked else "Show")

    def _save_and_accept(self) -> None:
        from src.theme import save_theme_settings  # noqa: PLC0415

        # All SQLite writes stay strictly on the main thread.
        save_theme_settings(
            self._db,
            str(self.theme_combo.currentData() or "dark_slate"),
            str(self.accent_combo.currentData() or "blue"),
        )
        self._db.set_setting(
            self._check_updates_key,
            "1" if self.check_updates_cb.isChecked() else "0",
        )
        self._db.set_setting(
            BACKGROUND_AUDIO_SETTING_KEY,
            "1" if self.background_audio_cb.isChecked() else "0",
        )
        self._db.set_setting(
            AUTO_PIP_ON_MINIMIZE_SETTING_KEY,
            "1" if self.auto_pip_cb.isChecked() else "0",
        )
        self._db.set_setting(
            CONTINUE_WATCHING_GROUP_BY_FOLDER_KEY,
            "1" if self.cw_group_by_folder_cb.isChecked() else "0",
        )
        self._db.set_setting(
            REMEMBER_FOLDER_PREFS_SETTING_KEY,
            "1" if self.remember_folder_prefs_cb.isChecked() else "0",
        )
        self._db.set_setting("opensubtitles_api_key", self.api_key_input.text().strip())
        langs = self.langs_input.text().strip().lower() or "en"
        self._db.set_setting("opensubtitles_languages", langs)
        self._db.set_setting("opensubtitles_username", self.username_input.text().strip())
        self._db.set_setting("opensubtitles_password", self.password_input.text())
        self.accept()


class SubtitleStyleDialog(QDialog):
    """Live subtitle styling & vertical placement dialog."""

    def __init__(
        self,
        initial_style: SubtitleStyle,
        on_live_change: Callable[[SubtitleStyle], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Subtitle Styling & Placement")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumWidth(520)
        self._original = initial_style.normalized()
        self._current = initial_style.normalized()
        self._on_live_change = on_live_change
        self._accepted = False
        self._updating_ui = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        # Live miniature preview stage
        self.preview_stage = QFrame()
        self.preview_stage.setFixedHeight(124)
        self.preview_stage.setStyleSheet(
            f"background: qlineargradient(x1:0,y1:0,x2:0,y2:1,"
            f"stop:0 #1D2533, stop:1 #0B0D11);"
            f"border: 1px solid {BORDER_COLOR}; border-radius: 8px;"
        )
        stage_layout = QVBoxLayout(self.preview_stage)
        stage_layout.setContentsMargins(12, 8, 12, 10)
        stage_layout.addStretch(1)
        self.preview_lbl = QLabel("Sample subtitle — Preview")
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_lbl.setWordWrap(False)
        stage_layout.addWidget(self.preview_lbl, 0, Qt.AlignmentFlag.AlignHCenter)
        self._preview_bottom_spacer = stage_layout
        layout.addWidget(self.preview_stage)

        # Form controls
        form_card = QFrame()
        form_card.setObjectName("card")
        form = QFormLayout(form_card)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.font_combo = QFontComboBox()
        self.font_combo.setCurrentFont(QFont(self._current.font_family))
        self.font_combo.currentFontChanged.connect(lambda _f: self._emit_change())
        form.addRow("Font Family:", self.font_combo)

        size_row = QHBoxLayout()
        size_row.setSpacing(8)
        self.size_slider = QSlider(Qt.Orientation.Horizontal)
        self.size_slider.setRange(20, 90)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(20, 90)
        self.size_spin.setSuffix(" pt")
        self.size_slider.valueChanged.connect(self.size_spin.setValue)
        self.size_spin.valueChanged.connect(self.size_slider.setValue)
        self.size_slider.valueChanged.connect(lambda _v: self._emit_change())
        size_row.addWidget(self.size_slider, 1)
        size_row.addWidget(self.size_spin)
        form.addRow("Font Size:", size_row)

        color_row = QHBoxLayout()
        color_row.setSpacing(6)
        self.color_btn = QPushButton()
        self.color_btn.setFixedWidth(96)
        self.color_btn.clicked.connect(self._pick_color)
        color_row.addWidget(self.color_btn)
        for preset_name, hex_val in COLOR_PRESETS:
            pbtn = QPushButton()
            pbtn.setFixedSize(26, 26)
            pbtn.setToolTip(f"{preset_name} ({hex_val})")
            pbtn.setStyleSheet(
                f"background-color: {hex_val}; border: 1px solid #454D5C; border-radius: 5px;"
            )
            pbtn.clicked.connect(lambda _checked, h=hex_val: self._set_color(h))
            color_row.addWidget(pbtn)
        color_row.addStretch(1)
        form.addRow("Text Color:", color_row)

        self.outline_slider, self.outline_val_lbl = self._make_slider_row(0, 60, form, "Outline Size:")
        self.shadow_slider, self.shadow_val_lbl = self._make_slider_row(0, 60, form, "Shadow Offset:")
        self.bg_slider, self.bg_val_lbl = self._make_slider_row(0, 100, form, "Background Box:")
        self.margin_slider, self.margin_val_lbl = self._make_slider_row(0, 200, form, "Vertical Margin:")

        self.override_ass_cb = QCheckBox("Override embedded ASS/SSA subtitle styling")
        self.override_ass_cb.toggled.connect(lambda _c: self._emit_change())
        form.addRow("", self.override_ass_cb)

        layout.addWidget(form_card)

        btn_row = QHBoxLayout()
        reset_btn = QPushButton("Reset Defaults")
        reset_btn.clicked.connect(self._reset_defaults)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Style")
        save_btn.setObjectName("primaryBtn")
        save_btn.clicked.connect(self._save_and_accept)
        btn_row.addWidget(reset_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

        self._load_style_into_controls(self._current)
        self._update_preview()

    @property
    def selected_style(self) -> SubtitleStyle:
        return self._current.normalized()

    def _make_slider_row(
        self, minimum: int, maximum: int, form: QFormLayout, label: str
    ) -> tuple[QSlider, QLabel]:
        row = QHBoxLayout()
        row.setSpacing(8)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(minimum, maximum)
        slider.valueChanged.connect(lambda _v: self._emit_change())
        val_lbl = QLabel("")
        val_lbl.setObjectName("timeLabel")
        val_lbl.setFixedWidth(56)
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(slider, 1)
        row.addWidget(val_lbl)
        form.addRow(label, row)
        return slider, val_lbl

    def _load_style_into_controls(self, style: SubtitleStyle) -> None:
        self._updating_ui = True
        try:
            self._current = style.normalized()
            self.font_combo.setCurrentFont(QFont(self._current.font_family))
            self.size_slider.setValue(self._current.font_size)
            self.size_spin.setValue(self._current.font_size)
            self._refresh_color_button()
            self.outline_slider.setValue(int(round(self._current.outline_size * 10)))
            self.shadow_slider.setValue(int(round(self._current.shadow_offset * 10)))
            self.bg_slider.setValue(self._current.bg_box_opacity)
            self.margin_slider.setValue(self._current.margin_y)
            self.override_ass_cb.setChecked(self._current.override_ass)
            self._refresh_value_labels()
        finally:
            self._updating_ui = False

    def _refresh_color_button(self) -> None:
        hex_c = self._current.text_color
        self.color_btn.setText(hex_c)
        self.color_btn.setStyleSheet(
            f"background-color: {BG_ELEVATED}; color: {hex_c}; "
            f"border: 1px solid {hex_c}; border-radius: 6px; padding: 4px 8px; font-weight: 600;"
        )

    def _refresh_value_labels(self) -> None:
        self.outline_val_lbl.setText(f"{self._current.outline_size:.1f}")
        self.shadow_val_lbl.setText(f"{self._current.shadow_offset:.1f}")
        self.bg_val_lbl.setText(f"{self._current.bg_box_opacity}%")
        self.margin_val_lbl.setText(f"{self._current.margin_y} px")

    def _read_style_from_controls(self) -> SubtitleStyle:
        return SubtitleStyle(
            font_family=self.font_combo.currentFont().family() or "Segoe UI",
            font_size=self.size_slider.value(),
            text_color=self._current.text_color,
            outline_size=self.outline_slider.value() / 10.0,
            shadow_offset=self.shadow_slider.value() / 10.0,
            bg_box_opacity=self.bg_slider.value(),
            margin_y=self.margin_slider.value(),
            override_ass=self.override_ass_cb.isChecked(),
        ).normalized()

    def _update_preview(self) -> None:
        s = self._current
        px = max(12, min(26, int(round(s.font_size * 0.38))))
        bg_alpha = int(round((s.bg_box_opacity / 100.0) * 255))
        bg_css = f"rgba(0, 0, 0, {bg_alpha})" if s.bg_box_opacity > 0 else "transparent"
        bottom_pad = max(6, min(46, int(round(s.margin_y * 0.23))))
        self._preview_bottom_spacer.setContentsMargins(12, 8, 12, bottom_pad)
        self.preview_lbl.setStyleSheet(
            f"font-family: '{s.font_family}', 'Segoe UI', sans-serif; "
            f"font-size: {px}px; font-weight: 600; color: {s.text_color}; "
            f"background-color: {bg_css}; border: none; padding: 4px 12px; border-radius: 4px;"
        )

    def _emit_change(self) -> None:
        if self._updating_ui:
            return
        self._current = self._read_style_from_controls()
        self._refresh_value_labels()
        self._update_preview()
        self._on_live_change(self._current)

    def _set_color(self, hex_color: str) -> None:
        self._current.text_color = sanitize_hex_color(hex_color, "#FFFFFF")
        self._refresh_color_button()
        self._emit_change()

    def _pick_color(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._current.text_color), self, "Select Subtitle Color")
        if chosen.isValid():
            self._set_color(chosen.name())

    def _reset_defaults(self) -> None:
        self._load_style_into_controls(SubtitleStyle())
        self._update_preview()
        self._on_live_change(self._current)

    def _save_and_accept(self) -> None:
        self._current = self._read_style_from_controls()
        self._accepted = True
        self.accept()

    def reject(self) -> None:
        if not self._accepted:
            self._on_live_change(self._original)
        super().reject()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))


class OpenSubtitlesDialog(QDialog):
    """Async OpenSubtitles REST API v1 search & download dialog."""

    def __init__(
        self,
        db: LibraryDatabase,
        video_path: str,
        on_subtitle_downloaded: Callable[[str], None],
        on_open_settings: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Search OpenSubtitles")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(760, 500)
        self.setMinimumSize(620, 380)
        self._db = db
        self._video_path = Path(video_path).resolve()
        self._on_subtitle_downloaded = on_subtitle_downloaded
        self._on_open_settings = on_open_settings
        self._moviehash = compute_moviehash(self._video_path)
        self._results: list[OpenSubtitlesResult] = []
        self._search_worker: OpenSubtitlesSearchWorker | None = None
        self._download_worker: OpenSubtitlesDownloadWorker | None = None
        self._request_id = 0
        self._busy = False
        self._watchdog_timer = QTimer(self)
        self._watchdog_timer.setSingleShot(True)
        self._watchdog_timer.setInterval(REQUEST_WATCHDOG_MS)
        self._watchdog_timer.timeout.connect(self._on_request_timeout)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        # File context bar
        file_lbl = QLabel(f"Video: {self._video_path.name}")
        file_lbl.setObjectName("cardTitle")
        file_lbl.setWordWrap(True)
        layout.addWidget(file_lbl)

        # Missing API key banner
        self.api_banner = QFrame()
        self.api_banner.setStyleSheet(
            f"background-color: rgba(245, 166, 35, 0.14); "
            f"border: 1px solid rgba(245, 166, 35, 0.48); border-radius: 6px;"
        )
        banner_row = QHBoxLayout(self.api_banner)
        banner_row.setContentsMargins(12, 8, 12, 8)
        banner_lbl = QLabel("Configure your OpenSubtitles API key in Settings to search and download.")
        banner_lbl.setStyleSheet("color: #FFD27D; background: transparent;")
        banner_lbl.setWordWrap(True)
        banner_btn = QPushButton("Open Settings")
        banner_btn.clicked.connect(self._open_settings)
        banner_row.addWidget(banner_lbl, 1)
        banner_row.addWidget(banner_btn)
        layout.addWidget(self.api_banner)

        # Search form row (auto-parsed TV title + optional S/E parameters)
        parsed_title, parsed_season, parsed_ep = parse_episode_query(self._video_path)
        search_row = QHBoxLayout()
        search_row.setSpacing(6)

        self.query_input = QLineEdit(parsed_title)
        self.query_input.setPlaceholderText("Movie or show title…")
        self.query_input.returnPressed.connect(self._start_search)

        self.season_spin = _PaddedCodeSpinBox()
        self.season_spin.setRange(0, 99)
        self.season_spin.setSpecialValueText("—")
        self.season_spin.setPrefix("S")
        self.season_spin.setStyleSheet("QSpinBox { padding: 4px 4px; }")
        self.season_spin.setMinimumWidth(84)
        self.season_spin.setToolTip("Season number (0 / blank for movies or auto-parse)")
        self.season_spin.setValue(parsed_season or 0)

        self.episode_spin = _PaddedCodeSpinBox()
        self.episode_spin.setRange(0, 999)
        self.episode_spin.setSpecialValueText("—")
        self.episode_spin.setPrefix("E")
        self.episode_spin.setStyleSheet("QSpinBox { padding: 4px 4px; }")
        self.episode_spin.setMinimumWidth(90)
        self.episode_spin.setToolTip("Episode number (0 / blank for movies or auto-parse)")
        self.episode_spin.setValue(parsed_ep or 0)

        self.lang_input = QLineEdit(self._db.get_setting("opensubtitles_languages", "en"))
        self.lang_input.setPlaceholderText("en,es")
        self.lang_input.setFixedWidth(68)
        self.lang_input.setToolTip("Comma-separated ISO language codes (e.g. en, es, fr)")

        self.hash_cb = QCheckBox("Moviehash")
        self.hash_cb.setChecked(self._moviehash is not None)
        self.hash_cb.setEnabled(self._moviehash is not None)
        self.hash_cb.setToolTip(
            f"Hash: {self._moviehash}" if self._moviehash else "File smaller than 128 KB — hash unavailable"
        )

        self.search_btn = QPushButton("Search")
        self.search_btn.setObjectName("primaryBtn")
        self.search_btn.clicked.connect(self._start_search)

        self.cancel_req_btn = QPushButton("Cancel")
        self.cancel_req_btn.setVisible(False)
        self.cancel_req_btn.clicked.connect(self._cancel_active_request)

        search_row.addWidget(self.query_input, 1)
        search_row.addWidget(self.season_spin)
        search_row.addWidget(self.episode_spin)
        search_row.addWidget(QLabel("Lang:"))
        search_row.addWidget(self.lang_input)
        search_row.addWidget(self.hash_cb)
        search_row.addWidget(self.search_btn)
        search_row.addWidget(self.cancel_req_btn)
        layout.addLayout(search_row)

        # Results tree
        self.results_tree = QTreeWidget()
        self.results_tree.setHeaderLabels(["Release / Name", "Lang", "Downloads", "FPS", "Flags"])
        self.results_tree.setRootIsDecorated(False)
        self.results_tree.setAlternatingRowColors(False)
        self.results_tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        hdr = self.results_tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.results_tree.itemSelectionChanged.connect(self._update_buttons)
        self.results_tree.itemDoubleClicked.connect(lambda _item, _col: self._start_download())
        layout.addWidget(self.results_tree, 1)

        # Status & footer buttons
        self.status_lbl = QLabel("Enter a query and click Search.")
        self.status_lbl.setObjectName("mutedLabel")
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        settings_btn = QPushButton("API Settings…")
        settings_btn.clicked.connect(self._open_settings)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.reject)
        self.download_btn = QPushButton("Download && Load")
        self.download_btn.setObjectName("primaryBtn")
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._start_download)
        btn_row.addWidget(settings_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        btn_row.addWidget(self.download_btn)
        layout.addLayout(btn_row)

        self._refresh_api_banner()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))

    def _refresh_api_banner(self) -> None:
        has_key = bool(self._db.get_setting("opensubtitles_api_key", "").strip())
        self.api_banner.setVisible(not has_key)

    def _open_settings(self) -> None:
        self._on_open_settings()
        self._refresh_api_banner()
        self.lang_input.setText(self._db.get_setting("opensubtitles_languages", "en"))

    def _set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.search_btn.setEnabled(not self._busy)
        self.cancel_req_btn.setVisible(self._busy)
        self.download_btn.setEnabled(not self._busy and bool(self.results_tree.currentItem()))
        self.results_tree.setEnabled(not self._busy)

    def _update_buttons(self) -> None:
        self.download_btn.setEnabled(not self._busy and self.results_tree.currentItem() is not None)

    def _track_worker(self, worker: QThread) -> None:
        _get_worker_registry().track(worker)

    def _cancel_active_request(self) -> None:
        self._watchdog_timer.stop()
        self._request_id += 1
        self._detach_workers()
        self._set_busy(False)
        self._set_status("Request cancelled. You can search again.")

    def _on_request_timeout(self) -> None:
        if not self._busy:
            return
        self._request_id += 1
        self._detach_workers()
        self._set_busy(False)
        secs = self._watchdog_timer.interval() // 1000
        self._set_status(
            f"OpenSubtitles request timed out after {secs}s. Please check your connection and retry.",
            is_error=True,
        )

    def _set_status(self, text: str, is_error: bool = False) -> None:
        self.status_lbl.setText(text)
        if is_error:
            self.status_lbl.setStyleSheet("color: #FF8A8D; font-size: 12px; background: transparent;")
        else:
            self.status_lbl.setStyleSheet(
                "color: #9AA4B2; font-size: 12px; background: transparent;"
            )

    def _start_search(self) -> None:
        api_key = self._db.get_setting("opensubtitles_api_key", "").strip()
        if not api_key:
            self._refresh_api_banner()
            self._set_status("Please add your OpenSubtitles API key in Settings first.", is_error=True)
            return

        if self._busy:
            self._detach_workers()

        raw_query = self.query_input.text().strip()
        season = self.season_spin.value() or None
        episode = self.episode_spin.value() or None
        parsed_title, parsed_s, parsed_e = parse_episode_query(raw_query)
        if season is None and parsed_s is not None:
            season = parsed_s
            self.season_spin.setValue(parsed_s)
        if episode is None and parsed_e is not None:
            episode = parsed_e
            self.episode_spin.setValue(parsed_e)
        query = parsed_title if (parsed_s is not None and parsed_e is not None) else raw_query

        langs = self.lang_input.text().strip().lower() or "en"
        moviehash = self._moviehash if self.hash_cb.isChecked() else None

        self._request_id += 1
        req_id = self._request_id
        self._set_busy(True)
        ep_tag = f" (S{season:02d}E{episode:02d})" if (season is not None and episode is not None) else ""
        self._set_status(f"Searching OpenSubtitles for '{query}'{ep_tag}…")
        self.results_tree.clear()
        self._results = []

        # No Qt parent so closing the dialog mid-request never destroys a running QThread.
        worker = OpenSubtitlesSearchWorker(
            request_id=req_id,
            api_key=api_key,
            query=query,
            languages=langs,
            moviehash=moviehash,
            season_number=season,
            episode_number=episode,
        )
        worker.results_ready.connect(self._on_search_results)
        worker.failed.connect(self._on_worker_error)
        self._search_worker = worker
        self._track_worker(worker)
        self._watchdog_timer.start()
        worker.start()

    def _on_search_results(self, request_id: int, results: list[OpenSubtitlesResult]) -> None:
        if request_id != self._request_id:
            return
        self._watchdog_timer.stop()
        self._search_worker = None
        try:
            self._results = list(results)
            self.results_tree.clear()
            for idx, res in enumerate(self._results):
                flags: list[str] = []
                if res.moviehash_match:
                    flags.append("Hash ✓")
                if res.hearing_impaired:
                    flags.append("HI")
                item = QTreeWidgetItem(
                    [
                        res.release,
                        res.language.upper(),
                        f"{res.download_count:,}",
                        f"{res.fps:g}" if res.fps > 0 else "—",
                        " · ".join(flags) if flags else "—",
                    ]
                )
                item.setData(0, Qt.ItemDataRole.UserRole, idx)
                item.setToolTip(0, res.file_name or res.release)
                self.results_tree.addTopLevelItem(item)
            if self._results:
                self.results_tree.setCurrentItem(self.results_tree.topLevelItem(0))
                self._set_status(
                    f"Found {len(self._results)} subtitle result(s). Select one and click Download & Load."
                )
            else:
                self._set_status(
                    "No results found. Try adjusting the title, season/episode, or language."
                )
        except Exception as exc:
            self._set_status(f"Failed to display search results: {exc}", is_error=True)
        finally:
            self._set_busy(False)

    def _start_download(self) -> None:
        if self._busy:
            return
        item = self.results_tree.currentItem()
        if item is None:
            return
        idx = int(item.data(0, Qt.ItemDataRole.UserRole))
        if not (0 <= idx < len(self._results)):
            return
        selected = self._results[idx]

        api_key = self._db.get_setting("opensubtitles_api_key", "").strip()
        if not api_key:
            self._refresh_api_banner()
            self._set_status("Please add your OpenSubtitles API key in Settings first.", is_error=True)
            return

        dest_path = build_subtitle_save_path(self._video_path, lang=selected.language, ext=".srt")
        username = self._db.get_setting("opensubtitles_username", "")
        password = self._db.get_setting("opensubtitles_password", "")

        self._request_id += 1
        req_id = self._request_id
        self._set_busy(True)
        self._set_status(f"Downloading '{selected.release}'…")

        worker = OpenSubtitlesDownloadWorker(
            request_id=req_id,
            api_key=api_key,
            file_id=selected.file_id,
            dest_path=dest_path,
            username=username,
            password=password,
        )
        worker.download_ready.connect(self._on_download_ready)
        worker.failed.connect(self._on_worker_error)
        self._download_worker = worker
        self._track_worker(worker)
        self._watchdog_timer.start()
        worker.start()

    def _on_download_ready(self, request_id: int, saved_path: str, remaining: object) -> None:
        if request_id != self._request_id:
            return
        self._watchdog_timer.stop()
        self._download_worker = None
        self._set_busy(False)
        suffix = f" ({remaining} downloads remaining today)" if remaining is not None else ""
        self._set_status(f"Saved {Path(saved_path).name}{suffix}")
        self._on_subtitle_downloaded(saved_path)
        self.accept()

    def _on_worker_error(self, request_id: int, message: str) -> None:
        if request_id != self._request_id:
            return
        self._watchdog_timer.stop()
        self._search_worker = None
        self._download_worker = None
        self._set_busy(False)
        self._set_status(message, is_error=True)

    def _detach_workers(self) -> None:
        for worker in (self._search_worker, self._download_worker):
            if worker is None:
                continue
            for sig_name in ("results_ready", "download_ready", "failed"):
                sig = getattr(worker, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect()
                    except (RuntimeError, TypeError):
                        pass
        self._search_worker = None
        self._download_worker = None

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._watchdog_timer.stop()
        self._request_id += 1
        self._detach_workers()
        super().closeEvent(event)

    def reject(self) -> None:
        self._watchdog_timer.stop()
        self._request_id += 1
        self._detach_workers()
        super().reject()
