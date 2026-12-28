"""Targeted unit tests for VeloPlay v1.0 Phase 3 features:
- Theme & accent preset QSS generation and persistence
- Shortcut presets (VLC / YouTube / mpv), remapping, and conflict detection
- Portable mode path resolution & JSON watch-history export/import round-trip
- Optional GitHub update checker version comparison and offline/404 handling
"""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QScrollArea

from src.config import (
    APP_VERSION,
    GITHUB_REPO,
    get_app_data_dir,
    is_portable_mode,
)
from src.database.backup import export_watch_history, import_watch_history
from src.database.db import LibraryDatabase
from src.player.shortcuts import (
    SHORTCUT_ACTIONS,
    SHORTCUT_PRESETS,
    ShortcutsDialog,
    find_shortcut_conflicts,
    load_shortcut_config,
    resolve_shortcuts,
    save_shortcut_config,
)
from src.theme import (
    ACCENT_PRESETS,
    BASE_THEMES,
    apply_app_theme,
    build_app_qss,
    get_theme_tokens,
    load_theme_settings,
    save_theme_settings,
)
from src.ui.library_view import LibraryView
from src.ui.subtitle_dialogs import SettingsDialog
from src.update_checker import (
    CHECK_UPDATES_SETTING_KEY,
    UpdateInfo,
    check_github_latest_release,
    is_newer_version,
    parse_semver,
)


def test_theme_and_accent_qss_generation_and_persistence(tmp_path: Path) -> None:
    assert set(BASE_THEMES.keys()) == {"dark_slate", "amoled"}
    assert set(ACCENT_PRESETS.keys()) == {"blue", "emerald", "violet", "amber"}

    qss_default = build_app_qss("dark_slate", "blue")
    assert "#121418" in qss_default
    assert "#0078D4" in qss_default
    assert "#00C2FF" in qss_default

    qss_amoled_emerald = build_app_qss("amoled", "emerald")
    assert "#000000" in qss_amoled_emerald
    assert "#111318" in qss_amoled_emerald
    assert "#10B981" in qss_amoled_emerald

    assert "#8B5CF6" in build_app_qss("dark_slate", "violet")
    assert "#F59E0B" in build_app_qss("amoled", "amber")

    # Invalid IDs fall back gracefully
    assert "#121418" in build_app_qss("unknown", "unknown")

    db = LibraryDatabase(db_path=tmp_path / "theme.db")
    try:
        assert load_theme_settings(db) == ("dark_slate", "blue")
        save_theme_settings(db, "amoled", "violet")
        assert load_theme_settings(db) == ("amoled", "violet")

        app = QApplication.instance()
        tokens = apply_app_theme(app, "amoled", "violet")
        assert tokens["theme_id"] == "amoled"
        assert tokens["accent"] == "#8B5CF6"
        assert get_theme_tokens()["accent"] == "#8B5CF6"
        # Restore default tokens for subsequent tests
        apply_app_theme(app, "dark_slate", "blue")
    finally:
        db.close()


def test_shortcut_presets_remapping_and_conflicts(qtbot, tmp_path: Path) -> None:
    assert set(SHORTCUT_PRESETS.keys()) == {"vlc", "youtube", "mpv"}
    action_ids = {a.id for a in SHORTCUT_ACTIONS}
    assert "skip_intro" not in action_ids
    assert "skip_intro_fallback" not in action_ids
    assert {"night_mode", "cycle_aspect", "cycle_audio", "toggle_stats", "pip", "fullscreen"} <= action_ids

    assert resolve_shortcuts("youtube")["play_pause"] == "K"
    assert resolve_shortcuts("youtube")["seek_back"] == "J"
    assert resolve_shortcuts("youtube")["seek_forward"] == "L"
    assert resolve_shortcuts("mpv")["volume_down"] == "9"
    assert resolve_shortcuts("mpv")["volume_up"] == "0"
    assert resolve_shortcuts("mpv")["cycle_audio"] == "#"
    assert resolve_shortcuts("mpv")["cycle_sub"] == "J"

    # Custom override merges cleanly & conflicts detect duplicates (case-insensitive)
    custom = resolve_shortcuts("vlc", {"night_mode": "m"})
    assert custom["night_mode"] == "M"
    conflicts = find_shortcut_conflicts(custom)
    assert "m" in conflicts
    assert set(conflicts["m"]) == {"mute", "night_mode"}

    # SQLite round-trip & ShortcutsDialog UI
    db = LibraryDatabase(db_path=tmp_path / "sc.db")
    try:
        save_shortcut_config(db, "youtube", {"night_mode": "Shift+N", "cycle_aspect": "Q"})
        preset, overrides = load_shortcut_config(db)
        assert preset == "youtube"
        assert overrides["cycle_aspect"] == "Q"

        dlg = ShortcutsDialog(db)
        qtbot.addWidget(dlg)
        # Switch preset to mpv and create a duplicate conflict
        mpv_idx = dlg.preset_combo.findData("mpv")
        dlg.preset_combo.setCurrentIndex(mpv_idx)
        dlg._edits["night_mode"].setKeySequence(QKeySequence("M"))
        assert dlg.conflict_banner.isHidden() is False
        # Reset clears conflict
        dlg._on_reset_to_preset()
        assert dlg.conflict_banner.isHidden() is True
        dlg._save_and_accept()
        assert load_shortcut_config(db)[0] == "mpv"
    finally:
        db.close()


def test_portable_mode_path_resolution(tmp_path: Path) -> None:
    app_dir = tmp_path / "VeloPlayPortable"
    app_dir.mkdir()

    assert is_portable_mode(app_dir) is False

    # portable.flag activates ./data/
    flag = app_dir / "portable.flag"
    flag.write_text("", encoding="utf-8")
    assert is_portable_mode(app_dir) is True
    assert get_app_data_dir(app_dir) == app_dir / "data"
    assert (app_dir / "data").is_dir()

    # portable.txt also activates ./data/
    flag.unlink()
    assert is_portable_mode(app_dir) is False
    (app_dir / "portable.txt").write_text("portable", encoding="utf-8")
    assert is_portable_mode(app_dir) is True
    assert get_app_data_dir(app_dir) == app_dir / "data"


def test_watch_history_json_export_import_round_trip(tmp_path: Path) -> None:
    src_db = LibraryDatabase(db_path=tmp_path / "src.db")
    dst_db = LibraryDatabase(db_path=tmp_path / "dst.db")
    try:
        # Prepare source library
        src_root = tmp_path / "src_media"
        s1 = src_root / "ShowOne"
        s1.mkdir(parents=True)
        ep1 = s1 / "ShowOne - S01E01.mkv"
        ep2 = s1 / "ShowOne - S01E02.mkv"
        ep1.write_bytes(b"a" * 1024)
        ep2.write_bytes(b"b" * 2048)

        src_db.add_root_folder(str(src_root))
        v1 = src_db.register_external_video(str(ep1))
        v2 = src_db.register_external_video(str(ep2))
        assert v1 and v2
        src_db.on_metadata_ready(v1.path, 120_000, 1920, 1080, 1024)
        src_db.on_metadata_ready(v2.path, 120_000, 1920, 1080, 2048)
        src_db.on_playback_progress(v1.path, 45_000, 120_000)
        src_db.on_playback_progress(v2.path, 118_000, 120_000)
        src_db.on_audio_delay_changed(v1.path, 150)
        src_db.on_sub_delay_changed(v1.path, -100)
        src_db.set_folder_pinned(v1.folder_id, True)
        src_db.set_folder_audio_lang(v1.folder_id, "jpn")
        src_db.set_folder_sub_lang(v1.folder_id, "eng")
        src_db.set_folder_speed(v1.folder_id, 1.25)
        src_db.add_bookmark(v1.id, 30_000, "Cool scene")
        src_db.add_to_watch_later(v1.id)

        out_json = tmp_path / "backup.json"
        payload = export_watch_history(src_db, out_json)
        assert payload["schema_version"] == 1
        assert len(payload["videos"]) == 2
        assert len(payload["bookmarks"]) == 1
        assert len(payload["watch_later"]) == 1

        # Prepare destination library:
        # - ep1 moved to a different path (tests filename + file_size fallback!)
        # - unrelated ep3 already present with progress (must NOT be wiped!)
        dst_root = tmp_path / "dst_media"
        moved_dir = dst_root / "MovedShow"
        moved_dir.mkdir(parents=True)
        ep1_moved = moved_dir / "ShowOne - S01E01.mkv"
        ep3 = moved_dir / "Unrelated.mkv"
        ep1_moved.write_bytes(b"a" * 1024)
        ep3.write_bytes(b"c" * 3072)

        dst_db.add_root_folder(str(dst_root))
        dv1 = dst_db.register_external_video(str(ep1_moved))
        dv3 = dst_db.register_external_video(str(ep3))
        assert dv1 and dv3
        dst_db.on_metadata_ready(dv1.path, 120_000, 1920, 1080, 1024)
        dst_db.on_metadata_ready(dv3.path, 90_000, 1280, 720, 3072)
        dst_db.on_playback_progress(dv3.path, 22_000, 90_000)

        res = import_watch_history(dst_db, out_json)
        assert res["videos_updated"] == 1  # ep1 matched via filename+size fallback
        assert res["bookmarks_added"] == 1
        assert res["queue_added"] == 1

        got_v1 = dst_db.get_video_by_id(dv1.id)
        got_v3 = dst_db.get_video_by_id(dv3.id)
        assert got_v1 is not None and got_v1.last_position_ms == 45_000
        assert got_v1.audio_delay_ms == 150
        assert got_v1.sub_delay_ms == -100
        assert len(dst_db.get_bookmarks(dv1.id)) == 1
        assert dst_db.get_watch_later_count() == 1
        # Unrelated video progress untouched
        assert got_v3 is not None and got_v3.last_position_ms == 22_000
    finally:
        src_db.close()
        dst_db.close()


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._buf = io.BytesIO(body)
        self.status = status

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_github_update_checker_semver_and_mocked_responses(qtbot, tmp_path: Path) -> None:
    assert APP_VERSION == "1.0.0"
    assert GITHUB_REPO == "mohamed-hamdy83/VeloPlay"

    assert parse_semver("v1.2.3") == (1, 2, 3)
    assert parse_semver("2.0.0-beta.1") == (2, 0, 0)
    assert is_newer_version("v1.0.1", "1.0.0") is True
    assert is_newer_version("v1.0.0", "1.0.0") is False
    assert is_newer_version("v0.9.9", "1.0.0") is False

    # Newer release available
    newer_body = json.dumps(
        {
            "tag_name": "v1.2.0",
            "name": "VeloPlay 1.2.0",
            "html_url": "https://github.com/mohamed-hamdy83/VeloPlay/releases/tag/v1.2.0",
            "body": "Notes",
        }
    ).encode("utf-8")
    info = check_github_latest_release(
        current_version="1.0.0",
        opener=lambda _req, timeout=6.0: _FakeResp(newer_body, 200),
    )
    assert info is not None
    assert info.is_update_available is True
    assert info.latest_version == "1.2.0"

    # Same version -> no update
    same_body = json.dumps({"tag_name": "v1.0.0", "html_url": "https://example.com"}).encode("utf-8")
    info_same = check_github_latest_release(
        current_version="1.0.0",
        opener=lambda _req, timeout=6.0: _FakeResp(same_body, 200),
    )
    assert info_same is not None and info_same.is_update_available is False

    # HTTP 404 -> fails silently (returns None)
    def _raise_404(_req, timeout=6.0):
        raise urllib.error.HTTPError("https://api.github.com", 404, "Not Found", None, None)

    assert check_github_latest_release(opener=_raise_404) is None

    # Offline / timeout -> fails silently (returns None)
    def _raise_offline(_req, timeout=6.0):
        raise urllib.error.URLError("offline")

    assert check_github_latest_release(opener=_raise_offline) is None

    # LibraryView shows update dot & menu item inside "⋮" without cluttering header
    db = LibraryDatabase(db_path=tmp_path / "upd.db")
    try:
        lib = LibraryView(db)
        qtbot.addWidget(lib)
        lib.set_available_update(info)
        assert lib.more_btn.has_badge_dot is True
        labels = [a.text() for a in lib._build_more_menu().actions() if a.text()]
        assert any("Update Available (v1.2.0)" in t for t in labels)

        # SettingsDialog persists update toggle and theme/accent
        live_calls: list[tuple[str, str]] = []
        with patch("src.config.is_portable_mode", return_value=True):
            dlg = SettingsDialog(
                db=db,
                on_theme_changed=lambda t, a: live_calls.append((t, a)),
            )
            qtbot.addWidget(dlg)
            assert dlg.portable_badge.isHidden() is False
            dlg.theme_combo.setCurrentIndex(dlg.theme_combo.findData("amoled"))
            dlg.accent_combo.setCurrentIndex(dlg.accent_combo.findData("emerald"))
            assert ("amoled", "emerald") in live_calls
            dlg.check_updates_cb.setChecked(False)
            dlg._save_and_accept()
        assert load_theme_settings(db) == ("amoled", "emerald")
        assert db.get_setting(CHECK_UPDATES_SETTING_KEY) == "0"
    finally:
        db.close()


def test_settings_dialog_opens_without_horizontal_clipping(qtbot, tmp_path: Path) -> None:
    db = LibraryDatabase(db_path=tmp_path / "settings_size.db")
    try:
        with patch("src.config.is_portable_mode", return_value=True):
            dlg = SettingsDialog(
                db=db,
                on_open_subtitle_style=lambda: None,
                on_theme_changed=lambda _t, _a: None,
                on_open_shortcuts=lambda: None,
                on_check_updates=lambda: None,
            )
            qtbot.addWidget(dlg)
            dlg.show()
            QApplication.processEvents()

            scroll = dlg.findChild(QScrollArea)
            assert scroll is not None
            assert scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff

            host = scroll.widget()
            assert host is not None
            viewport = scroll.viewport()
            vsb = scroll.verticalScrollBar()

            # Inner content must fit inside the viewport on initial open (before any manual resize).
            assert viewport.width() >= host.minimumSizeHint().width()
            assert viewport.width() >= host.width()
            if vsb.isVisible():
                assert scroll.width() >= host.minimumSizeHint().width() + vsb.width()

            # Right-edge action widgets must not extend past the viewport right boundary.
            for widget in (
                dlg.show_key_btn,
                dlg.shortcuts_btn,
                dlg.portable_badge,
                dlg.check_updates_btn,
            ):
                right_x = widget.mapTo(viewport, QPoint(widget.width() - 1, 0)).x()
                assert right_x < viewport.width(), (
                    f"{widget!r} right edge {right_x} clipped by viewport width {viewport.width()}"
                )

            # Dialog must remain manually resizable and fit within available screen geometry.
            assert dlg.minimumWidth() < dlg.maximumWidth()
            assert dlg.minimumHeight() < dlg.maximumHeight()
            screen = dlg.screen() or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                assert dlg.width() <= avail.width()
                assert dlg.height() <= avail.height()

            dlg.close()
    finally:
        db.close()
