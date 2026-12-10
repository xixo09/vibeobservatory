"""Gemini / Antigravity transcript ingester (T3 Antigravity ACP, Antigravity IDE and Antigravity CLI)."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import classify as C
from .config import CONFIG
from .orchestrators import enabled
from .resources import command_resource_detail
from .sqlite_reader import SqliteSource
from .store import Store
from .tail import json_object, new_lines

SOURCE = "gemini_jsonl"
FILE_TOOLS_READ = {"read_file", "view_file", "view_file_outline", "view_code_item"}
FILE_TOOLS_WRITE = {"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"}
SEARCH_TOOLS = {"grep_search", "find_by_name", "list_dir", "glob", "ls"}
SHELL_TOOLS = {"run_command"}
WEB_FETCH_TOOLS = {"read_url_content", "open_browser_url", "browser_subagent"}
MCP_TOOLS = {"call_mcp_tool", "list_resources", "read_resource"}

_USER_REQ_RX = re.compile(r"<user_request>\s*(.*?)\s*</user_request>", re.DOTALL)
_NONZERO_EXIT_RX = re.compile(r"(?m)^Command exited with code (?!0\b)\d+\.?$")
_URI_DRIVE_RX = re.compile(r"^/[A-Za-z]:(?:/|$)")
_ISO_NO_MS_RX = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})Z$")

# Cache of read-only conversation_summaries.db snapshots keyed by db path -> (stamp, {conv_id: meta}).
_SUMMARY_CACHE: dict[str, tuple[tuple[float, float], dict[str, dict]]] = {}


def _antigravity_roots() -> list[tuple[str, Path]]:
    """(entrypoint, app_data_dir) in priority order: T3 Antigravity ACP first, then standalone & CLI."""
    roots: list[tuple[str, Path]] = []
    t3_root = CONFIG.t3_antigravity_root
    if enabled(CONFIG, "t3") and t3_root.is_dir():
        try:
            for child in sorted(t3_root.iterdir()):
                acp = child / "antigravity-acp"
                if acp.is_dir():
                    roots.append(("t3-code", acp))
        except OSError:
            pass
    for entrypoint, base in CONFIG.antigravity_homes.items():
        if Path(base).is_dir():
            roots.append((entrypoint, Path(base)))
    return roots


def discover() -> list[tuple[str, str]]:
    """Return (entrypoint, transcript_path) for every Antigravity conversation transcript."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entrypoint, home in _antigravity_roots():
        brain = home / "brain"
        if not brain.is_dir():
            continue
        try:
            entries = sorted(brain.iterdir())
        except OSError:
            continue
        for conv_dir in entries:
            conv_id = conv_dir.name
            if conv_id in seen or not conv_dir.is_dir():
                continue
            tr = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            if tr.is_file():
                seen.add(conv_id)
                out.append((entrypoint, str(tr)))
    return out


def _uri_to_path(uri: str) -> str:
    if not uri:
        return ""
    if uri.lower().startswith("file://"):
        # Decoded by hand, not with url2pathname: the agent's OS decides the path flavour, not ours
        # (file:///C:/x is a Windows path even when Observatory runs on Linux or in Docker).
        parsed = urlsplit(uri)
        path = unquote(parsed.path)
        if _URI_DRIVE_RX.match(path):
            path = path[1:]
        elif parsed.netloc and parsed.netloc.lower() != "localhost":
            path = f"//{parsed.netloc}{path}"  # UNC share
        return C.norm(path)
    return C.norm(uri)


_SUMMARY_SOURCES: dict[str, SqliteSource] = {}


def _summary_source(db_path: Path) -> SqliteSource:
    """Same safe reader as T3: direct mode=ro locally, snapshot across OS boundaries."""
    key = f"{db_path}|{CONFIG.sqlite_read_mode}|{CONFIG.data_dir}"
    if key not in _SUMMARY_SOURCES:
        _SUMMARY_SOURCES[key] = SqliteSource(db_path, CONFIG.data_dir / "snapshots", CONFIG.sqlite_read_mode,
                                             validate_sql="SELECT count(*) FROM conversation_summaries")
    return _SUMMARY_SOURCES[key]


def _summary_meta(home: Path, conv_id: str) -> dict:
    """Read-only lookup in conversation_summaries.db for title, workspace cwd and parent conversation."""
    db_path = home / "conversation_summaries.db"
    if not db_path.is_file():
        return {}
    key = str(db_path)
    try:
        db_mtime = db_path.stat().st_mtime
        wal = db_path.with_name(db_path.name + "-wal")
        wal_mtime = wal.stat().st_mtime if wal.is_file() else 0.0
        stamp = (db_mtime, wal_mtime)
    except OSError:
        return {}
    cached = _SUMMARY_CACHE.get(key)
    if cached and cached[0] == stamp:
        return cached[1].get(conv_id, {})

    rows_map: dict[str, dict] = {}
    con = None
    try:
        con = _summary_source(db_path).connect(timeout=1.0)
        if con is None:
            return cached[1].get(conv_id, {}) if cached else {}
        for r in con.execute(
            "SELECT conversation_id, title, workspace_uris, parent_conversation_id, agent_name"
            " FROM conversation_summaries"
        ):
            cwd = ""
            raw_uris = r["workspace_uris"] or ""
            if raw_uris:
                try:
                    uris = json.loads(raw_uris)
                    if isinstance(uris, list) and uris:
                        cwd = _uri_to_path(str(uris[0]))
                except ValueError:
                    cwd = _uri_to_path(raw_uris)
            rows_map[r["conversation_id"]] = {
                "title": (r["title"] or "").strip(),
                "cwd": cwd,
                "parent_id": (r["parent_conversation_id"] or "").strip(),
                "agent_name": (r["agent_name"] or "").strip(),
            }
    except (sqlite3.Error, OSError):
        return cached[1].get(conv_id, {}) if cached else {}
    finally:
        if con is not None:
            con.close()
    _SUMMARY_CACHE[key] = (stamp, rows_map)
    return rows_map.get(conv_id, {})


def _iso_ts(ts: str | None) -> str | None:
    if not ts:
        return None
    m = _ISO_NO_MS_RX.match(ts)
    return f"{m.group(1)}.000Z" if m else ts


def _decode_args(raw_args) -> dict:
    """Antigravity encodes tool_call arg values as JSON strings ('\"C:\\\\foo\"', '{}')."""
    if not isinstance(raw_args, dict):
        return {}
    out: dict = {}
    for k, v in raw_args.items():
        if isinstance(v, str):
            try:
                out[k] = json.loads(v)
            except ValueError:
                out[k] = v
        else:
            out[k] = v
    return out


def _prompt_chars(content: str) -> int:
    if not content:
        return 0
    m = _USER_REQ_RX.search(content)
    return len(m.group(1)) if m else len(content)


def map_tool(name: str, args: dict, cwd: str | None) -> tuple[str, str, str, str, dict]:
    """(kind, category, target, evidence, detail) for an Antigravity tool call."""
    if name in FILE_TOOLS_READ or name in FILE_TOOLS_WRITE:
        path = str(args.get("Path") or args.get("TargetFile") or args.get("AbsolutePath")
                   or args.get("FilePath") or args.get("path") or "")
        kind = "file_read" if name in FILE_TOOLS_READ else "file_write"
        return kind, C.category_for_path(path, cwd), C.display_path(path), "observed", {}
    if name in SEARCH_TOOLS:
        path = str(args.get("SearchPath") or args.get("SearchDirectory") or args.get("DirectoryPath")
                   or args.get("Path") or cwd or "")
        pattern = str(args.get("Query") or args.get("Pattern") or args.get("pattern") or "")
        cat = C.category_for_path(path, cwd)
        target = f"{C.redact_text(pattern)} @ {C.display_path(path)}" if pattern else C.display_path(path)
        return "file_search", cat, C.truncate(target), "observed", {}
    if name in SHELL_TOOLS:
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        detail = {"description": C.truncate(C.redact_text(str(args.get("toolSummary") or "")), 160),
                  **command_resource_detail(cmd, cwd or "")}
        return "shell", "shell", C.truncate(C.redact_text(cmd)), "inferred", detail
    if name == "search_web":
        q = str(args.get("query") or "")
        return "web_search", "internet", C.truncate(C.redact_text(q)), "observed", {}
    if name in WEB_FETCH_TOOLS:
        url = str(args.get("Url") or args.get("url") or args.get("TaskName") or "")
        return "web_fetch", "internet", C.truncate(C.redact_text(url)), "observed", {}
    if name in MCP_TOOLS:
        server = str(args.get("ServerName") or "")
        tool = str(args.get("ToolName") or name)
        cat = C.mcp_category(server, tool)
        kind = "delegation" if cat == "agent" else "mcp"
        detail = {"server": server, "tool": tool}
        target = f"{server}.{tool}" if server else tool
        if cat == "agent":
            mcp_args = args.get("Arguments")
            if isinstance(mcp_args, dict):
                label = mcp_args.get("title") or mcp_args.get("role") or mcp_args.get("threadId") or mcp_args.get("task") or ""
                if label:
                    target += f" · {C.truncate(C.redact_text(str(label)), 120)}"
        return kind, cat, target, "observed", detail
    if name == "invoke_subagent":
        sub = str(args.get("TypeName") or "subagent")
        role = C.truncate(C.redact_text(str(args.get("Role") or "")), 160)
        return "subagent", "agent", f"{sub}: {role}" if role else sub, "observed", {
            "subagent_type": sub, "model": args.get("Model")}
    if name == "send_message":
        return "agent_message", "agent", C.truncate(C.redact_text(str(args.get("Recipient") or name)), 160), "observed", {}
    if name == "swarm":
        action = str(args.get("action") or "")
        who = str(args.get("name") or "")
        return "subagent", "agent", C.truncate(f"swarm.{action} {who}".strip(), 160), "observed", {}
    if name == "run_workflow":
        desc = C.truncate(C.redact_text(str(args.get("Description") or args.get("ScriptPath") or "workflow")), 160)
        return "subagent", "agent", desc, "observed", {}
    return "tool", "other", name, "observed", {}


def _t3_project_root(con: sqlite3.Connection, native_id: str) -> str:
    row = con.execute(
        "SELECT t.project_root FROM t3_native n JOIN t3_threads t ON t.thread_id = n.thread_id"
        " WHERE n.native_id = ? LIMIT 1",
        (native_id,),
    ).fetchone()
    return (row["project_root"] or "") if row else ""


def ingest_file(store: Store, entrypoint: str, path: str) -> int:
    con = store.con
    p = Path(path)
    # <home>/brain/<conv_id>/.system_generated/logs/transcript.jsonl
    conv_id = p.parents[2].name
    home = p.parents[4]
    key = f"gemini:{conv_id}"

    row = con.execute(
        "SELECT cwd, scope, model, title, parent_session_key, agent_kind, agent_type FROM sessions WHERE session_key = ?",
        (key,),
    ).fetchone()
    meta = _summary_meta(home, conv_id)

    had_cwd = bool(row and row["cwd"])
    cwd = (row["cwd"] if row else None) or meta.get("cwd") or _t3_project_root(con, conv_id) or None
    cwd = C.norm(cwd) if cwd else None
    scope = C.scope_for_path(cwd, "work") if (cwd and not had_cwd) else ((row["scope"] if row else None) or C.scope_for_path(cwd, "work"))
    model = row["model"] if row else None
    excluded_session = C.is_excluded(cwd)
    can_store_title = bool(meta.get("title")) and not excluded_session and (
        not C.labels_clients(cwd) or (cwd is not None and scope != "client")
    )

    # Refresh title / cwd / scope / parent if conversation_summaries.db populated them after the initial lines.
    if row is not None:
        updates: dict = {}
        if cwd and not had_cwd:
            cl = C.client_name(cwd)
            updates.update(
                cwd=("<excluded>" if excluded_session else cwd),
                project_label="<excluded>" if excluded_session else C.project_label(cwd),
                client_label=C.client_label(cl, cwd) if cl and not excluded_session else None,
            )
            # scope is KEEP_FIRST in Store.upsert_session; update it explicitly when cwd arrives late.
            if scope != row["scope"]:
                con.execute("UPDATE sessions SET scope = ? WHERE session_key = ?", (scope, key))
        if can_store_title and not row["title"]:
            updates["title"] = C.truncate(C.redact_text(meta["title"]), 160)
        if meta.get("parent_id") and not row["parent_session_key"]:
            updates.update(
                agent_kind="subagent",
                parent_session_key=f"gemini:{meta['parent_id']}",
                agent_type=meta.get("agent_name") or "subagent",
            )
        if updates:
            store.upsert_session(key, None, **updates)

    count = 0
    first = row is None
    for line_no, raw in new_lines(con, path):
        if first:
            cl = C.client_name(cwd) if cwd else None
            fields: dict = dict(
                provider="gemini",
                profile="gemini",
                native_id=conv_id,
                entrypoint=entrypoint,
                source_file=path,
                scope=scope,
            )
            if cwd:
                fields.update(
                    cwd=("<excluded>" if excluded_session else cwd),
                    project_label="<excluded>" if excluded_session else C.project_label(cwd),
                    client_label=C.client_label(cl, cwd) if cl and not excluded_session else None,
                )
            if can_store_title:
                fields["title"] = C.truncate(C.redact_text(meta["title"]), 160)
            if meta.get("parent_id"):
                fields.update(
                    agent_kind="subagent",
                    parent_session_key=f"gemini:{meta['parent_id']}",
                    agent_type=meta.get("agent_name") or "subagent",
                )
            store.upsert_session(key, **fields)
            first = False

        d = json_object(raw)
        if d is None:  # not JSON, or valid JSON that is not an object: skip the line
            continue

        step_type = d.get("type")
        step_idx = d.get("step_index")
        if step_idx is None:
            step_idx = line_no - 1
        ts = _iso_ts(d.get("created_at"))
        if ts:
            store.upsert_session(key, ts)

        if step_type == "USER_INPUT" and not excluded_session:
            n = _prompt_chars(str(d.get("content") or ""))
            if n and ts:
                if store.add_event(
                    key, ts, "prompt", "user", SOURCE, f"{key}:prompt:{step_idx}",
                    est_tokens=n // 4,
                    detail={"chars": n, "origin": d.get("source")},
                ):
                    count += 1
        elif step_type == "PLANNER_RESPONSE":
            m = d.get("model")
            if m:
                model = str(m)
                store.upsert_session(key, ts, model=model)
            has_usage = any(k in d for k in ("input_tokens", "cache_read_tokens", "output_tokens"))
            if has_usage and ts:
                inp = int(d.get("input_tokens") or 0)
                cr = int(d.get("cache_read_tokens") or 0)
                out = int(d.get("output_tokens") or 0)
                store.add_usage(key, f"step:{step_idx}", ts, model, inp, cr, 0, out, 0, inp + cr)
            if excluded_session or not ts:
                continue
            for i, tc in enumerate(d.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                name = str(tc.get("name") or "")
                args = _decode_args(tc.get("args"))
                if C.is_excluded(json.dumps(args, ensure_ascii=False)):
                    continue
                kind, cat, target, ev, detail = map_tool(name, args, cwd)
                tid = f"step:{step_idx + 1 + i}"
                if store.add_event(
                    key, ts, kind, cat, SOURCE, f"{key}:{tid}",
                    tool=name, target=target, evidence=ev, tool_use_id=tid,
                    detail=detail or None,
                ):
                    count += 1
        elif step_type == "GENERIC" and not excluded_session:
            content = str(d.get("content") or "")
            is_error = (d.get("status") == "ERROR") or bool(_NONZERO_EXIT_RX.search(content[:400]))
            store.set_tool_result(key, f"step:{step_idx}", len(content), is_error, ts)

    return count
