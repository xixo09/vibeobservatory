"""Herdr v3 session metadata. Socket polling is intentionally absent (disk reads only)."""
from __future__ import annotations

import sqlite3

from . import orchestrators as H
from .config import CONFIG

_CACHE: dict[tuple, tuple[tuple, tuple[list[dict], list[dict]]]] = {}


def read(cfg) -> tuple[list[dict], list[dict]]:
    path = H.data_path(cfg, "herdr") / "session.json"
    sig = H.stamp(path)
    if sig is None:
        return [], []
    key = (str(path), cfg.generation)
    if key in _CACHE and _CACHE[key][0] == sig:
        return _CACHE[key][1]
    doc = H.read_json(path)
    if doc.get("version") != 3:
        raise ValueError("unsupported Herdr session version")
    contexts, links = [], []
    for w in doc.get("workspaces", []):
        w = H.obj(w)
        wid = H.native_id(w.get("id"))
        if not wid:
            continue
        tree = H.obj(w.get("worktree_space"))
        for index, tab in enumerate(w.get("tabs") or []):
            tab = H.obj(tab)
            panes = tab.get("panes")
            for number, p in panes.items() if isinstance(panes, dict) else []:
                p = H.obj(p)
                session = H.obj(p.get("agent_session"))
                agent = session.get("agent") or p.get("managed_agent_kind") or p.get("agent_name")
                tid = H.native_id(tab.get("id")) or str(index)
                sid = H.native_id(session.get("value")) if session.get("kind") == "id" else None
                cid = f"{wid}:{tid}:{number}:{sid or 'unlinked'}"
                c = H.context(cid, workspace=tree.get("repo_root"),
                              worktree=tree.get("checkout_path"), cwd=p.get("cwd"), pane=str(number),
                              agent=agent, label=w.get("custom_name") or tree.get("label"),
                              state_at=H.timestamp(sig[0] / 1e9))
                c["native_hint"] = session.get("kind") == "id"
                contexts.append(c)
                if session.get("kind") == "id":
                    # Preserve the existence of an explicit id even if it is unsupported/unimported.
                    if entry := H.link(agent, session.get("value"), cid, "session_json"):
                        links.append(entry)
    result = (contexts, links)
    _CACHE[key] = (sig, result)
    return result


def refresh(con: sqlite3.Connection) -> dict:
    if not H.enabled(CONFIG, "herdr"):
        return {"status": "disabled"}
    contexts, links = read(CONFIG)
    return H.persist(con, "herdr", contexts, links)
