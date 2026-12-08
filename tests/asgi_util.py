"""Minimal ASGI driver for tests (no httpx dependency). Paths may carry a query string (`/auth?token=x`)."""
from __future__ import annotations

import asyncio
import json


def http(app, method: str = "GET", path: str = "/", headers: dict[str, str] | None = None, body: bytes = b""):
    """Run one HTTP request through an ASGI app. Returns (status, headers, body)."""
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    path, _, query = path.partition("?")
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": query.encode(), "root_path": "", "headers": hdrs,
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8765)}
    sent: list[dict] = []
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        if messages:
            return messages.pop(0)
        await asyncio.sleep(3600)  # client stays connected (streaming responses watch for disconnects)
        return {"type": "http.disconnect"}

    async def send(msg):
        sent.append(msg)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    data = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], {k.decode(): v.decode() for k, v in start.get("headers", [])}, data


def http_json(app, path: str, headers: dict[str, str] | None = None):
    status, _, data = http(app, "GET", path, headers)
    return status, (json.loads(data) if data and status == 200 else None)


def websocket(app, path: str = "/ws", headers: dict[str, str] | None = None) -> str:
    """Open and immediately close a WebSocket. Returns 'accepted' or 'rejected'."""
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    path, _, query = path.partition("?")
    scope = {"type": "websocket", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": "ws", "path": path,
             "raw_path": path.encode(), "query_string": query.encode(), "root_path": "", "headers": hdrs, "subprotocols": [],
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8765)}
    sent: list[dict] = []
    incoming = [{"type": "websocket.connect"}, {"type": "websocket.disconnect", "code": 1000}]

    async def receive():
        if incoming:
            return incoming.pop(0)
        await asyncio.sleep(3600)

    async def send(msg):
        sent.append(msg)

    async def run():
        await asyncio.wait_for(app(scope, receive, send), 5)

    asyncio.run(run())
    if any(m["type"] == "websocket.accept" for m in sent):
        return "accepted"
    return "rejected"
