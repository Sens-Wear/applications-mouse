"""Gesture bridge: static files, request checks, event stream and pointer hold."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
import pytest_asyncio

from senswear_mouse.bridge import GestureBridge
from senswear_mouse.engine import StatusSnapshot
from senswear_mouse.game_launcher import GAME_DIR


class StubEngine:
    def __init__(self) -> None:
        self.status = StatusSnapshot(connected=True, firmware="0.1.0+0", address="AA:BB")
        self.listeners: list = []
        self.holds: dict[str, bool] = {}
        self.logs: list[tuple[str, int]] = []

    def add_imu_listener(self, listener) -> None:
        self.listeners.append(listener)

    def remove_imu_listener(self, listener) -> None:
        self.listeners.remove(listener)

    def set_pointer_hold(self, owner: str, held: bool) -> None:
        self.holds[owner] = held

    def log(self, message: str, level: int = logging.INFO) -> None:
        self.logs.append((message, level))

    def emit(self, event: dict) -> None:
        for listener in list(self.listeners):
            listener(event)


async def request(port, method, path, headers=None, body=b"", host=None):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host or f'127.0.0.1:{port}'}"]
    lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
    if body:
        lines.append(f"Content-Length: {len(body)}")
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 5.0)
    writer.close()
    head, _, payload = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), head.decode("latin-1"), payload


async def open_stream(port):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET /events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: text/event-stream\r\n\r\n".encode())
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    assert b"200 OK" in head and b"text/event-stream" in head
    return reader, writer


async def next_event(reader):
    while True:
        chunk = (await asyncio.wait_for(reader.readuntil(b"\n\n"), 5.0)).decode()
        if chunk.startswith("event:"):
            kind_line, data_line = chunk.strip().split("\n")
            return kind_line.split(": ", 1)[1], json.loads(data_line.split(": ", 1)[1])


@pytest_asyncio.fixture
async def bridge():
    engine = StubEngine()
    bridge = GestureBridge(port=0)
    await bridge.start(engine)
    assert bridge.running and bridge.port > 0
    yield bridge, engine
    await bridge.stop()


@pytest.mark.asyncio
async def test_serves_game_files_with_security_headers(bridge):
    server, engine = bridge
    status, head, body = await request(server.port, "GET", "/wizard.html")
    assert status == 200
    assert body == (GAME_DIR / "wizard.html").read_bytes()
    assert "Content-Security-Policy:" in head and "frame-ancestors 'none'" in head
    assert "Access-Control-Allow-Origin" not in head
    status, head, body = await request(server.port, "GET", "/")
    assert status == 200 and b"Ring Wizard" in body
    status, head, _ = await request(server.port, "GET", "/wizard.js")
    assert status == 200 and "text/javascript" in head
    status, head, body = await request(server.port, "HEAD", "/glide.html")
    assert status == 200 and body == b""
    assert any("Gesture bridge" in message for message, _ in engine.logs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    ["/../README.md", "/%2e%2e/README.md", "/..%5cREADME.md", "/game/../../pyproject.toml", "/missing.html", "/C:/Windows/win.ini", "/.."],
)
async def test_rejects_paths_outside_the_game_folder(bridge, path):
    server, _ = bridge
    status, _, _ = await request(server.port, "GET", path)
    assert status == 404


@pytest.mark.asyncio
async def test_rejects_foreign_hosts_and_methods(bridge):
    server, _ = bridge
    assert (await request(server.port, "GET", "/wizard.html", host="evil.example"))[0] == 403
    assert (await request(server.port, "GET", "/wizard.html", host=f"evil.example:{server.port}"))[0] == 403
    assert (await request(server.port, "GET", "/wizard.html", host=f"localhost:{server.port}"))[0] == 200
    assert (await request(server.port, "POST", "/wizard.html"))[0] == 405
    assert (await request(server.port, "OPTIONS", "/api/hold"))[0] == 405
    assert (await request(server.port, "GET", "/api/hold"))[0] == 405


@pytest.mark.asyncio
async def test_event_stream_and_pointer_hold(bridge):
    server, engine = bridge
    reader, writer = await open_stream(server.port)
    kind, hello = await next_event(reader)
    assert kind == "hello" and len(hello["client"]) == 16
    kind, status = await next_event(reader)
    assert kind == "status" and status["connected"] is True and status["firmware"] == "0.1.0+0"

    engine.emit({"kind": "gesture", "name": "flick_in", "label": "Flick in", "sensor_id": 156, "value": 4})
    engine.emit({"kind": "activity", "name": "walking", "transition": "started", "label": "Walking started"})
    assert await next_event(reader) == ("gesture", {"kind": "gesture", "name": "flick_in", "label": "Flick in", "sensor_id": 156, "value": 4})
    kind, activity = await next_event(reader)
    assert kind == "activity" and activity["label"] == "Walking started"

    engine.status = StatusSnapshot(connected=False, scanning=True)
    kind, status = await next_event(reader)
    assert kind == "status" and status["connected"] is False and status["scanning"] is True

    body = json.dumps({"client": hello["client"], "hold": True}).encode()
    json_headers = {"Content-Type": "application/json"}
    # The custom header is required, and other origins are refused.
    assert (await request(server.port, "POST", "/api/hold", json_headers, body))[0] == 403
    cross_site = {**json_headers, "X-SensWear-Bridge": "1", "Origin": "https://evil.example"}
    assert (await request(server.port, "POST", "/api/hold", cross_site, body))[0] == 403
    allowed = {**json_headers, "X-SensWear-Bridge": "1", "Origin": f"http://127.0.0.1:{server.port}"}
    bad = json.dumps({"client": "nobody", "hold": True}).encode()
    assert (await request(server.port, "POST", "/api/hold", allowed, bad))[0] == 404
    assert (await request(server.port, "POST", "/api/hold", allowed, b"{oops"))[0] == 400
    text_body = {"Content-Type": "text/plain", "X-SensWear-Bridge": "1"}
    assert (await request(server.port, "POST", "/api/hold", text_body, body))[0] == 415

    status_code, _, payload = await request(server.port, "POST", "/api/hold", allowed, body)
    assert status_code == 200 and json.loads(payload) == {"hold": True}
    owner = f"bridge:{hello['client']}"
    assert engine.holds == {owner: True}

    # Closing the page's stream releases its hold.
    writer.close()
    for _ in range(100):
        if engine.holds[owner] is False:
            break
        await asyncio.sleep(0.02)
    assert engine.holds[owner] is False


@pytest.mark.asyncio
async def test_stop_closes_streams_and_releases_holds(bridge):
    server, engine = bridge
    reader, writer = await open_stream(server.port)
    _, hello = await next_event(reader)
    headers = {"Content-Type": "application/json", "X-SensWear-Bridge": "1"}
    body = json.dumps({"client": hello["client"], "hold": True}).encode()
    assert (await request(server.port, "POST", "/api/hold", headers, body))[0] == 200
    await server.stop()
    assert engine.holds[f"bridge:{hello['client']}"] is False
    assert engine.listeners == []
    rest = await asyncio.wait_for(reader.read(), 5.0)  # the server closed the stream
    assert b"hello" not in rest
    writer.close()
    assert not server.running


@pytest.mark.asyncio
async def test_port_in_use_is_reported_not_raised():
    engine = StubEngine()
    first = GestureBridge(port=0)
    await first.start(engine)
    second = GestureBridge(port=first.port)
    await second.start(engine)
    try:
        assert not second.running
        assert any(level == logging.WARNING and "could not listen" in message for message, level in engine.logs)
    finally:
        await first.stop()
