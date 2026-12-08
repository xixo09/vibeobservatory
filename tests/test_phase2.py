"""Phase 2: access token (cookie, Bearer, WebSocket), packaged web UI, scopes in Settings, T3 WSL detection."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import Depends, FastAPI

from tests.asgi_util import http, websocket
from vibeobservatory import config as cfgmod
from vibeobservatory import ingest_codex, security, server, settings, t3_backends, webui
from vibeobservatory.config import CONFIG, load_config
from vibeobservatory.db import init_db
from vibeobservatory.store import Store

TOKEN = "test-token-0123456789abcdef"
HOST = {"host": "127.0.0.1:8765"}
ORIGIN = {"origin": "http://127.0.0.1:8765"}


class TestAccessToken(unittest.TestCase):
    def setUp(self) -> None:
        self.env = mock.patch.dict(os.environ, {"OBSERVATORY_ACCESS_TOKEN": TOKEN})
        self.env.start()
        self.delay = mock.patch.object(server, "AUTH_FAIL_DELAY", 0)
        self.delay.start()

    def tearDown(self) -> None:
        self.delay.stop()
        self.env.stop()

    def cookie(self, value: str | None = None) -> dict:
        return {"cookie": f"other=1; {security.COOKIE_NAME}={value or security.session_value(TOKEN)}"}

    def test_api_needs_token(self) -> None:
        status, headers, body = http(server.app, "GET", "/api/config", HOST)
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["detail"], "authentication required")
        self.assertEqual(headers.get("www-authenticate"), "Bearer")
        self.assertEqual(http(server.app, "GET", "/api/config", {**HOST, "authorization": "Bearer wrong"})[0], 401)
        self.assertEqual(http(server.app, "GET", "/api/config", {**HOST, "authorization": f"Bearer {TOKEN}"})[0], 200)
        self.assertEqual(http(server.app, "GET", "/api/config", {**HOST, **self.cookie()})[0], 200)
        # The cookie carries a derived value, never the token itself.
        self.assertEqual(http(server.app, "GET", "/api/config", {**HOST, **self.cookie(TOKEN)})[0], 401)

    def test_healthz_stays_open_and_pages_get_sign_in(self) -> None:
        self.assertEqual(http(server.app, "GET", "/healthz", HOST)[0], 200)
        status, headers, body = http(server.app, "GET", "/", {**HOST, "accept": "text/html,*/*"})
        self.assertEqual(status, 401)
        self.assertIn(b'action="auth"', body)
        self.assertIn("no-store", headers.get("cache-control", ""))
        status, _, body = http(server.app, "GET", "/", {**HOST, "accept": "text/html", "accept-language": "es-ES,es"})
        self.assertIn("Token de acceso".encode(), body)

    def test_auth_query_does_not_authenticate(self) -> None:
        status, headers, _ = http(server.app, "GET", f"/auth?token={TOKEN}", HOST)
        self.assertEqual(status, 200)
        self.assertNotIn("set-cookie", headers)
        self.assertNotIn("location", headers)

    def test_auth_post_sets_cookie_and_redirects(self) -> None:
        status, headers, _ = http(server.app, "POST", "/auth", {**HOST, **ORIGIN}, f"token={TOKEN}".encode())
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "./")
        cookie = headers["set-cookie"]
        self.assertIn(f"{security.COOKIE_NAME}={security.session_value(TOKEN)}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("Secure", cookie)
        self.assertNotIn("Path=", cookie)  # scoped to the proxy sub-path by the browser
        self.assertNotIn(TOKEN, cookie)
        _, headers, _ = http(server.app, "POST", "/auth", {**HOST, **ORIGIN, "x-forwarded-proto": "https"}, f"token={TOKEN}".encode())
        self.assertIn("Secure", headers["set-cookie"])

    def test_auth_rejects_wrong_token(self) -> None:
        status, headers, body = http(server.app, "POST", "/auth", {**HOST, **ORIGIN}, b"token=nope")
        self.assertEqual(status, 401)
        self.assertNotIn("set-cookie", headers)
        self.assertIn(b'role="alert"', body)

    def test_auth_form_post_is_origin_checked(self) -> None:
        form = {"content-type": "application/x-www-form-urlencoded"}
        status, headers, _ = http(server.app, "POST", "/auth", {**HOST, **ORIGIN, **form}, f"token={TOKEN}".encode())
        self.assertEqual(status, 303)
        self.assertIn(security.session_value(TOKEN), headers["set-cookie"])
        status, _, _ = http(server.app, "POST", "/auth", {**HOST, **form}, f"token={TOKEN}".encode())
        self.assertEqual(status, 403)

    def test_logout_clears_cookie(self) -> None:
        status, headers, _ = http(server.app, "GET", "/auth?logout=1", {**HOST, **self.cookie()})
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["set-cookie"])

    def test_websocket_needs_cookie_or_bearer(self) -> None:
        self.assertEqual(websocket(server.app, "/ws", {**HOST, **ORIGIN}), "rejected")
        self.assertEqual(websocket(server.app, "/ws", {**HOST, **ORIGIN, **self.cookie("bad")}), "rejected")
        self.assertEqual(websocket(server.app, "/ws", {**HOST, **ORIGIN, **self.cookie()}), "accepted")
        self.assertEqual(websocket(server.app, "/ws", {**HOST, "authorization": f"Bearer {TOKEN}"}), "accepted")
        # Origin is still checked with a valid session.
        self.assertEqual(websocket(server.app, "/ws", {**HOST, "origin": "https://evil.test", **self.cookie()}), "rejected")

    def test_write_endpoints_need_token_host_and_origin(self) -> None:
        body = json.dumps({"secrets_visible": True}).encode()
        h = {**HOST, **ORIGIN, "content-type": "application/json"}
        self.assertEqual(http(server.app, "PUT", "/api/settings", h, body)[0], 401)
        app = FastAPI()

        @app.post("/w", dependencies=[Depends(security.require_write_guard)])
        def w():
            return {"ok": True}

        self.assertEqual(http(app, "POST", "/w", {**HOST, **ORIGIN})[0], 401)
        self.assertEqual(http(app, "POST", "/w", {**HOST, **ORIGIN, **self.cookie()})[0], 200)
        self.assertEqual(http(app, "POST", "/w", {**HOST, **self.cookie()})[0], 403)  # still needs Origin

    def test_without_token_auth_redirects_home(self) -> None:
        with mock.patch.dict(os.environ, {"OBSERVATORY_ACCESS_TOKEN": ""}):
            self.assertEqual(http(server.app, "GET", "/api/config", HOST)[0], 200)
            status, headers, _ = http(server.app, "GET", "/auth", HOST)
            self.assertEqual(status, 303)
            self.assertNotIn("set-cookie", headers)


class TestPackagedFrontend(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.web = self.root / "web"
        (self.web / "assets").mkdir(parents=True)
        (self.web / "index.html").write_text('<script src="./assets/app.js"></script>', encoding="utf-8")
        (self.web / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
        (self.web / "favicon.svg").write_text("<svg/>", encoding="utf-8")
        (self.root / "secret.txt").write_text("outside", encoding="utf-8")

    def tearDown(self) -> None:
        self.td.cleanup()

    def test_resolution_order(self) -> None:
        with mock.patch.dict(os.environ, {"OBSERVATORY_FRONTEND_DIR": str(self.web)}):
            self.assertEqual(webui.frontend_dir(), self.web)
        with mock.patch.dict(os.environ, {"OBSERVATORY_FRONTEND_DIR": str(self.root / "missing")}):
            self.assertIsNone(webui.frontend_dir())
        # Installed wheel: no source checkout around, the copy inside the package is used (importlib.resources).
        pkg = self.root / "pkg"
        pkg.mkdir()
        (pkg / "web").symlink_to(self.web, target_is_directory=True) if os.name != "nt" else \
            __import__("shutil").copytree(self.web, pkg / "web")
        env = {k: v for k, v in os.environ.items() if k != "OBSERVATORY_FRONTEND_DIR"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(webui, "ROOT", self.root / "site-packages"), \
                mock.patch.object(webui.resources, "files", return_value=pkg):
            self.assertEqual(webui.frontend_dir(), pkg / "web")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(webui, "ROOT", self.root / "site-packages"), \
                mock.patch.object(webui.resources, "files", return_value=self.root / "empty"):
            self.assertIsNone(webui.frontend_dir())

    def test_serving(self) -> None:
        app = FastAPI()
        webui.mount_frontend(app, self.web)
        status, headers, body = http(app, "GET", "/")
        self.assertEqual((status, headers.get("cache-control")), (200, "no-cache"))
        self.assertIn(b"./assets/app.js", body)
        self.assertEqual(http(app, "GET", "/assets/app.js")[2], b"console.log(1)")
        self.assertEqual(http(app, "GET", "/favicon.svg")[2], b"<svg/>")
        self.assertIn(b"./assets/app.js", http(app, "GET", "/some/deep/route")[2])  # SPA fallback
        self.assertNotIn(b"outside", http(app, "GET", "/../secret.txt")[2])
        self.assertNotIn(b"outside", http(app, "GET", "/%2e%2e/secret.txt")[2])


class TestScopesSettings(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        (self.dir / "config.json").write_text(json.dumps({
            "schema_version": 1, "discovery": {"t3": False, "standalone": False, "env": False},
            "client_mode": "clear", "client_roots": [r"C:\legacy\Clients"], "private_roots": [r"C:\legacy\Private"],
            "state_files": ["STATE.md"],
        }), encoding="utf-8")
        self.cfg = load_config(self.dir)
        self.patch = mock.patch.object(CONFIG, "data_dir", self.dir)
        self.patch.start()

    def tearDown(self) -> None:
        self.patch.stop()
        self.td.cleanup()

    def put(self, body: dict, headers: dict | None = None):
        h = {**HOST, "content-type": "application/json", **(headers if headers is not None else ORIGIN)}
        with mock.patch.object(server, "CONFIG", self.cfg):
            return http(server.app, "PUT", "/api/settings", h, json.dumps(body).encode())

    def test_view_lists_scopes_including_legacy_keys(self) -> None:
        with mock.patch("vibeobservatory.settings.discover_agents", return_value=[]):
            view = settings.view(self.cfg)
        self.assertEqual([(s["root"], s["kind"]) for s in view["scopes"]],
                         [(r"C:\legacy\Clients", "client"), (r"C:\legacy\Private", "private")])

    def test_write_replaces_scopes_and_legacy_keys(self) -> None:
        scopes = [{"root": r"C:\work\Clients", "kind": "client", "label_mode": "label", "name": "Clients"},
                  {"root": "/home/dev/oss", "kind": "open-source"}]
        status, _, body = self.put({"scopes": scopes})
        self.assertEqual(status, 200, body)
        doc = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["scopes"], [scopes[0], {"root": "/home/dev/oss", "kind": "open-source", "label_mode": "clear"}])
        self.assertNotIn("client_roots", doc)
        self.assertNotIn("private_roots", doc)
        self.assertEqual(doc["state_files"], ["STATE.md"])  # untouched keys survive
        self.assertTrue((self.dir / "config.json.bak").exists())
        reloaded = load_config(self.dir, discover=False)
        self.assertEqual([s.root for s in reloaded.scopes], [r"C:\work\Clients", "/home/dev/oss"])
        self.assertEqual(json.loads(body)["scopes"][0]["label_mode"], "label")
        # Empty list clears every scope.
        self.assertEqual(self.put({"scopes": []})[0], 200)
        self.assertEqual(load_config(self.dir, discover=False).scopes, [])

    def test_scope_validation_and_guards(self) -> None:
        for bad in ([{"root": "relative/path", "kind": "client"}],
                    [{"root": r"C:\x", "kind": "Bad Kind"}],
                    [{"root": r"C:\x", "kind": "client", "label_mode": "hidden"}],
                    [{"root": r"C:\x"}, {"root": "c:/X/", "kind": "client"}],
                    [{"root": ""}]):
            self.assertEqual(self.put({"scopes": bad})[0], 422, bad)
        self.assertEqual(self.put({"scopes": []}, headers={})[0], 403)
        self.assertEqual(self.put({"scopes": []}, headers={"origin": "http://evil.example"})[0], 403)
        doc = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        self.assertIn("client_roots", doc)  # nothing written by rejected requests


class TestT3Backends(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.win = self.root / "win" / ".t3" / "userdata"
        self.win.mkdir(parents=True)
        self.wsl = self.root / "wsl" / "home" / "dev" / ".t3" / "userdata"
        self.wsl.mkdir(parents=True)
        (self.wsl / "statev2.sqlite").write_bytes(b"")

    def tearDown(self) -> None:
        t3_backends._CACHE.clear()
        self.td.cleanup()

    def desktop(self, data: dict) -> None:
        (self.win / "desktop-settings.json").write_text(json.dumps(data), encoding="utf-8")

    def test_wsl_backend_flag(self) -> None:
        self.assertEqual(t3_backends.wsl_backend({"wslBackendEnabled": True, "wslDistro": "Ubuntu-24.04"}), "Ubuntu-24.04")
        self.assertIsNone(t3_backends.wsl_backend({"wslBackendEnabled": False, "wslDistro": "Ubuntu"}))
        self.assertIsNone(t3_backends.wsl_backend({"wslBackendEnabled": True, "wslDistro": r"..\evil"}))
        self.assertIsNone(t3_backends.wsl_backend({"wslBackendEnabled": True}))
        self.assertEqual(t3_backends.read_desktop_settings(self.root / "none"), {})

    def test_userdata_listing(self) -> None:
        self.assertEqual(t3_backends._userdata_under(self.root / "wsl" / "home"), [self.wsl])
        mnt = self.root / "mnt"
        users = mnt / "c" / "Users" / "dev" / ".t3" / "userdata"
        users.mkdir(parents=True)
        (users / "statev2.sqlite").write_bytes(b"")
        (mnt / "wsl").mkdir()  # not a drive letter
        self.assertEqual(t3_backends.windows_userdata_dirs(mnt), [users])

    @unittest.skipUnless(os.name == "nt", "WSL detection from the Windows side")
    def test_windows_side_detection_selects_backend_with_db(self) -> None:
        self.desktop({"wslBackendEnabled": True, "wslDistro": "Ubuntu"})
        with mock.patch.object(t3_backends, "wsl_userdata_dirs", return_value=[self.wsl]) as m:
            found = t3_backends.detect(self.win)
        m.assert_called_once_with("Ubuntu")
        self.assertEqual([(b.kind, b.has_db, b.selected) for b in found], [("windows", False, False), ("wsl", True, True)])
        self.assertEqual(found[1].distro, "Ubuntu")
        # An explicit T3 folder always wins, even without a database yet.
        with mock.patch.object(t3_backends, "wsl_userdata_dirs", return_value=[self.wsl]):
            self.assertTrue(t3_backends.detect(self.win, explicit=True)[0].selected)
        # T3 without the WSL switch: the UNC paths are never touched.
        self.desktop({"wslBackendEnabled": False, "wslDistro": "Ubuntu"})
        with mock.patch.object(t3_backends, "wsl_userdata_dirs") as m:
            self.assertEqual(len(t3_backends.detect(self.win)), 1)
        m.assert_not_called()

    def test_config_falls_back_to_detected_backend(self) -> None:
        data = self.root / "data"
        data.mkdir()
        (data / "config.json").write_text(json.dumps({"discovery": {"t3": True, "standalone": False, "env": False}}),
                                          encoding="utf-8")
        chosen = t3_backends.T3Backend(kind="wsl", dir=str(self.wsl), has_db=True, selected=True)
        env = {k: v for k, v in os.environ.items() if k != "OBSERVATORY_T3_DIR"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(cfgmod, "HOME", self.root / "win"), \
                mock.patch.object(t3_backends, "detect", return_value=[chosen]) as m:
            cfg = load_config(data)
        m.assert_called_once()
        self.assertEqual(cfg.t3_dir, self.wsl)
        self.assertEqual(cfg.t3_db, self.wsl / "statev2.sqlite")
        # An explicit OBSERVATORY_T3_DIR is never replaced.
        with mock.patch.dict(os.environ, {"OBSERVATORY_T3_DIR": str(self.win)}), \
                mock.patch.object(t3_backends, "detect", return_value=[chosen]) as m:
            cfg = load_config(data)
        m.assert_not_called()
        self.assertEqual(cfg.t3_dir, self.win)

    def test_status_view_marks_the_folder_being_read(self) -> None:
        with mock.patch.object(cfgmod, "t3_dir_default", return_value=self.win):
            view = t3_backends.status_view(self.wsl)
        self.assertEqual(sum(b["selected"] for b in view), 1)
        self.assertEqual(next(b for b in view if b["selected"])["dir"], str(self.wsl))


class TestCodexInstructionsRegression(unittest.TestCase):
    def test_agents_md_world_state_and_file_change_in_one_rollout(self) -> None:
        """A local `paths` variable used to shadow the `paths` module (UnboundLocalError on AGENTS.md events)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            con = init_db(root / "obs.sqlite")
            store = Store(con)
            tid = "33333333-3333-3333-3333-333333333333"
            rollout = root / "sessions" / f"rollout-2026-12-08-{tid}.jsonl"
            rollout.parent.mkdir(parents=True)
            rows = [
                {"type": "session_meta", "timestamp": "2026-12-08T10:00:00.000Z",
                 "payload": {"cwd": r"C:\work\Demo", "originator": "t3-code"}},
                {"type": "world_state", "timestamp": "2026-12-08T10:00:01.000Z",
                 "payload": {"full": True, "state": {"agents_md": {"text": "rules " * 50, "directory": r"C:\work\Demo"}}}},
                {"type": "event_msg", "timestamp": "2026-12-08T10:00:02.000Z",
                 "payload": {"type": "item_completed", "item": {
                     "id": "fc1", "type": "FileChange", "changes": {r"C:\work\Demo\main.py": {"kind": "update"}}}}},
            ]
            rollout.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            ingest_codex.ingest_file(store, str(rollout))
            con.commit()
            kinds = {r[0]: r[1] for r in con.execute(
                "SELECT kind, target FROM events WHERE session_key = ?", (f"codex:{tid}",))}
            con.close()
        self.assertIn("instructions", kinds)
        self.assertTrue(kinds["instructions"].endswith("AGENTS.md"))
        self.assertIn("file_write", kinds)


if __name__ == "__main__":
    unittest.main()
