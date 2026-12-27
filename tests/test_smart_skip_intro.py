"""Tests for chapter-only Smart Skip Intro, stale DB cleanup, and folder bracket stripping."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QMenu

from src.config import register_bin_directory
from src.database.db import LibraryDatabase
from src.library.models import format_folder_name
from src.player.intro_detector import (
    classify_chapter_title,
    extract_skip_windows_from_chapters,
    resolve_active_chapter_skip_window,
)
from src.ui.main_window import MainWindow
from src.win32_utils import is_hwnd_topmost

register_bin_directory()


def _wait_until(qtbot, predicate, timeout_ms: int = 12000) -> None:
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        qtbot.wait(30)
        if predicate():
            return
    raise AssertionError("Timed out waiting for condition")


def _send_key(target, event_type: QEvent.Type, key: Qt.Key) -> None:
    ev = QKeyEvent(event_type, key, Qt.KeyboardModifier.NoModifier, "", False, 1)
    QApplication.sendEvent(target, ev)


def _create_db_with_stale_audio_intros(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE root_folders (id INTEGER PRIMARY KEY, path TEXT UNIQUE, added_at INTEGER);
        CREATE TABLE folders (
            id INTEGER PRIMARY KEY,
            path TEXT UNIQUE,
            name TEXT,
            is_hidden INTEGER DEFAULT 0,
            is_pinned INTEGER DEFAULT 0,
            last_played_video_id INTEGER,
            last_played_at INTEGER,
            pref_audio_lang TEXT,
            pref_sub_lang TEXT,
            pref_speed REAL,
            skip_seconds INTEGER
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
            last_played_at INTEGER,
            audio_delay_ms INTEGER DEFAULT 0,
            sub_delay_ms INTEGER DEFAULT 0,
            thumb_path TEXT,
            intro_start_ms INTEGER,
            intro_end_ms INTEGER,
            intro_source TEXT DEFAULT 'none',
            intro_scan_status TEXT DEFAULT '',
            FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE CASCADE
        );
        CREATE TABLE bookmarks (
            id INTEGER PRIMARY KEY,
            video_id INTEGER NOT NULL,
            position_ms INTEGER NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            FOREIGN KEY (video_id) REFERENCES videos(id) ON DELETE CASCADE
        );
        CREATE TABLE settings (key PRIMARY KEY, value TEXT);
        INSERT INTO folders (id, path, name, is_pinned) VALUES (1, 'C:\\SeriesA', 'SeriesA', 1);
        INSERT INTO videos (id, folder_id, path, filename, duration_ms, last_position_ms, is_watched, intro_start_ms, intro_end_ms, intro_source, intro_scan_status)
            VALUES (1, 1, 'C:\\SeriesA\\ep01.mkv', 'ep01.mkv', 1440000, 120000, 0, 10000, 30000, 'audio', 'detected');
        INSERT INTO videos (id, folder_id, path, filename, duration_ms, last_position_ms, is_watched, intro_start_ms, intro_end_ms, intro_source, intro_scan_status)
            VALUES (2, 1, 'C:\\SeriesA\\ep02.mkv', 'ep02.mkv', 1440000, 1440000, 1, 15000, 40000, 'manual', 'manual');
        INSERT INTO videos (id, folder_id, path, filename, duration_ms, last_position_ms, is_watched, intro_start_ms, intro_end_ms, intro_source, intro_scan_status)
            VALUES (3, 1, 'C:\\SeriesA\\ep03.mkv', 'ep03.mkv', 1440000, 0, 0, 5000, 25000, NULL, '');
        INSERT INTO videos (id, folder_id, path, filename, duration_ms, last_position_ms, is_watched, intro_start_ms, intro_end_ms, intro_source, intro_scan_status)
            VALUES (4, 1, 'C:\\SeriesA\\ep04.mkv', 'ep04.mkv', 1440000, 30000, 0, 60000, 150000, 'chapter', '');
        INSERT INTO bookmarks (id, video_id, position_ms, label, created_at)
            VALUES (1, 1, 45000, 'Favorite Scene', 1700000000);
        """
    )
    conn.commit()
    conn.close()


def test_chapter_title_classification_and_generic_rejection() -> None:
    for title in ("Intro", "Opening", "OP", "OP 1", "OP2", "Main Theme", "Recap", "Title Sequence", "Previously on"):
        assert classify_chapter_title(title) == "intro", f"Expected intro for {title!r}"

    for title in ("Credits", "End Credits", "Ending", "ED", "ED 1", "ED2", "Outro", "End Theme", "Closing Credits"):
        assert classify_chapter_title(title) == "credits", f"Expected credits for {title!r}"

    for generic in (
        "Chapter 1", "Chapter 2", "Chapter 3", "Chapter 4", "Chapter 5",
        "Ch. 2", "Part 1", "Scene 3", "Title 1", "Act 2", "01",
        "Episode 1", "Stop the Clock", "Hope Rising", "Copy That", "Red Dawn",
    ):
        assert classify_chapter_title(generic) is None, f"Should ignore {generic!r}"

    # Generic-only chapters produce NO skip windows
    generic_chapters = [
        {"title": f"Chapter {i}", "time": float((i - 1) * 120)} for i in range(1, 6)
    ]
    assert extract_skip_windows_from_chapters(generic_chapters, duration_sec=600.0) == []

    # Labeled chapters produce exact intro & credits windows
    chapters = [
        {"title": "Chapter 1", "time": 0.0},
        {"title": "Opening Theme", "time": 60.0},
        {"title": "Chapter 3", "time": 150.0},
        {"title": "Ending Credits", "time": 1200.0},
    ]
    windows = extract_skip_windows_from_chapters(chapters, duration_sec=1300.0)
    assert [(w["kind"], w["label"], w["start_ms"], w["end_ms"]) for w in windows] == [
        ("intro", "Skip Intro", 60_000, 150_000),
        ("credits", "Skip Credits", 1_200_000, 1_300_000),
    ]
    assert resolve_active_chapter_skip_window(65_000, windows)["label"] == "Skip Intro"
    assert resolve_active_chapter_skip_window(1_250_000, windows)["label"] == "Skip Credits"
    # Hidden inside final 1s of window
    assert resolve_active_chapter_skip_window(149_000, windows) is None
    assert resolve_active_chapter_skip_window(1_299_000, windows) is None


def test_stale_non_chapter_intros_cleared_idempotently(tmp_path: Path) -> None:
    db_path = tmp_path / "stale_intros.db"
    _create_db_with_stale_audio_intros(db_path)

    db = LibraryDatabase(db_path=db_path)
    try:
        v1 = db.get_video_by_id(1)
        v2 = db.get_video_by_id(2)
        v3 = db.get_video_by_id(3)
        v4 = db.get_video_by_id(4)
        folder = db.get_folder_by_id(1)
        bms = db.get_bookmarks(1)

        # audio / manual / NULL intro values cleared
        for v in (v1, v2, v3):
            assert v is not None
            assert v.intro_start_ms is None
            assert v.intro_end_ms is None
            assert v.intro_source == "none"
            assert v.intro_scan_status == ""

        # chapter intro row untouched
        assert v4 is not None
        assert (v4.intro_start_ms, v4.intro_end_ms, v4.intro_source) == (60_000, 150_000, "chapter")

        # Watch history, bookmarks, and folder pins preserved cleanly
        assert v1.last_position_ms == 120_000 and v1.is_watched is False
        assert v2.is_watched is True
        assert folder is not None and folder.is_pinned is True
        assert len(bms) == 1 and bms[0].label == "Favorite Scene"
    finally:
        db.close()

    # Re-opening DB is idempotent
    db2 = LibraryDatabase(db_path=db_path)
    try:
        assert db2.get_video_by_id(1).intro_source == "none"
        assert db2.get_video_by_id(4).intro_source == "chapter"
    finally:
        db2.close()


def test_folder_name_strips_yts_and_site_brackets() -> None:
    f1 = format_folder_name("Inception (2010) [1080p] [BluRay] [5.1] [YTS.MX]")
    assert f1.display_title == "Inception"
    assert "2010" in f1.badges and "1080p" in f1.badges and "BluRay" in f1.badges and "5.1" in f1.badges
    assert f1.raw_name == "Inception (2010) [1080p] [BluRay] [5.1] [YTS.MX]"

    f2 = format_folder_name("Interstellar (2014) [2160p] [4K] [WEB] [x265] [10bit] [5.1] [YTS GG - YTS BZ]")
    assert f2.display_title == "Interstellar"
    assert "2014" in f2.badges and "4K" in f2.badges and "WEB" in f2.badges and "5.1" in f2.badges

    f3 = format_folder_name("Dune.Part.Two.2024.1080p.WEBRip.x265.[5.1] [YTS GG - YTS BZ]")
    assert f3.display_title == "Dune Part Two"
    assert "WEB" not in f3.badges  # WEBRip must not duplicate as WEB
    assert "WEBRip" in f3.badges


def test_chapter_only_skip_pill_and_generic_video_no_pill(
    qtbot, tmp_path: Path, media_bundle: dict[str, Path]
) -> None:
    db_path = tmp_path / "pill.db"
    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()
    video = media_bundle["ep02_mkv"]

    win = MainWindow(db_path=db_path, thumbs_dir=thumbs_dir)
    qtbot.addWidget(win)
    win.show()
    try:
        pv = win.player_view
        assert not hasattr(pv, "_skip_intro_btn")
        assert not hasattr(pv, "set_video_intro_window")

        vid = win.db.register_external_video(str(video))
        assert vid is not None
        win.db.set_folder_skip_seconds(vid.folder_id, 42)
        win.play_file(str(video), start_seconds=0.0)
        _wait_until(qtbot, lambda: pv.controller.duration >= 5.0)
        pill = pv._skip_intro_pill
        assert pill is not None
        assert pill.windowFlags() & Qt.WindowType.Tool
        assert pill.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
        assert not is_hwnd_topmost(int(pill.winId()))

        # Chapter-less video: NO pill, NO seekbar highlight
        pv._duration = 200.0
        pv.controller._last_duration = 200.0
        pv._seek_slider.set_duration(200.0)
        pv._on_chapters_changed([])
        pv._update_skip_intro_pill(12.0)
        assert not pv.skip_intro_pill_visible
        assert pv._seek_slider.compute_intro_rect() is None

        # Generic chapters ("Chapter 1..5"): NO pill, NO seekbar highlight
        pv._on_chapters_changed(
            [{"title": f"Chapter {i}", "time": float((i - 1) * 30)} for i in range(1, 6)]
        )
        pv._update_skip_intro_pill(12.0)
        assert not pv.skip_intro_pill_visible
        assert pv._seek_slider.compute_intro_rect() is None

        # Labeled embedded chapters: pill + seekbar highlight active ONLY inside intro/credits windows
        pv._on_chapters_changed(
            [
                {"title": "Cold Open", "time": 0.0},
                {"title": "Opening Theme", "time": 10.0},
                {"title": "Act 1", "time": 30.0},
                {"title": "End Credits", "time": 160.0},
            ]
        )
        assert pv._seek_slider.compute_intro_rect() is not None

        rel_calls: list[float] = []
        abs_calls: list[tuple[float, bool]] = []
        orig_rel = pv.controller.seek_relative
        orig_abs = pv.controller.seek_absolute
        pv.controller.seek_relative = lambda s: rel_calls.append(float(s))
        pv.controller.seek_absolute = lambda s, exact=False: abs_calls.append((float(s), bool(exact)))
        try:
            # Outside chapter window: pill hidden, silent Tab fallback works
            pv._update_skip_intro_pill(5.0)
            assert not pv.skip_intro_pill_visible
            _send_key(pv.surface, QEvent.Type.KeyPress, Qt.Key.Key_Tab)
            assert rel_calls == [42.0]
            assert abs_calls == []

            # Inside Opening Theme: Skip Intro pill visible, Tab jumps to 30.0s
            pv._update_skip_intro_pill(12.0)
            assert pv.skip_intro_pill_visible
            assert "Skip Intro" in pill.button.text()
            _send_key(pv.surface, QEvent.Type.KeyPress, Qt.Key.Key_Tab)
            assert abs_calls == [(30.0, True)]
            assert not pv.skip_intro_pill_visible

            # Inside End Credits: Skip Credits pill visible
            pv._update_skip_intro_pill(165.0)
            assert pv.skip_intro_pill_visible
            assert "Skip Credits" in pill.button.text()

            # Within final 1s: pill hidden
            pv._update_skip_intro_pill(29.0)
            assert not pv.skip_intro_pill_visible

            # Screen Lock & leaving Player View hide pill
            pv._update_skip_intro_pill(15.0)
            assert pv.skip_intro_pill_visible
            pv.set_screen_locked(True)
            assert not pv.skip_intro_pill_visible
            pv.set_screen_locked(False)
            pv._update_skip_intro_pill(15.0)
            assert pv.skip_intro_pill_visible
            win.show_library_view()
            assert not pv.skip_intro_pill_visible

            # Chapters dropdown anchors cleanly below top-bar ⋮ button
            win.show_player_view()
            pv.show_overlays()
            qtbot.wait(30)
            menu = QMenu(win)
            menu.addAction("00:00 — Cold Open")
            menu.addAction("00:10 — Opening Theme")
            anchor = pv._compute_menu_below_pos(pv._top_more_btn, menu)
            btn_bottom_y = pv._top_more_btn.mapToGlobal(QPoint(0, pv._top_more_btn.height())).y()
            assert anchor.y() >= btn_bottom_y
        finally:
            pv.controller.seek_relative = orig_rel
            pv.controller.seek_absolute = orig_abs
    finally:
        win.close()
