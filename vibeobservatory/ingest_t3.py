"""T3 Code topology from its SQLite database, read strictly read-only (mode=ro or a snapshot copy)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from . import classify as C
from . import paths
from .config import CONFIG
from .sqlite_reader import SqliteSource

T3_TABLES = ("projection_projects", "orchestration_v2_projection_threads", "orchestration_v2_projection_provider_turns",
             "orchestration_v2_projection_runtime_requests", "orchestration_v2_projection_provider_threads",
             "orchestration_v2_projection_subagents")
_SOURCES: dict[tuple, SqliteSource] = {}


def t3_source() -> SqliteSource:
    """Reader for statev2.sqlite (direct mode=ro on a native disk, snapshot across OS boundaries)."""
    io = paths.io_path(str(CONFIG.t3_db))
    mapped = str(io) != str(Path(CONFIG.t3_db))
    key = (str(io), CONFIG.sqlite_read_mode, mapped, str(CONFIG.data_dir))
    if key not in _SOURCES:
        _SOURCES[key] = SqliteSource(io, CONFIG.data_dir / "snapshots", CONFIG.sqlite_read_mode, mapped)
    return _SOURCES[key]


def schema_fingerprint(src: sqlite3.Connection) -> dict:
    """Columns of the T3 tables we read, hashed: changes when T3 migrates its schema."""
    cols: dict[str, list[str]] = {}
    for t in T3_TABLES:
        try:
            cols[t] = [r[1] for r in src.execute(f"PRAGMA table_info({t})")]
        except sqlite3.Error:
            cols[t] = []
    raw = ";".join(f"{t}:{','.join(c)}" for t, c in sorted(cols.items()))
    return {"fingerprint": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12],
            "missing": [t for t, c in cols.items() if not c]}


def _query(src: sqlite3.Connection, name: str, sqls: list[str], degraded: list[str]) -> list:
    """First SQL variant that works; [] (and a 'degraded' mark) when the table or a column is gone."""
    for sql in sqls:
        try:
            return src.execute(sql).fetchall()
        except sqlite3.Error:
            continue
    degraded.append(name)
    return []


THREADS_SQL = """SELECT t.thread_id, t.title, t.provider_instance_id, t.created_at, t.archived_at, t.updated_at, t.deleted_at,
                      json_extract(t.payload_json, '$.delegatedFrom.threadId') AS delegated_from,
                      json_extract(t.payload_json, '$.settledAt') AS settled_at,
                      json_extract(t.payload_json, '$.snoozedUntil') AS snoozed_until,
                      {metadata},
                      {project}
               FROM orchestration_v2_projection_threads t {join}"""


# Latest context compaction per thread. The (thread_id, type, status) index answers type = 'compaction' without
# touching the table, so payload_json is only read for compaction rows. Only rows still
# running or updated in the last day: older ones no longer show anywhere.
COMPACTIONS_INDEX = "orchestration_v2_projection_turn_items_thread_type_idx"
COMPACTIONS_SQL = """SELECT thread_id, item_id, status, started_at, completed_at, before_tokens, after_tokens FROM (
    SELECT ti.thread_id, ti.turn_item_id AS item_id, ti.status,
           json_extract(ti.payload_json, '$.startedAt') AS started_at,
           json_extract(ti.payload_json, '$.completedAt') AS completed_at,
           json_extract(ti.payload_json, '$.beforeTokenCount') AS before_tokens,
           json_extract(ti.payload_json, '$.afterTokenCount') AS after_tokens,
           ROW_NUMBER() OVER (PARTITION BY ti.thread_id ORDER BY ti.updated_at DESC, ti.ordinal DESC) AS rn
    FROM orchestration_v2_projection_turn_items ti {indexed}
    WHERE ti.type = 'compaction'
      AND (ti.status NOT IN ('completed', 'failed', 'cancelled', 'interrupted')
           OR ti.updated_at >= strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-1 day'))
) WHERE rn = 1"""


EXCLUDED = "<excluded>"


def _project_privacy(title: str | None, workspace_root: str | None) -> tuple[str | None, bool]:
    """Stored title of a T3 project and whether its threads must be hidden, decided by the workspace root like
    thread titles: an exclude marker (in the root or the title) gives "<excluded>", a client in label mode its
    opaque label; otherwise the title itself (clear mode)."""
    root = C.norm(workspace_root) if workspace_root else None
    if C.is_excluded(root, title):
        return EXCLUDED, True
    client = C.client_name(root) if root else None
    if client and C.labels_clients(root):
        return C.client_label(client, root), True
    return title, False


def _projected_title(title: str | None, workspace_root: str | None) -> str:
    """Title stored in t3_projects: same privacy rule as the threads, redacted in clear mode."""
    stored, hidden = _project_privacy(title, workspace_root)
    return stored if hidden else C.redact_text(title or "")


def _int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def refresh(con: sqlite3.Connection) -> dict:
    """Copy threads, native session ids and delegation links into the Observatory store."""
    if CONFIG.orchestrators_mode == "manual" and "t3" not in CONFIG.orchestrators_enabled:
        return {"t3": "disabled"}
    source = t3_source()
    if not source.exists() and not source.snap.is_file():
        return {"t3": "missing", "read": source.status()}
    try:
        src = source.connect()
    except sqlite3.Error as exc:
        return {"t3": "unreadable", "error": str(exc)[:200], "read": source.status()}
    if src is None:
        return {"t3": "unreadable", "read": source.status()}
    degraded: list[str] = []
    try:
        schema = schema_fingerprint(src)
        thread_cols = {r[1] for r in src.execute('PRAGMA table_info(orchestration_v2_projection_threads)')}
        metadata = ("t.project_id" if "project_id" in thread_cols else "NULL AS project_id")
        metadata += (", json_extract(t.payload_json, '$.lineage.parentThreadId') AS lineage_parent,"
                     " json_extract(t.payload_json, '$.lineage.relationshipToParent') AS relationship")
        threads = _query(src, "threads", [
            THREADS_SQL.format(project="p.title AS project_title, p.workspace_root",
                               join="LEFT JOIN projection_projects p ON p.project_id = t.project_id", metadata=metadata),
            THREADS_SQL.format(project="NULL AS project_title, NULL AS workspace_root", join="", metadata=metadata),
        ], degraded)
        project_cols = {r[1] for r in src.execute('PRAGMA table_info(projection_projects)')}
        project_where = [f"{col} IS NULL" for col in ("archived_at", "deleted_at") if col in project_cols]
        pinned = "pinned_at IS NOT NULL" if "pinned_at" in project_cols else "0"
        project_root = "workspace_root" if "workspace_root" in project_cols else "NULL AS workspace_root"
        projects = _query(src, "projects", [
            f"SELECT project_id, title, {project_root}, {pinned} AS pinned FROM projection_projects"
            + (" WHERE " + " AND ".join(project_where) if project_where else "")], degraded)
        # Latest provider turn per thread: tells whether the agent is working right now.
        runs = {r["thread_id"]: r for r in _query(src, "provider_turns", [
            """SELECT thread_id, status, started_at FROM (
                   SELECT thread_id, status, started_at,
                          ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY started_at DESC) AS rn
                   FROM orchestration_v2_projection_provider_turns) WHERE rn = 1"""], degraded)}
        # Open approval / user-input requests (anything not resolved or cancelled).
        pending = {r["thread_id"]: r for r in _query(src, "runtime_requests", [
            """SELECT thread_id, COUNT(*) AS n, MIN(created_at) AS since, MAX(kind) AS kind
               FROM orchestration_v2_projection_runtime_requests
               WHERE status NOT IN ('resolved', 'cancelled', 'expired', 'failed') GROUP BY thread_id"""], degraded)}
        # Latest reported context window per thread from T3 provider threads.
        ctx_max = {r["thread_id"]: r["max_tokens"] for r in _query(src, "context_window", [
            """SELECT thread_id, max_tokens FROM (
                   SELECT thread_id,
                          CAST(json_extract(payload_json, '$.contextUsage.maxTokens') AS INTEGER) AS max_tokens,
                          ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY updated_at DESC) AS rn
                   FROM orchestration_v2_projection_provider_threads
                   WHERE json_extract(payload_json, '$.contextUsage.maxTokens') IS NOT NULL
               ) WHERE rn = 1"""], degraded)}
        natives = _query(src, "native_threads", [
            """SELECT native_id, thread_id, max_tokens FROM (
                   SELECT json_extract(payload_json, '$.nativeThreadRef.nativeId') AS native_id,
                          thread_id,
                          CAST(json_extract(payload_json, '$.contextUsage.maxTokens') AS INTEGER) AS max_tokens,
                          ROW_NUMBER() OVER (
                              PARTITION BY json_extract(payload_json, '$.nativeThreadRef.nativeId')
                              ORDER BY (json_extract(payload_json, '$.contextUsage.maxTokens') IS NOT NULL) DESC,
                                       updated_at DESC
                          ) AS rn
                   FROM orchestration_v2_projection_provider_threads
                   WHERE json_extract(payload_json, '$.nativeThreadRef.nativeId') IS NOT NULL
               ) WHERE rn = 1"""], degraded)
        subs = _query(src, "app_subagents", [
            """SELECT thread_id, child_thread_id FROM orchestration_v2_projection_subagents
               WHERE origin = 'app_owned' AND child_thread_id IS NOT NULL"""], degraded)
        compactions = _query(src, "compactions", [COMPACTIONS_SQL.format(indexed=f"INDEXED BY {COMPACTIONS_INDEX}"),
                                                  COMPACTIONS_SQL.format(indexed="")], degraded)
        natives_sub = _query(src, "native_subagents", [
            """SELECT thread_id, child_thread_id, status, started_at,
                      json_extract(payload_json, '$.nativeTaskRef.nativeId') AS native_task_id
               FROM orchestration_v2_projection_subagents
               WHERE child_thread_id IS NOT NULL""",
            """SELECT thread_id, child_thread_id, status, NULL AS started_at,
                      json_extract(payload_json, '$.nativeTaskRef.nativeId') AS native_task_id
               FROM orchestration_v2_projection_subagents WHERE child_thread_id IS NOT NULL"""], degraded)
    finally:
        src.close()

    with con:
        con.execute("DELETE FROM t3_projects")
        con.executemany("INSERT INTO t3_projects (project_id, title, pinned) VALUES (?,?,?)",
                        [(r['project_id'], _projected_title(r['title'], r['workspace_root']), r['pinned'])
                         for r in projects])
        app_parents = {s['child_thread_id']: s['thread_id'] for s in subs}
        for r in threads:
            root = C.norm(r["workspace_root"]) if r["workspace_root"] else None
            project_title, hide = _project_privacy(r["project_title"], r["workspace_root"])
            if r["deleted_at"]:
                # T3 renames deleted threads to "Deleted thread": keep the title already stored, only mark it
                # (and hide what an earlier release stored in clear for an excluded or labelled project).
                con.execute("UPDATE t3_threads SET deleted_at = ? WHERE thread_id = ?", (r["deleted_at"], r["thread_id"]))
                if hide:
                    con.execute("UPDATE t3_threads SET title = NULL, project_root = NULL, project_title = ?"
                                " WHERE thread_id = ?", (project_title, r["thread_id"]))
                continue
            run = runs.get(r["thread_id"])
            pend = pending.get(r["thread_id"])
            con.execute(
                "INSERT INTO t3_threads (thread_id, title, project_title, project_root, provider_instance,"
                " delegated_from_thread, created_at, archived, updated_at, settled_at, snoozed_until, run_status,"
                " run_started_at, pending_requests, pending_kind, pending_since, max_context_tokens)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(thread_id) DO UPDATE SET title=excluded.title, project_title=excluded.project_title,"
                " project_root=excluded.project_root, provider_instance=excluded.provider_instance,"
                " delegated_from_thread=excluded.delegated_from_thread, archived=excluded.archived,"
                " updated_at=excluded.updated_at, settled_at=excluded.settled_at, snoozed_until=excluded.snoozed_until,"
                " run_status=excluded.run_status, run_started_at=excluded.run_started_at,"
                " pending_requests=excluded.pending_requests, pending_kind=excluded.pending_kind,"
                " pending_since=excluded.pending_since,"
                " max_context_tokens=COALESCE(excluded.max_context_tokens, t3_threads.max_context_tokens)",
                (r["thread_id"], None if hide else C.truncate(C.redact_text(r["title"] or ""), 160),
                 project_title,
                 None if hide else root, r["provider_instance_id"], r["delegated_from"], r["created_at"],
                 1 if r["archived_at"] else 0, r["updated_at"], r["settled_at"], r["snoozed_until"],
                 run["status"] if run else None, run["started_at"] if run else None,
                 pend["n"] if pend else 0, pend["kind"] if pend else None, pend["since"] if pend else None,
                 ctx_max.get(r["thread_id"])))
            is_sub = r["relationship"] == "subagent" or r["thread_id"] in app_parents
            parent = r["lineage_parent"] if is_sub else r["delegated_from"]
            if is_sub and not parent:
                parent = app_parents.get(r["thread_id"])
            con.execute("UPDATE t3_threads SET project_id=?, parent_thread_id=?, relation=? WHERE thread_id=?",
                        (r["project_id"], parent, "subagent" if is_sub else "launched" if parent else None, r["thread_id"]))
            if r["delegated_from"]:
                con.execute("INSERT OR IGNORE INTO t3_links (parent_thread, child_thread, kind) VALUES (?,?,'delegated')",
                            (r["delegated_from"], r["thread_id"]))
        for r in compactions:
            con.execute("UPDATE t3_threads SET compact_id = ?, compact_status = ?, compact_started_at = ?,"
                        " compact_completed_at = ?, compact_before = ?, compact_after = ? WHERE thread_id = ?",
                        (r["item_id"], r["status"], r["started_at"], r["completed_at"],
                         _int(r["before_tokens"]), _int(r["after_tokens"]), r["thread_id"]))
        for r in natives:
            con.execute(
                "INSERT INTO t3_native (native_id, thread_id, max_context_tokens) VALUES (?,?,?)"
                " ON CONFLICT(native_id) DO UPDATE SET thread_id=excluded.thread_id,"
                " max_context_tokens=COALESCE(excluded.max_context_tokens, t3_native.max_context_tokens)",
                (r["native_id"], r["thread_id"], r["max_tokens"]))
        for r in subs:
            child = r["child_thread_id"]
            if child and not child.startswith("thread:subagent:"):
                con.execute("INSERT OR IGNORE INTO t3_links (parent_thread, child_thread, kind) VALUES (?,?,'app_subagent')",
                            (r["thread_id"], child))
        for r in natives_sub:
            con.execute("INSERT INTO t3_subagents (child_thread, parent_thread, native_task_id, status, started_at) VALUES (?,?,?,?,?)"
                        " ON CONFLICT(child_thread) DO UPDATE SET parent_thread=excluded.parent_thread,"
                        " native_task_id=excluded.native_task_id, status=excluded.status, started_at=excluded.started_at",
                        (r["child_thread_id"], r["thread_id"], r["native_task_id"], r["status"], r["started_at"]))
    return {"threads": sum(1 for r in threads if not r["deleted_at"]), "natives": len(natives), "links": len(subs),
            "schema": {**schema, "degraded": degraded}, "read": source.status()}


def payload_json_safe(value) -> str:
    return json.dumps(value, ensure_ascii=False)
