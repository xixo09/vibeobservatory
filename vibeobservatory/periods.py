"""Metrics periods: the time range of /api/stats and the buckets of its chart, in local time.

Local time is the server's (the machine the agents run on). Python on Windows has no IANA database without the
`tzdata` package, so instead of a zone name the module works with an offset function `utc datetime -> minutes
east of UTC`, by default the operating system's. Daylight-saving changes inside the range are found once per
request and turned into one SQL `CASE` with fixed offsets, so SQLite never calls `localtime` per row and every
row lands on its local calendar day exactly.

Buckets: one per day for up to 31 days, per ISO week (Monday) up to ~6 months and per calendar month beyond.
Every bucket of the range is listed, with activity or not; a bucket cut by the range (the current week or month,
or the first week of a 90-day range) is `partial`.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone

OffsetFn = Callable[[datetime], int]

DAY_MAX_DAYS = 31     # up to this many days: one bar per day
WEEK_MAX_DAYS = 183   # whole history up to ~6 months: per week; beyond, per month
MAX_TRANSITIONS = 400  # safety net: a broken offset function cannot blow up the SQL


def system_offset(dt: datetime) -> int:
    """Minutes east of UTC of the operating system's local time at a UTC instant."""
    off = dt.astimezone().utcoffset()
    return int(off.total_seconds() // 60) if off is not None else 0


def iso(dt: datetime) -> str:
    """Stored timestamp format (UTC, milliseconds, Z) so string comparison in SQL stays correct."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def local_day(dt_utc: datetime, offset: OffsetFn = system_offset) -> date:
    return (dt_utc + timedelta(minutes=offset(dt_utc))).date()


def local_midnight_utc(day: date, offset: OffsetFn = system_offset) -> datetime:
    """UTC instant of 00:00 local on `day` (two passes settle a daylight-saving change on either side)."""
    naive = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    guess = naive - timedelta(minutes=offset(naive))
    return naive - timedelta(minutes=offset(guess))


def transitions(start: datetime, end: datetime, offset: OffsetFn = system_offset) -> list[tuple[datetime, int]]:
    """[(from_utc, offset_minutes)] covering [start, end]; the first item starts at `start`.

    Sampled every 6 hours (no zone changes twice in that time) and narrowed to the minute by bisection."""
    out = [(start, offset(start))]
    cur = start.replace(second=0, microsecond=0)
    while cur < end and len(out) < MAX_TRANSITIONS:
        nxt = cur + timedelta(hours=6)
        o = offset(nxt)
        if o != out[-1][1]:
            lo, hi = 0, 360  # minutes after `cur`: offset(lo) is the old one, offset(hi) the new one
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if offset(cur + timedelta(minutes=mid)) == out[-1][1]:
                    lo = mid
                else:
                    hi = mid
            out.append((cur + timedelta(minutes=hi), o))
        cur = nxt
    return out


def local_day_sql(column: str, segments: list[tuple[datetime, int]]) -> tuple[str, list[str]]:
    """SQL expression for the local calendar day of a UTC ISO `column`, plus its parameters."""
    def shift(minutes: int) -> str:
        return f"date({column}, '{minutes:+d} minutes')"  # an int from our own code, never user input

    if len(segments) == 1:
        return shift(segments[0][1]), []
    parts, args = [], []
    for (_, off), (nxt, _) in zip(segments, segments[1:]):
        parts.append(f"WHEN {column} < ? THEN {shift(off)}")
        args.append(iso(nxt))
    return f"CASE {' '.join(parts)} ELSE {shift(segments[-1][1])} END", args


def bucket_kind(span_days: int, whole_history: bool) -> str:
    if span_days <= DAY_MAX_DAYS:
        return "day"
    if not whole_history or span_days <= WEEK_MAX_DAYS:
        return "week"
    return "month"


def bucket_start(day: date, kind: str) -> date:
    if kind == "week":
        return day - timedelta(days=day.weekday())
    if kind == "month":
        return day.replace(day=1)
    return day


def bucket_end(start: date, kind: str) -> date:
    if kind == "week":
        return start + timedelta(days=6)
    if kind == "month":
        nxt = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
        return nxt - timedelta(days=1)
    return start


def buckets(first: date, last: date, kind: str, clip_start: bool = True) -> list[dict]:
    """Every bucket from `first` to `last` (local days, inclusive) as {start, end, from, to, partial}.

    `start`/`end` are the bucket's own bounds (a whole week or month); `from`/`to` the part inside the range.
    `clip_start=False` (whole history) does not call the first bucket partial: nothing was recorded before it."""
    out = []
    cur = bucket_start(first, kind)
    while cur <= last:
        end = bucket_end(cur, kind)
        lo, hi = max(cur, first), min(end, last)
        out.append({"start": cur.isoformat(), "end": end.isoformat(), "from": lo.isoformat(), "to": hi.isoformat(),
                    "partial": hi < end or (clip_start and lo > cur)})
        cur = end + timedelta(days=1)
    return out
