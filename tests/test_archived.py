"""Archived session detection across Claude Desktop, Codex (CLI/app) and Antigravity (app/IDE/CLI),
plus fleet/open-thread filtering, reopening on unarchive or later activity, and subagent inheritance."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from vibeobservatory import collector, ingest_claude, ingest_codex, ingest_gemini, local_registry, server
from vibeobservatory.config import Config
from vibeobservatory.db import init_db
from vibeobservatory.store import Store


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _encode_proto_field(field_num: int, wire_type: int, payload: int | bytes) -> bytes:
    tag = _encode_varint((field_num << 3) | wire_type)
    if wire_type == 0:
        assert isinstance(payload, int)
        return tag + _encode_varint(payload)
    assert isinstance(payload, bytes)
    return tag + _encode_varint(len(payload)) + payload


def _raw_summary_blob(title: str, archived: bool, seconds: int | None = None, nanos: int = 0) -> bytes:
    ann = _encode_proto_field(1, 2, title.encode("utf-8"))
    if archived:
        ann += _encode_proto_field(4, 0, 1)
    if seconds is not None:
        ts_msg = _encode_proto_field(1, 0, seconds)
        if nanos:
            ts_msg += _encode_proto_field(2, 0, nanos)
        ann += _encode_proto_field(5, 2, ts_msg)
    return _encode_proto_field(1, 2, title.encode("utf-8")) + _encode_proto_field(15, 2, ann)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    ag_home = tmp_path / ".gemini" / "antigravity"
    ag_home.mkdir(parents=True)
    agy_home = tmp_path / ".gemini" / "antigravity-cli"
    agy_home.mkdir(parents=True)
    desktop_root = tmp_path / "Claude-Data" / "claude_test"
    desktop_root.mkdir(parents=True)

    cfg = Config(
        data_dir=tmp_path / "data",
        t3_dir=tmp_path / "empty-t3",
        orca_dir=tmp_path / "orca",
        herdr_dir=tmp_path / "herdr",
        claude_profiles={"claude": claude_home},
        codex_home=codex_home,
        codex_extra_homes=[],
        antigravity_homes={"antigravity": ag_home, "antigravity-cli": agy_home},
        discover_t3=False,
        discover_standalone=False,
        discover_env=False,
        discover_detected=False,
    )
    for mod in (ingest_claude, ingest_codex, ingest_gemini, local_registry, server, collector):
        monkeypatch.setattr(mod, "CONFIG", cfg)
    monkeypatch.setattr(ingest_claude, "desktop_roots", lambda: [desktop_root])
    ingest_claude._DESKTOP_ARCHIVE_CACHE.clear()
    ingest_codex._STATE_CACHE.clear()
    ingest_codex._STATE_SOURCES.clear()
    ingest_gemini._SUMMARY_CACHE.clear()
    ingest_gemini._SUMMARY_SOURCES.clear()
    ingest_gemini._ANNOTATION_CACHE.clear()
    server.resource_cache.data.clear()

    con = init_db(cfg.db_path)
    store = Store(con)
    yield {
        "cfg": cfg,
        "con": con,
        "store": store,
        "claude_home": claude_home,
        "codex_home": codex_home,
        "ag_home": ag_home,
        "agy_home": agy_home,
        "desktop_root": desktop_root,
    }
    con.close()


def test_db_migration_adds_archived_columns_to_existing_db(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("""CREATE TABLE sessions (
        session_key TEXT PRIMARY KEY, provider TEXT, profile TEXT,
        agent_kind TEXT NOT NULL DEFAULT 'main', parent_session_key TEXT,
        parent_tool_use_id TEXT, agent_type TEXT, native_id TEXT, entrypoint TEXT,
        client_version TEXT, cwd TEXT, project_label TEXT, scope TEXT,
        client_label TEXT, account_label TEXT, model TEXT, title TEXT,
        started_at TEXT, last_at TEXT, source_file TEXT
    )""")
    con.execute(
        "INSERT INTO sessions (session_key, provider, native_id, last_at)"
        " VALUES ('codex:old', 'codex', 'old', '2026-12-11T10:00:00.000Z')"
    )
    con.commit()
    con.close()

    migrated = init_db(db_path)
    try:
        cols = {r[1] for r in migrated.execute("PRAGMA table_info(sessions)")}
        assert {"archived", "archived_at", "archived_evidence"} <= cols
        row = migrated.execute(
            "SELECT archived, archived_at, archived_evidence FROM sessions WHERE session_key = 'codex:old'"
        ).fetchone()
        assert tuple(row) == (0, None, None)
    finally:
        migrated.close()


def test_claude_desktop_archive_unarchive_reopen_subagents_and_history_metrics(env) -> None:
    con: sqlite3.Connection = env["con"]
    store: Store = env["store"]
    claude_home: Path = env["claude_home"]
    desktop_root: Path = env["desktop_root"]

    now = datetime.now(timezone.utc)
    t_chat = now - timedelta(minutes=5)
    t_arch = now - timedelta(minutes=3)
    t_later = now - timedelta(minutes=1)

    sid = "5d242886-1560-4a8e-8059-f191aa31bd3f"
    transcript = claude_home / "projects" / "demo" / f"{sid}.jsonl"
    _write_jsonl(transcript, [
        {"type": "user", "uuid": "u1", "timestamp": server.iso(t_chat), "cwd": r"C:\work\demo",
         "entrypoint": "claude-desktop", "message": {"content": "hola"}},
        {"type": "assistant", "uuid": "a1", "timestamp": server.iso(t_chat + timedelta(seconds=2)),
         "message": {"id": "m1", "model": "claude-opus-5-5",
                     "usage": {"input_tokens": 100, "cache_read_input_tokens": 50, "cache_creation_input_tokens": 0, "output_tokens": 40},
                     "content": []}},
        {"type": "custom-title", "customTitle": "Claude Code Desktop prueba"},
    ])
    # Local session marker so Claude origin = local
    (claude_home / "session-env" / sid).mkdir(parents=True)
    local_registry.refresh(con)

    # Subagent under the main Claude session
    sub_file = claude_home / "projects" / "demo" / sid / "subagents" / "agent-sub1.jsonl"
    _write_jsonl(sub_file, [
        {"type": "user", "isSidechain": True, "uuid": "su1", "timestamp": server.iso(t_chat + timedelta(seconds=3)),
         "cwd": r"C:\work\demo", "message": {"content": "subtask"}},
    ])

    # Claude Desktop metadata: archived
    meta_dir = desktop_root / "claude-code-sessions" / "org-1" / "acct-1"
    meta_dir.mkdir(parents=True)
    meta_file = meta_dir / "local_12156f1d-711b-456b-be5b-e2594c6bb0ae.json"
    meta_file.write_text(json.dumps({
        "sessionId": "local_12156f1d-711b-456b-be5b-e2594c6bb0ae",
        "cliSessionId": sid,
        "title": "Claude Code Desktop prueba",
        "isArchived": True,
        "archiveSetAtMs": int(t_arch.timestamp() * 1000),
    }), encoding="utf-8")
    (meta_dir / "archived-sessions.idx").write_text(json.dumps({
        "v": 1, "archived": ["local_12156f1d-711b-456b-be5b-e2594c6bb0ae"],
    }), encoding="utf-8")

    ingest_claude.ingest_file(store, "claude", str(transcript))
    ingest_claude.ingest_file(store, "claude", str(sub_file))
    ingest_claude.refresh_archived(store)  # the collector reads Claude Desktop after the import, not per file
    store.refresh_stats(store.pop_touched())
    con.commit()

    # Main session and its subagent are both marked archived with observed evidence
    row = con.execute("SELECT archived, archived_at, archived_evidence FROM sessions WHERE session_key = ?", (f"claude:{sid}",)).fetchone()
    sub = con.execute("SELECT archived, archived_at, archived_evidence FROM sessions WHERE session_key = ?", (f"claude:{sid}/sub1",)).fetchone()
    assert row["archived"] == 1
    assert row["archived_evidence"] == "observed"
    assert row["archived_at"] == server.iso(t_arch)
    assert tuple(sub) == tuple(row)

    # Hidden from Fleet (/api/agents & /api/map) and open threads, but kept in History and Metrics
    fleet = server.agents(minutes=30)
    assert fleet["outside"] == []
    assert fleet["projects"] == []
    assert fleet["today"]["output_tokens"] == 40
    assert server.resource_map(minutes=30)["outside"] == []

    hist = server.sessions(limit=50)["sessions"]
    by_key = {s["session_key"]: s for s in hist}
    assert by_key[f"claude:{sid}"]["archived"] is True
    assert by_key[f"claude:{sid}"]["archived_evidence"] == "observed"
    assert by_key[f"claude:{sid}/sub1"]["archived"] is True

    stats = server.stats(days=7, origin="local")
    assert stats["totals"]["output_tokens"] == 40
    assert stats["totals"]["responses"] == 1

    # Unarchiving in Claude Desktop reopens both parent and subagent
    meta_file.write_text(json.dumps({
        "sessionId": "local_12156f1d-711b-456b-be5b-e2594c6bb0ae",
        "cliSessionId": sid,
        "title": "Claude Code Desktop prueba",
        "isArchived": False,
    }), encoding="utf-8")
    (meta_dir / "archived-sessions.idx").write_text(json.dumps({"v": 1, "archived": []}), encoding="utf-8")
    assert ingest_claude.refresh_archived(store) == 1
    con.commit()

    assert [s["session_key"] for s in server.agents(minutes=30)["outside"]] == [f"claude:{sid}"]
    sub_after = con.execute("SELECT archived, archived_at, archived_evidence FROM sessions WHERE session_key = ?", (f"claude:{sid}/sub1",)).fetchone()
    assert tuple(sub_after) == (0, None, None)

    # Re-archive, then append new activity AFTER archiveSetAtMs -> reopens automatically even while isArchived stays True
    meta_file.write_text(json.dumps({
        "sessionId": "local_12156f1d-711b-456b-be5b-e2594c6bb0ae",
        "cliSessionId": sid,
        "isArchived": True,
        "archiveSetAtMs": int(t_arch.timestamp() * 1000),
    }), encoding="utf-8")
    ingest_claude.refresh_archived(store)
    con.commit()
    assert server.agents(minutes=30)["outside"] == []

    with transcript.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "uuid": "u2", "timestamp": server.iso(t_later),
                             "cwd": r"C:\work\demo", "message": {"content": "seguimos"}}) + "\n")
    ingest_claude.ingest_file(store, "claude", str(transcript))
    con.commit()
    assert [s["session_key"] for s in server.agents(minutes=30)["outside"]] == [f"claude:{sid}"]
    hist2 = {s["session_key"]: s for s in server.sessions(limit=50)["sessions"]}
    assert hist2[f"claude:{sid}"]["archived"] is False
    assert hist2[f"claude:{sid}/sub1"]["archived"] is False


def test_codex_archived_sessions_sqlite_unarchive_reopen_and_subagent_follows_parent(env) -> None:
    con: sqlite3.Connection = env["con"]
    store: Store = env["store"]
    codex_home: Path = env["codex_home"]

    now = datetime.now(timezone.utc)
    t_chat = now - timedelta(minutes=6)
    t_arch = now - timedelta(minutes=3)
    t_later = now - timedelta(minutes=1)

    tid_open = "01a266f6-37c4-7211-8f56-8bc4301a75d5"
    tid_arch = "01a266fb-0b63-7c91-aac0-888046761458"
    tid_sub = "01a266ff-1111-7222-8333-444444444444"

    p_open = codex_home / "sessions" / "2026" / "12" / "11" / f"rollout-2026-12-11-{tid_open}.jsonl"
    p_arch = codex_home / "archived_sessions" / f"rollout-2026-12-11-{tid_arch}.jsonl"
    p_sub = codex_home / "sessions" / "2026" / "12" / "11" / f"rollout-2026-12-11-{tid_sub}.jsonl"

    _write_jsonl(p_open, [
        {"type": "session_meta", "timestamp": server.iso(t_chat), "ordinal": 1,
         "payload": {"cwd": r"C:\work\pr", "originator": "Codex Desktop"}},
    ])
    _write_jsonl(p_arch, [
        {"type": "session_meta", "timestamp": server.iso(t_chat), "ordinal": 1,
         "payload": {"cwd": r"C:\work\te", "originator": "Codex Desktop"}},
        {"type": "event_msg", "timestamp": server.iso(t_chat + timedelta(seconds=5)), "ordinal": 2,
         "payload": {"type": "token_count", "info": {
             "total_token_usage": {"total_tokens": 500},
             "last_token_usage": {"input_tokens": 400, "cached_input_tokens": 0, "output_tokens": 100, "reasoning_output_tokens": 0},
         }}},
    ])
    _write_jsonl(p_sub, [
        {"type": "session_meta", "timestamp": server.iso(t_chat + timedelta(seconds=2)), "ordinal": 1,
         "payload": {"cwd": r"C:\work\pr", "originator": "Codex Desktop",
                     "source": {"subagent": {"thread_spawn": {"parent_thread_id": tid_open}}}}},
    ])

    # Create state_5.sqlite (closed WAL database -> verify zero writes to codex_home!)
    state_db = codex_home / "state_5.sqlite"
    scon = sqlite3.connect(state_db)
    scon.execute("PRAGMA journal_mode=WAL")
    scon.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, archived INTEGER, archived_at INTEGER)")
    scon.execute("INSERT INTO threads VALUES (?, ?, 0, NULL)", (tid_open, str(p_open)))
    scon.execute("INSERT INTO threads VALUES (?, ?, 1, ?)", (tid_arch, str(p_arch), int(t_arch.timestamp())))
    # Subagent marked archived in Codex state DB while its parent is open -> must follow parent (stay open)
    scon.execute("INSERT INTO threads VALUES (?, ?, 1, ?)", (tid_sub, str(p_sub), int(t_arch.timestamp())))
    scon.commit()
    scon.close()

    before_entries = sorted(p.name for p in codex_home.iterdir())
    for p in (p_open, p_arch, p_sub):
        ingest_codex.ingest_file(store, str(p))
    store.refresh_stats(store.pop_touched())
    con.commit()
    # Closed WAL state_5.sqlite must NOT have had -wal/-shm created in codex_home
    assert sorted(p.name for p in codex_home.iterdir()) == before_entries

    # Only tid_open appears in Fleet; tid_arch is archived (observed) but kept in History & Metrics
    fleet = server.agents(minutes=30)
    assert [s["session_key"] for s in fleet["outside"]] == [f"codex:{tid_open}"]
    assert fleet["today"]["output_tokens"] == 100

    arch_row = con.execute("SELECT archived, archived_at, archived_evidence FROM sessions WHERE session_key = ?", (f"codex:{tid_arch}",)).fetchone()
    assert arch_row["archived"] == 1
    assert arch_row["archived_evidence"] == "observed"
    assert arch_row["archived_at"] == server.iso(datetime.fromtimestamp(int(t_arch.timestamp()), tz=timezone.utc))

    # Subagent followed its open parent despite its own threads.archived = 1
    sub_row = con.execute("SELECT archived FROM sessions WHERE session_key = ?", (f"codex:{tid_sub}",)).fetchone()
    assert sub_row["archived"] == 0

    # History still includes the archived session
    hist = {s["session_key"]: s for s in server.sessions(limit=50)["sessions"]}
    assert hist[f"codex:{tid_arch}"]["archived"] is True
    assert hist[f"codex:{tid_arch}"]["archived_evidence"] == "observed"

    # Unarchive by moving rollout back to sessions/ (even before a snapshot of state_5.sqlite refreshes!)
    moved_back = codex_home / "sessions" / "2026" / "12" / "11" / p_arch.name
    p_arch.rename(moved_back)
    ingest_codex.refresh_archived(store)
    con.commit()
    assert set(s["session_key"] for s in server.agents(minutes=30)["outside"]) == {f"codex:{tid_open}", f"codex:{tid_arch}"}

    # Re-archive in archived_sessions/, then append activity AFTER archived_at -> reopens!
    moved_back.rename(p_arch)
    ingest_codex.refresh_archived(store)
    con.commit()
    assert [s["session_key"] for s in server.agents(minutes=30)["outside"]] == [f"codex:{tid_open}"]

    with p_arch.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "event_msg", "timestamp": server.iso(t_later), "ordinal": 99,
                             "payload": {"type": "item_completed", "item": {"id": "u99", "type": "UserMessage", "content": "hola"}}}) + "\n")
    ingest_codex.ingest_file(store, str(p_arch))
    con.commit()
    assert set(s["session_key"] for s in server.agents(minutes=30)["outside"]) == {f"codex:{tid_open}", f"codex:{tid_arch}"}


def test_antigravity_annotations_pbtxt_and_raw_summary_and_subsecond_boundary(env) -> None:
    con: sqlite3.Connection = env["con"]
    store: Store = env["store"]
    ag_home: Path = env["ag_home"]
    agy_home: Path = env["agy_home"]

    now = datetime.now(timezone.utc).replace(microsecond=0)
    t_chat = now - timedelta(minutes=4)
    # Test the exact real-world agy sub-second case: last_at = T.000Z, archival_status_timestamp = T.289Z
    arch_sec = int(t_chat.timestamp())
    arch_nanos = 289_255_400

    cid_desk = "05e80359-b53c-4643-891e-eb19b431e2ce"
    cid_open = "23bfa4d6-eaaa-4b1d-9013-cefd68d059e9"
    cid_agy = "222a2b3e-a501-4488-9173-38928221932b"
    cid_sub = "99999999-aaaa-4bbb-8ccc-dddddddddddd"

    # Desktop transcripts
    tr_desk = ag_home / "brain" / cid_desk / ".system_generated" / "logs" / "transcript.jsonl"
    tr_open = ag_home / "brain" / cid_open / ".system_generated" / "logs" / "transcript.jsonl"
    tr_sub = ag_home / "brain" / cid_sub / ".system_generated" / "logs" / "transcript.jsonl"
    tr_agy = agy_home / "brain" / cid_agy / ".system_generated" / "logs" / "transcript.jsonl"

    _write_jsonl(tr_desk, [
        {"step_index": 0, "type": "USER_INPUT", "created_at": t_chat.strftime("%Y-%m-%dT%H:%M:%SZ"), "content": "prueba desktop"},
    ])
    _write_jsonl(tr_open, [
        {"step_index": 0, "type": "USER_INPUT", "created_at": t_chat.strftime("%Y-%m-%dT%H:%M:%SZ"), "content": "activa"},
    ])
    _write_jsonl(tr_sub, [
        {"step_index": 0, "type": "USER_INPUT", "created_at": t_chat.strftime("%Y-%m-%dT%H:%M:%SZ"), "content": "sub"},
    ])
    _write_jsonl(tr_agy, [
        {"step_index": 0, "type": "USER_INPUT", "created_at": t_chat.strftime("%Y-%m-%dT%H:%M:%SZ"), "content": "agy cli"},
    ])

    # Desktop conversation_summaries.db (including subagent link + raw_summary fallback test)
    sdb = ag_home / "conversation_summaries.db"
    scon = sqlite3.connect(sdb)
    scon.execute("""CREATE TABLE conversation_summaries (
        conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT,
        parent_conversation_id TEXT, agent_name TEXT, raw_summary BLOB)""")
    scon.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?)",
                 (cid_desk, "Prueba Antigravity Desktop", "", "", "", _raw_summary_blob("Prueba Antigravity Desktop", True, arch_sec, arch_nanos)))
    scon.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?)",
                 (cid_open, 'Fix "archived:true" bug', "", "", "", _raw_summary_blob('Fix "archived:true" bug', False)))
    scon.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?)",
                 (cid_sub, "Subagent", "", cid_desk, "research", _raw_summary_blob("Subagent", False)))
    scon.commit()
    scon.close()

    # Desktop annotations: open conversation whose title literally contains archived:true must NOT false-positive
    ann_dir = ag_home / "annotations"
    ann_dir.mkdir(parents=True)
    (ann_dir / f"{cid_open}.pbtxt").write_text(
        'title:"Fix archived:true bug" last_user_view_time:{seconds:1797024682 nanos:664000000}\n',
        encoding="utf-8",
    )
    # No pbtxt for cid_desk yet -> verifies raw_summary protobuf fallback works!

    # agy CLI annotations/<id>.pbtxt (with double spaces as observed on disk)
    agy_ann = agy_home / "annotations"
    agy_ann.mkdir(parents=True)
    agy_pbtxt = agy_ann / f"{cid_agy}.pbtxt"
    agy_pbtxt.write_text(
        f'title:"Antigravity Cli Prueba"  archived:true  archival_status_timestamp:{{seconds:{arch_sec}  nanos:{arch_nanos}}}\n',
        encoding="utf-8",
    )

    for entry, p in (("antigravity", tr_desk), ("antigravity", tr_open), ("antigravity", tr_sub), ("antigravity-cli", tr_agy)):
        ingest_gemini.ingest_file(store, entry, str(p))
    store.refresh_stats(store.pop_touched())
    con.commit()

    # Only cid_open is in Fleet; cid_desk (via raw_summary) and cid_agy (via pbtxt, sub-second) are hidden!
    fleet = server.agents(minutes=30)
    assert [s["session_key"] for s in fleet["outside"]] == [f"gemini:{cid_open}"]

    # Subagent cid_sub inherited cid_desk's archived state
    sub_row = con.execute("SELECT archived, archived_evidence FROM sessions WHERE session_key = ?", (f"gemini:{cid_sub}",)).fetchone()
    assert tuple(sub_row) == (1, "observed")

    # Unarchiving agy conversation in pbtxt brings it back to Fleet
    agy_pbtxt.write_text('title:"Antigravity Cli Prueba"\n', encoding="utf-8")
    assert ingest_gemini.refresh_archived(store) == 1
    con.commit()
    assert set(s["session_key"] for s in server.agents(minutes=30)["outside"]) == {f"gemini:{cid_open}", f"gemini:{cid_agy}"}

    # Re-archive agy, then add activity 2s later -> reopens!
    agy_pbtxt.write_text(
        f'title:"Antigravity Cli Prueba"  archived:true  archival_status_timestamp:{{seconds:{arch_sec}  nanos:{arch_nanos}}}\n',
        encoding="utf-8",
    )
    ingest_gemini.refresh_archived(store)
    con.commit()
    assert [s["session_key"] for s in server.agents(minutes=30)["outside"]] == [f"gemini:{cid_open}"]

    later = t_chat + timedelta(seconds=2)
    with tr_agy.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": later.strftime("%Y-%m-%dT%H:%M:%SZ"),
                             "content": "vuelvo"}) + "\n")
    ingest_gemini.ingest_file(store, "antigravity-cli", str(tr_agy))
    con.commit()
    assert set(s["session_key"] for s in server.agents(minutes=30)["outside"]) == {f"gemini:{cid_open}", f"gemini:{cid_agy}"}


def test_collector_cycle_refreshes_cold_archived_session(env) -> None:
    ag_home: Path = env["ag_home"]
    cid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    t_chat = datetime.now(timezone.utc) - timedelta(minutes=2)
    tr = ag_home / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
    _write_jsonl(tr, [
        {"step_index": 0, "type": "USER_INPUT", "created_at": t_chat.strftime("%Y-%m-%dT%H:%M:%SZ"), "content": "hola"},
    ])
    ann_dir = ag_home / "annotations"
    ann_dir.mkdir(parents=True)
    pbtxt = ann_dir / f"{cid}.pbtxt"
    pbtxt.write_text('title:"Live"\n', encoding="utf-8")

    col = collector.Collector()
    try:
        col.initial_import()
        assert [s["session_key"] for s in server.agents(minutes=30)["outside"]] == [f"gemini:{cid}"]

        # Archive without touching transcript and without triggering a cold sweep
        col._hot_until.clear()
        arch_sec = int((t_chat + timedelta(seconds=30)).timestamp())
        pbtxt.write_text(f'title:"Live" archived:true archival_status_timestamp:{{seconds:{arch_sec}}}\n', encoding="utf-8")
        col.cycle()  # within ARCHIVE_POLL_SECONDS of the import: not read yet
        assert [s["session_key"] for s in server.agents(minutes=30)["outside"]] == [f"gemini:{cid}"]
        col._last_archived -= collector.ARCHIVE_POLL_SECONDS
        col.cycle()
        assert server.agents(minutes=30)["outside"] == []
    finally:
        col.con.close()


def test_codex_folder_only_and_antigravity_fts_fallback_and_subagent_activity_reopens(env) -> None:
    con: sqlite3.Connection = env["con"]
    store: Store = env["store"]
    codex_home: Path = env["codex_home"]
    ag_home: Path = env["ag_home"]

    now = datetime.now(timezone.utc)
    t_chat = now - timedelta(minutes=5)
    t_arch = now - timedelta(minutes=3)
    t_sub_later = now - timedelta(minutes=1)

    # 1. Codex rollout in archived_sessions/ with NO state*.sqlite at all -> archived (observed)
    tid_folder = "01a266fe-b624-7e41-b3a2-635d804a5d73"
    p_folder = codex_home / "archived_sessions" / f"rollout-2026-12-11-{tid_folder}.jsonl"
    _write_jsonl(p_folder, [
        {"type": "session_meta", "timestamp": server.iso(t_chat), "ordinal": 1,
         "payload": {"cwd": r"C:\Windows\System32", "originator": "codex-tui"}},
    ])
    ingest_codex.ingest_file(store, str(p_folder))

    # 2. Antigravity archived via conversations_fts fallback (no pbtxt, no raw_summary)
    cid_fts = "11111111-2222-4333-8444-555555555555"
    tr_fts = ag_home / "brain" / cid_fts / ".system_generated" / "logs" / "transcript.jsonl"
    _write_jsonl(tr_fts, [
        {"step_index": 0, "type": "USER_INPUT", "created_at": t_chat.strftime("%Y-%m-%dT%H:%M:%SZ"), "content": "fts"},
    ])
    sdb = ag_home / "conversation_summaries.db"
    scon = sqlite3.connect(sdb)
    scon.execute("""CREATE TABLE conversation_summaries (
        conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT,
        parent_conversation_id TEXT, agent_name TEXT)""")
    scon.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?)", (cid_fts, "FTS archived", "", "", ""))
    scon.execute("CREATE TABLE conversations_fts (conversation_id TEXT, chunk_index INTEGER, archived INTEGER)")
    scon.execute("INSERT INTO conversations_fts VALUES (?, -1, 1)", (cid_fts,))
    scon.commit()
    scon.close()
    ingest_gemini.ingest_file(store, "antigravity", str(tr_fts))

    # 3. Archived parent whose subagent gets activity AFTER parent's archived_at -> thread reopens
    store.upsert_session("codex:parent-reopen", server.iso(t_chat), provider="codex", profile="codex",
                         native_id="parent-reopen", project_label="demo")
    store.set_archived("codex:parent-reopen", True, server.iso(t_arch), "observed")
    store.upsert_session("codex:child-reopen", server.iso(t_chat + timedelta(seconds=5)), provider="codex", profile="codex",
                         native_id="child-reopen", agent_kind="subagent", parent_session_key="codex:parent-reopen")
    con.commit()
    assert server.agents(minutes=30)["outside"] == []

    store.upsert_session("codex:child-reopen", server.iso(t_sub_later))
    con.commit()
    assert [s["session_key"] for s in server.agents(minutes=30)["outside"]] == ["codex:parent-reopen"]
    hist = {s["session_key"]: s for s in server.sessions(limit=50)["sessions"]}
    assert hist["codex:parent-reopen"]["archived"] is False
    assert hist["codex:child-reopen"]["archived"] is False
    assert hist[f"codex:{tid_folder}"]["archived"] is True
    assert hist[f"codex:{tid_folder}"]["archived_evidence"] == "observed"
    assert hist[f"gemini:{cid_fts}"]["archived"] is True
    assert hist[f"gemini:{cid_fts}"]["archived_evidence"] == "observed"


def test_map_focuses_a_session_outside_t3_with_its_subagents(env) -> None:
    con: sqlite3.Connection = env["con"]
    store: Store = env["store"]
    claude_home: Path = env["claude_home"]
    t_chat = datetime.now(timezone.utc) - timedelta(minutes=2)
    sid = "0f0e0d0c-0b0a-4909-8807-060504030201"
    transcript = claude_home / "projects" / "demo" / f"{sid}.jsonl"
    _write_jsonl(transcript, [{"type": "user", "uuid": "u1", "timestamp": server.iso(t_chat), "cwd": r"C:\work\demo",
                               "message": {"content": "hola"}}])
    sub_file = claude_home / "projects" / "demo" / sid / "subagents" / "agent-sub1.jsonl"
    _write_jsonl(sub_file, [{"type": "user", "isSidechain": True, "uuid": "su1", "cwd": r"C:\work\demo",
                             "timestamp": server.iso(t_chat + timedelta(seconds=3)), "message": {"content": "subtask"}}])
    (claude_home / "session-env" / sid).mkdir(parents=True)
    local_registry.refresh(con)
    ingest_claude.ingest_file(store, "claude", str(transcript))
    ingest_claude.ingest_file(store, "claude", str(sub_file))
    store.refresh_stats(store.pop_touched())
    con.commit()

    fleet = server.resource_map(minutes=30)
    assert [s["session_key"] for s in fleet["outside"]] == [f"claude:{sid}"]
    assert fleet["outside"][0]["children"] == []  # children only when focused

    focused = server.resource_map(minutes=30, thread=f"s:claude:{sid}")
    assert focused["agents"] == []
    assert [s["session_key"] for s in focused["outside"]] == [f"claude:{sid}"]
    assert [c["session_key"] for c in focused["outside"][0]["children"]] == [f"claude:{sid}/sub1"]
    assert server.resource_map(minutes=30, thread="s:claude:missing")["outside"] == []


def test_codex_titles_come_from_session_index(env) -> None:
    con: sqlite3.Connection = env["con"]
    store: Store = env["store"]
    codex_home: Path = env["codex_home"]
    tid = "01a266fd-57fd-7681-9345-40f122e92d92"
    store.upsert_session(f"codex:{tid}", "2026-12-11T21:00:00.000Z", provider="codex", profile="codex", native_id=tid)
    _write_jsonl(codex_home / "session_index.jsonl", [
        {"id": tid, "thread_name": "Primer nombre", "updated_at": "2026-12-11T21:00:00Z"},
        {"id": tid, "thread_name": "Nombre nuevo", "updated_at": "2026-12-11T21:05:00Z"},
        {"id": "other", "thread_name": "Sin sesion"},
    ])
    assert ingest_codex.refresh_titles(store) == 1
    assert con.execute("SELECT title FROM sessions WHERE session_key = ?", (f"codex:{tid}",)).fetchone()[0] == "Nombre nuevo"
    assert ingest_codex.refresh_titles(store) == 0  # unchanged: no write
