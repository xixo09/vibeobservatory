"""Context compaction notices: T3 reports it while it runs, the transcript (JSONL) once it is done.

Both sources may see the same compaction; they are merged into one notice per thread or session.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

# A finished compaction stays on the card and in the feed for this long (the UI may show it for less).
RECENT_MINUTES = 60
# Same compaction seen by T3 and by the transcript: ends within this many seconds of each other.
MATCH_SECONDS = 180
# A T3 item still "running" after this long is stale (T3 closed without updating it): ignored.
STALE_MINUTES = 30
DONE = "completed"
ENDED = {"completed", "failed", "cancelled", "interrupted"}


def _dt(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def latest_events(con, keys: list[str], since: str) -> dict[str, dict]:
    """Newest transcript compaction per session since `since` (ix_events_session_ts)."""
    out: dict[str, dict] = {}
    for key in keys:
        r = con.execute("SELECT ts, source_ref, detail FROM events WHERE session_key = ? AND ts >= ? AND kind = 'compaction'"
                        " ORDER BY ts DESC LIMIT 1", (key, since)).fetchone()
        if r:
            try:
                detail = json.loads(r["detail"]) if r["detail"] else {}
            except ValueError:
                detail = {}
            out[key] = {"ts": r["ts"], "ref": r["source_ref"], "pre": _int(detail.get("pre_tokens")),
                        "post": _int(detail.get("post_tokens"))}
    return out


def notice(t3: dict | None, ev: dict | None, now: datetime, thread_running: bool = True) -> dict | None:
    """One notice from the T3 columns (compact_*) and the newest transcript event, or None when nothing is recent.

    state 'running' only comes from T3 (an item not yet ended); 'done' from either source. Both are observed facts;
    pairing the two sources by time is what lets the UI show one notice instead of two.
    """
    recent = now - timedelta(minutes=RECENT_MINUTES)
    item = None
    if t3 and t3.get("compact_id"):
        status = str(t3.get("compact_status") or "")
        started = _dt(t3.get("compact_started_at"))
        if status not in ENDED:
            if thread_running and started and started >= now - timedelta(minutes=STALE_MINUTES):
                item = {"id": t3["compact_id"], "state": "running", "started_at": t3.get("compact_started_at"),
                        "completed_at": None, "before": _int(t3.get("compact_before")), "after": None}
        elif status == DONE:
            done = _dt(t3.get("compact_completed_at")) or started
            if done and done >= recent:
                item = {"id": t3["compact_id"], "state": "done", "started_at": t3.get("compact_started_at"),
                        "completed_at": t3.get("compact_completed_at") or t3.get("compact_started_at"),
                        "before": _int(t3.get("compact_before")), "after": _int(t3.get("compact_after"))}
    if item:
        item["sources"] = ["t3"]
    ev_at = _dt(ev["ts"]) if ev else None
    if ev and ev_at and ev_at >= recent:
        if item:
            started = _dt(item["started_at"])
            end = _dt(item["completed_at"]) if item["completed_at"] else None
            same = (abs((end - ev_at).total_seconds()) <= MATCH_SECONDS if end
                    else bool(started and ev_at >= started - timedelta(seconds=MATCH_SECONDS)))
            if same:
                # The transcript already has it done (T3 may lag): one notice, numbers from whichever has them.
                item.update(state="done", completed_at=item["completed_at"] or ev["ts"],
                            before=item["before"] or ev["pre"], after=item["after"] or ev["post"],
                            sources=["t3", "jsonl"])
                return {**item, "evidence": "observed"}
            if end and end >= ev_at:
                return {**item, "evidence": "observed"}
            if item["state"] == "running" and not end:
                return {**item, "evidence": "observed"}
        return {"id": ev["ref"], "state": "done", "started_at": None, "completed_at": ev["ts"],
                "before": ev["pre"], "after": ev["post"], "sources": ["jsonl"], "evidence": "observed"}
    return {**item, "evidence": "observed"} if item else None


def recent_since(now: datetime) -> str:
    return (now - timedelta(minutes=RECENT_MINUTES)).strftime("%Y-%m-%dT%H:%M:%S")
