"""Automated tests for VeloPlay v1.0 Playback & HUD upgrades."""

from __future__ import annotations

import sqlite3
import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QLineEdit

from src.config import find_media_tool, register_bin_directory
from src.database.db import LibraryDatabase
from src.library.models import (
    DEFAULT_SKIP_INTRO_SECONDS,
    REMEMBER_FOLDER_PREFS_SETTING_KEY,
    SKIP_INTRO_SECONDS_SETTING_KEY,
)
from src.player.adjustments import (
    EQ_FILTER_LABEL,
    NORM_FILTER_ENTRY,
    NORM_FILTER_LABEL,
    AudioEqualizer,
    load_audio_equalizer,
    load_audio_normalize,
    save_audio_equalizer,
    save_audio_normalize,
)
from src.player.controls import SeekSlider
from src.player.mpv_widget import (
    MpvController,
    find_matching_track_id,
)
from src.player.popups import AudioEqualizerPopup
from src.player.stats_overlay import STATS_REFRESH_MS, StatsOverlay
from src.ui.main_window import SPACE_HOLD_THRESHOLD_MS, MainWindow
from src.ui.subtitle_dialogs import SettingsDialog
from src.win32_utils import is_hwnd_topmost

register_bin_directory()


def _wait_until(qtbot, predicate, timeout_ms: int = 8000) -> None:
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        qtbot.wait(25)
        if predicate():
            return
    raise AssertionError("Timed out waiting for condition")


def _send_key(target, event_type: QEvent.Type, key: Qt.Key, *, autorepeat: bool = False) -> None:
    ev = QKeyEvent(
        event_type,
        key,
        Qt.KeyboardModifier.NoModifier,
        "",
        autorepeat,
        1,
    )
    QApplication.sendEvent(target, ev)


def _create_legacy_db(db_path: Path) -> None:
    """Create a pre-v1.0 SQLite DB without bookmarks or folder pref columns."""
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
            last_played_at INTEGER,
            audio_delay_ms INTEGER DEFAULT 0,
            sub_delay_ms INTEGER DEFAULT 0,
            thumb_path TEXT,
            FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE CASCADE
        );
        CREATE TABLE settings (key PRIMARY KEY, value TEXT);
        INSERT INTO folders (id, path, name) VALUES (1, 'C:\\LegacyShow', 'LegacyShow');
        INSERT INTO videos (id, folder_id, path, filename, duration_ms)
            VALUES (1, 1, 'C:\\LegacyShow\\ep1.mkv', 'ep1.mkv', 600000);
        """
    )
    conn.commit()
    conn.close()


def _generate_chaptered_mkv(out_path: Path) -> None:
    ffmpeg = find_media_tool("ffmpeg.exe")
    assert ffmpeg is not None
    meta = out_path.with_suffix(".ffmeta")
    meta.write_text(
        ";FFMETADATA1\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=Cold Open\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=2000\nEND=4000\ntitle=Opening Theme\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=4000\nEND=6000\ntitle=Act One\n",
        encoding="utf-8",
    )
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=navy:s=320x180:r=25:d=6",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000:duration=6",
                "-i",
                str(meta),
                "-map_metadata",
                "2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                "-preset",
                "ultrafast",
                "-c:a",
                "aac",
                "-ac",
                "2",
                "-ar",
                "48000",
                "-shortest",
                str(out_path),
            ],
            check=True,
        )
    finally:
        meta.unlink(missing_ok=True)


# ------------------------------------------------------------------
# 1. Hold Space for 2.0x Speed (Tap = Play/Pause)
# ------------------------------------------------------------------
def test_hold_space_vs_tap_space_and_guards(qtbot, tmp_path: Path, media_bundle: dict[str, Path]) -> None:
    db_path = tmp_path / "space.db"
    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()
    video = media_bundle["ep02_mkv"]

    win = MainWindow(db_path=db_path, thumbs_dir=thumbs_dir)
    qtbot.addWidget(win)
    win.show()
    try:
        # Outside Player View: Space does NOT trigger hold timer or toggle pause
        _send_key(win.library_view, QEvent.Type.KeyPress, Qt.Key.Key_Space)
        assert not win._space_pressed
        _send_key(win.library_view, QEvent.Type.KeyRelease, Qt.Key.Key_Space)

        win.db.register_external_video(str(video))
        win.play_file(str(video), start_seconds=0.0)
        _wait_until(qtbot, lambda: win.player_view.controller.duration >= 5.0)
        win.player_view.controller.set_speed(1.25, show_osd=False, user_initiated=True)
        qtbot.wait(100)
        win.player_view.controller.set_pause(False)
        qtbot.wait(100)

        db_vid = win.db.get_video_by_path(str(video))
        assert db_vid is not None
        assert win.db.get_folder_playback_prefs(db_vid.folder_id)[2] == 1.25

        # Auto-repeat KeyPress is ignored
        _send_key(win.player_view.surface, QEvent.Type.KeyPress, Qt.Key.Key_Space, autorepeat=True)
        assert not win._space_pressed

        # Tap (< 250ms): toggles pause ON without changing speed
        _send_key(win.player_view.surface, QEvent.Type.KeyPress, Qt.Key.Key_Space)
        qtbot.wait(60)
        _send_key(win.player_view.surface, QEvent.Type.KeyRelease, Qt.Key.Key_Space)
        _wait_until(qtbot, lambda: win.player_view.controller.is_paused is True)
        assert abs(win.player_view.controller.speed - 1.25) < 0.01

        # Hold while PAUSED (>= 250ms): must NOT unpause or show 2.0x pill
        _send_key(win.player_view.surface, QEvent.Type.KeyPress, Qt.Key.Key_Space)
        qtbot.wait(SPACE_HOLD_THRESHOLD_MS + 90)
        assert not win._space_hold_active
        assert win.player_view.controller.is_paused is True
        assert not win.player_view._speed_pill.isVisible()
        _send_key(win.player_view.surface, QEvent.Type.KeyRelease, Qt.Key.Key_Space)
        qtbot.wait(80)
        assert win.player_view.controller.is_paused is True

        # Tap to unpause
        _send_key(win.player_view.surface, QEvent.Type.KeyPress, Qt.Key.Key_Space)
        qtbot.wait(40)
        _send_key(win.player_view.surface, QEvent.Type.KeyRelease, Qt.Key.Key_Space)
        _wait_until(qtbot, lambda: win.player_view.controller.is_paused is False)

        # Hold while PLAYING (>= 250ms): switches to 2.0x with pitch correction & pill
        _send_key(win.player_view.surface, QEvent.Type.KeyPress, Qt.Key.Key_Space)
        _wait_until(qtbot, lambda: win._space_hold_active is True, timeout_ms=1000)
        snap_hold = win.player_view.controller.get_snapshot()
        assert abs(snap_hold["speed"] - 2.0) < 0.01
        assert snap_hold["audio_pitch_correction"] is True
        assert win.player_view._speed_pill.isVisible()
        assert "2.0x" in win.player_view._speed_pill.label.text()
        assert "▸▸" in win.player_view._speed_pill.label.text()
        # Temporary 2.0x MUST NOT overwrite folder's pref_speed
        assert win.db.get_folder_playback_prefs(db_vid.folder_id)[2] == 1.25

        # Release: restores 1.25x, hides pill, stays PLAYING
        _send_key(win.player_view.surface, QEvent.Type.KeyRelease, Qt.Key.Key_Space)
        qtbot.wait(100)
        assert abs(win.player_view.controller.speed - 1.25) < 0.01
        assert not win.player_view._speed_pill.isVisible()
        assert win.player_view.controller.is_paused is False
        assert win.db.get_folder_playback_prefs(db_vid.folder_id)[2] == 1.25

        # Screen Lock blocks Space tap and hold
        win.player_view.set_screen_locked(True)
        _send_key(win.player_view.surface, QEvent.Type.KeyPress, Qt.Key.Key_Space)
        qtbot.wait(SPACE_HOLD_THRESHOLD_MS + 60)
        _send_key(win.player_view.surface, QEvent.Type.KeyRelease, Qt.Key.Key_Space)
        assert not win._space_hold_active
        assert win.player_view.controller.is_paused is False
        win.player_view.set_screen_locked(False)

        # Typing in a QLineEdit inside MainWindow bypasses Space filter
        line_edit = QLineEdit(win)
        line_edit.show()
        line_edit.setFocus()
        qtbot.wait(40)
        assert not win._is_player_key_event_eligible(line_edit)
        line_edit.deleteLater()
    finally:
        win.close()


# ------------------------------------------------------------------
# 2. MKV Chapter Markers & Skip Intro
# ------------------------------------------------------------------
def test_chapters_and_skip_intro(qtbot, tmp_path: Path) -> None:
    mkv_path = tmp_path / "chaptered.mkv"
    _generate_chaptered_mkv(mkv_path)

    db_path = tmp_path / "chapters.db"
    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()

    win = MainWindow(db_path=db_path, thumbs_dir=thumbs_dir)
    qtbot.addWidget(win)
    win.show()
    try:
        assert win.player_view.skip_intro_seconds == DEFAULT_SKIP_INTRO_SECONDS
        win.db.register_external_video(str(mkv_path))
        win.play_file(str(mkv_path), start_seconds=0.0)
        _wait_until(
            qtbot,
            lambda: (
                len(win.player_view.controller.chapters) == 3
                and len(win.player_view._seek_slider.chapters) == 3
            ),
        )

        chapters = win.player_view.controller.chapters
        assert [c["title"] for c in chapters] == ["Cold Open", "Opening Theme", "Act One"]
        top_menu = win.player_view._build_top_more_menu()
        assert any(a.text().startswith("Chapters (3)") for a in top_menu.actions())

        # SeekSlider stores chapters and resolves title at hover time + tooltip
        slider = win.player_view._seek_slider
        assert slider is not None
        assert len(slider.chapters) == 3
        assert slider.chapter_at_time(2.5)["title"] == "Opening Theme"
        slider.resize(300, 20)
        slider.set_duration(6.0)
        slider._update_hover_preview(150.0)  # middle => 3.0s => Opening Theme
        assert "Opening Theme" in slider.toolTip()
        assert "Opening Theme" in slider.preview_popup.meta_label.text()
        slider.hide_preview()

        # Jump next / previous chapter (allow libmpv's async chapter observer to settle)
        assert win.player_view.controller.seek_chapter(0, show_osd=False) is True
        qtbot.wait(80)
        assert win.player_view.controller.current_chapter == 0
        assert win.player_view.controller.next_chapter() is True
        qtbot.wait(80)
        assert win.player_view.controller.current_chapter == 1
        assert win.player_view.controller.next_chapter() is True
        qtbot.wait(80)
        assert win.player_view.controller.current_chapter == 2
        assert win.player_view.controller.prev_chapter() is True
        qtbot.wait(80)
        assert win.player_view.controller.current_chapter == 1

        # Settings edits skip_intro_seconds and Tab triggers jump
        dlg = SettingsDialog(db=win.db, parent=win)
        qtbot.addWidget(dlg)
        dlg.skip_intro_spin.setValue(90)
        dlg._save_and_accept()
        assert win.db.get_setting(SKIP_INTRO_SECONDS_SETTING_KEY) == "90"

        # Apply updated fallback setting to player_view (no permanent top-bar Skip +85s button)
        assert not hasattr(win.player_view, "_skip_intro_btn") or win.player_view._skip_intro_btn is None
        win.player_view.set_skip_intro_seconds(90)
        assert win.player_view.skip_intro_seconds == 90
        assert win.player_view.effective_skip_seconds == 90

        # Ensure playback is outside the "Opening Theme" chapter window before testing fallback Tab
        win.player_view.controller.seek_chapter(2, show_osd=False)
        win.player_view._update_skip_intro_pill(4.5)
        assert not win.player_view.skip_intro_pill_visible

        called_seeks: list[float] = []
        orig_seek_rel = win.player_view.controller.seek_relative
        win.player_view.controller.seek_relative = lambda s: called_seeks.append(float(s))
        try:
            _send_key(win.player_view.surface, QEvent.Type.KeyPress, Qt.Key.Key_Tab)
            assert called_seeks == [90.0]
            # Direct call also falls back when no intro window is active
            win.player_view.skip_intro()
            assert called_seeks == [90.0, 90.0]
        finally:
            win.player_view.controller.seek_relative = orig_seek_rel
    finally:
        win.close()


# ------------------------------------------------------------------
# 3. Per-Video Scene Bookmarks CRUD & SeekSlider Pins
# ------------------------------------------------------------------
def test_bookmarks_crud_migration_and_slider_pins(qtbot, tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_bm.db"
    _create_legacy_db(db_path)

    # Idempotent migration creates bookmarks table and folder pref columns
    db = LibraryDatabase(db_path=db_path)
    qtbot.addWidget(db) if hasattr(db, "show") else None
    try:
        folder = db.get_folder_by_id(1)
        assert folder is not None
        assert folder.pref_audio_lang is None
        assert folder.pref_sub_lang is None
        assert folder.pref_speed is None

        b2 = db.add_bookmark(1, 120_000, "Fight Scene")
        b1 = db.add_bookmark(1, 30_000, "Intro")
        assert b1 is not None and b2 is not None
        assert db.add_bookmark(9999, 1000, "Missing video") is None

        # Ordered chronologically by position_ms
        bms = db.get_bookmarks(1)
        assert [(b.position_ms, b.label) for b in bms] == [
            (30_000, "Intro"),
            (120_000, "Fight Scene"),
        ]

        # Update & delete
        assert db.update_bookmark_label(b1.id, "Cold Open") is True
        assert db.get_bookmarks(1)[0].label == "Cold Open"
        assert db.delete_bookmark(b2.id) is True
        assert len(db.get_bookmarks(1)) == 1

        # SeekSlider pins & hover tooltip near bookmark
        slider = SeekSlider(thumbs_dir=tmp_path)
        qtbot.addWidget(slider)
        slider.resize(300, 20)
        slider.set_duration(100.0)
        slider.set_bookmarks(db.get_bookmarks(1))
        assert len(slider.bookmarks) == 1
        # Paint runs without error with chapters + bookmarks
        slider.show()
        slider.repaint()
        near_x = slider._time_to_x(30.0)
        assert near_x is not None
        assert slider.bookmark_near_x(near_x) is not None
        slider._update_hover_preview(near_x)
        assert "Cold Open" in slider.toolTip()
        slider.hide_preview()
        slider.close()

        # Clear all & cascade delete with video
        assert db.clear_bookmarks(1) == 1
        assert db.get_bookmarks(1) == []
        db.add_bookmark(1, 45_000, "Cascade")
        db.delete_video_record(1)
        assert db.get_bookmarks(1) == []
    finally:
        db.close()


# ------------------------------------------------------------------
# 4. One-Click Dialogue / Loudness Normalization + EQ Coexistence
# ------------------------------------------------------------------
def test_dynaudnorm_and_eq_coexistence_real_libmpv(qtbot, tmp_path: Path) -> None:
    src_wav = tmp_path / "tone.wav"
    ffmpeg = find_media_tool("ffmpeg.exe")
    assert ffmpeg is not None
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.5",
            "-c:a",
            "pcm_s16le",
            "-ac",
            "2",
            str(src_wav),
        ],
        check=True,
    )

    import mpv  # noqa: PLC0415

    logs: list[str] = []

    def _log_handler(level: str, component: str, message: str) -> None:
        if level in ("fatal", "error", "warn"):
            txt = message.strip()
            if txt:
                logs.append(f"[{level}/{component}] {txt}")

    ctrl = MpvController()
    player = mpv.MPV(
        vo="null",
        ao="null",
        volume_max=200,
        log_handler=_log_handler,
        loglevel="warn",
    )
    ctrl._mpv = player
    try:
        # Set volume boost (150%), audio delay (+150ms), and legacy @mx_eq sentinel
        ctrl.set_volume(150.0)
        ctrl.set_audio_delay_ms(150, show_osd=False)
        player.command("af", "add", "@mx_eq:lavfi=[anull]")

        # Enable @velo_eq (Bass Boost) + @velo_norm (dynaudnorm=f=150:g=15)
        eq = AudioEqualizer.from_preset("Bass Boost")
        ctrl.set_audio_equalizer(eq, show_osd=False)
        ctrl.set_audio_normalize(True, show_osd=False)

        labels = [item.get("label") for item in (player.af or []) if isinstance(item, dict)]
        assert EQ_FILTER_LABEL in labels
        assert NORM_FILTER_LABEL in labels
        assert "mx_eq" in labels
        assert NORM_FILTER_ENTRY == "@velo_norm:lavfi=[dynaudnorm=f=150:g=15]"
        assert abs(float(player.volume) - 150.0) < 0.1
        assert abs(float(player.audio_delay) - 0.15) < 0.005

        # Turning normalize OFF removes ONLY @velo_norm
        ctrl.set_audio_normalize(False, show_osd=False)
        labels_after = [item.get("label") for item in (player.af or []) if isinstance(item, dict)]
        assert NORM_FILTER_LABEL not in labels_after
        assert EQ_FILTER_LABEL in labels_after
        assert "mx_eq" in labels_after
        assert abs(float(player.volume) - 150.0) < 0.1
        assert abs(float(player.audio_delay) - 0.15) < 0.005

        # Play audio briefly with BOTH filters enabled to verify zero libmpv warnings/errors
        ctrl.set_audio_normalize(True, show_osd=False)
        player.play(str(src_wav))
        player.wait_for_playback()
        assert logs == [], f"Unexpected libmpv warnings/errors: {logs}"

        # Disabling EQ removes ONLY @velo_eq while keeping @velo_norm
        ctrl.set_audio_equalizer(eq.with_enabled(False), show_osd=False)
        labels_eq_off = [item.get("label") for item in (player.af or []) if isinstance(item, dict)]
        assert EQ_FILTER_LABEL not in labels_eq_off
        assert NORM_FILTER_LABEL in labels_eq_off
        assert "mx_eq" in labels_eq_off
    finally:
        ctrl._mpv = None
        player.terminate()

    # Persistence + Popup toggle check
    db = LibraryDatabase(db_path=tmp_path / "norm_persist.db")
    try:
        assert load_audio_normalize(db) is False
        save_audio_normalize(db, True)
        save_audio_equalizer(db, AudioEqualizer.from_preset("Cinema"))
        assert load_audio_normalize(db) is True
        assert load_audio_equalizer(db).preset_name == "Cinema"
    finally:
        db.close()

    host = QLineEdit()
    qtbot.addWidget(host)
    popup = AudioEqualizerPopup(host, initial_normalize=False)
    qtbot.addWidget(popup)
    toggled: list[bool] = []
    popup.normalize_toggled.connect(toggled.append)
    popup.normalize_btn.click()
    assert toggled == [True]
    assert popup.normalize_btn.isChecked() is True
    popup.close()


# ------------------------------------------------------------------
# 5. Per-Folder Language & Speed Restoration
# ------------------------------------------------------------------
def test_per_folder_language_and_speed_restoration(
    qtbot, tmp_path: Path, media_bundle: dict[str, Path]
) -> None:
    # ISO 639-1 / 639-2 alias matching
    sample_audio = [
        {"id": 1, "type": "audio", "lang": "eng"},
        {"id": 2, "type": "audio", "lang": "jpn"},
    ]
    assert find_matching_track_id(sample_audio, "ja") == 2
    assert find_matching_track_id(sample_audio, "jpn") == 2
    assert find_matching_track_id(sample_audio, "en") == 1
    assert find_matching_track_id(sample_audio, "fra") is None
    assert find_matching_track_id(sample_audio, "off") is None

    db_path = tmp_path / "prefs.db"
    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()
    ep1 = media_bundle["multi_mkv"]  # 2 audio (eng, jpn), 2 embedded subs (eng, spa) + external eng.srt
    ep2 = media_bundle["ep02_mkv"]

    win = MainWindow(db_path=db_path, thumbs_dir=thumbs_dir)
    qtbot.addWidget(win)
    win.show()
    try:
        v1 = win.db.register_external_video(str(ep1))
        v2 = win.db.register_external_video(str(ep2))
        assert v1 is not None and v2 is not None
        assert v1.folder_id == v2.folder_id

        # Play ep1 and change audio to jpn, sub to spa, speed to 1.5x
        win.play_file(str(ep1), start_seconds=0.0)
        _wait_until(qtbot, lambda: len(win.player_view.controller.audio_tracks) >= 2)
        jpn_aid = find_matching_track_id(win.player_view.controller.audio_tracks, "jpn")
        spa_sid = find_matching_track_id(win.player_view.controller.sub_tracks, "spa")
        assert jpn_aid is not None and spa_sid is not None

        win.player_view.controller.set_audio_track(jpn_aid, user_initiated=True, show_osd=False)
        win.player_view.controller.set_sub_track(spa_sid, user_initiated=True, show_osd=False)
        win.player_view.controller.set_speed(1.5, show_osd=False, user_initiated=True)

        assert win.db.get_folder_playback_prefs(v1.folder_id) == ("jpn", "spa", 1.5)

        # Open another video in same folder -> speed restores to 1.5x
        win.play_file(str(ep2), start_seconds=0.0)
        _wait_until(qtbot, lambda: win.player_view.controller.duration >= 5.0)
        assert abs(win.player_view.controller.speed - 1.5) < 0.01

        # Re-open ep1 -> audio jpn, sub spa, speed 1.5x auto-selected!
        win.play_file(str(ep1), start_seconds=0.0)
        _wait_until(
            qtbot,
            lambda: (
                win.player_view.controller.active_audio_id == jpn_aid
                and win.player_view.controller.active_sub_id == spa_sid
            ),
        )
        assert abs(win.player_view.controller.speed - 1.5) < 0.01

        # Disable remember_folder_playback_prefs via Settings -> changes stop saving
        win.db.set_setting(REMEMBER_FOLDER_PREFS_SETTING_KEY, "0")
        win._remember_folder_prefs = False
        win.player_view.controller.set_speed(0.75, show_osd=False, user_initiated=True)
        assert win.db.get_folder_playback_prefs(v1.folder_id)[2] == 1.5
    finally:
        win.close()


# ------------------------------------------------------------------
# 6. Stats for Nerds Overlay (I key) Lifecycle & Non-Topmost Win32 Z-Order
# ------------------------------------------------------------------
def test_stats_for_nerds_overlay_lifecycle(
    qtbot, tmp_path: Path, media_bundle: dict[str, Path]
) -> None:
    db_path = tmp_path / "stats.db"
    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()
    video = media_bundle["ep02_mkv"]

    win = MainWindow(db_path=db_path, thumbs_dir=thumbs_dir)
    qtbot.addWidget(win)
    win.show()
    try:
        win.db.register_external_video(str(video))
        win.play_file(str(video), start_seconds=0.0)
        _wait_until(qtbot, lambda: win.player_view.controller.duration >= 5.0)

        overlay = win.player_view._stats_overlay
        assert isinstance(overlay, StatsOverlay)
        assert overlay.refresh_timer.interval() == STATS_REFRESH_MS
        assert not overlay.isVisible()
        assert not overlay.refresh_timer.isActive()

        # Press I (toggle on)
        win._on_toggle_stats_hud()
        assert win.player_view.stats_overlay_visible is True
        assert overlay.isVisible()
        assert overlay.refresh_timer.isActive()
        assert overlay.windowFlags() & Qt.WindowType.Tool
        assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
        assert not is_hwnd_topmost(int(overlay.winId()))

        # Displays real video telemetry & refreshes at ~2 Hz
        before = overlay.refresh_count
        qtbot.wait(STATS_REFRESH_MS + 180)
        assert overlay.refresh_count >= before + 1
        assert "1280" in overlay.row_text("resolution")
        assert "720" in overlay.row_text("resolution")
        assert overlay.row_text("video_codec") not in ("", "—")
        assert overlay.row_text("audio") not in ("", "—")

        # Toggle off stops timer
        win._on_toggle_stats_hud()
        assert not overlay.isVisible()
        assert not overlay.refresh_timer.isActive()

        # Show again, then leave Player View -> auto-hides & stops timer
        win._on_toggle_stats_hud()
        assert overlay.isVisible()
        win.show_library_view()
        assert not overlay.isVisible()
        assert not overlay.refresh_timer.isActive()

        # Return to Player View, show Stats, minimize -> auto-hides & stops timer
        win.show_player_view()
        win._on_toggle_stats_hud()
        assert overlay.isVisible()
        win.showMinimized()
        _wait_until(qtbot, lambda: not overlay.isVisible(), timeout_ms=2000)
        assert not overlay.refresh_timer.isActive()
        win.showNormal()
    finally:
        win.close()


def test_stats_overlay_hdr_and_filters_formatting(qtbot) -> None:
    host = QLineEdit()
    qtbot.addWidget(host)
    sample = {
        "initialized": True,
        "video_codec": "hevc",
        "width": 3840,
        "height": 2160,
        "fps": 23.976,
        "video_bitrate": 24_500_000,
        "dropped_frames": 2,
        "decoder_dropped_frames": 0,
        "hwdec_current": "d3d11va",
        "pixel_format": "p010",
        "color_space": "bt.2020",
        "hdr_status": "HDR10 (PQ)",
        "audio_codec": "eac3",
        "audio_channels": "5.1",
        "sample_rate": 48000,
        "audio_filters": ["@velo_eq", "@velo_norm"],
    }
    hud = StatsOverlay(host, lambda: sample)
    qtbot.addWidget(hud)
    hud.refresh()
    assert hud.row_text("video_codec") == "hevc"
    assert hud.row_text("resolution") == "3840 × 2160"
    assert hud.row_text("fps") == "23.976"
    assert hud.row_text("bitrate") == "24.50 Mbps"
    assert hud.row_text("dropped") == "2 (dec: 0)"
    assert hud.row_text("hwdec") == "d3d11va"
    assert hud.row_text("pix_color") == "p010 / bt.2020"
    assert hud.row_text("hdr") == "HDR10 (PQ)"
    assert "eac3" in hud.row_text("audio") and "48 kHz" in hud.row_text("audio")
    assert hud.row_text("af") == "@velo_eq, @velo_norm"
    hud.close()
