"""Unit tests for Claude, Codex, and Gemini/Antigravity transcript ingesters."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from vibeobservatory import ingest_claude, ingest_codex, ingest_gemini
from vibeobservatory.db import init_db
from vibeobservatory.store import Store


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


class TestClaudeIngester(unittest.TestCase):
    def test_main_and_subagent_usage_dedup_and_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            con = init_db(root / "obs.sqlite")
            store = Store(con)

            sid = "11111111-1111-1111-1111-111111111111"
            main_file = root / "projects" / "demo" / f"{sid}.jsonl"
            _write_jsonl(main_file, [
                {"type": "user", "uuid": "u1", "timestamp": "2026-12-08T10:00:00.000Z", "cwd": r"C:\work\Demo",
                 "entrypoint": "t3-code", "version": "2.1.0", "message": {"content": "Hola mundo"}},
                # Same message id twice (streaming update): output_tokens should take MAX, not sum.
                {"type": "assistant", "uuid": "a1", "timestamp": "2026-12-08T10:00:02.000Z",
                 "message": {"id": "msg_1", "model": "claude-opus-5-5",
                             "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 50, "output_tokens": 20},
                             "content": [{"type": "tool_use", "id": "tu_1", "name": "Read", "input": {"file_path": r"C:\work\Demo\app.py"}}]}},
                {"type": "assistant", "uuid": "a2", "timestamp": "2026-12-08T10:00:03.000Z",
                 "message": {"id": "msg_1", "model": "claude-opus-5-5",
                             "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 50, "output_tokens": 120},
                             "content": []}},
                {"type": "user", "uuid": "u2", "timestamp": "2026-12-08T10:00:04.000Z",
                 "message": {"content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "print(1)", "is_error": False}]}},
                {"type": "attachment", "uuid": "h1", "timestamp": "2026-12-08T10:00:05.000Z",
                 "attachment": {"type": "hook_success", "hookName": "PreToolUse", "hookEvent": "PreToolUse",
                                "command": r"python C:\Users\dev\.agents\hooks\check.py", "exitCode": 0, "durationMs": 42}},
                {"type": "system", "subtype": "compact_boundary", "uuid": "c1", "timestamp": "2026-12-08T10:00:06.000Z",
                 "compactMetadata": {"trigger": "auto", "preTokens": 180000, "postTokens": 40000}},
            ])

            n = ingest_claude.ingest_file(store, "claude-main", str(main_file))
            store.refresh_stats(store.pop_touched())
            con.commit()
            self.assertGreaterEqual(n, 4)

            s = con.execute("SELECT * FROM sessions WHERE session_key = ?", (f"claude:{sid}",)).fetchone()
            self.assertEqual(s["provider"], "claude")
            self.assertEqual(s["model"], "claude-opus-5-5")

            st = con.execute("SELECT * FROM session_stats WHERE session_key = ?", (f"claude:{sid}",)).fetchone()
            self.assertEqual(st["responses"], 1)
            self.assertEqual(st["output_tokens"], 120)
            self.assertEqual(st["current_context"], 1050)
            self.assertEqual(st["compactions"], 1)

            ev = con.execute("SELECT * FROM events WHERE tool_use_id = 'tu_1'").fetchone()
            self.assertEqual(ev["kind"], "file_read")
            self.assertEqual(ev["result_chars"], 8)
            self.assertEqual(ev["is_error"], 0)

            # Subagent transcript + sidecar meta.json
            sub_dir = root / "projects" / "demo" / sid / "subagents"
            sub_file = sub_dir / "agent-abc123.jsonl"
            _write_jsonl(sub_file, [
                {"type": "user", "isSidechain": True, "uuid": "su1", "timestamp": "2026-12-08T10:01:00.000Z",
                 "cwd": r"C:\work\Demo", "message": {"content": "Check tests"}}
            ])
            (sub_dir / "agent-abc123.meta.json").write_text(
                json.dumps({"agentType": "Explore", "description": "Audit tests", "toolUseId": "tu_parent", "model": "claude-haiku-5-5"}),
                encoding="utf-8",
            )
            ingest_claude.ingest_file(store, "claude-main", str(sub_file))
            con.commit()
            sub = con.execute("SELECT * FROM sessions WHERE session_key = ?", (f"claude:{sid}/abc123",)).fetchone()
            self.assertEqual(sub["agent_kind"], "subagent")
            self.assertEqual(sub["parent_session_key"], f"claude:{sid}")
            self.assertEqual(sub["agent_type"], "Explore: Audit tests")
            con.close()


class TestCodexIngester(unittest.TestCase):
    def test_rollout_context_window_and_items(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            con = init_db(root / "obs.sqlite")
            store = Store(con)

            tid = "22222222-2222-2222-2222-222222222222"
            rollout = root / "sessions" / f"rollout-2026-12-08-{tid}.jsonl"
            _write_jsonl(rollout, [
                {"type": "session_meta", "timestamp": "2026-12-08T10:00:00.000Z", "ordinal": 1,
                 "payload": {"cwd": r"C:\work\Demo", "originator": "t3-code", "cli_version": "0.9.0"}},
                {"type": "turn_context", "timestamp": "2026-12-08T10:00:01.000Z", "ordinal": 2,
                 "payload": {"model": "gpt-6.2-sol"}},
                {"type": "event_msg", "timestamp": "2026-12-08T10:00:02.000Z", "ordinal": 3,
                 "payload": {"type": "token_count", "info": {
                     "model_context_window": 258400,
                     "total_token_usage": {"total_tokens": 5500},
                     "last_token_usage": {"input_tokens": 5000, "cached_input_tokens": 3000, "output_tokens": 400, "reasoning_output_tokens": 100},
                 }}},
                {"type": "event_msg", "timestamp": "2026-12-08T10:00:03.000Z", "ordinal": 4,
                 "payload": {"type": "item_completed", "item": {
                     "id": "cmd1", "type": "CommandExecution", "command": ["git", "status"],
                     "cwd": r"C:\work\Demo", "exit_code": 0, "aggregated_output": "clean"
                 }}},
                {"type": "event_msg", "timestamp": "2026-12-08T10:00:04.000Z", "ordinal": 5,
                 "payload": {"type": "item_completed", "item": {
                     "id": "fc1", "type": "FileChange", "changes": {r"C:\work\Demo\main.py": {"kind": "update"}}
                 }}},
            ])

            n = ingest_codex.ingest_file(store, str(rollout))
            store.refresh_stats(store.pop_touched())
            con.commit()
            self.assertEqual(n, 2)

            s = con.execute("SELECT * FROM sessions WHERE session_key = ?", (f"codex:{tid}",)).fetchone()
            self.assertEqual(s["model"], "gpt-6.2-sol")
            self.assertEqual(s["max_context_tokens"], 258400)

            u = con.execute("SELECT * FROM usage WHERE session_key = ?", (f"codex:{tid}",)).fetchone()
            self.assertEqual(u["input_tokens"], 2000)
            self.assertEqual(u["cache_read_tokens"], 3000)
            self.assertEqual(u["context_tokens"], 5000)
            self.assertEqual(u["reasoning_tokens"], 100)

            # Verify backfill_context_windows restores NULL max_context_tokens on already-imported sessions
            con.execute("UPDATE sessions SET max_context_tokens = NULL WHERE session_key = ?", (f"codex:{tid}",))
            con.commit()
            updated = ingest_codex.backfill_context_windows(con)
            self.assertEqual(updated, 1)
            s2 = con.execute("SELECT max_context_tokens FROM sessions WHERE session_key = ?", (f"codex:{tid}",)).fetchone()
            self.assertEqual(s2["max_context_tokens"], 258400)
            con.close()


class TestGeminiIngester(unittest.TestCase):
    def test_transcript_summaries_args_errors_and_incremental(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            con = init_db(root / "obs.sqlite")
            store = Store(con)

            # Create fake Antigravity home with conversation_summaries.db and brain/<conv_id>/...
            ag_home = root / "antigravity-acp"
            ag_home.mkdir(parents=True)
            conv_id = "33333333-3333-3333-3333-333333333333"
            sdb = ag_home / "conversation_summaries.db"
            scon = sqlite3.connect(str(sdb))
            scon.execute("""CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT,
                parent_conversation_id TEXT, agent_name TEXT)""")
            scon.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?)",
                (conv_id, "Audit Observatory", '["file:///C:/work/tools/observatory"]', "", ""),
            )
            scon.commit()
            scon.close()

            tr = ag_home / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            _write_jsonl(tr, [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": "2026-12-08T10:00:00Z",
                 "content": "<USER_REQUEST>\n<t3_code_instructions>long header</t3_code_instructions>\n<user_request>\nHola Gemini\n</user_request>\n</USER_REQUEST>"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": "2026-12-08T10:00:01Z", "model": "gemini-4-neon-high",
                 "input_tokens": 10000, "cache_read_tokens": 5000, "output_tokens": 250,
                 "tool_calls": [
                     {"name": "read_file", "args": {"Path": json.dumps(r"C:\work\tools\observatory\CLAUDE.md")}},
                     {"name": "run_command", "args": {"CommandLine": json.dumps("python -m unittest"), "toolSummary": json.dumps("Run tests")}},
                     {"name": "call_mcp_tool", "args": {"ServerName": json.dumps("t3-code"), "ToolName": json.dumps("delegate_task"), "Arguments": json.dumps({"title": "Review"})}},
                 ]},
                {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                 "created_at": "2026-12-08T10:00:02Z", "content": "Showing lines 1-25"},
                {"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                 "created_at": "2026-12-08T10:00:03Z",
                 "content": "Created At: 2026-12-08\nCompleted At: 2026-12-08\nCommand exited with code 1.\n\nAssertionError"},
                {"step_index": 4, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                 "created_at": "2026-12-08T10:00:04Z", "content": '{"ok": true}'},
            ])

            n1 = ingest_gemini.ingest_file(store, "t3-code", str(tr))
            store.refresh_stats(store.pop_touched())
            con.commit()
            self.assertEqual(n1, 4)  # prompt + 3 tool calls

            key = f"gemini:{conv_id}"
            s = con.execute("SELECT * FROM sessions WHERE session_key = ?", (key,)).fetchone()
            self.assertEqual(s["provider"], "gemini")
            self.assertEqual(s["profile"], "gemini")
            self.assertEqual(s["entrypoint"], "t3-code")
            self.assertEqual(s["title"], "Audit Observatory")
            self.assertEqual(s["cwd"], r"C:\work\tools\observatory")
            self.assertEqual(s["model"], "gemini-4-neon-high")

            # Prompt length unwrapped from <user_request> ("Hola Gemini" = 11 chars)
            prompt_ev = con.execute("SELECT * FROM events WHERE session_key = ? AND kind = 'prompt'", (key,)).fetchone()
            self.assertEqual(json.loads(prompt_ev["detail"])["chars"], len("Hola Gemini"))

            # Tool mapping & result alignment by step_index
            read_ev = con.execute("SELECT * FROM events WHERE tool_use_id = 'step:2'").fetchone()
            self.assertEqual(read_ev["kind"], "file_read")
            self.assertEqual(read_ev["category"], "instructions")
            self.assertEqual(read_ev["result_chars"], len("Showing lines 1-25"))
            self.assertEqual(read_ev["is_error"], 0)

            cmd_ev = con.execute("SELECT * FROM events WHERE tool_use_id = 'step:3'").fetchone()
            self.assertEqual(cmd_ev["kind"], "shell")
            self.assertEqual(cmd_ev["is_error"], 1)

            mcp_ev = con.execute("SELECT * FROM events WHERE tool_use_id = 'step:4'").fetchone()
            self.assertEqual(mcp_ev["kind"], "delegation")
            self.assertEqual(mcp_ev["category"], "agent")
            self.assertIn("Review", mcp_ev["target"])

            # Usage & context_tokens = input + cache_read
            st = con.execute("SELECT * FROM session_stats WHERE session_key = ?", (key,)).fetchone()
            self.assertEqual(st["current_context"], 15000)
            self.assertEqual(st["output_tokens"], 250)

            # Incremental append: command outputting "Command exited with code 1." deep in stdout must NOT false-positive
            with tr.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                    "created_at": "2026-12-08T10:00:10Z", "model": "gemini-4-neon-high",
                    "tool_calls": [{"name": "run_command", "args": {"CommandLine": json.dumps("echo ok")}}],
                }) + "\n")
                fh.write(json.dumps({
                    "step_index": 6, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                    "created_at": "2026-12-08T10:00:11Z",
                    "content": "Created At: x\nCommand exited with code 0.\n\n" + ("x" * 500) + "\nCommand exited with code 1.\n",
                }) + "\n")

            n2 = ingest_gemini.ingest_file(store, "t3-code", str(tr))
            con.commit()
            self.assertEqual(n2, 1)
            ok_cmd = con.execute("SELECT * FROM events WHERE tool_use_id = 'step:6'").fetchone()
            self.assertEqual(ok_cmd["is_error"], 0)
            con.close()

    def test_late_metadata_and_interrupted_tool_prompt_non_collision(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            con = init_db(root / "obs.sqlite")
            store = Store(con)

            ag_home = root / "antigravity-acp"
            ag_home.mkdir(parents=True)
            conv_id = "44444444-4444-4444-4444-444444444444"
            tr = ag_home / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            # Initial ingest before conversation_summaries.db exists, with an interrupted tool call
            # (step 1 tool call predicts step:2, but step 2 is a USER_INPUT instead of GENERIC).
            _write_jsonl(tr, [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": "2026-12-08T10:00:00Z", "content": "First prompt"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": "2026-12-08T10:00:01Z", "model": "gemini-4-neon-high",
                 "tool_calls": [{"name": "run_command", "args": {"CommandLine": json.dumps("echo hi")}}]},
                {"step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": "2026-12-08T10:00:02Z", "content": "Interrupted prompt"},
            ])
            ingest_gemini.ingest_file(store, "t3-code", str(tr))
            con.commit()

            key = f"gemini:{conv_id}"
            prompts = con.execute("SELECT * FROM events WHERE session_key = ? AND kind = 'prompt'", (key,)).fetchall()
            self.assertEqual(len(prompts), 2)

            # Now conversation_summaries.db appears late with a client workspace and parent conversation id.
            sdb = ag_home / "conversation_summaries.db"
            scon = sqlite3.connect(str(sdb))
            scon.execute("""CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT,
                parent_conversation_id TEXT, agent_name TEXT)""")
            scon.execute(
                "INSERT INTO conversation_summaries VALUES (?,?,?,?,?)",
                (conv_id, "Subtask title", '["file:///C:/work/Clients/Acme/repo"]', "parent-999", "Researcher"),
            )
            scon.commit()
            scon.close()
            ingest_gemini._SUMMARY_CACHE.clear()

            ingest_gemini.ingest_file(store, "t3-code", str(tr))
            con.commit()
            s = con.execute("SELECT * FROM sessions WHERE session_key = ?", (key,)).fetchone()
            self.assertEqual(s["scope"], "client")
            self.assertEqual(s["agent_kind"], "subagent")
            self.assertEqual(s["parent_session_key"], "gemini:parent-999")
            self.assertEqual(s["agent_type"], "Researcher")
            self.assertEqual(s["title"], "Subtask title")
            con.close()


def test_codex_open_and_find_in_page_are_fetches(tmp_path: Path) -> None:
    con = init_db(tmp_path / "obs.sqlite")
    store = Store(con)
    tid = "33333333-3333-3333-3333-333333333333"
    rollout = tmp_path / "sessions" / f"rollout-2026-12-11-{tid}.jsonl"

    def web(n: int, query: str, action: dict) -> dict:
        return {"type": "event_msg", "timestamp": f"2026-12-11T10:00:0{n}.000Z", "ordinal": n,
                "payload": {"type": "item_completed", "item": {"id": f"w{n}", "type": "Extension", "kind": "web.search",
                                                               "query": query, "action": action,
                                                               "results": [{"domain": "example.com"}]}}}
    _write_jsonl(rollout, [
        {"type": "session_meta", "timestamp": "2026-12-11T10:00:00.000Z", "ordinal": 0, "payload": {"cwd": r"C:\work\Demo"}},
        web(1, "codex windows", {"type": "search", "query": "codex windows"}),
        web(2, "https://example.com/docs", {"type": "openPage", "url": "https://example.com/docs"}),
        web(3, "'Restricted' in https://example.com/policy",
            {"type": "findInPage", "url": "https://example.com/policy", "pattern": "Restricted"}),
    ])
    ingest_codex.ingest_file(store, str(rollout))
    rows = [tuple(r) for r in con.execute("SELECT kind, target, detail FROM events WHERE kind LIKE 'web%' ORDER BY ts")]
    assert rows == [("web_search", "codex windows", '{"results": 1, "sources": ["example.com"]}'),
                    ("web_fetch", "https://example.com/docs", '{"results": 1}'),
                    ("web_fetch", "https://example.com/policy", '{"results": 1, "pattern": "Restricted"}')]
    con.close()


def test_codex_subagent_skips_its_parents_copied_history(tmp_path: Path) -> None:
    """Multi-agent v2: the child's rollout opens with a copy of the parent's history, parent meta included."""
    con = init_db(tmp_path / "obs.sqlite")
    store = Store(con)
    parent, child = "44444444-4444-4444-4444-444444444444", "55555555-5555-5555-5555-555555555555"
    rollout = tmp_path / "sessions" / f"rollout-2026-12-12-{child}.jsonl"

    def web(n: int, query: str) -> dict:
        return {"type": "event_msg", "timestamp": f"2026-12-12T10:00:0{n}.000Z", "ordinal": n,
                "payload": {"type": "item_completed", "item": {"id": f"w{n}", "type": "Extension", "kind": "web.search",
                                                               "query": query, "action": {"type": "search", "query": query}}}}
    _write_jsonl(rollout, [
        {"type": "session_meta", "timestamp": "2026-12-12T10:00:00.000Z", "ordinal": 0,
         "payload": {"id": child, "cwd": "/work/demo", "thread_source": "subagent", "agent_nickname": "Huygens",
                     "subagent_history_start_ordinal": 3,
                     "source": {"subagent": {"thread_spawn": {"parent_thread_id": parent, "depth": 1}}}}},
        {"type": "session_meta", "timestamp": "2026-12-12T09:00:00.000Z", "ordinal": 1,
         "payload": {"id": parent, "cwd": "/work/demo", "thread_source": "user", "source": "vscode"}},
        web(2, "parent search"),
        web(3, "child search"),
    ])
    ingest_codex.ingest_file(store, str(rollout))
    s = con.execute("SELECT agent_kind, parent_session_key, agent_type FROM sessions WHERE session_key = ?",
                    (f"codex:{child}",)).fetchone()
    assert tuple(s) == ("subagent", f"codex:{parent}", "Huygens")
    assert [r[0] for r in con.execute("SELECT target FROM events WHERE kind = 'web_search'")] == ["child search"]
    con.close()


def test_codex_subagent_resumed_mid_copy_still_skips_the_parents_lines(tmp_path: Path) -> None:
    """The collector may read the file while Codex is still writing the copied history."""
    con = init_db(tmp_path / "obs.sqlite")
    store = Store(con)
    parent, child = "44444444-4444-4444-4444-444444444444", "55555555-5555-5555-5555-555555555555"
    rollout = tmp_path / f"rollout-2026-12-12-{child}.jsonl"
    meta = {"type": "session_meta", "timestamp": "2026-12-12T10:00:00.000Z", "ordinal": 0,
            "payload": {"id": child, "cwd": "/work/demo", "subagent_history_start_ordinal": 3,
                        "source": {"subagent": {"thread_spawn": {"parent_thread_id": parent}}}}}
    parent_meta = {"type": "session_meta", "timestamp": "2026-12-12T09:00:00.000Z", "ordinal": 1,
                   "payload": {"id": parent, "cwd": "/work/demo"}}
    _write_jsonl(rollout, [meta, parent_meta])
    ingest_codex.ingest_file(store, str(rollout))
    with rollout.open("a", encoding="utf-8") as fh:
        for n, query in ((2, "parent search"), (3, "child search")):
            fh.write(json.dumps({"type": "event_msg", "timestamp": f"2026-12-12T10:00:0{n}.000Z", "ordinal": n,
                                 "payload": {"type": "item_completed", "item": {
                                     "id": f"w{n}", "type": "Extension", "kind": "web.search", "query": query,
                                     "action": {"type": "search", "query": query}}}}) + "\n")
    ingest_codex.ingest_file(store, str(rollout))
    assert [r[0] for r in con.execute("SELECT target FROM events WHERE kind = 'web_search'")] == ["child search"]
    con.close()


def test_codex_subagents_read_before_the_fix_are_reimported(tmp_path: Path) -> None:
    con = init_db(tmp_path / "obs.sqlite")
    archived = tmp_path / "archived_sessions" / "rollout-2026-12-12-child-1.jsonl"  # moved since it was first read
    archived.parent.mkdir()
    archived.write_text("{}\n", encoding="utf-8")
    con.execute("INSERT INTO sessions (session_key, provider, native_id, agent_kind, parent_session_key, source_file,"
                " started_at, model) VALUES ('codex:child-1', 'codex', 'child-1', 'main', 'codex:parent',"
                " '/x/sessions/rollout-child-1.jsonl', '2026-12-12T09:00:00Z', 'parent-model')")
    con.execute("INSERT INTO sessions (session_key, provider, native_id, agent_kind, parent_session_key)"
                " VALUES ('codex:child-2', 'codex', 'child-2', 'main', 'codex:parent')")  # rollout gone
    for key in ("codex:child-1", "codex:child-2"):
        con.execute("INSERT INTO events (session_key, ts, kind, category, source, source_ref)"
                    " VALUES (?, '2026-12-12T10:00:00Z', 'web_search', 'internet', 'codex_jsonl', ?)", (key, key + ":2"))
    con.execute("INSERT INTO ingest_state (file_path, offset, size, mtime) VALUES (?, 10, 10, 0)", (str(archived),))
    con.execute("INSERT INTO ingest_state (file_path, offset, size, mtime) VALUES ('/gone/rollout-child-2.jsonl', 10, 10, 0)")
    con.commit()
    con.close()
    con = init_db(tmp_path / "obs.sqlite")
    kinds = dict(con.execute("SELECT session_key, agent_kind FROM sessions"))
    assert kinds == {"codex:child-1": "subagent", "codex:child-2": "subagent"}
    assert [r[0] for r in con.execute("SELECT session_key FROM events")] == ["codex:child-2"]
    assert [r[0] for r in con.execute("SELECT file_path FROM ingest_state")] == ["/gone/rollout-child-2.jsonl"]
    assert tuple(con.execute("SELECT started_at, model FROM sessions WHERE session_key = 'codex:child-1'").fetchone()) == (None, None)
    con.close()


def test_web_search_sources_and_hidden_plumbing(tmp_path: Path) -> None:
    from vibeobservatory import classify as C
    from vibeobservatory import resources as R

    assert C.web_sources('Links: [{"url":"https://www.infobae.com/a"},{"url":"https://infobae.com/b"},'
                         '{"url":"http://localhost:8765/x"},{"url":"https://es-us.noticias.yahoo.com/n"}]') == \
        ["infobae.com", "es-us.noticias.yahoo.com"]
    assert C.web_sources("Sources:\n[1] [lasexta.com](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZ)\n"
                         "[2] [rtve.es](https://vertexaisearch.cloud.google.com/grounding-api-redirect/AU2=)") == \
        ["lasexta.com", "rtve.es"]
    assert R._command_urls("iwr https://nodejs.org/dist/index.json; irm http://$env:ADDR/x; curl https://${HOST}/y") == \
        ["https://nodejs.org/dist/index.json"]
    con = init_db(tmp_path / "obs.sqlite")
    store = Store(con)
    key = "claude:s1"
    store.upsert_session(key, "2026-12-11T10:00:00.000Z", provider="claude", profile="claude", cwd=r"C:\work\demo")
    store.add_event(key, "2026-12-11T10:00:01.000Z", "web_search", "internet", "claude_jsonl", f"{key}:t1",
                    tool="WebSearch", target="noticias", tool_use_id="t1")
    store.set_sources(key, "t1", 'Links: [{"title":"a","url":"https://www.infobae.com/x"}]')
    store.set_sources(key, "t1", "https://other.example.org/")  # first result wins
    store.add_event(key, "2026-12-11T10:00:02.000Z", "mcp", "mcp", "claude_jsonl", f"{key}:t2",
                    tool="mcp__ccd_turn__update_plan", target="ccd_turn.update_plan",
                    detail={"server": "ccd_turn", "tool": "update_plan"})
    store.add_event(key, "2026-12-11T10:00:03.000Z", "file_read", "folder", "gemini_jsonl", f"{key}:t3",
                    tool="read_file", target=r"C:\u\.gemini\antigravity\brain\c1\.system_generated\steps\47\output.txt")
    con.commit()
    res = R.session_resources(con, key, cwd=r"C:\work\demo")
    assert [(r["g"], r["r"], r["i"], r["op"]) for r in res] == [
        ("internet", "web_search", "noticias", "search"), ("internet", "infobae.com", "noticias", "result")]
    con.close()


if __name__ == "__main__":
    unittest.main()
