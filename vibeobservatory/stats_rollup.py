"""Aggregated usage and events for /api/stats, with a cache of the closed days for the whole history.

A scan groups `usage` by (session, model, local day, context band) and `events` by (session, local day, category).
Those rows are small (one per session and day), so the request adds them up in Python by provider, project, model
and chart bucket, and filters by origin through a per-session map.

The whole history would rescan every row of the database on each request. Instead, the rows of the days before
today (local midnight) are kept in memory and extended day by day; today is always scanned fresh. The cache is
rebuilt when the number of rows before its cutoff changes (re-import, late ingestion; checked at most every
VALIDATE_SECONDS), when the database file, the daylight-saving segments or the price tiers change.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

from .periods import iso

# usage row: (session_key, model, day, band, responses, input, cache_read, cache_write, output, reasoning)
U_SESSION, U_MODEL, U_DAY, U_BAND, U_RESP = 0, 1, 2, 3, 4
U_SUMS = ("responses", "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens")
# event row: (session_key, day, category, n)
VALIDATE_SECONDS = 30.0


def scan(con, lo: str | None, hi: str | None, day_u: tuple[str, list], day_e: tuple[str, list],
         band_sql: str) -> tuple[list[tuple], list[tuple]]:
    """Grouped usage and event rows with `lo <= ts < hi` (None = open end)."""
    def where(col: str) -> tuple[str, list]:
        parts, args = [], []
        if lo:
            parts.append(f"{col} >= ?")
            args.append(lo)
        if hi:
            parts.append(f"{col} < ?")
            args.append(hi)
        return (" AND ".join(parts) or "1 = 1"), args

    wu, au = where("u.ts")
    usage = [tuple(r) for r in con.execute(
        f"""SELECT u.session_key, COALESCE(u.model, ''), {day_u[0]}, {band_sql}, COUNT(*),
                   COALESCE(SUM(u.input_tokens), 0), COALESCE(SUM(u.cache_read_tokens), 0),
                   COALESCE(SUM(u.cache_write_tokens), 0), COALESCE(SUM(u.output_tokens), 0),
                   COALESCE(SUM(u.reasoning_tokens), 0)
            FROM usage u WHERE {wu} GROUP BY 1, 2, 3, 4""", (*day_u[1], *au))]
    we, ae = where("e.ts")
    events = [tuple(r) for r in con.execute(
        f"SELECT e.session_key, {day_e[0]}, e.category, COUNT(*) FROM events e WHERE {we} GROUP BY 1, 2, 3",
        (*day_e[1], *ae))]
    return usage, events


def _count_before(con, cutoff: str) -> tuple[int, int]:
    return (con.execute("SELECT COUNT(*) FROM usage WHERE ts < ?", (cutoff,)).fetchone()[0],
            con.execute("SELECT COUNT(*) FROM events WHERE ts < ?", (cutoff,)).fetchone()[0])


class History:
    """Rows before a cutoff (local midnight of today), extended incrementally. Thread-safe."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.key: tuple | None = None
        self.cutoff: str | None = None
        self.counts: tuple[int, int] | None = None
        self.usage: list[tuple] = []
        self.events: list[tuple] = []
        self.builds = 0  # full rebuilds (tests)
        self.checked_at = 0.0

    def clear(self) -> None:
        with self.lock:
            self.key = self.cutoff = self.counts = None
            self.checked_at = 0.0
            self.builds = 0
            self.usage, self.events = [], []

    def rows(self, con, db_key: str, cutoff: str, segments: list[tuple[datetime, int]], day_u, day_e,
             band_sql: str, build: bool = True) -> tuple[list[tuple], list[tuple]] | None:
        """Rows before `cutoff`. With build=False (a day range) only an existing cache is reused, extended if
        needed: None when it would take a full scan of the history. Its segments start later than the cache's,
        but they come from the same offset function, so a cache valid for the whole history is valid for them."""
        # Offsets before the cutoff decide which day each stored row went to; later transitions do not matter.
        seg_key = tuple((iso(t), o) for t, o in segments if iso(t) < cutoff)
        # The first segment starts at the first day of history: its offset counts, its start is checked by the counts.
        key = (db_key, band_sql, seg_key[0][1] if seg_key else None, seg_key[1:])
        with self.lock:
            if build:
                fresh = self.key != key
            else:
                fresh = self.key is None or self.key[:2] != key[:2]
            fresh = fresh or self.cutoff is None or self.cutoff > cutoff
            now = time.monotonic()
            if not fresh and now - self.checked_at >= VALIDATE_SECONDS:
                fresh = self.counts != _count_before(con, self.cutoff)
                self.checked_at = now
            if fresh:
                if not build:
                    return None
                self.usage, self.events = scan(con, None, cutoff, day_u, day_e, band_sql)
                self.builds += 1
            elif self.cutoff < cutoff:
                u, e = scan(con, self.cutoff, cutoff, day_u, day_e, band_sql)
                self.usage = self.usage + u  # new lists: a request may still be reading the old ones
                self.events = self.events + e
            if fresh or self.cutoff != cutoff:
                self.counts = _count_before(con, cutoff)
                self.checked_at = now
            if build:
                self.key = key
            self.cutoff = cutoff
            return self.usage, self.events


HISTORY = History()
