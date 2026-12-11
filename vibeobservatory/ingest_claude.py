"""Claude Code JSONL ingester (main sessions and subagents, per profile)."""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import classify as C
from . import paths
from .config import CONFIG
from .resources import command_resource_detail
from .store import Store
from .tail import json_object, long_path, new_lines

SOURCE = "claude_jsonl"
FILE_TOOLS_READ = {"Read", "NotebookRead"}
FILE_TOOLS_WRITE = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}
_DESKTOP_SESSION_DIRS = ("claude-code-sessions", "local-agent-mode-sessions")
_DESKTOP_ARCHIVE_CACHE: dict[tuple[str, ...], tuple[tuple, dict[str, tuple[bool, str | None]]]] = {}


def _iso_ms(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    except (OverflowError, OSError, ValueError):
        return None


def desktop_roots() -> list[Path]:
    """Candidate Claude Desktop user-data roots across platforms (read-only; only session metadata folders are scanned)."""
    cands: list[Path] = []
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        roaming = os.environ.get("APPDATA")
        if local:
            claude_data = Path(local) / "Claude-Data"
            if claude_data.is_dir():
                try:
                    cands.extend(sorted(p for p in claude_data.iterdir() if p.is_dir()))
                except OSError:
                    pass
            pkgs = Path(local) / "Packages"
            if pkgs.is_dir():
                try:
                    for pkg in sorted(pkgs.iterdir()):
                        if pkg.is_dir() and pkg.name.startswith("Claude_"):
                            cands.append(pkg / "LocalCache" / "Roaming" / "Claude")
                except OSError:
                    pass
        if roaming:
            cands.append(Path(roaming) / "Claude")
    elif sys.platform == "darwin":
        cands.append(Path.home() / "Library" / "Application Support" / "Claude")
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        cands.append((Path(xdg) if xdg else Path.home() / ".config") / "Claude")
    out: list[Path] = []
    seen: set[str] = set()
    for p in cands:
        key = os.path.normcase(str(p))
        if key not in seen and p.is_dir():
            seen.add(key)
            out.append(p)
    return out


def _iter_desktop_account_dirs(roots: list[Path]) -> list[Path]:
    """Return `<root>/<session_dir>/<org_id>/<account_id>` directories (strictly depth 2; never scans skills or storage)."""
    out: list[Path] = []
    for root in roots:
        for sub in _DESKTOP_SESSION_DIRS:
            base = root / sub
            if not base.is_dir():
                continue
            try:
                orgs = sorted(p for p in base.iterdir() if p.is_dir() and p.name != "skills-plugin")
            except OSError:
                continue
            for org in orgs:
                try:
                    accounts = sorted(p for p in org.iterdir() if p.is_dir())
                except OSError:
                    continue
                out.extend(accounts)
    return out


def _desktop_archive_map() -> dict[str, tuple[bool, str | None]]:
    """Map Claude CLI sessionId -> (is_archived, archived_at_iso) from Claude Desktop metadata."""
    roots = desktop_roots()
    if not roots:
        return {}
    roots_key = tuple(str(r) for r in roots)
    account_dirs = _iter_desktop_account_dirs(roots)
    files: list[tuple[Path, list[Path]]] = []
    sig_parts: list[tuple[str, int, int]] = []
    for acc in account_dirs:
        acc_files: list[Path] = []
        try:
            entries = sorted(acc.iterdir())
        except OSError:
            continue
        for p in entries:
            if not p.is_file():
                continue
            if p.name != "archived-sessions.idx" and (not p.name.endswith(".json") or p.name == "scheduled-tasks.json"):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            acc_files.append(p)
            sig_parts.append((str(p), st.st_mtime_ns, st.st_size))
        if acc_files:
            files.append((acc, acc_files))
    sig = tuple(sig_parts)
    cached = _DESKTOP_ARCHIVE_CACHE.get(roots_key)
    if cached and cached[0] == sig:
        return cached[1]

    ranked: dict[str, tuple[float, bool, str | None]] = {}
    for acc, acc_files in files:
        idx_archived: set[str] = set()
        idx_path = acc / "archived-sessions.idx"
        if idx_path in acc_files:
            try:
                idx_doc = json_object(Path(long_path(str(idx_path))).read_bytes())
            except OSError:
                idx_doc = None
            if idx_doc and isinstance(idx_doc.get("archived"), list):
                idx_archived = {s for s in idx_doc["archived"] if isinstance(s, str)}
        for p in acc_files:
            if p.name == "archived-sessions.idx":
                continue
            try:
                doc = json_object(Path(long_path(str(p))).read_bytes())
            except OSError:
                continue
            if not doc:
                continue
            cli_ids: list[str] = []
            for field in ("cliSessionId", "lastAssistantCliSessionId"):
                val = doc.get(field)
                if isinstance(val, str) and val.strip() and val not in cli_ids:
                    cli_ids.append(val)
            if not cli_ids:
                continue
            desktop_sid = doc.get("sessionId")
            if isinstance(doc.get("isArchived"), bool):
                is_archived = doc["isArchived"]
            else:
                is_archived = isinstance(desktop_sid, str) and desktop_sid in idx_archived
            archived_at = _iso_ms(doc.get("archiveSetAtMs")) if is_archived else None
            rank_raw = doc.get("archiveSetAtMs") or doc.get("lastActivityAt") or doc.get("createdAt") or 0
            rank = float(rank_raw) if isinstance(rank_raw, (int, float)) and not isinstance(rank_raw, bool) else 0.0
            for cid in cli_ids:
                prev = ranked.get(cid)
                if prev is None or rank >= prev[0]:
                    ranked[cid] = (rank, is_archived, archived_at)

    out = {cid: (arch, ts) for cid, (_rank, arch, ts) in ranked.items()}
    _DESKTOP_ARCHIVE_CACHE[roots_key] = (sig, out)
    return out


def refresh_archived(store: Store) -> int:
    """Sync observed Claude Desktop archived state onto existing Claude main sessions."""
    archive_map = _desktop_archive_map()
    if not archive_map:
        return 0
    changed = 0
    for r in store.con.execute(
        "SELECT session_key, native_id FROM sessions WHERE provider = 'claude' AND agent_kind = 'main'"
    ).fetchall():
        state = archive_map.get(r["native_id"])
        if state is not None and store.set_archived(r["session_key"], state[0], state[1], "observed"):
            changed += 1
    return changed


def discover() -> list[tuple[str, str]]:
    """Return (profile, file_path) for every Claude transcript."""
    out = []
    for profile, base in CONFIG.claude_profiles.items():
        root = long_path(str(base / "projects"))
        if not os.path.isdir(root):
            continue
        for dp, _dn, fn in os.walk(root):
            for f in fn:
                if f.endswith(".jsonl"):
                    p = os.path.join(dp, f)
                    out.append((profile, paths.strip_long(p)))
    return out


def _session_identity(path: str) -> tuple[str, str, str | None, str | None]:
    """(session_key, native_id, parent_key, agent_id) from the file location."""
    p = Path(path)
    if p.parent.name == "subagents":
        sid = p.parent.parent.name
        agent_id = p.stem[len("agent-"):] if p.stem.startswith("agent-") else p.stem
        return f"claude:{sid}/{agent_id}", sid, f"claude:{sid}", agent_id
    return f"claude:{p.stem}", p.stem, None, None


def _subagent_meta(path: str) -> dict:
    """Sidecar written by Claude Code next to the subagent transcript: agent-<id>.meta.json."""
    base = path[:-len(".jsonl")]
    for suffix in (".meta.json", ".json"):
        try:
            return json.loads(Path(long_path(base + suffix)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return {}


def _subagent_name(meta: dict) -> str | None:
    """'<agentType>: <description>', the same shape as the parent's Agent tool event target."""
    sub = meta.get("agentType")
    if not sub:
        return None
    desc = C.truncate(C.redact_text(meta.get("description") or ""), 120)
    return f"{sub}: {desc}" if desc else sub


def _obj(value) -> dict:
    """A nested JSON value that should be an object, or {} when it is anything else."""
    return value if isinstance(value, dict) else {}


def _text_len(content) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        n = 0
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    n += len(b.get("text") or "")
                elif b.get("type") == "image":
                    n += 1000
                else:
                    n += len(json.dumps(b.get("content", ""), ensure_ascii=False))
            else:
                n += len(str(b))
        return n
    return len(json.dumps(content, ensure_ascii=False)) if content else 0


def map_tool(name: str, inp: dict, cwd: str | None) -> tuple[str, str, str, str, dict]:
    """(kind, category, target, evidence, detail) for a Claude tool_use block."""
    inp = inp if isinstance(inp, dict) else {}
    if name in FILE_TOOLS_READ or name in FILE_TOOLS_WRITE:
        path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or ""
        kind = "file_read" if name in FILE_TOOLS_READ else "file_write"
        return kind, C.category_for_path(path, cwd), C.display_path(path), "observed", {}
    if name in ("Grep", "Glob", "LS"):
        path = inp.get("path") or cwd or ""
        pattern = inp.get("pattern") or ""
        cat = C.category_for_path(path, cwd)
        return "file_search", cat, C.truncate(f"{C.redact_text(pattern)} @ {C.display_path(path)}"), "observed", {}
    if name in SHELL_TOOLS:
        cmd = str(inp.get("command") or "")
        detail = {"description": C.truncate(C.redact_text(inp.get("description") or ""), 160),
                  **command_resource_detail(cmd, cwd or "")}
        return "shell", "shell", C.truncate(C.redact_text(cmd)), "inferred", detail
    if name == "WebSearch":
        return "web_search", "internet", C.truncate(C.redact_text(inp.get("query") or "")), "observed", {}
    if name == "WebFetch":
        return "web_fetch", "internet", C.truncate(C.redact_text(inp.get("url") or "")), "observed", {}
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        server, tool = (parts[1], parts[2]) if len(parts) == 3 else (parts[-1], "")
        cat = C.mcp_category(server, tool)
        kind = "delegation" if cat == "agent" else "mcp"
        detail = {"server": server, "tool": tool}
        target = f"{server}.{tool}"
        if cat == "agent":
            label = inp.get("title") or inp.get("role") or inp.get("threadId") or ""
            if label:
                target += f" · {C.truncate(C.redact_text(str(label)), 120)}"
        return kind, cat, target, "observed", detail
    if name in ("Agent", "Task"):
        sub = inp.get("subagent_type") or "general-purpose"
        desc = C.truncate(C.redact_text(inp.get("description") or ""), 160)
        detail = {"subagent_type": sub, "model": inp.get("model")}
        if inp.get("run_in_background"):
            detail["background"] = True  # its tool_result comes back at launch, not at the end
        return "subagent", "agent", f"{sub}: {desc}" if desc else sub, "observed", detail
    if name in ("SendMessage", "ListAgents"):
        return "agent_message", "agent", C.truncate(C.redact_text(str(inp.get("to") or name)), 160), "observed", {}
    if name == "Skill":
        return "skill", "instructions", str(inp.get("skill") or ""), "observed", {}
    return "tool", "other", name, "observed", {}


HOOK_RUN_TYPES = {"hook_success", "hook_non_blocking_error", "hook_blocking_error", "hook_error", "hook_cancelled"}
_SCRIPT_RX = re.compile(r"""(?i)([^\s'"]+\.(?:py|ps1|js|mjs|cjs|ts|sh|cmd|bat))(?![\w.])""")


def hook_script(command: str) -> str:
    """Script a hook runs ('C:\\Tools\\hooks\\notify.py'), or its first word."""
    m = _SCRIPT_RX.search(command or "")
    if m:
        return C.display_path(m.group(1))
    return ((command or "?").split() or ["?"])[0].strip("'\"")


def add_hook_run(store: Store, key: str, ts: str, ref: str, a: dict) -> bool:
    """One hook execution: Claude records its command, exit code and duration."""
    at = a.get("type")
    blocking = a.get("blockingError") if isinstance(a.get("blockingError"), dict) else {}
    command = a.get("command") or blocking.get("command") or ""
    if not command or not ts or C.is_excluded(command):
        return False
    status = {"hook_success": "ok", "hook_cancelled": "timeout" if a.get("timedOut") else "cancelled",
              "hook_blocking_error": "blocked"}.get(at, "error")
    code = a.get("exitCode")
    if code is None:
        code = 0 if status == "ok" else 2 if status == "blocked" else -1
    return store.add_event(key, ts, "hook", "config", SOURCE, f"{key}:{ref}:hook", tool=a.get("hookName"),
                           target=hook_script(command), evidence="observed",
                           detail={"event": a.get("hookEvent"), "hook": a.get("hookName"), "status": status,
                                   "exit_code": code, "duration_ms": a.get("durationMs"),
                                   "command": C.truncate(C.redact_text(command), 300)})


def backfill_hooks(store: Store) -> int:
    """Add the hook runs of transcripts ingested before hooks were recorded (idempotent)."""
    n = 0
    for _profile, path in discover():
        key = _session_identity(path)[0]
        row = store.con.execute("SELECT cwd FROM sessions WHERE session_key = ?", (key,)).fetchone()
        if row is None or C.is_excluded(row["cwd"]):
            continue
        try:
            fh = open(long_path(path), "rb")
        except OSError:
            continue
        with fh:
            for line_no, raw in enumerate(fh, 1):
                if b'"hook_' not in raw:
                    continue
                d = json_object(raw)
                if d is None:
                    continue
                a = d.get("attachment") or {}
                if d.get("type") == "attachment" and isinstance(a, dict) and a.get("type") in HOOK_RUN_TYPES:
                    n += add_hook_run(store, key, d.get("timestamp"), d.get("uuid") or f"L{line_no}", a)
        store.con.commit()
    return n


def ingest_file(store: Store, profile: str, path: str) -> int:
    con = store.con
    key, native_id, parent_key, agent_id = _session_identity(path)
    row = con.execute("SELECT cwd, scope, model, agent_type FROM sessions WHERE session_key = ?", (key,)).fetchone()
    if row is not None and parent_key and not row["agent_type"]:
        # The sidecar may appear after the first lines were ingested: retry until it gives a name.
        meta = _subagent_meta(path)
        if _subagent_name(meta):
            store.upsert_session(key, None, agent_type=_subagent_name(meta),
                                 parent_tool_use_id=meta.get("toolUseId"))
    cwd = row["cwd"] if row else None
    model = row["model"] if row else None
    profile_scope = CONFIG.profile_scope.get(profile, "personal")
    scope = row["scope"] if row else None
    count = 0
    first = row is None
    for line_no, raw in new_lines(con, path):
        if first:
            fields = dict(provider="claude", profile=profile, native_id=native_id, source_file=path)
            if parent_key:
                meta = _subagent_meta(path)
                fields.update(agent_kind="subagent", parent_session_key=parent_key,
                              parent_tool_use_id=meta.get("toolUseId"), agent_type=_subagent_name(meta),
                              model=meta.get("model"))
            store.upsert_session(key, **fields)
            first = False
        d = json_object(raw)
        if d is None:  # not JSON, or valid JSON that is not an object: skip the line
            continue
        t = d.get("type")
        ts = d.get("timestamp")
        ref = d.get("uuid") or f"L{line_no}"
        if d.get("cwd") and not cwd:
            cwd = C.norm(d["cwd"])
            scope = C.scope_for_path(cwd, profile_scope)
            cl = C.client_name(cwd)
            store.upsert_session(key, ts, cwd=("<excluded>" if C.is_excluded(cwd) else cwd), scope=scope,
                                 project_label="<excluded>" if C.is_excluded(cwd) else C.project_label(cwd),
                                 client_label=C.client_label(cl, cwd) if cl and not C.is_excluded(cwd) else None)
        if ts and t in ("user", "assistant", "attachment", "system"):
            store.upsert_session(key, ts, entrypoint=d.get("entrypoint"), client_version=d.get("version"))
        excluded_session = C.is_excluded(cwd)

        if t == "session-owner" and d.get("accountUuid"):
            store.upsert_session(key, None, account_label=C.label_hash("account", d["accountUuid"]))
        elif t in ("ai-title", "custom-title"):
            title = d.get("customTitle") or d.get("aiTitle")
            if title and not excluded_session and not (scope == "client" and C.labels_clients(cwd)):
                store.upsert_session(key, None, title=C.truncate(C.redact_text(title), 160))
        elif t == "assistant":
            msg = _obj(d.get("message"))
            m = msg.get("model")
            if m and m != "<synthetic>":
                model = m
                store.upsert_session(key, ts, model=m)
            usage = msg.get("usage")
            if isinstance(usage, dict) and ts:
                rid = msg.get("id") or d.get("requestId") or ref
                inp = int(usage.get("input_tokens") or 0)
                cr = int(usage.get("cache_read_input_tokens") or 0)
                cw = int(usage.get("cache_creation_input_tokens") or 0)
                out = int(usage.get("output_tokens") or 0)
                store.add_usage(key, rid, ts, model, inp, cr, cw, out, 0, inp + cr + cw)
            if excluded_session:
                continue
            for b in msg.get("content") or []:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                name = b.get("name") or ""
                inp = b.get("input") or {}
                if C.is_excluded(json.dumps(inp, ensure_ascii=False)):
                    continue
                kind, cat, target, ev, detail = map_tool(name, inp, cwd)
                tid = b.get("id") or f"{ref}:{name}"
                if store.add_event(key, ts, kind, cat, SOURCE, f"{key}:{tid}", tool=name, target=target, evidence=ev,
                                   tool_use_id=tid, detail=detail or None):
                    count += 1
        elif t == "user":
            msg = _obj(d.get("message"))
            content = msg.get("content")
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id"):
                        store.set_tool_result(key, b["tool_use_id"], _text_len(b.get("content")), bool(b.get("is_error")), ts)
                        text = b.get("content") if isinstance(b.get("content"), str) else json.dumps(b.get("content"))
                        if "http" in text:  # a WebSearch result lists its links: keep their domains
                            store.set_sources(key, b["tool_use_id"], text)
            elif d.get("isCompactSummary"):
                store.add_event(key, ts, "compaction_summary", "instructions", SOURCE, f"{key}:{ref}",
                                est_tokens=_text_len(content) // 4, evidence="observed",
                                detail={"chars": _text_len(content)})
            elif not d.get("isMeta") and not d.get("isSidechain") and content and not excluded_session:
                n = _text_len(content)
                if store.add_event(key, ts, "prompt", "user", SOURCE, f"{key}:{ref}", est_tokens=n // 4,
                                   detail={"chars": n, "origin": (d.get("origin") or {}).get("kind") if isinstance(d.get("origin"), dict) else d.get("promptSource")}):
                    count += 1
            elif d.get("isSidechain") and parent_key and line_no == 1:
                n = _text_len(content)
                store.add_event(key, ts, "prompt", "agent", SOURCE, f"{key}:{ref}", est_tokens=n // 4,
                                detail={"chars": n, "subagent_prompt": True})
        elif t == "attachment" and not excluded_session:
            a = _obj(d.get("attachment"))
            at = a.get("type")
            if at == "instructions":
                reason = a.get("reason") or "initial"
                for i, f in enumerate(a.get("files") or []):
                    if not isinstance(f, dict):
                        continue
                    p = f.get("path") or ""
                    if C.is_excluded(p):
                        continue
                    n = len(f.get("content") or "")
                    cat = "state" if paths.basename(p).upper() in C.state_names() else "instructions"
                    if store.add_event(key, ts, "instructions", cat, SOURCE, f"{key}:{ref}:{i}", tool="InstructionsLoaded",
                                       target=C.display_path(p), est_tokens=n // 4,
                                       detail={"memory_type": f.get("type"), "load_reason": reason, "chars": n}):
                        count += 1
            elif at == "nested_memory":
                p = a.get("path") or ""
                if not C.is_excluded(p):
                    n = len(a.get("content") or "")
                    if store.add_event(key, ts, "instructions", "instructions", SOURCE, f"{key}:{ref}", tool="InstructionsLoaded",
                                       target=C.display_path(p), est_tokens=n // 4,
                                       detail={"memory_type": "Project", "load_reason": "nested_traversal", "chars": n}):
                        count += 1
            elif at in HOOK_RUN_TYPES:
                if add_hook_run(store, key, ts, ref, a):
                    count += 1
            elif at in ("hook_additional_context", "hook_system_message"):
                n = _text_len(a.get("content"))
                if n:
                    store.add_event(key, ts, "hook_context", "instructions", SOURCE, f"{key}:{ref}",
                                    tool=a.get("hookName"), target=a.get("hookEvent") or a.get("hookName"),
                                    est_tokens=n // 4, detail={"chars": n, "hook": a.get("hookName")})
            elif at == "file":
                p = a.get("filename") or a.get("displayPath") or ""
                if not C.is_excluded(p):
                    n = _text_len(a.get("content"))
                    store.add_event(key, ts, "file_read", C.category_for_path(p, cwd), SOURCE, f"{key}:{ref}",
                                    tool="@mention", target=C.display_path(p), est_tokens=n // 4 if n else None,
                                    detail={"chars": n})
            elif at == "invoked_skills":
                for i, s in enumerate(a.get("skills") or []):
                    name = s.get("name") if isinstance(s, dict) else str(s)
                    store.add_event(key, ts, "skill", "instructions", SOURCE, f"{key}:{ref}:{i}", tool="Skill",
                                    target=str(name))
        elif t == "system" and d.get("subtype") == "compact_boundary":
            md = _obj(d.get("compactMetadata"))
            if store.add_event(key, ts, "compaction", "instructions", SOURCE, f"{key}:{ref}", tool="compact",
                               target=md.get("trigger"),
                               detail={"trigger": md.get("trigger"), "pre_tokens": md.get("preTokens"),
                                       "post_tokens": md.get("postTokens"), "duration_ms": md.get("durationMs")}):
                count += 1
    # Claude Desktop's archive flag is read by refresh_archived (end of import, then every few seconds), not per file.
    return count
