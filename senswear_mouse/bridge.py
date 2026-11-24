"""Gesture bridge: streams the ring's IMU events to browser games.

A browser page cannot read the ring's Bluetooth notifications while this
application holds the connection, so the application relays them. The bridge
is a very small HTTP server that runs in the engine's asyncio loop and listens
on 127.0.0.1 only. It serves the files in ``game/`` and two endpoints:

``GET /events``
    A Server-Sent Events stream. A client first receives ``hello`` (its id)
    and ``status`` (ring connection state), then ``gesture`` (flick in, flick
    out, shake), ``motion`` (any motion, no motion, wrist wear), ``activity``
    and ``event`` messages as the IMU reports them, and ``status`` again
    whenever the connection state changes.

``POST /api/hold``
    ``{"client": "<id>", "hold": true}`` asks the application to stop moving
    the pointer while a game is played with wrist gestures. The hold ends with
    ``"hold": false`` or as soon as that client's event stream closes.

Requests must name the bridge in their Host header, which blocks DNS
rebinding. Responses never carry CORS headers, so other websites cannot read
the stream. The hold endpoint also requires a custom request header, which a
cross-site page could only send after a CORS preflight that the bridge never
approves.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional
from urllib.parse import unquote, urlsplit

from .game_launcher import GAME_DIR

if TYPE_CHECKING:  # pragma: no cover
    from .engine import MouseEngine

log = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
DEFAULT_PAGE = "wizard.html"
MAX_HEADER_BYTES = 16 * 1024
MAX_BODY_BYTES = 4 * 1024
REQUEST_TIMEOUT_S = 10.0
HEARTBEAT_S = 15.0
STATUS_POLL_S = 0.5
CLIENT_QUEUE_SIZE = 256
HOLD_HEADER = "x-senswear-bridge"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'"
)


class _Client:
    """One open event stream."""

    def __init__(self) -> None:
        self.id = secrets.token_hex(8)
        self.queue: asyncio.Queue = asyncio.Queue(CLIENT_QUEUE_SIZE)
        self.holding = False
        self.dropped = 0


class GestureBridge:
    """Local HTTP + Server-Sent Events relay for IMU gestures."""

    name = "Gesture bridge"

    def __init__(self, root: Path = GAME_DIR, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
        self.root = Path(root).resolve()
        self.host = host
        self.port = port
        #: Called with the base URL once the bridge listens (in the loop thread).
        self.on_ready: list[Callable[[str], None]] = []
        self._engine: Optional["MouseEngine"] = None
        self._server: Optional[asyncio.AbstractServer] = None
        self._clients: dict[str, _Client] = {}
        self._writers: set[asyncio.StreamWriter] = set()
        self._status_task: Optional[asyncio.Task] = None
        self._last_status: Optional[dict[str, Any]] = None
        self._listening = False

    # ----------------------------------------------------------- lifecycle --
    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def url_for(self, page: str = DEFAULT_PAGE) -> str:
        return f"{self.base_url}/{page}"

    async def start(self, engine: "MouseEngine") -> None:
        self._engine = engine
        try:
            self._server = await asyncio.start_server(
                self._handle, self.host, self.port, limit=MAX_HEADER_BYTES
            )
        except OSError as exc:
            self._server = None
            engine.log(
                f"Gesture bridge could not listen on {self.host}:{self.port} ({exc.strerror or exc}); "
                "Ring Wizard is unavailable. Use --bridge-port to pick another port.",
                logging.WARNING,
            )
            return
        self.port = self._server.sockets[0].getsockname()[1]
        engine.add_imu_listener(self._on_imu_event)
        self._listening = True
        self._status_task = asyncio.create_task(self._status_loop(), name="gesture-bridge-status")
        engine.log(f"Gesture bridge for browser games: {self.base_url} (this computer only)")
        for callback in tuple(self.on_ready):
            try:
                callback(self.base_url)
            except Exception:  # pragma: no cover - callback bugs must not stop the bridge
                log.exception("gesture bridge ready callback failed")

    async def stop(self) -> None:
        """Close every stream and release holds; safe to call more than once."""

        if self._engine is not None and self._listening:
            self._engine.remove_imu_listener(self._on_imu_event)
            self._listening = False
        for client in tuple(self._clients.values()):
            self._set_hold(client, False)
            try:
                client.queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        if self._status_task is not None:
            self._status_task.cancel()
            self._status_task = None
        server, self._server = self._server, None
        if server is None:
            return
        server.close()
        # Event streams stay open until closed; close them so the server can finish.
        for writer in tuple(self._writers):
            writer.close()
        try:
            await asyncio.wait_for(server.wait_closed(), 2.0)
        except asyncio.TimeoutError:  # pragma: no cover - depends on the platform
            pass

    # ------------------------------------------------------------- events --
    def publish(self, kind: str, data: dict[str, Any]) -> None:
        """Queue an event for every connected client (loop thread only)."""

        for client in tuple(self._clients.values()):
            try:
                client.queue.put_nowait((kind, data))
            except asyncio.QueueFull:
                client.dropped += 1

    def _on_imu_event(self, event: dict[str, Any]) -> None:
        self.publish(str(event.get("kind", "event")), event)

    def _status_payload(self) -> dict[str, Any]:
        status = self._engine.status if self._engine is not None else None
        if status is None:
            return {"connected": False, "scanning": False}
        return {
            "connected": status.connected,
            "scanning": status.scanning,
            "address": status.address,
            "firmware": status.firmware,
            "battery": status.battery,
            "pointer_held": status.pointer_held,
        }

    async def _status_loop(self) -> None:
        while True:
            await asyncio.sleep(STATUS_POLL_S)
            payload = self._status_payload()
            if payload != self._last_status:
                self._last_status = payload
                self.publish("status", payload)

    # ---------------------------------------------------------------- HTTP --
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            await self._serve(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            pass
        except Exception:  # pragma: no cover - defensive
            log.exception("gesture bridge request failed")
        finally:
            self._writers.discard(writer)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), REQUEST_TIMEOUT_S)
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
            await self._respond(writer, 400)
            return
        method, target = parts[0], parts[1]
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if not line:
                continue
            name, sep, value = line.partition(":")
            if not sep:
                await self._respond(writer, 400)
                return
            headers[name.strip().lower()] = value.strip()

        if not self._host_allowed(headers.get("host")):
            await self._respond(writer, 403, b"Forbidden\n")
            return
        try:
            length = int(headers.get("content-length", "0") or "0")
        except ValueError:
            await self._respond(writer, 400)
            return
        if length < 0 or length > MAX_BODY_BYTES:
            await self._respond(writer, 413)
            return
        body = b""
        if length:
            body = await asyncio.wait_for(reader.readexactly(length), REQUEST_TIMEOUT_S)

        path = unquote(urlsplit(target).path)
        if path == "/events":
            if method != "GET":
                await self._respond(writer, 405, extra=["Allow: GET"])
                return
            await self._serve_events(reader, writer)
        elif path == "/api/hold":
            if method != "POST":
                await self._respond(writer, 405, extra=["Allow: POST"])
                return
            await self._serve_hold(headers, body, writer)
        elif method in ("GET", "HEAD"):
            await self._serve_file(path, writer, head_only=method == "HEAD")
        else:
            await self._respond(writer, 405, extra=["Allow: GET, HEAD"])

    def _host_allowed(self, host: Optional[str]) -> bool:
        if not host:
            return False
        return host.lower() in {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    def _origin_allowed(self, origin: Optional[str]) -> bool:
        if origin is None:
            return True
        return origin.lower() in {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}

    async def _respond(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        body: Optional[bytes] = None,
        content_type: str = "text/plain; charset=utf-8",
        extra: Optional[list[str]] = None,
        head_only: bool = False,
    ) -> None:
        phrase = HTTPStatus(status).phrase
        if body is None:
            body = f"{status} {phrase}\n".encode()
        lines = [
            f"HTTP/1.1 {status} {phrase}",
            f"Content-Type: {content_type}",
            f"Content-Length: {len(body)}",
            "Cache-Control: no-store",
            "X-Content-Type-Options: nosniff",
            "Referrer-Policy: no-referrer",
            "Connection: close",
            *(extra or []),
        ]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        if not head_only:
            writer.write(body)
        await writer.drain()

    def _resolve_file(self, path: str) -> Optional[Path]:
        relative = (path or "/").lstrip("/") or DEFAULT_PAGE
        segments = relative.split("/")
        if "\\" in relative or ":" in relative or any(s in ("", ".", "..") for s in segments):
            return None
        candidate = (self.root / relative).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError:
            return None
        if candidate.suffix.lower() not in CONTENT_TYPES or not candidate.is_file():
            return None
        return candidate

    async def _serve_file(self, path: str, writer: asyncio.StreamWriter, head_only: bool) -> None:
        file = self._resolve_file(path)
        if file is None:
            await self._respond(writer, 404, b"Not found\n", head_only=head_only)
            return
        extra = []
        if file.suffix.lower() == ".html":
            extra.append(f"Content-Security-Policy: {CONTENT_SECURITY_POLICY}")
        await self._respond(
            writer,
            200,
            file.read_bytes(),
            CONTENT_TYPES[file.suffix.lower()],
            extra=extra,
            head_only=head_only,
        )

    async def _serve_hold(self, headers: dict[str, str], body: bytes, writer: asyncio.StreamWriter) -> None:
        if headers.get(HOLD_HEADER) != "1" or not self._origin_allowed(headers.get("origin")):
            await self._respond(writer, 403, b"Forbidden\n")
            return
        if not headers.get("content-type", "").lower().startswith("application/json"):
            await self._respond(writer, 415)
            return
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            await self._respond(writer, 400)
            return
        if not isinstance(data, dict) or not isinstance(data.get("hold"), bool):
            await self._respond(writer, 400)
            return
        client = self._clients.get(str(data.get("client")))
        if client is None:
            await self._respond(writer, 404, b"Unknown client\n")
            return
        self._set_hold(client, data["hold"])
        await self._respond(writer, 200, json.dumps({"hold": client.holding}).encode(), "application/json")

    def _set_hold(self, client: _Client, hold: bool) -> None:
        if client.holding == hold:
            return
        client.holding = hold
        if self._engine is not None:
            self._engine.set_pointer_hold(f"bridge:{client.id}", hold)

    async def _serve_events(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        client = _Client()
        self._clients[client.id] = client
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/event-stream; charset=utf-8\r\n"
            b"Cache-Control: no-store\r\n"
            b"X-Content-Type-Options: nosniff\r\n"
            b"Connection: keep-alive\r\n\r\n"
            b"retry: 1500\n\n"
        )
        self._write_event(writer, "hello", {"client": client.id, "version": 1})
        self._write_event(writer, "status", self._status_payload())
        await writer.drain()
        # The browser sends nothing more on this connection: a read that
        # completes means it went away (or misbehaved), so the stream ends.
        closed = asyncio.ensure_future(reader.read(1))
        try:
            while True:
                getter = asyncio.ensure_future(client.queue.get())
                done, _ = await asyncio.wait(
                    {getter, closed}, timeout=HEARTBEAT_S, return_when=asyncio.FIRST_COMPLETED
                )
                if getter not in done:
                    getter.cancel()
                if closed in done:
                    break
                if getter in done:
                    item = getter.result()
                    if item is None:
                        break
                    self._write_event(writer, *item)
                else:
                    writer.write(b": ping\n\n")
                await writer.drain()
        finally:
            closed.cancel()
            self._clients.pop(client.id, None)
            self._set_hold(client, False)

    @staticmethod
    def _write_event(writer: asyncio.StreamWriter, kind: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data, separators=(",", ":"))
        writer.write(f"event: {kind}\ndata: {payload}\n\n".encode("utf-8"))
