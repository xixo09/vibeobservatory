"""Codex rollout ingester (sessions and archived_sessions, plain or .zst)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import classify as C
from . import paths
from .config import CONFIG
from .resources import command_resource_detail, memory_path, skill_name_for_path
from .store import Store
from .tail import json_object, long_path, new_lines

SOURCE = "codex_jsonl"
_UUID_RX = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


def _rollouts(home) -> list[str]:
    out = []
    for sub in ("sessions", "archived_sessions"):
        root = home / sub
        if not root.is_dir():
            continue
        for dp, _dn, fn in os.walk(root):
            for f in fn:
                if f.startswith("rollout-") and (f.endswith(".jsonl") or f.endswith(".jsonl.zst")):
                    out.append(os.path.join(dp, f))
    return out


def discover() -> list[str]:
    """Rollouts of the main home plus those of extra homes whose thread is not in the main one."""
    primary = CONFIG.codex_home
    out = [] if _excluded(primary) else _rollouts(primary)
    seen = {_thread_id(p) for p in out}
    done = {os.path.normcase(str(primary))}
    for home in map(Path, CONFIG.codex_extra_homes):  # data/config.json gives plain strings
        if os.path.normcase(str(home)) in done or _excluded(home):
            continue
        done.add(os.path.normcase(str(home)))
        for p in _rollouts(home):
            tid = _thread_id(p)
            if tid not in seen:
                seen.add(tid)
                out.append(p)
    return out


def zstd_decompress(data: bytes) -> bytes:
    """Python 3.14 stdlib `compression.zstd`, else the optional `zstandard` package (Python 3.11-3.13)."""
    try:
        from compression import zstd  # type: ignore[import-not-found]
        return zstd.decompress(data)
    except ImportError:
        pass
    try:
        import zstandard  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("archived Codex .zst rollouts need Python 3.14+ or `pip install zstandard`") from exc
    return zstandard.ZstdDecompressor().decompressobj().decompress(data)


def _excluded(home: Path) -> bool:
    return paths.same_file_key(paths.io_path(str(home))) in CONFIG.codex_excluded


def _thread_id(path: str) -> str:
    ids = _UUID_RX.findall(os.path.basename(path))
    return ids[-1] if ids else os.path.basename(path)


def _zst_lines(con, path: str):
    st = os.stat(long_path(path))
    row = con.execute("SELECT size, mtime FROM ingest_state WHERE file_path = ?", (path,)).fetchone()
    if row and row["size"] == st.st_size and row["mtime"] == st.st_mtime:
        return
    with open(long_path(path), "rb") as fh:
        data = zstd_decompress(fh.read())
    n = 0
    for raw in data.split(b"\n"):
        if raw.strip():
            n += 1
            yield n, raw
    con.execute("INSERT INTO ingest_state (file_path, offset, size, mtime, line_no) VALUES (?,?,?,?,?)"
                " ON CONFLICT(file_path) DO UPDATE SET offset=excluded.offset, size=excluded.size, mtime=excluded.mtime,"
                " line_no=excluded.line_no", (path, st.st_size, st.st_size, st.st_mtime, n))


def _obj(value) -> dict:
    """A nested JSON value that should be an object, or {} when it is anything else."""
    return value if isinstance(value, dict) else {}


def _cmd_text(cmd) -> str:
    if isinstance(cmd, list):
        return " ".join(str(c) for c in cmd)
    return str(cmd or "")


def _len(v) -> int:
    if v is None:
        return 0
    return len(v) if isinstance(v, str) else len(json.dumps(v, ensure_ascii=False))


def ingest_file(store: Store, path: str) -> int:
    con = store.con
    tid = _thread_id(path)
    key = f"codex:{tid}"
    row = con.execute("SELECT cwd, scope, model FROM sessions WHERE session_key = ?", (key,)).fetchone()
    cwd = row["cwd"] if row else None
    scope = row["scope"] if row else None
    model = row["model"] if row else None
    lines = _zst_lines(con, path) if path.endswith(".zst") else new_lines(con, path)
    count = 0
    first = row is None
    for line_no, raw in lines:
        if first:
            store.upsert_session(key, provider="codex", profile="codex", native_id=tid, source_file=path)
            first = False
        d = json_object(raw)
        if d is None:  # not JSON, or valid JSON that is not an object: skip the line
            continue
        t = d.get("type")
        p = d.get("payload")
        if p is None:
            p = {}
        elif not isinstance(p, dict):  # a payload that is not an object carries nothing we read
            continue
        ts = d.get("timestamp")
        ref = f"{key}:{d.get('ordinal', 'L' + str(line_no))}"
        if ts:
            store.upsert_session(key, ts)
        excluded = C.is_excluded(cwd)

        if t == "session_meta":
            cwd = C.norm(p.get("cwd")) or cwd
            excluded = C.is_excluded(cwd)
            scope = C.scope_for_path(cwd, "work")
            cl = C.client_name(cwd or "")
            src = p.get("source")
            parent = None
            if isinstance(src, dict):
                spawn = (src.get("subagent") or {}).get("thread_spawn") if isinstance(src.get("subagent"), dict) else None
                if isinstance(spawn, dict) and spawn.get("parent_thread_id"):
                    parent = f"codex:{spawn['parent_thread_id']}"
            store.upsert_session(
                key, ts, cwd=("<excluded>" if C.is_excluded(cwd) else cwd), scope=scope,
                project_label="<excluded>" if excluded else C.project_label(cwd),
                client_label=C.client_label(cl, cwd) if cl and not excluded else None,
                entrypoint=p.get("originator"), client_version=p.get("cli_version"),
                account_label=C.label_hash("account", str(p["creator_account_id"])) if p.get("creator_account_id") else None,
                agent_kind="subagent" if parent else "main", parent_session_key=parent,
                agent_type=p.get("agent_nickname") or p.get("agent_role"))
            bi = p.get("base_instructions")
            if isinstance(bi, dict) and bi.get("text"):
                n = len(bi["text"])
                store.add_event(key, ts, "instructions", "instructions", SOURCE, f"{ref}:base", tool="base_instructions",
                                target="base_instructions", est_tokens=n // 4,
                                detail={"memory_type": "System", "load_reason": "initial", "chars": n})
        elif t == "turn_context":
            if p.get("model"):
                model = p["model"]
                store.upsert_session(key, ts, model=model)
        elif t == "world_state" and not excluded:
            st = _obj(p.get("state"))
            am = st.get("agents_md")
            if isinstance(am, dict) and am.get("text"):
                n = len(am["text"])
                target = paths.join(am["directory"], "AGENTS.md") if am.get("directory") else "AGENTS.md"
                if not C.is_excluded(target):
                    if store.add_event(key, ts, "instructions", "instructions", SOURCE, f"{ref}:agents_md", tool="InstructionsLoaded",
                                       target=C.display_path(target), est_tokens=n // 4,
                                       detail={"memory_type": "Project", "load_reason": "initial" if p.get("full") else "delta", "chars": n}):
                        count += 1
        elif t == "compacted" or (t == "event_msg" and p.get("type") == "context_compacted"):
            if store.add_event(key, ts, "compaction", "instructions", SOURCE, ref, tool="compact", target="auto",
                               detail={"trigger": "auto"}):
                count += 1
        elif t == "event_msg" and p.get("type") == "token_count":
            info = p.get("info")
            if isinstance(info, dict):
                if info.get("model_context_window"):
                    try:
                        store.upsert_session(key, ts, max_context_tokens=int(info["model_context_window"]))
                    except (TypeError, ValueError):
                        pass
                if isinstance(info.get("last_token_usage"), dict):
                    last = info["last_token_usage"]
                    total = _obj(info.get("total_token_usage"))
                    rid = f"T{total.get('total_tokens', line_no)}"
                    inp = int(last.get("input_tokens") or 0)
                    cached = int(last.get("cached_input_tokens") or 0)
                    cw = int(last.get("cache_write_input_tokens") or 0)
                    store.add_usage(key, rid, ts, model, max(0, inp - cached - cw), cached, cw,
                                    int(last.get("output_tokens") or 0), int(last.get("reasoning_output_tokens") or 0), inp)
        elif t == "response_item" and p.get("type") == "function_call" and not excluded:
            name = p.get("name") or ""
            if name in ("delegate_task", "spawn_agent", "send_message", "wait_agent"):
                kind = "delegation" if name == "delegate_task" else ("subagent" if name == "spawn_agent" else "agent_message")
                label = ""
                try:
                    args = json.loads(p.get("arguments") or "{}")
                    label = args.get("title") or args.get("agent_type") or args.get("role") or ""
                except ValueError:
                    pass
                if store.add_event(key, ts, kind, "agent", SOURCE, f"{key}:{p.get('call_id') or ref}", tool=name,
                                   target=C.truncate(C.redact_text(f"{name} · {label}" if label else name), 200)):
                    count += 1
        elif t == "event_msg" and p.get("type") == "item_completed" and not excluded:
            it = _obj(p.get("item"))
            itype = it.get("type")
            iref = f"{key}:{it.get('id') or ref}"
            ev = None
            if itype == "CommandExecution":
                cmd = _cmd_text(it.get("command"))
                if C.is_excluded(cmd):
                    continue
                reads = [pc for pc in (it.get("parsed_cmd") or []) if isinstance(pc, dict) and pc.get("type") == "read" and pc.get("path")]
                command_cwd = C.norm(it.get("cwd") or cwd)
                cdetail = {"exit_code": it.get("exit_code"), **command_resource_detail(cmd, command_cwd)}
                if it.get("exit_code") in (None, 0):
                    skills = cdetail.get("skill_reads", [])
                    skills.extend(name for pc in reads if (name := skill_name_for_path(pc["path"], command_cwd)))
                    if skills:
                        cdetail["skill_reads"] = list({name.casefold(): name for name in skills}.values())
                    for pc in reads[1:]:
                        if mem := memory_path(pc["path"], command_cwd):
                            cdetail.setdefault("memory_touches", {})[mem] = "read"
                if reads:
                    rp = reads[0]["path"]
                    ev = ("file_read", C.category_for_path(rp, cwd), C.display_path(rp))
                else:
                    ev = ("shell", "shell", C.truncate(C.redact_text(cmd)))
                if store.add_event(key, ts, ev[0], ev[1], SOURCE, iref, tool="exec_command", target=ev[2],
                                   evidence="inferred", detail=cdetail):
                    count += 1
                    store.con.execute("UPDATE events SET result_chars = ? WHERE source_ref = ?",
                                      (_len(it.get("aggregated_output")), iref))
            elif itype == "McpToolCall":
                server, tool = str(it.get("server") or ""), str(it.get("tool") or "")
                cat = C.mcp_category(server, tool)
                kind = "delegation" if cat == "agent" else "mcp"
                if store.add_event(key, ts, kind, cat, SOURCE, iref, tool=f"{server}.{tool}", target=f"{server}.{tool}",
                                   detail={"server": server, "tool": tool}):
                    count += 1
                    store.con.execute("UPDATE events SET result_chars = ?, is_error = ? WHERE source_ref = ?",
                                      (_len(it.get("result")), 1 if it.get("error") else 0, iref))
            elif itype == "Extension" and str(it.get("kind") or "").startswith("web"):
                q = it.get("query")
                if not q and isinstance(it.get("action"), dict):
                    q = it["action"].get("query") or it["action"].get("url")
                if store.add_event(key, ts, "web_search", "internet", SOURCE, iref, tool=it.get("kind"),
                                   target=C.truncate(C.redact_text(str(q or ""))),
                                   detail={"results": len(it.get("results") or [])}):
                    count += 1
            elif itype == "FileChange":
                changes = it.get("changes")
                changed = list(changes.keys()) if isinstance(changes, dict) else \
                    [c.get("path") for c in changes or [] if isinstance(c, dict) and c.get("path")]
                for i, fp in enumerate(changed[:20]):
                    if C.is_excluded(fp):
                        continue
                    if store.add_event(key, ts, "file_write", C.category_for_path(fp, cwd), SOURCE, f"{iref}:{i}",
                                       tool="apply_patch", target=C.display_path(fp)):
                        count += 1
            elif itype == "ImageView" and it.get("path"):
                store.add_event(key, ts, "file_read", C.category_for_path(it["path"], cwd), SOURCE, iref,
                                tool="view_image", target=C.display_path(it["path"]))
            elif itype in ("SubAgentActivity", "CollabAgentToolCall"):
                label = it.get("agent_path") or it.get("tool") or itype
                if store.add_event(key, ts, "subagent" if itype == "SubAgentActivity" else "agent_message", "agent",
                                   SOURCE, iref, tool=itype, target=C.truncate(str(label), 200),
                                   detail={"model": it.get("model"), "kind": it.get("kind")}):
                    count += 1
            elif itype == "UserMessage":
                n = _len(it.get("content"))
                if store.add_event(key, ts, "prompt", "user", SOURCE, iref, est_tokens=n // 4, detail={"chars": n}):
                    count += 1
    return count


def backfill_context_windows(con) -> int:
    """Populate sessions.max_context_tokens for already-imported Codex sessions without reimporting events."""
    rows = con.execute(
        "SELECT session_key, source_file FROM sessions"
        " WHERE provider = 'codex' AND max_context_tokens IS NULL AND source_file IS NOT NULL"
    ).fetchall()
    updated = 0
    for r in rows:
        path = r["source_file"]
        lp = long_path(path)
        if not os.path.isfile(lp):
            continue
        window = None
        try:
            if path.endswith(".zst"):
                with open(lp, "rb") as fh:
                    raw_lines = zstd_decompress(fh.read()).split(b"\n")
            else:
                with open(lp, "rb") as fh:
                    raw_lines = fh.read().split(b"\n")
        except OSError:
            continue
        for raw in raw_lines:
            if b"model_context_window" not in raw:
                continue
            try:
                d = json_object(raw) or {}
                info = _obj(d.get("payload")).get("info")
                if isinstance(info, dict) and info.get("model_context_window"):
                    window = int(info["model_context_window"])
            except (ValueError, TypeError):
                continue
        if window:
            con.execute("UPDATE sessions SET max_context_tokens = ? WHERE session_key = ?", (window, r["session_key"]))
            updated += 1
    if updated:
        con.commit()
    return updated
