"""Gemini / Antigravity transcript ingester (T3 Antigravity ACP, Antigravity IDE and Antigravity CLI)."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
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
_PBTXT_STR_RX = re.compile(r'"(?:\\.|[^"\\])*"')
_PBTXT_ARCHIVED_RX = re.compile(r"\barchived\s*:\s*(true|false|1|0)\b", re.I)
_PBTXT_ARCHIVED_TS_RX = re.compile(r"\barchival_status_timestamp\s*:\s*\{([^}]*)\}")
_PBTXT_SECONDS_RX = re.compile(r"\bseconds\s*:\s*(\d+)")
_PBTXT_NANOS_RX = re.compile(r"\bnanos\s*:\s*(\d+)")

# Cache of read-only conversation_summaries.db snapshots keyed by db path -> (stamp, {conv_id: meta}).
_SUMMARY_CACHE: dict[str, tuple[tuple[int, int, int, int], dict[str, dict]]] = {}
# Cache of parsed annotations/<conv_id>.pbtxt files keyed by path -> ((mtime_ns, size), (archived, archived_at)).
_ANNOTATION_CACHE: dict[str, tuple[tuple[int, int], tuple[bool, str | None]]] = {}


def _iso_sec_nanos(seconds: int, nanos: int = 0) -> str | None:
    if seconds <= 0:
        return None
    try:
        ts = seconds + max(0, nanos) / 1_000_000_000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    except (OverflowError, OSError, ValueError):
        return None


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 70:
            raise ValueError("varint overflow")
    raise ValueError("truncated varint")


def _iter_proto(buf: bytes):
    pos = 0
    n = len(buf)
    while pos < n:
        tag, pos = _read_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 7
        if wire_type == 0:
            val, pos = _read_varint(buf, pos)
            yield field_num, wire_type, val
        elif wire_type == 1:
            if pos + 8 > n:
                raise ValueError("truncated 64-bit")
            yield field_num, wire_type, buf[pos:pos + 8]
            pos += 8
        elif wire_type == 2:
            length, pos = _read_varint(buf, pos)
            if pos + length > n:
                raise ValueError("truncated length-delimited")
            yield field_num, wire_type, buf[pos:pos + length]
            pos += length
        elif wire_type == 5:
            if pos + 4 > n:
                raise ValueError("truncated 32-bit")
            yield field_num, wire_type, buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wire_type}")


def _parse_raw_summary_archive(blob: bytes | None) -> tuple[bool, str | None] | None:
    """Extract (archived, archived_at_iso) from conversation_summaries.raw_summary protobuf field 15."""
    if not isinstance(blob, (bytes, bytearray)) or not blob:
        return None
    try:
        for field_num, wire_type, val in _iter_proto(bytes(blob)):
            if field_num == 15 and wire_type == 2:
                archived = False
                archived_at = None
                for sf, swt, sval in _iter_proto(val):
                    if sf == 4 and swt == 0:
                        archived = bool(sval)
                    elif sf == 5 and swt == 2:
                        sec = 0
                        nanos = 0
                        for tf, twt, tval in _iter_proto(sval):
                            if tf == 1 and twt == 0:
                                sec = int(tval)
                            elif tf == 2 and twt == 0:
                                nanos = int(tval)
                        if sec > 0:
                            archived_at = _iso_sec_nanos(sec, nanos)
                return archived, (archived_at if archived else None)
    except ValueError:
        return None
    return None


def _annotation_archive(home: Path, conv_id: str) -> tuple[bool, str | None] | None:
    """Read-only parse of <home>/annotations/<conv_id>.pbtxt for archived and archival_status_timestamp."""
    p = home / "annotations" / f"{conv_id}.pbtxt"
    try:
        st = p.stat()
    except OSError:
        return None
    key = str(p)
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _ANNOTATION_CACHE.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return cached[1] if cached else None
    # Strip quoted strings so titles containing 'archived:true' cannot false-positive.
    cleaned = _PBTXT_STR_RX.sub('""', text)
    m_arch = _PBTXT_ARCHIVED_RX.search(cleaned)
    archived = bool(m_arch and m_arch.group(1).lower() in ("true", "1"))
    archived_at = None
    if archived:
        m_ts = _PBTXT_ARCHIVED_TS_RX.search(cleaned)
        if m_ts:
            block = m_ts.group(1)
            m_sec = _PBTXT_SECONDS_RX.search(block)
            if m_sec:
                m_ns = _PBTXT_NANOS_RX.search(block)
                archived_at = _iso_sec_nanos(int(m_sec.group(1)), int(m_ns.group(1)) if m_ns else 0)
    res = (archived, archived_at)
    _ANNOTATION_CACHE[key] = (stamp, res)
    return res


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
        db_st = db_path.stat()
        wal = db_path.with_name(db_path.name + "-wal")
        wal_st = wal.stat() if wal.is_file() else None
        stamp = (db_st.st_mtime_ns, db_st.st_size, wal_st.st_mtime_ns if wal_st else 0, wal_st.st_size if wal_st else 0)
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
        cols = {r[1] for r in con.execute("PRAGMA table_info(conversation_summaries)")}
        raw_col = "raw_summary" if "raw_summary" in cols else "NULL AS raw_summary"
        fts_archived: dict[str, bool] = {}
        try:
            if con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversations_fts'"
            ).fetchone():
                fts_cols = {r[1] for r in con.execute("PRAGMA table_info(conversations_fts)")}
                if "conversation_id" in fts_cols and "archived" in fts_cols:
                    chunk_filter = " WHERE chunk_index = -1" if "chunk_index" in fts_cols else ""
                    for fr in con.execute(
                        f"SELECT conversation_id, MAX(archived) AS archived FROM conversations_fts{chunk_filter}"
                        " GROUP BY conversation_id"
                    ):
                        if fr["conversation_id"]:
                            fts_archived[fr["conversation_id"]] = bool(fr["archived"])
        except sqlite3.Error:
            fts_archived = {}

        for r in con.execute(
            f"SELECT conversation_id, title, workspace_uris, parent_conversation_id, agent_name, {raw_col}"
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
            cid = r["conversation_id"]
            parsed = _parse_raw_summary_archive(r["raw_summary"])
            if parsed is not None:
                arch_flag: bool | None = parsed[0]
                arch_at: str | None = parsed[1]
            elif cid in fts_archived:
                arch_flag = fts_archived[cid]
                arch_at = None
            else:
                arch_flag = None
                arch_at = None
            rows_map[cid] = {
                "title": (r["title"] or "").strip(),
                "cwd": cwd,
                "parent_id": (r["parent_conversation_id"] or "").strip(),
                "agent_name": (r["agent_name"] or "").strip(),
                "archived": arch_flag,
                "archived_at": arch_at,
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
            if "http" in content:  # a search_web result: keep the domains it returned
                store.set_sources(key, f"step:{step_idx}", content)

    archived, archived_at = _archive_state(home, conv_id, meta)
    store.set_archived(key, archived, archived_at, "observed")
    return count


def _archive_state(home: Path, conv_id: str, meta: dict | None = None) -> tuple[bool, str | None]:
    ann = _annotation_archive(home, conv_id)
    if ann is not None:
        return ann
    if meta is None:
        meta = _summary_meta(home, conv_id)
    if meta.get("archived") is not None:
        return bool(meta["archived"]), meta.get("archived_at")
    return False, None


def refresh_archived(store: Store) -> int:
    """Sync observed Antigravity archived state (annotations/*.pbtxt and conversation_summaries.db) onto Gemini main sessions."""
    roots = [home for _entry, home in _antigravity_roots()]
    changed = 0
    for r in store.con.execute(
        "SELECT session_key, native_id, source_file FROM sessions WHERE provider = 'gemini' AND agent_kind = 'main'"
    ).fetchall():
        conv_id = r["native_id"]
        if not conv_id:
            continue
        home: Path | None = None
        src = r["source_file"]
        if src:
            p = Path(src)
            if len(p.parents) >= 5 and p.parents[4].is_dir():
                home = p.parents[4]
        if home is None:
            for cand in roots:
                if (cand / "annotations" / f"{conv_id}.pbtxt").is_file() or (cand / "brain" / conv_id).is_dir():
                    home = cand
                    break
        if home is None:
            continue
        archived, archived_at = _archive_state(home, conv_id)
        if store.set_archived(r["session_key"], archived, archived_at, "observed"):
            changed += 1
    return changed
