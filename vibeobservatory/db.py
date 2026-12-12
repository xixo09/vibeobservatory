"""SQLite schema and helpers for the Observatory store."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from . import paths
from .sqlite_reader import sqlite_uri
from .tail import long_path

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS sessions (
    session_key TEXT PRIMARY KEY,          -- claude:<sid> | claude:<sid>/<agentId> | codex:<threadId>
    provider TEXT,                         -- claude | codex (nullable: SQLite checks NOT NULL before upsert conflict)
    profile TEXT,                          -- stable profile id (pinned, T3 providerInstanceId or derived from the home path)
    agent_kind TEXT NOT NULL DEFAULT 'main', -- main | subagent
    parent_session_key TEXT,
    parent_tool_use_id TEXT,
    agent_type TEXT,
    native_id TEXT,
    entrypoint TEXT,
    client_version TEXT,
    cwd TEXT,
    project_label TEXT,
    scope TEXT,                            -- work | personal | client | private | system
    client_label TEXT,
    account_label TEXT,
    model TEXT,
    title TEXT,
    started_at TEXT,
    last_at TEXT,
    source_file TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT,
    archived_evidence TEXT
);
CREATE INDEX IF NOT EXISTS ix_sessions_last ON sessions(last_at);
CREATE INDEX IF NOT EXISTS ix_sessions_native ON sessions(native_id);
CREATE INDEX IF NOT EXISTS ix_sessions_parent ON sessions(parent_session_key);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_key TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,       -- prompt | tool | file_read | file_write | file_search | shell | web_search | web_fetch | mcp
                              -- | subagent | delegation | agent_message | skill | instructions | compaction
    category TEXT NOT NULL,   -- internet | vault | project | instructions | state | mcp | agent | shell | folder | config | other
    tool TEXT,
    target TEXT,
    evidence TEXT NOT NULL DEFAULT 'observed',  -- observed | inferred
    source TEXT NOT NULL,     -- claude_jsonl | codex_jsonl | t3_sqlite
    source_ref TEXT NOT NULL UNIQUE,
    tool_use_id TEXT,
    result_chars INTEGER,
    is_error INTEGER,
    est_tokens INTEGER,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_session_ts ON events(session_key, ts);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_events_tool_use ON events(tool_use_id);

-- One row per model response (Claude: deduplicated by message id; Codex: per token_count line).
CREATE TABLE IF NOT EXISTS usage (
    session_key TEXT NOT NULL,
    response_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    model TEXT,
    input_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    reasoning_tokens INTEGER DEFAULT 0,
    context_tokens INTEGER DEFAULT 0,      -- prompt size of this request (input + cache read + cache write)
    PRIMARY KEY (session_key, response_id)
);
CREATE INDEX IF NOT EXISTS ix_usage_ts ON usage(ts);
CREATE INDEX IF NOT EXISTS ix_usage_session_ts ON usage(session_key, ts);

-- Materialized per-session aggregates so SUMMARY_SQL avoids correlated subqueries per row.
CREATE TABLE IF NOT EXISTS session_stats (
    session_key TEXT PRIMARY KEY,
    responses INTEGER NOT NULL DEFAULT 0,
    initial_context INTEGER,
    current_context INTEGER,
    peak_context INTEGER,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    input_total INTEGER NOT NULL DEFAULT 0,
    compactions INTEGER NOT NULL DEFAULT 0,
    event_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ingest_state (
    file_path TEXT PRIMARY KEY,
    offset INTEGER NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    session_key TEXT,
    line_no INTEGER NOT NULL DEFAULT 0
);

-- T3 topology (refreshed from the read-only T3 database).
CREATE TABLE IF NOT EXISTS t3_projects (
    project_id TEXT PRIMARY KEY,
    title TEXT,
    pinned INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS t3_threads (
    thread_id TEXT PRIMARY KEY,
    title TEXT,
    project_title TEXT,
    project_root TEXT,
    provider_instance TEXT,
    delegated_from_thread TEXT,
    created_at TEXT,
    archived INTEGER
);
CREATE TABLE IF NOT EXISTS t3_native (
    native_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    max_context_tokens INTEGER
);
-- Fleet polls look up the native sessions of each open thread: without this index every lookup scans sessions.
CREATE INDEX IF NOT EXISTS ix_t3_native_thread ON t3_native(thread_id);
CREATE TABLE IF NOT EXISTS t3_links (
    parent_thread TEXT NOT NULL,
    child_thread TEXT NOT NULL,
    kind TEXT NOT NULL,                    -- delegated | app_subagent
    PRIMARY KEY (parent_thread, child_thread, kind)
);
-- T3 app-owned and provider-native subagent statuses. Native task ids, when available, name
-- their transcript (Claude: claude:<parent sid>/<native_task_id>; Codex: the child thread id).
CREATE TABLE IF NOT EXISTS t3_subagents (
    child_thread TEXT PRIMARY KEY,
    parent_thread TEXT NOT NULL,
    native_task_id TEXT,
    status TEXT
);
CREATE INDEX IF NOT EXISTS idx_t3_subagents_task ON t3_subagents(native_task_id);

-- Orchestrator (harness) contexts read from Orca / Herdr metadata, and their observed or inferred links to sessions.
CREATE TABLE IF NOT EXISTS orchestrator_contexts (
    orchestrator TEXT NOT NULL,
    context_id TEXT NOT NULL,
    workspace TEXT,
    worktree TEXT,
    cwd TEXT,
    pane TEXT,
    agent TEXT,
    state TEXT,
    state_at TEXT,
    label TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (orchestrator, context_id)
);
CREATE TABLE IF NOT EXISTS session_orchestrator_links (
    orchestrator TEXT NOT NULL,
    provider TEXT NOT NULL,
    native_id TEXT NOT NULL,
    context_id TEXT NOT NULL,
    relation TEXT NOT NULL CHECK (relation IN ('created','resumed','associated')),
    evidence TEXT NOT NULL CHECK (evidence IN ('observed','inferred')),
    source TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    local INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (orchestrator, provider, native_id, context_id, source)
);
CREATE INDEX IF NOT EXISTS ix_orchestrator_links_native ON session_orchestrator_links(provider,native_id,evidence,local);

-- Claude sessions seen running on this machine (profile sessions/*.json registry, which file sync tools do not carry).
CREATE TABLE IF NOT EXISTS local_sessions (
    native_id TEXT PRIMARY KEY,
    profile TEXT,
    host TEXT,
    entrypoint TEXT,
    source TEXT NOT NULL DEFAULT 'sessions',
    evidence TEXT NOT NULL DEFAULT 'observed',
    first_seen TEXT,
    last_seen TEXT
);

CREATE VIEW IF NOT EXISTS v_session_tokens AS
SELECT s.session_key,
       s.provider, s.profile, s.agent_kind, s.parent_session_key, s.project_label, s.scope, s.model, s.title,
       s.started_at, s.last_at,
       COUNT(u.response_id) AS responses,
       (SELECT u2.context_tokens FROM usage u2 WHERE u2.session_key = s.session_key ORDER BY u2.ts ASC LIMIT 1) AS initial_context_tokens,
       (SELECT u3.context_tokens FROM usage u3 WHERE u3.session_key = s.session_key ORDER BY u3.ts DESC LIMIT 1) AS current_context_tokens,
       MAX(u.context_tokens) AS peak_context_tokens,
       SUM(u.input_tokens) AS input_tokens,
       SUM(u.cache_read_tokens) AS cache_read_tokens,
       SUM(u.cache_write_tokens) AS cache_write_tokens,
       SUM(u.output_tokens) AS output_tokens,
       SUM(u.reasoning_tokens) AS reasoning_tokens
FROM sessions s LEFT JOIN usage u ON u.session_key = s.session_key
GROUP BY s.session_key;
"""


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    if readonly:
        con = sqlite3.connect(sqlite_uri(path, mode="ro"), uri=True, check_same_thread=False)
    else:
        con = sqlite3.connect(str(path), check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    return con


# Columns added after the first release; applied with ALTER TABLE on existing databases.
MIGRATIONS = {
    "local_sessions": {
        "source": "TEXT NOT NULL DEFAULT 'sessions'",
        "evidence": "TEXT NOT NULL DEFAULT 'observed'",
    },
    "events": {
        "result_at": "TEXT",           # time of the matching tool_result (observed end of the call)
    },
    "sessions": {
        "max_context_tokens": "INTEGER",
        "archived": "INTEGER NOT NULL DEFAULT 0",
        "archived_at": "TEXT",
        "archived_evidence": "TEXT",
    },
    "t3_native": {
        "max_context_tokens": "INTEGER",
    },
    "t3_subagents": {
        "started_at": "TEXT",
    },
    "t3_threads": {
        "project_id": "TEXT",
        "parent_thread_id": "TEXT",
        "relation": "TEXT",
        "updated_at": "TEXT",
        "settled_at": "TEXT",
        "snoozed_until": "TEXT",
        "run_status": "TEXT",          # running | completed | failed | interrupted | cancelled (latest turn)
        "run_started_at": "TEXT",
        "pending_requests": "INTEGER DEFAULT 0",  # open approval / user-input requests
        "pending_kind": "TEXT",
        "pending_since": "TEXT",
        "deleted_at": "TEXT",          # deleted in T3: kept for the history, hidden from the fleet
        "max_context_tokens": "INTEGER",
        # Latest context compaction T3 reports for the thread (turn item of type 'compaction').
        "compact_id": "TEXT",
        "compact_status": "TEXT",      # T3 item status: completed when done, anything else while it runs
        "compact_started_at": "TEXT",
        "compact_completed_at": "TEXT",
        "compact_before": "INTEGER",   # context tokens before / after
        "compact_after": "INTEGER",
    },
}


def backfill_session_stats(con: sqlite3.Connection, full: bool = False) -> int:
    """Populate (or fully rebuild when full=True) session_stats via fast bulk GROUP BY."""
    if not full:
        missing = con.execute(
            "SELECT COUNT(*) FROM sessions s WHERE NOT EXISTS (SELECT 1 FROM session_stats st WHERE st.session_key = s.session_key)"
        ).fetchone()[0]
        if not missing:
            return 0
    where_clause = "" if full else "WHERE NOT EXISTS (SELECT 1 FROM session_stats st WHERE st.session_key = s.session_key)"
    cur = con.execute(f"""
        INSERT OR REPLACE INTO session_stats
            (session_key, responses, initial_context, current_context, peak_context,
             output_tokens, input_total, compactions, event_count)
        WITH u_agg AS (
            SELECT session_key,
                   COUNT(*) AS responses,
                   MAX(context_tokens) AS peak_context,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(input_tokens + cache_read_tokens + cache_write_tokens), 0) AS input_total
            FROM usage GROUP BY session_key
        ),
        u_first AS (
            SELECT session_key, context_tokens FROM (
                SELECT session_key, context_tokens,
                       ROW_NUMBER() OVER (PARTITION BY session_key ORDER BY ts ASC) AS rn
                FROM usage
            ) WHERE rn = 1
        ),
        u_last AS (
            SELECT session_key, context_tokens FROM (
                SELECT session_key, context_tokens,
                       ROW_NUMBER() OVER (PARTITION BY session_key ORDER BY ts DESC) AS rn
                FROM usage
            ) WHERE rn = 1
        ),
        e_agg AS (
            SELECT session_key,
                   COUNT(*) AS event_count,
                   SUM(CASE WHEN kind = 'compaction' THEN 1 ELSE 0 END) AS compactions
            FROM events GROUP BY session_key
        )
        SELECT s.session_key,
               COALESCE(u.responses, 0),
               uf.context_tokens,
               ul.context_tokens,
               u.peak_context,
               COALESCE(u.output_tokens, 0),
               COALESCE(u.input_total, 0),
               COALESCE(e.compactions, 0),
               COALESCE(e.event_count, 0)
        FROM sessions s
        LEFT JOIN u_agg u ON u.session_key = s.session_key
        LEFT JOIN u_first uf ON uf.session_key = s.session_key
        LEFT JOIN u_last ul ON ul.session_key = s.session_key
        LEFT JOIN e_agg e ON e.session_key = s.session_key
        {where_clause}
    """)
    return cur.rowcount


def init_db(path: Path) -> sqlite3.Connection:
    con = connect(path)
    con.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    # Migrate legacy Gemini prompt source_ref (':step:' -> ':prompt:') so prompts never collide with tool_calls.
    con.execute(
        "UPDATE OR IGNORE events SET source_ref = replace(source_ref, ':step:', ':prompt:')"
        " WHERE source = 'gemini_jsonl' AND kind = 'prompt' AND source_ref LIKE '%:step:%'"
    )
    # Chats a desktop app started without a project were labelled with its made-up folder: no project.
    scratch = [(r[0],) for r in con.execute(
        "SELECT session_key, cwd FROM sessions WHERE project_label <> '—'"
        " AND (cwd LIKE '%Codex%' OR cwd LIKE '%scratch-workspaces%')") if paths.is_app_scratch(r[1])]
    con.executemany("UPDATE sessions SET project_label = '—' WHERE session_key = ?", scratch)
    # Codex subagents read before the parent's copied history was skipped: marked 'main' and holding the
    # parent's events and usage. Clear them and their read position so they are imported again.
    # The rollout may have moved since (archived_sessions/, .zst): its read positions are found by thread id.
    # A subagent whose rollout is no longer on disk keeps what it has; only its kind is corrected.
    stale = con.execute("SELECT session_key, native_id FROM sessions WHERE provider = 'codex'"
                        " AND agent_kind = 'main' AND parent_session_key IS NOT NULL").fetchall()
    con.executemany("UPDATE sessions SET agent_kind = 'subagent' WHERE session_key = ?", [(r[0],) for r in stale])
    for key, native in stale:
        files = [r[0] for r in con.execute("SELECT file_path FROM ingest_state WHERE instr(file_path, ?) > 0",
                                           (native,))] if native else []
        if not any(os.path.exists(long_path(f)) for f in files):
            continue
        con.execute("DELETE FROM events WHERE session_key = ?", (key,))
        con.execute("DELETE FROM usage WHERE session_key = ?", (key,))
        # Times, model and title may have come from the parent's copied lines: read again from the child's own.
        con.execute("UPDATE sessions SET started_at = NULL, last_at = NULL, model = NULL, title = NULL"
                    " WHERE session_key = ?", (key,))
        con.executemany("DELETE FROM ingest_state WHERE file_path = ?", [(f,) for f in files])
    # Full rebuild on startup guarantees zero drift after crashes or backfill commands.
    backfill_session_stats(con, full=True)
    con.commit()
    return con
