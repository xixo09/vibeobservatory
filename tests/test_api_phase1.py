"""Phase 1 API contract: children[] with observed lifecycle, tool_use_id dedup, light /api/agents vs /api/map,
resource cache, and the guarded Settings endpoint."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from vibeobservatory import server, settings
from vibeobservatory.config import CONFIG, load_config
from vibeobservatory.db import init_db
from vibeobservatory.resources import session_resources
from vibeobservatory.store import Store

from .asgi_util import http

HOST = {"host": "127.0.0.1:8765"}
ORIGIN = {"origin": "http://127.0.0.1:8765"}


def ts(seconds_ago: float) -> str:
    return server.iso(datetime.now(timezone.utc) - timedelta(seconds=seconds_ago))


def build_db(path: Path) -> None:
    """One open T3 thread whose Claude session launched four subagents:
    a1 finished (tool_result observed), a2 still running (no result yet), a3 background (result = launch ack,
    transcript kept moving), a4 launched early in the turn and finished long before the window."""
    con = init_db(path)
    con.execute("INSERT INTO t3_threads (thread_id, title, project_title, provider_instance, created_at, updated_at,"
                " run_status) VALUES ('t1', 'Main', 'Demo', 'claude', ?, ?, 'running')", (ts(7200), ts(5)))
    con.execute("INSERT INTO t3_native (native_id, thread_id) VALUES ('p', 't1')")
    st = Store(con)
    parent = "claude:p"
    st.upsert_session(parent, ts(7000), provider="claude", profile="claude-main", native_id="p", agent_kind="main",
                      cwd=r"C:\work\demo", project_label="demo", model="claude-x")
    st.upsert_session(parent, ts(1))
    st.add_event(parent, ts(7000), "prompt", "user", "claude_jsonl", "p:prompt")
    for i, (tid, ago) in enumerate([("tu1", 600), ("tu2", 300), ("tu3", 200), ("tu4", 6900), ("tu9", 100)]):
        detail = {"subagent_type": "web-fetch", "background": True} if tid == "tu3" else {"subagent_type": "web-fetch"}
        st.add_event(parent, ts(ago), "subagent", "agent", "claude_jsonl", f"{parent}:{tid}", tool="Agent",
                     target=f"web-fetch: task {i}", tool_use_id=tid, detail=detail)
    st.add_event(parent, ts(50), "file_write", "project", "claude_jsonl", f"{parent}:w1", tool="Write",
                 target=r"C:\work\demo\out.md")
    children = {"a1": ("tu1", 600, 400), "a2": ("tu2", 300, 2), "a3": ("tu3", 200, 1), "a4": ("tu4", 6900, 6800)}
    for agent, (tid, start, last) in children.items():
        key = f"{parent}/{agent}"
        st.upsert_session(key, ts(start), provider="claude", profile="claude-main", native_id="p", agent_kind="subagent",
                          parent_session_key=parent, parent_tool_use_id=tid, agent_type="web-fetch", cwd=r"C:\work\demo")
        st.upsert_session(key, ts(last))
        st.add_event(key, ts(last), "web_fetch", "internet", "claude_jsonl", f"{key}:f", tool="WebFetch",
                     target="https://example.com/x")
    st.set_tool_result(parent, "tu1", 1200, False, ts(390))
    st.set_tool_result(parent, "tu3", 40, False, ts(199))   # background ack
    st.set_tool_result(parent, "tu4", 900, True, ts(6790))  # failed, long ago
    st.refresh_stats(st.pop_touched())
    con.commit()
    con.close()


class TestFleetContract(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.db = Path(self.td.name) / "observatory.sqlite"
        build_db(self.db)
        self.patch = mock.patch.object(CONFIG, "db_path", self.db)
        self.patch.start()
        server.resource_cache.data.clear()

    def tearDown(self) -> None:
        self.patch.stop()
        self.td.cleanup()

    def children(self) -> dict[str, dict]:
        a = next(x for x in server.agents(minutes=30)["agents"] if x["thread_id"] == "t1")
        return {c["session_key"].rsplit("/", 1)[1]: c for c in a["children"]}

    def test_children_lifecycle_from_tool_result(self) -> None:
        kids = self.children()
        self.assertEqual(kids["a1"]["status"], "done")
        self.assertEqual(kids["a1"]["status_evidence"], "observed")
        self.assertEqual(kids["a1"]["finished_evidence"], "observed")
        self.assertEqual(kids["a1"]["finished_at"][:19], ts(390)[:19])
        self.assertEqual(kids["a2"]["status"], "running")
        self.assertEqual(kids["a2"]["status_evidence"], "observed")
        self.assertIsNone(kids["a2"]["finished_at"])
        # Background launch: the result was only the ack; recency (inferred) says it still runs.
        self.assertEqual(kids["a3"]["status"], "running")
        self.assertEqual(kids["a3"]["status_evidence"], "inferred")

    def test_children_of_current_turn_survive_the_window(self) -> None:
        kids = self.children()
        self.assertIn("a4", kids)  # finished ~2 h ago but launched in the current turn
        self.assertEqual(kids["a4"]["status"], "error")
        self.assertEqual(list(kids), ["a4", "a1", "a2", "a3"])  # launch order

    def test_agents_is_light_and_map_carries_resources(self) -> None:
        a = next(x for x in server.agents(minutes=30)["agents"] if x["thread_id"] == "t1")
        self.assertNotIn("resources", a["session"])
        self.assertTrue(all("resources" not in c for c in a["children"]))
        self.assertGreaterEqual(a["session"]["audit"]["writes"], 1)
        self.assertNotIn("subagents", a)
        m = next(x for x in server.resource_map(minutes=30)["agents"] if x["thread_id"] == "t1")
        self.assertIn("resources", m["session"])
        self.assertTrue(all("resources" in c for c in m["children"]))

    def test_map_focus_thread(self) -> None:
        self.assertEqual([a["thread_id"] for a in server.resource_map(minutes=30, thread="t1")["agents"]], ["t1"])
        self.assertEqual(server.resource_map(minutes=30, thread="nope")["agents"], [])

    def test_resolved_spawns_are_deduplicated(self) -> None:
        import sqlite3
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        try:
            touches = session_resources(con, "claude:p", "", r"C:\work\demo")
            raw = session_resources(con, "claude:p", "", r"C:\work\demo", dedup=False)
        finally:
            con.close()
        spawns = [t for t in touches if t["g"] == "agent"]
        self.assertEqual([t["i"] for t in spawns], ["task 4"])  # only tu9 has no child session
        self.assertEqual(len([t for t in raw if t["g"] == "agent"]), 5)

    def test_resource_cache_hits_until_a_new_event(self) -> None:
        server.agents(minutes=30)
        misses = server.resource_cache.misses
        server.agents(minutes=30)
        self.assertEqual(server.resource_cache.misses, misses)
        con = init_db(self.db)
        Store(con).add_event("claude:p", ts(0), "file_read", "project", "claude_jsonl", "claude:p:r9",
                             target=r"C:\work\demo\a.md")
        con.commit()
        con.close()
        server.agents(minutes=30)
        self.assertEqual(server.resource_cache.misses, misses + 1)


class TestSettings(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)
        (self.dir / "config.json").write_text(json.dumps({
            "schema_version": 1, "discovery": {"t3": False, "standalone": False, "env": False},
            "client_mode": "clear", "scopes": [{"root": r"C:\work\Clients", "kind": "client"}],
            "profile_scope": {"legacy": "personal"}, "claude_profiles": {"legacy": r"C:\Users\dev\.claude-old"},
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

    def test_write_needs_origin(self) -> None:
        status, _, _ = self.put({"secrets_visible": False}, headers={})
        self.assertEqual(status, 403)
        status, _, _ = self.put({"secrets_visible": False}, headers={"origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertNotIn("secrets_visible", json.loads((self.dir / "config.json").read_text(encoding="utf-8")))

    def test_quota_consent_is_enforced_by_api(self) -> None:
        status, _, _ = self.put({"quota_commands": True})
        self.assertEqual(status, 400)
        status, _, raw = self.put({"quota_commands_consent": "accepted"})
        self.assertEqual(status, 200)
        accepted = json.loads(raw)
        self.assertTrue(accepted["quota_command_claude"])
        self.assertTrue(accepted["quota_command_agy"])
        status, _, raw = self.put({"quota_commands_consent": "declined"})
        self.assertEqual(status, 200)
        declined = json.loads(raw)
        self.assertFalse(declined["quota_commands"])
        self.assertFalse(declined["quota_command_claude"])
        self.assertFalse(declined["quota_command_agy"])
        status, _, _ = self.put({"quota_command_agy": True})
        self.assertEqual(status, 400)

    def test_write_merges_and_keeps_other_keys(self) -> None:
        status, _, body = self.put({"secrets_visible": False, "vault_roots": [r"C:\Users\dev\Notes", ""],
                                    "agents": [{"id": "legacy", "driver": "claude", "home": r"C:\Users\dev\.claude-old",
                                                "label": "Old", "enabled": False}]})
        self.assertEqual(status, 200, body)
        doc = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["client_mode"], "clear")
        self.assertEqual(doc["scopes"], [{"root": r"C:\work\Clients", "kind": "client"}])
        self.assertFalse(doc["secrets_visible"])
        self.assertEqual(doc["vault_roots"], [r"C:\Users\dev\Notes"])
        self.assertEqual(doc["profiles"], [{"id": "legacy", "driver": "claude", "home": r"C:\Users\dev\.claude-old",
                                            "scope": "personal", "label": "Old", "enabled": False}])
        self.assertTrue((self.dir / "config.json.bak").exists())
        view = json.loads(body)
        self.assertFalse(view["secrets_visible"])
        self.assertEqual([a["enabled"] for a in view["agents"] if a["id"] == "legacy"], [False])
        self.assertEqual(load_config(self.dir).profile_scope.get("legacy"), None)  # disabled: not resolved

    def test_validation(self) -> None:
        status, _, _ = self.put({"vault_roots": ["relative/notes"]})
        self.assertEqual(status, 422)
        status, _, _ = self.put({"agents": [{"id": "../x", "driver": "claude"}]})
        self.assertEqual(status, 422)
        status, _, _ = self.put({"agents": [{"id": "x", "driver": "other"}]})
        self.assertEqual(status, 422)

    @mock.patch("vibeobservatory.discovery.discover_agents", return_value=[])
    @mock.patch("vibeobservatory.settings.discover_agents", return_value=[])
    def test_first_run_skip_creates_minimal_file(self, *_mocks) -> None:
        empty = self.dir / "fresh"
        body = settings.SettingsIn()
        view = settings.save(empty, body, self.cfg)
        self.assertEqual(json.loads((empty / "config.json").read_text(encoding="utf-8")), {"schema_version": 1})
        self.assertTrue(view["config_file"])

    @mock.patch("vibeobservatory.discovery.discover_agents", return_value=[])
    @mock.patch("vibeobservatory.settings.discover_agents", return_value=[])
    def test_saved_config_is_visible_before_the_collector_reloads(self, *_mocks) -> None:
        fresh = self.dir / "first-run"
        self.cfg = load_config(fresh, discover=False)

        def get(path: str) -> dict:
            with mock.patch.object(server, "CONFIG", self.cfg):
                return json.loads(http(server.app, "GET", path, HOST)[2])

        self.assertFalse(get("/api/config")["config_file"])
        self.assertEqual(self.put({"vault_roots": [r"C:\Users\dev\Notes"]})[0], 200)
        self.assertEqual(self.cfg.loaded_from, "")  # live configuration not swapped by the request
        self.assertTrue(get("/api/config")["config_file"])  # otherwise the setup wizard opens again
        self.assertTrue(get("/api/config")["has_vault"])
        self.assertEqual(get("/api/settings")["vault_roots"], [r"C:\Users\dev\Notes"])

    @mock.patch("vibeobservatory.settings.discover_agents", return_value=[])
    def test_view_without_config_file(self, _mock) -> None:
        cfg = load_config(self.dir / "none", discover=False)
        self.assertFalse(settings.view(cfg)["config_file"])


if __name__ == "__main__":
    unittest.main()
