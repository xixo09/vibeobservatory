"""Local harness discovery and metadata-only attribution. No RPC, hooks or agent processes."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import paths
from .sqlite_reader import SqliteSource

NAMES = ("t3", "orca", "herdr")
LABELS = {"t3": "T3 Code", "orca": "Orca", "herdr": "Herdr"}
MARKERS = {
    "t3": ("settings.json", "statev2.sqlite"),
    "orca": ("agent-session-domain.db", "agent-hooks/agent-identities.db", "agent-hooks/last-status.db"),
    "herdr": ("session.json",),
}
_DB_CACHE: dict[tuple, tuple[tuple, list[dict]]] = {}


def data_path(cfg, name: str) -> Path:
    configured = getattr(cfg, f"{name}_dir", None)
    if configured is not None:
        return paths.io_path(str(configured))
    home = Path.home()
    if name == "orca" and os.environ.get("ORCA_USER_DATA_PATH"):
        return paths.io_path(os.path.expandvars(os.environ["ORCA_USER_DATA_PATH"])).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    elif sys.platform == "darwin" and name == "orca":
        base = home / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return base / name


def detected(cfg, name: str) -> bool:
    """True when the harness folder holds at least one of its marker files."""
    root = data_path(cfg, name)
    return any((root / marker).is_file() for marker in MARKERS.get(name, ()))


def enabled(cfg, name: str) -> bool:
    # The legacy switch still limits T3 discovery. An explicit t3_dir also works without discovery.t3.
    if cfg.orchestrators_mode == "manual":
        return name in cfg.orchestrators_enabled
    return detected(cfg, name)


def view(cfg) -> dict:
    return {"mode": cfg.orchestrators_mode, "enabled": list(cfg.orchestrators_enabled),
            "available": [{"id": name, "label": LABELS[name], "path": str(data_path(cfg, name)),
                           "detected": detected(cfg, name), "enabled": enabled(cfg, name)} for name in NAMES]}


def stamp(path: Path) -> tuple | None:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def read_db(cfg, path: Path, sql: str) -> list[dict]:
    """Only selected metadata reaches the cache. Always snapshot: no source WAL/SHM writes, even on close races.

    The private copy (which can contain fields we do not need) is removed immediately after the SELECT.
    The in-memory cache is invalidated by both the database and WAL signatures.
    """
    sig = (stamp(path), stamp(path.with_name(path.name + "-wal")))
    if sig[0] is None:
        return []
    key = (str(path), sql, str(cfg.data_dir))
    if key in _DB_CACHE and _DB_CACHE[key][0] == sig:
        return _DB_CACHE[key][1]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="harness-read-", dir=cfg.data_dir) as tmp:
        source = SqliteSource(path, Path(tmp), mode="snapshot")
        con = source.connect(timeout=1)
        if con is None:
            raise OSError("harness snapshot unavailable")
        try:
            result = [dict(r) for r in con.execute(sql)]
        finally:
            con.close()
    _DB_CACHE[key] = (sig, result)
    return result


def read_json(path: Path) -> dict:
    """Read only Herdr's session file. Keep no complete document in a module-level cache."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def text(value) -> str | None:
    from . import classify as C
    return C.redact_text(value)[:600] if isinstance(value, str) and value else None


def obj(value) -> dict:
    return value if isinstance(value, dict) else {}


def timestamp(value) -> str | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc).isoformat(timespec="milliseconds")
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo:
                return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")
        except ValueError:
            pass
    return None


def native_id(value) -> str | None:
    # Native ids and pane ids are opaque metadata, never arbitrary terminal text.
    if isinstance(value, str) and 0 < len(value) <= 200 and not any(ord(c) < 32 for c in value):
        return text(value)
    return None


def context(context_id, **kwargs) -> dict:
    from . import classify as C
    root = kwargs.get("worktree") or kwargs.get("cwd") or kwargs.get("workspace")
    if C.is_excluded(*kwargs.values()):
        kwargs = {**kwargs, "workspace": None, "worktree": None, "cwd": None, "label": "<excluded>"}
    elif root and (client := C.client_name(root)) and C.labels_clients(root):
        kwargs = {**kwargs, "label": C.client_label(client, root)}
    return {"context_id": text(context_id), **{k: text(v) for k, v in kwargs.items()}}


def link(provider, sid, context_id, source, relation="associated") -> dict | None:
    sid = native_id(sid)
    if provider not in ("claude", "codex") or not sid:
        return None
    return {"provider": provider, "native_id": sid, "context_id": text(context_id), "source": source,
            "relation": relation if relation in ("created", "resumed") else "associated", "evidence": "observed", "local": 1}


def persist(con, name: str, contexts: list[dict], links: list[dict]) -> dict:
    """Keep observed history, and keep an inferred link until something contradicts it.

    A cwd match needs a provider, a timestamp within 120s and exactly one candidate on BOTH sides. The
    timestamp moves with later state changes, so a guess made once is kept while it stays unambiguous
    (re-checked around the linked session's own start); it is dropped when another session matches,
    when the context gets an explicit id or when the session is observed in another context.
    An explicit id that is not imported yet must never fall back to a different session with the same cwd.
    """
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    con.execute("UPDATE orchestrator_contexts SET active=0, state=NULL WHERE orchestrator=? AND active=1", (name,))
    cols = ("context_id", "workspace", "worktree", "cwd", "pane", "agent", "state", "state_at", "label")
    for c in contexts:
        if not c.get("context_id"):
            continue
        con.execute("INSERT INTO orchestrator_contexts (orchestrator," + ",".join(cols) + ",active)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,1) ON CONFLICT(orchestrator,context_id) DO UPDATE SET "
                    + ",".join(f"{k}=excluded.{k}" for k in cols[1:]) + ",active=1", (name, *(c.get(k) for k in cols)))
    explicit = {x["context_id"] for x in links}
    explicit.update(c["context_id"] for c in contexts if c.get("native_hint") and c.get("context_id"))
    observed_sessions = {(x["provider"], x["native_id"]) for x in links}
    observed_sessions.update(tuple(r) for r in con.execute(
        "SELECT provider,native_id FROM session_orchestrator_links WHERE orchestrator=? AND evidence='observed'", (name,)))
    kept_contexts: set[str] = set()
    kept_sessions: set[tuple] = set()
    for provider, sid, cid in con.execute("SELECT provider,native_id,context_id FROM session_orchestrator_links"
                                          " WHERE orchestrator=? AND evidence='inferred'", (name,)).fetchall():
        rivals = con.execute(
            "SELECT COUNT(DISTINCT o.native_id) FROM sessions s JOIN sessions o ON o.provider=s.provider"
            " AND o.agent_kind='main' AND o.cwd=s.cwd AND o.native_id IS NOT NULL"
            " AND ABS((julianday(o.started_at)-julianday(s.started_at))*86400)<=240"
            " WHERE s.provider=? AND s.native_id=? AND s.agent_kind='main'", (provider, sid)).fetchone()[0]
        if cid in explicit or (provider, sid) in observed_sessions or rivals != 1:
            con.execute("DELETE FROM session_orchestrator_links WHERE orchestrator=? AND evidence='inferred'"
                        " AND provider=? AND native_id=? AND context_id=?", (name, provider, sid, cid))
        else:
            kept_contexts.add(cid)
            kept_sessions.add((provider, sid))
    guesses: list[dict] = []
    for c in contexts:
        if (c.get("context_id") in explicit or c.get("context_id") in kept_contexts or c.get("native_hint")
                or c.get("agent") not in ("claude", "codex") or not c.get("state_at")):
            continue
        cwd = c.get("cwd") or c.get("worktree")
        if not cwd:
            continue
        candidates = con.execute(
            "SELECT native_id FROM sessions WHERE provider=? AND agent_kind='main' AND cwd=?"
            " AND ABS((julianday(started_at)-julianday(?))*86400)<=120 AND native_id IS NOT NULL",
            (c["agent"], cwd, c["state_at"])).fetchall()
        ids = {r[0] for r in candidates}
        if len(ids) == 1:
            sid = ids.pop()
            if (c["agent"], sid) in observed_sessions or (c["agent"], sid) in kept_sessions:
                continue
            item = link(c["agent"], sid, c["context_id"], "cwd_time")
            if item:
                guesses.append({**item, "evidence": "inferred", "local": 0})
    for item in guesses:
        if sum(x["provider"] == item["provider"] and x["native_id"] == item["native_id"] for x in guesses) == 1:
            links = [*links, item]
    for item in links:
        cols = ("provider", "native_id", "context_id", "relation", "evidence", "source", "local")
        con.execute("INSERT INTO session_orchestrator_links (orchestrator," + ",".join(cols) + ",observed_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(orchestrator,provider,native_id,context_id,source)"
                    " DO UPDATE SET relation=excluded.relation, evidence=excluded.evidence, local=excluded.local",
                    (name, *(item[k] for k in cols), now))
    con.commit()
    return {"contexts": len(contexts), "links": len(links)}


def session_links(con, provider: str, sid: str) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT l.orchestrator,l.context_id,l.relation,l.evidence,l.source,l.observed_at,l.local,"
        " c.workspace,c.worktree,c.cwd,c.pane,c.agent,c.state,c.state_at,c.label,c.active"
        " FROM session_orchestrator_links l LEFT JOIN orchestrator_contexts c"
        " ON c.orchestrator=l.orchestrator AND c.context_id=l.context_id"
        " WHERE l.provider=? AND l.native_id=? ORDER BY l.evidence DESC,l.local DESC,l.orchestrator,l.context_id",
        (provider, sid))]
