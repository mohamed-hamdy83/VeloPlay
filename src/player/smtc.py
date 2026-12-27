"""Windows 11 System Media Transport Controls (SMTC) integration via PyWinRT.

Uses ``winrt.windows.media.playback.MediaPlayer`` with its built-in command
manager disabled so desktop Win32/Qt applications can register for hardware
headset and media-key controls without UWP ``GetForCurrentView`` failures.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal

log = logging.getLogger(__name__)

STATUS_CLOSED = "closed"
STATUS_STOPPED = "stopped"
STATUS_PLAYING = "playing"
STATUS_PAUSED = "paused"

# Debounce window protecting media-key / headset toggles against double-triggers.
MEDIA_ACTION_DEBOUNCE_SEC = 0.15


def extract_media_metadata(path: str | Path | None) -> tuple[str, str]:
    """Return ``(episode_title, folder_subtitle)`` for a media file path."""
    if not path:
        return "", ""
    p = Path(path)
    title = p.stem or p.name
    subtitle = p.parent.name
    return title, subtitle


def load_winrt_media_modules() -> tuple[Any, Any] | None:
    """Import WinRT media modules on Windows, returning ``None`` when unavailable."""
    if sys.platform != "win32":
        return None
    try:
        import winrt.windows.media as wm  # noqa: PLC0415
        import winrt.windows.media.playback as wmp  # noqa: PLC0415

        return wm, wmp
    except (ImportError, OSError) as exc:
        log.warning("WinRT media modules unavailable; SMTC disabled: %s", exc)
        return None


class SmtcController(QObject):
    """Win32-safe SMTC controller marshaling button callbacks onto the Qt main thread."""

    play_requested = Signal()
    pause_requested = Signal()
    next_requested = Signal()
    previous_requested = Signal()
    stop_requested = Signal()

    # WinRT invokes button_pressed on a background MTA thread; relay via queued signal.
    _button_pressed_raw = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        media_modules: tuple[Any, Any] | None = None,
        auto_init: bool = True,
    ) -> None:
        super().__init__(parent)
        self._media_mod: Any = media_modules[0] if media_modules is not None else None
        self._playback_mod: Any = media_modules[1] if media_modules is not None else None
        self._media_player: Any = None
        self._smtc: Any = None
        self._button_token: Any = None
        self._available = False
        self._closed = False
        self._status = STATUS_CLOSED
        self._title = ""
        self._subtitle = ""

        self._button_pressed_raw.connect(
            self._dispatch_button_action,
            Qt.ConnectionType.QueuedConnection,
        )

        if auto_init:
            self.initialize()

    @property
    def is_available(self) -> bool:
        """Return True when the native SMTC session is initialized and active."""
        return self._available and not self._closed

    @property
    def status(self) -> str:
        """Return the last tracked logical playback status."""
        return self._status

    @property
    def title(self) -> str:
        return self._title

    @property
    def subtitle(self) -> str:
        return self._subtitle

    def initialize(self) -> bool:
        """Initialize the WinRT MediaPlayer-backed SMTC session."""
        if self._closed:
            return False
        if self._available:
            return True

        if self._media_mod is None or self._playback_mod is None:
            loaded = load_winrt_media_modules()
            if loaded is None:
                return False
            self._media_mod, self._playback_mod = loaded

        player: Any = None
        try:
            player = self._playback_mod.MediaPlayer()
            player.command_manager.is_enabled = False
            smtc = player.system_media_transport_controls

            smtc.is_play_enabled = True
            smtc.is_pause_enabled = True
            smtc.is_next_enabled = True
            smtc.is_previous_enabled = True
            smtc.is_stop_enabled = True
            smtc.playback_status = self._media_mod.MediaPlaybackStatus.CLOSED
            smtc.is_enabled = False

            token = smtc.add_button_pressed(self._on_winrt_button_pressed)

            self._media_player = player
            self._smtc = smtc
            self._button_token = token
            self._available = True
            self._status = STATUS_CLOSED
            log.info("Windows SMTC controller initialized.")
            return True
        except Exception as exc:
            log.warning("Failed to initialize Windows SMTC; falling back to media keys: %s", exc)
            if player is not None:
                try:
                    player.close()
                except Exception:
                    pass
            self._media_player = None
            self._smtc = None
            self._button_token = None
            self._available = False
            return False

    def _on_winrt_button_pressed(self, _sender: Any, args: Any) -> None:
        """Handle WinRT SMTC button_pressed callback from a background thread."""
        if self._closed or not self._available or self._media_mod is None:
            return
        try:
            button_enum = self._media_mod.SystemMediaTransportControlsButton
            btn = args.button
            action_map = {
                button_enum.PLAY: "play",
                button_enum.PAUSE: "pause",
                button_enum.NEXT: "next",
                button_enum.PREVIOUS: "previous",
                button_enum.STOP: "stop",
            }
            action = action_map.get(btn)
            if action is not None:
                self._button_pressed_raw.emit(action)
        except Exception as exc:
            log.debug("Error handling SMTC button_pressed callback: %s", exc)

    def _dispatch_button_action(self, action: str) -> None:
        """Emit typed Qt signals strictly on the Qt main thread."""
        if self._closed:
            return
        if action == "play":
            self.play_requested.emit()
        elif action == "pause":
            self.pause_requested.emit()
        elif action == "next":
            self.next_requested.emit()
        elif action == "previous":
            self.previous_requested.emit()
        elif action == "stop":
            self.stop_requested.emit()

    def set_status(self, status: str) -> None:
        """Sync SMTC playback_status (playing, paused, stopped, closed)."""
        normalized = str(status).lower()
        if normalized not in (STATUS_CLOSED, STATUS_STOPPED, STATUS_PLAYING, STATUS_PAUSED):
            log.debug("Ignoring unknown SMTC status: %r", status)
            return
        self._status = normalized
        if not self._available or self._closed or self._smtc is None or self._media_mod is None:
            return
        try:
            status_enum = self._media_mod.MediaPlaybackStatus
            enum_map = {
                STATUS_CLOSED: status_enum.CLOSED,
                STATUS_STOPPED: status_enum.STOPPED,
                STATUS_PLAYING: status_enum.PLAYING,
                STATUS_PAUSED: status_enum.PAUSED,
            }
            self._smtc.is_enabled = normalized != STATUS_CLOSED
            self._smtc.playback_status = enum_map[normalized]
        except Exception as exc:
            log.debug("Failed to update SMTC playback_status to %s: %s", normalized, exc)

    def set_metadata(self, title: str, subtitle: str = "") -> None:
        """Sync SMTC display_updater as VIDEO with episode title and folder/series subtitle."""
        self._title = str(title or "")
        self._subtitle = str(subtitle or "")
        if not self._available or self._closed or self._smtc is None or self._media_mod is None:
            return
        try:
            updater = self._smtc.display_updater
            # WinRT requires setting media type before accessing video_properties.
            updater.type = self._media_mod.MediaPlaybackType.VIDEO
            video_props = updater.video_properties
            video_props.title = self._title
            video_props.subtitle = self._subtitle
            updater.update()
        except Exception as exc:
            log.debug("Failed to update SMTC display_updater: %s", exc)

    def set_media_path(self, path: str | Path | None) -> None:
        """Derive episode title and folder/series subtitle from path and update SMTC."""
        title, subtitle = extract_media_metadata(path)
        if title or subtitle:
            self.set_metadata(title, subtitle)
        else:
            self.clear_metadata()

    def clear_metadata(self) -> None:
        """Clear displayed SMTC metadata."""
        self._title = ""
        self._subtitle = ""
        if not self._available or self._closed or self._smtc is None:
            return
        try:
            updater = self._smtc.display_updater
            updater.clear_all()
            updater.update()
        except Exception as exc:
            log.debug("Failed to clear SMTC display_updater: %s", exc)

    def close(self) -> None:
        """Detach callbacks, clear the Quick Settings card, and close MediaPlayer cleanly."""
        if self._closed:
            return
        self._closed = True
        self._available = False
        self._status = STATUS_CLOSED
        self._title = ""
        self._subtitle = ""

        smtc = self._smtc
        player = self._media_player
        token = self._button_token
        media_mod = self._media_mod
        self._smtc = None
        self._media_player = None
        self._button_token = None

        if smtc is not None:
            if token is not None:
                try:
                    smtc.remove_button_pressed(token)
                except Exception as exc:
                    log.debug("SMTC remove_button_pressed failed: %s", exc)
            try:
                updater = smtc.display_updater
                updater.clear_all()
                updater.update()
            except Exception as exc:
                log.debug("SMTC display_updater clear failed: %s", exc)
            if media_mod is not None:
                try:
                    smtc.playback_status = media_mod.MediaPlaybackStatus.CLOSED
                except Exception as exc:
                    log.debug("SMTC playback_status=CLOSED failed: %s", exc)
            try:
                smtc.is_enabled = False
            except Exception as exc:
                log.debug("SMTC is_enabled=False failed: %s", exc)

        if player is not None:
            try:
                player.close()
            except Exception as exc:
                log.debug("SMTC MediaPlayer.close() failed: %s", exc)

    def shutdown(self) -> None:
        """Alias for :meth:`close`."""
        self.close()
