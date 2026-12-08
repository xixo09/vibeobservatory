"""Compaction forecast: how close a session is to the context size at which its agent usually auto-compacts.

The level is learnt from past automatic compactions in the transcripts (events kind='compaction', trigger 'auto'),
grouped by provider + profile + model + context window, and compared with the session's current context (prompt size
of its last response). It is an estimate (evidence 'inferred'): the real threshold depends on the client version and
its configuration, which is why only recent, mutually consistent samples count.

Why these choices (measured on real local data, Claude Code with a 1M window):
- Sample value: the context of the last response before the compaction, not `pre_tokens`. It is the same quantity the
  forecast compares against (session_stats.current_context); `pre_tokens` adds the pending turn and runs a little
  higher. `pre_tokens` is only the fallback when there is no usage row close enough.
- Automatic compactions of one setup cluster tightly (within a few percent), while older client versions or other
  settings compacted anywhere in a range several times wider. So the estimate takes the newest samples, anchors on the
  median of the newest three and keeps those within TOLERANCE of it: a recent change of threshold wins as soon as three
  compactions agree, and a lone outlier is ignored. With fewer than MIN_SAMPLES consistent samples there is no estimate.
- An agent only compacts between turns: inside one long tool-using turn the context can grow well past the level and
  compact later (or never, if the session ends). Beyond PAST_RATIO the forecast says 'past', not 'imminent'.
- Thresholds on ratio = current / level: one response adds about 1 % of such a level at the median and about 5 % at
  the 99th percentile, so IMMINENT_RATIO (0.95) means the next response or two may trigger it and NEAR_RATIO (0.85)
  gives a few minutes of an active agentic run. PAST_RATIO (1.05) sits just outside the spread of observed levels.

T3 compaction rows (t3_threads.compact_*) are not used for learning: they have no trigger (manual and automatic look
the same), keep only the latest one per thread and repeat what the transcript already records.
"""
from __future__ import annotations

import json
import statistics
import threading
import time
from datetime import datetime, timedelta, timezone

NEAR_RATIO = 0.85
IMMINENT_RATIO = 0.95
PAST_RATIO = 1.05
# Samples within this fraction of the anchor (median of the newest three) count as the same threshold.
TOLERANCE = 0.08
MIN_SAMPLES = 3
# Newest samples per group considered (recent ones describe the current client version and settings).
MAX_RECENT = 8
# Older compactions are not loaded at all.
MAX_AGE_DAYS = 60
# Same compaction twice (a transcript copied into a resumed or forked session, or two lines for one compaction).
MATCH_SECONDS = 180
# The last usage row stands for the level only if it is this close to pre_tokens (else pre_tokens is used).
LAST_USAGE_MIN = 0.8
# Learnt groups are reloaded at most this often (the fleet poll asks every few seconds).
CACHE_SECONDS = 600

SAMPLES_SQL = """
SELECT e.session_key, e.ts, e.detail, s.provider, s.profile, s.model AS session_model,
       COALESCE(n.max_context_tokens, s.max_context_tokens, th.max_context_tokens) AS window,
       (SELECT u.context_tokens FROM usage u WHERE u.session_key = e.session_key AND u.ts <= e.ts
        ORDER BY u.ts DESC LIMIT 1) AS last_context,
       (SELECT u.model FROM usage u WHERE u.session_key = e.session_key AND u.ts <= e.ts
        ORDER BY u.ts DESC LIMIT 1) AS last_model
FROM events e
JOIN sessions s ON s.session_key = e.session_key
LEFT JOIN t3_native n ON n.native_id = s.native_id
LEFT JOIN t3_threads th ON th.thread_id = n.thread_id
WHERE e.kind = 'compaction' AND e.ts >= ?
ORDER BY e.ts
"""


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


def load_samples(con, now: datetime | None = None) -> list[dict]:
    """Automatic compactions of the last MAX_AGE_DAYS, oldest first, duplicates removed."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=MAX_AGE_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    raw = []
    for r in con.execute(SAMPLES_SQL, (since,)):
        try:
            detail = json.loads(r["detail"]) if r["detail"] else {}
        except ValueError:
            detail = {}
        if detail.get("trigger") != "auto":
            continue  # manual (/compact) or unknown: says nothing about the automatic threshold
        pre = _int(detail.get("pre_tokens"))
        last = _int(r["last_context"])
        if pre and last and LAST_USAGE_MIN * pre <= last <= pre:
            level = last
        else:
            level = pre or last
        at = _dt(r["ts"])
        if not level or not at:
            continue
        raw.append({"session_key": r["session_key"], "ts": r["ts"], "at": at, "provider": r["provider"],
                    "profile": r["profile"], "model": r["last_model"] or r["session_model"],
                    "window": _int(r["window"]), "level": level, "pre": pre})
    return dedupe(raw)


def dedupe(samples: list[dict]) -> list[dict]:
    """One sample per compaction: two within MATCH_SECONDS are the same if they share the session or pre_tokens."""
    out: list[dict] = []
    for s in sorted(samples, key=lambda x: x["at"]):
        twin = False
        for k in reversed(out):
            if (s["at"] - k["at"]).total_seconds() > MATCH_SECONDS:
                break
            if k["session_key"] == s["session_key"] or (s["pre"] and k["pre"] == s["pre"]):
                twin = True
                break
        if not twin:
            out.append(s)
    return out


def _level(levels: list[int]) -> tuple[int, int] | None:
    """(level, samples) from newest-first levels of one group, or None when there is no consistent recent threshold."""
    recent = levels[:MAX_RECENT]
    if len(recent) < MIN_SAMPLES:
        return None
    anchor = statistics.median(recent[:3])
    kept = [x for x in recent if abs(x - anchor) <= TOLERANCE * anchor]
    if len(kept) < MIN_SAMPLES:
        return None
    return int(statistics.median(kept)), len(kept)


def group_keys(provider, profile, model, window) -> list[tuple[str, tuple]]:
    """Groups from narrowest to broadest. A known window is always part of the key, so two windows of one model never
    mix. An unknown window (Claude outside T3 does not report it) falls back last to all samples of the model, which
    build() only accepts when they show a single known window."""
    keys = [("profile", (provider, profile, model, window)), ("model", (provider, model, window))]
    if window is None:
        keys.append(("any_window", (provider, model, "*")))
    return keys


def _sample_keys(s: dict) -> list[tuple]:
    keys = [key for _, key in group_keys(s["provider"], s["profile"], s["model"], s["window"])]
    return keys if s["window"] is None else keys + [(s["provider"], s["model"], "*")]


def build(samples: list[dict]) -> dict[tuple, tuple[int, int]]:
    """Estimated (level, samples) for every group with a consistent recent threshold."""
    groups: dict[tuple, list[int]] = {}
    windows: dict[tuple, set] = {}
    for s in sorted(samples, key=lambda x: x["at"], reverse=True):
        for key in _sample_keys(s):
            groups.setdefault(key, []).append(s["level"])
            if s["window"] is not None:
                windows.setdefault(key, set()).add(s["window"])
    out = {}
    for key, levels in groups.items():
        if key[-1] == "*" and len(windows.get(key, ())) > 1:
            continue  # the model runs with several windows: an unknown one cannot be told apart
        est = _level(levels)
        if est:
            out[key] = est
    return out


def estimate(groups: dict, provider, profile, model, window) -> dict | None:
    """{level, samples, basis} from the narrowest group that has an estimate, else None."""
    if not provider or not model:
        return None
    for basis, key in group_keys(provider, profile, model, window):
        if key in groups:
            level, n = groups[key]
            return {"level": level, "samples": n, "basis": basis}
    return None


def forecast(est: dict | None, current) -> dict | None:
    """The compaction_forecast field: None without an estimate or a current context."""
    current = _int(current)
    if not est or not current or current <= 0:
        return None
    level = est["level"]
    ratio = current / level
    if ratio > PAST_RATIO:
        state = "past"  # already beyond the usual level without compacting (long turn or another setting)
    elif ratio >= IMMINENT_RATIO:
        state = "imminent"
    elif ratio >= NEAR_RATIO:
        state = "near"
    else:
        state = "far"
    return {"level": level, "current": current, "remaining": max(level - current, 0), "ratio": round(ratio, 3),
            "state": state, "samples": est["samples"], "basis": est["basis"], "evidence": "inferred"}


class Forecaster:
    """Learnt groups cached for CACHE_SECONDS; for_session() is then a dictionary lookup."""

    def __init__(self, ttl: float = CACHE_SECONDS) -> None:
        self.ttl = ttl
        self.lock = threading.Lock()
        self.groups: dict = {}
        self.loaded = 0.0

    def refresh(self, con, force: bool = False) -> dict:
        with self.lock:
            if force or not self.loaded or time.monotonic() - self.loaded >= self.ttl:
                self.groups = build(load_samples(con))
                self.loaded = time.monotonic()
            return self.groups

    def clear(self) -> None:
        with self.lock:
            self.groups, self.loaded = {}, 0.0


def for_session(groups: dict, s: dict | None, last_response: str | None = None,
                compacted_at: str | None = None) -> dict | None:
    """Forecast for a session summary. A compaction newer than its last response (compacted_at > last_response) makes
    current_context a pre-compaction value, so there is no forecast until the next response."""
    if not s:
        return None
    done, last = _dt(compacted_at), _dt(last_response)
    if done and (not last or done > last):
        return None
    est = estimate(groups, s.get("provider"), s.get("profile"), s.get("model"), _int(s.get("max_context_tokens")))
    return forecast(est, s.get("current_context"))


forecaster = Forecaster()
