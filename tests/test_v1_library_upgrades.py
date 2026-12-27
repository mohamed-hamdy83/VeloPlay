"""VeloPlay v1.0 Library & Organization upgrade tests (unit + UI)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QContextMenuEvent, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QLabel


class _FakeMenu:
    """Headless QMenu replacement for deterministic context-menu unit tests."""

    last_actions: list[str] = []
    trigger_text: str | None = None

    def __init__(self, _parent=None) -> None:
        self._actions: list[_FakeAction] = []

    def addAction(self, text: str) -> _FakeAction:
        act = _FakeAction(text)
        self._actions.append(act)
        return act

    def addSeparator(self) -> None:
        pass

    def exec(self, _pos) -> None:
        _FakeMenu.last_actions = [a.text() for a in self._actions]
        if _FakeMenu.trigger_text is not None:
            target = next((a for a in self._actions if a.text() == _FakeMenu.trigger_text), None)
            if target is not None:
                target.trigger()


class _FakeAction:
    def __init__(self, text: str) -> None:
        self._text = text
        self._callbacks: list = []
        self.triggered = self

    def text(self) -> str:
        return self._text

    def connect(self, fn) -> None:
        self._callbacks.append(fn)

    def trigger(self) -> None:
        for fn in self._callbacks:
            fn()

from src.database.db import LibraryDatabase
from src.library.models import (
    CONTINUE_WATCHING_GROUP_BY_FOLDER_KEY,
    FolderRecord,
    VideoRecord,
    format_display_folder_name,
    format_folder_name,
    format_hours_watched,
)
from src.ui.dialogs import FolderDropDialog, LibraryStatsDialog, WatchLaterDialog
from src.ui.folder_detail_view import FolderDetailView
from src.ui.library_cards import ContinueWatchingCard, FolderCard, VideoCard
from src.ui.library_view import LibraryView
from src.ui.main_window import MainWindow
from src.ui.subtitle_dialogs import SettingsDialog


def _make_drop_mime(paths: list[Path]) -> QMimeData:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    return mime


def _send_drag_enter(widget, paths: list[Path]) -> QDragEnterEvent:
    mime = _make_drop_mime(paths)
    ev = QDragEnterEvent(
        QPoint(20, 20),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.dragEnterEvent(ev)
    return ev


def _send_drop(widget, paths: list[Path]) -> QDropEvent:
    mime = _make_drop_mime(paths)
    ev = QDropEvent(
        QPointF(20, 20),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QEvent.Type.Drop,
    )
    widget.dropEvent(ev)
    return ev


# ---------------------------------------------------------------------------
# 1. Idempotent In-Place SQLite Migration (zero data loss)
# ---------------------------------------------------------------------------
def test_db_migration_preserves_older_schema_data_idempotently(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_library.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE root_folders (
            id INTEGER PRIMARY KEY,
            path TEXT UNIQUE,
            added_at INTEGER
        );
        CREATE TABLE folders (
            id INTEGER PRIMARY KEY,
            path TEXT UNIQUE,
            name TEXT,
            is_hidden INTEGER DEFAULT 0,
            last_played_video_id INTEGER,
            last_played_at INTEGER
        );
        CREATE TABLE videos (
            id INTEGER PRIMARY KEY,
            folder_id INTEGER,
            path TEXT UNIQUE,
            filename TEXT,
            duration_ms INTEGER,
            file_size INTEGER,
            width INTEGER,
            height INTEGER,
            added_at INTEGER,
            last_position_ms INTEGER DEFAULT 0,
            is_watched INTEGER DEFAULT 0,
            last_played_at INTEGER
        );
        CREATE TABLE settings (
            key PRIMARY KEY,
            value TEXT
        );

        INSERT INTO root_folders (id, path, added_at) VALUES (1, 'C:\\Media', 1000);
        INSERT INTO folders (id, path, name, is_hidden, last_played_video_id, last_played_at)
            VALUES (10, 'C:\\Media\\Peaky.Blinders.S06.1080p.BluRay.x265', 'Peaky.Blinders.S06.1080p.BluRay.x265', 0, 100, 1700000000);
        INSERT INTO videos (id, folder_id, path, filename, duration_ms, file_size, width, height, added_at, last_position_ms, is_watched, last_played_at)
            VALUES (100, 10, 'C:\\Media\\Peaky.Blinders.S06.1080p.BluRay.x265\\ep01.mkv', 'ep01.mkv', 3600000, 5000000, 1920, 1080, 1001, 1200000, 0, 1700000000);
        INSERT INTO videos (id, folder_id, path, filename, duration_ms, file_size, width, height, added_at, last_position_ms, is_watched, last_played_at)
            VALUES (101, 10, 'C:\\Media\\Peaky.Blinders.S06.1080p.BluRay.x265\\ep02.mkv', 'ep02.mkv', 3600000, 5000000, 1920, 1080, 1002, 3600000, 1, 1699990000);
        INSERT INTO settings (key, value) VALUES ('volume', '135');
        """
    )
    conn.commit()
    conn.close()

    # First open migrates in place
    db = LibraryDatabase(db_path=db_path)
    try:
        assert db.get_setting("volume") == "135"
        assert len(db.get_root_folders()) == 1
        folders = db.get_folders()
        assert len(folders) == 1
        assert folders[0].id == 10
        assert folders[0].is_pinned is False
        assert folders[0].last_played_video_id == 100
        assert folders[0].video_count == 2
        assert folders[0].watched_count == 1
        v100 = db.get_video_by_id(100)
        assert v100 is not None and v100.last_position_ms == 1200000 and v100.audio_delay_ms == 0
        v101 = db.get_video_by_id(101)
        assert v101 is not None and v101.is_watched is True
        assert db.add_to_watch_later(100) is True
        assert db.add_to_watch_later(100) is False  # UNIQUE constraint / idempotent
        db.set_folder_pinned(10, True)
    finally:
        db.close()

    # Second open is idempotent and keeps migrated state intact
    db2 = LibraryDatabase(db_path=db_path)
    try:
        f = db2.get_folder_by_id(10)
        assert f is not None and f.is_pinned is True
        assert [v.id for v in db2.get_watch_later_queue()] == [100]
        assert db2.get_setting("volume") == "135"
    finally:
        db2.close()


# ---------------------------------------------------------------------------
# 2. Clean Folder-Name Formatting (unit + UI + non-destructive tooltips)
# ---------------------------------------------------------------------------
def test_folder_name_formatter_and_card_tooltips(qtbot, tmp_path: Path) -> None:
    raw = "Peaky.Blinders.S06.1080p.ITA-ENG.BluRay.x265-V3SP4EV3R"
    f = format_folder_name(raw)
    assert f.display_title == "Peaky Blinders · Season 6"
    assert f.base_title == "Peaky Blinders"
    assert f.season_label == "Season 6"
    assert f.season_number == 6
    assert f.badges == ("1080p", "BluRay", "x265")
    assert f.raw_name == raw

    f2 = format_folder_name("Breaking.Bad.Season.01.720p.WEB-DL.x264-GROUP")
    assert f2.display_title == "Breaking Bad · Season 1"
    assert f2.badges == ("720p", "WEB-DL", "x264")

    f3 = format_folder_name("The.Wire.S01-S05.1080p.BluRay.x265")
    assert f3.display_title == "The Wire · Seasons 1–5"
    assert f3.badges == ("1080p", "BluRay", "x265")

    f4 = format_folder_name("The.Mentalist.2008.S06.1080p.WEB-DL.DDP5.1.H.264-NTb")
    assert f4.display_title == "The Mentalist · Season 6"
    assert "2008" in f4.badges and "1080p" in f4.badges and "WEB-DL" in f4.badges and "H.264" in f4.badges

    f5 = format_folder_name("2001.A.Space.Odyssey.1968.2160p.UHD.BluRay.HDR10+")
    assert f5.display_title == "2001 A Space Odyssey"
    assert "1968" in f5.badges and "4K" in f5.badges and "BluRay" in f5.badges and "HDR10+" in f5.badges

    f6 = format_folder_name("[SubGroup] Dark.S01.1080p.HEVC.[ABCDEF12]")
    assert f6.display_title == "Dark · Season 1"
    assert f6.badges == ("1080p", "HEVC")

    assert format_display_folder_name("Season 2") == "Season 2"
    assert format_display_folder_name("S06") == "Season 6"
    assert format_display_folder_name("My Videos") == "My Videos"
    assert format_display_folder_name("show_season") == "show season"
    assert format_display_folder_name("Severance.S01E01.1080p.WEB-DL") == "Severance · S01E01"
    assert format_display_folder_name("Show.S05.1080p.DDP5.1.BluRay.x265") == "Show · Season 5"
    assert format_folder_name("Show.S05.1080p.DDP5.1.BluRay.x265").badges == ("1080p", "BluRay", "x265", "DDP5.1")
    assert format_display_folder_name("") == ""
    assert format_display_folder_name(rf"C:\Shows\{raw}") == "Peaky Blinders · Season 6"

    # FolderCard UI (list & grid) displays clean title + pills, preserves raw name/path in tooltip
    raw_path = rf"C:\Shows\{raw}"
    rec = FolderRecord(id=1, path=raw_path, name=raw, video_count=6, watched_count=2, is_pinned=True)
    card_list = FolderCard(rec, is_list_mode=True)
    qtbot.addWidget(card_list)
    assert card_list.folder.name == raw and card_list.folder.path == raw_path
    labels = [lbl.text() for lbl in card_list.findChildren(QLabel)]
    assert "Peaky Blinders · Season 6" in labels
    assert "1080p" in labels and "BluRay" in labels and "x265" in labels
    assert "PINNED" in labels
    assert any(raw in lbl.toolTip() and raw_path in lbl.toolTip() for lbl in card_list.findChildren(QLabel))

    card_grid = FolderCard(rec, is_list_mode=False)
    qtbot.addWidget(card_grid)
    grid_labels = [lbl.text() for lbl in card_grid.findChildren(QLabel)]
    assert "1080p" in grid_labels and "BluRay" in grid_labels and "x265" in grid_labels
    assert card_grid.findChildren(QLabel)
    assert any(raw in lbl.toolTip() and raw_path in lbl.toolTip() for lbl in card_grid.findChildren(QLabel))

    # Search matches formatted display title as well as raw folder name
    db = LibraryDatabase(db_path=tmp_path / "fmt_search.db")
    try:
        folder_dir = tmp_path / raw
        folder_dir.mkdir()
        ep = folder_dir / "ep01.mkv"
        ep.write_bytes(b"video")
        db.add_root_folder(str(tmp_path))
        db.register_external_video(str(ep))
        assert len(db.get_folders(search="Peaky Blinders")) == 1
        assert len(db.get_folders(search="Season 6")) == 1
        # FolderDetailView header shows cleaned title + pills + raw tooltip
        fd = FolderDetailView(db)
        qtbot.addWidget(fd)
        fd.open_folder(db.get_folders()[0].id)
        assert fd.folder_title.text() == "Peaky Blinders · Season 6"
        assert raw in fd.folder_title.toolTip() and str(folder_dir.resolve()) in fd.folder_title.toolTip()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. One-Card-Per-Folder 'Continue Watching' + Settings Toggle
# ---------------------------------------------------------------------------
def test_continue_watching_group_by_folder_and_settings_toggle(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "cw.db")
    try:
        root = tmp_path / "media"
        f_a = root / "Series.A.S01.1080p"
        f_b = root / "Series.B.S01.720p"
        f_a.mkdir(parents=True)
        f_b.mkdir(parents=True)
        a1 = f_a / "a_ep01.mkv"
        a2 = f_a / "a_ep02.mkv"
        a3 = f_a / "a_ep03.mkv"
        b1 = f_b / "b_ep01.mkv"
        for p in (a1, a2, a3, b1):
            p.write_bytes(b"v")

        db.add_root_folder(str(root))
        va1 = db.register_external_video(str(a1))
        va2 = db.register_external_video(str(a2))
        va3 = db.register_external_video(str(a3))
        vb1 = db.register_external_video(str(b1))
        assert va1 and va2 and va3 and vb1

        for v in (va1, va2, va3, vb1):
            db.on_metadata_ready(v.path, 10000, 1280, 720, 100)

        # Explicitly assign distinct timestamps so ordering is deterministic
        with db._conn:
            db._conn.execute("UPDATE videos SET last_position_ms=2000, is_watched=0, last_played_at=100 WHERE id=?", (va1.id,))
            db._conn.execute("UPDATE videos SET last_position_ms=3000, is_watched=0, last_played_at=300 WHERE id=?", (va2.id,))
            db._conn.execute("UPDATE videos SET last_position_ms=9500, is_watched=1, last_played_at=500 WHERE id=?", (va3.id,))
            db._conn.execute("UPDATE videos SET last_position_ms=4000, is_watched=0, last_played_at=200 WHERE id=?", (vb1.id,))

        # Default setting is True (grouped by folder): only va2 (Series A latest in-progress) and vb1 (Series B)
        grouped = db.get_continue_watching()
        assert [v.id for v in grouped] == [va2.id, vb1.id]

        # Ungrouped returns all three in-progress episodes
        ungrouped = db.get_continue_watching(group_by_folder=False)
        assert [v.id for v in ungrouped] == [va2.id, vb1.id, va1.id]

        # UI check in LibraryView + SettingsDialog toggle
        lib = LibraryView(db)
        qtbot.addWidget(lib)
        lib.refresh()
        assert len(lib.cw_host.findChildren(ContinueWatchingCard)) == 2
        assert lib._queue_count == 0
        assert lib.more_btn.has_badge_dot is False
        menu = lib._build_more_menu()
        labels = [a.text() for a in menu.actions() if a.text()]
        assert any("Watch Later Queue" in lbl for lbl in labels)
        assert any("Watch Stats" in lbl for lbl in labels)

        dlg = SettingsDialog(db=db)
        qtbot.addWidget(dlg)
        assert dlg.cw_group_by_folder_cb.isChecked() is True
        dlg.cw_group_by_folder_cb.setChecked(False)
        dlg._save_and_accept()
        assert db.get_setting(CONTINUE_WATCHING_GROUP_BY_FOLDER_KEY) == "0"

        lib.refresh()
        assert len(lib.cw_host.findChildren(ContinueWatchingCard)) == 3
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Pin / Favorite Folders (sorting + badge + context menu)
# ---------------------------------------------------------------------------
def test_folder_pinning_always_sorts_first_and_context_menu(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "pin.db")
    try:
        root = tmp_path / "lib"
        names = ["Alpha", "Beta", "Zeta"]
        folder_ids: dict[str, int] = {}
        for idx, name in enumerate(names):
            d = root / name
            d.mkdir(parents=True)
            vpath = d / f"ep_{idx}.mkv"
            vpath.write_bytes(b"x" * (100 * (idx + 1)))
            db.add_root_folder(str(root))
            rec = db.register_external_video(str(vpath))
            assert rec is not None
            db.on_metadata_ready(rec.path, 1000 * (idx + 1), 1280, 720, 100 * (idx + 1))
            folder_ids[name] = rec.folder_id

        # Pin Zeta; it must sort to the top under EVERY sort field and direction
        db.set_folder_pinned(folder_ids["Zeta"], True)
        for field in ("name", "date_added", "duration", "size", "last_played"):
            for desc in (False, True):
                ordered = db.get_folders(sort_field=field, sort_desc=desc)
                assert ordered[0].name == "Zeta", f"Failed for {field}, desc={desc}: {[f.name for f in ordered]}"

        # Context menu toggles Pin / Unpin Folder
        zeta_rec = db.get_folder_by_id(folder_ids["Zeta"])
        alpha_rec = db.get_folder_by_id(folder_ids["Alpha"])
        assert zeta_rec and alpha_rec

        unpinned_card = FolderCard(alpha_rec, is_list_mode=False)
        qtbot.addWidget(unpinned_card)
        emitted_pins: list[int] = []
        unpinned_card.toggle_pinned_requested.connect(lambda f: emitted_pins.append(f.id))

        _FakeMenu.last_actions = []
        _FakeMenu.trigger_text = "Pin Folder"
        with patch("src.ui.library_cards.QMenu", _FakeMenu):
            unpinned_card.contextMenuEvent(
                QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(5, 5))
            )
        assert "Pin Folder" in _FakeMenu.last_actions
        assert emitted_pins == [alpha_rec.id]

        pinned_card = FolderCard(zeta_rec, is_list_mode=False)
        qtbot.addWidget(pinned_card)
        assert pinned_card.property("pinned") == "true"

        _FakeMenu.last_actions = []
        _FakeMenu.trigger_text = None
        with patch("src.ui.library_cards.QMenu", _FakeMenu):
            pinned_card.contextMenuEvent(
                QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(5, 5))
            )
        assert "Unpin Folder" in _FakeMenu.last_actions

        # Unpin restores normal alphabetical order
        db.set_folder_pinned(folder_ids["Zeta"], False)
        assert [f.name for f in db.get_folders(sort_field="name", sort_desc=False)] == ["Alpha", "Beta", "Zeta"]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5. Cross-Folder 'Watch Later' Queue CRUD, Dialog, Context Menu, and Auto-Next
# ---------------------------------------------------------------------------
def test_watch_later_queue_crud_dialog_and_video_card_menu(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "queue.db")
    try:
        f1 = tmp_path / "Show.One.S01.1080p"
        f2 = tmp_path / "Show.Two.S02.720p"
        f1.mkdir()
        f2.mkdir()
        p1 = f1 / "s01e01.mkv"
        p2 = f2 / "s02e01.mkv"
        p3 = f1 / "s01e02.mkv"
        for p in (p1, p2, p3):
            p.write_bytes(b"vid")
        v1 = db.register_external_video(str(p1))
        v2 = db.register_external_video(str(p2))
        v3 = db.register_external_video(str(p3))
        assert v1 and v2 and v3

        signals: list[int] = []
        db.queue_changed.connect(lambda: signals.append(1))

        assert db.add_to_watch_later(v1.id) is True
        assert db.add_to_watch_later(v1.id) is False  # duplicate rejected
        assert db.add_to_watch_later(v2.id) is True
        assert db.add_to_watch_later(v3.id) is True
        assert [v.id for v in db.get_watch_later_queue()] == [v1.id, v2.id, v3.id]
        assert db.get_watch_later_count() == 3

        # Reorder up/down
        assert db.move_watch_later_up(v3.id) is True
        assert [v.id for v in db.get_watch_later_queue()] == [v1.id, v3.id, v2.id]
        assert db.move_watch_later_down(v1.id) is True
        assert [v.id for v in db.get_watch_later_queue()] == [v3.id, v1.id, v2.id]

        # WatchLaterDialog UI: reorder, play, remove, clear
        played: list[int] = []
        dlg = WatchLaterDialog(db=db, on_play_video=lambda v: played.append(v.id))
        qtbot.addWidget(dlg)
        assert dlg.list_widget.count() == 3
        assert "Show One · Season 1" in dlg.list_widget.item(0).text()
        assert "Show Two · Season 2" in dlg.list_widget.item(2).text()

        dlg.list_widget.setCurrentRow(2)  # v2
        dlg.up_btn.click()
        assert [v.id for v in db.get_watch_later_queue()] == [v3.id, v2.id, v1.id]
        assert dlg.list_widget.currentRow() == 1  # selection tracked moved item

        dlg.play_btn.click()
        assert played == [v2.id]

        dlg.remove_btn.click()
        assert [v.id for v in db.get_watch_later_queue()] == [v3.id, v1.id]

        dlg.clear_btn.click()
        assert db.get_watch_later_queue() == []
        assert dlg.empty_lbl.isHidden() is False

        # VideoCard right-click context menu Add / Remove from Watch Later
        vc_not_queued = VideoCard(v1, is_list_mode=True, in_queue=False)
        qtbot.addWidget(vc_not_queued)
        toggled: list[tuple[int, bool]] = []
        vc_not_queued.toggle_watch_later_requested.connect(lambda v, add: toggled.append((v.id, add)))

        _FakeMenu.last_actions = []
        _FakeMenu.trigger_text = "Add to Watch Later"
        with patch("src.ui.library_cards.QMenu", _FakeMenu):
            vc_not_queued.contextMenuEvent(
                QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(5, 5))
            )
        assert toggled == [(v1.id, True)]

        vc_queued = VideoCard(v1, is_list_mode=True, in_queue=True)
        qtbot.addWidget(vc_queued)
        vc_queued.toggle_watch_later_requested.connect(lambda v, add: toggled.append((v.id, add)))
        assert any(lbl.text() == "QUEUED" for lbl in vc_queued.findChildren(QLabel))

        _FakeMenu.last_actions = []
        _FakeMenu.trigger_text = "Remove from Watch Later"
        with patch("src.ui.library_cards.QMenu", _FakeMenu):
            vc_queued.contextMenuEvent(
                QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(5, 5))
            )
        assert (v1.id, False) in toggled

        # Deleting a queued video cascades cleanly and emits queue_changed
        db.add_to_watch_later(v1.id)
        db.add_to_watch_later(v2.id)
        before_sig = len(signals)
        db.delete_video_record(v1.id)
        assert [v.id for v in db.get_watch_later_queue()] == [v2.id]
        assert len(signals) > before_sig
    finally:
        db.close()


def test_mainwindow_queue_autonext_dnd_and_headers(qtbot, tmp_path: Path) -> None:
    """Tests cross-folder queue Auto-Next, DnD video/folder/subtitle routing, and header fit at 940px."""
    db_path = tmp_path / "mw_v1.db"
    thumbs_dir = tmp_path / "thumbs"
    win = MainWindow(db_path=db_path, thumbs_dir=thumbs_dir)
    win.resize(940, 560)
    win.show()
    qtbot.wait(200)

    try:
        # Library header fits cleanly at 940px minimum width with Queue & Stats buttons
        assert win.library_view.more_btn.isVisible()
        assert win.library_view.add_btn.isVisible()
        header = win.library_view.more_btn.parentWidget()
        assert header is not None
        assert header.layout().minimumSize().width() <= 940, (
            f"Library header min width {header.layout().minimumSize().width()} exceeds 940px"
        )
        # Player top bar still fits within 912px
        assert win.player_view._top_bar.sizeHint().width() <= 912

        # Create two folders for cross-folder queue Auto-Next & DnD tests
        f1 = tmp_path / "FolderOne"
        f2 = tmp_path / "FolderTwo"
        dropped_dir = tmp_path / "DroppedShow"
        for d in (f1, f2, dropped_dir):
            d.mkdir()
        a1 = f1 / "a1.mkv"
        b1 = f2 / "b1.mkv"
        b2 = f2 / "b2.mkv"
        d1 = dropped_dir / "d1.mp4"
        sub = f1 / "custom.srt"
        txt = tmp_path / "notes.txt"
        for p in (a1, b1, b2, d1):
            p.write_bytes(b"video-data")
        sub.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
        txt.write_text("nope", encoding="utf-8")

        win.db.add_root_folder(str(f1))
        win.db.add_root_folder(str(f2))
        va1 = win.db.register_external_video(str(a1))
        vb1 = win.db.register_external_video(str(b1))
        vb2 = win.db.register_external_video(str(b2))
        assert va1 and vb1 and vb2

        # Stub play_file/load_external_subtitle so we test MainWindow routing deterministically
        played_calls: list[tuple[str, float | None]] = []

        def fake_play_file(path: str, start_seconds: float | None = None) -> None:
            resolved = str(Path(path).resolve())
            played_calls.append((resolved, start_seconds))
            win.player_view.controller._current_path = resolved
            db_v = win.db.get_video_by_path(resolved)
            if db_v is not None:
                win._playlist = win.db.get_videos_in_folder(db_v.folder_id, sort_field="name", sort_desc=False)
                win._playlist_index = next((i for i, v in enumerate(win._playlist) if v.id == db_v.id), -1)
                win.db.mark_video_played(resolved)

        # Cross-folder Auto-Next: Queue [a1, b1], finish a1 -> b1, finish b1 -> queue empty -> folder auto-next b2!
        win.db.add_to_watch_later(va1.id)
        win.db.add_to_watch_later(vb1.id)
        assert win.library_view._queue_count == 2
        assert win.library_view.more_btn.has_badge_dot is True
        assert win.player_view._queue_count == 2
        assert win.player_view._top_more_btn.has_badge_dot is True

        with patch.object(win, "play_file", side_effect=fake_play_file):
            # Manual next on queued a1 jumps to b1 WITHOUT removing a1 from queue
            win.play_file(str(a1))
            played_calls.clear()
            win.play_next_in_playlist()
            assert len(played_calls) == 1 and Path(played_calls[0][0]) == b1.resolve()
            assert [v.id for v in win.db.get_watch_later_queue()] == [va1.id, vb1.id]

            # Finishing queued a1 removes a1 and advances to b1
            win.play_file(str(a1))
            played_calls.clear()
            win._on_video_finished()
            assert len(played_calls) == 1 and Path(played_calls[0][0]) == b1.resolve()
            assert [v.id for v in win.db.get_watch_later_queue()] == [vb1.id]

            # Finishing queued b1 removes b1 (queue finished) and falls through to FolderTwo's next episode b2!
            played_calls.clear()
            win._on_video_finished()
            assert len(played_calls) == 1 and Path(played_calls[0][0]) == b2.resolve()
            assert win.db.get_watch_later_queue() == []
            assert win.library_view._queue_count == 0
            assert win.library_view.more_btn.has_badge_dot is False

            # Non-queued video finishing does NOT affect queue entries
            win.db.add_to_watch_later(va1.id)
            win.play_file(str(b1))
            played_calls.clear()
            win._on_video_finished()
            assert len(played_calls) == 1 and Path(played_calls[0][0]) == b2.resolve()
            assert [v.id for v in win.db.get_watch_later_queue()] == [va1.id]
            win.db.clear_watch_later()

        # Drag-and-drop acceptance checks
        assert _send_drag_enter(win, [d1]).isAccepted() is True
        assert _send_drag_enter(win, [dropped_dir]).isAccepted() is True
        assert _send_drag_enter(win, [sub]).isAccepted() is True
        assert _send_drag_enter(win, [txt]).isAccepted() is False

        # Drop video file -> registered in SQLite (folder + timestamp logged) and played immediately
        with patch.object(win, "play_file", side_effect=fake_play_file):
            ev_v = _send_drop(win, [d1])
            assert ev_v.isAccepted() is True
            d1_rec = win.db.get_video_by_path(str(d1))
            assert d1_rec is not None and d1_rec.last_played_at is not None
            d_folder = win.db.get_folder_by_path(str(dropped_dir))
            assert d_folder is not None and d_folder.last_played_video_id == d1_rec.id
            qtbot.waitUntil(lambda: not win.scanner.is_busy, timeout=5000)

        # Drop subtitle file onto active player preserves subtitle drag-and-drop
        with patch.object(win.player_view, "load_external_subtitle", return_value=True) as m_sub:
            ev_s = _send_drop(win, [sub])
            assert ev_s.isAccepted() is True
            assert m_sub.call_count == 1
            assert Path(m_sub.call_args.args[0]).resolve() == sub.resolve()
            assert m_sub.call_args.kwargs == {"select": True}

        # Drop folder -> Cancel does nothing
        extra_dir = tmp_path / "ExtraDroppedFolder"
        extra_dir.mkdir()
        extra_v = extra_dir / "ep1.mkv"
        extra_v.write_bytes(b"vid")
        with patch.object(win, "_prompt_dropped_folder_action", return_value=""):
            ev_cancel = _send_drop(win, [extra_dir])
            assert ev_cancel.isAccepted() is True
            assert win.db.get_folder_by_path(str(extra_dir)) is None

        # Drop folder -> Open directly navigates to FolderDetailView WITHOUT adding root folder
        roots_before = [r.path for r in win.db.get_root_folders()]
        with patch.object(win, "_prompt_dropped_folder_action", return_value=FolderDropDialog.ACTION_OPEN):
            ev_open = _send_drop(win, [extra_dir])
            assert ev_open.isAccepted() is True
            assert win.stack.currentIndex() == win.PAGE_FOLDER
            assert [r.path for r in win.db.get_root_folders()] == roots_before
            opened_folder = win.db.get_folder_by_path(str(extra_dir))
            assert opened_folder is not None and win.folder_view.folder_id == opened_folder.id

        # Drop folder -> Add as Library Root registers it in root_folders and switches to Library
        root_drop = tmp_path / "RootDropDir"
        root_drop.mkdir()
        (root_drop / "movie.mkv").write_bytes(b"vid")
        with patch.object(win, "_prompt_dropped_folder_action", return_value=FolderDropDialog.ACTION_ADD_ROOT):
            ev_root = _send_drop(win, [root_drop])
            assert ev_root.isAccepted() is True
            assert any(Path(r.path).resolve() == root_drop.resolve() for r in win.db.get_root_folders())
            qtbot.waitUntil(lambda: not win.scanner.is_busy, timeout=5000)

        # FolderDropDialog button choice check
        fd_dlg = FolderDropDialog(str(extra_dir))
        qtbot.addWidget(fd_dlg)
        fd_dlg.open_btn.click()
        assert fd_dlg.choice == FolderDropDialog.ACTION_OPEN
        fd_dlg.add_root_btn.click()
        assert fd_dlg.choice == FolderDropDialog.ACTION_ADD_ROOT
    finally:
        win.close()
        qtbot.wait(100)


# ---------------------------------------------------------------------------
# 6. Library Watch Stats Query & Modal
# ---------------------------------------------------------------------------
def test_library_stats_query_and_modal(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "stats.db")
    try:
        # Empty DB
        empty = db.get_library_stats()
        assert empty.total_watched_ms == 0
        assert empty.completed_videos == 0 and empty.total_videos == 0
        assert empty.active_folders == 0 and empty.total_folders == 0
        assert empty.top_folders == []
        assert format_hours_watched(0) == "0.0 hrs"

        # Populated DB: 2 visible series + 1 unplayed series + 1 hidden series
        f_top = tmp_path / "Peaky.Blinders.S06.1080p.BluRay.x265"
        f_mid = tmp_path / "Dark.S01.720p.WEB-DL"
        f_new = tmp_path / "Unplayed.Show.S01"
        f_hid = tmp_path / "Hidden.Show"
        for d in (f_top, f_mid, f_new, f_hid):
            d.mkdir()

        def add_vid(folder: Path, name: str, dur_ms: int, pos_ms: int, watched: bool) -> VideoRecord:
            p = folder / name
            p.write_bytes(b"v")
            rec = db.register_external_video(str(p))
            assert rec is not None
            db.on_metadata_ready(rec.path, dur_ms, 1920, 1080, 100)
            with db._conn:
                db._conn.execute(
                    "UPDATE videos SET last_position_ms=?, is_watched=?, last_played_at=? WHERE id=?",
                    (pos_ms, 1 if watched else 0, 1000 if (pos_ms > 0 or watched) else None, rec.id),
                )
            return rec

        # f_top: 2h watched (1h completed + 1h in-progress clamped from >1h)
        add_vid(f_top, "ep1.mkv", 3_600_000, 3_600_000, True)
        add_vid(f_top, "ep2.mkv", 3_600_000, 5_000_000, False)  # clamped to 3_600_000
        # f_mid: 0.5h watched (in progress)
        add_vid(f_mid, "ep1.mkv", 3_600_000, 1_800_000, False)
        # f_new: 0h watched
        add_vid(f_new, "ep1.mkv", 3_600_000, 0, False)
        # f_hid: hidden folder with 5h watched (excluded by default)
        hv = add_vid(f_hid, "ep1.mkv", 18_000_000, 18_000_000, True)
        db.set_folder_hidden(hv.folder_id, True)

        stats = db.get_library_stats(top_limit=5, include_hidden=False)
        assert stats.total_watched_ms == 9_000_000  # 2.5 hrs
        assert stats.completed_videos == 1
        assert stats.in_progress_videos == 2
        assert stats.total_videos == 4
        assert stats.active_folders == 2
        assert stats.total_folders == 3
        assert [f.folder_name for f in stats.top_folders] == [f_top.name, f_mid.name]
        assert stats.top_folders[0].watched_ms == 7_200_000
        assert stats.top_folders[1].watched_ms == 1_800_000

        # Including hidden includes f_hid at the top
        stats_all = db.get_library_stats(top_limit=5, include_hidden=True)
        assert stats_all.total_watched_ms == 27_000_000
        assert stats_all.top_folders[0].folder_name == f_hid.name

        # LibraryStatsDialog UI
        dlg = LibraryStatsDialog(db=db, include_hidden=False)
        qtbot.addWidget(dlg)
        assert dlg.hours_val_lbl.text() == "2.5 hrs"
        assert dlg.videos_val_lbl.text() == "1 / 4"
        assert dlg.folders_val_lbl.text() == "2"
        all_labels = [lbl.text() for lbl in dlg.findChildren(QLabel)]
        assert "Peaky Blinders · Season 6" in all_labels
        assert "Dark · Season 1" in all_labels
        assert "Unplayed Show · Season 1" not in all_labels
        assert any(f_top.name in lbl.toolTip() for lbl in dlg.findChildren(QLabel))
    finally:
        db.close()
