"""Orca integrated chats and terminal agents, from a closed list of local metadata stores."""
from __future__ import annotations

import sqlite3
import time

from . import orchestrators as H

RECORDS_SQL = """SELECT session_id,
    json_extract(record_json,'$.provider') AS provider,
    json_extract(record_json,'$.location.workspaceId') AS workspace_id,
    json_extract(h.value,'$.handle.sessionId') AS claude_id,
    json_extract(h.value,'$.handle.threadId') AS codex_id,
    COALESCE(json_extract(h.value,'$.kind'),json_extract(h.value,'$.relation'),json_extract(h.value,'$.reason')) AS relation,
    json_extract(record_json,'$.createdAt') AS created_at,
    json_extract(record_json,'$.updatedAt') AS updated_at,
    json_extract(record_json,'$.conversationName') AS name
    FROM agent_session_records LEFT JOIN json_each(
        CASE WHEN json_valid(record_json) AND json_type(record_json,'$.providerHandleChain')='array'
             THEN json_extract(record_json,'$.providerHandleChain') ELSE '[]' END) h
    WHERE json_valid(record_json)"""
PROVIDER_LINKS_SQL = """SELECT execution_host,wsl_distro,agent,provider_session_id,orca_session_id FROM provider_links"""
IDENTITIES_SQL = "SELECT orca_session_id,agent,created_at FROM identities"
HOMES_SQL = """SELECT DISTINCT json_extract(record_json,'$.provider') AS provider,
    json_extract(record_json,'$.accountHome.variable') AS variable,
    json_extract(record_json,'$.accountHome.path') AS home FROM agent_session_records WHERE json_valid(record_json)"""
STATUS_SQL = """SELECT
    json_extract(value,'$.paneKey') AS pane,
    json_extract(value,'$.worktreeId') AS worktree,
    json_extract(value,'$.agentPresence.agent') AS agent,
    json_extract(value,'$.providerSession.id') AS native_id,
    json_extract(value,'$.providerSession.cwd') AS cwd,
    json_extract(value,'$.connectionId') IS NULL AS is_local,
    json_extract(value,'$.source') AS source,
    COALESCE(json_extract(value,'$.state'),json_extract(value,'$.payload.state')) AS state,
    json_extract(value,'$.status') AS status,
    COALESCE(json_extract(value,'$.stateStartedAt'),json_extract(value,'$.receivedAt'),json_extract(value,'$.updatedAt')) AS updated_at
    FROM rows WHERE substr(CAST(key AS BLOB),1,6)=x'656e74727900' AND json_valid(value)"""


def read(cfg) -> tuple[list[dict], list[dict], list[str]]:
    root = H.data_path(cfg, "orca")
    contexts, links, degraded = [], [], []

    def rows(path, sql):
        try:
            return H.read_db(cfg, path, sql)
        except (OSError, sqlite3.Error):
            degraded.append(path.name)
            return []

    for r in rows(root / "agent-session-domain.db", RECORDS_SQL):
        cid = H.native_id(r["session_id"])
        if not cid:
            continue
        workspace = r["workspace_id"] if isinstance(r["workspace_id"], str) else ""
        worktree = workspace.split("::", 1)[1] if "::" in workspace else None
        if not any(c["context_id"] == cid for c in contexts):
            contexts.append(H.context(cid, workspace=workspace, worktree=worktree, agent=r["provider"],
                                      state_at=H.timestamp(r["updated_at"] or r["created_at"])))
        sid = r["claude_id"] if r["provider"] == "claude" else r["codex_id"]
        if entry := H.link(r["provider"], sid, cid, "agent_session_records", r["relation"]):
            # Orca's chat title, used only for sessions that have none of their own.
            if isinstance(r["name"], str) and (name := (H.text(r["name"].strip()) or "")[:200]):
                entry["title"], entry["title_path"] = name, worktree or workspace
            links.append(entry)
    identities = {r["orca_session_id"]: r for r in rows(root / "agent-hooks" / "agent-identities.db", IDENTITIES_SQL)}
    known = {c["context_id"] for c in contexts}
    for r in rows(root / "agent-hooks" / "agent-identities.db", PROVIDER_LINKS_SQL):
        cid = H.native_id(r["orca_session_id"])
        if not cid:
            continue
        identity = identities.get(cid, {})
        if cid not in known:
            contexts.append(H.context(cid, agent=r["agent"], state_at=H.timestamp(identity.get("created_at"))))
            known.add(cid)
        if entry := H.link(r["agent"], r["provider_session_id"], cid, "provider_links"):
            # Remote execution hosts still establish attribution, never proof of local execution.
            entry["local"] = int(r["execution_host"] in (None, "", "local"))
            links.append(entry)
    for r in rows(root / "agent-hooks" / "last-status.db", STATUS_SQL):
        pane = H.native_id(r["pane"])
        if not pane:
            continue
        cid = f"pane:{pane}:{H.native_id(r['native_id']) or 'unlinked'}"
        agent = r["agent"] or r["source"]
        state = r["state"] or r["status"]
        state = state if state in ("working", "blocked", "waiting", "done", "idle") else None
        tree = r["worktree"] if isinstance(r["worktree"], str) else ""
        worktree = tree.split("::", 1)[1] if "::" in tree else None
        contexts.append(H.context(cid, workspace=tree, worktree=worktree, cwd=r["cwd"], pane=pane, agent=agent, state=state,
                                  state_at=H.timestamp(r["updated_at"])))
        # agentPresence.session can be an Orca identity, not a provider id. Only providerSession.id is native.
        if entry := H.link(agent, r["native_id"], cid, "last_status"):
            entry["local"] = int(r["is_local"])
            links.append(entry)
    return contexts, links, sorted(set(degraded))


def homes(cfg) -> list[dict]:
    """Only explicit accountHome paths; no environment or provider arguments are inspected."""
    if not H.enabled(cfg, "orca"):
        return []
    try:
        return [r for r in H.read_db(cfg, H.data_path(cfg, "orca") / "agent-session-domain.db", HOMES_SQL)
                if r["provider"] in ("claude", "codex") and isinstance(r["home"], str) and r["home"]
                and r["variable"] == {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}[r["provider"]]]
    except (OSError, sqlite3.Error):
        return []


def refresh(con: sqlite3.Connection) -> dict:
    from . import classify as C  # imported here: classify needs config, and config imports this module
    from .config import CONFIG
    if not H.enabled(CONFIG, "orca"):
        return {"status": "disabled"}
    contexts, links, degraded = read(CONFIG)
    result = H.persist(con, "orca", contexts, links)
    titled = []
    for x in links:
        if not x.get("title"):
            continue
        # Same rule as the providers' own titles: none for excluded paths or clients shown only by label.
        for key, cwd, scope in con.execute("SELECT session_key, cwd, scope FROM sessions WHERE provider=? AND native_id=?"
                                           " AND agent_kind='main' AND COALESCE(title,'')=''", (x["provider"], x["native_id"])):
            if (cwd == "<excluded>" or C.is_excluded(cwd, x.get("title_path"), x["title"])
                    or (scope == "client" and C.labels_clients(cwd))):
                continue
            titled.append((C.truncate(C.redact_text(x["title"]), 160), key))
    if titled:
        con.executemany("UPDATE sessions SET title=? WHERE session_key=?", titled)
        con.commit()
    return {**result, "degraded": degraded}


def refresh_entrypoints(con: sqlite3.Connection) -> None:
    """Transcript evidence also works when Orca is no longer installed. Never claims the machine is local."""
    from .config import CONFIG
    if CONFIG.orchestrators_mode == "manual" and "orca" not in CONFIG.orchestrators_enabled:
        return
    for r in con.execute("SELECT DISTINCT provider,native_id FROM sessions"
                         " WHERE entrypoint IN ('orca','orca_desktop') AND native_id IS NOT NULL AND agent_kind='main'"):
        item = H.link(r[0], r[1], "entrypoint", "transcript_entrypoint")
        if item:
            con.execute("INSERT OR IGNORE INTO session_orchestrator_links"
                        " (orchestrator,provider,native_id,context_id,relation,evidence,source,observed_at,local)"
                        " VALUES ('orca',?,?,'entrypoint','associated','observed','transcript_entrypoint',?,0)",
                        (r[0], r[1], H.timestamp(time.time())))
    con.commit()
