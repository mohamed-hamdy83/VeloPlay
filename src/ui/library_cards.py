"""Reusable VeloPlay cards for Continue Watching, Folders, and Videos."""

from __future__ import annotations

import os

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.library.models import (
    FolderRecord,
    VideoRecord,
    filter_display_badges,
    format_display_filename,
    format_display_folder_name,
    format_duration_ms,
    format_file_size,
    format_folder_name,
    format_media_filename,
    format_resolution_badge,
    format_total_duration_ms,
)


def _elide(label: QLabel, text: str, max_width: int) -> None:
    fm = QFontMetrics(label.font())
    label.setText(fm.elidedText(text, Qt.TextElideMode.ElideRight, max(40, max_width)))


def _repolish_card(widget: QWidget) -> None:
    st = widget.style()
    st.unpolish(widget)
    st.polish(widget)
    widget.update()


def _paint_checkbox(
    painter: QPainter,
    rect: QRectF,
    *,
    checked: bool,
) -> None:
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if checked:
        painter.setPen(QPen(QColor("#42A5F5"), 1.5))
        painter.setBrush(QColor("#0078D4"))
        painter.drawRoundedRect(rect, 4.0, 4.0)
        pen = QPen(QColor("#FFFFFF"), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawLine(
            QPointF(rect.left() + rect.width() * 0.24, rect.top() + rect.height() * 0.52),
            QPointF(rect.left() + rect.width() * 0.43, rect.top() + rect.height() * 0.72),
        )
        painter.drawLine(
            QPointF(rect.left() + rect.width() * 0.43, rect.top() + rect.height() * 0.72),
            QPointF(rect.left() + rect.width() * 0.77, rect.top() + rect.height() * 0.30),
        )
    else:
        painter.setPen(QPen(QColor(220, 230, 242, 210), 1.5))
        painter.setBrush(QColor(15, 19, 25, 185))
        painter.drawRoundedRect(rect, 4.0, 4.0)


class _SelectionCheckBadge(QWidget):
    """Compact painted selection checkbox for List-mode media cards."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = checked
        self.setFixedSize(20, 20)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_checked(self, checked: bool) -> None:
        if self._checked != checked:
            self._checked = checked
            self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        _paint_checkbox(p, QRectF(1.0, 1.0, 18.0, 18.0), checked=self._checked)
        p.end()


class ThumbnailCanvas(QWidget):
    """Painted 16:9 rounded thumbnail with optional overlays (progress bar, duration, pills, checkbox)."""

    def __init__(
        self,
        thumb_path: str | None,
        width: int,
        height: int,
        duration_text: str = "",
        progress_ratio: float = 0.0,
        top_left_badge: tuple[str, str] | None = None,  # (text, hex_bg_color)
        top_right_badge: tuple[str, str] | None = None,  # (text, hex_bg_color)
        dimmed: bool = False,
        placeholder_icon: str = "🎬",
        radius: int = 6,
        selected: bool = False,
        show_checkbox: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._thumb_path = thumb_path
        self._duration_text = duration_text
        self._progress_ratio = max(0.0, min(1.0, progress_ratio))
        self._top_left_badge = top_left_badge
        self._top_right_badge = top_right_badge
        self._dimmed = dimmed
        self._placeholder_icon = placeholder_icon
        self._radius = radius
        self._selected = selected
        self._show_checkbox = show_checkbox
        self._pixmap: QPixmap | None = None
        self.setFixedSize(width, height)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._load_pixmap()

    def set_selection_visual(self, selected: bool, show_checkbox: bool) -> None:
        if self._selected != selected or self._show_checkbox != show_checkbox:
            self._selected = selected
            self._show_checkbox = show_checkbox
            self.update()

    def _load_pixmap(self) -> None:
        if self._thumb_path and os.path.isfile(self._thumb_path):
            pm = QPixmap(self._thumb_path)
            if not pm.isNull():
                self._pixmap = pm.scaled(
                    self.size(),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        rect = QRectF(0, 0, self.width(), self.height())
        clip = QPainterPath()
        clip.addRoundedRect(rect, self._radius, self._radius)
        painter.setClipPath(clip)

        # Background fill
        painter.fillRect(rect, QColor("#101318"))

        if self._pixmap is not None:
            sx = (self._pixmap.width() - self.width()) // 2
            sy = (self._pixmap.height() - self.height()) // 2
            painter.drawPixmap(0, 0, self._pixmap, max(0, sx), max(0, sy), self.width(), self.height())
        else:
            font = QFont("Segoe UI Emoji", max(16, self.height() // 4))
            painter.setFont(font)
            painter.setPen(QColor("#3E4756"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._placeholder_icon)

        if self._dimmed:
            painter.fillRect(rect, QColor(12, 14, 18, 125))

        # Top-left pill badge (NEW / ✓ / LAST PLAYED)
        if self._top_left_badge is not None:
            badge_text, bg_hex = self._top_left_badge
            badge_font = QFont("Segoe UI", 8, QFont.Weight.Bold)
            painter.setFont(badge_font)
            fm = QFontMetrics(badge_font)
            tw = fm.horizontalAdvance(badge_text)
            th = fm.height()
            bx, by = 6.0, 6.0
            bw, bh = tw + 12.0, th + 4.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(bg_hex))
            painter.drawRoundedRect(QRectF(bx, by, bw, bh), 4, 4)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(QRectF(bx, by, bw, bh), Qt.AlignmentFlag.AlignCenter, badge_text)

        # Top-right pill badge (PINNED / QUEUED)
        if self._top_right_badge is not None:
            badge_text, bg_hex = self._top_right_badge
            badge_font = QFont("Segoe UI", 8, QFont.Weight.Bold)
            painter.setFont(badge_font)
            fm = QFontMetrics(badge_font)
            tw = fm.horizontalAdvance(badge_text)
            th = fm.height()
            bw, bh = tw + 12.0, th + 4.0
            bx = self.width() - bw - 6.0
            by = 6.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(bg_hex))
            painter.drawRoundedRect(QRectF(bx, by, bw, bh), 4, 4)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(QRectF(bx, by, bw, bh), Qt.AlignmentFlag.AlignCenter, badge_text)

        # Bottom-right duration pill
        if self._duration_text:
            dur_font = QFont("Cascadia Mono", 8, QFont.Weight.DemiBold)
            painter.setFont(dur_font)
            fm = QFontMetrics(dur_font)
            tw = fm.horizontalAdvance(self._duration_text)
            th = fm.height()
            pw, ph = tw + 10.0, th + 3.0
            px = self.width() - pw - 6.0
            py = self.height() - ph - (8.0 if self._progress_ratio > 0 else 6.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(12, 14, 18, 215))
            painter.drawRoundedRect(QRectF(px, py, pw, ph), 4, 4)
            painter.setPen(QColor("#F0F4F8"))
            painter.drawText(QRectF(px, py, pw, ph), Qt.AlignmentFlag.AlignCenter, self._duration_text)

        # Bottom-left selection checkbox (visible in Selection Mode or when selected)
        if self._show_checkbox or self._selected:
            by = self.height() - 24.0 - (6.0 if self._progress_ratio > 0 else 4.0)
            _paint_checkbox(painter, QRectF(6.0, by, 18.0, 18.0), checked=self._selected)

        # Bottom accent blue progress bar
        if self._progress_ratio > 0.0:
            bar_h = 4.0
            painter.fillRect(QRectF(0, self.height() - bar_h, self.width(), bar_h), QColor(255, 255, 255, 55))
            fill_w = max(4.0, self.width() * self._progress_ratio)
            fill_color = QColor("#2ECC71") if self._dimmed and self._progress_ratio >= 0.99 else QColor("#1E88E5")
            painter.fillRect(QRectF(0, self.height() - bar_h, fill_w, bar_h), fill_color)

        painter.end()


class ContinueWatchingCard(QFrame):
    """Horizontal strip card for resuming an in-progress video."""

    play_requested = Signal(object)  # VideoRecord

    def __init__(self, video: VideoRecord, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.video = video
        self.setObjectName("mediaCard")
        self.setProperty("highlighted", "true")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(250, 206)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        rem_ms = max(0, video.duration_ms - video.last_position_ms) if video.duration_ms > 0 else 0
        dur_label = f"{format_duration_ms(rem_ms)} left" if rem_ms > 0 else format_duration_ms(video.duration_ms)
        thumb = ThumbnailCanvas(
            thumb_path=video.thumb_path,
            width=234,
            height=124,
            duration_text=dur_label,
            progress_ratio=video.progress_ratio,
            top_left_badge=("RESUME", "#0078D4"),
        )
        layout.addWidget(thumb)

        formatted = format_media_filename(video.filename)
        title = QLabel()
        title.setObjectName("cardTitle")
        _elide(title, formatted.display_title, 228)
        title.setToolTip(video.filename)
        layout.addWidget(title)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(6)

        folder_lbl = QLabel()
        folder_lbl.setObjectName("tinyMuted")
        clean_folder = format_display_folder_name(video.folder_name) if video.folder_name else ""
        _elide(folder_lbl, f"{clean_folder}  •  {format_duration_ms(video.last_position_ms)}", 160)
        folder_lbl.setToolTip(f"{video.folder_name}\n{video.folder_path}" if video.folder_path else video.folder_name)
        bottom.addWidget(folder_lbl, 1)

        resume_btn = QPushButton("▶")
        resume_btn.setObjectName("resumeBtn")
        resume_btn.setFixedHeight(22)
        resume_btn.setToolTip(f"Resume at {format_duration_ms(video.last_position_ms)}")
        resume_btn.clicked.connect(lambda: self.play_requested.emit(self.video))
        bottom.addWidget(resume_btn)

        layout.addLayout(bottom)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.play_requested.emit(self.video)
        super().mouseReleaseEvent(event)


class FolderCard(QFrame):
    """Folder card supporting Grid and List modes with Last Played badge + Resume button."""

    open_requested = Signal(object)  # FolderRecord
    resume_requested = Signal(object)  # FolderRecord
    toggle_hidden_requested = Signal(object)  # FolderRecord
    toggle_pinned_requested = Signal(object)  # FolderRecord
    mark_all_watched_requested = Signal(object, bool)  # FolderRecord, watched
    explorer_requested = Signal(object)  # FolderRecord
    selection_clicked = Signal(object, object)  # FolderRecord, Qt.KeyboardModifiers
    batch_context_menu_requested = Signal(object, object)  # FolderRecord, QPoint

    def __init__(
        self,
        folder: FolderRecord,
        is_list_mode: bool = False,
        is_most_recent_folder: bool = False,
        selected: bool = False,
        selection_mode: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.folder = folder
        self._is_list_mode = is_list_mode
        self._selected = bool(selected)
        self._selection_mode = bool(selection_mode)
        self._thumb: ThumbnailCanvas | None = None
        self._list_check: _SelectionCheckBadge | None = None
        self.setObjectName("mediaCard")
        if is_most_recent_folder:
            self.setProperty("highlighted", "true")
        elif folder.is_hidden:
            self.setProperty("hiddenItem", "true")
        elif folder.is_pinned:
            self.setProperty("pinned", "true")
        self.setProperty("selected", "true" if self._selected else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        if is_list_mode:
            self._build_list(is_most_recent_folder)
        else:
            self._build_grid(is_most_recent_folder)

    @property
    def is_selected(self) -> bool:
        return self._selected

    def set_selection_state(self, selected: bool, selection_mode: bool) -> None:
        sel = bool(selected)
        mode = bool(selection_mode)
        changed = (sel != self._selected) or (mode != self._selection_mode)
        self._selected = sel
        self._selection_mode = mode
        if self._thumb is not None:
            self._thumb.set_selection_visual(
                sel, show_checkbox=(mode and not self._is_list_mode)
            )
        if self._list_check is not None:
            self._list_check.set_checked(sel)
            self._list_check.setVisible(mode or sel)
        if changed:
            self.setProperty("selected", "true" if sel else "false")
            _repolish_card(self)

    def _build_grid(self, is_most_recent: bool) -> None:
        self.setFixedSize(262, 260)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        badge: tuple[str, str] | None = None
        if self.folder.is_hidden:
            badge = ("HIDDEN", "#996515")
        elif is_most_recent:
            badge = ("LAST PLAYED", "#0078D4")

        right_badge: tuple[str, str] | None = ("PINNED", "#B07B1A") if self.folder.is_pinned else None

        watched_ratio = (
            self.folder.watched_count / self.folder.video_count
            if self.folder.video_count > 0
            else 0.0
        )
        thumb = ThumbnailCanvas(
            thumb_path=self.folder.preview_thumb_path,
            width=242,
            height=130,
            duration_text=format_total_duration_ms(self.folder.total_duration_ms),
            progress_ratio=watched_ratio if watched_ratio > 0 else 0.0,
            top_left_badge=badge,
            top_right_badge=right_badge,
            dimmed=self.folder.is_hidden,
            placeholder_icon="📁",
            selected=self._selected,
            show_checkbox=self._selection_mode,
        )
        self._thumb = thumb
        layout.addWidget(thumb)

        formatted = format_folder_name(self.folder.name)
        name_lbl = QLabel()
        name_lbl.setObjectName("cardTitle")
        _elide(name_lbl, formatted.display_title, 236)
        name_lbl.setToolTip(f"{self.folder.name}\n{self.folder.path}")
        layout.addWidget(name_lbl)

        if formatted.badges:
            pills_row = QHBoxLayout()
            pills_row.setContentsMargins(0, 0, 0, 0)
            pills_row.setSpacing(4)
            for badge_text in formatted.badges[:3]:
                b_lbl = QLabel(badge_text)
                b_lbl.setObjectName("badgeMeta")
                pills_row.addWidget(b_lbl)
            pills_row.addStretch(1)
            layout.addLayout(pills_row)

        count_txt = "1 video" if self.folder.video_count == 1 else f"{self.folder.video_count} videos"
        meta_txt = f"{count_txt}  •  {self.folder.watched_count}/{self.folder.video_count} watched"
        meta_lbl = QLabel(meta_txt)
        meta_lbl.setObjectName("mutedLabel")
        layout.addWidget(meta_lbl)

        layout.addStretch(1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(6)

        if self.folder.last_played_video_id is not None and self.folder.last_played_video_name:
            lp_display = format_display_filename(self.folder.last_played_video_name)
            lp_lbl = QLabel()
            lp_lbl.setObjectName("tinyMuted")
            _elide(lp_lbl, lp_display, 145)
            lp_lbl.setToolTip(f"Last played: {self.folder.last_played_video_name}")
            footer.addWidget(lp_lbl, 1)

            resume_btn = QPushButton("▶ Resume")
            resume_btn.setObjectName("resumeBtn")
            resume_btn.setFixedHeight(24)
            resume_btn.clicked.connect(self._on_resume_btn_clicked)
            footer.addWidget(resume_btn)
        else:
            path_lbl = QLabel()
            path_lbl.setObjectName("tinyMuted")
            _elide(path_lbl, self.folder.path, 230)
            path_lbl.setToolTip(self.folder.path)
            footer.addWidget(path_lbl, 1)

        layout.addLayout(footer)

    def _build_list(self, is_most_recent: bool) -> None:
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(88)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 14, 8)
        layout.setSpacing(14)

        watched_ratio = (
            self.folder.watched_count / self.folder.video_count
            if self.folder.video_count > 0
            else 0.0
        )
        list_check = _SelectionCheckBadge(checked=self._selected)
        list_check.setVisible(self._selection_mode or self._selected)
        self._list_check = list_check
        layout.addWidget(list_check)

        thumb = ThumbnailCanvas(
            thumb_path=self.folder.preview_thumb_path,
            width=120,
            height=68,
            duration_text=format_total_duration_ms(self.folder.total_duration_ms),
            progress_ratio=watched_ratio if watched_ratio > 0 else 0.0,
            dimmed=self.folder.is_hidden,
            placeholder_icon="📁",
        )
        self._thumb = thumb
        layout.addWidget(thumb)

        info = QVBoxLayout()
        info.setContentsMargins(0, 2, 0, 2)
        info.setSpacing(3)

        formatted = format_folder_name(self.folder.name)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        name_lbl = QLabel(formatted.display_title)
        name_lbl.setObjectName("cardTitle")
        name_lbl.setToolTip(f"{self.folder.name}\n{self.folder.path}")
        title_row.addWidget(name_lbl)

        if self.folder.is_pinned:
            pin_badge = QLabel("PINNED")
            pin_badge.setObjectName("badgePinned")
            title_row.addWidget(pin_badge)
        if is_most_recent:
            lp_badge = QLabel("LAST PLAYED")
            lp_badge.setObjectName("badgeBlue")
            title_row.addWidget(lp_badge)
        if self.folder.is_hidden:
            h_badge = QLabel("HIDDEN")
            h_badge.setObjectName("badgeHidden")
            title_row.addWidget(h_badge)
        title_row.addStretch(1)
        info.addLayout(title_row)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(6)
        count_txt = "1 video" if self.folder.video_count == 1 else f"{self.folder.video_count} videos"
        meta_lbl = QLabel(
            f"{count_txt}  •  {format_total_duration_ms(self.folder.total_duration_ms)}  •  "
            f"{self.folder.watched_count}/{self.folder.video_count} watched"
        )
        meta_lbl.setObjectName("mutedLabel")
        meta_row.addWidget(meta_lbl)
        for badge_text in formatted.badges[:5]:
            b_lbl = QLabel(badge_text)
            b_lbl.setObjectName("badgeMeta")
            meta_row.addWidget(b_lbl)
        meta_row.addStretch(1)
        info.addLayout(meta_row)

        sub_text = (
            f"Last played: {format_display_filename(self.folder.last_played_video_name)}"
            if self.folder.last_played_video_name
            else self.folder.path
        )
        sub_lbl = QLabel(sub_text)
        sub_lbl.setObjectName("tinyMuted")
        if self.folder.last_played_video_name:
            sub_lbl.setToolTip(f"Last played: {self.folder.last_played_video_name}")
        info.addWidget(sub_lbl)

        layout.addLayout(info, 1)

        if self.folder.last_played_video_id is not None:
            resume_btn = QPushButton("▶ Resume")
            resume_btn.setObjectName("resumeBtn")
            resume_btn.setFixedHeight(28)
            resume_btn.clicked.connect(self._on_resume_btn_clicked)
            layout.addWidget(resume_btn)

    def _on_resume_btn_clicked(self) -> None:
        mods = QApplication.keyboardModifiers()
        if self._selection_mode or (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
            self.selection_clicked.emit(self.folder, mods)
            return
        self.resume_requested.emit(self.folder)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            mods = event.modifiers()
            if self._selection_mode or (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
                self.selection_clicked.emit(self.folder, mods)
            else:
                self.open_requested.emit(self.folder)
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if self._selected:
            self.batch_context_menu_requested.emit(self.folder, event.globalPos())
            return
        menu = QMenu(self)
        act_open = menu.addAction("Open Folder")
        act_open.triggered.connect(lambda: self.open_requested.emit(self.folder))

        if self.folder.last_played_video_id is not None:
            act_resume = menu.addAction("Resume Last Played")
            act_resume.triggered.connect(lambda: self.resume_requested.emit(self.folder))

        menu.addSeparator()
        pin_label = "Unpin Folder" if self.folder.is_pinned else "Pin Folder"
        act_pin = menu.addAction(pin_label)
        act_pin.triggered.connect(lambda: self.toggle_pinned_requested.emit(self.folder))

        menu.addSeparator()
        act_watched = menu.addAction("Mark All as Watched")
        act_watched.triggered.connect(lambda: self.mark_all_watched_requested.emit(self.folder, True))
        act_unwatched = menu.addAction("Mark All as Unwatched")
        act_unwatched.triggered.connect(lambda: self.mark_all_watched_requested.emit(self.folder, False))

        menu.addSeparator()
        hide_label = "Unhide Folder" if self.folder.is_hidden else "Hide / Exclude Folder"
        act_hide = menu.addAction(hide_label)
        act_hide.triggered.connect(lambda: self.toggle_hidden_requested.emit(self.folder))

        act_exp = menu.addAction("Open in File Explorer")
        act_exp.triggered.connect(lambda: self.explorer_requested.emit(self.folder))

        menu.exec(event.globalPos())


class VideoCard(QFrame):
    """Video card for Folder Detail view (Grid & List modes, full context menu)."""

    play_requested = Signal(object, bool)  # VideoRecord, resume (True/False)
    toggle_watched_requested = Signal(object, bool)  # VideoRecord, target_watched
    toggle_watch_later_requested = Signal(object, bool)  # VideoRecord, add (True=add, False=remove)
    rename_requested = Signal(object)  # VideoRecord
    delete_requested = Signal(object)  # VideoRecord
    explorer_requested = Signal(object)  # VideoRecord
    selection_clicked = Signal(object, object)  # VideoRecord, Qt.KeyboardModifiers
    batch_context_menu_requested = Signal(object, object)  # VideoRecord, QPoint

    def __init__(
        self,
        video: VideoRecord,
        is_list_mode: bool = False,
        is_last_played: bool = False,
        in_queue: bool = False,
        selected: bool = False,
        selection_mode: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.video = video
        self._is_list_mode = is_list_mode
        self._is_last_played = is_last_played
        self._in_queue = bool(in_queue)
        self._selected = bool(selected)
        self._selection_mode = bool(selection_mode)
        self._thumb: ThumbnailCanvas | None = None
        self._list_check: _SelectionCheckBadge | None = None
        self.setObjectName("mediaCard")
        if is_last_played:
            self.setProperty("highlighted", "true")
        elif video.is_watched:
            self.setProperty("watched", "true")
        self.setProperty("selected", "true" if self._selected else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        if is_list_mode:
            self._build_list(is_last_played)
        else:
            self._build_grid(is_last_played)

    @property
    def is_selected(self) -> bool:
        return self._selected

    def set_selection_state(self, selected: bool, selection_mode: bool) -> None:
        sel = bool(selected)
        mode = bool(selection_mode)
        changed = (sel != self._selected) or (mode != self._selection_mode)
        self._selected = sel
        self._selection_mode = mode
        if self._thumb is not None:
            self._thumb.set_selection_visual(
                sel, show_checkbox=(mode and not self._is_list_mode)
            )
        if self._list_check is not None:
            self._list_check.set_checked(sel)
            self._list_check.setVisible(mode or sel)
        if changed:
            self.setProperty("selected", "true" if sel else "false")
            _repolish_card(self)

    def _build_grid(self, is_last_played: bool) -> None:
        self.setFixedSize(256, 238)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        badge: tuple[str, str] | None = None
        if is_last_played and self.video.is_watched:
            badge = ("LAST PLAYED ✓", "#239B56")
        elif is_last_played:
            badge = ("LAST PLAYED", "#0078D4")
        elif self.video.is_watched:
            badge = ("✓ WATCHED", "#239B56")
        elif self.video.is_new:
            badge = ("NEW", "#0078D4")

        right_badge: tuple[str, str] | None = ("QUEUED", "#1E88E5") if self._in_queue else None

        thumb = ThumbnailCanvas(
            thumb_path=self.video.thumb_path,
            width=236,
            height=130,
            duration_text=format_duration_ms(self.video.duration_ms),
            progress_ratio=self.video.progress_ratio if self.video.last_position_ms > 0 else 0.0,
            top_left_badge=badge,
            top_right_badge=right_badge,
            dimmed=self.video.is_watched,
            selected=self._selected,
            show_checkbox=self._selection_mode,
        )
        self._thumb = thumb
        layout.addWidget(thumb)

        formatted = format_media_filename(self.video.filename)
        title = QLabel()
        title.setObjectName("cardTitleDim" if self.video.is_watched else "cardTitle")
        _elide(title, formatted.display_title, 230)
        title.setToolTip(self.video.filename)
        layout.addWidget(title)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(5)

        res_text = format_resolution_badge(self.video.width, self.video.height)
        if res_text:
            res_lbl = QLabel(res_text)
            res_lbl.setObjectName("badgeRes")
            res_lbl.setToolTip(f"{self.video.width}×{self.video.height}")
            meta_row.addWidget(res_lbl)

        for badge_text in filter_display_badges(formatted.badges, res_text, max_count=2):
            b_lbl = QLabel(badge_text)
            b_lbl.setObjectName("badgeMeta")
            meta_row.addWidget(b_lbl)

        size_lbl = QLabel(format_file_size(self.video.file_size))
        size_lbl.setObjectName("tinyMuted")
        meta_row.addWidget(size_lbl)
        meta_row.addStretch(1)

        if self.video.can_resume:
            pos_lbl = QLabel(format_duration_ms(self.video.last_position_ms))
            pos_lbl.setObjectName("tinyMuted")
            meta_row.addWidget(pos_lbl)

        layout.addLayout(meta_row)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(6)

        if is_last_played or self.video.can_resume:
            label = (
                f"▶ Resume {format_duration_ms(self.video.last_position_ms)}"
                if self.video.can_resume
                else "▶ Play Again"
            )
            resume_btn = QPushButton(label)
            resume_btn.setObjectName("resumeBtn")
            resume_btn.setFixedHeight(24)
            resume_btn.clicked.connect(lambda: self._on_play_btn_clicked(self.video.can_resume))
            footer.addWidget(resume_btn)
        else:
            status_lbl = QLabel("Watched" if self.video.is_watched else "Ready to play")
            status_lbl.setObjectName("tinyMuted")
            footer.addWidget(status_lbl)

        footer.addStretch(1)
        layout.addLayout(footer)

    def _build_list(self, is_last_played: bool) -> None:
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(88)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 14, 8)
        layout.setSpacing(14)

        list_check = _SelectionCheckBadge(checked=self._selected)
        list_check.setVisible(self._selection_mode or self._selected)
        self._list_check = list_check
        layout.addWidget(list_check)

        thumb = ThumbnailCanvas(
            thumb_path=self.video.thumb_path,
            width=128,
            height=72,
            duration_text=format_duration_ms(self.video.duration_ms),
            progress_ratio=self.video.progress_ratio if self.video.last_position_ms > 0 else 0.0,
            dimmed=self.video.is_watched,
        )
        self._thumb = thumb
        layout.addWidget(thumb)

        info = QVBoxLayout()
        info.setContentsMargins(0, 2, 0, 2)
        info.setSpacing(4)

        formatted = format_media_filename(self.video.filename)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title = QLabel(formatted.display_title)
        title.setObjectName("cardTitleDim" if self.video.is_watched else "cardTitle")
        title.setToolTip(f"{self.video.filename}\n{self.video.path}")
        title_row.addWidget(title)

        if is_last_played:
            lp_badge = QLabel("LAST PLAYED")
            lp_badge.setObjectName("badgeBlue")
            title_row.addWidget(lp_badge)
        if self.video.is_watched:
            w_badge = QLabel("✓ WATCHED")
            w_badge.setObjectName("badgeWatched")
            title_row.addWidget(w_badge)
        elif self.video.is_new:
            n_badge = QLabel("NEW")
            n_badge.setObjectName("badgeNew")
            title_row.addWidget(n_badge)
        if self._in_queue:
            q_badge = QLabel("QUEUED")
            q_badge.setObjectName("badgeBlue")
            title_row.addWidget(q_badge)
        title_row.addStretch(1)
        info.addLayout(title_row)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(8)

        res_text = format_resolution_badge(self.video.width, self.video.height)
        if res_text:
            res_lbl = QLabel(f"{res_text} ({self.video.width}×{self.video.height})")
            res_lbl.setObjectName("badgeRes")
            meta_row.addWidget(res_lbl)

        for badge_text in filter_display_badges(formatted.badges, res_text, max_count=5):
            b_lbl = QLabel(badge_text)
            b_lbl.setObjectName("badgeMeta")
            meta_row.addWidget(b_lbl)

        size_lbl = QLabel(format_file_size(self.video.file_size))
        size_lbl.setObjectName("mutedLabel")
        meta_row.addWidget(size_lbl)

        if self.video.duration_ms > 0:
            dur_lbl = QLabel(f"•  {format_duration_ms(self.video.duration_ms)}")
            dur_lbl.setObjectName("mutedLabel")
            meta_row.addWidget(dur_lbl)
        meta_row.addStretch(1)
        info.addLayout(meta_row)

        # Inline progress bar in list view for resumable videos
        if self.video.last_position_ms > 0 and not self.video.is_watched:
            pb_row = QHBoxLayout()
            pb_row.setSpacing(8)
            pb = QProgressBar()
            pb.setObjectName("cardProgress")
            pb.setTextVisible(False)
            pb.setRange(0, 1000)
            pb.setValue(int(self.video.progress_ratio * 1000))
            pb.setMaximumWidth(260)
            pos_lbl = QLabel(
                f"{format_duration_ms(self.video.last_position_ms)} / {format_duration_ms(self.video.duration_ms)}"
            )
            pos_lbl.setObjectName("tinyMuted")
            pb_row.addWidget(pb)
            pb_row.addWidget(pos_lbl)
            pb_row.addStretch(1)
            info.addLayout(pb_row)

        layout.addLayout(info, 1)

        if self.video.can_resume:
            resume_btn = QPushButton(f"▶ Resume {format_duration_ms(self.video.last_position_ms)}")
            resume_btn.setObjectName("resumeBtn")
            resume_btn.setFixedHeight(28)
            resume_btn.clicked.connect(lambda: self._on_play_btn_clicked(True))
            layout.addWidget(resume_btn)
        elif is_last_played:
            play_btn = QPushButton("▶ Play Again")
            play_btn.setObjectName("resumeBtn")
            play_btn.setFixedHeight(28)
            play_btn.clicked.connect(lambda: self._on_play_btn_clicked(False))
            layout.addWidget(play_btn)

    def _on_play_btn_clicked(self, resume: bool) -> None:
        mods = QApplication.keyboardModifiers()
        if self._selection_mode or (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
            self.selection_clicked.emit(self.video, mods)
            return
        self.play_requested.emit(self.video, resume)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            mods = event.modifiers()
            if self._selection_mode or (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
                self.selection_clicked.emit(self.video, mods)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            mods = event.modifiers()
            if self._selection_mode or (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
                self.selection_clicked.emit(self.video, mods)
                event.accept()
                return
            self.play_requested.emit(self.video, self.video.can_resume)
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if self._selected:
            self.batch_context_menu_requested.emit(self.video, event.globalPos())
            return
        menu = QMenu(self)
        act_play = menu.addAction("▶ Play from Start")
        act_play.triggered.connect(lambda: self.play_requested.emit(self.video, False))

        if self.video.can_resume:
            act_resume = menu.addAction(
                f"▶ Resume at {format_duration_ms(self.video.last_position_ms)}"
            )
            act_resume.triggered.connect(lambda: self.play_requested.emit(self.video, True))

        menu.addSeparator()
        if self._in_queue:
            act_queue = menu.addAction("Remove from Watch Later")
            act_queue.triggered.connect(lambda: self.toggle_watch_later_requested.emit(self.video, False))
        else:
            act_queue = menu.addAction("Add to Watch Later")
            act_queue.triggered.connect(lambda: self.toggle_watch_later_requested.emit(self.video, True))

        menu.addSeparator()
        if self.video.is_watched:
            act_toggle_w = menu.addAction("Mark as Unwatched")
            act_toggle_w.triggered.connect(lambda: self.toggle_watched_requested.emit(self.video, False))
        else:
            act_toggle_w = menu.addAction("Mark as Watched")
            act_toggle_w.triggered.connect(lambda: self.toggle_watched_requested.emit(self.video, True))

        menu.addSeparator()
        act_rename = menu.addAction("Rename…")
        act_rename.triggered.connect(lambda: self.rename_requested.emit(self.video))

        act_del = menu.addAction("Delete to Recycle Bin…")
        act_del.triggered.connect(lambda: self.delete_requested.emit(self.video))

        menu.addSeparator()
        act_exp = menu.addAction("Open in File Explorer")
        act_exp.triggered.connect(lambda: self.explorer_requested.emit(self.video))

        menu.exec(event.globalPos())
