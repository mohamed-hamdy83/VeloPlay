"""Tests for decluttered LibraryView, FolderDetailView, and PlayerView toolbars."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication, QLabel

from src.database.db import LibraryDatabase
from src.library.models import VideoRecord
from src.player.controls import SeekSlider
from src.ui.folder_detail_view import FolderDetailView
from src.ui.library_view import LibraryView
from src.ui.main_window import MainWindow


def _seed_show(db: LibraryDatabase, tmp_path: Path) -> tuple[int, list[VideoRecord]]:
    show_dir = tmp_path / "The.Mentalist.S06.1080p.WEB-DL.x264-NTb"
    show_dir.mkdir(parents=True, exist_ok=True)
    db.add_root_folder(str(tmp_path))
    items = []
    for i in range(1, 5):
        ep = show_dir / f"The.Mentalist.S06E0{i}.1080p.WEB-DL.x264.mkv"
        ep.write_bytes(b"\x00" * 1024)
        items.append(
            {
                "path": str(ep),
                "folder_path": str(show_dir),
                "folder_name": show_dir.name,
                "filename": ep.name,
                "file_size": 1024,
            }
        )
    db.apply_scan_results(str(tmp_path), items)
    folder = db.get_folder_by_path(str(show_dir))
    assert folder is not None
    videos = db.get_videos_in_folder(folder.id)
    for v in videos:
        db.on_metadata_ready(v.path, 2_500_000, 1920, 1080, 1024)
    return folder.id, db.get_videos_in_folder(folder.id)


def test_library_view_decluttered_header_and_more_menu(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "lv.db")
    try:
        fid, videos = _seed_show(db, tmp_path)
        db.set_folder_hidden(fid, True)
        db.add_to_watch_later(videos[0].id)

        lv = LibraryView(db)
        qtbot.addWidget(lv)
        lv.refresh()
        for width, height in ((1280, 720), (1600, 900)):
            lv.resize(width, height)
            lv.show()
            QApplication.processEvents()
            qtbot.wait(20)
            # Search bar stays spacious & un-cramped
            assert lv.search_input.width() >= 300
            # Sort / direction / Grid-List toggle live cleanly on Folders header row
            assert lv.sort_combo.parentWidget() is lv.folders_section
            assert lv.sort_dir_btn.parentWidget() is lv.folders_section
            assert lv.view_toggle_btn.parentWidget() is lv.folders_section

        # Accent badge dot shows on ⋮ when Watch Later queue has items
        assert lv.more_btn.has_badge_dot is True
        db.remove_from_watch_later(videos[0].id)
        lv.refresh()
        assert lv.more_btn.has_badge_dot is False

        # Every ⋮ menu item triggers the exact original signal/handler
        events: list[str] = []
        lv.queue_requested.connect(lambda: events.append("queue"))
        lv.stats_requested.connect(lambda: events.append("stats"))
        lv.manage_roots_requested.connect(lambda: events.append("manage"))
        lv.rescan_requested.connect(lambda: events.append("rescan"))
        lv.open_file_requested.connect(lambda: events.append("open"))
        lv.settings_requested.connect(lambda: events.append("settings"))

        menu = lv._build_more_menu()
        labels = [a.text() for a in menu.actions() if a.text()]
        assert "Watch Later Queue" in labels
        assert "Select Mode" in labels
        assert "Watch Stats" in labels
        assert "Hidden Folders (1)" in labels
        assert "Manage Root Folders" in labels
        assert "Rescan Library" in labels
        assert "Open File…" in labels
        assert "Settings" in labels

        by_text = {a.text(): a for a in menu.actions() if a.text()}
        by_text["Watch Later Queue"].trigger()
        by_text["Select Mode"].trigger()
        by_text["Watch Stats"].trigger()
        by_text["Hidden Folders (1)"].trigger()
        by_text["Manage Root Folders"].trigger()
        by_text["Rescan Library"].trigger()
        by_text["Open File…"].trigger()
        by_text["Settings"].trigger()

        assert events == ["queue", "stats", "manage", "rescan", "open", "settings"]
        assert lv.is_selection_mode is True
        assert lv._show_hidden is True

        # Single Grid/List toggle switches cleanly
        assert "Grid" in lv.view_toggle_btn.text()
        lv.view_toggle_btn.click()
        assert "List" in lv.view_toggle_btn.text()
        lv.close()
    finally:
        db.close()


def test_seekslider_intro_range_highlight(qtbot, tmp_path: Path) -> None:
    slider = SeekSlider(thumbs_dir=tmp_path)
    qtbot.addWidget(slider)
    slider.resize(400, 20)
    slider.set_duration(200.0)
    assert slider.compute_intro_rect() is None

    slider.set_intro_window(20_000, 100_000)
    rect = slider.compute_intro_rect()
    assert rect is not None
    assert rect.width() > 100.0
    assert abs(rect.left() - slider._time_to_x(20.0)) < 1.0
    assert abs(rect.right() - slider._time_to_x(100.0)) < 1.0

    slider.show()
    slider.repaint()
    slider.set_intro_window(100_000, 50_000)
    assert slider.compute_intro_rect() is None
    slider.close()


def test_folder_detail_two_row_header_no_intro_detector_ui(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "fdv.db")
    try:
        fid, _videos = _seed_show(db, tmp_path)
        view = FolderDetailView(db)
        qtbot.addWidget(view)
        view.open_folder(fid)

        for width, height in ((1280, 720), (1600, 900)):
            view.resize(width, height)
            view.show()
            QApplication.processEvents()
            qtbot.wait(30)
            assert "The Mentalist" in view.folder_title.text()
            assert view.folder_title.width() >= 250
            for lbl in view.folder_badges_host.findChildren(QLabel):
                assert lbl.width() >= lbl.sizeHint().width() - 2

        menu = view._build_more_menu()
        labels = [a.text() for a in menu.actions() if a.text()]
        assert "Detect Intros" not in labels
        assert "View Intro Report…" not in labels
        assert "Select Mode" in labels
        assert any("Skip Intro Fallback Duration" in t for t in labels)
        assert "Open in Explorer" in labels
        assert "Pin Folder" in labels

        by_text = {a.text(): a for a in menu.actions() if a.text()}
        by_text["Select Mode"].trigger()
        assert view.is_selection_mode is True
        by_text["Pin Folder"].trigger()
        assert db.get_folder_by_id(fid).is_pinned is True
        assert "Grid" in view.view_toggle_btn.text()
        view.view_toggle_btn.click()
        assert "List" in view.view_toggle_btn.text()
        view.close()
    finally:
        db.close()


def test_player_decluttered_top_and_bottom_menus(qtbot, tmp_path: Path) -> None:
    db_path = tmp_path / "player_ui.db"
    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()

    win = MainWindow(db_path=db_path, thumbs_dir=thumbs_dir)
    qtbot.addWidget(win)
    win.resize(1280, 720)
    win.show()
    try:
        pv = win.player_view
        assert pv._top_bar.sizeHint().width() <= 912
        assert pv._bottom_bar.sizeHint().width() <= 912

        pv.update_queue_count(0)
        assert pv._top_more_btn.has_badge_dot is False
        pv.update_queue_count(3)
        assert pv._top_more_btn.has_badge_dot is True

        pv.controller._chapters = [
            {"title": "Intro", "time": 0.0},
            {"title": "Act 1", "time": 40.0},
        ]
        top_menu = pv._build_top_more_menu()
        top_labels = [a.text() for a in top_menu.actions() if a.text()]
        assert "Auto-Next" in top_labels
        assert any(t.startswith("Watch Later Queue (3)") for t in top_labels)
        assert any(t.startswith("Open File") for t in top_labels)
        assert any(t.startswith("HW Decoder:") for t in top_labels)
        assert any(t.startswith("Sleep Timer") for t in top_labels)
        assert any(t.startswith("Chapters (2)") for t in top_labels)
        assert any(t.startswith("Stats for Nerds") for t in top_labels)

        prev_auto = pv.autoplay_next
        auto_act = next(a for a in top_menu.actions() if a.text() == "Auto-Next")
        auto_act.trigger()
        assert pv.autoplay_next is (not prev_auto)

        bot_menu = pv._build_bottom_more_menu()
        bot_labels = [a.text() for a in bot_menu.actions() if a.text()]
        assert any(t.startswith("Audio Equalizer") for t in bot_labels)
        assert any(t.startswith("Picture Adjustments") for t in bot_labels)
        assert any(t.startswith("Aspect Ratio") for t in bot_labels)
        assert any(t.startswith("Bookmarks") for t in bot_labels)
        assert any(t.startswith("Loop:") for t in bot_labels)
        assert any(t.startswith("A-B Repeat:") for t in bot_labels)
        assert any(t.startswith("Next Frame") for t in bot_labels)

        loop_act = next(a for a in bot_menu.actions() if a.text().startswith("Loop:"))
        loop_sub = loop_act.menu()
        assert loop_sub is not None
        folder_loop_act = next(a for a in loop_sub.actions() if a.text() == "Folder")
        folder_loop_act.trigger()
        assert pv.controller.loop_mode == "folder"
        assert pv._bottom_more_btn.has_badge_dot is True
    finally:
        win.close()
