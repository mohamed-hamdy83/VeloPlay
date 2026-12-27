"""Group 5 (non-mpv) tests: OpenSubtitles mocked HTTP, moviehash, models, subtitle discovery, CLI."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.database.db import LibraryDatabase
from src.library.models import (
    VideoRecord,
    filter_display_badges,
    format_display_filename,
    format_media_filename,
)
from src.ui.library_cards import ContinueWatchingCard, VideoCard
from src.player.adjustments import (
    EQ_PRESET_NAMES,
    NIGHT_MODE_ADJUSTMENTS,
    AudioEqualizer,
    VideoAdjustments,
    load_audio_equalizer,
    load_video_adjustments,
    save_audio_equalizer,
    save_video_adjustments,
)
from src.player.subtitles import (
    SubtitleStyle,
    build_subtitle_save_path,
    discover_matching_subtitles,
    guess_subtitle_lang,
    load_subtitle_style,
    save_subtitle_style,
)
from src.services.opensubtitles import (
    DEFAULT_TIMEOUT,
    USER_AGENT,
    OpenSubtitlesClient,
    OpenSubtitlesError,
    clean_search_query,
    compute_moviehash,
    parse_episode_query,
)
from src.services.single_instance import resolve_cli_video_arg
from src.ui.subtitle_dialogs import OpenSubtitlesDialog, SettingsDialog


def _mock_response(status_code: int, json_body: dict | None = None, content: bytes = b"") -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.content = content
    if json_body is not None:
        resp.json.return_value = json_body
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


def test_subtitle_discovery_lang_and_styling_persistence(tmp_path: Path, media_bundle: dict[str, Path]) -> None:
    subs = discover_matching_subtitles(media_bundle["multi_mkv"])
    assert any(p.name == "multi_track.eng.srt" for p in subs)
    assert guess_subtitle_lang(media_bundle["multi_mkv"], subs[0]) == "eng"

    # Non-delimited suffix (e.g. 'multi_track' vs 'multi_track10.srt') shouldn't false-match
    other = media_bundle["multi_mkv"].with_name("multi_track10.srt")
    other.write_text("1\n00:00:00,000 --> 00:00:01,000\nNope\n", encoding="utf-8")
    try:
        names = [p.name for p in discover_matching_subtitles(media_bundle["multi_mkv"])]
        assert "multi_track10.srt" not in names
    finally:
        other.unlink(missing_ok=True)

    # SubtitleStyle persistence & mpv property mapping
    db = LibraryDatabase(db_path=tmp_path / "style.db")
    try:
        style = SubtitleStyle(
            font_family="Consolas",
            font_size=52,
            text_color="#ffe066",
            outline_size=3.5,
            shadow_offset=2.0,
            bg_box_opacity=60,
            margin_y=48,
            override_ass=True,
        )
        save_subtitle_style(db, style)
        loaded = load_subtitle_style(db)
        assert loaded == style.normalized()
        props = loaded.to_mpv_properties()
        assert props["sub_font"] == "Consolas"
        assert props["sub_font_size"] == 52.0
        assert props["sub_color"] == "#FFFFE066"
        assert props["sub_border_style"] == "background-box"
        assert props["sub_margin_y"] == 48
        assert props["sub_ass_override"] == "force"
    finally:
        db.close()

    # Collision-safe save path
    saved = build_subtitle_save_path(media_bundle["multi_mkv"], lang="eng", ext=".srt")
    assert saved.name == "multi_track.eng_2.srt"


def test_opensubtitles_mocked_search_download_and_errors(tmp_path: Path) -> None:
    # Missing API key raises OpenSubtitlesError
    with pytest.raises(OpenSubtitlesError, match="API key"):
        OpenSubtitlesClient("")

    # Moviehash requires >= 128 KB
    small_file = tmp_path / "tiny.mkv"
    small_file.write_bytes(b"\x00" * 1024)
    assert compute_moviehash(small_file) is None

    big_file = tmp_path / "hash_test.mkv"
    big_file.write_bytes(bytes(range(256)) * 1024)  # 256 KB
    mh = compute_moviehash(big_file)
    assert mh is not None and len(mh) == 16

    assert clean_search_query("Show.Name_S01E02.1080p.mkv") == "Show Name S01E02 1080p"

    client = OpenSubtitlesClient("test-api-key")

    # Search success + TV episode parsing + timeout/headers check
    assert parse_episode_query("The Mentalist (2008) - S06E01 - The Desert Rose") == ("The Mentalist", 6, 1)
    assert parse_episode_query("The.Mentalist.S06E01.1080p.x265.HEVC.mkv") == ("The Mentalist", 6, 1)
    assert parse_episode_query("Show Name 1x05 Pilot") == ("Show Name", 1, 5)
    assert parse_episode_query("Inception (2010) 1080p BluRay") == ("Inception", None, None)

    search_payload = {
        "data": [
            {
                "attributes": {
                    "release": "The.Mentalist.S06E01.1080p",
                    "language": "en",
                    "download_count": 1234,
                    "fps": 23.976,
                    "hearing_impaired": False,
                    "moviehash_match": True,
                    "ratings": 9.5,
                    "uploader": {"name": "tester"},
                    "files": [{"file_id": 4242, "file_name": "mentalist.s06e01.srt"}],
                }
            }
        ]
    }
    with patch("src.services.opensubtitles.requests.get", return_value=_mock_response(200, search_payload)) as mget:
        results = client.search(
            query="The Mentalist (2008) - S06E01 - The Desert Rose",
            languages="en, es",
            moviehash=mh,
        )
        assert len(results) == 1
        assert results[0].file_id == 4242
        assert results[0].moviehash_match is True
        hdrs = mget.call_args.kwargs["headers"]
        params = mget.call_args.kwargs["params"]
        assert hdrs["Api-Key"] == "test-api-key"
        assert hdrs["User-Agent"] == USER_AGENT == "VeloPlay v1.0"
        assert hdrs["Accept"] == "application/json"
        assert mget.call_args.kwargs["timeout"] == DEFAULT_TIMEOUT == (6.0, 12.0)
        assert params["query"] == "The Mentalist"
        assert params["season_number"] == 6 and params["episode_number"] == 1

    # Fallback without moviehash when hash + query returns 0 results
    with patch(
        "src.services.opensubtitles.requests.get",
        side_effect=[_mock_response(200, {"data": []}), _mock_response(200, search_payload)],
    ) as mget:
        results = client.search(
            query="The Mentalist (2008) - S06E01 - The Desert Rose",
            languages="en",
            moviehash=mh,
        )
        assert len(results) == 1
        assert mget.call_count == 2
        assert "moviehash" in mget.call_args_list[0].kwargs["params"]
        assert "moviehash" not in mget.call_args_list[1].kwargs["params"]
        assert mget.call_args_list[1].kwargs["params"]["season_number"] == 6
        assert mget.call_args_list[1].kwargs["params"]["episode_number"] == 1

    # Search HTTP errors: 401, 403, 429, network timeout
    for code, expected in [(401, "Unauthorized"), (403, "Forbidden"), (429, "Rate limited")]:
        with patch("src.services.opensubtitles.requests.get", return_value=_mock_response(code)):
            with pytest.raises(OpenSubtitlesError, match=expected):
                client.search(query="test")

    with patch(
        "src.services.opensubtitles.requests.get",
        side_effect=requests.Timeout("timed out"),
    ):
        with pytest.raises(OpenSubtitlesError, match="Network error"):
            client.search(query="test")

    # IPv4 fallback on ConnectTimeout retries once with thread-local force_ipv4 enabled
    import socket as _socket
    import urllib3.util.connection as _u3_conn
    from src.services.opensubtitles import IPV4_FALLBACK_TIMEOUT

    observed_families: list[_socket.AddressFamily] = []

    def _connect_timeout_then_ok(*_args, **_kwargs):
        if not observed_families:
            observed_families.append(_u3_conn.allowed_gai_family())
            raise requests.exceptions.ConnectTimeout("IPv6 connect stall")
        observed_families.append(_u3_conn.allowed_gai_family())
        return _mock_response(200, search_payload)

    with patch(
        "src.services.opensubtitles.requests.get",
        side_effect=_connect_timeout_then_ok,
    ) as mget:
        results = client.search(query="The Mentalist", languages="en")
        assert len(results) == 1
        assert mget.call_count == 2
        assert mget.call_args_list[0].kwargs["timeout"] == DEFAULT_TIMEOUT
        assert mget.call_args_list[1].kwargs["timeout"] == IPV4_FALLBACK_TIMEOUT
        assert observed_families[1] == _socket.AF_INET
        # Thread-local flag is restored after retry completes
        assert _u3_conn.allowed_gai_family() == observed_families[0]

    # Invalid JSON response
    with patch("src.services.opensubtitles.requests.get", return_value=_mock_response(200)):
        with pytest.raises(OpenSubtitlesError, match="Invalid JSON"):
            client.search(query="test")

    # Download with optional JWT login
    dest = tmp_path / "dl.en.srt"
    srt_bytes = b"1\n00:00:00,000 --> 00:00:02,000\nDownloaded!\n"
    with (
        patch(
            "src.services.opensubtitles.requests.post",
            side_effect=[
                _mock_response(200, {"token": "jwt-123"}),
                _mock_response(200, {"link": "https://dl.example/sub.srt", "remaining": 19}),
            ],
        ) as mpost,
        patch(
            "src.services.opensubtitles.requests.get",
            return_value=_mock_response(200, content=srt_bytes),
        ),
    ):
        saved, remaining = client.download_subtitle(4242, dest, username="u", password="p")
        assert saved == dest and dest.read_bytes() == srt_bytes and remaining == 19
        assert mpost.call_args_list[1].kwargs["headers"]["Authorization"] == "Bearer jwt-123"

    # Download quota error (406)
    with patch("src.services.opensubtitles.requests.post", return_value=_mock_response(406)):
        with pytest.raises(OpenSubtitlesError, match="Daily download limit"):
            client.download_subtitle(4242, dest)


def test_video_eq_and_cli_arg_models(tmp_path: Path, media_bundle: dict[str, Path]) -> None:
    db = LibraryDatabase(db_path=tmp_path / "models.db")
    try:
        save_video_adjustments(db, NIGHT_MODE_ADJUSTMENTS)
        assert load_video_adjustments(db) == NIGHT_MODE_ADJUSTMENTS
        assert VideoAdjustments(200, -200, 10, -5).normalized() == VideoAdjustments(100, -100, 10, -5)

        for name in EQ_PRESET_NAMES:
            eq = AudioEqualizer.from_preset(name)
            save_audio_equalizer(db, eq)
            assert load_audio_equalizer(db) == eq
    finally:
        db.close()

    mkv = media_bundle["multi_mkv"]
    assert resolve_cli_video_arg(["--flag", f'"{mkv}"']) == str(mkv.resolve())
    assert resolve_cli_video_arg(["--missing", str(tmp_path / "nope.mkv")]) is None


def test_opensubtitles_dialog_cancel_and_error_recovery(qtbot, tmp_path: Path, media_bundle: dict[str, Path]) -> None:
    """OpenSubtitlesDialog exits searching state on Cancel and on errors, showing status clearly."""
    db = LibraryDatabase(db_path=tmp_path / "os_dlg.db")
    try:
        db.set_setting("opensubtitles_api_key", "dummy-key")
        ep_path = tmp_path / "The Mentalist (2008) - S06E01 - The Desert Rose.mkv"
        ep_path.write_bytes(b"\x00" * 1024)
        dlg = OpenSubtitlesDialog(
            db=db,
            video_path=str(ep_path),
            on_subtitle_downloaded=lambda _p: None,
            on_open_settings=lambda: None,
        )
        qtbot.addWidget(dlg)
        dlg.show()
        assert dlg.query_input.text() == "The Mentalist"
        assert dlg.season_spin.value() == 6 and dlg.episode_spin.value() == 1
        assert dlg.season_spin.text() == "S06" and dlg.episode_spin.text() == "E01"
        assert dlg.season_spin.width() >= dlg.season_spin.minimumSizeHint().width()
        assert dlg.episode_spin.width() >= dlg.episode_spin.minimumSizeHint().width()

        # Successful non-empty search populates QTreeWidget via addTopLevelItem and exits busy state
        ok_payload = {
            "data": [
                {
                    "attributes": {
                        "release": "The.Mentalist.S06E01.1080p",
                        "language": "en",
                        "download_count": 738,
                        "fps": 23.976,
                        "hearing_impaired": False,
                        "moviehash_match": False,
                        "files": [{"file_id": 8639528, "file_name": "mentalist.s06e01.srt"}],
                    }
                }
            ]
        }
        with patch("src.services.opensubtitles.requests.get", return_value=_mock_response(200, ok_payload)):
            dlg._start_search()
            qtbot.waitUntil(lambda: not dlg._busy, timeout=5000)
        assert dlg.results_tree.topLevelItemCount() == 1
        assert dlg.results_tree.topLevelItem(0).text(0) == "The.Mentalist.S06E01.1080p"
        assert dlg.search_btn.isEnabled() and dlg.download_btn.isEnabled()
        assert not dlg._watchdog_timer.isActive()
        assert "Found 1 subtitle result" in dlg.status_lbl.text()

        # Simulate HTTP 401 failure -> UI exits busy state, shows error, Search is re-clickable
        with patch("src.services.opensubtitles.requests.get", return_value=_mock_response(401)):
            dlg._start_search()
            qtbot.waitUntil(lambda: not dlg._busy, timeout=5000)
        assert dlg.search_btn.isEnabled()
        assert not dlg.cancel_req_btn.isVisible()
        assert "HTTP 401" in dlg.status_lbl.text() and "Unauthorized" in dlg.status_lbl.text()

        # Simulate Cancel immediately freeing Search button (wait for mocked worker inside patch)
        import threading
        blocker = threading.Event()
        entered = threading.Event()

        def slow_get(*_args, **_kwargs):
            entered.set()
            blocker.wait(1.5)
            return _mock_response(200, {"data": []})

        with patch("src.services.opensubtitles.requests.get", side_effect=slow_get):
            from src.ui.subtitle_dialogs import _get_worker_registry
            dlg._start_search()
            assert dlg._busy and dlg.cancel_req_btn.isVisible()
            assert _get_worker_registry().active_count >= 1
            entered.wait(2.0)
            dlg.cancel_req_btn.click()
            assert not dlg._busy and dlg.search_btn.isEnabled()
            assert not dlg._watchdog_timer.isActive()
            assert "cancelled" in dlg.status_lbl.text().lower()
            blocker.set()
            qtbot.waitUntil(lambda: _get_worker_registry().active_count == 0, timeout=3000)

        # Watchdog QTimer prevents indefinite hang if a worker never responds
        entered.clear()
        blocker.clear()
        with patch("src.services.opensubtitles.requests.get", side_effect=slow_get):
            dlg._watchdog_timer.setInterval(120)
            dlg._start_search()
            assert dlg._busy and dlg._watchdog_timer.isActive()
            entered.wait(2.0)
            qtbot.waitUntil(lambda: not dlg._busy, timeout=2000)
            assert dlg.search_btn.isEnabled() and not dlg.cancel_req_btn.isVisible()
            assert "timed out" in dlg.status_lbl.text().lower()
            blocker.set()
            qtbot.waitUntil(lambda: _get_worker_registry().active_count == 0, timeout=3000)
        dlg.close()
    finally:
        db.close()


def test_settings_hidden_folders_unhide(qtbot, tmp_path: Path, media_bundle: dict[str, Path]) -> None:
    """Feature 8: Settings dialog lists hidden folders and unhide refreshes Library View."""
    db = LibraryDatabase(db_path=tmp_path / "hidden.db")
    try:
        v = db.register_external_video(str(media_bundle["hidden_mp4"]))
        assert v is not None
        dlg_empty = SettingsDialog(db=db)
        qtbot.addWidget(dlg_empty)
        assert not dlg_empty.hidden_empty_lbl.isHidden()
        assert dlg_empty.hidden_scroll.isHidden()
        dlg_empty.close()

        db.set_folder_hidden(v.folder_id, True)
        assert len(db.get_hidden_folders()) == 1

        changed_events = []
        db.library_changed.connect(lambda: changed_events.append(1))
        dlg = SettingsDialog(db=db)
        qtbot.addWidget(dlg)
        assert dlg.hidden_empty_lbl.isHidden()
        assert not dlg.hidden_scroll.isHidden()
        unhide_btn = next(
            b for b in dlg.hidden_host.findChildren(type(dlg.show_key_btn)) if b.text() == "Unhide"
        )
        unhide_btn.click()
        assert db.get_hidden_folders() == []
        assert not dlg.hidden_empty_lbl.isHidden()
        assert changed_events, "Unhiding folder must emit library_changed for Library View refresh"
        dlg.close()
    finally:
        db.close()


def test_clean_filename_formatter_non_destructive(qtbot) -> None:
    """Display formatter cleans titles and extracts badges without altering raw filenames/paths."""
    # Example from specification
    m1 = format_media_filename("The Mentalist (2008) - S06E01 - The Desert Rose.mkv")
    assert m1.display_title == "The Mentalist · S06E01 — The Desert Rose"
    assert m1.show_title == "The Mentalist"
    assert m1.episode_code == "S06E01"
    assert m1.episode_title == "The Desert Rose"
    assert "2008" in m1.badges
    assert m1.raw_filename == "The Mentalist (2008) - S06E01 - The Desert Rose.mkv"

    # Dot-separated release with codec, source, audio, group
    m2 = format_media_filename("The.Mentalist.S06E01.The.Desert.Rose.1080p.WEB-DL.DDP5.1.H.264-NTb.mkv")
    assert m2.display_title == "The Mentalist · S06E01 — The Desert Rose"
    assert "1080p" in m2.badges
    assert "WEB-DL" in m2.badges
    assert "H.264" in m2.badges
    assert "DDP5.1" in m2.badges
    assert filter_display_badges(m2.badges, "1080p", max_count=2) == ("WEB-DL", "H.264")

    # 1x05 style normalized to S01E05
    m3 = format_media_filename("Show.Name.2020.1x05.Pilot.720p.x265.10bit.HEVC-PSA.mkv")
    assert m3.display_title == "Show Name · S01E05 — Pilot"
    assert "2020" in m3.badges and "720p" in m3.badges and "HEVC" in m3.badges and "10-bit" in m3.badges

    # Episode without title + double episode
    assert format_display_filename("Severance.S01E01.1080p.x265.mkv") == "Severance · S01E01"
    m_dbl = format_media_filename("The.Mentalist.S06E01E02.Double.Episode.720p.mkv")
    assert m_dbl.display_title == "The Mentalist · S06E01-E02 — Double Episode"

    # Movie starting with year must preserve title year while extracting release year badge
    m_movie = format_media_filename("2001.A.Space.Odyssey.1968.2160p.UHD.BluRay.HDR10+.mkv")
    assert m_movie.display_title == "2001 A Space Odyssey"
    assert "1968" in m_movie.badges and "4K" in m_movie.badges and "BluRay" in m_movie.badges and "HDR10+" in m_movie.badges
    assert "4K" not in filter_display_badges(m_movie.badges, "4K")

    # Leading group bracket & CRC32 tag
    m_grp = format_media_filename("[SubGroup] Show.Name.S01E02.1080p.HEVC.[ABCDEF12].mkv")
    assert m_grp.display_title == "Show Name · S01E02"
    assert m_grp.badges == ("1080p", "HEVC")

    # Metadata-only fallback never returns empty string
    assert format_display_filename("1080p.mkv") == "1080p"

    # UI card displays cleaned title & badges while keeping raw filename/path untouched
    raw_name = "The.Mentalist.S06E01.The.Desert.Rose.1080p.WEB-DL.H.264-NTb.mkv"
    raw_path = rf"C:\Shows\The Mentalist\{raw_name}"
    rec = VideoRecord(
        id=1,
        folder_id=1,
        path=raw_path,
        filename=raw_name,
        duration_ms=2600_000,
        file_size=1_500_000_000,
        width=1920,
        height=1080,
    )
    vc = VideoCard(rec, is_list_mode=True)
    qtbot.addWidget(vc)
    assert vc.video.path == raw_path
    assert vc.video.filename == raw_name
    from PySide6.QtWidgets import QLabel
    label_texts = [lbl.text() for lbl in vc.findChildren(QLabel)]
    assert "The Mentalist · S06E01 — The Desert Rose" in label_texts
    assert "WEB-DL" in label_texts
    assert "H.264" in label_texts

    cw = ContinueWatchingCard(rec)
    qtbot.addWidget(cw)
    assert cw.video.path == raw_path
    assert any(raw_name in lbl.toolTip() for lbl in cw.findChildren(QLabel))
    vc.close()
    cw.close()
