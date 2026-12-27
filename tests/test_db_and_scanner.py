"""Groups 1–3 tests: SQLite CRUD, concurrent workers, scanner, watcher, search, sort, badges."""

from __future__ import annotations

import os
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import Qt

from src.database.db import LibraryDatabase
from src.library.models import (
    WATCHED_THRESHOLD,
    format_resolution_badge,
)
from src.library.scanner import LibraryScanner, probe_video_file
from src.ui.folder_detail_view import FolderDetailView
from src.ui.library_cards import FolderCard, VideoCard
from src.ui.library_view import LibraryView


def test_sqlite_crud_and_main_thread_signal_writes(qtbot, tmp_path: Path, media_bundle: dict[str, Path]) -> None:
    """Group 1: SQLite CRUD, WAL mode, main-thread signal writes, and zero 'database is locked' errors."""
    db = LibraryDatabase(db_path=tmp_path / "crud.db")
    try:
        # Settings CRUD
        assert db.get_setting("missing", "fallback") == "fallback"
        db.set_setting("theme_check", "dark")
        assert db.get_setting("theme_check") == "dark"
        db.set_setting("theme_check", "slate")
        assert db.get_setting("theme_check") == "slate"

        # Root folders CRUD
        root_dir = media_bundle["library_root"]
        root_id = db.add_root_folder(str(root_dir))
        assert root_id is not None
        assert db.add_root_folder(str(root_dir)) == root_id  # idempotent
        assert len(db.get_root_folders()) == 1
        assert db.is_path_under_any_root(str(media_bundle["multi_mkv"]))

        # Concurrent scanning + metadata + thumbnail writes routed via Qt signals
        thumbs_dir = tmp_path / "thumbs"
        scanner = LibraryScanner(thumbs_dir=thumbs_dir, max_threads=4)
        errors: list[Exception] = []
        original_apply = db.apply_scan_results
        scanner.scan_results_ready.connect(original_apply, Qt.ConnectionType.QueuedConnection)
        scanner.metadata_ready.connect(db.on_metadata_ready, Qt.ConnectionType.QueuedConnection)
        scanner.thumbnail_ready.connect(db.on_thumbnail_ready, Qt.ConnectionType.QueuedConnection)
        db.metadata_needed.connect(scanner.queue_metadata, Qt.ConnectionType.QueuedConnection)

        # Trigger overlapping scans AND concurrent read-only SQLite probes from worker threads
        def reader_burst() -> None:
            conn = sqlite3.connect(str(tmp_path / "crud.db"), timeout=5.0)
            try:
                for _ in range(30):
                    conn.execute("SELECT COUNT(*) FROM videos").fetchall()
                    conn.execute("SELECT COUNT(*) FROM folders").fetchall()
                    time.sleep(0.005)
            except Exception as exc:
                errors.append(exc)
            finally:
                conn.close()

        scanner.scan_root(str(root_dir))
        scanner.scan_root(str(root_dir))
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(reader_burst) for _ in range(4)]
            qtbot.waitUntil(lambda: not scanner.is_busy, timeout=15000)
            for f in futs:
                f.result()

        # Drain queued signals cleanly
        qtbot.waitUntil(
            lambda: all(
                v.duration_ms > 0 and v.width > 0 and v.thumb_path and Path(v.thumb_path).is_file()
                for f in db.get_folders(include_hidden=True)
                for v in db.get_videos_in_folder(f.id)
            ),
            timeout=15000,
        )
        scanner.shutdown()
        assert not errors, f"Concurrent SQLite errors: {errors}"

        # Rename & delete CRUD
        v = db.get_video_by_path(str(media_bundle["multi_mkv"]))
        assert v is not None
        fake_new = str(Path(v.path).with_name("renamed_test.mkv"))
        db.rename_video(v.id, fake_new, "renamed_test.mkv")
        assert db.get_video_by_path(fake_new) is not None
        db.rename_video(v.id, str(media_bundle["multi_mkv"]), Path(media_bundle["multi_mkv"]).name)

        # Removing root removes indexed DB rows without deleting disk files
        db.remove_root_folder(root_id)
        assert db.get_root_folders() == []
        assert db.get_folders(include_hidden=True) == []
        assert media_bundle["multi_mkv"].is_file()
    finally:
        db.close()


def test_scanner_ffprobe_watcher_hide_search_and_sorts(
    qtbot, tmp_path: Path, media_bundle: dict[str, Path]
) -> None:
    """Group 2: Scanning, ffprobe metadata, QFileSystemWatcher live watch, hide/unhide, search, all sorts."""
    # Isolated root copy so live-watcher mutation never alters shared bundle
    iso_root = tmp_path / "watched_root"
    shutil.copytree(media_bundle["library_root"], iso_root)
    show_dir = iso_root / "show_season"
    hidden_dir = iso_root / "hidden_dir"

    db = LibraryDatabase(db_path=tmp_path / "scan.db")
    scanner = LibraryScanner(thumbs_dir=tmp_path / "thumbs", max_threads=3)
    scanner.scan_results_ready.connect(db.apply_scan_results)
    scanner.metadata_ready.connect(db.on_metadata_ready)
    scanner.thumbnail_ready.connect(db.on_thumbnail_ready)
    db.metadata_needed.connect(scanner.queue_metadata)

    try:
        # ffprobe direct check
        dur_ms, w, h = probe_video_file(str(show_dir / "ep02_720p.mkv"))
        assert 6000 <= dur_ms <= 8000, dur_ms
        assert (w, h) == (1280, 720), (w, h)
        assert format_resolution_badge(w, h) == "720p"

        db.add_root_folder(str(iso_root))
        scanner.scan_root(str(iso_root))
        qtbot.waitUntil(
            lambda: len(db.get_folders(include_hidden=True)) == 2
            and not scanner.is_busy
            and all(
                v.duration_ms > 0 and v.width > 0
                for f in db.get_folders(include_hidden=True)
                for v in db.get_videos_in_folder(f.id)
            ),
            timeout=15000,
        )

        # Hide / unhide folders
        folders = db.get_folders(include_hidden=True)
        h_folder = next(f for f in folders if f.path.lower() == str(hidden_dir.resolve()).lower())
        s_folder = next(f for f in folders if f.path.lower() == str(show_dir.resolve()).lower())
        db.set_folder_hidden(h_folder.id, True)
        assert len(db.get_folders(include_hidden=False)) == 1
        assert len(db.get_folders(include_hidden=True)) == 2
        db.set_folder_hidden(h_folder.id, False)
        assert len(db.get_folders(include_hidden=False)) == 2

        # Folder search (matches folder name or contained video filename)
        assert len(db.get_folders(search="720p")) == 1
        assert len(db.get_folders(search="secret")) == 1
        assert len(db.get_folders(search="zzz_no_such_match")) == 0

        # Folder sort modes
        for field in ("name", "date_added", "duration", "size", "last_played"):
            asc = db.get_folders(sort_field=field, sort_desc=False)
            desc = db.get_folders(sort_field=field, sort_desc=True)
            assert len(asc) == 2 and len(desc) == 2

        # Video search & ALL sort modes (asc + desc)
        assert len(db.get_videos_in_folder(s_folder.id, search="ep03")) == 1
        by_dur = db.get_videos_in_folder(s_folder.id, sort_field="duration", sort_desc=True)
        assert by_dur[0].filename == "ep02_720p.mkv" and by_dur[-1].filename == "ep03_480p.mp4"

        by_res = db.get_videos_in_folder(s_folder.id, sort_field="resolution", sort_desc=True)
        assert by_res[0].filename == "ep02_720p.mkv" and by_res[-1].filename == "multi_track.mkv"

        by_size = db.get_videos_in_folder(s_folder.id, sort_field="size", sort_desc=True)
        assert by_size[0].file_size >= by_size[-1].file_size

        by_name_asc = db.get_videos_in_folder(s_folder.id, sort_field="name", sort_desc=False)
        by_name_desc = db.get_videos_in_folder(s_folder.id, sort_field="name", sort_desc=True)
        assert [v.filename for v in by_name_asc] == list(reversed([v.filename for v in by_name_desc]))

        by_date = db.get_videos_in_folder(s_folder.id, sort_field="date_added", sort_desc=True)
        assert by_date[0].added_at >= by_date[-1].added_at

        # Live watching via QFileSystemWatcher: drop a brand-new video into show_dir
        live_added = show_dir / "ep99_live.mp4"
        shutil.copyfile(media_bundle["ep03_mp4"], live_added)
        qtbot.waitUntil(
            lambda: db.get_video_by_path(str(live_added)) is not None,
            timeout=10000,
        )
        # Remove it and ensure pruning works via watcher
        os.remove(live_added)
        qtbot.waitUntil(
            lambda: db.get_video_by_path(str(live_added)) is None,
            timeout=10000,
        )
    finally:
        scanner.shutdown()
        db.close()


def test_resume_continue_watching_last_played_new_and_watched_badges(
    qtbot, tmp_path: Path, media_bundle: dict[str, Path]
) -> None:
    """Group 3: Resume timestamps, Continue Watching, Last Played, NEW badge, >=90% watched, UI views."""
    db = LibraryDatabase(db_path=tmp_path / "progress.db")
    try:
        db.add_root_folder(str(media_bundle["library_root"]))
        v1 = db.register_external_video(str(media_bundle["multi_mkv"]))
        v2 = db.register_external_video(str(media_bundle["ep02_mkv"]))
        v3 = db.register_external_video(str(media_bundle["ep03_mp4"]))
        assert v1 and v2 and v3

        # Set known durations via main-thread slot
        db.on_metadata_ready(v1.path, 10000, 320, 180, v1.file_size)
        db.on_metadata_ready(v2.path, 10000, 1280, 720, v2.file_size)
        db.on_metadata_ready(v3.path, 10000, 854, 480, v3.file_size)

        # Initially all NEW
        for vid in (v1.id, v2.id, v3.id):
            rec = db.get_video_by_id(vid)
            assert rec is not None and rec.is_new and not rec.is_watched and not rec.can_resume

        # Partial playback on v1 (40%) -> Continue Watching + folder Last Played
        db.on_playback_progress(v1.path, 4000, 10000)
        rec1 = db.get_video_by_id(v1.id)
        assert rec1 is not None and rec1.can_resume and not rec1.is_new and not rec1.is_watched
        assert abs(rec1.progress_ratio - 0.40) < 0.01
        cw = db.get_continue_watching()
        assert [x.id for x in cw] == [v1.id]
        folder = db.get_folder_by_id(v1.folder_id)
        assert folder is not None and folder.last_played_video_id == v1.id

        # 89% playback on v2 -> still NOT watched
        db.on_playback_progress(v2.path, 8900, 10000)
        rec2 = db.get_video_by_id(v2.id)
        assert rec2 is not None and not rec2.is_watched and rec2.can_resume

        # >=90% playback on v2 (WATCHED_THRESHOLD) -> watched & dropped from Continue Watching!
        db.on_playback_progress(v2.path, int(10000 * WATCHED_THRESHOLD), 10000)
        rec2_w = db.get_video_by_id(v2.id)
        assert rec2_w is not None and rec2_w.is_watched and not rec2_w.can_resume
        assert db.get_most_recent_folder_id() == v2.folder_id
        folder_after = db.get_folder_by_id(v2.folder_id)
        assert folder_after is not None and folder_after.last_played_video_id == v2.id
        cw_after = db.get_continue_watching()
        assert [x.id for x in cw_after] == [v1.id]

        # Verify UI rendering of LibraryView (Continue Watching + FolderCard Last Played)
        lib_view = LibraryView(db)
        qtbot.addWidget(lib_view)
        lib_view.refresh()
        assert not lib_view.cw_section.isHidden()
        assert lib_view.cw_row.count() == 1
        f_cards = lib_view.findChildren(FolderCard)
        assert len(f_cards) >= 1 and f_cards[0].property("highlighted") == "true"

        # Verify UI rendering of FolderDetailView in List mode (NEW, WATCHED, LAST PLAYED, Resume)
        db.set_setting("view_mode", "list")
        fd_view = FolderDetailView(db)
        qtbot.addWidget(fd_view)
        fd_view.open_folder(v1.folder_id)
        v_cards = fd_view.findChildren(VideoCard)
        assert len(v_cards) == 3
        labels_by_name = {
            c.video.filename: " ".join(lbl.text() for lbl in c.findChildren(type(lib_view.folders_title)))
            for c in v_cards
        }
        assert "LAST PLAYED" in labels_by_name["ep02_720p.mkv"]
        assert "WATCHED" in labels_by_name["ep02_720p.mkv"]
        assert "NEW" in labels_by_name["ep03_480p.mp4"]
        assert "LAST PLAYED" not in labels_by_name["multi_track.mkv"]
    finally:
        db.close()
