"""FastAPI app: REST for history and audit, WebSocket for live activity, static frontend."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Annotated
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    __version__,
    compaction,
    compaction_forecast,
    fx,
    orchestrators,
    paths,
    periods,
    pricing,
    quota,
    security,
    settings,
    stats_rollup,
    t3_backends,
)
from .collector import Collector
from .config import CONFIG, load_config, saved_config
from .db import connect
from .resources import VERIFY_INTENTS, command_info, session_resources
from .webui import frontend_dir, mount_frontend

FRONTEND = frontend_dir()
PROVIDER_LABEL = {"codex": "Codex", "gemini": "Gemini"}
CROSS_TAGS = {"secrets"}  # non-exclusive tags in detail.also (the primary category is kept)
SEND_TIMEOUT = 5.0
HEARTBEAT_SECONDS = 10.0
log = logging.getLogger("observatory.server")


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.queue: asyncio.Queue | None = None
        self.loop: asyncio.AbstractEventLoop | None = None

    def push(self, msg: dict) -> None:  # called from the collector thread
        if self.loop and self.queue:
            try:
                self.loop.call_soon_threadsafe(self.queue.put_nowait, msg)
            except RuntimeError:  # the loop may close while the collector is stopping
                pass

    async def _send(self, ws: WebSocket, data: str) -> None:
        try:
            await asyncio.wait_for(ws.send_text(data), SEND_TIMEOUT)
        except Exception:  # dead, frozen or too slow tab: drop it so it cannot stall the others
            self.clients.discard(ws)
            try:
                await asyncio.wait_for(ws.close(), 1)
            except Exception:
                pass

    async def pump(self) -> None:
        """Fan out collector messages. Runs for the whole server life: nothing in here may kill it.
        `sessions` carries only keys (the UI refetches), so no SQL runs on the event loop."""
        assert self.queue
        while True:
            msg = await self.queue.get()
            try:
                data = json.dumps(msg, ensure_ascii=False, default=str)
                if self.clients:
                    await asyncio.gather(*(self._send(ws, data) for ws in list(self.clients)))
            except Exception:
                log.exception("hub pump failed for one message")

    async def heartbeat(self) -> None:
        """Lets the UI tell a live but quiet socket from a dead one."""
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            self.push({"type": "ping"})


hub = Hub()
collector: Collector | None = None
# Opt-in daily ECB rate (Settings). Reads config.json itself so a change applies at once; off = no network at all.
fx_updater = fx.Updater(lambda: load_config(CONFIG.data_dir, discover=False))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global collector
    hub.loop = asyncio.get_running_loop()

    def _quiet(loop, ctx):  # Windows proactor: browser closing a socket is not an error
        if isinstance(ctx.get("exception"), ConnectionResetError):
            return
        loop.default_exception_handler(ctx)

    hub.loop.set_exception_handler(_quiet)
    hub.queue = asyncio.Queue()
    tasks = [asyncio.create_task(hub.pump()), asyncio.create_task(hub.heartbeat())]
    collector = Collector(notify=hub.push)
    collector.start()
    fx_updater.start()
    threading.Thread(target=warm_stats, name="stats-warm-up", daemon=True).start()
    yield
    fx_updater.stop()
    collector.stop()
    for t in tasks:
        t.cancel()


app = FastAPI(title="vibeobservatory", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# Last middleware added runs first: Host, token/proxy guard, then Origin.
app.add_middleware(security.OriginGuard, hosts=security.allowed_hosts())
app.add_middleware(security.TokenGuard)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=security.allowed_hosts(), www_redirect=False)
app.add_middleware(security.ResponseHeaders)
AUTH_FAIL_DELAY = 0.5  # seconds; slows down token guessing


async def _auth(request: Request, token: str | None, logout: bool = False) -> Response:
    """Exchange the access token for the session cookie and go back to the UI (relative redirect: sub-path safe)."""
    configured = security.access_token()
    secure = security.is_https(request.headers, request.url.scheme)
    lang = request.headers.get("accept-language")
    if not configured:
        return RedirectResponse("./", status_code=303)
    if logout:
        return HTMLResponse(security.login_page(lang), headers={"Set-Cookie": security.clear_cookie(secure),
                                                               "Cache-Control": "no-store"})
    if token is None:
        if security.is_authenticated(request.headers):
            return RedirectResponse("./", status_code=303)
        return HTMLResponse(security.login_page(lang), headers={"Cache-Control": "no-store"})
    if not security.token_matches(token, configured):
        await asyncio.sleep(AUTH_FAIL_DELAY)
        return HTMLResponse(security.login_page(lang, error=True), status_code=401, headers={"Cache-Control": "no-store"})
    resp = RedirectResponse("./", status_code=303)
    resp.headers["Set-Cookie"] = security.session_cookie(configured, secure)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@app.get("/auth")
async def auth_get(request: Request, logout: bool = False):
    """Show the sign-in form or clear the cookie with `/auth?logout=1`; tokens are accepted only by POST."""
    return await _auth(request, None, logout)


@app.post("/auth")
async def auth_post(request: Request):
    """Sign-in form (urlencoded `token`); Origin-checked like every unsafe method."""
    body = (await request.body())[:4096].decode("utf-8", "replace")
    return await _auth(request, (parse_qs(body).get("token") or [""])[0])


def _active_orchestrators() -> frozenset[str]:
    """Orchestrators shown right now. Switched-off ones keep their rows in the database but are not shown.

    Manual mode: only the selected ones. Automatic mode: all but an undetected T3, because Orca and Herdr links
    can also come from a transcript entrypoint with no installation on this machine."""
    if CONFIG.orchestrators_mode == "manual":
        return frozenset(name for name in orchestrators.NAMES if orchestrators.enabled(CONFIG, name))
    return frozenset(name for name in orchestrators.NAMES if name != "t3" or orchestrators.enabled(CONFIG, name))


def db():
    return _with_active(connect(CONFIG.db_path, readonly=True))


def _with_active(con, active: frozenset[str] | None = None):
    """ORIGIN_SQL asks orchestrator_on() per link: a link of a switched-off orchestrator never makes a session local."""
    on = _active_orchestrators() if active is None else active
    con.create_function("orchestrator_on", 1, lambda name: int(name in on), deterministic=True)
    return con


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _iso_arg(value: str | None) -> str | None:
    """A time from the query string in the stored format, so string comparison in SQL stays correct."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, f"invalid date: {value[:40]}")
    return iso(dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


# Where a session ran. Claude transcripts may travel between machines through a file sync tool; the T3 database and the
# sessions/*.json registry do not. local: Codex (its home is per machine), a thread in this T3 or seen in the
# registry (observed). remote: launched from T3 but with no thread here (inferred). unknown: anything else.
ORIGIN_SQL = """CASE
    WHEN s.provider IN ('codex', 'gemini')
      OR EXISTS (SELECT 1 FROM t3_native n0 WHERE n0.native_id = s.native_id)
      OR EXISTS (SELECT 1 FROM session_orchestrator_links ol WHERE ol.provider=s.provider AND ol.native_id=s.native_id
                 AND ol.evidence='observed' AND ol.local=1 AND orchestrator_on(ol.orchestrator))
      OR EXISTS (SELECT 1 FROM local_sessions ls WHERE ls.native_id = s.native_id) THEN 'local'
    WHEN s.entrypoint = 't3-code' THEN 'remote'
    ELSE 'unknown' END"""

# Native task id of a subagent session: the transcript name after the parent key (Claude), else its own native id (Codex).
TASK_SQL = """CASE WHEN substr(s.session_key, 1, length(s.parent_session_key) + 1) = s.parent_session_key || '/'
    THEN substr(s.session_key, length(s.parent_session_key) + 2) ELSE s.native_id END"""

# Observed as archived in its own application, with no newer activity (itself or a subagent) after archived_at.
ARCHIVED_SQL = """(COALESCE(s.archived, 0) = 1 AND (
    s.archived_at IS NULL OR (
        (s.last_at IS NULL OR julianday(s.last_at) <= julianday(s.archived_at))
        AND NOT EXISTS (
            SELECT 1 FROM sessions c
            WHERE c.parent_session_key = s.session_key
              AND c.last_at IS NOT NULL
              AND julianday(c.last_at) > julianday(s.archived_at)
        )
    )
))"""

SUMMARY_SQL = f"""
SELECT s.*, {ORIGIN_SQL} AS origin, th.thread_id AS t3_thread_id, th.title AS t3_title,
       th.project_id AS t3_project_id,
       COALESCE(th.project_title, tp.project_title) AS t3_project,
       th.provider_instance AS t3_instance,
       COALESCE(n.max_context_tokens, s.max_context_tokens, th.max_context_tokens) AS eff_max_context_tokens,
       COALESCE(th.delegated_from_thread,
                (SELECT l.parent_thread FROM t3_links l WHERE l.child_thread = th.thread_id LIMIT 1)) AS delegated_from_thread,
       COALESCE(st.responses, 0) AS responses,
       st.initial_context AS initial_context,
       st.current_context AS current_context,
       st.peak_context AS peak_context,
       COALESCE(st.output_tokens, 0) AS output_tokens,
       COALESCE(st.input_total, 0) AS input_total,
       COALESCE(st.compactions, 0) AS compactions,
       COALESCE(st.event_count, 0) AS event_count
FROM sessions s
LEFT JOIN session_stats st ON st.session_key = s.session_key
LEFT JOIN t3_native n ON n.native_id = s.native_id
LEFT JOIN t3_subagents sa ON s.agent_kind = 'subagent' AND sa.native_task_id = ({TASK_SQL})
-- A subagent shares its parent's native id: it takes its own T3 thread (thread:subagent:*), never the parent's.
LEFT JOIN t3_threads th ON th.thread_id = CASE WHEN s.agent_kind = 'subagent' THEN sa.child_thread ELSE n.thread_id END
LEFT JOIN t3_threads tp ON tp.thread_id = n.thread_id
"""


T3_COLUMNS = ("t3_thread_id", "t3_title", "t3_project_id", "t3_project", "t3_instance", "delegated_from_thread")


def _effective_archived(con, d: dict) -> tuple[bool, str | None, str | None]:
    """Effective archived state for a session (subagents follow their root thread; activity after archived_at reopens)."""
    target = d
    if d.get("agent_kind") == "subagent" and d.get("parent_session_key"):
        cur_key = d["parent_session_key"]
        seen = {d.get("session_key"), cur_key}
        root_row = None
        for _ in range(8):
            row = con.execute(
                "SELECT session_key, parent_session_key, archived, archived_at, archived_evidence, last_at"
                " FROM sessions WHERE session_key = ?",
                (cur_key,),
            ).fetchone()
            if row is None:
                break
            root_row = dict(row)
            nxt = root_row.get("parent_session_key")
            if not nxt or nxt in seen:
                break
            seen.add(nxt)
            cur_key = nxt
        if root_row is not None:
            target = root_row
    if not target.get("archived"):
        return False, None, None
    arch_at = target.get("archived_at")
    ev = target.get("archived_evidence") or "observed"
    if arch_at:
        moved = _seconds(arch_at, target.get("last_at"))
        if moved is not None and moved > 0:
            return False, None, None
        child_last = con.execute(
            "SELECT MAX(last_at) FROM sessions WHERE parent_session_key = ?",
            (target["session_key"],),
        ).fetchone()[0]
        child_moved = _seconds(arch_at, child_last)
        if child_moved is not None and child_moved > 0:
            return False, None, None
    return True, arch_at, ev


def _decorate(con, row, active: frozenset[str] | None = None) -> dict:
    d = dict(row)
    active = _active_orchestrators() if active is None else active
    if "t3" not in active:
        # T3 switched off: rows imported earlier stay in the database but are not shown.
        d.update(dict.fromkeys(T3_COLUMNS))
    if "eff_max_context_tokens" in d:
        d["max_context_tokens"] = d.pop("eff_max_context_tokens")
    eff_archived, eff_archived_at, eff_archived_ev = _effective_archived(con, d)
    d["archived"] = eff_archived
    d["archived_at"] = eff_archived_at
    d["archived_evidence"] = eff_archived_ev
    prof = d.get("profile") or ""
    d["agent_label"] = CONFIG.profile_label.get(prof) or PROVIDER_LABEL.get(prof, prof)
    d["agent_color"] = CONFIG.profile_color.get(prof)
    d["project"] = d.get("t3_project") or d.get("project_label") or "—"
    d["display_title"] = d.get("t3_title") or d.get("title") or ""
    # Before _local_project, so neither the title nor the project id comes from a switched-off orchestrator.
    d["orchestrators"] = [link for link in orchestrators.session_links(con, d.get("provider"), d.get("native_id"))
                          if link["orchestrator"] in active]
    if not d.get("t3_thread_id"):
        _local_project(d)
    else:
        d["project_id"] = d.get("t3_project_id") or "t3-thread:" + d["t3_thread_id"]
    if d.get("t3_thread_id"):
        d["orchestrators"].insert(0, {"orchestrator": "t3", "context_id": d["t3_thread_id"],
                                     "evidence": "observed", "relation": "associated", "source": "t3_native",
                                     "local": 1, "worktree": None, "pane": None})
    parent = d.get("parent_session_key")
    d["link_kind"] = "subagent" if parent else None
    if not parent and d.get("delegated_from_thread"):
        r = con.execute(
            "SELECT s2.session_key FROM t3_native n2 JOIN sessions s2 ON s2.native_id = n2.native_id"
            " AND s2.agent_kind = 'main' WHERE n2.thread_id = ? ORDER BY s2.last_at DESC LIMIT 1",
            (d["delegated_from_thread"],)).fetchone()
        if r:
            d["parent_session_key"] = r[0]
            d["link_kind"] = "delegated"
    d.pop("source_file", None)
    return d


def _local_project(session: dict) -> None:
    """Derived project plus the strongest workspace evidence; never invent a T3 thread."""
    base = session.get("project_label") or paths.basename(session.get("cwd") or "") or "—"
    context = next((c for c in session["orchestrators"] if c.get("worktree") or c.get("workspace") or c.get("label")), None)
    if paths.is_app_scratch(session.get("cwd")):  # a desktop chat started without a project
        base = "—"
    # Every session with no project (no folder, or a desktop app's made-up one) shares one «no project» group.
    identity = [""] if base == "—" else [paths.canonical(session.get("cwd") or "") or session.get("project_label") or ""]
    title = base
    if context:
        place = context.get("worktree") or context.get("workspace")
        name = context.get("label") or paths.basename(context.get("worktree") or "") or context.get("workspace")
        harness = orchestrators.LABELS[context["orchestrator"]]
        if place:
            # One worktree or workspace is one project, whatever folder each session started in.
            identity = [context["orchestrator"], paths.canonical(place) or place]
            title = f"{name} · {harness}"
        else:
            identity += [context["orchestrator"], context["context_id"]]
            # A workspace named like its folder adds nothing: «herdr-demo · Herdr», not «herdr-demo · Herdr · herdr-demo».
            name = str(name or "").strip()
            same = not name or name.casefold() == str(base).casefold()
            title = f"{base} · {harness}" if same else f"{base} · {harness} · {name}"
        session["workspace"] = {k: context.get(k) for k in ("orchestrator", "workspace", "worktree", "label", "evidence")}
    session["project"] = title
    session["project_id"] = "local:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]
    session["project_evidence"] = "inferred"


def _fleet_sources() -> list[dict]:
    """Small metadata-only view: an empty configured directory is not an installed harness."""
    return [{"id": name, "label": orchestrators.LABELS[name],
             "detected": orchestrators.detected(CONFIG, name),
             "enabled": orchestrators.enabled(CONFIG, name)} for name in orchestrators.NAMES]


def _events(con, key: str, limit: int, newest: bool = True) -> list[dict]:
    order = "DESC" if newest else "ASC"
    rows = con.execute(f"SELECT * FROM events WHERE session_key = ? ORDER BY ts {order}, id {order} LIMIT ?",
                       (key, limit)).fetchall()
    out = []
    for r in rows:
        e = dict(r)
        e["detail"] = json.loads(e["detail"]) if e["detail"] else None
        if e["kind"] == "shell":
            e["category"] = "shell"
            e["cmd"] = command_info(e["target"] or "")
            if e["detail"] and "also" in e["detail"]:
                # Legacy multi-source categories of commands are dropped; the cross-cutting 'secrets' tag stays.
                kept = [c for c in e["detail"]["also"] or [] if c in CROSS_TAGS]
                if kept:
                    e["detail"]["also"] = kept
                else:
                    e["detail"].pop("also")
        out.append(e)
    return out


class ResourceCache:
    """session_resources() memo keyed by (session, last event id, window start, window end, cwd).

    A new event changes the key, so live sessions recompute only when they move; idle ones are served from memory.
    The window start is floored to the minute by the callers, so a sliding window recomputes at most once a minute."""

    def __init__(self, size: int = 4000) -> None:
        self.size = size
        self.data: OrderedDict[tuple, list[dict]] = OrderedDict()
        self.lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, con, key: str, cutoff: str, cwd: str | None, until: str | None) -> list[dict]:
        last_id = con.execute("SELECT MAX(id) FROM events WHERE session_key = ?", (key,)).fetchone()[0]
        ck = (key, last_id, cutoff, until or "", cwd or "", CONFIG.generation)
        with self.lock:
            hit = self.data.get(ck)
            if hit is not None:
                self.data.move_to_end(ck)
                self.hits += 1
                return hit
        value = session_resources(con, key, cutoff, cwd, until)
        with self.lock:
            self.misses += 1
            self.data[ck] = value
            while len(self.data) > self.size:
                self.data.popitem(last=False)
        return value


resource_cache = ResourceCache()


def _floor_minute(ts: str) -> str:
    """Stored-format timestamp floored to the minute (cache-friendly window start)."""
    return ts[:16] + ":00.000Z" if len(ts) >= 16 else ts


def _audit(resources: list[dict], cats: dict) -> dict:
    """Compact workflow-audit flags of one session in the window (counts; 0 = not touched)."""
    def n(c: str) -> int:
        return (cats.get(c) or {}).get("n", 0)
    return {
        "instructions": n("instructions"), "state": n("state"), "vault": n("vault"),
        # Also addresses named in shell commands (curl, git clone...), which count as shell events.
        "internet": sum(t.get("n", 0) for t in resources if t.get("g") == "internet"),
        "secrets": n("secrets"),
        "writes": sum(t.get("n", 0) for t in resources if t.get("op") == "write"),
        "errors": sum(t.get("err", 0) for t in resources if t.get("ev") == "observed"),
        # Intent (tests, build, verify) whose latest run failed with no later successful run; "" otherwise.
        "failed_check": failed_check(resources),
    }


def failed_check(resources: list[dict]) -> str:
    """Latest test, build or check run of the session failed and nothing of that kind succeeded afterwards."""
    fail: dict[str, str] = {}
    ok: dict[str, str] = {}
    for t in resources:
        it = t.get("it")
        if t.get("g") != "shell" or it not in VERIFY_INTENTS:
            continue
        if t.get("err"):
            fail[it] = max(fail.get(it, ""), t.get("le") or t.get("last") or "")
            if t.get("lo"):
                ok[it] = max(ok.get(it, ""), t["lo"])
        else:
            ok[it] = max(ok.get(it, ""), t.get("last") or "")
    failed = [(ts, it) for it, ts in fail.items() if ts > ok.get(it, "")]
    return max(failed)[1] if failed else ""


def summaries(keys: list[str], recent: int = 6, minutes: int | None = None,
              since: str | None = None, until: str | None = None, with_resources: bool = True) -> list[dict]:
    """since/until (map time range) narrow the resources only; the rest stays live.
    with_resources=False (fleet poll) still returns the audit flags, computed from the resource cache."""
    if not keys:
        return []
    cutoff = iso(datetime.now(timezone.utc) - timedelta(minutes=minutes or CONFIG.live_minutes))
    res_cutoff = _floor_minute(max(cutoff, since) if since else cutoff)
    active = _active_orchestrators()
    con = _with_active(db(), active)
    try:
        marks = ",".join("?" * len(keys))
        rows = con.execute(SUMMARY_SQL + f" WHERE s.session_key IN ({marks})", keys).fetchall()
        out = []
        for r in rows:
            d = _decorate(con, r, active)
            res = resource_cache.get(con, d["session_key"], res_cutoff, d.get("cwd"), until)
            if with_resources:
                d["resources"] = res
            d["recent"] = _events(con, d["session_key"], recent)
            d["cats"] = _cats(con, d["session_key"], cutoff)
            d["audit"] = _audit(res, d["cats"])
            out.append(d)
        return out
    finally:
        con.close()


CATS_SQL = """
SELECT c, COUNT(*), MAX(ts) FROM (
    SELECT CASE WHEN kind = 'shell' THEN 'shell' ELSE category END AS c, ts FROM events WHERE session_key = ? AND ts >= ?
    UNION ALL
    SELECT j.value AS c, e.ts FROM events e, json_each(e.detail, '$.also') j
    WHERE e.session_key = ? AND e.ts >= ? AND (e.kind != 'shell' OR j.value = 'secrets') AND e.detail LIKE '%"also"%'
) GROUP BY c
"""


def _cats(con, key: str, cutoff: str) -> dict:
    """Source categories touched since cutoff, counting secondary categories of multi-source commands."""
    return {c: {"n": n, "last": last} for c, n, last in con.execute(CATS_SQL, (key, cutoff, key, cutoff))}


SUBAGENT_ACTIVE = {"running", "in_progress", "working", "starting", "queued", "pending", "active"}
SUBAGENT_ERROR = {"failed", "error"}
# A child whose transcript moved after its launch's tool_result is a background run: the result was the launch ack.
RESULT_SLACK_SECONDS = 5
# Without any observed end, a child is taken as running while its transcript moved this recently (inferred).
CHILD_HOT_SECONDS = 60
# A launch with no tool_result whose child has been silent this long is taken as ended (crash, interrupt).
CHILD_STALE_SECONDS = 30 * 60
MAX_CHILDREN = 60


def _thread_status(t: dict, now_iso: str) -> str:
    if t.get("pending_requests"):
        return "approval"
    if t.get("run_status") == "running":
        return "working"
    if str(t.get('sub_status', '')).lower() in SUBAGENT_ACTIVE:
        return "working"
    if t.get("run_status") == "failed":
        return "error"
    if not t.get("run_status") and t.get("sub_status"):
        st = str(t["sub_status"]).lower()
        if st in SUBAGENT_ERROR:
            return "error"
        if st in SUBAGENT_ACTIVE:
            return "working"
    return "idle"


def _seconds(a: str | None, b: str | None) -> float | None:
    """b - a in seconds (stored ISO timestamps)."""
    if not a or not b:
        return None
    try:
        da = datetime.fromisoformat(a.replace("Z", "+00:00"))
        db_dt = datetime.fromisoformat(b.replace("Z", "+00:00"))
        if da.tzinfo is None:
            da = da.replace(tzinfo=timezone.utc)
        if db_dt.tzinfo is None:
            db_dt = db_dt.replace(tzinfo=timezone.utc)
        return (db_dt - da).total_seconds()
    except ValueError:
        return None


LAUNCH_SQL = ("SELECT ts, {result_at}, result_chars, is_error, detail FROM events"
              " WHERE session_key = ? AND tool_use_id = ? ORDER BY id LIMIT 1")


def _lifecycle(con, child: dict, now_iso: str, thread_status: str | None = None) -> dict:
    """Status of a child agent, from the strongest evidence available:
    1. observed: the parent's tool_result for the launch (tool_use_id = child's parent_tool_use_id);
    2. observed: the child's own T3 thread status;
    3. inferred: how recently its transcript moved."""
    launch = None
    if child.get("parent_tool_use_id") and child.get("parent_session_key"):
        args = (child["parent_session_key"], child["parent_tool_use_id"])
        try:
            launch = con.execute(LAUNCH_SQL.format(result_at="result_at"), args).fetchone()
        except sqlite3.OperationalError:  # database not migrated yet (result_at arrives with the collector's init)
            launch = con.execute(LAUNCH_SQL.format(result_at="NULL AS result_at"), args).fetchone()
    last = child.get("last_at")
    out = {"launched_at": launch["ts"] if launch else child.get("started_at"), "status": "done",
           "status_evidence": "inferred", "finished_at": None, "finished_evidence": None}
    background = bool(launch and launch["detail"] and '"background": true' in launch["detail"])
    if launch is not None and launch["result_chars"] is not None and not background:
        result_at = launch["result_at"]
        moved_after = _seconds(result_at, last)
        if result_at and moved_after is not None and moved_after > RESULT_SLACK_SECONDS:
            pass  # background run: the result was only the launch ack; fall through to the weaker evidence
        else:
            out.update(status="error" if launch["is_error"] else "done", status_evidence="observed",
                       finished_at=result_at or last, finished_evidence="observed" if result_at else "inferred")
            return out
    elif launch is not None and launch["result_chars"] is None and not background:
        silent = _seconds(last, now_iso)
        if silent is None or silent < CHILD_STALE_SECONDS:
            out.update(status="running", status_evidence="observed")
            return out
        out.update(finished_at=last, finished_evidence="inferred")
        return out
    if thread_status:
        running = thread_status in ("working", "approval", "waiting")
        out.update(status="running" if running else "error" if thread_status == "error" else "done",
                   status_evidence="observed", finished_at=None if running else last,
                   finished_evidence=None if running else "inferred")
        return out
    silent = _seconds(last, now_iso)
    if silent is not None and silent < CHILD_HOT_SECONDS:
        out.update(status="running")
    else:
        out.update(finished_at=last, finished_evidence="inferred")
    return out


def _turn_start(con, key: str) -> str | None:
    """Start of the session's current turn: its latest user prompt."""
    return con.execute("SELECT MAX(ts) FROM events WHERE session_key = ? AND kind = 'prompt' AND category = 'user'",
                       (key,)).fetchone()[0]


def _child_keys(con, parent_key: str, cutoff: str) -> list[str]:
    """Children of a session in the window or in its current turn (finished ones too, never dropped by the cutoff)."""
    turn = _turn_start(con, parent_key) or cutoff
    newest = [r[0] for r in con.execute(
        "SELECT session_key FROM sessions WHERE parent_session_key = ?"
        " AND (last_at >= ? OR started_at >= ?) ORDER BY started_at DESC, session_key DESC LIMIT ?",
        (parent_key, cutoff, turn, MAX_CHILDREN))]
    return newest[::-1]  # launch order


def _waiting(threads: list[dict], children_of: dict, main_keys: dict, status_of: dict) -> dict:
    """Propagate active descendants to ancestors; a cycle alone never creates activity.

    The finite fixed point also carries the oldest observed active start through cycles.
    Thread ids take precedence over transcript rows for the same direct child.
    """
    by_id = {t['thread_id']: t for t in threads}
    edges = {tid: {} for tid in by_id}
    for t in threads:
        parent = t.get('parent_thread')
        if t.get('relation') == 'subagent' and parent in edges and parent != t['thread_id']:
            edges[parent][t['thread_id']] = None
    for tid, key in main_keys.items():
        for child in children_of.get(key, []):
            own = child.get('thread_id')
            if own in by_id:
                continue  # represented by its authoritative T3 relation, including launched threads
            if child['status'] == 'running':
                edges[tid]['session:' + child['session_key']] = child.get('launched_at') or child.get('started_at')
    active = {tid for tid, st in status_of.items() if st in ('working', 'approval')}
    starts = {tid: (by_id[tid].get('sub_started_at') or by_id[tid].get('run_started_at')
                    or by_id[tid].get('pending_since') or by_id[tid].get('created_at')) for tid in active}
    for _ in range(len(threads) + 1):
        changed = False
        for tid, children in edges.items():
            dates = [starts.get(cid) if cid in by_id else date for cid, date in children.items()
                     if cid in active or cid not in by_id]
            if not dates:
                continue
            oldest = min((d for d in dates if d), default=None)
            if tid not in active:
                active.add(tid)
                starts[tid] = oldest
                changed = True
            elif status_of[tid] not in ('working', 'approval') and oldest and (not starts.get(tid) or oldest < starts[tid]):
                starts[tid] = oldest
                changed = True
        if not changed:
            break
    result = {}
    for tid, children in edges.items():
        count = sum(cid in active or cid not in by_id for cid in children)
        if count and status_of[tid] not in ('working', 'approval'):
            status_of[tid] = 'waiting'
        result[tid] = (count, starts.get(tid))
    return result


def _fleet(minutes: int, since: str | None = None, until: str | None = None, with_resources: bool = False,
           thread: str | None = None) -> dict:
    """Open T3 threads (not settled, archived or deleted) with their live status, linked session and children[]."""
    now = datetime.now(timezone.utc)
    now_iso = iso(now)
    cutoff = iso(now - timedelta(minutes=minutes))
    day_start = iso(datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0))
    active = _active_orchestrators()
    t3_on = "t3" in active
    con = _with_active(db(), active)
    try:
        threads = [] if not t3_on else [dict(r) for r in con.execute(
            """SELECT t.*, COALESCE(t.parent_thread_id, t.delegated_from_thread,
                      (SELECT l.parent_thread FROM t3_links l WHERE l.child_thread = t.thread_id LIMIT 1),
                      (SELECT sa.parent_thread FROM t3_subagents sa WHERE sa.child_thread = t.thread_id)) AS parent_thread,
                      (SELECT sa.native_task_id FROM t3_subagents sa WHERE sa.child_thread = t.thread_id) AS native_task_id,
                      (SELECT sa.started_at FROM t3_subagents sa WHERE sa.child_thread = t.thread_id) AS sub_started_at,
                      (SELECT sa.status FROM t3_subagents sa WHERE sa.child_thread = t.thread_id) AS sub_status
               FROM t3_threads t
               WHERE COALESCE(t.archived, 0) = 0 AND t.settled_at IS NULL AND t.deleted_at IS NULL
               ORDER BY t.created_at DESC, t.thread_id""")]
        titles = dict(con.execute("SELECT thread_id, title FROM t3_threads"))
        for t in threads:
            t['parent_title'] = titles.get(t.get('parent_thread'))
            if not t.get('relation') and t.get('parent_thread'):
                t['relation'] = 'subagent' if t.get('sub_status') is not None or con.execute(
                    "SELECT 1 FROM t3_links WHERE child_thread=? AND kind='app_subagent' LIMIT 1",
                    (t['thread_id'],)).fetchone() else 'launched'
        # T3 switched off: its earlier rows stay in the database but leave the fleet, the map and the sidebar.
        projects = [] if not t3_on else [dict(r) for r in con.execute("""
            SELECT p.project_id AS id, p.title, p.pinned,
                   MAX(COALESCE(t.updated_at, t.created_at)) AS last_used_at,
                   SUM(CASE WHEN t.thread_id IS NOT NULL AND COALESCE(t.archived,0)=0
                       AND t.settled_at IS NULL AND t.deleted_at IS NULL THEN 1 ELSE 0 END) AS open_threads
            FROM t3_projects p LEFT JOIN t3_threads t ON t.project_id=p.project_id
            GROUP BY p.project_id ORDER BY last_used_at DESC, p.project_id""")]
        for p in projects:
            p['pinned'] = bool(p['pinned'])
        # thread=s:<session_key>: focus on a session with no T3 thread (CLI, desktop app, Orca or Herdr) and its subagents.
        focus_session = thread[2:] if thread and thread.startswith("s:") else None
        if focus_session:
            threads = []
        elif thread:
            keep = {thread}
            for _ in range(8):  # the focused thread and its descendants
                grown = {t["thread_id"] for t in threads if t.get("parent_thread") in keep} | keep
                if grown == keep:
                    break
                keep = grown
            threads = [t for t in threads if t["thread_id"] in keep]
        main_keys: dict[str, str] = {}
        # Resolve main threads first so provider_native subagent fallbacks can match via parent session key.
        for t in threads:
            r = con.execute(
                "SELECT s.session_key FROM t3_native n JOIN sessions s ON s.native_id = n.native_id"
                " WHERE n.thread_id = ? AND s.agent_kind = 'main' ORDER BY s.last_at DESC LIMIT 1",
                (t["thread_id"],)).fetchone()
            if r:
                main_keys[t["thread_id"]] = r[0]
        claimed_subs: set[str] = set()
        for t in threads:
            if t["thread_id"] in main_keys or not t.get("native_task_id"):
                continue
            # Subagent thread of T3: exact native task id (Claude/Codex), else parent+timestamp fallback (Antigravity call_* vs conversationId).
            r = con.execute(
                f"SELECT s.session_key FROM sessions s WHERE s.agent_kind = 'subagent' AND ({TASK_SQL}) = ?"
                " ORDER BY s.last_at DESC LIMIT 1", (t["native_task_id"],)).fetchone()
            if not r and t.get("parent_thread") in main_keys and t.get("created_at"):
                parent_key = main_keys[t["parent_thread"]]
                cands = con.execute(
                    "SELECT session_key FROM sessions WHERE agent_kind = 'subagent' AND parent_session_key = ?"
                    " AND started_at IS NOT NULL"
                    " AND ABS((julianday(started_at) - julianday(?)) * 86400) <= 30"
                    " ORDER BY ABS(julianday(started_at) - julianday(?)) ASC",
                    (parent_key, t["created_at"], t["created_at"]),
                ).fetchall()
                r = next((c for c in cands if c[0] not in claimed_subs), None)
            if r:
                main_keys[t["thread_id"]] = r[0]
                claimed_subs.add(r[0])
        thread_of = {v: k for k, v in main_keys.items()}  # session key -> its own open T3 thread
        status_of = {t["thread_id"]: _thread_status(t, now_iso) for t in threads}
        child_keys = {k: _child_keys(con, k, cutoff) for k in set(main_keys.values())}
        outside: list[str] = []
        if focus_session and con.execute("SELECT 1 FROM sessions WHERE session_key = ? AND agent_kind = 'main'",
                                         (focus_session,)).fetchone():
            outside = [focus_session]
            child_keys[focus_session] = _child_keys(con, focus_session, cutoff)
        linked = set(main_keys.values()) | {c for ks in child_keys.values() for c in ks}
        if not thread:
            # Sessions with no open T3 thread; those of settled, archived or deleted threads are gone from T3, so hidden.
            # Only sessions that ran on this machine: transcripts synced from another machine stay in the history.
            outside = [r[0] for r in con.execute(
                "SELECT s.session_key FROM sessions s WHERE s.last_at >= ? AND s.agent_kind = 'main'"
                f" AND ({ORIGIN_SQL}) = 'local'"
                f" AND NOT {ARCHIVED_SQL}"
                + (" AND NOT EXISTS (SELECT 1 FROM t3_native n JOIN t3_threads t ON t.thread_id = n.thread_id"
                   "  WHERE n.native_id = s.native_id AND (t.settled_at IS NOT NULL OR COALESCE(t.archived, 0) = 1"
                   " OR t.deleted_at IS NOT NULL))" if t3_on else "")
                + " ORDER BY s.last_at DESC LIMIT 20",
                (cutoff,)) if r[0] not in linked]
        today = dict(con.execute(
            "SELECT COALESCE(SUM(output_tokens), 0) AS output_tokens,"
            " COALESCE(SUM(input_tokens + cache_read_tokens + cache_write_tokens), 0) AS input_tokens,"
            " COUNT(*) AS responses FROM usage u WHERE u.ts >= ? AND NOT EXISTS (SELECT 1 FROM sessions s"
            f" WHERE s.session_key = u.session_key AND ({ORIGIN_SQL}) = 'remote')", (day_start,)).fetchone())
    finally:
        con.close()

    by_key = {s["session_key"]: s for s in summaries(list(linked) + outside, recent=12 if thread else 6,
                                                     minutes=minutes, since=_iso_arg(since), until=_iso_arg(until),
                                                     with_resources=with_resources)}
    con = db()
    try:
        children_of: dict[str, list[dict]] = {}
        for parent_key, keys in child_keys.items():
            kids = []
            for k in keys:
                c = by_key.get(k)
                if not c:
                    continue
                own = thread_of.get(k)
                kids.append({**c, "thread_id": own,
                             **_lifecycle(con, c, now_iso, status_of.get(own) if own else None)})
            children_of[parent_key] = kids
        own_keys = list(set(main_keys.values()) | set(outside))
        compact_events = compaction.latest_events(con, own_keys, compaction.recent_since(now))
        forecast_groups = compaction_forecast.forecaster.refresh(con)
        last_response = dict(con.execute(
            f"SELECT session_key, MAX(ts) FROM usage WHERE session_key IN ({','.join('?' * len(own_keys))})"
            " GROUP BY session_key", own_keys)) if own_keys else {}
    finally:
        con.close()

    def forecast_of(s: dict | None, notice: dict | None) -> dict | None:
        done = notice.get("completed_at") if notice and notice.get("state") == "done" else None
        return compaction_forecast.for_session(forecast_groups, s, last_response.get(s["session_key"]) if s else None, done)

    waiting = _waiting(threads, children_of, main_keys, status_of)
    for kids in children_of.values():
        for c in kids:
            if status_of.get(c.get('thread_id')) == 'waiting':
                c.update(status='running', status_evidence='observed', finished_at=None, finished_evidence=None)
    out = []
    for t in threads:
        snoozed = bool(t.get("snoozed_until") and t["snoozed_until"] > now_iso)
        status = status_of[t["thread_id"]]
        key = main_keys.get(t["thread_id"])
        s = by_key.get(key) if key else None
        since_ts = t.get("pending_since") if status == "approval" else (
            t.get("run_started_at") if status == "working" else (s or {}).get("last_at") or t.get("updated_at"))
        if status == 'waiting':
            since_ts = waiting[t['thread_id']][1]
        # Only a running turn compacts: a thread that waits on a subagent, or a stale T3 row, is not compacting.
        notice = compaction.notice(t, compact_events.get(key) if key else None, now, status == "working")
        out.append({
            "thread_id": t["thread_id"], "title": t.get("title") or "",
            "project": t.get("project_title") or "—", "provider_instance": t.get("provider_instance"),
            "parent_thread": t.get("parent_thread"), "status": status, "status_since": since_ts,
            "parent_title": t.get("parent_title"), "relation": t.get("relation"), "project_id": t.get("project_id"),
            "waiting_on": waiting[t['thread_id']][0],
            "pending_kind": t.get("pending_kind"), "snoozed": snoozed, "updated_at": t.get("updated_at"),
            "created_at": t.get("created_at"), "max_context_tokens": t.get("max_context_tokens"),
            "session": s, "is_subagent": bool(t.get("native_task_id")),
            "children": children_of.get(key, []) if key and not t.get("native_task_id") else [],
            "compaction": notice, "compaction_forecast": forecast_of(s, notice),
        })
    outside_out = []
    for k in outside:
        if k in by_key:
            notice = compaction.notice(None, compact_events.get(k), now)
            outside_out.append({**by_key[k], "compaction": notice, "compaction_forecast": forecast_of(by_key[k], notice),
                                "children": children_of.get(k, [])})
    local_projects: dict[str, dict] = {}
    project_by_id = {p["id"]: p for p in projects}
    for session in outside_out:
        pid = session["project_id"]
        project = project_by_id.get(pid)
        if project is None:
            project = local_projects.setdefault(pid, {"id": pid, "title": session["project"], "pinned": False,
                                                      "last_used_at": None, "open_threads": 0,
                                                      "evidence": "inferred", "source": "local"})
        project["local_sessions"] = project.get("local_sessions", 0) + 1
        project["last_used_at"] = max(project["last_used_at"] or "", session.get("last_at") or "") or None
    projects.extend(local_projects.values())
    empty_state = {"reason": "no_active_sessions", "sources": _fleet_sources()} if not out and not outside_out else None
    return {"now": now_iso, "minutes": minutes, "today": today, "agents": out, "projects": projects,
            "outside": outside_out, "empty_state": empty_state}


@app.get("/api/agents")
def agents(minutes: int = Query(default=30, ge=1, le=24 * 60)):
    """Fleet poll (every few seconds): threads, status, children[] and audit flags, without resource lists."""
    return _fleet(minutes)


@app.get("/api/map")
def resource_map(minutes: int = Query(default=30, ge=1, le=24 * 60), since: str | None = None,
                 until: str | None = None, thread: Annotated[str | None, Query(max_length=300)] = None):
    """Map topology on demand: the fleet with each session's resources (cached per session and last event).
    thread=<id>: focus on one thread and its descendants, with longer recent-event lists for the inspector;
    thread=s:<session_key>: the same for a session with no T3 thread, with its subagents."""
    return _fleet(minutes, since, until, with_resources=True, thread=thread)


# ---------------------------------------------------------------- REST
ACTIVITY_CLASS = """CASE
    WHEN kind = 'file_write' THEN 'write'
    WHEN kind IN ('file_read', 'file_search', 'web_search', 'web_fetch', 'instructions', 'skill') THEN 'read'
    WHEN kind IN ('shell', 'mcp', 'subagent', 'delegation', 'agent_message', 'hook') THEN 'run'
    ELSE NULL END"""


@app.get("/api/activity")
def activity(minutes: int = Query(default=30, ge=1, le=24 * 60), k: list[str] = Query(default=[], max_length=200), buckets: int = Query(default=60, ge=10, le=240)):
    """Activity of the given sessions over the window, in equal buckets: reads, writes, runs and errors (map V3)."""
    end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=minutes)
    step = minutes * 60 / buckets
    out = [{"t": iso(start + timedelta(seconds=i * step)), "read": 0, "write": 0, "run": 0, "err": 0} for i in range(buckets)]
    if not k:
        return {"start": iso(start), "end": iso(end), "step": step, "buckets": out}
    con = db()
    try:
        marks = ",".join("?" * len(k))
        rows = con.execute(f"""
            SELECT CAST((julianday(ts) - julianday(?)) * 86400 / ? AS INTEGER) AS b, {ACTIVITY_CLASS} AS c,
                   COUNT(*), SUM(CASE WHEN is_error OR json_extract(detail, '$.exit_code') != 0 THEN 1 ELSE 0 END)
            FROM events WHERE session_key IN ({marks}) AND ts >= ? GROUP BY b, c""",
            (iso(start), step, *k, iso(start))).fetchall()
    finally:
        con.close()
    for b, c, n, err in rows:
        if c and 0 <= b < buckets:
            out[b][c] += n
            out[b]["err"] += err or 0
    return {"start": iso(start), "end": iso(end), "step": step, "buckets": out}


def _cycle_age() -> float | None:
    if collector and collector.last_cycle_mono:
        return round(time.monotonic() - collector.last_cycle_mono, 1)
    return None


@app.get("/healthz")
def healthz():
    """Open liveness probe: no sensitive data, only the collector phase and last-cycle age."""
    age = _cycle_age()
    phase = collector.status.get("phase") if collector else None
    ok = phase in ("starting", "importing") or (age is not None and age < 120)
    return {"status": "ok" if ok else "degraded", "version": __version__, "collector": {"phase": phase, "cycle_age": age}}


@app.get("/api/config")
def public_config():
    """Read-only view of the active configuration the UI needs (profiles, visibility flags)."""
    from .discovery import discover_agents
    cfg = saved_config(CONFIG)  # the UI asks right after saving: a stale answer would reopen the setup wizard
    profiles = [{"id": a.id, "driver": a.driver, "label": a.label, "color": a.color or None, "source": a.source,
                 "enabled": a.enabled, "scope": a.scope} for a in discover_agents(cfg)]
    return {"profiles": profiles, "client_mode": cfg.client_mode, "secrets_visible": cfg.secrets_visible,
            "state_files": cfg.state_files, "has_vault": bool(cfg.vault_roots),
            "config_file": bool(cfg.loaded_from), "auth": bool(security.access_token())}


@app.get("/api/settings")
def get_settings():
    """Setup / Settings view: discovered agents, vault folders, secrets visibility, whether config.json exists."""
    return settings.view(saved_config(CONFIG))


@app.put("/api/settings", dependencies=[Depends(security.require_write_guard)])
def put_settings(body: settings.SettingsIn):
    """Edit agent pins, vault folders and secrets visibility in config.json (Host + Origin guarded).
    The collector reloads the file on its next cycle; classification rules apply to new events."""
    try:
        out = settings.save(CONFIG.data_dir, body, CONFIG)
    except settings.QuotaConsentError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (OSError, ValueError, TypeError) as exc:
        log.exception("config.json not written")
        raise HTTPException(500, "config.json not written") from exc
    if body.quota_commands_consent is not None:
        from .quota_commands import command_manager
        command_manager(CONFIG).clear_disabled()
    if body.orchestrators is not None:
        # Read on every fleet request: applied at once so T3 leaves (or returns to) the fleet without the ~10 s reload.
        fresh = load_config(CONFIG.data_dir, discover=False)
        CONFIG.orchestrators_mode, CONFIG.orchestrators_enabled = fresh.orchestrators_mode, fresh.orchestrators_enabled
    if body.fx is not None:
        # Only read by the cost view: applied at once instead of waiting for the collector's reload (up to ~10 s).
        fresh = load_config(CONFIG.data_dir, discover=False)
        CONFIG.fx_usd_per_eur, CONFIG.fx_date, CONFIG.fx_auto_update = fresh.fx_usd_per_eur, fresh.fx_date, fresh.fx_auto_update
        if CONFIG.fx_auto_update:
            fx_updater.kick()  # checked in its own thread; this request never waits for the download
    return out


@app.get("/api/status")
def status():
    con = db()
    try:
        counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("sessions", "events", "usage")}
    finally:
        con.close()
    st = None
    if collector:
        st = dict(collector.status)
        st["cycle_age"] = _cycle_age()
    return {"collector": st, "counts": counts,
            "resource_cache": {"size": len(resource_cache.data), "hits": resource_cache.hits, "misses": resource_cache.misses},
            "client_mode": CONFIG.client_mode,
            "t3_backends": t3_backends.status_view(CONFIG.t3_dir) if orchestrators.enabled(CONFIG, "t3") else [],
            "orchestrators": orchestrators.view(CONFIG),
            "now": iso(datetime.now(timezone.utc))}


@app.get("/api/live")
def live(minutes: int = Query(default=CONFIG.live_minutes, ge=1, le=24 * 60)):
    cutoff = iso(datetime.now(timezone.utc) - timedelta(minutes=minutes))
    con = db()
    try:
        keys = [r[0] for r in con.execute(
            "SELECT session_key FROM sessions WHERE last_at >= ? ORDER BY last_at DESC LIMIT 60", (cutoff,))]
    finally:
        con.close()
    return {"now": iso(datetime.now(timezone.utc)), "minutes": minutes, "sessions": summaries(keys, recent=8, minutes=minutes)}


def history_day_bounds(value: str) -> tuple[str, str]:
    try:
        day = date.fromisoformat(value)
        next_day = day + timedelta(days=1)
    except (ValueError, OverflowError):
        raise HTTPException(400, "invalid day") from None
    return (periods.iso(periods.local_midnight_utc(day, periods.system_offset)),
            periods.iso(periods.local_midnight_utc(next_day, periods.system_offset)))


@app.get("/api/sessions")
def sessions(limit: Annotated[int, Query(ge=1, le=500)] = 100,
             offset: Annotated[int, Query(ge=0)] = 0, provider: str | None = None, scope: str | None = None,
             q: str | None = None, kind: str | None = None, day: str | None = None,
             origin: str | None = None):
    where, args = [], []
    for cond, value in ((f"({ORIGIN_SQL}) = ?", origin if origin in ("local", "remote", "unknown") else None),
                        ("s.provider = ?", provider), ("s.scope = ?", scope), ("s.agent_kind = ?", kind)):
        if value:
            where.append(cond)
            args.append(value)
    if day:
        start, end = history_day_bounds(day)
        where.append("s.last_at >= ? AND s.last_at < ?")
        args += [start, end]
    if q:
        where.append("(s.project_label LIKE ? OR s.title LIKE ? OR th.title LIKE ? OR s.session_key LIKE ?)")
        args += [f"%{q}%"] * 4
    sql = SUMMARY_SQL + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY s.last_at DESC LIMIT ? OFFSET ?"
    active = _active_orchestrators()
    con = _with_active(db(), active)
    try:
        rows = con.execute(sql, args + [limit, offset]).fetchall()
        return {"sessions": [_decorate(con, r, active) for r in rows]}
    finally:
        con.close()


@app.get("/api/sessions/{key:path}")
def session_detail(key: str, limit: Annotated[int, Query(ge=1, le=10000)] = 3000):
    active = _active_orchestrators()
    con = _with_active(db(), active)
    try:
        row = con.execute(SUMMARY_SQL + " WHERE s.session_key = ?", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "session not found")
        s = _decorate(con, row, active)
        events = _events(con, key, limit, newest=False)
        usage = [dict(r) for r in con.execute(
            "SELECT ts, model, input_tokens, cache_read_tokens, cache_write_tokens, output_tokens, reasoning_tokens,"
            " context_tokens FROM usage WHERE session_key = ? ORDER BY ts", (key,))]
        kids = con.execute(SUMMARY_SQL + " WHERE s.parent_session_key = ? ORDER BY s.started_at", (key,)).fetchall()
        now_iso = iso(datetime.now(timezone.utc))
        children = [{**(d := _decorate(con, r, active)), **_lifecycle(con, d, now_iso)} for r in kids]
        if s.get("t3_thread_id"):
            for r in con.execute(
                    SUMMARY_SQL + " WHERE s.agent_kind = 'main' AND (th.delegated_from_thread = ? OR th.thread_id IN"
                    " (SELECT child_thread FROM t3_links WHERE parent_thread = ?)) ORDER BY s.started_at",
                    (s["t3_thread_id"], s["t3_thread_id"])):
                d = _decorate(con, r, active)
                if d["session_key"] not in {c["session_key"] for c in children}:
                    children.append(d)
        for item in [s, *children]:
            item["resources"] = resource_cache.get(con, item["session_key"], "", item.get("cwd"), None)
        breakdown: dict[str, dict] = {}
        for e in events:
            b = breakdown.setdefault(e["category"], {"events": 0, "result_chars": 0, "est_tokens": 0})
            b["events"] += 1
            b["result_chars"] += e.get("result_chars") or 0
            b["est_tokens"] += e.get("est_tokens") or 0
        for e in events:
            for extra in (e.get("detail") or {}).get("also") or []:
                b = breakdown.setdefault(extra, {"events": 0, "result_chars": 0, "est_tokens": 0})
                b["events"] += 1
        for b in breakdown.values():
            b["result_est_tokens"] = b["result_chars"] // 4
        instructions = [e for e in events if e["kind"] == "instructions"]
        return {"session": s, "events": events, "usage": usage, "children": children, "breakdown": breakdown,
                "instructions_est_tokens": sum(e.get("est_tokens") or 0 for e in instructions)}
    finally:
        con.close()


def _cache_hit_rate(inp: int, cache_read: int, cache_write: int) -> float | None:
    total = (inp or 0) + (cache_read or 0) + (cache_write or 0)
    return round(cache_read / total, 4) if total > 0 else None


@app.get("/api/stats")
def stats(days: int = Query(default=14, ge=1, le=90), origin: str | None = None,
          period: Annotated[str | None, Query(pattern="^all$")] = None):
    """Usage over the last `days` local days, or the whole history with `period=all` (then `days` is ignored).
    Chart buckets: per day up to 31 days, per week (Monday) beyond, per month for a whole history over ~6 months."""
    return stats_payload(days, origin, whole=period == "all")


STAT_SUMS = stats_rollup.U_SUMS

# Per session: what the stats group by (profile, provider, project) and where it ran.
STATS_SESSIONS_SQL = f"""
SELECT s.session_key, s.profile, s.provider,
       COALESCE(CASE WHEN orchestrator_on('t3') THEN th.project_title END, s.project_label, '—') AS project,
       {ORIGIN_SQL} AS origin
FROM sessions s
LEFT JOIN t3_native n ON n.native_id = s.native_id
LEFT JOIN t3_threads th ON th.thread_id = n.thread_id
"""


N_SUMS = len(STAT_SUMS)


def _add(acc: list, row: tuple) -> None:
    """Add the sums of a grouped usage row into a running total (list, in STAT_SUMS order)."""
    for i in range(N_SUMS):
        acc[i] += row[stats_rollup.U_RESP + i]


def _sums(acc: list) -> dict:
    return dict(zip(STAT_SUMS, acc))


def stats_payload(days: int, origin: str | None, whole: bool = False, offset=periods.system_offset,
                  now: datetime | None = None) -> dict:
    """Usage rows grouped by (session, model, local day, context band) and events by (session, day, category),
    added up here by provider, project, model and chart bucket. The whole history reuses the cached closed days."""
    now_utc = now or datetime.now(timezone.utc)
    today = periods.local_day(now_utc, offset)
    origin = origin if origin in ("local", "remote", "unknown") else None
    rates = pricing.load(CONFIG)
    con = db()
    try:
        if whole:
            firsts = [con.execute(f"SELECT MIN(ts) FROM {t}").fetchone()[0] for t in ("usage", "events")]
            first = min((f for f in firsts if f), default=None)
            first_dt = datetime.fromisoformat(first.replace("Z", "+00:00")) if first else now_utc
            since_day = min(today, periods.local_day(first_dt, offset))
        else:
            since_day = today - timedelta(days=days - 1)
        span = (today - since_day).days + 1
        kind = periods.bucket_kind(span, whole)
        segments = periods.transitions(periods.local_midnight_utc(since_day, offset),
                                       now_utc + timedelta(days=1), offset)
        day_u = periods.local_day_sql("u.ts", segments)
        day_e = periods.local_day_sql("e.ts", segments)
        band_sql = pricing.band_sql("u.context_tokens", pricing.tier_bounds(rates))
        since_iso = iso(periods.local_midnight_utc(since_day, offset))
        cutoff = iso(periods.local_midnight_utc(today, offset))
        cached = stats_rollup.HISTORY.rows(con, str(CONFIG.db_path), cutoff, segments, day_u, day_e, band_sql,
                                           build=whole)
        if cached is not None:  # closed days from the cache (filtered to the range), today scanned fresh
            first = since_day.isoformat()
            old_u = cached[0] if whole else [r for r in cached[0] if r[stats_rollup.U_DAY] >= first]
            old_e = cached[1] if whole else [r for r in cached[1] if r[1] >= first]
            new_u, new_e = stats_rollup.scan(con, cutoff, None, day_u, day_e, band_sql)
            usage_rows, event_rows = [*old_u, *new_u], [*old_e, *new_e]
        else:
            usage_rows, event_rows = stats_rollup.scan(con, since_iso, None, day_u, day_e, band_sql)
        sess = {r["session_key"]: r for r in con.execute(STATS_SESSIONS_SQL)}
    finally:
        con.close()

    def keep(key: str):
        s = sess.get(key)
        return s if s is not None and (not origin or s["origin"] == origin) else None

    daily: dict[tuple, list] = {}
    series: dict[tuple, list] = {}
    prov: dict[tuple, list] = {}
    proj: dict[str, list] = {}
    models: dict[tuple, list] = {}
    prov_sessions: dict[tuple, set] = {}
    proj_sessions: dict[str, set] = {}
    all_sessions: set[str] = set()
    starts: dict[str, str] = {}
    zero = [0] * N_SUMS
    for r in usage_rows:
        key = r[stats_rollup.U_SESSION]
        s = keep(key)
        if s is None:
            continue  # usage of an unknown session is left out, as a JOIN on sessions would
        day, profile, provider, project = r[stats_rollup.U_DAY], s["profile"], s["provider"], s["project"]
        start = starts.get(day)
        if start is None:
            start = starts[day] = periods.bucket_start(date.fromisoformat(day), kind).isoformat()
        all_sessions.add(key)
        for acc in (daily.setdefault((day, profile), zero[:]), series.setdefault((start, profile), zero[:]),
                    prov.setdefault((profile, provider), zero[:]), proj.setdefault(project, zero[:]),
                    models.setdefault((r[stats_rollup.U_MODEL], provider, r[stats_rollup.U_BAND]), zero[:])):
            _add(acc, r)
        prov_sessions.setdefault((profile, provider), set()).add(key)
        proj_sessions.setdefault(project, set()).add(key)

    by_provider = []
    for (profile, provider), acc in sorted(prov.items(), key=lambda x: -x[1][STAT_SUMS.index("output_tokens")]):
        d = {"profile": profile, "provider": provider, **_sums(acc), "sessions": len(prov_sessions[(profile, provider)])}
        d["label"] = CONFIG.profile_label.get(profile or "") or PROVIDER_LABEL.get(profile or "", profile or "")
        d["cache_hit_rate"] = _cache_hit_rate(d["input_tokens"], d["cache_read_tokens"], d["cache_write_tokens"])
        by_provider.append(d)
    by_project = []
    for project, acc in sorted(proj.items(), key=lambda x: -x[1][STAT_SUMS.index("output_tokens")])[:15]:
        d = {"project": project, **_sums(acc), "sessions": len(proj_sessions[project])}
        d.pop("reasoning_tokens")
        d["input_total"] = d["input_tokens"] + d["cache_read_tokens"] + d["cache_write_tokens"]
        d["cache_hit_rate"] = _cache_hit_rate(d["input_tokens"], d["cache_read_tokens"], d["cache_write_tokens"])
        by_project.append(d)
    n_cat: dict[str, int] = {}
    for key, _day, category, n in event_rows:
        if not origin or keep(key) is not None:
            n_cat[category] = n_cat.get(category, 0) + n
    cats = sorted(({"category": c, "n": n} for c, n in n_cat.items()), key=lambda c: -c["n"])

    t = {k: sum(p[k] for p in by_provider) for k in STAT_SUMS}
    totals = {
        "sessions": len(all_sessions),
        "responses": t["responses"],
        "events": sum(n_cat.values()),
        "input_tokens": t["input_tokens"],
        "cache_read_tokens": t["cache_read_tokens"],
        "cache_write_tokens": t["cache_write_tokens"],
        "input_total": t["input_tokens"] + t["cache_read_tokens"] + t["cache_write_tokens"],
        "output_tokens": t["output_tokens"],
        "reasoning_tokens": t["reasoning_tokens"],
        "cache_hit_rate": _cache_hit_rate(t["input_tokens"], t["cache_read_tokens"], t["cache_write_tokens"]),
    }
    return {"since": since_day.isoformat(), "until": today.isoformat(), "days": span,
            "period": "all" if whole else "days", "origin": origin or "", "totals": totals,
            "by_provider": by_provider, "by_project": by_project,
            # Per local day (kept for older clients); only for day ranges, the whole history uses `series`.
            "tokens": [] if whole else [{"day": d, "profile": p, **_sums(acc)}
                                        for (d, p), acc in sorted(daily.items(), key=lambda x: (x[0][0], x[0][1] or ""))],
            "bucket": kind, "buckets": periods.buckets(since_day, today, kind, clip_start=not whole),
            "series": [{"bucket": b, "profile": p, **_sums(acc)}
                       for (b, p), acc in sorted(series.items(), key=lambda x: (x[0][0], x[0][1] or ""))],
            "categories": cats, "fx": fx.current(CONFIG), **pricing.summarize([{"model": m, "provider": pv, "band": b, **_sums(acc)} for (m, pv, b), acc in models.items()],
                                                  rates)}


def warm_stats() -> None:
    """Fill the whole-history cache in the background at startup, so the first «All» does not pay for it."""
    try:
        stats_payload(14, None, whole=True)
    except Exception:
        log.info("whole-history stats warm-up skipped", exc_info=True)


@app.get("/api/quota")
def quota_view():
    """Quota from local caches; stale active accounts may schedule optional zero-token CLI commands."""
    return quota.collect(CONFIG)


# ---------------------------------------------------------------- WebSocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    hub.clients.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.discard(ws)


# ---------------------------------------------------------------- static UI
if FRONTEND is not None:
    mount_frontend(app, FRONTEND)
