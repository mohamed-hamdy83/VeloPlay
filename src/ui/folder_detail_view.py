"""Folder detail view: videos list/grid, search, sorting, and right-click actions."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.database.db import LibraryDatabase
from src.library.models import VideoRecord, format_folder_name, format_total_duration_ms
from src.ui.library_cards import VideoCard
from src.ui.library_view import _ResponsiveCardsHost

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
    explorer_requested = Signal(str)  # path

    def __init__(self, db: LibraryDatabase, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._folder_id: int | None = None
        self._current_videos: list[VideoRecord] = []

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

        # --- Top Header ---
        header = QFrame()
        header.setObjectName("topHeader")
        header.setFixedHeight(64)
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(16, 0, 16, 0)
        h_layout.setSpacing(10)

        back_btn = QPushButton("← Library")
        back_btn.clicked.connect(self.back_requested.emit)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 6, 0, 6)
        title_col.setSpacing(2)
        title_top_row = QHBoxLayout()
        title_top_row.setContentsMargins(0, 0, 0, 0)
        title_top_row.setSpacing(6)
        self.folder_title = QLabel("Folder")
        self.folder_title.setObjectName("appTitle")
        self.folder_badges_host = QWidget()
        self.folder_badges_host.setStyleSheet("background: transparent;")
        self.folder_badges_row = QHBoxLayout(self.folder_badges_host)
        self.folder_badges_row.setContentsMargins(0, 0, 0, 0)
        self.folder_badges_row.setSpacing(4)
        title_top_row.addWidget(self.folder_title)
        title_top_row.addWidget(self.folder_badges_host)
        title_top_row.addStretch(1)
        self.folder_subtitle = QLabel("")
        self.folder_subtitle.setObjectName("tinyMuted")
        self.folder_subtitle.setMaximumWidth(520)
        title_col.addLayout(title_top_row)
        title_col.addWidget(self.folder_subtitle)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter videos…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(160)
        self.search_input.setMaximumWidth(280)
        self.search_input.textChanged.connect(lambda _: self.schedule_refresh())

        self.sort_combo = QComboBox()
        for label, key in VIDEO_SORT_OPTIONS:
            self.sort_combo.addItem(label, key)
        idx = next((i for i, (_, k) in enumerate(VIDEO_SORT_OPTIONS) if k == self._sort_field), 0)
        self.sort_combo.setCurrentIndex(idx)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)

        self.sort_dir_btn = QPushButton("↓" if self._sort_desc else "↑")
        self.sort_dir_btn.setFixedWidth(34)
        self.sort_dir_btn.setToolTip("Toggle ascending / descending sort")
        self.sort_dir_btn.clicked.connect(self._toggle_sort_dir)

        self.grid_btn = QPushButton("Grid")
        self.grid_btn.setObjectName("segmentBtn")
        self.grid_btn.setCheckable(True)
        self.grid_btn.setChecked(self._view_mode == "grid")
        self.grid_btn.clicked.connect(lambda: self._set_view_mode("grid"))

        self.list_btn = QPushButton("List")
        self.list_btn.setObjectName("segmentBtn")
        self.list_btn.setCheckable(True)
        self.list_btn.setChecked(self._view_mode == "list")
        self.list_btn.clicked.connect(lambda: self._set_view_mode("list"))

        self.resume_folder_btn = QPushButton("▶ Resume")
        self.resume_folder_btn.setObjectName("primaryBtn")
        self.resume_folder_btn.clicked.connect(self._on_resume_folder_clicked)

        self.explorer_btn = QPushButton("Explorer")
        self.explorer_btn.setToolTip("Open folder in File Explorer")
        self.explorer_btn.clicked.connect(self._on_open_folder_explorer)

        h_layout.addWidget(back_btn)
        h_layout.addSpacing(4)
        h_layout.addLayout(title_col, 1)
        h_layout.addWidget(self.search_input)
        h_layout.addWidget(self.sort_combo)
        h_layout.addWidget(self.sort_dir_btn)
        h_layout.addWidget(self.grid_btn)
        h_layout.addWidget(self.list_btn)
        h_layout.addWidget(self.explorer_btn)
        h_layout.addWidget(self.resume_folder_btn)
        root.addWidget(header)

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
        self._folder_id = folder_id
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        # Sync view mode with latest setting
        saved_mode = self._db.get_setting("view_mode", "grid")
        if saved_mode in ("grid", "list"):
            self._view_mode = saved_mode
            self.grid_btn.setChecked(saved_mode == "grid")
            self.list_btn.setChecked(saved_mode == "list")
        self.refresh()

    def schedule_refresh(self) -> None:
        self._refresh_timer.start()

    def _set_view_mode(self, mode: str) -> None:
        if mode == self._view_mode:
            self.grid_btn.setChecked(mode == "grid")
            self.list_btn.setChecked(mode == "list")
            return
        self._view_mode = mode
        self.grid_btn.setChecked(mode == "grid")
        self.list_btn.setChecked(mode == "list")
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

    def refresh(self) -> None:
        if self._folder_id is None:
            return
        folder = self._db.get_folder_by_id(self._folder_id)
        if folder is None:
            self.back_requested.emit()
            return

        formatted = format_folder_name(folder.name)
        self.folder_title.setText(formatted.display_title)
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
            self.folder_badges_row.addWidget(pin_lbl)
        for badge_text in formatted.badges[:4]:
            b_lbl = QLabel(badge_text)
            b_lbl.setObjectName("badgeMeta")
            self.folder_badges_row.addWidget(b_lbl)
        count_txt = "1 video" if folder.video_count == 1 else f"{folder.video_count} videos"
        raw_sub = (
            f"{count_txt}  •  {format_total_duration_ms(folder.total_duration_ms)}  •  "
            f"{folder.watched_count}/{folder.video_count} watched  •  {folder.path}"
        )
        fm = self.folder_subtitle.fontMetrics()
        self.folder_subtitle.setText(
            fm.elidedText(raw_sub, Qt.TextElideMode.ElideMiddle, max(220, self.folder_subtitle.maximumWidth()))
        )
        self.folder_subtitle.setToolTip(folder.path)

        search = self.search_input.text().strip()
        videos = self._db.get_videos_in_folder(
            self._folder_id,
            search=search,
            sort_field=self._sort_field,
            sort_desc=self._sort_desc,
        )
        self._current_videos = videos

        # Update top Resume/Play button
        if folder.last_played_video_id is not None:
            self.resume_folder_btn.setText("▶ Resume Last")
            self.resume_folder_btn.setEnabled(True)
        elif videos:
            self.resume_folder_btn.setText("▶ Play First")
            self.resume_folder_btn.setEnabled(True)
        else:
            self.resume_folder_btn.setEnabled(False)

        if not videos:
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
        for video in videos:
            is_lp = folder.last_played_video_id == video.id
            card = VideoCard(
                video=video,
                is_list_mode=is_list,
                is_last_played=is_lp,
                in_queue=(video.id in queued_ids),
            )
            card.play_requested.connect(self._on_play_video)
            card.toggle_watched_requested.connect(lambda v, w: self._db.set_video_watched(v.id, w))
            card.toggle_watch_later_requested.connect(self._on_toggle_watch_later)
            card.rename_requested.connect(self.rename_video_requested.emit)
            card.delete_requested.connect(self.delete_video_requested.emit)
            card.explorer_requested.connect(lambda v: self.explorer_requested.emit(v.path))
            cards.append(card)
        self.videos_host.set_cards(cards, is_list_mode=is_list)

    def _on_toggle_watch_later(self, video: VideoRecord, add: bool) -> None:
        if add:
            self._db.add_to_watch_later(video.id)
        else:
            self._db.remove_from_watch_later(video.id)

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
