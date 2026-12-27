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
        assert not any("Skip Intro Fallback Duration" in t for t in labels)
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
        pv._update_chapters_button()
        assert pv._chapters_btn is not None
        assert pv._chapters_btn.isEnabled() is True
        assert pv._chapters_btn.text().startswith("Chapters (2)")

        top_menu = pv._build_top_more_menu()
        top_labels = [a.text() for a in top_menu.actions() if a.text()]
        assert "Auto-Next" in top_labels
        assert any(t.startswith("Watch Later Queue (3)") for t in top_labels)
        assert any(t.startswith("Open File") for t in top_labels)
        assert any(t.startswith("HW Decoder:") for t in top_labels)
        assert any(t.startswith("Sleep Timer") for t in top_labels)
        assert not any(t.startswith("Chapters") for t in top_labels)
        assert any(t.startswith("Stats for Nerds") for t in top_labels)

        prev_auto = pv.autoplay_next
        auto_act = next(a for a in top_menu.actions() if a.text() == "Auto-Next")
        auto_act.trigger()
        assert pv.autoplay_next is (not prev_auto)

        # Audio moved out of bottom bar into bottom ⋮ menu
        assert not hasattr(pv, "_audio_btn")
        pv.controller._audio_tracks = [
            {"id": 1, "type": "audio", "lang": "eng", "title": "English"},
            {"id": 2, "type": "audio", "lang": "jpn", "title": "Japanese"},
        ]
        pv.controller._active_aid = 1
        bot_menu = pv._build_bottom_more_menu()
        bot_labels = [a.text() for a in bot_menu.actions() if a.text()]
        assert any(t.startswith("Audio Track") for t in bot_labels)
        assert any(t.startswith("Audio Equalizer") for t in bot_labels)
        assert any(t.startswith("Picture Adjustments") for t in bot_labels)
        assert any(t.startswith("Aspect Ratio") for t in bot_labels)
        assert any(t.startswith("Bookmarks") for t in bot_labels)
        assert any(t.startswith("Loop:") for t in bot_labels)
        assert any(t.startswith("A-B Repeat:") for t in bot_labels)
        assert any(t.startswith("Next Frame") for t in bot_labels)

        # Triggering Audio Track item inside bottom ⋮ menu switches track cleanly
        audio_sub = next(a for a in bot_menu.actions() if a.text().startswith("Audio Track")).menu()
        assert audio_sub is not None
        switched_audio: list[int | None] = []
        orig_set_audio = pv.controller.set_audio_track
        pv.controller.set_audio_track = lambda tid, **_kw: switched_audio.append(tid)
        try:
            jpn_act = next(a for a in audio_sub.actions() if "jpn" in a.text().lower() or "japanese" in a.text().lower())
            jpn_act.trigger()
            assert switched_audio == [2]
        finally:
            pv.controller.set_audio_track = orig_set_audio

        loop_act = next(a for a in bot_menu.actions() if a.text().startswith("Loop:"))
        loop_sub = loop_act.menu()
        assert loop_sub is not None
        folder_loop_act = next(a for a in loop_sub.actions() if a.text() == "Folder")
        folder_loop_act.trigger()
        assert pv.controller.loop_mode == "folder"
        assert pv._bottom_more_btn.has_badge_dot is True

        # Night Mode standalone button two-way synced with Picture Adjustments ("Pic") popup & SQLite
        from src.player.adjustments import (  # noqa: PLC0415
            NIGHT_MODE_ADJUSTMENTS,
            VideoAdjustments,
            load_audio_normalize,
            load_video_adjustments,
        )

        assert pv._night_mode_btn is not None
        assert pv._night_mode_btn.isChecked() is False
        assert pv._video_popup.night_btn.isChecked() is False
        assert load_video_adjustments(win.db) == VideoAdjustments()
        assert pv._night_mode_btn.toolTip() == "Picture Night Mode: Off"

        # Bottom-bar moon button turns Picture Night Mode ON (does NOT toggle audio normalize)
        pv._night_mode_btn.click()
        assert pv._night_mode_btn.isChecked() is True
        assert pv.controller.video_adjustments == NIGHT_MODE_ADJUSTMENTS
        assert pv._video_popup.night_btn.isChecked() is True
        win._flush_video_adj_setting()
        assert load_video_adjustments(win.db) == NIGHT_MODE_ADJUSTMENTS
        assert pv._night_mode_btn.toolTip() == "Picture Night Mode: On"
        assert pv.controller.audio_normalize is False
        assert load_audio_normalize(win.db) is False

        # Clicking Reset inside Picture Adjustments popup updates bottom-bar moon button immediately
        pv._video_popup.reset_btn.click()
        assert pv.controller.video_adjustments == VideoAdjustments()
        assert pv._video_popup.night_btn.isChecked() is False
        assert pv._night_mode_btn.isChecked() is False
        assert pv._night_mode_btn.toolTip() == "Picture Night Mode: Off"
        win._flush_video_adj_setting()
        assert load_video_adjustments(win.db) == VideoAdjustments()

        # Toggling Night Mode inside Picture Adjustments popup turns bottom-bar moon button ON
        pv._video_popup.night_btn.click()
        assert pv._video_popup.night_btn.isChecked() is True
        assert pv._night_mode_btn.isChecked() is True
        assert pv._night_mode_btn.toolTip() == "Picture Night Mode: On"

        # Restoring defaults / file load keeps both controls synced
        pv.configure_defaults(video_adjustments=VideoAdjustments())
        assert pv._night_mode_btn.isChecked() is False
        assert pv._video_popup.night_btn.isChecked() is False
        pv.configure_defaults(video_adjustments=NIGHT_MODE_ADJUSTMENTS)
        assert pv._night_mode_btn.isChecked() is True
        assert pv._video_popup.night_btn.isChecked() is True

        # Audio normalization still works independently inside Audio/EQ popup
        pv._eq_popup.normalize_btn.setChecked(True)
        assert pv.controller.audio_normalize is True
        assert load_audio_normalize(win.db) is True
        pv._eq_popup.normalize_btn.setChecked(False)
        assert pv.controller.audio_normalize is False

        # MX Player-style cycling Aspect Ratio icon button switches vector icon per mode
        class _FakeMpv:
            def __init__(self) -> None:
                self.keepaspect = "yes"
                self.panscan = 0.0
                self.video_unscaled = "no"
                self.video_aspect_override = "no"

            def show_text(self, *_args) -> None:
                pass

        fake_mpv = _FakeMpv()
        orig_mpv = pv.controller._mpv
        pv.controller._mpv = fake_mpv
        try:
            expected_cycle = [
                ("Stretch", "aspect_stretch", "no", 0.0, "no", "no"),
                ("Crop", "aspect_crop", "yes", 1.0, "no", "no"),
                ("100%", "aspect_100", "yes", 0.0, "yes", "no"),
                ("Fit to Screen", "aspect_fit", "yes", 0.0, "no", "no"),
            ]
            assert pv._aspect_cycle_btn is not None
            assert pv._aspect_cycle_btn.icon_kind == "aspect_fit"
            assert "Fit to Screen" in pv._aspect_cycle_btn.toolTip()
            seen_icons: set[str] = set()
            for mode_name, expected_icon, ka, ps, unscaled, override in expected_cycle:
                pv._aspect_cycle_btn.click()
                assert pv.controller.view_mode == mode_name
                assert pv._aspect_cycle_btn.icon_kind == expected_icon
                seen_icons.add(pv._aspect_cycle_btn.icon_kind)
                assert fake_mpv.keepaspect == ka
                assert fake_mpv.panscan == ps
                assert fake_mpv.video_unscaled == unscaled
                assert fake_mpv.video_aspect_override == override
                assert mode_name in pv._aspect_cycle_btn.toolTip()
                assert pv._center_osd_pill is not None
                assert pv._center_osd_pill.label.text() == mode_name
            assert seen_icons == {"aspect_fit", "aspect_stretch", "aspect_crop", "aspect_100"}

            # Manual fixed ratio from submenu displays ratio label; next click resets to Fit to Screen glyph
            pv.controller.set_aspect_ratio("16:9", show_osd=False)
            assert pv.controller.view_mode == "16:9"
            assert pv._aspect_cycle_btn.icon_kind == "aspect_text"
            assert pv._aspect_cycle_btn.property("aspectLabel") == "16:9"
            assert fake_mpv.video_aspect_override == "16:9"
            assert "16:9" in pv._aspect_cycle_btn.toolTip()
            pv._aspect_cycle_btn.click()
            assert pv.controller.view_mode == "Fit to Screen"
            assert pv._aspect_cycle_btn.icon_kind == "aspect_fit"
            assert pv._aspect_cycle_btn.property("aspectLabel") == ""
            assert fake_mpv.video_aspect_override == "no"
            assert fake_mpv.keepaspect == "yes"
            assert fake_mpv.panscan == 0.0
            assert fake_mpv.video_unscaled == "no"
        finally:
            pv.controller._mpv = orig_mpv
    finally:
        win.close()


def test_pip_resize_bounds_aspect_lock_and_hittest() -> None:
    """Verify pure PiP sizing bounds, aspect-ratio locking, clamping, and 8-edge hit-testing."""
    from PySide6.QtCore import QRect

    from src.player.pip_window import (
        HTBOTTOM,
        HTBOTTOMLEFT,
        HTBOTTOMRIGHT,
        HTCLIENT,
        HTLEFT,
        HTRIGHT,
        HTTOP,
        HTTOPLEFT,
        HTTOPRIGHT,
        PIP_MIN_WIDTH,
        WMSZ_BOTTOM,
        WMSZ_BOTTOMLEFT,
        WMSZ_BOTTOMRIGHT,
        WMSZ_LEFT,
        WMSZ_RIGHT,
        WMSZ_TOP,
        WMSZ_TOPLEFT,
        WMSZ_TOPRIGHT,
        apply_aspect_ratio_to_rect,
        clamp_rect_within_bounds,
        compute_nchittest_code,
        compute_pip_aspect_ratio,
        compute_pip_size_for_width,
    )

    # Defaults cleanly to 16:9 when unknown; honors video dims + PAR when known
    assert abs(compute_pip_aspect_ratio(0, 0) - (16.0 / 9.0)) < 1e-4
    assert abs(compute_pip_aspect_ratio(1920, 800) - 2.4) < 1e-4
    assert abs(compute_pip_aspect_ratio(720, 480, 1.185) - (720 * 1.185 / 480)) < 1e-3

    # Clamps cleanly between min_width (260) and max_width while preserving aspect ratio
    w, h = compute_pip_size_for_width(120, 16.0 / 9.0, max_width=800)
    assert (w, h) == (260, 146)
    w, h = compute_pip_size_for_width(1200, 16.0 / 9.0, max_width=800)
    assert (w, h) == (800, 450)
    w, h = compute_pip_size_for_width(480, 2.0, max_width=800)
    assert (w, h) == (480, 240)

    # All 8 WMSZ_* edges anchor the exact opposite edge/corner (physical pixels)
    l0, t0, r0, b0 = 200, 150, 600, 400
    ar = 16.0 / 9.0
    # Top-left fixed: BOTTOM, BOTTOMRIGHT, RIGHT
    for edge in (WMSZ_BOTTOM, WMSZ_BOTTOMRIGHT, WMSZ_RIGHT):
        nl, nt, nr, nb = apply_aspect_ratio_to_rect(edge, l0, t0, r0, b0, ar, min_w_px=260, max_w_px=900)
        assert (nl, nt) == (l0, t0), f"edge={edge} shifted top-left!"
    # Bottom-left fixed: TOP, TOPRIGHT
    for edge in (WMSZ_TOP, WMSZ_TOPRIGHT):
        nl, nt, nr, nb = apply_aspect_ratio_to_rect(edge, l0, t0, r0, b0, ar, min_w_px=260, max_w_px=900)
        assert (nl, nb) == (l0, b0), f"edge={edge} shifted bottom-left!"
    # Top-right fixed: LEFT, BOTTOMLEFT
    for edge in (WMSZ_LEFT, WMSZ_BOTTOMLEFT):
        nl, nt, nr, nb = apply_aspect_ratio_to_rect(edge, l0, t0, r0, b0, ar, min_w_px=260, max_w_px=900)
        assert (nr, nt) == (r0, t0), f"edge={edge} shifted top-right!"
    # Bottom-right fixed: TOPLEFT
    nl, nt, nr, nb = apply_aspect_ratio_to_rect(WMSZ_TOPLEFT, l0, t0, r0, b0, ar, min_w_px=260, max_w_px=900)
    assert (nr, nb) == (r0, b0)

    # Monotonic drag progression on WMSZ_BOTTOM: +10, +20, ..., +100 px (zero oscillation, left/top unchanged)
    prev_w, prev_h = 0, 0
    base_l, base_t, base_r, base_b = 120, 100, 480, 303
    for step in range(10, 110, 10):
        nl, nt, nr, nb = apply_aspect_ratio_to_rect(
            WMSZ_BOTTOM,
            base_l,
            base_t,
            base_r,
            base_b + step,
            ar,
            min_w_px=260,
            max_w_px=1200,
            bounds_px=(0, 0, 1920, 1080),
            border_px=2,
        )
        assert nl == base_l and nt == base_t
        cur_w, cur_h = nr - nl, nb - nt
        assert cur_w > prev_w and cur_h > prev_h
        prev_w, prev_h = cur_w, cur_h
        # Feed back for next step to prove zero ping-pong
        base_r, base_b_next = nr, nb
        assert base_r >= 480 and base_b_next >= 303

    # DPI scaling factors 1.0, 1.25, 1.5 produce consistent physical bounds (no compounding multiplication)
    for dpr in (1.0, 1.25, 1.5):
        min_w_px = int(round(PIP_MIN_WIDTH * dpr))
        max_w_px = int(round(800 * dpr))
        b_px = int(round(2 * dpr))
        nl, nt, nr, nb = apply_aspect_ratio_to_rect(
            WMSZ_BOTTOMRIGHT, 100, 100, 120, 120, ar, min_w_px=min_w_px, max_w_px=max_w_px, border_px=b_px
        )
        assert (nr - nl) == min_w_px
        nl, nt, nr, nb = apply_aspect_ratio_to_rect(
            WMSZ_BOTTOMRIGHT, 100, 100, 5000, 5000, ar, min_w_px=min_w_px, max_w_px=max_w_px, border_px=b_px
        )
        assert (nr - nl) == max_w_px

    # Boundary clamping caps both width and height proportionally inside rcWork / MainWindow rect (never past x=0)
    bounds = (0, 0, 800, 500)
    nl, nt, nr, nb = apply_aspect_ratio_to_rect(
        WMSZ_BOTTOM, 400, 100, 720, 900, ar, min_w_px=260, max_w_px=1200, bounds_px=bounds, border_px=2
    )
    assert nl == 400 and nt == 100
    assert nr <= 800 and nb <= 500
    # Left-edge drag clamped to x >= 0 without moving right anchor
    nl, nt, nr, nb = apply_aspect_ratio_to_rect(
        WMSZ_LEFT, -300, 100, 500, 400, ar, min_w_px=260, max_w_px=1200, bounds_px=bounds, border_px=2
    )
    assert nr == 500 and nl >= 0 and nt == 100 and nb <= 500

    # Clamp rect within MainWindow bounds
    clamped = clamp_rect_within_bounds(QRect(-50, 900, 400, 225), QRect(0, 0, 1000, 600), margin=8)
    assert clamped == QRect(8, 367, 400, 225)

    # All 8 edges/corners + interior client hit-test
    assert compute_nchittest_code(0, 0, 360, 203, 7) == HTTOPLEFT
    assert compute_nchittest_code(359, 0, 360, 203, 7) == HTTOPRIGHT
    assert compute_nchittest_code(0, 202, 360, 203, 7) == HTBOTTOMLEFT
    assert compute_nchittest_code(359, 202, 360, 203, 7) == HTBOTTOMRIGHT
    assert compute_nchittest_code(2, 100, 360, 203, 7) == HTLEFT
    assert compute_nchittest_code(358, 100, 360, 203, 7) == HTRIGHT
    assert compute_nchittest_code(180, 2, 360, 203, 7) == HTTOP
    assert compute_nchittest_code(180, 201, 360, 203, 7) == HTBOTTOM
    assert compute_nchittest_code(180, 100, 360, 203, 7) == HTCLIENT


def test_mpv_embedded_options_and_resize_coalescing() -> None:
    """Verify winning keepaspect-window='no' config and coalesced resize threshold helper."""
    from src.player.mpv_widget import EMBEDDED_MPV_OPTIONS
    from src.player.pip_window import should_apply_coalesced_resize

    assert EMBEDDED_MPV_OPTIONS["vo"] == "gpu"
    assert EMBEDDED_MPV_OPTIONS["keepaspect_window"] == "no"
    assert should_apply_coalesced_resize(362, 204, 360, 203) is False
    assert should_apply_coalesced_resize(364, 203, 360, 203) is True
    assert should_apply_coalesced_resize(360, 207, 360, 203) is True


def test_unified_pip_compact_bar_and_synced_dragging(qtbot, tmp_path: Path) -> None:
    """Auto & Manual PiP share the exact same PipWindow, WS_THICKFRAME, 45ms hover poller, and resize handler."""
    import ctypes
    import sys
    from ctypes import wintypes
    from unittest.mock import patch

    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, qInstallMessageHandler
    from PySide6.QtGui import QMouseEvent

    from src.player.pip_window import (
        HTCLIENT,
        _unpack_lparam_point,
        handle_pip_wm_nchittest,
    )
    from src.win32_utils import GWL_STYLE, WS_THICKFRAME, is_hwnd_topmost

    qt_warnings: list[str] = []

    def _msg_handler(_mode, _ctx, msg: str) -> None:
        if "WindowDoesNotAcceptFocus" in msg or "reparent" in msg.lower():
            qt_warnings.append(msg)

    def _hwnd_rect(hwnd: int) -> tuple[int, int, int, int]:
        r = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(r))
        return (r.left, r.top, r.right - r.left, r.bottom - r.top)

    def _owner_hwnd(hwnd: int) -> int:
        fn = ctypes.windll.user32.GetWindowLongPtrW
        fn.argtypes = [wintypes.HWND, ctypes.c_int]
        fn.restype = ctypes.c_void_p
        return int(fn(wintypes.HWND(int(hwnd)), -8) or 0)

    def _has_thickframe(hwnd: int) -> bool:
        fn = ctypes.windll.user32.GetWindowLongW
        fn.argtypes = [wintypes.HWND, ctypes.c_int]
        fn.restype = ctypes.c_long
        return bool(int(fn(wintypes.HWND(int(hwnd)), GWL_STYLE)) & WS_THICKFRAME)

    # Signed 16-bit GET_X_LPARAM / GET_Y_LPARAM handles negative multi-monitor coordinates
    neg_lp = ((-120 & 0xFFFF) | ((-45 & 0xFFFF) << 16))
    assert _unpack_lparam_point(neg_lp) == (-120, -45)

    prev_handler = qInstallMessageHandler(_msg_handler)
    win = MainWindow(db_path=tmp_path / "pip_ui.db", thumbs_dir=tmp_path / "thumbs")
    qtbot.addWidget(win)
    win.resize(1280, 720)
    win.show()
    qtbot.wait(20)
    try:
        pv = win.player_view
        pv.controller._current_path = str(tmp_path / "demo.mkv")
        win.show_player_view()
        QApplication.processEvents()
        orig_surf_hwnd = int(pv.surface.winId())
        pip_w = win._pip_window

        # 1) Automatic in-app PiP uses PipWindow (owned by MainWindow, non-topmost, WS_THICKFRAME)
        win._enter_mini_pip()
        QApplication.processEvents()
        assert pip_w.isVisible() is True
        assert pip_w.mode == "auto"
        assert int(pv.surface.winId()) == orig_surf_hwnd
        assert pv._mini_pip_bar.isVisible() is True
        assert pv._top_bar.isVisible() is False
        assert pv._bottom_bar.isVisible() is False
        assert pip_w.minimumWidth() == 260
        assert pip_w.maximumWidth() > 360
        assert pip_w.width() == 360
        assert pv._pip_hover_timer.isActive() is True
        assert 30 <= pv._pip_hover_timer.interval() <= 60
        assert pv._mini_pip_hide_timer.interval() == 300

        if sys.platform == "win32":
            assert _owner_hwnd(int(pip_w.winId())) == int(win.winId())
            assert not is_hwnd_topmost(int(pip_w.winId()))
            assert _has_thickframe(int(pip_w.winId()))
            assert _owner_hwnd(int(pv._mini_pip_bar.winId())) == int(pip_w.winId())
            assert not is_hwnd_topmost(int(pv._mini_pip_bar.winId()))

        # QCursor.pos() hover polling: inside stays visible, outside waits 300ms grace before hiding
        inside_pt = pip_w.frameGeometry().center()
        outside_pt = pip_w.frameGeometry().topLeft() - QPoint(200, 200)
        with patch("src.player.player_view.QCursor.pos", return_value=outside_pt):
            pv._poll_pip_hover()
            assert pv._mini_pip_bar_visible is True  # grace timer hasn't expired yet
            assert pv._mini_pip_hide_timer.isActive() is True
        with patch("src.player.player_view.QCursor.pos", return_value=inside_pt):
            pv._poll_pip_hover()
            assert pv._mini_pip_bar_visible is True
            assert pv._mini_pip_hide_timer.isActive() is False
        with patch("src.player.player_view.QCursor.pos", return_value=outside_pt):
            pv._on_mini_pip_hide_timeout()
            assert pv._mini_pip_bar_visible is False
            assert pv._mini_pip_bar.isVisible() is False
        with patch("src.player.player_view.QCursor.pos", return_value=inside_pt):
            pv._poll_pip_hover()
            assert pv._mini_pip_bar_visible is True
            assert pv._mini_pip_bar.isVisible() is True

        # Dragging moves PipWindow + native HWND + compact bar synchronously
        before_pip = pip_w.geometry()
        before_bar = pv._mini_pip_bar.geometry()
        before_hwnd = _hwnd_rect(int(pv.surface.winId())) if sys.platform == "win32" else None
        dpr = float(pv.surface.devicePixelRatioF() or 1.0)

        win._on_mini_pip_drag(-200, -150)
        QApplication.processEvents()
        assert (pip_w.x() - before_pip.x(), pip_w.y() - before_pip.y()) == (-200, -150)
        assert (
            pv._mini_pip_bar.x() - before_bar.x(),
            pv._mini_pip_bar.y() - before_bar.y(),
        ) == (-200, -150)
        if before_hwnd is not None:
            after_hwnd = _hwnd_rect(int(pv.surface.winId()))
            assert abs((after_hwnd[0] - before_hwnd[0]) - round(-200 * dpr)) <= 1
            assert abs((after_hwnd[1] - before_hwnd[1]) - round(-150 * dpr)) <= 1

        # Clamp within MainWindow bounds & remember size/position
        host_origin = win._central_host.mapToGlobal(QPoint(0, 0))
        win._on_mini_pip_drag(-9999, -9999)
        QApplication.processEvents()
        assert pip_w.pos() == host_origin + QPoint(8, 8)
        win._on_mini_pip_drag(250, 180)
        pip_w.resize(420, 236)
        QApplication.processEvents()
        saved_rel = pip_w.pos() - win._central_host.mapToGlobal(QPoint(0, 0))
        win.move(win.x() + 40, win.y() + 30)
        QApplication.processEvents()
        assert pip_w.pos() - win._central_host.mapToGlobal(QPoint(0, 0)) == saved_rel
        win._exit_mini_pip(hide_player=False)
        win.show_player_view()
        QApplication.processEvents()
        assert pv._pip_hover_timer.isActive() is False
        assert int(pv.surface.winId()) == orig_surf_hwnd
        win._enter_mini_pip()
        QApplication.processEvents()
        assert pip_w.size().width() == 420
        assert pip_w.pos() - win._central_host.mapToGlobal(QPoint(0, 0)) == saved_rel

        # WM_NCHITTEST yields HTCLIENT over bottom bar buttons (both Auto & Manual share same PipWindow)
        if sys.platform == "win32":
            for btn in pv.compact_pip_buttons:
                assert btn is not None
                gc = btn.mapToGlobal(btn.rect().center())
                sx = int(round(gc.x() * dpr))
                sy = int(round(gc.y() * dpr))
                lparam = (sx & 0xFFFF) | ((sy & 0xFFFF) << 16)
                handled, code = handle_pip_wm_nchittest(
                    int(pip_w.winId()), pip_w, lparam, pv.compact_pip_buttons
                )
                assert handled is True and code == HTCLIENT

        # Clicking bar buttons must never initiate a drag
        drags: list[tuple[int, int]] = []
        pv._mini_pip_bar.drag_delta.connect(lambda dx, dy: drags.append((dx, dy)))
        for btn in pv.compact_pip_buttons:
            pos_in_bar = btn.mapTo(pv._mini_pip_bar, btn.rect().center())
            gpos = btn.mapToGlobal(btn.rect().center())
            press = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(pos_in_bar),
                QPointF(gpos),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            pv._mini_pip_bar.mousePressEvent(press)
            assert pv._mini_pip_bar._drag_press_global is None
            assert drags == []

        # 2) Manual PiP uses the EXACT SAME PipWindow (owner=0, topmost=True, WS_THICKFRAME reapplied)
        win.set_pip_mode(True)
        QApplication.processEvents()
        assert win._is_pip is True
        assert pip_w.isVisible() is True
        assert pip_w.mode == "manual"
        assert pip_w.minimumWidth() == 260
        assert pip_w.maximumWidth() > 360
        assert pv._mini_pip_bar.isVisible() is True
        assert pv._top_bar.isVisible() is False
        assert pv._bottom_bar.isVisible() is False
        assert pv._pip_hover_timer.isActive() is True
        assert int(pv.surface.winId()) == orig_surf_hwnd
        if sys.platform == "win32":
            assert _owner_hwnd(int(pip_w.winId())) == 0
            assert is_hwnd_topmost(int(pip_w.winId()))
            assert _has_thickframe(int(pip_w.winId()))
            assert is_hwnd_topmost(int(pv._mini_pip_bar.winId()))
            assert not is_hwnd_topmost(int(win.winId()))

        # WM_ENTERSIZEMOVE..WM_EXITSIZEMOVE pauses hover poller during live resize loop
        pv.set_pip_sizemove_active(True)
        assert pv._pip_hover_timer.isActive() is False
        pv.set_pip_sizemove_active(False)
        assert pv._pip_hover_timer.isActive() is True

        # Remember manual PiP size/position across toggle off & back on
        pip_w.resize(440, 248)
        win._on_mini_pip_drag(-60, -40)
        QApplication.processEvents()
        manual_geo = pip_w.geometry()
        pv._mini_pip_expand_btn.click()
        QApplication.processEvents()
        assert win._is_pip is False
        assert pip_w.isVisible() is False
        assert pv._mini_pip_bar.isVisible() is False
        assert pv._pip_hover_timer.isActive() is False
        assert pv._top_bar.isVisible() is True
        assert pv._bottom_bar.isVisible() is True

        win.set_pip_mode(True)
        QApplication.processEvents()
        assert pip_w.geometry() == manual_geo
        win.set_pip_mode(False)
        assert qt_warnings == []
    finally:
        qInstallMessageHandler(prev_handler)
        win.close()
