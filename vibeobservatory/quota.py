"""Subscription quota per account, read-only, without network or tokens.

Accounts are the agent accounts the app already knows (T3 provider instances and configured profiles), with the
name and colour the rest of the UI uses. Quota comes from small pluggable *sources*, tried in order per account:

  1. `T3CacheSource`: `<t3 home>/caches/<instance>.json` -> `usageLimits` (what T3 shows in its own UI);
  2. `CodexRolloutSource`: the last `rate_limits` of the newest Codex rollout, only for Codex accounts T3 has
     no quota for.

A source returns a `Reading` or None. New connectors (pay-as-you-go spend, prepaid balance) add a class with
the same two methods and an entry in `SOURCES`; the UI shows whatever windows a reading carries.

Only the fields listed here are read from those files: never `auth`, e-mail, plan or any other account data.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import paths

STALE_SECONDS = 30 * 60         # a reading older than this is shown as old
ROLLOUT_TAIL_BYTES = 512 * 1024  # rate_limits sit in the last token_count events of a rollout
ROLLOUT_FILES = 6               # newest rollouts looked at per Codex home
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
T3_DRIVERS = {"claudeAgent": "claude", "claude": "claude", "codex": "codex", "antigravity": "gemini", "gemini": "gemini"}
DRIVER_LABEL = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini"}


# ---------------------------------------------------------------- model
@dataclass
class Account:
    id: str                       # app profile id (sessions.profile) when known, else the T3 instance id
    driver: str                   # claude | codex | gemini | other T3 driver name
    label: str
    color: str | None = None
    instance_id: str = ""         # T3 provider instance id ('' when the account is not a T3 instance)
    homes: list[Path] = field(default_factory=list)  # agent homes on disk (Codex rollouts)


@dataclass
class Reading:
    source: str                   # t3 | codex_rollout | ...
    checked_at: str | None = None
    windows: list[dict] = field(default_factory=list)
    reset_credits: dict | None = None
    unavailable: str | None = None


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _parse(ts) -> datetime | None:
    if isinstance(ts, (int, float)) and ts > 0:
        try:
            return datetime.fromtimestamp(ts / 1000 if ts > 10**11 else ts, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(ts, str) or not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def window_class(kind: str | None, minutes: float | None) -> str:
    """session (a few hours) | weekly | monthly | other, from the duration first and the kind second (never the id)."""
    if minutes:
        if minutes <= 24 * 60:
            return "session"
        if minutes <= 8 * 24 * 60:
            return "weekly"
        if minutes <= 32 * 24 * 60:
            return "monthly"
        return "other"
    k = (kind or "").lower()
    if k in ("session", "hourly", "daily", "five_hour"):
        return "session"
    if k in ("weekly", "week"):
        return "weekly"
    if k in ("monthly", "month"):
        return "monthly"
    return "other"


def window_group(driver: str, window_id) -> str | None:
    """Model pool from the provider's stable id, independently of the window duration."""
    if driver == "gemini" and isinstance(window_id, str):
        if window_id.startswith("gemini-"):
            return "gemini"
        if window_id.startswith("3p-"):
            return "third_party"
    return None


def make_window(kind, label, minutes, used, resets_at, now: datetime, group: str | None = None) -> dict | None:
    """One normalized window. A window whose reset time has passed keeps no percentage: it is not current."""
    used_f = _num(used)
    minutes_f = _num(minutes)
    if used_f is None and not label:
        return None
    reset = _parse(resets_at)
    expired = bool(reset and reset <= now)
    used_v = None if expired or used_f is None else max(0.0, min(100.0, used_f))
    return {"kind": window_class(kind if isinstance(kind, str) else None, minutes_f),
            "group": group,
            "label": str(label)[:60] if isinstance(label, str) and label else None,
            "duration_mins": int(minutes_f) if minutes_f else None,
            "used_percent": None if used_v is None else round(used_v, 1),
            "remaining_percent": None if used_v is None else round(100.0 - used_v, 1),
            "resets_at": _iso(reset) if reset else None,
            "expired": expired}


# ---------------------------------------------------------------- file cache (by mtime)
class _JsonCache:
    def __init__(self) -> None:
        self.data: dict[str, tuple[float, int, object]] = {}

    def load(self, f: Path, pick=None):
        """Parsed JSON of `f` (or `pick(parsed)`), re-read only when mtime or size change. None when missing/corrupt."""
        try:
            st = f.stat()
        except OSError:
            self.data.pop(str(f), None)
            return None
        hit = self.data.get(str(f))
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
        try:
            parsed = json.loads(f.read_text(encoding="utf-8"))
            value = pick(parsed) if pick else parsed
        except (OSError, ValueError, TypeError, AttributeError):
            value = None
        self.data[str(f)] = (st.st_mtime, st.st_size, value)
        return value


_cache = _JsonCache()


def _pick_t3_cache(doc) -> dict:
    """Only what quota needs from a T3 provider cache file: never `auth` or other account fields."""
    if not isinstance(doc, dict):
        return {}
    keep = {k: doc.get(k) for k in ("driver", "displayName", "accentColor", "enabled") if k in doc}
    if isinstance(doc.get("usageLimits"), dict):
        keep["usageLimits"] = doc["usageLimits"]
    return keep


# ---------------------------------------------------------------- sources
class T3CacheSource:
    name = "t3"

    def __init__(self, caches_dir: Path | None) -> None:
        self.dir = caches_dir

    def file(self, account_key: str) -> Path | None:
        if not self.dir or not _SAFE_ID.match(account_key):
            return None
        return self.dir / f"{account_key}.json"

    def cached(self, account_key: str) -> dict | None:
        f = self.file(account_key)
        return _cache.load(f, _pick_t3_cache) if f else None

    def read(self, account: Account, now: datetime) -> Reading | None:
        doc = self.cached(account.instance_id or account.id)
        ul = (doc or {}).get("usageLimits")
        if not isinstance(ul, dict):
            return None
        windows = [w for w in (make_window(x.get("kind"), x.get("label"), x.get("windowDurationMins"),
                                           x.get("usedPercent"), x.get("resetsAt"), now,
                                           window_group(account.driver, x.get("id")))
                               for x in ul.get("windows") or [] if isinstance(x, dict)) if w]
        rc = ul.get("resetCredits")
        credits = None
        if isinstance(rc, dict) and _num(rc.get("availableCount")) is not None:
            exp = _parse(rc.get("nextExpiresAt"))
            credits = {"available": int(rc["availableCount"]), "next_expires_at": _iso(exp) if exp else None}
        un = ul.get("unavailable")
        reason = str(un.get("reason") or "unavailable")[:40] if isinstance(un, dict) else None
        checked = _parse(ul.get("checkedAt"))
        return Reading(self.name, _iso(checked) if checked else None, windows, credits, reason)


class CodexRolloutSource:
    """Fallback for Codex accounts without T3 quota: `rate_limits` of the newest rollout (primary/secondary)."""
    name = "codex_rollout"

    def __init__(self) -> None:
        # Raw slots, not windows: whether a window has expired depends on when it is asked, not when it was parsed.
        self.memo: dict[str, tuple[float, tuple[str, list[dict]] | None]] = {}

    @staticmethod
    def _newest(home: Path) -> list[Path]:
        root = home / "sessions"
        found: list[Path] = []
        def directories(parent):
            try:
                return sorted((d for d in parent.iterdir() if d.is_dir()), reverse=True)
            except OSError:
                return []

        years = directories(root)
        for y in years:  # sessions/YYYY/MM/DD/rollout-*.jsonl: walk newest folders first
            for m in directories(y):
                for d in directories(m):
                    try:
                        files = list(d.iterdir())
                    except OSError:
                        continue
                    dated = []
                    for f in files:
                        if f.name.startswith("rollout-") and f.suffix == ".jsonl":
                            try:
                                dated.append((f.stat().st_mtime, f))
                            except OSError:
                                continue
                    found += [f for _, f in sorted(dated, reverse=True)]
                    if len(found) >= ROLLOUT_FILES:
                        return found[:ROLLOUT_FILES]
        return found

    def _from_file(self, f: Path, now: datetime) -> Reading | None:
        raw = self._raw(f)
        if not raw:
            return None
        windows = [w for w in (make_window(None, None, x.get("window_minutes"), x.get("used_percent"),
                                           x.get("resets_at"), now) for x in raw[1]) if w]
        return Reading(self.name, raw[0], windows) if windows else None

    def _raw(self, f: Path) -> tuple[str, list[dict]] | None:
        """(read at, primary/secondary slots) of the last `rate_limits` in the file, re-read when its mtime changes."""
        try:
            st = f.stat()
            hit = self.memo.get(str(f))
            if hit and hit[0] == st.st_mtime:
                return hit[1]
            with f.open("rb") as fh:
                fh.seek(max(0, st.st_size - ROLLOUT_TAIL_BYTES))
                tail = fh.read().decode("utf-8", "replace")
        except OSError:
            return None
        found = None
        for line in reversed(tail.splitlines()):
            if '"rate_limits"' not in line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            payload = ev.get("payload") if isinstance(ev, dict) else None
            rl = payload.get("rate_limits") if isinstance(payload, dict) else None
            if not isinstance(rl, dict):
                continue
            slots = [rl[k] for k in ("primary", "secondary")
                     if isinstance(rl.get(k), dict) and _num(rl[k].get("used_percent")) is not None]
            if slots:
                ts = _parse(ev.get("timestamp")) or datetime.fromtimestamp(st.st_mtime, timezone.utc)
                found = (_iso(ts), slots)
                break
        self.memo[str(f)] = (st.st_mtime, found)
        return found

    def read(self, account: Account, now: datetime) -> Reading | None:
        if account.driver != "codex":
            return None
        best: Reading | None = None
        for home in account.homes:
            for f in self._newest(home):
                r = self._from_file(f, now)
                if r:
                    if not best or (r.checked_at or "") > (best.checked_at or ""):
                        best = r
                    break
        return best


# ---------------------------------------------------------------- accounts
def _t3_instances(t3_dir: Path) -> dict[str, dict]:
    try:
        data = json.loads(paths.io_path(str(t3_dir / "settings.json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    inst = data.get("providerInstances") if isinstance(data, dict) else None
    if isinstance(inst, list):
        inst = {i.get("id"): i for i in inst if isinstance(i, dict) and i.get("id")}
    return {str(k): v for k, v in (inst or {}).items() if isinstance(v, dict)}


def accounts(cfg) -> list[Account]:
    """Enabled accounts: T3 instances (enabled there and not switched off here) plus configured profiles."""
    from .discovery import discover_agents
    from .orchestrators import enabled
    agents = discover_agents(cfg)
    caches = T3CacheSource(caches_dir(cfg) if enabled(cfg, "t3") else None)
    instances = _t3_instances(Path(cfg.t3_dir)) if cfg.discover_t3 and enabled(cfg, "t3") else {}
    out: dict[str, Account] = {}
    order: list[str] = []
    for iid, inst in instances.items():
        if inst.get("enabled") is False or not _SAFE_ID.match(iid):
            continue
        raw_driver = str(inst.get("driver") or "")
        driver = T3_DRIVERS.get(raw_driver, raw_driver)
        agent = next((a for a in agents if a.instance_id == iid), None)
        if agent and not agent.enabled:
            continue
        doc = caches.cached(iid)
        if raw_driver not in T3_DRIVERS and not ((doc or {}).get("usageLimits") or {}).get("windows"):
            continue  # ACP registries and the like: only when they really report quota
        pid = agent.id if agent else ("gemini" if driver == "gemini" else iid)
        # Same name as the rest of the app: profile label, then the provider name sessions use ('Gemini').
        label = (cfg.profile_label.get(pid) or (agent.label if agent else "")
                 or (DRIVER_LABEL.get(pid, "") if pid == driver else "") or str(inst.get("displayName") or "")
                 or DRIVER_LABEL.get(driver, iid))
        color = (agent.color if agent else "") or str(inst.get("accentColor") or "") or None
        homes = [paths.io_path(agent.home)] if agent and agent.home else []
        if pid not in out:
            order.append(pid)
            out[pid] = Account(pid, driver, label, color, iid, homes)
    for a in agents:  # configured profiles outside T3 (no instance): only when a source has something for them
        if not a.enabled or a.id in out:
            continue
        homes = [paths.io_path(a.home)] if a.home else []
        if a.driver == "codex":
            homes += [Path(h) for h in [cfg.codex_home, *cfg.codex_extra_homes] if Path(h) not in homes]
        order.append(a.id)
        out[a.id] = Account(a.id, a.driver, cfg.profile_label.get(a.id) or a.label, a.color or None, "", homes)
    for acc in out.values():  # Codex T3 instance without homePath: its rollouts are in the Codex homes
        if acc.driver == "codex" and not acc.homes:
            acc.homes = [Path(h) for h in [cfg.codex_home, *cfg.codex_extra_homes]]
    return [out[k] for k in order]


_ROLLOUTS = CodexRolloutSource()


def sources(cfg) -> list:
    """Quota sources in priority order. Add new connectors here (each has `name` and `read(account, now)`)."""
    from .orchestrators import enabled
    return [T3CacheSource(caches_dir(cfg) if enabled(cfg, "t3") else None), _ROLLOUTS]


def caches_dir(cfg) -> Path:
    """`<t3 home>/caches`, T3 home being the parent of its userdata folder (WSL paths as resolved in config)."""
    return paths.io_path(str(Path(cfg.t3_dir).parent / "caches"))


def collect(cfg, now: datetime | None = None) -> dict:
    """`/api/quota`: every enabled account with a reading or a T3 instance, newest reading per source order."""
    now = now or datetime.now(timezone.utc)
    chain = sources(cfg)
    t3 = chain[0]
    out = []
    for acc in accounts(cfg):
        reading: Reading | None = None
        for src in chain:
            r = src.read(acc, now)
            if r and r.windows:
                reading = r
                break
            reading = reading or r  # keep an empty T3 reading (unavailable reason) if nothing better comes
        if reading is None and not acc.instance_id and not t3.cached(acc.id):
            continue  # a plain configured profile without any quota source: not an account to list
        checked = _parse(reading.checked_at) if reading else None
        out.append({
            "id": acc.id, "label": acc.label, "color": acc.color, "driver": acc.driver,
            "source": reading.source if reading and reading.windows else None,
            "checked_at": reading.checked_at if reading else None,
            "stale": bool(checked and (now - checked).total_seconds() > STALE_SECONDS),
            "windows": reading.windows if reading else [],
            "reset_credits": reading.reset_credits if reading else None,
            "unavailable": reading.unavailable if reading and not reading.windows else None,
        })
    return {"now": _iso(now), "stale_after_seconds": STALE_SECONDS, "accounts": out}

