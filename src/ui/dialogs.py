"""Modal dialogs for library management (Root Folders, Rename, Queue, Stats, Drop)."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.config import get_app_icon_path
from src.database.db import LibraryDatabase
from src.library.models import (
    VideoRecord,
    format_display_filename,
    format_display_folder_name,
    format_duration_ms,
    format_hours_watched,
    format_total_duration_ms,
)
from src.win32_utils import apply_dark_titlebar

_INVALID_WIN_CHARS = set('<>:"/\\|?*')


class RootFoldersDialog(QDialog):
    """Manage watched library root folders."""

    def __init__(
        self,
        db: LibraryDatabase,
        on_rescan_all,
        on_root_added,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Manage Root Folders")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(560, 360)
        self._db = db
        self._on_rescan_all = on_rescan_all
        self._on_root_added = on_root_added

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        desc = QLabel(
            "VeloPlay watches these folders and automatically discovers new videos and subfolders."
        )
        desc.setObjectName("mutedLabel")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        self.list_widget = QListWidget()
        self.list_widget.currentRowChanged.connect(self._update_buttons)
        layout.addWidget(self.list_widget, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        add_btn = QPushButton("+ Add Folder…")
        add_btn.setObjectName("primaryBtn")
        add_btn.clicked.connect(self._add_folder)

        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setObjectName("dangerBtn")
        self.remove_btn.clicked.connect(self._remove_selected)

        rescan_btn = QPushButton("Rescan All")
        rescan_btn.clicked.connect(self._on_rescan_all)

        close_btn = QPushButton("Done")
        close_btn.clicked.connect(self.accept)

        btn_row.addWidget(add_btn)
        btn_row.addWidget(self.remove_btn)
        btn_row.addWidget(rescan_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        self._reload()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))


    def _reload(self) -> None:
        self.list_widget.clear()
        for root in self._db.get_root_folders():
            exists = os.path.isdir(root.path)
            label = root.path if exists else f"{root.path}  (Offline / Missing)"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, root.id)
            if not exists:
                item.setForeground(Qt.GlobalColor.darkYellow)
            self.list_widget.addItem(item)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.remove_btn.setEnabled(self.list_widget.currentItem() is not None)

    def _add_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Video Root Folder")
        if not chosen:
            return
        root_id = self._db.add_root_folder(chosen)
        if root_id is not None:
            self._on_root_added(chosen)
            self._reload()

    def _remove_selected(self) -> None:
        item = self.list_widget.currentItem()
        if item is None:
            return
        root_id = int(item.data(Qt.ItemDataRole.UserRole))
        ans = QMessageBox.question(
            self,
            "Remove Root Folder",
            "Remove this folder from your library?\n\n"
            "Your video files on disk will NOT be deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._db.remove_root_folder(root_id)
            self._reload()


class RenameVideoDialog(QDialog):
    """Prompt for a safe new filename for a video on disk."""

    def __init__(self, current_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Rename Video")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumWidth(460)
        self._original_path = Path(current_path)
        self._new_filename: str | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)

        label = QLabel("New filename:")
        label.setObjectName("cardTitle")
        layout.addWidget(label)

        self.input = QLineEdit(self._original_path.name)
        self.input.selectAll()
        # Select just the stem so users can keep the extension effortlessly
        stem_len = len(self._original_path.stem)
        if stem_len > 0:
            self.input.setSelection(0, stem_len)
        self.input.returnPressed.connect(self._validate_and_accept)
        layout.addWidget(self.input)

        hint = QLabel(f"Directory: {self._original_path.parent}")
        hint.setObjectName("tinyMuted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.error_lbl = QLabel("")
        self.error_lbl.setStyleSheet("color: #FF8A8D; font-size: 12px; background: transparent;")
        self.error_lbl.setVisible(False)
        layout.addWidget(self.error_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Rename")
        ok_btn.setObjectName("primaryBtn")
        ok_btn.clicked.connect(self._validate_and_accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(ok_btn)
        layout.addLayout(btn_row)

    @property
    def new_filename(self) -> str | None:
        return self._new_filename

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))


    def _show_error(self, msg: str) -> None:
        self.error_lbl.setText(msg)
        self.error_lbl.setVisible(True)

    def _validate_and_accept(self) -> None:
        name = self.input.text().strip()
        if not name:
            self._show_error("Filename cannot be empty.")
            return
        if any(ch in _INVALID_WIN_CHARS for ch in name):
            self._show_error('Filename cannot contain <>:"/\\|?* characters.')
            return
        if name.endswith((".", " ")):
            self._show_error("Filename cannot end with a dot or space.")
            return
        # If the user omitted the extension, preserve the original extension
        if not Path(name).suffix and self._original_path.suffix:
            name = f"{name}{self._original_path.suffix}"
        if name == self._original_path.name:
            self.reject()
            return
        target = self._original_path.with_name(name)
        if target.exists() and os.path.normcase(str(target)) != os.path.normcase(str(self._original_path)):
            self._show_error("A file with that name already exists in this folder.")
            return
        self._new_filename = name
        self.accept()


class WatchLaterDialog(QDialog):
    """Cross-folder 'Watch Later' / 'Up Next' playback queue manager."""

    def __init__(
        self,
        db: LibraryDatabase,
        on_play_video: Callable[[VideoRecord], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Watch Later Queue")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(620, 400)
        self._db = db
        self._on_play_video = on_play_video
        self._queue: list[VideoRecord] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        hdr = QHBoxLayout()
        title = QLabel("Up Next Queue")
        title.setObjectName("sectionTitle")
        self.count_lbl = QLabel("0 videos")
        self.count_lbl.setObjectName("mutedLabel")
        hdr.addWidget(title)
        hdr.addSpacing(6)
        hdr.addWidget(self.count_lbl)
        hdr.addStretch(1)
        layout.addLayout(hdr)

        hint = QLabel(
            "When a queued video finishes, Auto-Next advances through this queue across folders "
            "before returning to normal folder playback."
        )
        hint.setObjectName("mutedLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.list_widget = QListWidget()
        self.list_widget.currentRowChanged.connect(lambda _row: self._update_buttons())
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._play_selected())
        layout.addWidget(self.list_widget, 1)

        self.empty_lbl = QLabel(
            "Your Watch Later queue is empty.\n"
            "Right-click any video in Folder Detail View to add it."
        )
        self.empty_lbl.setObjectName("mutedLabel")
        self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_lbl.setMinimumHeight(80)
        layout.addWidget(self.empty_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.play_btn = QPushButton("▶ Play")
        self.play_btn.setObjectName("primaryBtn")
        self.play_btn.clicked.connect(self._play_selected)

        self.up_btn = QPushButton("▲ Up")
        self.up_btn.clicked.connect(self._move_up)

        self.down_btn = QPushButton("▼ Down")
        self.down_btn.clicked.connect(self._move_down)

        self.remove_btn = QPushButton("Remove")
        self.remove_btn.clicked.connect(self._remove_selected)

        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setObjectName("dangerBtn")
        self.clear_btn.clicked.connect(self._clear_all)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)

        btn_row.addWidget(self.play_btn)
        btn_row.addWidget(self.up_btn)
        btn_row.addWidget(self.down_btn)
        btn_row.addWidget(self.remove_btn)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        self._db.queue_changed.connect(self._reload)
        self._reload()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))


    def _selected_video_id(self) -> int | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        val = item.data(Qt.ItemDataRole.UserRole)
        return int(val) if val is not None else None

    def _reload(self, select_video_id: int | None = None) -> None:
        target_id = select_video_id if select_video_id is not None else self._selected_video_id()
        self._queue = self._db.get_watch_later_queue()
        count = len(self._queue)
        self.count_lbl.setText("1 video" if count == 1 else f"{count} videos")
        self.list_widget.setVisible(count > 0)
        self.empty_lbl.setVisible(count == 0)

        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        restore_row = -1
        for idx, video in enumerate(self._queue):
            clean_title = format_display_filename(video.filename)
            clean_folder = format_display_folder_name(video.folder_name) if video.folder_name else ""
            dur = format_duration_ms(video.duration_ms) if video.duration_ms > 0 else "—"
            meta_parts = [p for p in (clean_folder, dur) if p]
            line = f"{idx + 1}.  {clean_title}"
            if meta_parts:
                line = f"{line}  —  {' · '.join(meta_parts)}"
            item = QListWidgetItem(line)
            item.setData(Qt.ItemDataRole.UserRole, video.id)
            item.setToolTip(f"{video.filename}\n{video.path}")
            self.list_widget.addItem(item)
            if target_id is not None and video.id == target_id:
                restore_row = idx
        if restore_row >= 0:
            self.list_widget.setCurrentRow(restore_row)
        elif count > 0:
            self.list_widget.setCurrentRow(0)
        self.list_widget.blockSignals(False)
        self._update_buttons()

    def _update_buttons(self) -> None:
        row = self.list_widget.currentRow()
        count = len(self._queue)
        has_sel = 0 <= row < count
        self.play_btn.setEnabled(has_sel)
        self.remove_btn.setEnabled(has_sel)
        self.up_btn.setEnabled(has_sel and row > 0)
        self.down_btn.setEnabled(has_sel and row < count - 1)
        self.clear_btn.setEnabled(count > 0)

    def _move_up(self) -> None:
        vid = self._selected_video_id()
        if vid is not None and self._db.move_watch_later_up(vid):
            self._reload(select_video_id=vid)

    def _move_down(self) -> None:
        vid = self._selected_video_id()
        if vid is not None and self._db.move_watch_later_down(vid):
            self._reload(select_video_id=vid)

    def _remove_selected(self) -> None:
        vid = self._selected_video_id()
        if vid is not None:
            self._db.remove_from_watch_later(vid)

    def _clear_all(self) -> None:
        self._db.clear_watch_later()

    def _play_selected(self) -> None:
        vid = self._selected_video_id()
        if vid is None:
            return
        video = next((v for v in self._queue if v.id == vid), None) or self._db.get_video_by_id(vid)
        if video is not None:
            self._on_play_video(video)
            self.accept()


class LibraryStatsDialog(QDialog):
    """Dark-themed modal presenting watch statistics queried directly from SQLite."""

    def __init__(
        self,
        db: LibraryDatabase,
        include_hidden: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Library Watch Stats")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(600, 440)
        self.setMinimumWidth(520)
        self._db = db
        self.stats = self._db.get_library_stats(top_limit=5, include_hidden=include_hidden)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        title = QLabel("Library Watch Stats")
        title.setObjectName("heroTitle")
        layout.addWidget(title)

        # KPI cards row
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)

        hours_card, self.hours_val_lbl, self.hours_sub_lbl = self._make_kpi_card(
            "Hours Watched",
            format_hours_watched(self.stats.total_watched_ms),
            f"{format_total_duration_ms(self.stats.total_watched_ms)} of "
            f"{format_total_duration_ms(self.stats.total_duration_ms)} total",
        )
        pct = (
            int(round((self.stats.completed_videos / self.stats.total_videos) * 100))
            if self.stats.total_videos > 0
            else 0
        )
        videos_card, self.videos_val_lbl, self.videos_sub_lbl = self._make_kpi_card(
            "Videos Completed",
            f"{self.stats.completed_videos} / {self.stats.total_videos}",
            f"{pct}% complete · {self.stats.in_progress_videos} in progress",
        )
        v_pb = QProgressBar()
        v_pb.setObjectName("cardProgress")
        v_pb.setTextVisible(False)
        v_pb.setRange(0, 100)
        v_pb.setValue(pct)
        videos_card.layout().addWidget(v_pb)  # type: ignore[union-attr]

        folders_card, self.folders_val_lbl, self.folders_sub_lbl = self._make_kpi_card(
            "Active Folders",
            str(self.stats.active_folders),
            f"of {self.stats.total_folders} folders/series",
        )

        kpi_row.addWidget(hours_card, 1)
        kpi_row.addWidget(videos_card, 1)
        kpi_row.addWidget(folders_card, 1)
        layout.addLayout(kpi_row)

        # Top Watched Folders card
        top_card = QFrame()
        top_card.setObjectName("card")
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(14, 14, 14, 14)
        top_layout.setSpacing(10)

        top_title = QLabel("Top Watched Folders")
        top_title.setObjectName("sectionTitle")
        top_layout.addWidget(top_title)

        if not self.stats.top_folders:
            empty_lbl = QLabel("No watch activity recorded yet.")
            empty_lbl.setObjectName("mutedLabel")
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setMinimumHeight(90)
            top_layout.addWidget(empty_lbl)
        else:
            max_watched_ms = max(1, max(f.watched_ms for f in self.stats.top_folders))
            for rank, fstat in enumerate(self.stats.top_folders, start=1):
                row_w = QWidget()
                row_w.setStyleSheet("background: transparent;")
                row = QHBoxLayout(row_w)
                row.setContentsMargins(0, 2, 0, 2)
                row.setSpacing(10)

                rank_lbl = QLabel(f"#{rank}")
                rank_lbl.setObjectName("badgeBlue" if rank == 1 else "badgeRes")
                rank_lbl.setFixedWidth(28)
                rank_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                row.addWidget(rank_lbl)

                name_col = QVBoxLayout()
                name_col.setContentsMargins(0, 0, 0, 0)
                name_col.setSpacing(3)
                clean_name = format_display_folder_name(fstat.folder_name)
                name_lbl = QLabel(clean_name)
                name_lbl.setObjectName("cardTitle")
                name_lbl.setToolTip(f"{fstat.folder_name}\n{fstat.folder_path}")
                name_col.addWidget(name_lbl)

                bar = QProgressBar()
                bar.setObjectName("cardProgress")
                bar.setTextVisible(False)
                bar.setRange(0, 1000)
                bar.setValue(int((fstat.watched_ms / max_watched_ms) * 1000))
                name_col.addWidget(bar)
                row.addLayout(name_col, 1)

                dur_lbl = QLabel(format_total_duration_ms(fstat.watched_ms))
                dur_lbl.setObjectName("timeLabel")
                dur_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                row.addWidget(dur_lbl)

                ep_lbl = QLabel(f"{fstat.watched_count}/{fstat.video_count}")
                ep_lbl.setObjectName("mutedLabel")
                ep_lbl.setFixedWidth(44)
                ep_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                row.addWidget(ep_lbl)

                top_layout.addWidget(row_w)

        top_layout.addStretch(1)
        layout.addWidget(top_card, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        done_btn = QPushButton("Done")
        done_btn.setObjectName("primaryBtn")
        done_btn.clicked.connect(self.accept)
        btn_row.addWidget(done_btn)
        layout.addLayout(btn_row)

    @staticmethod
    def _make_kpi_card(label: str, value: str, subtitle: str) -> tuple[QFrame, QLabel, QLabel]:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(4)

        lbl = QLabel(label)
        lbl.setObjectName("mutedLabel")
        val_lbl = QLabel(value)
        val_lbl.setObjectName("statValue")
        sub_lbl = QLabel(subtitle)
        sub_lbl.setObjectName("tinyMuted")
        sub_lbl.setWordWrap(True)

        lay.addWidget(lbl)
        lay.addWidget(val_lbl)
        lay.addWidget(sub_lbl)
        return card, val_lbl, sub_lbl

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))



class FolderDropDialog(QDialog):
    """Prompt when a user drops a directory onto VeloPlay."""

    ACTION_OPEN = "open"
    ACTION_ADD_ROOT = "add_root"

    def __init__(self, folder_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Folder Dropped")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumWidth(460)
        self.choice = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        heading = QLabel(format_display_folder_name(folder_path))
        heading.setObjectName("sectionTitle")
        heading.setToolTip(folder_path)
        layout.addWidget(heading)

        path_lbl = QLabel(folder_path)
        path_lbl.setObjectName("tinyMuted")
        path_lbl.setWordWrap(True)
        layout.addWidget(path_lbl)

        prompt = QLabel(
            "Would you like to open this folder directly to browse its videos, "
            "or add it as a watched Library root folder?"
        )
        prompt.setObjectName("mutedLabel")
        prompt.setWordWrap(True)
        layout.addWidget(prompt)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)

        self.add_root_btn = QPushButton("Add as Library Root")
        self.add_root_btn.clicked.connect(lambda: self._pick(self.ACTION_ADD_ROOT))

        self.open_btn = QPushButton("Open Folder")
        self.open_btn.setObjectName("primaryBtn")
        self.open_btn.clicked.connect(lambda: self._pick(self.ACTION_OPEN))

        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.add_root_btn)
        btn_row.addWidget(self.open_btn)
        layout.addLayout(btn_row)

    def _pick(self, action: str) -> None:
        self.choice = action
        self.accept()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))

class BatchDeleteConfirmDialog(QDialog):
    """Dark-themed confirmation dialog for moving multiple videos/folders to Recycle Bin."""

    def __init__(
        self,
        title: str,
        summary_text: str,
        item_lines: list[str],
        warning_text: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        summary_lbl = QLabel(summary_text)
        summary_lbl.setObjectName("sectionTitle")
        summary_lbl.setWordWrap(True)
        layout.addWidget(summary_lbl)

        if warning_text:
            warn_lbl = QLabel(warning_text)
            warn_lbl.setStyleSheet(
                "color: #FFD27D; background-color: rgba(245, 166, 35, 0.14); "
                "border: 1px solid rgba(245, 166, 35, 0.45); border-radius: 6px; padding: 8px 10px;"
            )
            warn_lbl.setWordWrap(True)
            layout.addWidget(warn_lbl)

        preview_list = QListWidget()
        preview_list.setMaximumHeight(180)
        preview_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        for line in item_lines[:100]:
            preview_list.addItem(line)
        if len(item_lines) > 100:
            preview_list.addItem(f"… and {len(item_lines) - 100} more")
        layout.addWidget(preview_list)

        note_lbl = QLabel("Items will be moved to the Windows Recycle Bin (recoverable).")
        note_lbl.setObjectName("tinyMuted")
        layout.addWidget(note_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        self.cancel_btn.setDefault(True)

        self.confirm_btn = QPushButton("Move to Recycle Bin")
        self.confirm_btn.setObjectName("dangerBtn")
        self.confirm_btn.clicked.connect(self.accept)

        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.confirm_btn)
        layout.addLayout(btn_row)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))
