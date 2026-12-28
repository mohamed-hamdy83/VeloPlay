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
    assert APP_VERSION == "1.1.0"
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


class _FakeVelopackAsset:
    def __init__(self, version: str, size: int = 1024, notes: str = "Bug fixes") -> None:
        self.Version = version
        self.Size = size
        self.NotesMarkdown = notes


class _FakeVelopackUpdateInfo:
    def __init__(
        self,
        version: str,
        *,
        full_size: int = 50_000_000,
        deltas: list[_FakeVelopackAsset] | None = None,
        is_downgrade: bool = False,
        notes: str = "Release notes",
    ) -> None:
        self.TargetFullRelease = _FakeVelopackAsset(version, size=full_size, notes=notes)
        self.DeltasToTarget = deltas or []
        self.IsDowngrade = is_downgrade


class _FakeVelopackManager:
    def __init__(
        self,
        *,
        current_version: str = "1.1.0",
        is_portable: bool = False,
        pending: object | None = None,
        check_exc: Exception | None = None,
        download_exc: Exception | None = None,
        apply_exc: Exception | None = None,
        progress_steps: tuple[int, ...] = (0, 45, 100, 120),
    ) -> None:
        self._current_version = current_version
        self._is_portable = is_portable
        self._pending = pending
        self._check_exc = check_exc
        self._download_exc = download_exc
        self._apply_exc = apply_exc
        self._progress_steps = progress_steps
        self.check_calls = 0
        self.downloaded: list[object] = []
        self.applied: list[object] = []

    def get_current_version(self) -> str:
        return self._current_version

    def get_is_portable(self) -> bool:
        return self._is_portable

    def check_for_updates(self):
        self.check_calls += 1
        if self._check_exc is not None:
            raise self._check_exc
        return self._pending

    def download_updates(self, update_info, progress_callback=None) -> None:
        if self._download_exc is not None:
            raise self._download_exc
        if progress_callback is not None:
            for pct in self._progress_steps:
                progress_callback(pct)
        self.downloaded.append(update_info)

    def apply_updates_and_restart(self, update_info) -> None:
        if self._apply_exc is not None:
            raise self._apply_exc
        self.applied.append(update_info)


def test_velopack_update_flow_download_and_apply(qtbot) -> None:
    from src.update_checker import (
        UpdateDownloadWorker,
        apply_velopack_update,
        check_for_updates,
        download_velopack_update,
    )

    vp_update = _FakeVelopackUpdateInfo(
        "1.2.0",
        full_size=80_000_000,
        deltas=[_FakeVelopackAsset("1.2.0", size=2_500_000)],
        notes="Delta update available",
    )
    mgr = _FakeVelopackManager(current_version="1.1.0", pending=vp_update)

    info = check_for_updates(
        portable_check=lambda: False,
        source_factory=lambda url: f"src:{url}",
        manager_factory=lambda _src: mgr,
    )
    assert info is not None
    assert info.source == "velopack"
    assert info.can_in_app_update is True
    assert info.is_update_available is True
    assert info.current_version == "1.1.0"
    assert info.latest_version == "1.2.0"
    assert info.package_size == 2_500_000
    assert info.velopack_update is vp_update
    assert mgr.check_calls == 1

    # Progress values are clamped to 0..100
    seen_pct: list[int] = []
    assert download_velopack_update(info, progress_callback=seen_pct.append) is True
    assert seen_pct == [0, 45, 100, 100]
    assert mgr.downloaded == [vp_update]

    # Worker emits progress and success off the UI thread
    worker_pct: list[int] = []
    worker_result: list[tuple[bool, str]] = []
    worker = UpdateDownloadWorker(info)
    worker.progress.connect(worker_pct.append)
    worker.download_finished.connect(lambda ok, _info, err: worker_result.append((ok, err)))
    with qtbot.waitSignal(worker.download_finished, timeout=5000):
        worker.start()
    worker.wait(2000)
    assert worker_pct == [0, 45, 100, 100]
    assert worker_result == [(True, "")]

    # Apply calls Velopack's apply_updates_and_restart
    assert apply_velopack_update(info) is True
    assert mgr.applied == [vp_update]

    # Up-to-date Velopack response returns is_update_available=False
    up_to_date_mgr = _FakeVelopackManager(current_version="1.1.0", pending=None)
    same = check_for_updates(
        portable_check=lambda: False,
        source_factory=lambda url: url,
        manager_factory=lambda _src: up_to_date_mgr,
    )
    assert same is not None
    assert same.source == "velopack"
    assert same.is_update_available is False
    assert same.can_in_app_update is False


def test_velopack_portable_dev_and_error_fallbacks(qtbot) -> None:
    from src.update_checker import UpdateDownloadWorker, apply_velopack_update, check_for_updates

    gh_body = json.dumps(
        {
            "tag_name": "v1.3.0",
            "name": "VeloPlay 1.3.0",
            "html_url": "https://github.com/mohamed-hamdy83/VeloPlay/releases/tag/v1.3.0",
        }
    ).encode("utf-8")

    # 1. Portable flag skips Velopack completely and uses GitHub Releases notify-and-link
    mgr_calls = 0

    def _should_not_create_mgr(_src):
        nonlocal mgr_calls
        mgr_calls += 1
        return _FakeVelopackManager()

    portable_info = check_for_updates(
        current_version="1.1.0",
        portable_check=lambda: True,
        source_factory=lambda url: url,
        manager_factory=_should_not_create_mgr,
        opener=lambda _req, timeout=6.0: _FakeResp(gh_body, 200),
    )
    assert mgr_calls == 0
    assert portable_info is not None
    assert portable_info.source == "github"
    assert portable_info.can_in_app_update is False
    assert portable_info.is_update_available is True
    assert portable_info.latest_version == "1.3.0"

    # 2. Velopack reporting portable also falls back to GitHub Releases
    vp_portable_mgr = _FakeVelopackManager(is_portable=True)
    vp_portable_info = check_for_updates(
        current_version="1.1.0",
        portable_check=lambda: False,
        source_factory=lambda url: url,
        manager_factory=lambda _src: vp_portable_mgr,
        opener=lambda _req, timeout=6.0: _FakeResp(gh_body, 200),
    )
    assert vp_portable_mgr.check_calls == 0
    assert vp_portable_info is not None and vp_portable_info.source == "github"

    # 3. Dev mode / uninstalled (UpdateManager raises) falls back cleanly
    def _raise_not_installed(_src):
        raise RuntimeError("This application is not properly installed")

    dev_info = check_for_updates(
        current_version="1.1.0",
        portable_check=lambda: False,
        source_factory=lambda url: url,
        manager_factory=_raise_not_installed,
        opener=lambda _req, timeout=6.0: _FakeResp(gh_body, 200),
    )
    assert dev_info is not None and dev_info.source == "github" and dev_info.is_update_available is True

    # 4. Velopack API error + offline fallback returns None without crashing
    err_mgr = _FakeVelopackManager(check_exc=RuntimeError("network down"))

    def _raise_offline(_req, timeout=6.0):
        raise urllib.error.URLError("offline")

    assert (
        check_for_updates(
            current_version="1.1.0",
            portable_check=lambda: False,
            source_factory=lambda url: url,
            manager_factory=lambda _src: err_mgr,
            opener=_raise_offline,
        )
        is None
    )

    # 5. Download/apply error paths report cleanly
    failing_mgr = _FakeVelopackManager(
        current_version="1.1.0",
        pending=_FakeVelopackUpdateInfo("1.2.0"),
        download_exc=RuntimeError("disk full"),
        apply_exc=RuntimeError("updater launch failed"),
    )
    fail_info = check_for_updates(
        portable_check=lambda: False,
        source_factory=lambda url: url,
        manager_factory=lambda _src: failing_mgr,
    )
    assert fail_info is not None
    dl_results: list[tuple[bool, str]] = []
    worker = UpdateDownloadWorker(fail_info)
    worker.download_finished.connect(lambda ok, _info, err: dl_results.append((ok, err)))
    with qtbot.waitSignal(worker.download_finished, timeout=5000):
        worker.start()
    worker.wait(2000)
    assert len(dl_results) == 1 and dl_results[0][0] is False and "disk full" in dl_results[0][1]
    assert apply_velopack_update(fail_info) is False


def test_build_py_velopack_packaging_and_exclusions(tmp_path: Path) -> None:
    import build as build_mod

    assert "velopack" in build_mod.HIDDEN_IMPORTS
    assert build_mod.VELOPACK_PACK_ID == "VeloPlay"

    # Forbidden paths inside dist/VeloPlay
    for rel in (
        "Setup.exe",
        "Update.exe",
        "subdir/Update.exe",
        "portable.flag",
        "portable.txt",
        "data/library.db",
        "docs/guide.md",
        "tests/test_x.py",
        "cache/app.log",
        "library.db",
    ):
        assert build_mod._is_forbidden_rel_path(Path(rel)) is True, f"Expected forbidden: {rel}"

    assert build_mod._is_forbidden_rel_path(Path("portable.flag"), allow_portable_flag=True) is False
    assert build_mod._is_forbidden_rel_path(Path("VeloPlay.exe")) is False

    # Construct a minimal mock bundle dir and verify _validate_bundle_dir checks velopack*.pyd + forbidden files
    bundle = tmp_path / "VeloPlay"
    for rel in (
        "VeloPlay.exe",
        "_internal/bin/libmpv-2.dll",
        "_internal/bin/ffmpeg.exe",
        "_internal/bin/ffprobe.exe",
        "_internal/assets/icon.ico",
        "_internal/assets/icon.png",
        "LICENSE",
        "README.md",
        "THIRD_PARTY_NOTICES.txt",
    ):
        p = bundle / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"ok")

    # Missing velopack extension must fail validation
    try:
        build_mod._validate_bundle_dir(bundle)
        raise AssertionError("Expected FileNotFoundError for missing velopack*.pyd")
    except FileNotFoundError:
        pass

    ext = bundle / "_internal" / "velopack" / "velopack.pyd"
    ext.parent.mkdir(parents=True, exist_ok=True)
    ext.write_bytes(b"pyd")
    build_mod._validate_bundle_dir(bundle)

    # Leaked Update.exe must fail validation
    leaked = bundle / "Update.exe"
    leaked.write_bytes(b"bad")
    try:
        build_mod._validate_bundle_dir(bundle)
        raise AssertionError("Expected RuntimeError for leaked Update.exe")
    except RuntimeError:
        pass
    leaked.unlink()

    # vpk pack & download command generation
    vpk_exe = Path(r"C:\tools\vpk.exe")
    notes = tmp_path / "NOTES.md"
    notes.write_text("# Notes", encoding="utf-8")
    pack_cmd = build_mod.build_vpk_pack_command(vpk_exe, release_notes=notes)
    assert pack_cmd[0:2] == [str(vpk_exe), "pack"]
    assert "--packId" in pack_cmd and pack_cmd[pack_cmd.index("--packId") + 1] == "VeloPlay"
    assert "--packVersion" in pack_cmd and pack_cmd[pack_cmd.index("--packVersion") + 1] == APP_VERSION
    assert "--mainExe" in pack_cmd and pack_cmd[pack_cmd.index("--mainExe") + 1] == "VeloPlay.exe"
    assert "--packTitle" in pack_cmd and pack_cmd[pack_cmd.index("--packTitle") + 1] == "VeloPlay"
    assert "--outputDir" in pack_cmd and str(build_mod.VELOPACK_DIR) in pack_cmd
    assert "--noPortable" in pack_cmd
    assert "--releaseNotes" in pack_cmd and str(notes) in pack_cmd

    dl_cmd = build_mod.build_vpk_download_command(vpk_exe)
    assert dl_cmd[1:3] == ["download", "github"]
    assert "--repoUrl" in dl_cmd
    assert dl_cmd[dl_cmd.index("--repoUrl") + 1] == f"https://github.com/{GITHUB_REPO}"

    # Verify main.py calls velopack.App().run() inside __main__ before main()
    main_src = (Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
    main_guard = main_src.split('if __name__ == "__main__":', 1)[1]
    assert "velopack.App().run()" in main_guard
    assert main_guard.index("velopack.App().run()") < main_guard.index("main()")
    assert main_src.index("if __name__ == \"__main__\":") > main_src.index("def main(")
    # PySide6 imports must stay inside main() so Velopack hooks run before Qt init
    assert "from PySide6" not in main_src.split("def main(", 1)[0]


def test_update_downloaded_progress_dialog_close_and_cancel_regression(qtbot, tmp_path: Path) -> None:
    from PySide6.QtWidgets import QMessageBox, QProgressDialog

    from src.ui.main_window import MainWindow

    def _make_info() -> UpdateInfo:
        return UpdateInfo(
            current_version="1.1.0",
            latest_version="1.2.0",
            release_url="https://github.com/mohamed-hamdy83/VeloPlay/releases/tag/v1.2.0",
            release_name="VeloPlay v1.2.0",
            is_update_available=True,
            source="velopack",
            can_in_app_update=True,
            velopack_update=_FakeVelopackUpdateInfo("1.2.0"),
            velopack_manager=_FakeVelopackManager(current_version="1.1.0"),
        )

    def _make_dlg(win: MainWindow) -> QProgressDialog:
        dlg = QProgressDialog("Downloading VeloPlay v1.2.0…", "Cancel", 0, 100, win)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.canceled.connect(win._on_update_download_cancelled)
        dlg.show()
        return dlg

    win = MainWindow(db_path=tmp_path / "mw_upd.db", thumbs_dir=tmp_path / "thumbs")
    qtbot.addWidget(win)
    try:
        # Case 1: Normal completion — dlg.close() must NOT suppress "Restart to Update",
        # and accepting must flush playback resume progress before applying the update.
        info = _make_info()
        win._update_download_cancelled = False
        win._update_progress_dialog = _make_dlg(win)

        prompts: list[str] = []
        apply_order: list[str] = []

        def _fake_question(_parent, title, _text, *_args):
            prompts.append(title)
            return QMessageBox.StandardButton.Yes

        def _fake_save_progress():
            apply_order.append("save_progress")

        def _fake_apply(_info):
            apply_order.append("apply")
            return True

        with (
            patch("src.ui.main_window.QMessageBox.question", side_effect=_fake_question),
            patch.object(win.player_view, "save_current_progress", side_effect=_fake_save_progress),
            patch("src.update_checker.apply_velopack_update", side_effect=_fake_apply),
        ):
            win._on_update_downloaded(True, info, "")

        assert prompts == ["Restart to Update"]
        assert apply_order == ["save_progress", "apply"]
        assert win._update_download_cancelled is False
        assert win._update_progress_dialog is None

        # Case 2: User explicitly cancelled before completion — no "Restart to Update" prompt.
        info_cancelled = _make_info()
        win._update_download_cancelled = False
        win._update_progress_dialog = _make_dlg(win)
        win._on_update_download_cancelled()
        assert win._update_download_cancelled is True

        cancelled_prompts: list[str] = []
        applied_cancelled: list[object] = []

        with (
            patch(
                "src.ui.main_window.QMessageBox.question",
                side_effect=lambda _p, title, *_a: cancelled_prompts.append(title)
                or QMessageBox.StandardButton.Yes,
            ),
            patch(
                "src.update_checker.apply_velopack_update",
                side_effect=lambda i: applied_cancelled.append(i) or True,
            ),
        ):
            win._on_update_downloaded(True, info_cancelled, "")

        assert cancelled_prompts == []
        assert applied_cancelled == []
        assert win._update_download_cancelled is False
        assert win._update_progress_dialog is None

        # Case 3: Manual check while a canceled download worker is still finishing informs user.
        class _StillRunningWorker:
            def isRunning(self) -> bool:
                return True

        info_msgs: list[str] = []
        win._update_download_worker = _StillRunningWorker()
        with patch(
            "src.ui.main_window.QMessageBox.information",
            side_effect=lambda _p, title, text, *_a: info_msgs.append(f"{title}: {text}"),
        ):
            win.start_update_check(is_manual=True)
        win._update_download_worker = None
        assert len(info_msgs) == 1
        assert "finishing" in info_msgs[0].lower()
    finally:
        win.close()
