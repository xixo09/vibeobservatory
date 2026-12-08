"""US dollars per euro, to show the estimated API cost in euros.

The app uses no network by default. The reference rate below ships with the code; Settings can replace it with a
manual value, and only when the user turns on "update daily with the European Central Bank" does a background
thread download the ECB daily reference rates, at most once a day:

- one fixed HTTPS URL, no user data, generic User-Agent, no cookies, no proxy settings read;
- time and size caps; a redirect is followed only within the same host and path prefix, at most twice;
- the XML is refused if it declares a DOCTYPE or entities, then parsed with the standard library and the USD rate
  and its date are validated;
- any failure keeps the last valid rate silently (logged at INFO), and nothing in a UI request ever waits on it.

The ECB quotes USD per 1 EUR (e.g. 1.0846), so an amount in USD converts as `eur = usd / usd_per_eur`.
The downloaded rate lives in `<data dir>/fx_rate.json`.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import re
import ssl
import threading
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("observatory.fx")

# Euro foreign exchange reference rate published by the European Central Bank for 2026-12-08:
# 1 EUR = 1.0846 USD. Source: https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml (consulted 2026-12-08).
BUILTIN_USD_PER_EUR = 1.0846
BUILTIN_DATE = "2026-12-08"

ECB_HOST = "www.ecb.europa.eu"
ECB_PATH = "/stats/eurofxref/eurofxref-daily.xml"
ECB_URL = f"https://{ECB_HOST}{ECB_PATH}"
USER_AGENT = "Mozilla/5.0 (compatible)"
TIMEOUT = 10.0          # seconds per socket operation
DEADLINE = 20.0         # seconds for the whole download
MAX_BYTES = 64 * 1024   # the daily file is ~1.7 kB
MAX_REDIRECTS = 2
MIN_RATE, MAX_RATE = 0.5, 3.0  # USD per EUR outside this is not a plausible reading
INTERVAL = 24 * 3600    # at most one attempt a day, successful or not
STATE_FILE = "fx_rate.json"
_DATE_RX = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NS = "{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}"


class FxError(Exception):
    pass


def valid_rate(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and MIN_RATE <= v <= MAX_RATE


def valid_date(v, today: date | None = None) -> bool:
    if not isinstance(v, str) or not _DATE_RX.match(v):
        return False
    try:
        d = date.fromisoformat(v)
    except ValueError:
        return False
    return date(1999, 1, 1) <= d <= (today or date.today()) + timedelta(days=2)


# ---------------------------------------------------------------- download and parse

def parse_ecb(body: bytes, today: date | None = None) -> dict:
    """{"usd_per_eur": float, "date": "YYYY-MM-DD"} from the ECB daily XML, or FxError."""
    if len(body) > MAX_BYTES:
        raise FxError("response too large")
    head = body.lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise FxError("DOCTYPE or entity declarations are not accepted")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise FxError(f"invalid XML: {exc}") from None
    for cube in root.iter(f"{_NS}Cube"):
        day = cube.get("time")
        if day is None:
            continue
        for child in cube.findall(f"{_NS}Cube"):
            if child.get("currency") == "USD":
                try:
                    rate = float(child.get("rate") or "")
                except ValueError:
                    raise FxError("USD rate is not a number") from None
                if not valid_rate(rate):
                    raise FxError(f"implausible USD rate: {rate}")
                if not valid_date(day, today):
                    raise FxError("invalid date")
                return {"usd_per_eur": rate, "date": day}
    raise FxError("no USD rate in the response")


def _connection(host: str) -> http.client.HTTPSConnection:
    return http.client.HTTPSConnection(host, 443, timeout=TIMEOUT, context=ssl.create_default_context())


def fetch_ecb(connect=_connection) -> bytes:
    """GET the fixed ECB URL. Redirects only within the same host and /stats/eurofxref/; caps time and size."""
    path = ECB_PATH
    started = time.monotonic()
    for _ in range(MAX_REDIRECTS + 1):
        conn = connect(ECB_HOST)
        try:
            conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept": "application/xml, text/xml",
                                               "Accept-Encoding": "identity", "Connection": "close"})
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                loc = urlsplit(resp.getheader("Location") or "")
                same_host = (loc.scheme in ("", "https") and (loc.hostname or ECB_HOST).lower() == ECB_HOST
                             and loc.port in (None, 443))
                if not same_host or not loc.path.startswith("/stats/eurofxref/"):
                    raise FxError("redirect outside the ECB reference rates is not followed")
                path = loc.path + (f"?{loc.query}" if loc.query else "")
                continue
            if resp.status != 200:
                raise FxError(f"HTTP {resp.status}")
            length = resp.getheader("Content-Length")
            if length and length.isdigit() and int(length) > MAX_BYTES:
                raise FxError("response too large")
            chunks, size = [], 0
            while True:
                if time.monotonic() - started > DEADLINE:
                    raise FxError("download took too long")
                chunk = resp.read(8192)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BYTES:
                    raise FxError("response too large")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            conn.close()
    raise FxError("too many redirects")


# ---------------------------------------------------------------- stored state

def state_path(data_dir: Path) -> Path:
    return Path(data_dir) / STATE_FILE


def read_state(data_dir: Path) -> dict:
    try:
        data = json.loads(state_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(data_dir: Path, state: dict) -> None:
    f = state_path(data_dir)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".{STATE_FILE}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, f)
    finally:
        tmp.unlink(missing_ok=True)


def maybe_update(cfg, now: float | None = None, fetch=fetch_ecb) -> bool:
    """One update attempt if the option is on and the last attempt is a day old. True when a new rate was stored.

    With the option off this returns before touching the network or the state file."""
    if not getattr(cfg, "fx_auto_update", False):
        return False
    now = time.time() if now is None else now
    state = read_state(cfg.data_dir)
    last = state.get("last_attempt")
    if isinstance(last, (int, float)) and 0 <= now - last < INTERVAL:
        return False
    state["last_attempt"] = now
    try:
        got = parse_ecb(fetch())
    except (FxError, OSError, http.client.HTTPException, ssl.SSLError) as exc:
        state["last_error"] = str(exc)[:200]
        log.info("ECB rate not updated (the last valid rate stays): %s", exc)
        _write_state(cfg.data_dir, state)
        return False
    state.update(usd_per_eur=got["usd_per_eur"], date=got["date"], last_error=None,
                 fetched_at=datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    _write_state(cfg.data_dir, state)
    return True


def current(cfg) -> dict:
    """The rate the UI uses: the last ECB download when the option is on, else the manual one, else the built-in."""
    base = {"auto_update": bool(getattr(cfg, "fx_auto_update", False)),
            "builtin": {"usd_per_eur": BUILTIN_USD_PER_EUR, "date": BUILTIN_DATE}}
    if base["auto_update"]:
        st = read_state(cfg.data_dir)
        if valid_rate(st.get("usd_per_eur")) and valid_date(st.get("date")):
            return {**base, "usd_per_eur": st["usd_per_eur"], "date": st["date"], "source": "ecb",
                    "fetched_at": st.get("fetched_at")}
    manual = getattr(cfg, "fx_usd_per_eur", None)
    if valid_rate(manual):
        return {**base, "usd_per_eur": float(manual), "date": getattr(cfg, "fx_date", None), "source": "manual"}
    return {**base, "usd_per_eur": BUILTIN_USD_PER_EUR, "date": BUILTIN_DATE, "source": "builtin"}


# ---------------------------------------------------------------- background thread

class Updater:
    """Daemon thread: checks hourly (or when kicked) whether a daily update is due. Off = never connects."""

    def __init__(self, get_cfg, check_every: float = 3600.0) -> None:
        self.get_cfg = get_cfg
        self.check_every = check_every
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="fx-updater", daemon=True)
        self._thread.start()

    def kick(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _run(self) -> None:
        self._wake.wait(5.0)  # let the server finish starting first
        while not self._stop.is_set():
            self._wake.clear()
            try:
                maybe_update(self.get_cfg())
            except Exception:  # never let the thread die
                log.exception("fx update check failed")
            self._wake.wait(self.check_every)
