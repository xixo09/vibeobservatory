"""Claude sessions running on this machine, from each profile's sessions/*.json (per machine, not synced).

Transcripts under projects/ may travel between machines through a file sync tool; this registry does not, so a session
seen here was launched on this machine (observed). It only lists live processes, hence the polling.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import time

from .config import CONFIG

HOST = socket.gethostname()


def refresh(con: sqlite3.Connection) -> int:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    seen = 0
    for profile, base in CONFIG.claude_profiles.items():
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
            sid = data.get("sessionId")
            if not isinstance(sid, str) or not sid:
                continue
            host = str(data.get("pidDomain") or "").split(":")[-1] or HOST
            con.execute(
                "INSERT INTO local_sessions (native_id, profile, host, entrypoint, first_seen, last_seen)"
                " VALUES (?,?,?,?,?,?) ON CONFLICT(native_id) DO UPDATE SET last_seen = excluded.last_seen",
                (sid, profile, host, data.get("entrypoint"), now, now))
            seen += 1
    return seen
