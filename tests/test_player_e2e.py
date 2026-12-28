"""Groups 4–7 E2E tests: libmpv playback, Phase 3-6 features, IPC, z-order, clean teardown."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent
from PySide6.QtWidgets import QApplication

from src.player.adjustments import (
    AUTO_PIP_ON_MINIMIZE_SETTING_KEY,
    BACKGROUND_AUDIO_SETTING_KEY,
    NIGHT_MODE_ADJUSTMENTS,
    AudioEqualizer,
)
from src.player.controls import (
    compute_video_cache_key,
    scrub_bucket_second,
    scrub_thumb_cache_path,
)
from src.player.mpv_widget import (
    LOOP_FOLDER,
    LOOP_OFF,
    LOOP_SINGLE,
    compute_crop_geometry,
)
from src.player.subtitles import SubtitleStyle, save_subtitle_style
from src.services.single_instance import SingleInstanceServer
from src.ui.main_window import MainWindow
from src.ui.subtitle_dialogs import SettingsDialog
from src.win32_utils import is_hwnd_topmost

GWLP_HWNDPARENT = -8
GW_HWNDPREV = 3


def _get_owner_hwnd(hwnd: int) -> int:
    user32 = ctypes.windll.user32
    fn = user32.GetWindowLongPtrW if hasattr(user32, "GetWindowLongPtrW") else user32.GetWindowLongW
    fn.argtypes = [wintypes.HWND, ctypes.c_int]
    fn.restype = ctypes.c_void_p
    return int(fn(wintypes.HWND(int(hwnd)), GWLP_HWNDPARENT) or 0)


def _is_hwnd_above(above_hwnd: int, below_hwnd: int) -> bool:
    user32 = ctypes.windll.user32
    user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
    user32.GetWindow.restype = wintypes.HWND
    cur = wintypes.HWND(int(below_hwnd))
    seen = set()
    for _ in range(250):
        prev = user32.GetWindow(cur, GW_HWNDPREV)
        if not prev:
            break
        val = int(prev)
        if val == int(above_hwnd):
            return True
        if val in seen:
            break
        seen.add(val)
        cur = prev
    return False


def _send_hover(widget, x: float) -> None:
    pos = QPointF(x, widget.height() / 2.0)
    ev = QMouseEvent(
        QEvent.Type.MouseMove,
        pos,
        widget.mapToGlobal(pos),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, ev)


def _avg_rgb(img: QImage) -> tuple[float, float, float]:
    scaled = img.scaled(12, 12)
    r = g = b = 0
    n = 0
    for y in range(scaled.height()):
        for x in range(scaled.width()):
            c = scaled.pixelColor(x, y)
            r += c.red()
            g += c.green()
            b += c.blue()
            n += 1
    return (r / n, g / n, b / n)


def test_full_player_spec_e2e(qtbot, tmp_path: Path, app_appdata: Path, media_bundle: dict[str, Path]) -> None:
    """Exercise Groups 4, 5, 6, and 7 end-to-end against live libmpv, overlays, and IPC."""
    thumbs_dir = app_appdata / "VeloPlay" / "cache" / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "e2e.db"
    server_name = f"VeloPlay_PYTEST_{os.getpid()}"
    ipc_server = SingleInstanceServer(server_name=server_name)
    assert ipc_server.start()

    win = MainWindow(db_path=db_path, thumbs_dir=thumbs_dir, ipc_server=ipc_server)
    win.resize(940, 560)  # Verify minimum supported width throughout
    win.show()
    qtbot.wait(200)

    try:
        pv = win.player_view
        c = pv.controller
        owner_hwnd = int(win.winId())

        # Verify overlay layout widths & all SPEC Section 5 shortcuts + Alt+P
        assert pv._top_bar.sizeHint().width() <= 912
        assert pv._bottom_bar.sizeHint().width() <= 912
        bound_keys = {sc.key().toString() for sc in win._player_shortcuts}
        assert "Space" not in bound_keys
        assert win._event_filter_installed is True
        for key in (
            "F", "Esc", "Left", "Right", "Shift+Left", "Shift+Right",
            "Ctrl+Left", "Ctrl+Right", "Up", "Down", "M", "N", "P",
            "[", "]", "-", "+", "Shift+=", "=", "A", "C", "V", "Shift+V",
            "B", "G", "H", "J", "K", "E", "L", "Shift+L", "Alt+P",
            "PgUp", "PgDown", "Ctrl+B", "I",
        ):
            assert key in bound_keys, f"Missing shortcut: {key}"
        assert "Shift+S" not in bound_keys

        # ------------------------------------------------------------------
        # Group 6a: Single-instance IPC launch from a second CLI subprocess
        # ------------------------------------------------------------------
        assert win.stack.currentIndex() == win.PAGE_LIBRARY
        assert not win.windowIcon().isNull()
        win.showMinimized()
        qtbot.wait(180)
        assert win.isMinimized()

        ext_ep1 = media_bundle["ext_ep1"]
        ext_ep2 = media_bundle["ext_ep2"]
        ext_nested = media_bundle["ext_nested"]
        repo_root = str(Path(__file__).resolve().parent.parent)
        sender_code = (
            f"import sys; sys.path.insert(0, {repo_root!r}); "
            "from PySide6.QtCore import QCoreApplication; "
            "from src.services.single_instance import send_to_running_instance; "
            "app = QCoreApplication([]); "
            f"ok = send_to_running_instance(r'{ext_ep1}', server_name='{server_name}', timeout_ms=1000); "
            "raise SystemExit(0 if ok else 2)"
        )
        proc = subprocess.Popen([sys.executable, "-c", sender_code])
        qtbot.waitUntil(
            lambda: proc.poll() is not None and win.stack.currentIndex() == win.PAGE_PLAYER and c.duration > 1.0,
            timeout=10000,
        )
        assert proc.returncode == 0
        assert not win.isMinimized()
        qtbot.waitUntil(lambda: win.db.get_video_by_path(str(ext_ep2)) is not None, timeout=6000)
        assert win.db.get_video_by_path(str(ext_nested)) is None

        # ------------------------------------------------------------------
        # Group 4 & 5: Load 5s multi-track MKV (2 audio, 2 embedded sub + 1 external .srt)
        # ------------------------------------------------------------------
        multi_mkv = media_bundle["multi_mkv"]
        win.open_external_video(str(multi_mkv))
        qtbot.waitUntil(
            lambda: c.current_path and Path(c.current_path).name == "multi_track.mkv" and c.duration >= 4.0,
            timeout=8000,
        )
        # Wait for 2 audio tracks + 3 subtitle tracks (2 embedded + 1 auto-loaded external .srt)
        qtbot.waitUntil(
            lambda: len(c.audio_tracks) == 2 and len(c.sub_tracks) >= 3,
            timeout=8000,
        )
        assert any(bool(t.get("external")) for t in c.sub_tracks), f"External .srt not auto-loaded: {c.sub_tracks}"

        # Verify HW/SW toggle
        c.set_hwdec(False, show_osd=False)
        qtbot.wait(100)
        assert c.get_snapshot()["hwdec"] == "no"
        c.set_hwdec(True, show_osd=False)
        qtbot.wait(100)
        assert c.get_snapshot()["hwdec"] == "auto-safe"

        # 200% volume boost
        c.set_volume(200.0)
        qtbot.wait(80)
        assert abs(c.get_snapshot()["volume"] - 200.0) < 0.5
        c.set_volume(180.0)
        qtbot.wait(60)

        # Speed 0.25x - 4.0x with pitch correction + Shift+= shortcut
        c.set_speed(0.25)
        assert abs(c.speed - 0.25) < 0.01
        c.set_speed(4.0)
        assert abs(c.speed - 4.0) < 0.01
        c.reset_speed()
        assert abs(c.speed - 1.0) < 0.01
        shift_eq = next(sc for sc in win._player_shortcuts if sc.key().toString() == "Shift+=")
        shift_eq.activated.emit()
        qtbot.wait(60)
        assert abs(c.speed - 1.25) < 0.01, f"Shift+= did not increase speed: {c.speed}"
        assert c.get_snapshot()["audio_pitch_correction"] is True
        c.reset_speed()

        # Aspect ratio / Crop (WxH+X+Y) / Zoom / Reset
        assert compute_crop_geometry(1920, 1080, 1.0, 4.0 / 3.0) == "1440x1080+240+0"
        c.set_aspect_ratio("16:9", show_osd=False)
        c.set_crop_mode("4:3", show_osd=False)
        c.set_zoom(1.25, show_osd=False)
        qtbot.wait(100)
        snap = c.get_snapshot()
        assert snap["video_aspect_override"] in ("16:9", 16 / 9) or abs(float(snap["video_aspect_override"]) - 16 / 9) < 0.02
        assert "+" in snap["video_crop"] and "x" in snap["video_crop"], snap["video_crop"]
        assert abs(snap["zoom_factor"] - 1.25) < 0.01
        c.reset_video_geometry()
        qtbot.wait(60)
        snap = c.get_snapshot()
        assert snap["video_crop"] == "" and abs(snap["zoom_factor"] - 1.0) < 0.01

        # Loop modes (Off / Single / Folder)
        assert c.loop_mode == LOOP_OFF
        assert c.cycle_loop_mode() == LOOP_SINGLE
        assert c.get_snapshot()["loop_file"] in ("inf", True)
        assert c.cycle_loop_mode() == LOOP_FOLDER
        assert c.cycle_loop_mode() == LOOP_OFF

        # A-B Repeat
        c.set_ab_loop(1.0, 3.0, show_osd=False)
        qtbot.wait(60)
        snap = c.get_snapshot()
        assert abs(snap["ab_loop_a"] - 1.0) < 0.05 and abs(snap["ab_loop_b"] - 3.0) < 0.05
        c.clear_ab_loop(show_osd=False)
        assert c.ab_loop == (None, None)

        # Frame stepping (screenshot feature removed)
        c.seek_absolute(1.5)
        qtbot.wait(120)
        c.frame_step()
        qtbot.wait(120)
        assert c.is_paused
        assert not hasattr(c, "take_screenshot")
        assert not hasattr(pv, "_shot_btn")

        # Audio track switching + Dual subtitles (secondary-sid)
        audio_ids = [int(t["id"]) for t in c.audio_tracks]
        c.set_audio_track(audio_ids[1])
        qtbot.wait(60)
        assert c.active_audio_id == audio_ids[1]

        sub_ids = [int(t["id"]) for t in c.sub_tracks]
        c.set_sub_track(sub_ids[0])
        c.set_secondary_sub_track(sub_ids[1])
        qtbot.wait(80)
        snap = c.get_snapshot()
        assert snap["sid"] == sub_ids[0] and snap["secondary_sid"] == sub_ids[1]

        # Subtitle styling live apply & DB persistence
        new_style = SubtitleStyle(font_family="Consolas", font_size=48, text_color="#FFE066", margin_y=55, bg_box_opacity=50)
        save_subtitle_style(win.db, new_style)
        c.apply_subtitle_style(new_style, show_osd=False)
        qtbot.wait(60)
        snap = c.get_snapshot()
        assert snap["sub_font"] == "Consolas" and snap["sub_font_size"] == 48.0 and snap["sub_margin_y"] == 55

        # Audio & subtitle sync delay persistence
        c.set_audio_delay_ms(250, show_osd=False)
        c.set_sub_delay_ms(-150, show_osd=False)
        qtbot.wait(100)
        rec = win.db.get_video_by_path(str(multi_mkv))
        assert rec is not None and rec.audio_delay_ms == 250 and rec.sub_delay_ms == -150

        # Timeline thumbnail preview debouncing & caching under %APPDATA%\VeloPlay\cache\thumbs\
        pv.show_overlays()
        qtbot.wait(80)
        slider = pv._seek_slider
        vkey = compute_video_cache_key(str(multi_mkv))
        dur = c.duration
        for frac in (0.10, 0.30, 0.50, 0.24):
            _send_hover(slider, frac * slider.width())
        qtbot.wait(30)
        assert slider.preview_popup.isVisible()
        assert not list(thumbs_dir.glob("scrub_*.jpg"))  # debounced!
        b_green = scrub_bucket_second(0.24 * dur, dur)  # ~1s -> green segment [1s, 2s)
        p_green = scrub_thumb_cache_path(vkey, b_green, thumbs_dir)
        qtbot.waitUntil(lambda: p_green.is_file() and p_green.stat().st_size > 0, timeout=6000)
        rgb = _avg_rgb(QImage(str(p_green)))
        assert rgb[1] > rgb[0] and rgb[1] > rgb[2], f"Expected green frame at t={b_green}s: {rgb}"
        assert slider.thumb_provider.get_cached_pixmap(vkey, b_green) is not None
        slider.hide_preview()

        # Video adjustments & Night Mode popup + _menu_open guard (opened via bottom ⋮ menu)
        pv._toggle_video_popup()
        qtbot.wait(100)
        vpop = pv._video_popup
        assert vpop.isVisible() and pv._menu_open is True
        assert _is_hwnd_above(int(vpop.winId()), owner_hwnd)
        pv._on_auto_hide_timeout()
        assert pv._overlays_visible and vpop.isVisible()
        vpop.night_btn.click()
        qtbot.wait(80)
        snap = c.get_snapshot()
        assert snap["brightness"] == NIGHT_MODE_ADJUSTMENTS.brightness
        assert snap["gamma"] == NIGHT_MODE_ADJUSTMENTS.gamma
        vpop.dismiss()

        # Audio EQ popup + presets preserving audio delay & 180% boost & unrelated filter
        c._mpv.command("af", "add", "@keep_me:lavfi=[anull]")
        pv._toggle_eq_popup()
        qtbot.wait(100)
        epop = pv._eq_popup
        assert epop.isVisible() and pv._menu_open is True
        assert _is_hwnd_above(int(epop.winId()), owner_hwnd)
        for preset in ("Cinema", "Vocal/Dialogue", "Bass Boost", "Rock", "Pop", "Treble Boost", "Flat"):
            epop._preset_buttons[preset].click()
            qtbot.wait(80)
            snap = c.get_snapshot()
            labels = [f.get("label") for f in snap["af"] if isinstance(f, dict)]
            assert "keep_me" in labels
            assert "mx_eq" not in labels
            assert (("velo_eq" in labels) == (preset != "Flat"))
            if preset != "Flat":
                assert labels.index("velo_eq") < labels.index("keep_me")
            assert abs(snap["volume"] - 180.0) < 0.5
            assert snap["audio_delay_ms"] == 250
        # Bypass toggle removes @velo_eq while preserving band sliders and @keep_me
        epop._preset_buttons["Bass Boost"].click()
        qtbot.wait(60)
        epop.enable_btn.click()
        qtbot.wait(60)
        snap = c.get_snapshot()
        labels = [f.get("label") for f in snap["af"] if isinstance(f, dict)]
        assert "keep_me" in labels and "velo_eq" not in labels
        assert snap["eq_enabled"] is False and snap["eq_preset"] == "Bass Boost"
        assert pv._bottom_more_btn.has_badge_dot is True
        epop.enable_btn.click()
        qtbot.wait(60)
        snap = c.get_snapshot()
        labels = [f.get("label") for f in snap["af"] if isinstance(f, dict)]
        assert "velo_eq" in labels and "keep_me" in labels and snap["eq_enabled"] is True
        epop._preset_buttons["Flat"].click()
        qtbot.wait(60)
        c._mpv.command("af", "remove", "@keep_me")
        epop.dismiss()

        # Settings: Background Audio (default OFF) + Auto-enter PiP on minimize (default ON)
        assert win.db.get_setting(BACKGROUND_AUDIO_SETTING_KEY, "0") == "0"
        assert win.db.get_setting(AUTO_PIP_ON_MINIMIZE_SETTING_KEY, "1") == "1"
        dlg = SettingsDialog(db=win.db, parent=win)
        assert dlg.background_audio_cb.isChecked() is False
        assert dlg.auto_pip_cb.isChecked() is True
        dlg.background_audio_cb.setChecked(True)
        dlg.auto_pip_cb.setChecked(False)
        dlg._save_and_accept()
        assert win.db.get_setting(BACKGROUND_AUDIO_SETTING_KEY) == "1"
        assert win.db.get_setting(AUTO_PIP_ON_MINIMIZE_SETTING_KEY) == "0"

        # With auto-PiP OFF and Background Audio OFF: minimize pauses, restore resumes
        win._background_audio_enabled = False
        win._auto_pip_on_minimize = False
        c.seek_absolute(0.5)
        c.set_pause(False)
        qtbot.wait(180)
        win.showMinimized()
        qtbot.wait(220)
        assert c.is_paused and not win._is_pip and win.isMinimized()
        win.showNormal()
        qtbot.wait(220)
        assert not c.is_paused

        # With auto-PiP ON (default) and Background Audio OFF:
        # minimizing while playing enters Desktop PiP; minimizing while paused minimizes normally
        win._auto_pip_on_minimize = True
        c.set_pause(False)
        qtbot.wait(120)
        win.showMinimized()
        qtbot.waitUntil(lambda: win._is_pip and win._pip_window.isVisible(), timeout=3000)
        assert not c.is_paused
        win.toggle_pip()
        qtbot.wait(220)
        assert not win._is_pip

        c.set_pause(True)
        qtbot.wait(100)
        win.showMinimized()
        qtbot.wait(220)
        assert win.isMinimized() and not win._is_pip and c.is_paused
        win.showNormal()
        qtbot.wait(220)
        c.set_pause(False)
        qtbot.wait(100)

        # With Background Audio ON: minimize keeps audio playing without entering PiP
        win._background_audio_enabled = True
        t0 = c.time_pos
        win.showMinimized()
        qtbot.wait(600)
        assert not c.is_paused and not win._is_pip and c.time_pos > t0
        win.showNormal()
        qtbot.wait(150)

        # Restore defaults for subsequent tests
        win._background_audio_enabled = False
        win._auto_pip_on_minimize = True

        # ------------------------------------------------------------------
        # In-window Mini-PiP on ← Library (HWND preserved, drag, expand, new video, close, paused)
        # ------------------------------------------------------------------
        orig_surf_hwnd = int(pv.surface.winId())
        # Playing -> ← Library enters bottom-right Mini-PiP (~360x203), disables shortcuts, preserves HWND
        c.seek_absolute(1.5)
        c.set_pause(False)
        qtbot.wait(150)
        pv.show_overlays()
        qtbot.wait(80)
        pv._back_btn.click()
        qtbot.wait(180)
        assert win.stack.currentIndex() == win.PAGE_LIBRARY
        assert not win.windowIcon().isNull()
        assert win._in_mini_pip and pv.is_mini_pip_mode and pv.isVisible()
        assert not c.is_paused
        assert int(pv.surface.winId()) == orig_surf_hwnd
        assert all(not sc.isEnabled() for sc in win._player_shortcuts)
        host_origin = win._central_host.mapToGlobal(QPoint(0, 0))
        host_rect = win._central_host.rect()
        mini_geo = win._pip_window.geometry()
        assert 350 <= mini_geo.width() <= 368 and 195 <= mini_geo.height() <= 210
        assert mini_geo.right() <= host_origin.x() + host_rect.right() + 1
        assert mini_geo.bottom() <= host_origin.y() + host_rect.bottom() + 1
        assert "border: 1px solid" in win._pip_window.styleSheet()

        # Library search bar receives typing normally while Mini-PiP is visible
        win.library_view.search_input.setFocus()
        win.library_view.search_input.setText("a f")
        qtbot.wait(40)
        assert win.library_view.search_input.text() == "a f"
        win.library_view.search_input.clear()

        # Dragging Mini-PiP moves and clamps within MainWindow
        old_pos = win._pip_window.pos()
        win._on_mini_pip_drag(-120, -80)
        qtbot.wait(60)
        assert win._pip_window.pos() != old_pos
        win._on_mini_pip_drag(-5000, -5000)
        qtbot.wait(60)
        assert win._pip_window.x() >= host_origin.x() and win._pip_window.y() >= host_origin.y()

        # Double-click on Mini-PiP (or Expand button) returns cleanly to Full Player View
        pv._mini_pip_expand_btn.click()
        qtbot.wait(160)
        assert win.stack.currentIndex() == win.PAGE_PLAYER
        assert not win._in_mini_pip and not pv.is_mini_pip_mode
        assert int(pv.surface.winId()) == orig_surf_hwnd
        assert all(sc.isEnabled() for sc in win._player_shortcuts)
        assert pv.geometry() == win._central_host.rect()

        # Playing -> ← Library -> open new video saves previous timestamp and exits Mini-PiP
        c.seek_absolute(2.2)
        c.set_pause(False)
        qtbot.wait(180)
        pv._back_btn.click()
        qtbot.wait(120)
        assert win._in_mini_pip
        win.play_file(str(ext_ep1))
        qtbot.waitUntil(
            lambda: c.current_path and Path(c.current_path).resolve() == ext_ep1.resolve() and c.duration > 1.0,
            timeout=8000,
        )
        assert not win._in_mini_pip and win.stack.currentIndex() == win.PAGE_PLAYER
        assert int(pv.surface.winId()) == orig_surf_hwnd
        prev_rec = win.db.get_video_by_path(str(multi_mkv))
        assert prev_rec is not None and prev_rec.last_position_ms >= 1500

        # Playing -> ← Library -> Close × saves timestamp, stops playback, and hides Mini-PiP
        c.seek_absolute(1.8)
        c.set_pause(False)
        qtbot.wait(180)
        pv._back_btn.click()
        qtbot.wait(120)
        assert win._in_mini_pip
        pv._mini_pip_close_btn.click()
        qtbot.wait(140)
        assert not win._in_mini_pip and not pv.isVisible() and not pv._mini_pip_bar.isVisible()
        assert c.current_path is None and win.library_view.return_btn.isHidden()
        assert int(pv.surface.winId()) == orig_surf_hwnd
        ep1_rec = win.db.get_video_by_path(str(ext_ep1))
        assert ep1_rec is not None and ep1_rec.last_position_ms >= 1000

        # Reload multi_mkv, pause, then ← Library -> NO Mini-PiP, stays paused, saves timestamp
        win.play_file(str(multi_mkv), start_seconds=2.5)
        qtbot.waitUntil(
            lambda: c.current_path and Path(c.current_path).name == "multi_track.mkv" and c.duration >= 4.0,
            timeout=8000,
        )
        c.seek_absolute(2.6)
        c.set_pause(True)
        qtbot.wait(150)
        pv._back_btn.click()
        qtbot.wait(140)
        assert win.stack.currentIndex() == win.PAGE_LIBRARY
        assert not win.windowIcon().isNull()
        assert not win._in_mini_pip and not pv.isVisible() and not pv._mini_pip_bar.isVisible()
        assert c.is_paused
        assert int(pv.surface.winId()) == orig_surf_hwnd
        paused_rec = win.db.get_video_by_path(str(multi_mkv))
        assert paused_rec is not None and paused_rec.last_position_ms >= 2000

        # Return to player view for remaining Group 6b tests
        win.show_player_view()
        c.set_pause(False)
        qtbot.wait(120)

        # ------------------------------------------------------------------
        # Group 6b: Screen Lock, PiP, Sleep Timer (timed + end of episode)
        # ------------------------------------------------------------------
        pv.show_overlays()
        qtbot.wait(80)
        pv._lock_btn.click()
        qtbot.wait(80)
        assert pv.is_screen_locked and pv._unlock_bar.isVisible()
        assert not pv._top_bar.isVisible() and not pv._bottom_bar.isVisible()
        vol_before = c.volume
        pv._on_surface_double_clicked()
        pv._on_wheel_volume(1)
        win._if_playing(c.toggle_pause)
        assert not win._is_fullscreen and abs(c.volume - vol_before) < 0.5 and not c.is_paused
        pv._unlock_btn.click()
        qtbot.wait(80)
        assert not pv.is_screen_locked and pv._top_bar.isVisible()

        # PiP toggle + topmost promotion/clearing on shared standalone PipWindow
        win.toggle_pip()
        qtbot.wait(220)
        assert win._is_pip and win._pip_window.isVisible()
        assert is_hwnd_topmost(int(win._pip_window.winId()))
        assert not is_hwnd_topmost(int(win.winId()))
        assert is_hwnd_topmost(int(pv._mini_pip_bar.winId()))
        assert _get_owner_hwnd(int(pv._mini_pip_bar.winId())) == int(win._pip_window.winId())
        assert not pv._top_bar.isVisible() and not pv._bottom_bar.isVisible()
        assert pv._mini_pip_bar.isVisible()
        # Manual PiP is standalone topmost (GWLP_HWNDPARENT=0), so minimizing MainWindow keeps it visible
        win.showMinimized()
        qtbot.wait(180)
        assert win._pip_window.isVisible() and is_hwnd_topmost(int(win._pip_window.winId()))
        win.showNormal()
        qtbot.wait(220)
        win.toggle_pip()
        qtbot.wait(220)
        assert not win._is_pip and not win._pip_window.isVisible()
        assert not is_hwnd_topmost(int(win.winId()))
        assert not is_hwnd_topmost(int(pv._mini_pip_bar.winId()))
        assert not pv._mini_pip_bar.isVisible()

        # Sleep Timer: End of episode & live timed countdown
        c.set_loop_mode(LOOP_SINGLE, show_osd=False)
        win.set_sleep_timer_end_of_episode("pause")
        assert c.loop_mode == LOOP_OFF
        c.set_pause(False)
        qtbot.wait(80)
        win._on_video_finished()
        qtbot.wait(100)
        assert c.is_paused and win._sleep_mode == ""

        c.set_pause(False)
        win.set_sleep_timer_minutes(1, action="pause")
        win._sleep_deadline = time.monotonic() + 0.35
        win._sleep_timer.setInterval(100)
        qtbot.waitUntil(lambda: c.is_paused and win._sleep_mode == "", timeout=3000)
        win._sleep_timer.setInterval(1000)

        # Exact relative seek (+10s / -10s) on wide-GOP video & mouse bindings over libmpv child HWND
        wide_gop = tmp_path / "wide_gop_25s.mp4"
        subprocess.run(
            [
                str(Path(__file__).resolve().parent.parent / "bin" / "ffmpeg.exe"),
                "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=navy:s=320x180:r=25:d=25",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "600", "-preset", "ultrafast",
                str(wide_gop),
            ],
            check=True,
        )
        win.play_file(str(wide_gop))
        qtbot.waitUntil(lambda: c.current_path and Path(c.current_path).name == "wide_gop_25s.mp4" and c.duration >= 20.0, timeout=8000)
        c.seek_absolute(0.0)
        qtbot.wait(180)
        right_sc = next(sc for sc in win._player_shortcuts if sc.key().toString() == "Right")
        right_sc.activated.emit()
        qtbot.wait(300)
        assert 9.0 <= c.time_pos <= 11.5, f"Expected exact +10s seek on wide GOP, got {c.time_pos:.2f}s"

        left_sc = next(sc for sc in win._player_shortcuts if sc.key().toString() == "Left")
        left_sc.activated.emit()
        qtbot.wait(300)
        assert 0.0 <= c.time_pos <= 1.8, f"Expected exact -10s seek on wide GOP, got {c.time_pos:.2f}s"

        # Real Win32 mouse routing over MpvSurface (libmpv child HWND disabled via EnumChildWindows)
        user32 = ctypes.windll.user32
        surf_hwnd = int(pv.surface.winId())
        all_children, still_enabled = pv.surface.disable_embedded_input()
        assert not still_enabled, f"Expected all libmpv child HWNDs disabled, still enabled: {still_enabled}"
        for ch in all_children:
            assert not user32.IsWindowEnabled(wintypes.HWND(ch)), f"Child HWND {ch} must be disabled"

        surf_rect = wintypes.RECT()
        user32.GetWindowRect(wintypes.HWND(surf_hwnd), ctypes.byref(surf_rect))
        cx = (surf_rect.left + surf_rect.right) // 2
        cy = (surf_rect.top + surf_rect.bottom) // 2
        hit_hwnd = int(user32.WindowFromPoint(wintypes.POINT(cx, cy)))
        assert hit_hwnd == surf_hwnd, f"Expected WindowFromPoint to hit MpvSurface {surf_hwnd:#x}, got {hit_hwnd:#x}"

        # Wheel scroll up/down at center changes volume by exact ±5% (clamped at 200%, no double-trigger)
        c.set_volume(100.0)
        qtbot.wait(60)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x020A, (120 << 16), (cy << 16) | cx)
        qtbot.waitUntil(lambda: abs(c.volume - 105.0) < 0.5, timeout=2000)
        qtbot.wait(100)
        assert abs(c.volume - 105.0) < 0.5, f"Expected exact +5% from wheel up, got {c.volume}"
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x020A, ((-120) & 0xFFFF) << 16, (cy << 16) | cx)
        qtbot.waitUntil(lambda: abs(c.volume - 100.0) < 0.5, timeout=2000)
        qtbot.wait(100)
        assert abs(c.volume - 100.0) < 0.5, f"Expected exact -5% from wheel down, got {c.volume}"

        c.set_volume(195.0)
        qtbot.wait(60)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x020A, (120 << 16), (cy << 16) | cx)
        qtbot.waitUntil(lambda: abs(c.volume - 200.0) < 0.5, timeout=2000)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x020A, (120 << 16), (cy << 16) | cx)
        qtbot.wait(120)
        assert abs(c.volume - 200.0) < 0.5

        # Scrolling over top/bottom OSD bar changes volume by exact ±5% (no double-triggering)
        pv.show_overlays()
        qtbot.wait(80)
        user32.PostMessageW(wintypes.HWND(int(pv._top_bar.winId())), 0x020A, ((-120) & 0xFFFF) << 16, 0)
        qtbot.waitUntil(lambda: abs(c.volume - 195.0) < 0.5, timeout=2000)
        qtbot.wait(80)
        assert abs(c.volume - 195.0) < 0.5

        # Mouse move over MpvSurface wakes hidden OSD overlays (independent of OS cursor location)
        pv.hide_overlays()
        qtbot.wait(60)
        assert not pv._overlays_visible
        client_lp = ((cy - surf_rect.top) << 16) | (cx - surf_rect.left)
        _send_hover(pv.surface, pv.surface.width() / 2.0)
        qtbot.waitUntil(lambda: pv._overlays_visible, timeout=2000)

        # Verify 1.5s auto-hide timeout, single-click OSD toggle debounce, and fullscreen cursor hiding
        from src.player.player_view import AUTO_HIDE_MS
        assert AUTO_HIDE_MS == 1500
        assert pv._auto_hide_timer.interval() == 1500

        # Auto-hide guards: dragging seek/volume slider prevents hiding
        pv.show_overlays()
        qtbot.wait(60)
        assert pv._overlays_visible
        pv._volume_slider.setSliderDown(True)
        pv._on_auto_hide_timeout()
        assert pv._overlays_visible
        pv._volume_slider.setSliderDown(False)
        pv._seeking = True
        pv._on_auto_hide_timeout()
        assert pv._overlays_visible
        pv._seeking = False

        # Single left-click toggles OSD bars (hide if visible, show + start 1.5s timer if hidden)
        from src.win32_utils import get_windows_double_click_time_ms
        distinct_click_gap_ms = get_windows_double_click_time_ms() + 100
        c.set_pause(False)
        qtbot.wait(60)
        pv.show_overlays()
        assert pv._overlays_visible
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x0201, 1, client_lp)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x0202, 0, client_lp)
        qtbot.waitUntil(lambda: not pv._overlays_visible, timeout=1000)
        qtbot.wait(distinct_click_gap_ms)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x0201, 1, client_lp)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x0202, 0, client_lp)
        qtbot.waitUntil(lambda: pv._overlays_visible, timeout=1000)
        assert pv._auto_hide_timer.isActive()

        # Double-clicking center of video toggles fullscreen ON (and cancels pending single-click)
        qtbot.wait(distinct_click_gap_ms)
        assert not win._is_fullscreen
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x0201, 1, client_lp)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x0202, 0, client_lp)
        qtbot.wait(60)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x0201, 1, client_lp)
        user32.PostMessageW(wintypes.HWND(hit_hwnd), 0x0202, 0, client_lp)
        qtbot.waitUntil(lambda: win._is_fullscreen, timeout=3000)
        qtbot.wait(300)
        assert pv._overlays_visible, "Double-click must cancel single-click OSD hide"

        # In fullscreen: hiding OSD bars hides cursor; mouse move & click restore it
        fs_rect = wintypes.RECT()
        user32.GetWindowRect(wintypes.HWND(surf_hwnd), ctypes.byref(fs_rect))
        fcx = (fs_rect.left + fs_rect.right) // 2
        fcy = (fs_rect.top + fs_rect.bottom) // 2
        flp = ((fcy - fs_rect.top) << 16) | (fcx - fs_rect.left)

        pv.hide_overlays()
        assert not pv._overlays_visible and pv.surface.cursor().shape() == Qt.CursorShape.BlankCursor
        _send_hover(pv.surface, pv.surface.width() / 2.0)
        qtbot.waitUntil(
            lambda: pv._overlays_visible and pv.surface.cursor().shape() == Qt.CursorShape.ArrowCursor,
            timeout=2000,
        )
        pv.hide_overlays()
        assert pv.surface.cursor().shape() == Qt.CursorShape.BlankCursor
        qtbot.wait(distinct_click_gap_ms)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0201, 1, flp)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0202, 0, flp)
        qtbot.waitUntil(
            lambda: pv._overlays_visible and pv.surface.cursor().shape() == Qt.CursorShape.ArrowCursor,
            timeout=2000,
        )

        # Screen Lock blocks real Win32 wheel, double-click, and only shows Unlock chip on single-click
        pv.set_screen_locked(True)
        qtbot.wait(100)
        pv.hide_overlays()
        c.set_volume(100.0)
        qtbot.wait(distinct_click_gap_ms)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0201, 1, flp)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0202, 0, flp)
        qtbot.waitUntil(lambda: pv._unlock_bar.isVisible(), timeout=1000)
        assert not pv._top_bar.isVisible() and not pv._bottom_bar.isVisible()
        qtbot.wait(distinct_click_gap_ms)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x020A, (120 << 16), (fcy << 16) | fcx)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0201, 1, flp)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0202, 0, flp)
        qtbot.wait(60)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0201, 1, flp)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0202, 0, flp)
        qtbot.wait(160)
        assert win._is_fullscreen and abs(c.volume - 100.0) < 0.5
        pv.set_screen_locked(False)
        qtbot.wait(distinct_click_gap_ms)

        # Double-click again exits fullscreen and ensures cursor is restored
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0201, 1, flp)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0202, 0, flp)
        qtbot.wait(60)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0201, 1, flp)
        user32.PostMessageW(wintypes.HWND(surf_hwnd), 0x0202, 0, flp)
        qtbot.waitUntil(lambda: not win._is_fullscreen, timeout=3000)
        assert pv.surface.cursor().shape() == Qt.CursorShape.ArrowCursor

        # Clean teardown check: no orphaned overlays, no lingering MPV/scanner threads
        pv._toggle_sleep_popup()
        qtbot.wait(60)
        win.close()
        qtbot.wait(200)
        assert all(not ov.isVisible() for ov in pv._all_overlay_windows())
        assert not ipc_server.is_listening
        alive_threads = [t.name for t in threading.enumerate() if "MPV" in t.name]
        assert not alive_threads, f"Lingering MPV threads: {alive_threads}"
    finally:
        if win.isVisible():
            win.close()
        ipc_server.shutdown()
        qtbot.wait(100)
