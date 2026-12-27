"""Unit tests for Windows 11 SMTC controller and foreground media-key fallback."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from enum import IntEnum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QEvent, Qt, QThread
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

import build as build_script
from src.player.smtc import (
    MEDIA_ACTION_DEBOUNCE_SEC,
    STATUS_CLOSED,
    STATUS_PAUSED,
    STATUS_PLAYING,
    STATUS_STOPPED,
    SmtcController,
    extract_media_metadata,
)
from src.ui.main_window import _WM_APPCOMMAND, MainWindow


class _FakeMediaPlaybackType(IntEnum):
    UNKNOWN = 0
    MUSIC = 1
    VIDEO = 2
    IMAGE = 3


class _FakeMediaPlaybackStatus(IntEnum):
    CLOSED = 0
    CHANGING = 1
    STOPPED = 2
    PLAYING = 3
    PAUSED = 4


class _FakeSMTCButton(IntEnum):
    PLAY = 0
    PAUSE = 1
    STOP = 2
    NEXT = 6
    PREVIOUS = 7


class _FakeVideoProperties:
    def __init__(self) -> None:
        self.title = ""
        self.subtitle = ""


class _FakeDisplayUpdater:
    def __init__(self) -> None:
        self._type = _FakeMediaPlaybackType.UNKNOWN
        self._video_props = _FakeVideoProperties()
        self.update_count = 0
        self.clear_count = 0
        self.events: list[str] = []

    @property
    def type(self) -> _FakeMediaPlaybackType:
        return self._type

    @type.setter
    def type(self, value: _FakeMediaPlaybackType) -> None:
        self._type = value
        self.events.append(f"type={value.name}")

    @property
    def video_properties(self) -> _FakeVideoProperties:
        # Mirror real WinRT behavior: accessing video_properties before setting type raises OSError.
        if self._type != _FakeMediaPlaybackType.VIDEO:
            raise OSError("The media type has not been initialized.")
        return self._video_props

    def clear_all(self) -> None:
        self._type = _FakeMediaPlaybackType.UNKNOWN
        self._video_props.title = ""
        self._video_props.subtitle = ""
        self.clear_count += 1
        self.events.append("clear_all")

    def update(self) -> None:
        self.update_count += 1
        self.events.append("update")


class _FakeSMTC:
    def __init__(self) -> None:
        self.is_enabled = True
        self.is_play_enabled = False
        self.is_pause_enabled = False
        self.is_next_enabled = False
        self.is_previous_enabled = False
        self.is_stop_enabled = False
        self.playback_status = _FakeMediaPlaybackStatus.CLOSED
        self.display_updater = _FakeDisplayUpdater()
        self.handlers: dict[int, object] = {}
        self.removed_tokens: list[int] = []
        self._next_token = 100

    def add_button_pressed(self, handler) -> int:
        token = self._next_token
        self._next_token += 1
        self.handlers[token] = handler
        return token

    def remove_button_pressed(self, token: int) -> None:
        self.removed_tokens.append(token)
        self.handlers.pop(token, None)

    def fire_button(self, button: _FakeSMTCButton) -> None:
        for handler in list(self.handlers.values()):
            handler(self, SimpleNamespace(button=button))


class _FakeCommandManager:
    def __init__(self) -> None:
        self.is_enabled = True


class _FakeMediaPlayer:
    def __init__(self) -> None:
        self.command_manager = _FakeCommandManager()
        self.system_media_transport_controls = _FakeSMTC()
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _make_fake_winrt() -> tuple[SimpleNamespace, SimpleNamespace, _FakeMediaPlayer]:
    player = _FakeMediaPlayer()
    media_mod = SimpleNamespace(
        MediaPlaybackType=_FakeMediaPlaybackType,
        MediaPlaybackStatus=_FakeMediaPlaybackStatus,
        SystemMediaTransportControlsButton=_FakeSMTCButton,
    )
    playback_mod = SimpleNamespace(MediaPlayer=lambda: player)
    return media_mod, playback_mod, player


def test_extract_media_metadata() -> None:
    assert extract_media_metadata(None) == ("", "")
    assert extract_media_metadata("") == ("", "")
    title, subtitle = extract_media_metadata(r"C:\Videos\The Mentalist\S06E01 - Desert Rose.mkv")
    assert title == "S06E01 - Desert Rose"
    assert subtitle == "The Mentalist"
    title_root, subtitle_root = extract_media_metadata(r"C:\Movie.mp4")
    assert title_root == "Movie"
    assert subtitle_root == ""


def test_smtc_controller_init_sync_marshaling_and_teardown(qtbot) -> None:
    media_mod, playback_mod, fake_player = _make_fake_winrt()
    smtc_native = fake_player.system_media_transport_controls
    ctrl = SmtcController(media_modules=(media_mod, playback_mod))

    assert ctrl.is_available is True
    assert fake_player.command_manager.is_enabled is False
    assert smtc_native.is_play_enabled is True
    assert smtc_native.is_pause_enabled is True
    assert smtc_native.is_next_enabled is True
    assert smtc_native.is_previous_enabled is True
    assert smtc_native.is_stop_enabled is True
    assert smtc_native.playback_status == _FakeMediaPlaybackStatus.CLOSED
    assert smtc_native.is_enabled is False
    assert len(smtc_native.handlers) == 1

    # Sync metadata as VIDEO (type set before accessing video_properties)
    ctrl.set_media_path(r"D:\Shows\Severance\Severance.S01E01.mkv")
    assert smtc_native.display_updater.type == _FakeMediaPlaybackType.VIDEO
    assert smtc_native.display_updater.video_properties.title == "Severance.S01E01"
    assert smtc_native.display_updater.video_properties.subtitle == "Severance"
    assert smtc_native.display_updater.update_count == 1
    assert smtc_native.display_updater.events == ["type=VIDEO", "update"]

    # Sync playback statuses
    ctrl.set_status(STATUS_PLAYING)
    assert smtc_native.is_enabled is True
    assert smtc_native.playback_status == _FakeMediaPlaybackStatus.PLAYING

    ctrl.set_status(STATUS_PAUSED)
    assert smtc_native.is_enabled is True
    assert smtc_native.playback_status == _FakeMediaPlaybackStatus.PAUSED

    ctrl.set_status(STATUS_STOPPED)
    assert smtc_native.is_enabled is True
    assert smtc_native.playback_status == _FakeMediaPlaybackStatus.STOPPED

    ctrl.set_status(STATUS_CLOSED)
    assert smtc_native.is_enabled is False
    assert smtc_native.playback_status == _FakeMediaPlaybackStatus.CLOSED

    # Verify WinRT callbacks from a background thread marshal cleanly onto the Qt main thread
    main_thread = QApplication.instance().thread()
    received: list[tuple[str, QThread]] = []
    ctrl.play_requested.connect(lambda: received.append(("play", QThread.currentThread())))
    ctrl.pause_requested.connect(lambda: received.append(("pause", QThread.currentThread())))
    ctrl.next_requested.connect(lambda: received.append(("next", QThread.currentThread())))
    ctrl.previous_requested.connect(lambda: received.append(("previous", QThread.currentThread())))
    ctrl.stop_requested.connect(lambda: received.append(("stop", QThread.currentThread())))

    def _worker() -> None:
        for btn in (
            _FakeSMTCButton.PLAY,
            _FakeSMTCButton.PAUSE,
            _FakeSMTCButton.NEXT,
            _FakeSMTCButton.PREVIOUS,
            _FakeSMTCButton.STOP,
        ):
            smtc_native.fire_button(btn)

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=2.0)

    qtbot.waitUntil(lambda: len(received) == 5, timeout=2000)
    assert [action for action, _ in received] == ["play", "pause", "next", "previous", "stop"]
    assert all(thr is main_thread for _, thr in received)

    # Save reference to raw handler to verify callbacks after close are ignored
    saved_handler = next(iter(smtc_native.handlers.values()))
    ctrl.close()
    assert ctrl.is_available is False
    assert smtc_native.removed_tokens == [100]
    assert smtc_native.display_updater.clear_count == 1
    assert smtc_native.display_updater.update_count == 2
    assert smtc_native.playback_status == _FakeMediaPlaybackStatus.CLOSED
    assert smtc_native.is_enabled is False
    assert fake_player.closed is True

    # Idempotent double-close & post-close callback safety
    ctrl.close()
    assert smtc_native.removed_tokens == [100]
    saved_handler(smtc_native, SimpleNamespace(button=_FakeSMTCButton.PLAY))
    QApplication.processEvents()
    assert len(received) == 5


def test_smtc_controller_graceful_failure() -> None:
    def _boom():
        raise RuntimeError("No WinRT runtime")

    media_mod = SimpleNamespace(
        MediaPlaybackType=_FakeMediaPlaybackType,
        MediaPlaybackStatus=_FakeMediaPlaybackStatus,
        SystemMediaTransportControlsButton=_FakeSMTCButton,
    )
    playback_mod = SimpleNamespace(MediaPlayer=_boom)
    ctrl = SmtcController(media_modules=(media_mod, playback_mod))
    assert ctrl.is_available is False
    ctrl.set_media_path(r"C:\Shows\Test\ep1.mkv")
    ctrl.set_status(STATUS_PLAYING)
    ctrl.close()
    assert ctrl.status == STATUS_CLOSED

    with patch("src.player.smtc.load_winrt_media_modules", return_value=None):
        unavailable = SmtcController()
        assert unavailable.is_available is False
        unavailable.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only live WinRT SMTC smoke test")
def test_smtc_controller_live_windows_smoke() -> None:
    ctrl = SmtcController()
    try:
        assert ctrl.is_available is True
        ctrl.set_media_path(r"C:\Shows\VeloPlaySmoke\Pilot.mkv")
        ctrl.set_status(STATUS_PLAYING)
        ctrl.set_status(STATUS_PAUSED)
        ctrl.set_status(STATUS_STOPPED)
        ctrl.set_status(STATUS_CLOSED)
    finally:
        ctrl.close()
    assert ctrl.is_available is False


def _send_key(win: MainWindow, key: Qt.Key) -> QKeyEvent:
    ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
    win.keyPressEvent(ev)
    return ev


def _make_window_with_mock_smtc(tmp_path: Path, *, available: bool) -> tuple[MainWindow, SmtcController, _FakeMediaPlayer]:
    media_mod, playback_mod, fake_player = _make_fake_winrt()
    smtc = SmtcController(media_modules=(media_mod, playback_mod), auto_init=available)
    if not available:
        smtc._available = False
    win = MainWindow(db_path=tmp_path / "media_keys.db", thumbs_dir=tmp_path / "thumbs", smtc=smtc)
    return win, smtc, fake_player


def test_mainwindow_media_key_fallback_disabled_when_smtc_available(qtbot, tmp_path: Path) -> None:
    win, smtc, fake_player = _make_window_with_mock_smtc(tmp_path, available=True)
    qtbot.addWidget(win)
    c = win.player_view.controller
    c._current_path = r"C:\Shows\Demo\ep01.mkv"
    c._last_paused = False
    c.toggle_pause = MagicMock()
    c.set_pause = MagicMock()
    win.play_next_in_playlist = MagicMock()
    win.play_prev_in_playlist = MagicMock()
    win.player_view.stop_and_clear = MagicMock()

    try:
        for key in (
            Qt.Key.Key_MediaTogglePlayPause,
            Qt.Key.Key_MediaPlay,
            Qt.Key.Key_MediaPause,
            Qt.Key.Key_MediaNext,
            Qt.Key.Key_MediaPrevious,
            Qt.Key.Key_MediaStop,
        ):
            ev = _send_key(win, key)
            assert not ev.isAccepted(), f"{key} should pass through when SMTC is available"

        c.toggle_pause.assert_not_called()
        c.set_pause.assert_not_called()
        win.play_next_in_playlist.assert_not_called()
        win.play_prev_in_playlist.assert_not_called()
        win.player_view.stop_and_clear.assert_not_called()

        # Verify WM_APPCOMMAND also passes through when SMTC is available
        if sys.platform == "win32":
            from shiboken6 import VoidPtr

            msg = wintypes.MSG()
            msg.message = _WM_APPCOMMAND
            msg.lParam = 14 << 16  # APPCOMMAND_MEDIA_PLAY_PAUSE
            res = win.nativeEvent(b"windows_generic_MSG", VoidPtr(ctypes.addressof(msg)))
            assert res == (False, 0)
            c.toggle_pause.assert_not_called()

        # SMTC signals still work even while in PAGE_LIBRARY (background/Mini-PiP)
        assert win.stack.currentIndex() == MainWindow.PAGE_LIBRARY
        win._last_media_action_ts.clear()
        smtc.pause_requested.emit()
        c.set_pause.assert_called_once_with(True)

        # Debounce blocks rapid opposite toggle inside ~150 ms
        smtc.play_requested.emit()
        assert c.set_pause.call_count == 1

        # Next button uses a separate debounce bucket and executes immediately
        smtc.next_requested.emit()
        win.play_next_in_playlist.assert_called_once()
        smtc.previous_requested.emit()
        win.play_prev_in_playlist.assert_called_once()

        # After debounce expires, Play runs cleanly
        time.sleep(MEDIA_ACTION_DEBOUNCE_SEC + 0.03)
        smtc.play_requested.emit()
        assert c.set_pause.call_count == 2
        assert c.set_pause.call_args_list[-1].args == (False,)

        # Stop clears playback and sets SMTC status to STOPPED
        smtc.stop_requested.emit()
        win.player_view.stop_and_clear.assert_called_once()
        assert smtc.status == STATUS_STOPPED
        assert fake_player.system_media_transport_controls.playback_status == _FakeMediaPlaybackStatus.STOPPED
    finally:
        win.close()

    assert fake_player.closed is True
    assert smtc.is_available is False


def test_mainwindow_media_key_fallback_active_and_debounced_without_smtc(qtbot, tmp_path: Path) -> None:
    win, smtc, _fake_player = _make_window_with_mock_smtc(tmp_path, available=False)
    qtbot.addWidget(win)
    assert smtc.is_available is False
    c = win.player_view.controller
    c._current_path = r"C:\Shows\Demo\ep01.mkv"
    c._last_paused = False
    c.toggle_pause = MagicMock()
    c.set_pause = MagicMock()
    win.play_next_in_playlist = MagicMock()
    win.play_prev_in_playlist = MagicMock()
    win.player_view.stop_and_clear = MagicMock()

    try:
        # First toggle executes; immediate duplicate toggle/pause within 150 ms is debounced
        ev1 = _send_key(win, Qt.Key.Key_MediaTogglePlayPause)
        assert ev1.isAccepted()
        assert c.toggle_pause.call_count == 1

        ev_dup = _send_key(win, Qt.Key.Key_MediaPause)
        assert ev_dup.isAccepted()
        assert c.set_pause.call_count == 0

        # Wait past debounce window then test Play, Pause, Next, Previous, Stop
        time.sleep(MEDIA_ACTION_DEBOUNCE_SEC + 0.03)
        assert _send_key(win, Qt.Key.Key_MediaPlay).isAccepted()
        c.set_pause.assert_called_with(False)

        time.sleep(MEDIA_ACTION_DEBOUNCE_SEC + 0.03)
        assert _send_key(win, Qt.Key.Key_MediaPause).isAccepted()
        c.set_pause.assert_called_with(True)

        assert _send_key(win, Qt.Key.Key_MediaNext).isAccepted()
        win.play_next_in_playlist.assert_called_once()

        assert _send_key(win, Qt.Key.Key_MediaPrevious).isAccepted()
        win.play_prev_in_playlist.assert_called_once()

        assert _send_key(win, Qt.Key.Key_MediaStop).isAccepted()
        win.player_view.stop_and_clear.assert_called_once()

        # WM_APPCOMMAND fallback (APPCOMMAND_MEDIA_PLAY_PAUSE = 14)
        if sys.platform == "win32":
            from shiboken6 import VoidPtr

            win._last_media_action_ts.clear()
            c._current_path = r"C:\Shows\Demo\ep01.mkv"
            msg = wintypes.MSG()
            msg.message = _WM_APPCOMMAND
            msg.lParam = (0x8000 | 14) << 16  # Include FAPPCOMMAND_KEY bit to verify masking
            res = win.nativeEvent(b"windows_generic_MSG", VoidPtr(ctypes.addressof(msg)))
            assert res == (True, 1)
            assert c.toggle_pause.call_count == 2
    finally:
        win.close()


def test_build_script_includes_winrt_and_preserves_qt_pruning() -> None:
    cmd = build_script._build_pyinstaller_command()
    for mod in ("winrt", "winrt.runtime", "winrt.windows.media", "winrt.windows.media.playback"):
        assert f"--hidden-import={mod}" in cmd
    assert "--exclude-module=PySide6.QtWebEngine" in cmd
    assert "--exclude-module=PySide6.QtMultimedia" in cmd
    assert "opengl32sw.dll" in build_script.UNUSED_PYSIDE6_FILES
