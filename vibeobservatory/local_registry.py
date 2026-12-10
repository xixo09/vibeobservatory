"""Claude sessions with per-machine markers, independent of synced project transcripts.

Transcripts under projects/ may travel between machines through a file sync tool; this registry does not, so a session
seen here was launched on this machine (observed). History is read incrementally; only session ids survive parsing.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import time

from .config import CONFIG
from .tail import json_object, new_lines

HOST = socket.gethostname()


def _record(con, sid, profile, source, now, host=HOST, entrypoint=None) -> int:
    if not isinstance(sid, str) or not sid.strip():
        return 0
    con.execute(
        "INSERT INTO local_sessions (native_id, profile, host, entrypoint, source, evidence, first_seen, last_seen)"
        " VALUES (?,?,?,?,?,'observed',?,?) ON CONFLICT(native_id) DO UPDATE SET last_seen=excluded.last_seen,"
        " entrypoint=COALESCE(excluded.entrypoint,local_sessions.entrypoint)",
        (sid, profile, host, entrypoint, source, now, now))
    return 1


def refresh(con: sqlite3.Connection) -> int:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    seen = 0
    for profile, base in CONFIG.claude_profiles.items():
        for marker in ("session-env", "file-history"):
            try:
                with os.scandir(base / marker) as entries:
                    for entry in entries:
                        if entry.is_dir(follow_symlinks=False):
                            seen += _record(con, entry.name, profile, marker, now)
            except OSError:
                pass
        for _, raw in new_lines(con, str(base / "history.jsonl")):
            data = json_object(raw)
            if data:
                seen += _record(con, data.get("sessionId"), profile, "history.jsonl", now)
        folder = base / "sessions"
        try:
            names = [n for n in os.listdir(folder) if n.endswith(".json")]
        except OSError:
            continue
        for name in names:
            try:
                data = json.loads((folder / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            host = str(data.get("pidDomain") or "").split(":")[-1] or HOST
            seen += _record(con, data.get("sessionId"), profile, "sessions", now, host, data.get("entrypoint"))
    return seen
