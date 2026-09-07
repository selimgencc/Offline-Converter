"""Single instance: ``QLocalServer`` / ``QLocalSocket`` argv forwarding (Section 6.10).

The first process listens on ``OfflineConverter-<username>``.  A second launch connects, sends one
length-prefixed UTF-8 JSON frame ``{"files": [...], "to": ..., "preset": ..., "start": bool}`` and
exits; the running instance raises its window, appends the files and starts when asked to.

``AllowSetForegroundWindow(ASFW_ANY)`` is called by the *sender* right before the write so that the
running process is permitted to call ``SetForegroundWindow`` - without that handshake Windows only
flashes the taskbar button.
"""
from __future__ import annotations

import getpass
import json
import logging
import os
import struct
import time
from typing import Any

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger("offconv.gui.single_instance")

APP_KEY = "OfflineConverter"
CONNECT_TIMEOUT_MS = 500
WRITE_TIMEOUT_MS = 2000
MAX_FRAME = 4 * 1024 * 1024
ASFW_ANY = -1


def server_name(app_key: str = APP_KEY) -> str:
    """``OfflineConverter-<username>`` (per-user, so two accounts do not collide)."""
    try:
        user = getpass.getuser()
    except Exception:  # pragma: no cover - no USERNAME and no pwd entry
        user = os.environ.get("USERNAME", "user")
    safe = "".join(ch for ch in user if ch.isalnum() or ch in "-_") or "user"
    return f"{app_key}-{safe}"


def encode(payload: dict[str, Any]) -> bytes:
    """One length-prefixed UTF-8 JSON frame."""
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return struct.pack(">I", len(raw)) + raw


def decode(frame: bytes) -> dict[str, Any] | None:
    """Inverse of :func:`encode`; returns ``None`` for a malformed frame."""
    try:
        data = json.loads(frame.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        log.warning("malformed instance message: %s", exc)
        return None
    return data if isinstance(data, dict) else None


def allow_set_foreground() -> bool:
    """Let any process take the foreground (called by the *secondary* before sending)."""
    try:
        import ctypes

        return bool(ctypes.windll.user32.AllowSetForegroundWindow(ASFW_ANY))  # type: ignore[attr-defined]
    except Exception as exc:  # pragma: no cover - not Windows
        log.debug("AllowSetForegroundWindow unavailable: %s", exc)
        return False


def raise_window(widget: Any) -> None:
    """Bring *widget* to the front (Qt first, then ``SetForegroundWindow`` for the taskbar case)."""
    try:
        if widget.isMinimized():
            widget.showNormal()
        widget.show()
        widget.raise_()
        widget.activateWindow()
    except Exception as exc:  # pragma: no cover - defensive
        log.debug("cannot raise the window with Qt: %s", exc)
        return
    try:
        import ctypes

        ctypes.windll.user32.SetForegroundWindow(int(widget.winId()))  # type: ignore[attr-defined]
    except Exception as exc:  # pragma: no cover - not Windows
        log.debug("SetForegroundWindow unavailable: %s", exc)


class SingleInstance(QObject):
    """Owns the local server of the primary instance and the client side of a secondary one."""

    messageReceived = Signal(dict)

    def __init__(self, name: str | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name or server_name()
        self._server: QLocalServer | None = None
        self._buffers: dict[QLocalSocket, bytearray] = {}

    # ------------------------------------------------------------------ owner
    def is_primary(self) -> bool:
        return self._server is not None

    def listen(self) -> bool:
        """Become the primary instance; ``False`` when another one already answers.

        The connection probe comes first on purpose: Windows named pipes happily accept a *second*
        server on the same name, so ``QLocalServer.listen`` alone would let every launch believe it
        is the primary one.  Only when nothing answers is a leftover socket removed - that is the
        crashed-predecessor case, and it is the only case in which removing the name is safe.
        """
        if self._server is not None:
            return True
        if self.probe():
            log.info("another instance already answers on %s", self.name)
            return False
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(self.name):
            QLocalServer.removeServer(self.name)
            if not server.listen(self.name):
                log.info("cannot listen on %s (%s)", self.name, server.errorString())
                server.deleteLater()
                return False
        server.newConnection.connect(self._on_new_connection)
        self._server = server
        log.info("single-instance server listening on %s", self.name)
        return True

    def close(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server.deleteLater()
            self._server = None
        self._buffers.clear()

    # ----------------------------------------------------------------- client
    def send(self, payload: dict[str, Any], *, timeout_ms: int = WRITE_TIMEOUT_MS) -> bool:
        """Forward *payload* to the running instance; ``False`` when nothing is listening."""
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        if not socket.waitForConnected(CONNECT_TIMEOUT_MS):
            log.debug("no instance listening on %s", self.name)
            return False
        allow_set_foreground()
        frame = encode(payload)
        written = socket.write(frame)
        socket.flush()
        # A Windows named pipe completes the write asynchronously: closing the socket before the
        # completion is delivered throws the frame away, and ``waitForBytesWritten`` alone does not
        # deliver it.  Pumping the event loop does - and it is also what lets an in-process peer
        # (the tests) read while we wait.
        self._pump(socket, timeout_ms)
        socket.disconnectFromServer()
        if socket.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            socket.waitForDisconnected(timeout_ms)
        self._pump(socket, 50)
        return written == len(frame) and socket.bytesToWrite() == 0

    @staticmethod
    def _pump(socket: QLocalSocket, timeout_ms: int) -> None:
        """Give Qt the chance to complete the pending write (and the peer to read it)."""
        app = QCoreApplication.instance()
        deadline = time.monotonic() + max(0, timeout_ms) / 1000
        while socket.bytesToWrite() and time.monotonic() < deadline:
            if app is not None:
                app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
            else:  # pragma: no cover - no application object
                socket.waitForBytesWritten(20)
        if app is not None:
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)

    def probe(self) -> bool:
        """True when another instance is already listening (no message is sent)."""
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        connected = socket.waitForConnected(CONNECT_TIMEOUT_MS)
        socket.abort()
        return bool(connected)

    # ----------------------------------------------------------------- server
    def _on_new_connection(self) -> None:
        assert self._server is not None
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:  # pragma: no cover - defensive
                continue
            self._buffers[socket] = bytearray()
            socket.readyRead.connect(lambda s=socket: self._on_ready_read(s))
            socket.disconnected.connect(lambda s=socket: self._on_disconnected(s))
            # A short message can already be buffered on the accepted socket; readyRead is only
            # emitted for data that arrives *after* the connect above, so drain it once by hand.
            if socket.bytesAvailable():
                self._on_ready_read(socket)

    def _on_ready_read(self, socket: QLocalSocket) -> None:
        buffer = self._buffers.get(socket)
        if buffer is None:
            return
        buffer += bytes(socket.readAll().data())
        while len(buffer) >= 4:
            (size,) = struct.unpack(">I", bytes(buffer[:4]))
            if size > MAX_FRAME:
                log.warning("instance message too large (%d bytes), dropping", size)
                self._drop(socket)
                return
            if len(buffer) < 4 + size:
                return
            frame = bytes(buffer[4:4 + size])
            del buffer[:4 + size]
            payload = decode(frame)
            if payload is not None:
                self.messageReceived.emit(payload)

    def _on_disconnected(self, socket: QLocalSocket) -> None:
        if socket.bytesAvailable():
            self._on_ready_read(socket)
        self._drop(socket)

    def _drop(self, socket: QLocalSocket) -> None:
        self._buffers.pop(socket, None)
        try:
            socket.deleteLater()
        except RuntimeError:  # Qt already destroyed it (shutdown, double disconnect)
            pass
