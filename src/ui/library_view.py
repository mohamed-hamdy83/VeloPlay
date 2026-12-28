"""Library view: top bar, Continue Watching strip, and Folder Grid/List."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.config import (
    APP_NAME,
    APP_VERSION,
    find_media_tool,
    get_app_icon_path,
    get_bin_dir,
    get_resource_path,
)
from src.database.db import LibraryDatabase
from src.library.models import FolderRecord, VideoRecord
from src.ui.library_cards import ContinueWatchingCard, FolderCard
from src.ui.selection import SelectionState

FOLDER_SORT_OPTIONS = [
    ("Name", "name"),
    ("Last Played", "last_played"),
    ("Date Added", "date_added"),
    ("Duration", "duration"),
    ("Size", "size"),
]


class _ResponsiveCardsHost(QWidget):
    """Lays out cards in a responsive multi-column Grid or full-width List."""

    def __init__(self, card_min_width: int = 262, spacing: int = 14, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._card_min_width = card_min_width
        self._spacing = spacing
        self._cards: list[QWidget] = []
        self._is_list_mode = False
        self._current_cols = 0

        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(spacing)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

    def set_cards(self, cards: list[QWidget], is_list_mode: bool) -> None:
        self.clear()
        self._cards = cards
        self._is_list_mode = is_list_mode
        self._current_cols = 0
        self._relayout(force=True)

    def clear(self) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._cards = []
        self._current_cols = 0

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._relayout(force=False)

    def _compute_cols(self) -> int:
        if self._is_list_mode:
            return 1
        avail = max(self._card_min_width, self.width())
        return max(1, (avail + self._spacing) // (self._card_min_width + self._spacing))

    def _relayout(self, force: bool) -> None:
        if not self._cards:
            return
        cols = self._compute_cols()
        if not force and cols == self._current_cols:
            return
        self._current_cols = cols

        while self._grid.count():
            self._grid.takeAt(0)

        for c in range(self._grid.columnCount()):
            self._grid.setColumnStretch(c, 0)

        if self._is_list_mode:
            self._grid.setColumnStretch(0, 1)
            for idx, card in enumerate(self._cards):
                self._grid.addWidget(card, idx, 0)
        else:
            for idx, card in enumerate(self._cards):
                row, col = divmod(idx, cols)
                self._grid.addWidget(card, row, col)


class _BadgedMoreButton(QPushButton):
    """Compact '⋮' button with an optional subtle accent badge dot."""

    def __init__(self, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__("⋮", parent)
        self.setObjectName("headerBtn")
        self.setFixedSize(34, 32)
        self.setToolTip(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QPushButton#headerBtn { padding: 0px; font-size: 16px; font-weight: 700; }"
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
        p.drawEllipse(self.width() - 9, 4, 6, 6)
        p.end()


class LibraryView(QWidget):
    """Main Library screen featuring Continue Watching and Folder Grid/List."""

    add_root_requested = Signal()
    manage_roots_requested = Signal()
    queue_requested = Signal()
    stats_requested = Signal()
    settings_requested = Signal()
    rescan_requested = Signal()
    open_file_requested = Signal()
    return_to_player_requested = Signal()
    folder_opened = Signal(int)  # folder_id
    folder_resume_requested = Signal(int)  # folder_id
    video_play_requested = Signal(object, bool)  # VideoRecord, resume
    explorer_requested = Signal(str)  # path
    delete_folders_batch_requested = Signal(list)  # list[FolderRecord]

    def __init__(self, db: LibraryDatabase, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._view_mode = self._db.get_setting("view_mode", "grid")
        if self._view_mode not in ("grid", "list"):
            self._view_mode = "grid"
        self._sort_field = self._db.get_setting("folder_sort_field", "name")
        self._sort_desc = self._db.get_setting("folder_sort_desc", "0") == "1"
        self._show_hidden = self._db.get_setting("show_hidden", "0") == "1"
        self._queue_count = 0
        self._is_scanning = False
        self._scan_remaining = 0
        self._visible_folders: list[FolderRecord] = []
        self._folder_cards_by_id: dict[int, FolderCard] = {}
        self._selection = SelectionState()
        self._update_action_handler = None

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(120)
        self._refresh_timer.timeout.connect(self.refresh)

        self._build_ui()
        self._setup_selection_shortcuts()

    def _setup_selection_shortcuts(self) -> None:
        self._select_all_sc = QShortcut(QKeySequence("Ctrl+A"), self)
        self._select_all_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._select_all_sc.activated.connect(self._on_ctrl_a)

        self._clear_sel_sc = QShortcut(QKeySequence("Escape"), self)
        self._clear_sel_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._clear_sel_sc.activated.connect(self.clear_selection)

    def _on_ctrl_a(self) -> None:
        # Preserve native Ctrl+A text selection inside search_input.
        if self.search_input.hasFocus():
            self.search_input.selectAll()
            return
        self.select_all_visible()

    @property
    def selected_folder_ids(self) -> set[int]:
        return set(self._selection.selected_ids)

    @property
    def is_selection_mode(self) -> bool:
        return self._selection.selection_mode

    def get_selected_folders(self) -> list[FolderRecord]:
        by_id = {f.id: f for f in self._visible_folders}
        return [
            by_id[fid]
            for fid in self._selection.ordered_selected_ids([f.id for f in self._visible_folders])
            if fid in by_id
        ]

    def set_selection_mode(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self._selection.selection_mode = enabled
        if not enabled and not self._selection.has_selection:
            self._selection.anchor_id = None
        self._sync_selection_ui()

    def select_all_visible(self) -> None:
        visible_ids = [f.id for f in self._visible_folders]
        if not visible_ids:
            return
        self._selection.select_all(visible_ids)
        self._sync_selection_ui()

    def clear_selection(self) -> None:
        self._selection.clear()
        self._sync_selection_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- Decluttered Top Header (Logo + Wide Search | ▶ Player | + Add | ⋮) ---
        header = QFrame()
        header.setObjectName("topHeader")
        header.setFixedHeight(60)
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(20, 0, 20, 0)
        h_layout.setSpacing(12)

        logo = QLabel()
        logo.setFixedSize(28, 28)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet("background: transparent;")
        png_icon = get_resource_path("assets/icon.png")
        icon_src = png_icon if png_icon.is_file() else get_app_icon_path()
        logo_pm = QPixmap(str(icon_src)) if icon_src is not None else QPixmap()
        if not logo_pm.isNull():
            logo.setPixmap(
                logo_pm.scaled(
                    26,
                    26,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            logo.setText("▶")
            logo.setStyleSheet(
                "background-color: #0078D4; color: #FFFFFF; border-radius: 8px; "
                "font-size: 14px; font-weight: 700;"
            )
        title = QLabel(APP_NAME)
        title.setObjectName("appTitle")

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search folders or videos…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(220)
        self.search_input.setMaximumWidth(560)
        self.search_input.setFixedHeight(34)
        self.search_input.textChanged.connect(lambda _: self.schedule_refresh())

        self.return_btn = QPushButton("▶ Player")
        self.return_btn.setObjectName("headerBtn")
        self.return_btn.setFixedHeight(32)
        self.return_btn.setVisible(False)
        self.return_btn.setToolTip("Return to active video")
        self.return_btn.clicked.connect(self.return_to_player_requested.emit)

        add_btn = QPushButton("+ Add")
        add_btn.setObjectName("primaryBtn")
        add_btn.setFixedHeight(32)
        add_btn.setStyleSheet("padding: 5px 14px; font-size: 12px;")
        add_btn.setToolTip("Add a video root folder")
        add_btn.clicked.connect(self.add_root_requested.emit)
        self.add_btn = add_btn

        self.more_btn = _BadgedMoreButton(
            "More (Queue, Select Mode, Stats, Hidden Folders, Manage Roots, Rescan, Open File, Settings)"
        )
        self.more_btn.clicked.connect(self._show_more_menu)

        h_layout.addWidget(logo)
        h_layout.addWidget(title)
        h_layout.addSpacing(8)
        h_layout.addWidget(self.search_input, 1)
        h_layout.addStretch(1)
        h_layout.addWidget(self.return_btn)
        h_layout.addWidget(add_btn)
        h_layout.addWidget(self.more_btn)
        root.addWidget(header)

        # --- Docked Batch Action Bar (visible when >= 1 folder is selected) ---
        self.batch_bar = QFrame()
        self.batch_bar.setObjectName("batchActionBar")
        self.batch_bar.setVisible(False)
        b_layout = QHBoxLayout(self.batch_bar)
        b_layout.setContentsMargins(14, 8, 14, 8)
        b_layout.setSpacing(8)

        self.batch_count_lbl = QLabel("0 selected")
        self.batch_count_lbl.setObjectName("batchCountBadge")

        self.batch_select_all_btn = QPushButton("Select All")
        self.batch_select_all_btn.setObjectName("batchBtn")
        self.batch_select_all_btn.clicked.connect(self.select_all_visible)

        self.batch_clear_btn = QPushButton("Clear")
        self.batch_clear_btn.setObjectName("batchBtn")
        self.batch_clear_btn.clicked.connect(self.clear_selection)

        self.batch_pin_btn = QPushButton("Pin Selected")
        self.batch_pin_btn.setObjectName("batchBtn")
        self.batch_pin_btn.clicked.connect(self._on_batch_pin_toggle)

        self.batch_hide_btn = QPushButton("Hide Selected")
        self.batch_hide_btn.setObjectName("batchBtn")
        self.batch_hide_btn.clicked.connect(self._on_batch_hide_toggle)

        self.batch_watched_btn = QPushButton("Mark Watched")
        self.batch_watched_btn.setObjectName("batchBtn")
        self.batch_watched_btn.clicked.connect(lambda: self._on_batch_set_watched(True))

        self.batch_unwatched_btn = QPushButton("Mark Unwatched")
        self.batch_unwatched_btn.setObjectName("batchBtn")
        self.batch_unwatched_btn.clicked.connect(lambda: self._on_batch_set_watched(False))

        self.batch_reset_btn = QPushButton("Reset Progress")
        self.batch_reset_btn.setObjectName("batchBtn")
        self.batch_reset_btn.clicked.connect(self._on_batch_reset_progress)

        self.batch_delete_btn = QPushButton("Delete")
        self.batch_delete_btn.setObjectName("batchDangerBtn")
        self.batch_delete_btn.clicked.connect(self._on_batch_delete)

        b_layout.addWidget(self.batch_count_lbl)
        b_layout.addWidget(self.batch_select_all_btn)
        b_layout.addWidget(self.batch_clear_btn)
        b_layout.addStretch(1)
        b_layout.addWidget(self.batch_pin_btn)
        b_layout.addWidget(self.batch_hide_btn)
        b_layout.addWidget(self.batch_watched_btn)
        b_layout.addWidget(self.batch_unwatched_btn)
        b_layout.addWidget(self.batch_reset_btn)
        b_layout.addWidget(self.batch_delete_btn)
        root.addWidget(self.batch_bar)

        # --- Scrollable Content ---
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(24, 20, 24, 28)
        self.content_layout.setSpacing(22)

        # Continue Watching Section
        self.cw_section = QWidget()
        cw_layout = QVBoxLayout(self.cw_section)
        cw_layout.setContentsMargins(0, 0, 0, 0)
        cw_layout.setSpacing(10)

        cw_header = QLabel("Continue Watching")
        cw_header.setObjectName("sectionTitle")
        cw_layout.addWidget(cw_header)

        self.cw_scroll = QScrollArea()
        self.cw_scroll.setWidgetResizable(True)
        self.cw_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cw_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.cw_scroll.setFixedHeight(224)

        self.cw_host = QWidget()
        self.cw_row = QHBoxLayout(self.cw_host)
        self.cw_row.setContentsMargins(0, 0, 0, 8)
        self.cw_row.setSpacing(14)
        self.cw_row.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.cw_scroll.setWidget(self.cw_host)
        cw_layout.addWidget(self.cw_scroll)

        self.content_layout.addWidget(self.cw_section)

        # Folders Section
        self.folders_section = QWidget()
        f_layout = QVBoxLayout(self.folders_section)
        f_layout.setContentsMargins(0, 0, 0, 0)
        f_layout.setSpacing(12)

        f_header_row = QHBoxLayout()
        f_header_row.setContentsMargins(0, 0, 0, 0)
        f_header_row.setSpacing(8)
        self.folders_title = QLabel("Folders")
        self.folders_title.setObjectName("sectionTitle")
        self.folders_count_lbl = QLabel("")
        self.folders_count_lbl.setObjectName("mutedLabel")
        self.scan_badge = QLabel("")
        self.scan_badge.setObjectName("scanBadge")
        self.scan_badge.setVisible(False)

        self.sort_combo = QComboBox()
        self.sort_combo.setFixedHeight(30)
        self.sort_combo.setMinimumWidth(108)
        for label, key in FOLDER_SORT_OPTIONS:
            self.sort_combo.addItem(label, key)
        idx = next((i for i, (_, k) in enumerate(FOLDER_SORT_OPTIONS) if k == self._sort_field), 0)
        self.sort_combo.setCurrentIndex(idx)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)

        self.sort_dir_btn = QPushButton("↓" if self._sort_desc else "↑")
        self.sort_dir_btn.setObjectName("headerBtn")
        self.sort_dir_btn.setFixedSize(30, 30)
        self.sort_dir_btn.setToolTip("Toggle ascending / descending sort")
        self.sort_dir_btn.clicked.connect(self._toggle_sort_dir)

        self.view_toggle_btn = QPushButton("⊞ Grid" if self._view_mode == "grid" else "☰ List")
        self.view_toggle_btn.setObjectName("headerBtn")
        self.view_toggle_btn.setFixedHeight(30)
        self.view_toggle_btn.setMinimumWidth(72)
        self.view_toggle_btn.setToolTip("Switch between Grid and List views")
        self.view_toggle_btn.clicked.connect(self._toggle_view_mode)

        f_header_row.addWidget(self.folders_title)
        f_header_row.addWidget(self.folders_count_lbl)
        f_header_row.addWidget(self.scan_badge)
        f_header_row.addStretch(1)
        f_header_row.addWidget(self.sort_combo)
        f_header_row.addWidget(self.sort_dir_btn)
        f_header_row.addWidget(self.view_toggle_btn)
        f_layout.addLayout(f_header_row)

        self.no_match_lbl = QLabel("No folders match your search.")
        self.no_match_lbl.setObjectName("mutedLabel")
        self.no_match_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_match_lbl.setMinimumHeight(120)
        self.no_match_lbl.setVisible(False)
        f_layout.addWidget(self.no_match_lbl)

        self.folders_host = _ResponsiveCardsHost(card_min_width=262, spacing=14)
        f_layout.addWidget(self.folders_host)
        self.content_layout.addWidget(self.folders_section)

        # Empty State (no root folders configured yet)
        self.empty_state = self._build_empty_state()
        self.content_layout.addWidget(self.empty_state)

        self.content_layout.addStretch(1)
        self.scroll.setWidget(self.content)
        root.addWidget(self.scroll, 1)

    def _build_empty_state(self) -> QWidget:
        wrap = QWidget()
        outer = QVBoxLayout(wrap)
        outer.setContentsMargins(0, 36, 0, 20)
        outer.setSpacing(18)

        drop_card = QFrame()
        drop_card.setObjectName("dropZone")
        drop_card.setMinimumHeight(250)
        drop_card.setMaximumWidth(640)
        card_layout = QVBoxLayout(drop_card)
        card_layout.setContentsMargins(36, 36, 36, 36)
        card_layout.setSpacing(12)
        card_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        icon_lbl = QLabel("🎬")
        icon_lbl.setStyleSheet("font-size: 42px; background: transparent;")
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        hero = QLabel("Build your VeloPlay library")
        hero.setObjectName("heroTitle")
        hero.setAlignment(Qt.AlignmentFlag.AlignCenter)

        sub = QLabel(
            "Add a video root folder to automatically index subfolders, thumbnails, durations,\n"
            "resume timestamps, and watched status — or drop any video file here to play."
        )
        sub.setObjectName("mutedLabel")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        add_root_btn = QPushButton("+ Add Root Folder…")
        add_root_btn.setObjectName("primaryBtn")
        add_root_btn.clicked.connect(self.add_root_requested.emit)
        open_btn = QPushButton("Open Video File…  (Ctrl+O)")
        open_btn.clicked.connect(self.open_file_requested.emit)
        btn_row.addWidget(add_root_btn)
        btn_row.addWidget(open_btn)

        card_layout.addWidget(icon_lbl)
        card_layout.addWidget(hero)
        card_layout.addWidget(sub)
        card_layout.addSpacing(6)
        card_layout.addLayout(btn_row)

        center_row = QHBoxLayout()
        center_row.addStretch(1)
        center_row.addWidget(drop_card, 1)
        center_row.addStretch(1)
        outer.addLayout(center_row)

        # Binary status bar card
        status_card = QFrame()
        status_card.setObjectName("card")
        status_card.setMaximumWidth(640)
        s_layout = QHBoxLayout(status_card)
        s_layout.setContentsMargins(18, 12, 18, 12)
        s_layout.setSpacing(20)
        bin_dir = get_bin_dir()
        for label_text, ok in [
            ("libmpv-2.dll", (bin_dir / "libmpv-2.dll").is_file()),
            ("ffmpeg.exe", find_media_tool("ffmpeg.exe") is not None),
            ("ffprobe.exe", find_media_tool("ffprobe.exe") is not None),
        ]:
            color = "#2ECC71" if ok else "#E5484D"
            dot = "●" if ok else "○"
            item = QLabel(f'<span style="color:{color}">{dot}</span>  {label_text}')
            item.setStyleSheet("background: transparent; font-size: 12px;")
            s_layout.addWidget(item)
        s_layout.addStretch(1)
        ver = QLabel(f"v{APP_VERSION}")
        ver.setObjectName("mutedLabel")
        s_layout.addWidget(ver)

        status_row = QHBoxLayout()
        status_row.addStretch(1)
        status_row.addWidget(status_card, 1)
        status_row.addStretch(1)
        outer.addLayout(status_row)
        return wrap

    def set_scan_status(self, active: bool, remaining: int = 0) -> None:
        self._is_scanning = active
        self._scan_remaining = remaining
        if active:
            self.scan_badge.setText(f"Scanning & indexing… ({remaining})")
            self.scan_badge.setVisible(True)
        else:
            self.scan_badge.setVisible(False)

    def schedule_refresh(self) -> None:
        self._refresh_timer.start()

    def _sync_view_toggle_ui(self) -> None:
        if self._view_mode == "grid":
            self.view_toggle_btn.setText("⊞ Grid")
            self.view_toggle_btn.setToolTip("Showing Grid view — click to switch to List view")
        else:
            self.view_toggle_btn.setText("☰ List")
            self.view_toggle_btn.setToolTip("Showing List view — click to switch to Grid view")

    def _toggle_view_mode(self) -> None:
        self._set_view_mode("list" if self._view_mode == "grid" else "grid")

    def _set_view_mode(self, mode: str) -> None:
        if mode == self._view_mode:
            self._sync_view_toggle_ui()
            return
        self._view_mode = mode
        self._sync_view_toggle_ui()
        self._db.set_setting("view_mode", mode)
        self.refresh()

    def _on_sort_changed(self) -> None:
        field = self.sort_combo.currentData()
        if field:
            self._sort_field = str(field)
            self._db.set_setting("folder_sort_field", self._sort_field)
            self.refresh()

    def _toggle_sort_dir(self) -> None:
        self._sort_desc = not self._sort_desc
        self.sort_dir_btn.setText("↓" if self._sort_desc else "↑")
        self._db.set_setting("folder_sort_desc", "1" if self._sort_desc else "0")
        self.refresh()

    def _toggle_show_hidden(self, checked: bool) -> None:
        self._show_hidden = checked
        self._db.set_setting("show_hidden", "1" if checked else "0")
        self.refresh()

    def _build_more_menu(self) -> QMenu:
        menu = QMenu(self)

        update_info = getattr(self, "_available_update", None)
        if update_info is not None and getattr(update_info, "is_update_available", False):
            act_update = menu.addAction(f"Update Available (v{update_info.latest_version})…")
            act_update.triggered.connect(lambda: self._trigger_update_action(update_info))
            menu.addSeparator()

        q_label = (
            f"Watch Later Queue ({self._queue_count})"
            if self._queue_count > 0
            else "Watch Later Queue"
        )
        act_queue = menu.addAction(q_label)
        act_queue.triggered.connect(self.queue_requested.emit)

        act_select = menu.addAction("Select Mode")
        act_select.setCheckable(True)
        act_select.setChecked(self._selection.selection_mode)
        act_select.triggered.connect(lambda checked: self.set_selection_mode(checked))

        act_stats = menu.addAction("Watch Stats")
        act_stats.triggered.connect(self.stats_requested.emit)

        hidden_count = len(self._db.get_hidden_folders())
        hidden_label = f"Hidden Folders ({hidden_count})" if hidden_count > 0 else "Hidden Folders"
        act_hidden = menu.addAction(hidden_label)
        act_hidden.setCheckable(True)
        act_hidden.setChecked(self._show_hidden)
        act_hidden.triggered.connect(self._toggle_show_hidden)

        menu.addSeparator()

        act_manage = menu.addAction("Manage Root Folders")
        act_manage.triggered.connect(self.manage_roots_requested.emit)

        act_rescan = menu.addAction("Rescan Library")
        act_rescan.triggered.connect(self.rescan_requested.emit)

        act_open = menu.addAction("Open File…")
        act_open.triggered.connect(self.open_file_requested.emit)

        menu.addSeparator()

        act_settings = menu.addAction("Settings")
        act_settings.triggered.connect(self.settings_requested.emit)
        return menu

    def _show_more_menu(self) -> None:
        menu = self._build_more_menu()
        hint = menu.sizeHint()
        pos = self.more_btn.mapToGlobal(self.more_btn.rect().bottomRight())
        pos.setX(pos.x() - hint.width())
        pos.setY(pos.y() + 6)
        menu.exec(pos)

    def set_available_update(self, info: object | None) -> None:
        self._available_update = info
        self._refresh_more_badge()

    def set_update_action_handler(self, handler) -> None:
        self._update_action_handler = handler

    def _trigger_update_action(self, info: object) -> None:
        handler = getattr(self, "_update_action_handler", None)
        if handler is not None:
            handler(info)
            return
        self._open_update_url(getattr(info, "release_url", ""))

    def _open_update_url(self, url: str) -> None:
        from PySide6.QtCore import QUrl  # noqa: PLC0415
        from PySide6.QtGui import QDesktopServices  # noqa: PLC0415

        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _refresh_more_badge(self) -> None:
        update_info = getattr(self, "_available_update", None)
        has_update = bool(update_info is not None and getattr(update_info, "is_update_available", False))
        if has_update:
            from src.theme import get_theme_tokens  # noqa: PLC0415

            self.more_btn.set_badge_color(get_theme_tokens()["accent_light"])
            self.more_btn.setToolTip(
                f"More options — Update Available (v{update_info.latest_version})"
            )
        elif self._queue_count > 0:
            self.more_btn.set_badge_color("#1E88E5")
            self.more_btn.setToolTip(f"More options — Watch Later Queue ({self._queue_count})")
        else:
            self.more_btn.set_badge_color(None)
            self.more_btn.setToolTip(
                "More options (Queue, Select, Stats, Hidden, Manage Roots, Rescan, Open, Settings)"
            )

    def update_queue_count(self, count: int) -> None:
        self._queue_count = max(0, int(count))
        self._refresh_more_badge()

    def refresh(self) -> None:
        self.update_queue_count(self._db.get_watch_later_count())
        roots = self._db.get_root_folders()
        search = self.search_input.text().strip()
        has_roots = len(roots) > 0

        self.empty_state.setVisible(not has_roots)
        self.folders_section.setVisible(has_roots)

        # Continue Watching strip (hide during active search to keep focus on results)
        cw_videos = (
            self._db.get_continue_watching(limit=20, include_hidden=self._show_hidden)
            if (has_roots and not search)
            else []
        )
        self._populate_continue_watching(cw_videos)

        if not has_roots:
            self._visible_folders = []
            self._folder_cards_by_id = {}
            self._selection.prune([])
            self._sync_selection_ui()
            self.folders_host.clear()
            return

        folders = self._db.get_folders(
            include_hidden=self._show_hidden,
            search=search,
            sort_field=self._sort_field,
            sort_desc=self._sort_desc,
        )
        self._visible_folders = folders
        self._selection.prune([f.id for f in folders])
        most_recent_id = self._db.get_most_recent_folder_id(include_hidden=self._show_hidden)
        self.folders_count_lbl.setText(f"({len(folders)})")

        if not folders:
            self._folder_cards_by_id = {}
            self._sync_selection_ui()
            self.folders_host.clear()
            if self._is_scanning:
                self.no_match_lbl.setText("Scanning folders for videos…")
            elif search:
                self.no_match_lbl.setText(f'No folders or videos match "{search}".')
            else:
                self.no_match_lbl.setText("No video folders found in your root directories.")
            self.no_match_lbl.setVisible(True)
            return

        self.no_match_lbl.setVisible(False)
        is_list = self._view_mode == "list"
        cards: list[QWidget] = []
        cards_by_id: dict[int, FolderCard] = {}
        for folder in folders:
            card = FolderCard(
                folder=folder,
                is_list_mode=is_list,
                is_most_recent_folder=(folder.id == most_recent_id),
                selected=self._selection.is_selected(folder.id),
                selection_mode=self._selection.selection_mode,
            )
            card.open_requested.connect(lambda f: self.folder_opened.emit(f.id))
            card.resume_requested.connect(lambda f: self.folder_resume_requested.emit(f.id))
            card.toggle_hidden_requested.connect(self._on_toggle_folder_hidden)
            card.toggle_pinned_requested.connect(self._on_toggle_folder_pinned)
            card.mark_all_watched_requested.connect(self._on_mark_all_watched)
            card.explorer_requested.connect(lambda f: self.explorer_requested.emit(f.path))
            card.selection_clicked.connect(self._on_folder_selection_clicked)
            card.batch_context_menu_requested.connect(self._on_folder_batch_context_menu)
            cards.append(card)
            cards_by_id[folder.id] = card
        self._folder_cards_by_id = cards_by_id
        self.folders_host.set_cards(cards, is_list_mode=is_list)
        self._sync_selection_ui()

    def _populate_continue_watching(self, videos: list[VideoRecord]) -> None:
        while self.cw_row.count():
            item = self.cw_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        if not videos:
            self.cw_section.setVisible(False)
            return

        self.cw_section.setVisible(True)
        for video in videos:
            card = ContinueWatchingCard(video)
            card.play_requested.connect(lambda v: self.video_play_requested.emit(v, True))
            self.cw_row.addWidget(card)

    def _on_toggle_folder_hidden(self, folder: FolderRecord) -> None:
        self._db.set_folder_hidden(folder.id, not folder.is_hidden)

    def _on_toggle_folder_pinned(self, folder: FolderRecord) -> None:
        self._db.set_folder_pinned(folder.id, not folder.is_pinned)

    def _on_mark_all_watched(self, folder: FolderRecord, watched: bool) -> None:
        self._db.set_folder_all_watched(folder.id, watched)

    def _on_folder_selection_clicked(self, folder: FolderRecord, modifiers: object) -> None:
        visible_ids = [f.id for f in self._visible_folders]
        if self._selection.handle_click(folder.id, visible_ids, modifiers):  # type: ignore[arg-type]
            self._sync_selection_ui()

    def _sync_selection_ui(self) -> None:
        for fid, card in self._folder_cards_by_id.items():
            card.set_selection_state(
                selected=self._selection.is_selected(fid),
                selection_mode=self._selection.selection_mode,
            )
        selected = self.get_selected_folders()
        count = len(selected)
        self.batch_bar.setVisible(count > 0)
        if count > 0:
            self.batch_count_lbl.setText(f"{count} selected")
            any_unpinned = any(not f.is_pinned for f in selected)
            any_visible = any(not f.is_hidden for f in selected)
            self.batch_pin_btn.setText("Pin Selected" if any_unpinned else "Unpin Selected")
            self.batch_hide_btn.setText("Hide Selected" if any_visible else "Unhide Selected")

    def _on_batch_pin_toggle(self) -> None:
        selected = self.get_selected_folders()
        if not selected:
            return
        target_pinned = any(not f.is_pinned for f in selected)
        self._db.set_folders_pinned_batch([f.id for f in selected], target_pinned)

    def _on_batch_hide_toggle(self) -> None:
        selected = self.get_selected_folders()
        if not selected:
            return
        target_hidden = any(not f.is_hidden for f in selected)
        self._db.set_folders_hidden_batch([f.id for f in selected], target_hidden)

    def _on_batch_set_watched(self, watched: bool) -> None:
        selected = self.get_selected_folders()
        if not selected:
            return
        self._db.set_folders_all_watched_batch([f.id for f in selected], watched)

    def _on_batch_reset_progress(self) -> None:
        selected = self.get_selected_folders()
        if not selected:
            return
        self._db.reset_folders_progress_batch([f.id for f in selected])

    def _on_batch_delete(self) -> None:
        selected = self.get_selected_folders()
        if not selected:
            return
        self.delete_folders_batch_requested.emit(selected)

    def _on_folder_batch_context_menu(self, _folder: FolderRecord, global_pos: object) -> None:
        selected = self.get_selected_folders()
        if not selected:
            return
        count = len(selected)
        noun = "Folder" if count == 1 else "Folders"
        any_unpinned = any(not f.is_pinned for f in selected)
        any_visible = any(not f.is_hidden for f in selected)

        menu = QMenu(self)
        pin_verb = "Pin" if any_unpinned else "Unpin"
        act_pin = menu.addAction(f"{pin_verb} {count} {noun}")
        act_pin.triggered.connect(self._on_batch_pin_toggle)

        hide_verb = "Hide" if any_visible else "Unhide"
        act_hide = menu.addAction(f"{hide_verb} {count} {noun}")
        act_hide.triggered.connect(self._on_batch_hide_toggle)

        menu.addSeparator()
        act_w = menu.addAction(f"Mark {count} {noun} as Watched")
        act_w.triggered.connect(lambda: self._on_batch_set_watched(True))
        act_uw = menu.addAction(f"Mark {count} {noun} as Unwatched")
        act_uw.triggered.connect(lambda: self._on_batch_set_watched(False))
        act_rst = menu.addAction(f"Reset Progress ({count} {noun})")
        act_rst.triggered.connect(self._on_batch_reset_progress)

        menu.addSeparator()
        act_del = menu.addAction(f"Delete {count} {noun} to Recycle Bin…")
        act_del.triggered.connect(self._on_batch_delete)

        menu.addSeparator()
        act_clr = menu.addAction("Clear Selection")
        act_clr.triggered.connect(self.clear_selection)

        menu.exec(global_pos)  # type: ignore[arg-type]
