"""Write-side helpers shared by the ingesters."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

from . import secrets_audit

KEEP_FIRST = {"provider", "profile", "parent_session_key", "parent_tool_use_id", "agent_type", "native_id",
              "entrypoint", "cwd", "project_label", "scope", "client_label", "source_file"}
TAKE_LATEST = {"client_version", "account_label", "model", "title", "max_context_tokens"}


class Store:
    def __init__(self, con: sqlite3.Connection, notify: Callable[[dict], None] | None = None):
        self.con = con
        self.notify = notify
        self.live = False  # when True, inserted events are pushed to notify()
        self.touched_sessions: set[str] = set()

    # ---- sessions -------------------------------------------------------
    def upsert_session(self, key: str, ts: str | None = None, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if v not in (None, "")}
        cols = ["session_key"] + list(fields) + ["started_at", "last_at"]
        vals = [key] + list(fields.values()) + [ts, ts]
        sets = []
        for k in fields:
            if k in KEEP_FIRST:
                sets.append(f"{k} = COALESCE(sessions.{k}, excluded.{k})")
            else:
                sets.append(f"{k} = COALESCE(excluded.{k}, sessions.{k})")
        sets.append("started_at = CASE WHEN sessions.started_at IS NULL OR (excluded.started_at IS NOT NULL AND excluded.started_at < sessions.started_at) THEN excluded.started_at ELSE sessions.started_at END")
        sets.append("last_at = CASE WHEN sessions.last_at IS NULL OR (excluded.last_at IS NOT NULL AND excluded.last_at > sessions.last_at) THEN excluded.last_at ELSE sessions.last_at END")
        sql = (f"INSERT INTO sessions ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
               f"ON CONFLICT(session_key) DO UPDATE SET {', '.join(sets)}")
        self.con.execute(sql, vals)
        self.touched_sessions.add(key)
        if "parent_session_key" in fields:
            self._sync_subagent_archived(key, fields["parent_session_key"])

    def _root_session_key(self, key: str) -> str:
        cur = key
        seen = {cur}
        for _ in range(8):
            row = self.con.execute(
                "SELECT parent_session_key FROM sessions WHERE session_key = ?", (cur,)
            ).fetchone()
            parent = row["parent_session_key"] if row else None
            if not parent or parent in seen:
                break
            seen.add(parent)
            cur = parent
        return cur

    def _descendant_keys(self, key: str) -> list[str]:
        out: list[str] = []
        queue = [key]
        seen = {key}
        while queue:
            parent = queue.pop(0)
            for (child,) in self.con.execute(
                "SELECT session_key FROM sessions WHERE parent_session_key = ?", (parent,)
            ):
                if child not in seen:
                    seen.add(child)
                    out.append(child)
                    queue.append(child)
        return out

    def _sync_subagent_archived(self, key: str, parent_key: str) -> None:
        root = self._root_session_key(parent_key)
        row = self.con.execute(
            "SELECT archived, archived_at, archived_evidence FROM sessions WHERE session_key = ?", (root,)
        ).fetchone()
        if row is None:
            return
        cur = self.con.execute(
            "SELECT archived, archived_at, archived_evidence FROM sessions WHERE session_key = ?", (key,)
        ).fetchone()
        if cur is None:
            return
        target = (int(row["archived"] or 0), row["archived_at"], row["archived_evidence"])
        if (int(cur["archived"] or 0), cur["archived_at"], cur["archived_evidence"]) != target:
            self.con.execute(
                "UPDATE sessions SET archived = ?, archived_at = ?, archived_evidence = ? WHERE session_key = ?",
                (*target, key),
            )
            self.touched_sessions.add(key)

    def set_archived(
        self,
        key: str,
        archived: bool,
        archived_at: str | None = None,
        evidence: str = "observed",
    ) -> bool:
        """Set observed archived state on a main session and propagate it to its subagents."""
        row = self.con.execute(
            "SELECT agent_kind, archived, archived_at, archived_evidence FROM sessions WHERE session_key = ?",
            (key,),
        ).fetchone()
        if row is None or row["agent_kind"] == "subagent":
            return False
        target = (1, archived_at, evidence) if archived else (0, None, None)
        changed = False
        for target_key in [key, *self._descendant_keys(key)]:
            cur = row if target_key == key else self.con.execute(
                "SELECT archived, archived_at, archived_evidence FROM sessions WHERE session_key = ?",
                (target_key,),
            ).fetchone()
            if cur is None:
                continue
            if (int(cur["archived"] or 0), cur["archived_at"], cur["archived_evidence"]) != target:
                self.con.execute(
                    "UPDATE sessions SET archived = ?, archived_at = ?, archived_evidence = ? WHERE session_key = ?",
                    (*target, target_key),
                )
                self.touched_sessions.add(target_key)
                changed = True
        return changed

    # ---- events ---------------------------------------------------------
    def add_event(self, session_key: str, ts: str, kind: str, category: str, source: str, source_ref: str,
                  tool: str | None = None, target: str | None = None, evidence: str = "observed",
                  tool_use_id: str | None = None, est_tokens: int | None = None,
                  detail: dict | None = None) -> bool:
        detail = secrets_audit.apply(kind, category, target, detail)
        cur = self.con.execute(
            "INSERT OR IGNORE INTO events (session_key, ts, kind, category, tool, target, evidence, source, source_ref,"
            " tool_use_id, est_tokens, detail) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (session_key, ts, kind, category, tool, target, evidence, source, source_ref, tool_use_id, est_tokens,
             json.dumps(detail, ensure_ascii=False) if detail else None))
        inserted = cur.rowcount == 1
        if inserted:
            self.touched_sessions.add(session_key)
            if self.live and self.notify:
                event = {"id": cur.lastrowid, "session_key": session_key, "ts": ts, "kind": kind, "category": category,
                         "tool": tool, "target": target, "evidence": evidence, "detail": detail}
                if kind == "shell":
                    from .resources import command_info  # imported late: resources pulls in the whole config
                    event["cmd"] = command_info(target or "")
                self.notify({"type": "event", "event": event})
        return inserted

    def set_tool_result(self, session_key: str, tool_use_id: str, result_chars: int, is_error: bool,
                        ts: str | None = None) -> None:
        """Size, error flag and time of a tool's result (the time is the observed end of the call)."""
        cur = self.con.execute(
            "UPDATE events SET result_chars = ?, is_error = ?, result_at = ? WHERE source_ref = ? AND result_chars IS NULL",
            (result_chars, 1 if is_error else 0, ts, f"{session_key}:{tool_use_id}"))
        if cur.rowcount and self.live and self.notify:
            self.notify({"type": "result", "session_key": session_key, "tool_use_id": tool_use_id,
                         "result_chars": result_chars, "is_error": bool(is_error)})

    def set_sources(self, session_key: str, tool_use_id: str, text: str) -> None:
        """Domains a web search returned, from its result text (only domains are kept, never the content)."""
        from .classify import web_sources  # late: classify pulls in the whole config
        domains = web_sources(text)
        if domains:
            self.con.execute(
                "UPDATE events SET detail = json_set(COALESCE(detail, '{}'), '$.sources', json(?))"
                " WHERE source_ref = ? AND kind = 'web_search' AND json_extract(detail, '$.sources') IS NULL",
                (json.dumps(domains), f"{session_key}:{tool_use_id}"))

    # ---- usage ----------------------------------------------------------
    def add_usage(self, session_key: str, response_id: str, ts: str, model: str | None, input_tokens: int,
                  cache_read: int, cache_write: int, output: int, reasoning: int, context: int) -> None:
        cur = self.con.execute(
            "INSERT INTO usage (session_key, response_id, ts, model, input_tokens, cache_read_tokens, cache_write_tokens,"
            " output_tokens, reasoning_tokens, context_tokens) VALUES (?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(session_key, response_id) DO UPDATE SET"
            " output_tokens = MAX(usage.output_tokens, excluded.output_tokens),"
            " input_tokens = MAX(usage.input_tokens, excluded.input_tokens),"
            " cache_read_tokens = MAX(usage.cache_read_tokens, excluded.cache_read_tokens),"
            " cache_write_tokens = MAX(usage.cache_write_tokens, excluded.cache_write_tokens),"
            " context_tokens = MAX(usage.context_tokens, excluded.context_tokens)",
            (session_key, response_id, ts, model, input_tokens, cache_read, cache_write, output, reasoning, context))
        if cur.rowcount:
            self.touched_sessions.add(session_key)

    def refresh_stats(self, keys: set[str] | list[str]) -> None:
        """Recompute materialized session_stats rows for the given session keys in one batched query."""
        key_list = [k for k in dict.fromkeys(keys) if k]
        if not key_list:
            return
        # Chunk below SQLite's bind parameter limit.
        for i in range(0, len(key_list), 200):
            chunk = key_list[i:i + 200]
            marks = ",".join("?" * len(chunk))
            self.con.execute(f"""
                INSERT OR REPLACE INTO session_stats
                    (session_key, responses, initial_context, current_context, peak_context,
                     output_tokens, input_total, compactions, event_count)
                WITH u_agg AS (
                    SELECT session_key,
                           COUNT(*) AS responses,
                           MAX(context_tokens) AS peak_context,
                           COALESCE(SUM(output_tokens), 0) AS output_tokens,
                           COALESCE(SUM(input_tokens + cache_read_tokens + cache_write_tokens), 0) AS input_total
                    FROM usage WHERE session_key IN ({marks}) GROUP BY session_key
                ),
                u_first AS (
                    SELECT session_key, context_tokens FROM (
                        SELECT session_key, context_tokens,
                               ROW_NUMBER() OVER (PARTITION BY session_key ORDER BY ts ASC) AS rn
                        FROM usage WHERE session_key IN ({marks})
                    ) WHERE rn = 1
                ),
                u_last AS (
                    SELECT session_key, context_tokens FROM (
                        SELECT session_key, context_tokens,
                               ROW_NUMBER() OVER (PARTITION BY session_key ORDER BY ts DESC) AS rn
                        FROM usage WHERE session_key IN ({marks})
                    ) WHERE rn = 1
                ),
                e_agg AS (
                    SELECT session_key,
                           COUNT(*) AS event_count,
                           SUM(CASE WHEN kind = 'compaction' THEN 1 ELSE 0 END) AS compactions
                    FROM events WHERE session_key IN ({marks}) GROUP BY session_key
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
                WHERE s.session_key IN ({marks})
            """, chunk * 5)

    def pop_touched(self) -> set[str]:
        t, self.touched_sessions = self.touched_sessions, set()
        return t
