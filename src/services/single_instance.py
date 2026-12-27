"""Single-instance IPC server/client using QLocalServer / QLocalSocket."""

from __future__ import annotations

import getpass
import hashlib
import json
import logging
from pathlib import Path

from PySide6.QtCore import QByteArray, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)

_MAX_PAYLOAD_BYTES = 64 * 1024


def default_ipc_server_name() -> str:
    """Return a deterministic per-user QLocalServer name for VeloPlay."""
    try:
        user = getpass.getuser()
    except Exception:
        user = "default"
    digest = hashlib.sha256(f"VeloPlay:{user}".encode("utf-8")).hexdigest()[:12]
    return f"VeloPlay.IPC_{digest}"


def resolve_cli_video_arg(args: list[str]) -> str | None:
    """Return the first existing file path from CLI arguments, or None."""
    for raw in args:
        text = str(raw or "").strip().strip('"')
        if not text or text.startswith("-"):
            continue
        try:
            candidate = Path(text)
            if candidate.is_file():
                return str(candidate.resolve())
        except OSError:
            continue
    return None


def send_to_running_instance(
    file_path: str | None = None,
    *,
    server_name: str | None = None,
    timeout_ms: int = 500,
) -> bool:
    """Forward an open/activate command to an already-running instance.

    Returns True only when an existing instance accepted the connection and
    acknowledged the payload.
    """
    target = server_name or default_ipc_server_name()
    socket = QLocalSocket()
    try:
        socket.connectToServer(target)
        if not socket.waitForConnected(max(100, int(timeout_ms))):
            return False

        if file_path:
            payload = {"action": "open", "path": str(Path(file_path).resolve())}
        else:
            payload = {"action": "activate"}

        encoded = (json.dumps(payload) + "\n").encode("utf-8")
        socket.write(QByteArray(encoded))
        socket.flush()
        socket.waitForBytesWritten(max(200, int(timeout_ms)))
        # Briefly wait for ack so the primary finishes reading before disconnect.
        socket.waitForReadyRead(max(200, int(timeout_ms)))
        socket.disconnectFromServer()
        return True
    except Exception as exc:
        log.debug("IPC send failed: %s", exc)
        return False
    finally:
        socket.close()


class SingleInstanceServer(QObject):
    """Main-thread QLocalServer receiving file-open/activate requests from new launches."""

    open_file_requested = Signal(str)
    activate_requested = Signal()

    def __init__(self, server_name: str | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._server_name = server_name or default_ipc_server_name()
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_new_connection)
        self._clients: dict[QLocalSocket, bytearray] = {}
        self._running = False

    @property
    def server_name(self) -> str:
        return self._server_name

    @property
    def is_listening(self) -> bool:
        return self._running and self._server.isListening()

    def start(self) -> bool:
        """Start listening, recovering cleanly from stale socket names."""
        if self._server.isListening():
            return True
        QLocalServer.removeServer(self._server_name)
        if self._server.listen(self._server_name):
            self._running = True
            log.info("Single-instance IPC server listening on %s", self._server_name)
            return True
        log.warning("Failed to start IPC server '%s': %s", self._server_name, self._server.errorString())
        return False

    def _on_new_connection(self) -> None:
        while self._server.hasPendingConnections():
            client = self._server.nextPendingConnection()
            if client is None:
                continue
            self._clients[client] = bytearray()
            client.readyRead.connect(lambda c=client: self._on_client_ready_read(c))
            client.disconnected.connect(lambda c=client: self._on_client_disconnected(c))
            if client.bytesAvailable() > 0:
                self._on_client_ready_read(client)

    def _on_client_ready_read(self, client: QLocalSocket) -> None:
        buf = self._clients.get(client)
        if buf is None:
            return
        chunk = bytes(client.readAll())
        if not chunk:
            return
        buf.extend(chunk)
        if len(buf) > _MAX_PAYLOAD_BYTES:
            self._write_ack(client, ok=False)
            client.disconnectFromServer()
            return

        while b"\n" in buf:
            idx = buf.index(b"\n")
            line = bytes(buf[:idx]).strip()
            del buf[: idx + 1]
            if line:
                self._handle_message(client, line)

    def _handle_message(self, client: QLocalSocket, raw_line: bytes) -> None:
        try:
            msg = json.loads(raw_line.decode("utf-8"))
        except Exception as exc:
            log.warning("Ignoring malformed IPC payload: %s", exc)
            self._write_ack(client, ok=False)
            return

        if not isinstance(msg, dict):
            self._write_ack(client, ok=False)
            return

        action = msg.get("action")
        if action == "open":
            raw_path = msg.get("path")
            if isinstance(raw_path, str) and raw_path.strip():
                self._write_ack(client, ok=True)
                self.open_file_requested.emit(raw_path.strip())
                return
            self._write_ack(client, ok=False)
            return

        if action == "activate":
            self._write_ack(client, ok=True)
            self.activate_requested.emit()
            return

        self._write_ack(client, ok=False)

    @staticmethod
    def _write_ack(client: QLocalSocket, *, ok: bool) -> None:
        try:
            client.write(QByteArray((json.dumps({"ok": ok}) + "\n").encode("utf-8")))
            client.flush()
        except Exception:
            pass

    def _on_client_disconnected(self, client: QLocalSocket) -> None:
        self._clients.pop(client, None)
        client.deleteLater()

    def shutdown(self) -> None:
        """Close active client sockets and stop listening cleanly."""
        self._running = False
        for client in list(self._clients.keys()):
            try:
                client.abort()
            except Exception:
                pass
            client.deleteLater()
        self._clients.clear()
        if self._server.isListening():
            self._server.close()
        QLocalServer.removeServer(self._server_name)
