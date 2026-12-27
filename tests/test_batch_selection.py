"""Multi-selection and batch action tests for Library View and Folder Detail View."""

from __future__ import annotations

import ctypes
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QContextMenuEvent, QMouseEvent
from PySide6.QtWidgets import QLabel

from src.database.db import LibraryDatabase
from src.ui.dialogs import BatchDeleteConfirmDialog
from src.ui.folder_detail_view import FolderDetailView
from src.ui.library_cards import FolderCard, VideoCard
from src.ui.library_view import LibraryView
from src.ui.main_window import MainWindow
from src.ui.selection import SelectionState
from src.win32_utils import (
    FO_DELETE,
    FOF_ALLOWUNDO,
    FOF_NOCONFIRMATION,
    FOF_SILENT,
    move_to_recycle_bin,
)


def _send_left_click(widget, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
    ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        QPointF(20, 20),
        widget.mapToGlobal(QPointF(20, 20)),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        modifiers,
    )
    widget.mouseReleaseEvent(ev)


def _send_double_click(widget, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
    ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonDblClick,
        QPointF(20, 20),
        widget.mapToGlobal(QPointF(20, 20)),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        modifiers,
    )
    widget.mouseDoubleClickEvent(ev)


def test_selection_state_gestures_and_range() -> None:
    st = SelectionState()
    visible = [10, 20, 30, 40, 50]

    # Ctrl+Click toggles and sets anchor
    assert st.handle_click(20, visible, Qt.KeyboardModifier.ControlModifier) is True
    assert st.selected_ids == {20} and st.anchor_id == 20

    # Shift+Click forward range [20..40]
    assert st.handle_click(40, visible, Qt.KeyboardModifier.ShiftModifier) is True
    assert st.selected_ids == {20, 30, 40}

    # Shift+Click backward range [10..20]
    assert st.handle_click(10, visible, Qt.KeyboardModifier.ShiftModifier) is True
    assert st.selected_ids == {10, 20}

    # Ctrl+Shift+Click unions range [40..50] around anchor 20 -> [20..50]
    assert st.handle_click(50, visible, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier) is True
    assert st.selected_ids == {10, 20, 30, 40, 50}

    # Selection mode plain left-click toggles
    st.clear()
    st.selection_mode = True
    assert st.handle_click(30, visible, Qt.KeyboardModifier.NoModifier) is True
    assert st.selected_ids == {30}
    assert st.handle_click(30, visible, Qt.KeyboardModifier.NoModifier) is True
    assert st.selected_ids == set()

    # Ordered select_all & prune
    st.select_all(visible)
    assert st.ordered_selected_ids(visible) == visible
    st.prune([20, 40])
    assert st.selected_ids == {20, 40}


def test_move_to_recycle_bin_shfileop_flags_and_double_null(tmp_path: Path) -> None:
    f1 = tmp_path / "a.mkv"
    f2 = tmp_path / "b.mkv"
    missing = tmp_path / "missing.mkv"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")

    captured = {}

    def fake_sh_file_op(op_ptr):
        op = op_ptr._obj
        captured["wFunc"] = op.wFunc
        captured["fFlags"] = op.fFlags
        buf_len = len(str(f1.resolve())) + len(str(f2.resolve())) + 3
        captured["pFrom"] = ctypes.wstring_at(ctypes.c_void_p.from_buffer(op, type(op).pFrom.offset).value, buf_len)
        return 0

    with patch("ctypes.windll.shell32.SHFileOperationW", side_effect=fake_sh_file_op):
        ok, code, aborted = move_to_recycle_bin([f1, missing, f2], hwnd=1234)
    assert ok is True and code == 0 and aborted is False
    assert captured["wFunc"] == FO_DELETE
    expected_flags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    assert (captured["fFlags"] & expected_flags) == expected_flags
    assert captured["pFrom"].endswith("\0\0")
    parts = captured["pFrom"].rstrip("\0").split("\0")
    assert len(parts) == 2 and Path(parts[0]) == f1.resolve() and Path(parts[1]) == f2.resolve()

    # Only missing paths returns success immediately without invoking SHFileOperationW
    with patch("ctypes.windll.shell32.SHFileOperationW") as m_op:
        ok2, code2, aborted2 = move_to_recycle_bin([missing])
        assert ok2 is True and code2 == 0 and aborted2 is False
        m_op.assert_not_called()


def test_folder_detail_multiselection_and_batch_video_actions(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "batch_v.db")
    try:
        show = tmp_path / "Show.S01"
        show.mkdir()
        files = [show / f"ep{i:02d}.mkv" for i in range(1, 5)]
        for p in files:
            p.write_bytes(b"video")
        db.add_root_folder(str(tmp_path))
        vids = []
        for idx, p in enumerate(files):
            rec = db.register_external_video(str(p))
            assert rec is not None
            db.on_metadata_ready(rec.path, 10000, 1280, 720, 500 + idx)
            vids.append(rec)

        # Partial progress on ep01 and ep02
        db.on_playback_progress(vids[0].path, 4000, 10000)
        db.on_playback_progress(vids[1].path, 5000, 10000)

        view = FolderDetailView(db)
        qtbot.addWidget(view)
        view.resize(1000, 640)
        view.show()
        view.open_folder(vids[0].folder_id)

        # Track DB signal emissions (must fire ONCE per batch action!)
        lib_emits: list[int] = []
        queue_emits: list[int] = []
        db.library_changed.connect(lambda: lib_emits.append(1))
        db.queue_changed.connect(lambda: queue_emits.append(1))

        cards = [view._video_cards_by_id[v.id] for v in vids]
        opened_plays: list[int] = []
        view.play_video_requested.connect(lambda v, _r, _pl: opened_plays.append(v.id))

        # Ctrl+Click selects ep01; Shift+Click selects ep01..ep03
        _send_left_click(cards[0], Qt.KeyboardModifier.ControlModifier)
        assert view.selected_video_ids == {vids[0].id}
        assert not view.batch_bar.isHidden()
        assert view.batch_count_lbl.text() == "1 selected"
        assert cards[0].property("selected") == "true"

        _send_left_click(cards[2], Qt.KeyboardModifier.ShiftModifier)
        assert view.selected_video_ids == {vids[0].id, vids[1].id, vids[2].id}
        assert view.batch_count_lbl.text() == "3 selected"

        # Toggle Grid <-> List preserves selection!
        view.list_btn.click()
        assert view.selected_video_ids == {vids[0].id, vids[1].id, vids[2].id}
        assert view._video_cards_by_id[vids[0].id].property("selected") == "true"
        view.grid_btn.click()
        assert view.selected_video_ids == {vids[0].id, vids[1].id, vids[2].id}

        # Selection Mode: plain click & double-click toggle without playing
        view.select_btn.click()
        assert view.is_selection_mode is True
        _send_double_click(view._video_cards_by_id[vids[3].id])
        assert vids[3].id in view.selected_video_ids
        assert opened_plays == []

        # Esc clears selection & exits selection mode
        view.clear_selection()
        assert view.selected_video_ids == set()
        assert view.is_selection_mode is False
        assert view.batch_bar.isHidden()

        # Ctrl+A focus guard: when search_input has focus, selects text only
        view.search_input.setText("ep0")
        view.search_input.setFocus()
        qtbot.wait(20)
        view._on_ctrl_a()
        assert view.search_input.selectedText() == "ep0"
        assert view.selected_video_ids == set()

        # Ctrl+A unfocused selects all currently visible (filtered) videos
        view.search_input.clear()
        view.refresh()
        view.setFocus()
        qtbot.wait(20)
        view.search_input.setText("ep02")
        view.refresh()
        view._on_ctrl_a()
        assert view.selected_video_ids == {vids[1].id}
        view.search_input.clear()
        view.refresh()
        view._on_ctrl_a()
        assert view.selected_video_ids == {v.id for v in vids}

        # Batch Mark Watched (single library_changed emit!)
        lib_emits.clear()
        view.batch_watched_btn.click()
        assert len(lib_emits) == 1
        assert all(db.get_video_by_id(v.id).is_watched for v in vids)

        # Batch Mark Unwatched (single emit!)
        lib_emits.clear()
        view.batch_unwatched_btn.click()
        assert len(lib_emits) == 1
        assert all(not db.get_video_by_id(v.id).is_watched and db.get_video_by_id(v.id).last_position_ms == 0 for v in vids)

        # Batch Reset Progress clears timestamps & folder last_played
        db.on_playback_progress(vids[0].path, 4000, 10000)
        lib_emits.clear()
        view.batch_reset_btn.click()
        assert len(lib_emits) == 1
        assert all(db.get_video_by_id(v.id).last_played_at is None for v in vids)
        assert db.get_folder_by_id(vids[0].folder_id).last_played_video_id is None

        # Batch Add to Queue preserves display order, skips duplicates, single queue_changed emit
        db.add_to_watch_later(vids[1].id)
        queue_emits.clear()
        view.batch_queue_btn.click()
        assert len(queue_emits) == 1
        assert [v.id for v in db.get_watch_later_queue()] == [
            vids[1].id,
            vids[0].id,
            vids[2].id,
            vids[3].id,
        ]

        # Right-clicking selected card emits batch_context_menu_requested; unselected uses single menu
        batch_menu_calls: list[int] = []
        view._video_cards_by_id[vids[0].id].batch_context_menu_requested.connect(
            lambda v, _pos: batch_menu_calls.append(v.id)
        )
        view._video_cards_by_id[vids[0].id].contextMenuEvent(
            QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(5, 5))
        )
        assert batch_menu_calls == [vids[0].id]
    finally:
        view._refresh_timer.stop()
        view.close()
        db.close()


def test_library_view_multiselection_and_batch_folder_actions(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "batch_f.db")
    try:
        root = tmp_path / "lib"
        names = ["Alpha", "Beta", "Gamma"]
        folders_created = []
        for idx, name in enumerate(names):
            d = root / name
            d.mkdir(parents=True)
            vp = d / "ep01.mkv"
            vp.write_bytes(b"vid")
            db.add_root_folder(str(root))
            rec = db.register_external_video(str(vp))
            assert rec is not None
            db.on_metadata_ready(rec.path, 10000, 1280, 720, 1000 + idx)
            db.on_playback_progress(rec.path, 3000, 10000)
            folders_created.append(rec.folder_id)

        lib = LibraryView(db)
        qtbot.addWidget(lib)
        lib.resize(1000, 640)
        lib.show()
        lib.refresh()

        lib_emits: list[int] = []
        db.library_changed.connect(lambda: lib_emits.append(1))

        # Selecting Alpha & Beta via Ctrl+Click / Shift+Click (does not open folder)
        opened: list[int] = []
        lib.folder_opened.connect(lambda fid: opened.append(fid))
        c_alpha = lib._folder_cards_by_id[folders_created[0]]
        c_beta = lib._folder_cards_by_id[folders_created[1]]
        _send_left_click(c_alpha, Qt.KeyboardModifier.ControlModifier)
        _send_left_click(c_beta, Qt.KeyboardModifier.ShiftModifier)
        assert opened == []
        assert lib.selected_folder_ids == {folders_created[0], folders_created[1]}
        assert lib.batch_pin_btn.text() == "Pin Selected"
        assert lib.batch_hide_btn.text() == "Hide Selected"

        # Grid <-> List preserves folder selection
        lib.view_toggle_btn.click()
        assert lib.selected_folder_ids == {folders_created[0], folders_created[1]}
        lib.view_toggle_btn.click()
        assert lib.selected_folder_ids == {folders_created[0], folders_created[1]}

        # Pin all (when mixed/unpinned), then Unpin all (when all pinned)
        lib_emits.clear()
        lib.batch_pin_btn.click()
        assert len(lib_emits) == 1
        lib.refresh()
        assert db.get_folder_by_id(folders_created[0]).is_pinned is True
        assert db.get_folder_by_id(folders_created[1]).is_pinned is True
        assert db.get_folder_by_id(folders_created[2]).is_pinned is False
        assert lib.batch_pin_btn.text() == "Unpin Selected"

        lib_emits.clear()
        lib.batch_pin_btn.click()
        assert len(lib_emits) == 1
        assert db.get_folder_by_id(folders_created[0]).is_pinned is False
        assert db.get_folder_by_id(folders_created[1]).is_pinned is False

        # Batch Mark All Watched & Unwatched & Reset Progress
        lib_emits.clear()
        lib.batch_watched_btn.click()
        assert len(lib_emits) == 1
        assert db.get_folder_by_id(folders_created[0]).watched_count == 1
        assert db.get_folder_by_id(folders_created[1]).watched_count == 1
        assert db.get_folder_by_id(folders_created[2]).watched_count == 0

        lib_emits.clear()
        lib.batch_unwatched_btn.click()
        assert len(lib_emits) == 1
        assert db.get_folder_by_id(folders_created[0]).watched_count == 0

        lib_emits.clear()
        lib.batch_reset_btn.click()
        assert len(lib_emits) == 1
        assert db.get_folder_by_id(folders_created[0]).last_played_video_id is None
        assert db.get_folder_by_id(folders_created[1]).last_played_video_id is None
        assert db.get_folder_by_id(folders_created[2]).last_played_video_id is not None

        # Batch Hide (and Unhide when Hidden view is enabled)
        lib_emits.clear()
        lib.batch_hide_btn.click()
        assert len(lib_emits) == 1
        assert db.get_folder_by_id(folders_created[0]).is_hidden is True
        assert db.get_folder_by_id(folders_created[1]).is_hidden is True
        lib._toggle_show_hidden(True)
        lib.refresh()
        lib._on_ctrl_a()
        assert len(lib.selected_folder_ids) == 3
        assert lib.batch_hide_btn.text() == "Hide Selected"  # Gamma is visible -> hides all first
        lib.batch_hide_btn.click()
        lib.refresh()
        assert lib.batch_hide_btn.text() == "Unhide Selected"  # all 3 hidden now
        lib.batch_hide_btn.click()
        assert all(not db.get_folder_by_id(fid).is_hidden for fid in folders_created)
    finally:
        lib._refresh_timer.stop()
        lib.close()
        db.close()


def test_mainwindow_batch_delete_unloads_active_player_and_clears_nav_selection(
    qtbot, tmp_path: Path
) -> None:
    win = MainWindow(db_path=tmp_path / "mw_batch.db", thumbs_dir=tmp_path / "thumbs")
    win.resize(940, 560)
    win.show()
    qtbot.wait(200)

    try:
        # Library header with Logo + Search + Player + Add + ⋮ still fits cleanly at 940px
        header = win.library_view.more_btn.parentWidget()
        assert header is not None
        assert header.layout().minimumSize().width() <= 940, (
            f"Library header min width {header.layout().minimumSize().width()} exceeds 940px"
        )

        # Create 2 folders with videos
        f1 = tmp_path / "SeriesOne"
        f2 = tmp_path / "SeriesTwo"
        f1.mkdir()
        f2.mkdir()
        v1_path = f1 / "ep1.mkv"
        v2_path = f1 / "ep2.mkv"
        v3_path = f2 / "ep1.mkv"
        for p in (v1_path, v2_path, v3_path):
            p.write_bytes(b"video-bytes")
        win.db.add_root_folder(str(tmp_path))
        v1 = win.db.register_external_video(str(v1_path))
        v2 = win.db.register_external_video(str(v2_path))
        v3 = win.db.register_external_video(str(v3_path))
        assert v1 and v2 and v3
        win.db.add_to_watch_later(v1.id)
        win.db.add_to_watch_later(v3.id)

        # Navigating between views clears selection cleanly
        win.library_view.refresh()
        win.library_view.select_all_visible()
        assert len(win.library_view.selected_folder_ids) == 2
        win.show_folder_view(v1.folder_id)
        assert win.library_view.selected_folder_ids == set()

        # Simulate active playback on v1; deleting [v1, v2] unloads player first!
        win.player_view.controller._current_path = str(v1_path.resolve())
        unloaded: list[int] = []
        orig_unload = win._unload_active_player

        def spy_unload() -> None:
            unloaded.append(1)
            win.player_view.controller._current_path = None
            orig_unload()

        def fake_recycle(paths, hwnd=0):
            for p in paths:
                Path(p).unlink(missing_ok=True)
            return True, 0, False

        with (
            patch.object(win, "_confirm_batch_delete", return_value=True),
            patch.object(win, "_unload_active_player", side_effect=spy_unload),
            patch("src.ui.main_window.move_to_recycle_bin", side_effect=fake_recycle),
        ):
            win.delete_videos_to_recycle_bin([v1, v2])

        assert unloaded == [1]
        assert win.db.get_video_by_id(v1.id) is None
        assert win.db.get_video_by_id(v2.id) is None
        assert win.db.get_folder_by_id(v1.folder_id) is None  # empty folder dropped
        assert [v.id for v in win.db.get_watch_later_queue()] == [v3.id]

        # Batch delete folder f2 while v3 is playing inside it -> unloads player & cascades DB!
        win.player_view.controller._current_path = str(v3_path.resolve())
        f2_rec = win.db.get_folder_by_id(v3.folder_id)
        assert f2_rec is not None
        unloaded.clear()

        def fake_recycle_dir(paths, hwnd=0):
            import shutil
            for p in paths:
                shutil.rmtree(p, ignore_errors=True)
            return True, 0, False

        with (
            patch.object(win, "_confirm_batch_delete", return_value=True),
            patch.object(win, "_unload_active_player", side_effect=spy_unload),
            patch("src.ui.main_window.move_to_recycle_bin", side_effect=fake_recycle_dir),
        ):
            win.delete_folders_to_recycle_bin([f2_rec])

        assert unloaded == [1]
        assert win.db.get_folder_by_id(f2_rec.id) is None
        assert win.db.get_video_by_id(v3.id) is None
        assert win.db.get_watch_later_queue() == []

        # BatchDeleteConfirmDialog UI test
        dlg = BatchDeleteConfirmDialog(
            title="Delete Test",
            summary_text="Move 2 videos (4.0 MB) to the Recycle Bin?",
            item_lines=["ep1.mkv (2.0 MB)", "ep2.mkv (2.0 MB)"],
            warning_text="Warning text here.",
        )
        qtbot.addWidget(dlg)
        labels = [lbl.text() for lbl in dlg.findChildren(QLabel)]
        assert any("Move 2 videos" in t for t in labels)
        assert any("Warning text here." in t for t in labels)
    finally:
        qtbot.waitUntil(lambda: not win.scanner.is_busy, timeout=5000)
        win.close()
        qtbot.wait(100)
