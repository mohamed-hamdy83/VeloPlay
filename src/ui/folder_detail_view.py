"""Folder detail view: videos list/grid, search, sorting, and right-click actions."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.database.db import LibraryDatabase
from src.library.models import (
    DEFAULT_SKIP_INTRO_SECONDS,
    SKIP_INTRO_SECONDS_SETTING_KEY,
    VideoRecord,
    format_folder_name,
    format_total_duration_ms,
)
from src.ui.library_cards import VideoCard
from src.ui.library_view import _ResponsiveCardsHost
from src.ui.selection import SelectionState

VIDEO_SORT_OPTIONS = [
    ("Name", "name"),
    ("Date Added", "date_added"),
    ("Duration", "duration"),
    ("Size", "size"),
    ("Resolution", "resolution"),
]


class FolderDetailView(QWidget):
    """Displays videos inside a selected folder with full VeloPlay metadata and menus."""

    back_requested = Signal()
    play_video_requested = Signal(object, bool, list)  # VideoRecord, resume, playlist[VideoRecord]
    rename_video_requested = Signal(object)  # VideoRecord
    delete_video_requested = Signal(object)  # VideoRecord
    delete_videos_batch_requested = Signal(list)  # list[VideoRecord]
    folder_skip_seconds_changed = Signal(int, object)  # folder_id, int|None
    explorer_requested = Signal(str)  # path

    def __init__(self, db: LibraryDatabase, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._folder_id: int | None = None
        self._current_videos: list[VideoRecord] = []
        self._video_cards_by_id: dict[int, VideoCard] = {}
        self._selection = SelectionState()

        self._view_mode = self._db.get_setting("view_mode", "grid")
        if self._view_mode not in ("grid", "list"):
            self._view_mode = "grid"
        self._sort_field = self._db.get_setting("sort_field", "name")
        self._sort_desc = self._db.get_setting("sort_desc", "0") == "1"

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
    def selected_video_ids(self) -> set[int]:
        return set(self._selection.selected_ids)

    @property
    def is_selection_mode(self) -> bool:
        return self._selection.selection_mode

    def get_selected_videos(self) -> list[VideoRecord]:
        by_id = {v.id: v for v in self._current_videos}
        return [
            by_id[vid]
            for vid in self._selection.ordered_selected_ids([v.id for v in self._current_videos])
            if vid in by_id
        ]

    def set_selection_mode(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self._selection.selection_mode = enabled
        if not enabled and not self._selection.has_selection:
            self._selection.anchor_id = None
        self.select_btn.blockSignals(True)
        self.select_btn.setChecked(enabled)
        self.select_btn.blockSignals(False)
        self._sync_selection_ui()

    def select_all_visible(self) -> None:
        visible_ids = [v.id for v in self._current_videos]
        if not visible_ids:
            return
        self._selection.select_all(visible_ids)
        self._sync_selection_ui()

    def clear_selection(self) -> None:
        self._selection.clear()
        self.select_btn.blockSignals(True)
        self.select_btn.setChecked(False)
        self.select_btn.blockSignals(False)
        self._sync_selection_ui()

    @property
    def folder_id(self) -> int | None:
        return self._folder_id

    @property
    def current_playlist(self) -> list[VideoRecord]:
        return list(self._current_videos)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # --- Clean Two-Row Header ---
        header = QFrame()
        header.setObjectName("topHeader")
        h_outer = QVBoxLayout(header)
        h_outer.setContentsMargins(20, 12, 20, 12)
        h_outer.setSpacing(10)

        # Row 1: Back | Full Folder Title | Primary Resume Button | Overflow "⋮"
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(12)

        back_btn = QPushButton("← Library")
        back_btn.setObjectName("headerBtn")
        back_btn.setFixedHeight(32)
        back_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        back_btn.clicked.connect(self.back_requested.emit)

        self._raw_folder_title = "Folder"
        self.folder_title = QLabel("Folder")
        self.folder_title.setObjectName("heroTitle")
        self.folder_title.setStyleSheet("font-size: 19px; font-weight: 700; background: transparent;")
        self.folder_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.folder_title.setMinimumWidth(140)

        self.resume_folder_btn = QPushButton("▶ Resume")
        self.resume_folder_btn.setObjectName("primaryBtn")
        self.resume_folder_btn.setFixedHeight(32)
        self.resume_folder_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.resume_folder_btn.clicked.connect(self._on_resume_folder_clicked)

        self.more_btn = QPushButton("⋮")
        self.more_btn.setObjectName("headerBtn")
        self.more_btn.setFixedSize(34, 32)
        self.more_btn.setToolTip("Folder actions (Select Mode, Skip Duration, Explorer, Pin)")
        self.more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_btn.setStyleSheet("font-size: 16px; font-weight: 700; padding: 0px;")
        self.more_btn.clicked.connect(self._show_more_menu)

        row1.addWidget(back_btn)
        row1.addWidget(self.folder_title, 1)
        row1.addWidget(self.resume_folder_btn)
        row1.addWidget(self.more_btn)
        h_outer.addLayout(row1)

        # Row 2: Stats + Readable Pills (left) | Filter, Sort, Dir, Grid/List Toggle (right)
        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(10)

        meta_left = QHBoxLayout()
        meta_left.setContentsMargins(0, 0, 0, 0)
        meta_left.setSpacing(8)

        self.folder_badges_host = QWidget()
        self.folder_badges_host.setStyleSheet("background: transparent;")
        self.folder_badges_host.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.folder_badges_row = QHBoxLayout(self.folder_badges_host)
        self.folder_badges_row.setContentsMargins(0, 0, 0, 0)
        self.folder_badges_row.setSpacing(5)

        self._raw_folder_subtitle = ""
        self.folder_subtitle = QLabel("")
        self.folder_subtitle.setObjectName("mutedLabel")
        self.folder_subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.folder_subtitle.setMinimumWidth(140)

        meta_left.addWidget(self.folder_badges_host)
        meta_left.addWidget(self.folder_subtitle, 1)

        controls_right = QHBoxLayout()
        controls_right.setContentsMargins(0, 0, 0, 0)
        controls_right.setSpacing(6)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter videos…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(170)
        self.search_input.setMaximumWidth(240)
        self.search_input.setFixedHeight(30)
        self.search_input.textChanged.connect(lambda _: self.schedule_refresh())

        self.sort_combo = QComboBox()
        self.sort_combo.setFixedHeight(30)
        self.sort_combo.setMinimumWidth(108)
        for label, key in VIDEO_SORT_OPTIONS:
            self.sort_combo.addItem(label, key)
        idx = next((i for i, (_, k) in enumerate(VIDEO_SORT_OPTIONS) if k == self._sort_field), 0)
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

        controls_right.addWidget(self.search_input)
        controls_right.addWidget(self.sort_combo)
        controls_right.addWidget(self.sort_dir_btn)
        controls_right.addWidget(self.view_toggle_btn)

        row2.addLayout(meta_left, 1)
        row2.addLayout(controls_right)
        h_outer.addLayout(row2)
        root.addWidget(header)

        # Keep hidden compatibility references wired to the exact same handlers
        self.select_btn = QPushButton("Select")
        self.select_btn.setCheckable(True)
        self.select_btn.setVisible(False)
        self.select_btn.clicked.connect(self.set_selection_mode)
        self.grid_btn = QPushButton("Grid")
        self.grid_btn.setCheckable(True)
        self.grid_btn.setChecked(self._view_mode == "grid")
        self.grid_btn.setVisible(False)
        self.grid_btn.clicked.connect(lambda: self._set_view_mode("grid"))
        self.list_btn = QPushButton("List")
        self.list_btn.setCheckable(True)
        self.list_btn.setChecked(self._view_mode == "list")
        self.list_btn.setVisible(False)
        self.list_btn.clicked.connect(lambda: self._set_view_mode("list"))

        # --- Docked Batch Action Bar (visible when >= 1 video is selected) ---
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

        self.batch_watched_btn = QPushButton("Mark Watched")
        self.batch_watched_btn.setObjectName("batchBtn")
        self.batch_watched_btn.clicked.connect(lambda: self._on_batch_set_watched(True))

        self.batch_unwatched_btn = QPushButton("Mark Unwatched")
        self.batch_unwatched_btn.setObjectName("batchBtn")
        self.batch_unwatched_btn.clicked.connect(lambda: self._on_batch_set_watched(False))

        self.batch_reset_btn = QPushButton("Reset Progress")
        self.batch_reset_btn.setObjectName("batchBtn")
        self.batch_reset_btn.clicked.connect(self._on_batch_reset_progress)

        self.batch_queue_btn = QPushButton("Add to Queue")
        self.batch_queue_btn.setObjectName("batchBtn")
        self.batch_queue_btn.clicked.connect(self._on_batch_add_to_queue)

        self.batch_delete_btn = QPushButton("Delete")
        self.batch_delete_btn.setObjectName("batchDangerBtn")
        self.batch_delete_btn.clicked.connect(self._on_batch_delete)

        b_layout.addWidget(self.batch_count_lbl)
        b_layout.addWidget(self.batch_select_all_btn)
        b_layout.addWidget(self.batch_clear_btn)
        b_layout.addStretch(1)
        b_layout.addWidget(self.batch_watched_btn)
        b_layout.addWidget(self.batch_unwatched_btn)
        b_layout.addWidget(self.batch_reset_btn)
        b_layout.addWidget(self.batch_queue_btn)
        b_layout.addWidget(self.batch_delete_btn)
        root.addWidget(self.batch_bar)

        # --- Scroll Area ---
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        c_layout = QVBoxLayout(content)
        c_layout.setContentsMargins(24, 20, 24, 28)
        c_layout.setSpacing(12)

        self.empty_lbl = QLabel("No videos found.")
        self.empty_lbl.setObjectName("mutedLabel")
        self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_lbl.setMinimumHeight(140)
        self.empty_lbl.setVisible(False)
        c_layout.addWidget(self.empty_lbl)

        self.videos_host = _ResponsiveCardsHost(card_min_width=256, spacing=14)
        c_layout.addWidget(self.videos_host)
        c_layout.addStretch(1)

        self.scroll.setWidget(content)
        root.addWidget(self.scroll, 1)

    def open_folder(self, folder_id: int) -> None:
        self.clear_selection()
        self._folder_id = folder_id
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        # Sync view mode with latest setting
        saved_mode = self._db.get_setting("view_mode", "grid")
        if saved_mode in ("grid", "list"):
            self._view_mode = saved_mode
            self._sync_view_toggle_ui()
        self.refresh()

    def _sync_view_toggle_ui(self) -> None:
        self.grid_btn.setChecked(self._view_mode == "grid")
        self.list_btn.setChecked(self._view_mode == "list")
        if self._view_mode == "grid":
            self.view_toggle_btn.setText("⊞ Grid")
            self.view_toggle_btn.setToolTip("Showing Grid view — click to switch to List view")
        else:
            self.view_toggle_btn.setText("☰ List")
            self.view_toggle_btn.setToolTip("Showing List view — click to switch to Grid view")

    def _toggle_view_mode(self) -> None:
        self._set_view_mode("list" if self._view_mode == "grid" else "grid")

    def schedule_refresh(self) -> None:
        self._refresh_timer.start()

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
            self._db.set_setting("sort_field", self._sort_field)
            self.refresh()

    def _toggle_sort_dir(self) -> None:
        self._sort_desc = not self._sort_desc
        self.sort_dir_btn.setText("↓" if self._sort_desc else "↑")
        self._db.set_setting("sort_desc", "1" if self._sort_desc else "0")
        self.refresh()

    def _update_elided_header_text(self) -> None:
        title_w = max(140, self.folder_title.width() or 500)
        self.folder_title.setText(
            self.folder_title.fontMetrics().elidedText(
                self._raw_folder_title, Qt.TextElideMode.ElideRight, title_w
            )
        )
        sub_w = max(140, self.folder_subtitle.width() or 420)
        self.folder_subtitle.setText(
            self.folder_subtitle.fontMetrics().elidedText(
                self._raw_folder_subtitle, Qt.TextElideMode.ElideMiddle, sub_w
            )
        )

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._update_elided_header_text()

    def refresh(self) -> None:
        if self._folder_id is None:
            return
        folder = self._db.get_folder_by_id(self._folder_id)
        if folder is None:
            self.back_requested.emit()
            return

        formatted = format_folder_name(folder.name)
        self._raw_folder_title = formatted.display_title
        self.folder_title.setToolTip(f"{folder.name}\n{folder.path}")
        while self.folder_badges_row.count():
            item = self.folder_badges_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        if folder.is_pinned:
            pin_lbl = QLabel("PINNED")
            pin_lbl.setObjectName("badgePinned")
            pin_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.folder_badges_row.addWidget(pin_lbl)
        for badge_text in formatted.badges[:5]:
            b_lbl = QLabel(badge_text)
            b_lbl.setObjectName("badgeMeta")
            b_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.folder_badges_row.addWidget(b_lbl)
        self.folder_badges_host.setVisible(self.folder_badges_row.count() > 0)

        count_txt = "1 video" if folder.video_count == 1 else f"{folder.video_count} videos"
        self._raw_folder_subtitle = (
            f"{count_txt}  •  {format_total_duration_ms(folder.total_duration_ms)}  •  "
            f"{folder.watched_count}/{folder.video_count} watched  •  {folder.path}"
        )
        self.folder_subtitle.setToolTip(folder.path)
        self._update_elided_header_text()

        search = self.search_input.text().strip()
        videos = self._db.get_videos_in_folder(
            self._folder_id,
            search=search,
            sort_field=self._sort_field,
            sort_desc=self._sort_desc,
        )
        self._current_videos = videos
        self._selection.prune([v.id for v in videos])

        if folder.last_played_video_id is not None:
            self.resume_folder_btn.setText("▶ Resume Last")
            self.resume_folder_btn.setEnabled(True)
        elif videos:
            self.resume_folder_btn.setText("▶ Play First")
            self.resume_folder_btn.setEnabled(True)
        else:
            self.resume_folder_btn.setEnabled(False)

        if not videos:
            self._video_cards_by_id = {}
            self._sync_selection_ui()
            self.videos_host.clear()
            self.empty_lbl.setText(
                f'No videos match "{search}".' if search else "No videos in this folder."
            )
            self.empty_lbl.setVisible(True)
            return

        self.empty_lbl.setVisible(False)
        is_list = self._view_mode == "list"
        queued_ids = self._db.get_watch_later_video_ids()
        cards: list[QWidget] = []
        cards_by_id: dict[int, VideoCard] = {}
        for video in videos:
            is_lp = folder.last_played_video_id == video.id
            card = VideoCard(
                video=video,
                is_list_mode=is_list,
                is_last_played=is_lp,
                in_queue=(video.id in queued_ids),
                selected=self._selection.is_selected(video.id),
                selection_mode=self._selection.selection_mode,
            )
            card.play_requested.connect(self._on_play_video)
            card.toggle_watched_requested.connect(lambda v, w: self._db.set_video_watched(v.id, w))
            card.toggle_watch_later_requested.connect(self._on_toggle_watch_later)
            card.rename_requested.connect(self.rename_video_requested.emit)
            card.delete_requested.connect(self.delete_video_requested.emit)
            card.explorer_requested.connect(lambda v: self.explorer_requested.emit(v.path))
            card.selection_clicked.connect(self._on_video_selection_clicked)
            card.batch_context_menu_requested.connect(self._on_video_batch_context_menu)
            cards.append(card)
            cards_by_id[video.id] = card
        self._video_cards_by_id = cards_by_id
        self.videos_host.set_cards(cards, is_list_mode=is_list)
        self._sync_selection_ui()

    def _on_toggle_watch_later(self, video: VideoRecord, add: bool) -> None:
        if add:
            self._db.add_to_watch_later(video.id)
        else:
            self._db.remove_from_watch_later(video.id)

    def _on_video_selection_clicked(self, video: VideoRecord, modifiers: object) -> None:
        visible_ids = [v.id for v in self._current_videos]
        if self._selection.handle_click(video.id, visible_ids, modifiers):  # type: ignore[arg-type]
            self._sync_selection_ui()

    def _sync_selection_ui(self) -> None:
        for vid, card in self._video_cards_by_id.items():
            card.set_selection_state(
                selected=self._selection.is_selected(vid),
                selection_mode=self._selection.selection_mode,
            )
        count = self._selection.count
        self.batch_bar.setVisible(count > 0)
        if count > 0:
            self.batch_count_lbl.setText(f"{count} selected")

    def _on_batch_set_watched(self, watched: bool) -> None:
        selected = self.get_selected_videos()
        if not selected:
            return
        self._db.set_videos_watched_batch([v.id for v in selected], watched)

    def _on_batch_reset_progress(self) -> None:
        selected = self.get_selected_videos()
        if not selected:
            return
        self._db.reset_videos_progress_batch([v.id for v in selected])

    def _on_batch_add_to_queue(self) -> None:
        selected = self.get_selected_videos()
        if not selected:
            return
        self._db.add_videos_to_watch_later_batch([v.id for v in selected])

    def _on_batch_delete(self) -> None:
        selected = self.get_selected_videos()
        if not selected:
            return
        self.delete_videos_batch_requested.emit(selected)

    def _on_video_batch_context_menu(self, _video: VideoRecord, global_pos: object) -> None:
        selected = self.get_selected_videos()
        if not selected:
            return
        count = len(selected)
        noun = "Video" if count == 1 else "Videos"

        menu = QMenu(self)
        act_w = menu.addAction(f"Mark {count} {noun} as Watched")
        act_w.triggered.connect(lambda: self._on_batch_set_watched(True))
        act_uw = menu.addAction(f"Mark {count} {noun} as Unwatched")
        act_uw.triggered.connect(lambda: self._on_batch_set_watched(False))
        act_rst = menu.addAction(f"Reset Progress ({count} {noun})")
        act_rst.triggered.connect(self._on_batch_reset_progress)

        menu.addSeparator()
        act_q = menu.addAction(f"Add {count} {noun} to Queue")
        act_q.triggered.connect(self._on_batch_add_to_queue)

        menu.addSeparator()
        act_del = menu.addAction(f"Delete {count} {noun} to Recycle Bin…")
        act_del.triggered.connect(self._on_batch_delete)

        menu.addSeparator()
        act_clr = menu.addAction("Clear Selection")
        act_clr.triggered.connect(self.clear_selection)

        menu.exec(global_pos)  # type: ignore[arg-type]

    def _on_play_video(self, video: VideoRecord, resume: bool) -> None:
        self.play_video_requested.emit(video, resume, list(self._current_videos))

    def _on_resume_folder_clicked(self) -> None:
        if self._folder_id is None:
            return
        folder = self._db.get_folder_by_id(self._folder_id)
        if folder and folder.last_played_video_id is not None:
            lp = self._db.get_video_by_id(folder.last_played_video_id)
            if lp is not None:
                self.play_video_requested.emit(lp, lp.can_resume, list(self._current_videos))
                return
        if self._current_videos:
            first = self._current_videos[0]
            self.play_video_requested.emit(first, first.can_resume, list(self._current_videos))

    def _on_open_folder_explorer(self) -> None:
        if self._folder_id is None:
            return
        folder = self._db.get_folder_by_id(self._folder_id)
        if folder is not None:
            self.explorer_requested.emit(folder.path)

    def _effective_folder_skip_seconds(self, folder) -> tuple[int, bool]:
        if folder.skip_seconds is not None:
            return (int(folder.skip_seconds), True)
        try:
            default_val = int(
                self._db.get_setting(
                    SKIP_INTRO_SECONDS_SETTING_KEY, str(DEFAULT_SKIP_INTRO_SECONDS)
                )
            )
        except ValueError:
            default_val = DEFAULT_SKIP_INTRO_SECONDS
        return (max(5, min(600, default_val)), False)

    def _build_more_menu(self) -> QMenu:
        menu = QMenu(self)
        folder = self._db.get_folder_by_id(self._folder_id) if self._folder_id is not None else None

        act_select = menu.addAction("Select Mode")
        act_select.setCheckable(True)
        act_select.setChecked(self._selection.selection_mode)
        act_select.triggered.connect(lambda checked: self.set_selection_mode(checked))

        menu.addSeparator()
        if folder is not None:
            skip_val, is_custom = self._effective_folder_skip_seconds(folder)
            suffix = "*" if is_custom else ""
            act_skip = menu.addAction(f"Skip Intro Fallback Duration ({skip_val}s{suffix})…")
            act_skip.triggered.connect(self._on_edit_skip_seconds)

        menu.addSeparator()
        if folder is not None:
            pin_label = "Unpin Folder" if folder.is_pinned else "Pin Folder"
            act_pin = menu.addAction(pin_label)
            act_pin.triggered.connect(
                lambda: self._db.set_folder_pinned(folder.id, not folder.is_pinned)
            )

        act_exp = menu.addAction("Open in Explorer")
        act_exp.setEnabled(folder is not None)
        act_exp.triggered.connect(self._on_open_folder_explorer)
        return menu

    def _show_more_menu(self) -> None:
        menu = self._build_more_menu()
        hint = menu.sizeHint()
        pos = self.more_btn.mapToGlobal(self.more_btn.rect().bottomRight())
        pos.setX(pos.x() - hint.width())
        pos.setY(pos.y() + 6)
        menu.exec(pos)

    def _on_edit_skip_seconds(self) -> None:
        if self._folder_id is None:
            return
        folder = self._db.get_folder_by_id(self._folder_id)
        if folder is None:
            return
        current, _is_custom = self._effective_folder_skip_seconds(folder)
        val, ok = QInputDialog.getInt(
            self,
            "Folder Fallback Skip Duration",
            "Jump forward duration (seconds) when Tab is pressed with no active intro window:",
            value=max(5, min(600, current)),
            minValue=5,
            maxValue=600,
        )
        if ok:
            self._db.set_folder_skip_seconds(folder.id, val)
            self.folder_skip_seconds_changed.emit(folder.id, val)
            self.refresh()
