"""Unit tests for T3 contextUsage, session_stats parity, server endpoints, and collector hot/cold polling."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from vibeobservatory import collector, ingest_t3, server
from vibeobservatory.config import CONFIG
from vibeobservatory.db import backfill_session_stats, init_db
from vibeobservatory.store import Store


def _make_fake_t3_db(path: Path) -> None:
    con = sqlite3.connect(str(path))
    con.executescript("""
        CREATE TABLE projection_projects (project_id TEXT PRIMARY KEY, title TEXT, workspace_root TEXT);
        CREATE TABLE orchestration_v2_projection_threads (
            thread_id TEXT PRIMARY KEY, project_id TEXT, title TEXT, provider_instance_id TEXT,
            created_at TEXT, archived_at TEXT, updated_at TEXT, deleted_at TEXT, payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_provider_turns (
            thread_id TEXT, status TEXT, started_at TEXT
        );
        CREATE TABLE orchestration_v2_projection_runtime_requests (
            thread_id TEXT, status TEXT, created_at TEXT, kind TEXT
        );
        CREATE TABLE orchestration_v2_projection_provider_threads (
            thread_id TEXT, updated_at TEXT, payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_subagents (
            thread_id TEXT, child_thread_id TEXT, origin TEXT, status TEXT, payload_json TEXT
        );
    """)
    con.execute("INSERT INTO projection_projects VALUES ('p1', 'Observatory', 'C:\\work\\tools\\observatory')")
    con.execute(
        "INSERT INTO orchestration_v2_projection_threads VALUES ('t1','p1','Hilo Gemini','antigravity',"
        "'2026-12-08T09:00:00Z',NULL,'2026-12-08T10:00:00Z',NULL,'{}')"
    )
    con.execute("INSERT INTO orchestration_v2_projection_provider_turns VALUES ('t1','running','2026-12-08T10:00:00Z')")
    # Two rows: an older row without maxTokens and a newer one with maxTokens=1048576.
    con.execute(
        "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('t1','2026-12-08T09:00:00Z',?)",
        (json.dumps({"nativeThreadRef": {"nativeId": "conv-1"}}),),
    )
    con.execute(
        "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('t1','2026-12-08T10:00:00Z',?)",
        (json.dumps({"nativeThreadRef": {"nativeId": "conv-1"}, "contextUsage": {"usedTokens": 120000, "maxTokens": 1048576}}),),
    )
    con.commit()
    con.close()


class TestT3StatsAndServer(unittest.TestCase):
    def test_t3_max_context_stats_backfill_and_api(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t3_db = root / "statev2.sqlite"
            obs_db = root / "observatory.sqlite"
            _make_fake_t3_db(t3_db)

            con = init_db(obs_db)
            with mock.patch.object(CONFIG, "t3_db", t3_db):
                res = ingest_t3.refresh(con)
            self.assertEqual(res["threads"], 1)

            th = con.execute("SELECT * FROM t3_threads WHERE thread_id = 't1'").fetchone()
            self.assertEqual(th["max_context_tokens"], 1048576)

            store = Store(con)
            today = time.strftime("%Y-%m-%d", time.gmtime())
            store.upsert_session("gemini:conv-1", f"{today}T10:00:00.000Z",
                                 provider="gemini", profile="gemini", native_id="conv-1",
                                 entrypoint="t3-code", project_label="Observatory", model="gemini-4-neon-high")
            store.add_usage("gemini:conv-1", "r1", f"{today}T10:00:01.000Z", "gemini-4-neon-high", 2000, 8000, 0, 500, 0, 10000)
            store.add_usage("gemini:conv-1", "r2", f"{today}T10:00:05.000Z", "gemini-4-neon-high", 1000, 19000, 0, 700, 0, 20000)
            store.add_event("gemini:conv-1", f"{today}T10:00:02.000Z", "file_read", "project", "gemini_jsonl", "e1", target="app.py")
            store.add_event("gemini:conv-1", f"{today}T10:00:03.000Z", "compaction", "instructions", "gemini_jsonl", "e2", target="auto")
            # Clear stats to test backfill_session_stats first
            con.execute("DELETE FROM session_stats")
            con.commit()

            filled = backfill_session_stats(con)
            self.assertEqual(filled, 1)
            st = con.execute("SELECT * FROM session_stats WHERE session_key = 'gemini:conv-1'").fetchone()
            self.assertEqual(st["responses"], 2)
            self.assertEqual(st["initial_context"], 10000)
            self.assertEqual(st["current_context"], 20000)
            self.assertEqual(st["peak_context"], 20000)
            self.assertEqual(st["output_tokens"], 1200)
            self.assertEqual(st["input_total"], 30000)
            self.assertEqual(st["compactions"], 1)
            self.assertEqual(st["event_count"], 2)

            # Update usage with MAX conflict and verify refresh_stats parity
            store.add_usage("gemini:conv-1", "r2", f"{today}T10:00:05.000Z", "gemini-4-neon-high", 1000, 19000, 0, 950, 0, 20000)
            store.refresh_stats(store.pop_touched())
            con.commit()
            st2 = con.execute("SELECT * FROM session_stats WHERE session_key = 'gemini:conv-1'").fetchone()
            self.assertEqual(st2["output_tokens"], 1450)
            con.close()

            # Verify server endpoints against this test DB
            with mock.patch.object(CONFIG, "db_path", obs_db):
                sess_resp = server.sessions(limit=50, offset=0, provider="gemini")
                self.assertEqual(len(sess_resp["sessions"]), 1)
                s0 = sess_resp["sessions"][0]
                self.assertEqual(s0["max_context_tokens"], 1048576)
                self.assertEqual(s0["current_context"], 20000)
                self.assertEqual(s0["output_tokens"], 1450)
                self.assertEqual(s0["origin"], "local")

                ag_resp = server.agents(minutes=60)
                self.assertEqual(len(ag_resp["agents"]), 1)
                self.assertEqual(ag_resp["agents"][0]["max_context_tokens"], 1048576)
                self.assertEqual(ag_resp["agents"][0]["session"]["session_key"], "gemini:conv-1")

                stats_resp = server.stats(days=14, origin="local")
                self.assertEqual(stats_resp["totals"]["responses"], 2)
                self.assertEqual(stats_resp["totals"]["output_tokens"], 1450)
                self.assertAlmostEqual(stats_resp["totals"]["cache_hit_rate"], 27000 / 30000, places=4)
                self.assertEqual(stats_resp["by_provider"][0]["label"], "Gemini")
                self.assertEqual(stats_resp["by_project"][0]["project"], "Observatory")

    def test_antigravity_subagent_idle_status_and_session_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t3_db = root / "statev2.sqlite"
            obs_db = root / "observatory.sqlite"
            _make_fake_t3_db(t3_db)

            # Add an Antigravity provider_native subagent that finished with status='idle' and call_* nativeTaskRef
            tcon = sqlite3.connect(str(t3_db))
            tcon.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('thread:subagent:ag1','p1','Antigravity Verifier','antigravity',"
                "'2026-12-08T10:00:10.000Z',NULL,'2026-12-08T10:01:00.000Z',NULL,'{}')"
            )
            tcon.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('t1','thread:subagent:ag1','provider_native','idle',?)",
                (json.dumps({"nativeTaskRef": {"driver": "antigravity", "nativeId": "call_123456"}}),),
            )
            tcon.commit()
            tcon.close()

            con = init_db(obs_db)
            with mock.patch.object(CONFIG, "t3_db", t3_db):
                ingest_t3.refresh(con)

            store = Store(con)
            store.upsert_session("gemini:conv-1", "2026-12-08T10:00:00.000Z",
                                 provider="gemini", profile="gemini", native_id="conv-1",
                                 entrypoint="t3-code", project_label="Observatory", model="gemini-4-neon-high")
            store.upsert_session("gemini:sub-conv-1", "2026-12-08T10:00:11.000Z",
                                 provider="gemini", profile="gemini", native_id="sub-conv-1",
                                 agent_kind="subagent", parent_session_key="gemini:conv-1", agent_type="self",
                                 entrypoint="t3-code", project_label="Observatory", model="gemini-4-neon-high")
            store.refresh_stats(store.pop_touched())
            con.commit()
            con.close()

            with mock.patch.object(CONFIG, "db_path", obs_db):
                ag = {a["thread_id"]: a for a in server.agents(minutes=24 * 60)["agents"]}
                sub = ag["thread:subagent:ag1"]
                self.assertEqual(sub["status"], "idle")
                self.assertIsNotNone(sub["session"])
                self.assertEqual(sub["session"]["session_key"], "gemini:sub-conv-1")
                # Must not also appear duplicated under parent's unlinked subagents list
                self.assertEqual([c["session_key"] for c in ag["t1"]["children"] if not c.get("thread_id")], [])

            # Sanity-check active / error subagent statuses
            self.assertEqual(server._thread_status({"sub_status": "running"}, ""), "working")
            self.assertEqual(server._thread_status({"sub_status": "failed"}, ""), "error")
            self.assertEqual(server._thread_status({"sub_status": "idle"}, ""), "idle")


class TestCollectorTieredPolling(unittest.TestCase):
    def test_hot_and_cold_polling_skips_untouched_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            obs_db = root / "obs.sqlite"
            hot_p = str(root / "hot.jsonl")
            cold_p = str(root / "cold.jsonl")

            ingested: list[str] = []

            def fake_ingest(provider: str, profile: str, path: str) -> int:
                ingested.append(path)
                return 0

            with (
                mock.patch.object(CONFIG, "db_path", obs_db),
                mock.patch.object(CONFIG, "cold_poll_seconds", 60.0),
                mock.patch.object(CONFIG, "hot_window_seconds", 600.0),
                mock.patch.object(collector.ingest_claude, "discover", return_value=[("claude-main", hot_p), ("claude-main", cold_p)]),
                mock.patch.object(collector.ingest_codex, "discover", return_value=[]),
                mock.patch.object(collector.ingest_gemini, "discover", return_value=[]),
                mock.patch.object(collector.ingest_t3, "refresh", return_value={}),
                mock.patch.object(collector.local_registry, "refresh", return_value=0),
            ):
                c = collector.Collector()
                c._ingest = fake_ingest  # type: ignore[method-assign]
                c.initial_import()
                self.assertEqual(len(ingested), 2)

                # Mark only hot_p as hot; cold_p is cold and _last_cold is fresh.
                now = time.monotonic()
                c._hot_until = {hot_p: now + 300.0}
                c._last_cold = now
                ingested.clear()

                c.cycle()
                self.assertEqual(ingested, [hot_p])
                self.assertEqual(c.status["files_hot"], 1)

                # Once cold_poll_seconds elapses, cold_p is swept too.
                c._last_cold = now - 65.0
                ingested.clear()
                c.cycle()
                self.assertEqual(set(ingested), {hot_p, cold_p})
                c.con.close()

    def test_multi_provider_thread_context_isolation_and_schema_migration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t3_db = root / "statev2.sqlite"
            obs_db = root / "legacy.sqlite"

            # Build a legacy Observatory DB (no session_stats, no max_context_tokens columns, legacy Gemini prompt ref)
            lcon = sqlite3.connect(str(obs_db))
            lcon.executescript("""
                CREATE TABLE sessions (
                    session_key TEXT PRIMARY KEY, provider TEXT, profile TEXT,
                    agent_kind TEXT NOT NULL DEFAULT 'main', parent_session_key TEXT,
                    parent_tool_use_id TEXT, agent_type TEXT, native_id TEXT, entrypoint TEXT,
                    client_version TEXT, cwd TEXT, project_label TEXT, scope TEXT,
                    client_label TEXT, account_label TEXT, model TEXT, title TEXT,
                    started_at TEXT, last_at TEXT, source_file TEXT
                );
                CREATE TABLE events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, session_key TEXT NOT NULL, ts TEXT NOT NULL,
                    kind TEXT NOT NULL, category TEXT NOT NULL, tool TEXT, target TEXT,
                    evidence TEXT NOT NULL DEFAULT 'observed', source TEXT NOT NULL,
                    source_ref TEXT NOT NULL UNIQUE, tool_use_id TEXT, result_chars INTEGER,
                    is_error INTEGER, est_tokens INTEGER, detail TEXT
                );
                CREATE TABLE usage (
                    session_key TEXT NOT NULL, response_id TEXT NOT NULL, ts TEXT NOT NULL, model TEXT,
                    input_tokens INTEGER DEFAULT 0, cache_read_tokens INTEGER DEFAULT 0,
                    cache_write_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
                    reasoning_tokens INTEGER DEFAULT 0, context_tokens INTEGER DEFAULT 0,
                    PRIMARY KEY (session_key, response_id)
                );
                CREATE TABLE ingest_state (
                    file_path TEXT PRIMARY KEY, offset INTEGER NOT NULL, size INTEGER NOT NULL,
                    mtime REAL NOT NULL, session_key TEXT, line_no INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE t3_threads (
                    thread_id TEXT PRIMARY KEY, title TEXT, project_title TEXT, project_root TEXT,
                    provider_instance TEXT, delegated_from_thread TEXT, created_at TEXT, archived INTEGER
                );
                CREATE TABLE t3_native (native_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL);
                CREATE TABLE t3_links (parent_thread TEXT NOT NULL, child_thread TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY (parent_thread, child_thread, kind));
                CREATE TABLE t3_subagents (child_thread TEXT PRIMARY KEY, parent_thread TEXT NOT NULL, native_task_id TEXT, status TEXT);
                CREATE TABLE local_sessions (native_id TEXT PRIMARY KEY, profile TEXT, host TEXT, entrypoint TEXT, first_seen TEXT, last_seen TEXT);
            """)
            lcon.execute(
                "INSERT INTO sessions (session_key, provider, profile, native_id, started_at, last_at) VALUES (?,?,?,?,?,?)",
                ("claude:nat-claude", "claude", "claude-main", "nat-claude", "2026-12-08T09:00:00.000Z", "2026-12-08T09:10:00.000Z"),
            )
            lcon.execute(
                "INSERT INTO sessions (session_key, provider, profile, native_id, started_at, last_at) VALUES (?,?,?,?,?,?)",
                ("codex:nat-codex", "codex", "codex", "nat-codex", "2026-12-08T09:15:00.000Z", "2026-12-08T09:20:00.000Z"),
            )
            lcon.execute(
                "INSERT INTO events (session_key, ts, kind, category, source, source_ref) VALUES (?,?,?,?,?,?)",
                ("gemini:legacy-g", "2026-12-08T09:00:00.000Z", "prompt", "user", "gemini_jsonl", "gemini:legacy-g:step:0"),
            )
            lcon.commit()
            lcon.close()

            # Build T3 DB where one thread switched from Claude (1M) to Codex (258400)
            _make_fake_t3_db(t3_db)
            tcon = sqlite3.connect(str(t3_db))
            tcon.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('t-multi','p1','Multi','codex',"
                "'2026-12-08T09:00:00Z',NULL,'2026-12-08T10:00:00Z',NULL,'{}')"
            )
            tcon.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('t-multi','2026-12-08T09:10:00Z',?)",
                (json.dumps({"nativeThreadRef": {"nativeId": "nat-claude"}, "contextUsage": {"maxTokens": 1000000}}),),
            )
            tcon.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('t-multi','2026-12-08T09:20:00Z',?)",
                (json.dumps({"nativeThreadRef": {"nativeId": "nat-codex"}, "contextUsage": {"maxTokens": 258400}}),),
            )
            tcon.commit()
            tcon.close()

            con = init_db(obs_db)
            # Legacy Gemini prompt source_ref migrated cleanly
            ref = con.execute("SELECT source_ref FROM events WHERE session_key = 'gemini:legacy-g'").fetchone()[0]
            self.assertEqual(ref, "gemini:legacy-g:prompt:0")

            with mock.patch.object(CONFIG, "t3_db", t3_db):
                ingest_t3.refresh(con)
            con.close()

            with mock.patch.object(CONFIG, "db_path", obs_db):
                rows = {s["session_key"]: s for s in server.sessions(limit=50)["sessions"]}
                self.assertEqual(rows["claude:nat-claude"]["max_context_tokens"], 1000000)
                self.assertEqual(rows["codex:nat-codex"]["max_context_tokens"], 258400)

    def test_real_cold_file_reactivation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            obs_db = root / "obs.sqlite"
            sid = "55555555-5555-5555-5555-555555555555"
            transcript = root / "projects" / "demo" / f"{sid}.jsonl"
            transcript.parent.mkdir(parents=True)
            transcript.write_text(
                json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-12-08T08:00:00.000Z",
                            "cwd": r"C:\work\Demo", "message": {"content": "hello"}}) + "\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(CONFIG, "db_path", obs_db),
                mock.patch.object(CONFIG, "cold_poll_seconds", 60.0),
                mock.patch.object(CONFIG, "hot_window_seconds", 600.0),
                mock.patch.object(collector.ingest_claude, "discover", return_value=[("claude-main", str(transcript))]),
                mock.patch.object(collector.ingest_codex, "discover", return_value=[]),
                mock.patch.object(collector.ingest_gemini, "discover", return_value=[]),
                mock.patch.object(collector.ingest_t3, "refresh", return_value={}),
                mock.patch.object(collector.local_registry, "refresh", return_value=0),
            ):
                c = collector.Collector()
                c.initial_import()
                # Force transcript cold and append a pure usage response (0 tool events).
                c._hot_until.clear()
                c._last_cold = time.monotonic() - 65.0
                with transcript.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "type": "assistant", "uuid": "a1", "timestamp": "2026-12-08T08:01:00.000Z",
                        "message": {"id": "m1", "model": "claude-opus-5-5",
                                    "usage": {"input_tokens": 50, "cache_read_input_tokens": 100, "output_tokens": 30},
                                    "content": [{"type": "text", "text": "done"}]},
                    }) + "\n")
                c.cycle()
                self.assertIn(str(transcript), c._hot_until)
                st = c.con.execute("SELECT responses, output_tokens FROM session_stats WHERE session_key = ?", (f"claude:{sid}",)).fetchone()
                self.assertEqual(st["responses"], 1)
                self.assertEqual(st["output_tokens"], 30)
                c.con.close()



class TestFailedCheck(unittest.TestCase):
    """Only a test, build or check whose latest run failed, with no later success, counts as left failing."""

    def shell(self, it: str, err: int, last: str, le: str = "", lo: str = "") -> dict:
        t = {"g": "shell", "it": it, "err": err, "last": last}
        if le:
            t["le"] = le
        if lo:
            t["lo"] = lo
        return t

    def test_fixed_failures_are_not_flagged(self) -> None:
        self.assertEqual(server.failed_check([
            self.shell("build", 1, "2026-01-01T10:00:00Z", le="2026-01-01T10:00:00Z"),
            self.shell("build", 0, "2026-01-01T10:05:00Z"),
        ]), "")

    def test_mixed_group_uses_last_error_and_last_success(self) -> None:
        self.assertEqual(server.failed_check([
            self.shell("tests", 2, "2026-01-01T10:09:00Z", le="2026-01-01T10:03:00Z", lo="2026-01-01T10:09:00Z"),
        ]), "")
        self.assertEqual(server.failed_check([
            self.shell("tests", 2, "2026-01-01T10:09:00Z", le="2026-01-01T10:09:00Z", lo="2026-01-01T10:03:00Z"),
        ]), "tests")

    def test_left_failing_and_other_commands_ignored(self) -> None:
        self.assertEqual(server.failed_check([
            self.shell("build", 0, "2026-01-01T10:00:00Z"),
            self.shell("build", 1, "2026-01-01T10:07:00Z", le="2026-01-01T10:07:00Z"),
            {"g": "shell", "it": "search", "err": 3, "last": "2026-01-01T10:08:00Z"},
            {"g": "mcp", "err": 1, "last": "2026-01-01T10:09:00Z"},
        ]), "build")


if __name__ == "__main__":
    unittest.main()
