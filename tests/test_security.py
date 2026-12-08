"""Host allowlist, WebSocket Origin validation, write-endpoint guard and /healthz."""
from __future__ import annotations

import unittest

from fastapi import Depends, FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware

from tests.asgi_util import http, http_json, websocket
from vibeobservatory import security, server

LOCAL = {"host": "127.0.0.1:8765"}


class TestHostAndOrigin(unittest.TestCase):
    def test_allowed_hosts_defaults_and_extras(self) -> None:
        hosts = security.allowed_hosts(bind_host="0.0.0.0", extra="obs.example.ts.net, ::1")
        self.assertEqual(hosts[:3], ["localhost", "127.0.0.1", "[::1]"])
        self.assertIn("obs.example.ts.net", hosts)
        self.assertNotIn("0.0.0.0", hosts)
        self.assertIn("192.168.1.5", security.allowed_hosts(bind_host="192.168.1.5", extra=""))

    def test_origin_allowed(self) -> None:
        hosts = security.allowed_hosts(bind_host="", extra="*.example.com")
        self.assertTrue(security.origin_allowed("http://localhost:8765", hosts, "localhost:8765"))
        self.assertTrue(security.origin_allowed("http://[::1]:8765", hosts, "[::1]:8765"))
        self.assertTrue(security.origin_allowed("https://a.example.com", hosts, "a.example.com:443"))
        self.assertFalse(security.origin_allowed("https://evil.test", hosts))
        self.assertFalse(security.origin_allowed("http://localhost.evil.test", hosts))
        self.assertFalse(security.origin_allowed("null", hosts))
        self.assertFalse(security.origin_allowed("file://", hosts))
        self.assertFalse(security.origin_allowed(None, hosts))

    def test_server_rejects_foreign_host_dns_rebinding(self) -> None:
        status, _, _ = http(server.app, "GET", "/healthz", {"host": "attacker.example:8765"})
        self.assertEqual(status, 400)
        for host in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765"):
            status, body = http_json(server.app, "/healthz", {"host": host})
            self.assertEqual(status, 200, host)
            self.assertIn(body["status"], ("ok", "degraded"))
            self.assertIn("collector", body)

    def test_websocket_origin(self) -> None:
        self.assertEqual(websocket(server.app, "/ws", {**LOCAL, "origin": "http://127.0.0.1:5173"}), "rejected")
        self.assertEqual(websocket(server.app, "/ws", {**LOCAL, "origin": "http://127.0.0.1:8765"}), "accepted")
        self.assertEqual(websocket(server.app, "/ws", LOCAL), "accepted")  # non-browser client: no Origin
        self.assertEqual(websocket(server.app, "/ws", {**LOCAL, "origin": "https://evil.test"}), "rejected")
        self.assertEqual(websocket(server.app, "/ws", {"host": "evil.test", "origin": "http://evil.test"}), "rejected")

    def test_unsafe_methods_need_allowed_origin(self) -> None:
        status, _, _ = http(server.app, "POST", "/api/status", {**LOCAL, "origin": "http://127.0.0.1:5173"})
        self.assertEqual(status, 403)

    def test_proxy_headers_without_token(self) -> None:
        for name in ("x-forwarded-for", "forwarded", "x-real-ip"):
            headers = {**LOCAL, name: "192.0.2.1"}
            self.assertEqual(http(server.app, "GET", "/healthz", headers)[0], 403)
            self.assertEqual(websocket(server.app, "/ws", headers), "rejected")
        status, _, _ = http(server.app, "POST", "/api/status", {**LOCAL, "origin": "https://evil.test"})
        self.assertEqual(status, 403)
        status, _, _ = http(server.app, "POST", "/api/status", LOCAL)  # no Origin at all
        self.assertEqual(status, 403)

    def test_write_guard_dependency(self) -> None:
        app = FastAPI()
        hosts = security.allowed_hosts(bind_host="", extra="")

        @app.post("/api/settings", dependencies=[Depends(security.require_write_guard)])
        def save():
            return {"saved": True}

        app.add_middleware(security.OriginGuard, hosts=hosts)
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts, www_redirect=False)
        ok = {**LOCAL, "origin": "http://127.0.0.1:8765", "content-type": "application/json"}
        self.assertEqual(http(app, "POST", "/api/settings", ok, b"{}")[0], 200)
        self.assertEqual(http(app, "POST", "/api/settings", {**ok, "origin": "http://evil.test"}, b"{}")[0], 403)
        self.assertEqual(http(app, "POST", "/api/settings", {**ok, "host": "evil.test"}, b"{}")[0], 400)
        # Defence in depth: the dependency alone also refuses a foreign Origin.
        bare = FastAPI()
        bare.post("/w", dependencies=[Depends(security.require_write_guard)])(lambda: {"saved": True})
        self.assertEqual(http(bare, "POST", "/w", {**ok, "origin": "http://evil.test"}, b"{}")[0], 403)
        self.assertEqual(http(bare, "POST", "/w", ok, b"{}")[0], 200)


if __name__ == "__main__":
    unittest.main()
