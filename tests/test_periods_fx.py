"""Metrics periods (local days, weeks, months, daylight saving, whole history) and the euro rate (ECB opt-in)."""
from __future__ import annotations

import io
import json
import shutil
import socket
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from vibeobservatory import fx, periods, server, settings, stats_rollup
from vibeobservatory.config import CONFIG, Config, load_config
from vibeobservatory.db import init_db
from vibeobservatory.store import Store

from .asgi_util import http, http_json

HOST = {"host": "127.0.0.1:8765"}
ORIGIN = {"origin": "http://127.0.0.1:8765"}


def _last_sunday(year: int, month: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def madrid(dt: datetime) -> int:
    """EU rule for Central European Time, written out so the tests need no tz database: +60, +120 in summer
    (from 01:00 UTC on the last Sunday of March to 01:00 UTC on the last Sunday of October)."""
    y = dt.year
    start = datetime.combine(_last_sunday(y, 3), datetime.min.time(), timezone.utc) + timedelta(hours=1)
    end = datetime.combine(_last_sunday(y, 10), datetime.min.time(), timezone.utc) + timedelta(hours=1)
    return 120 if start <= dt < end else 60


def utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class PeriodTests(unittest.TestCase):
    def test_transitions_found_to_the_minute(self) -> None:
        segs = periods.transitions(utc("2026-01-01T00:00:00Z"), utc("2026-12-31T00:00:00Z"), madrid)
        self.assertEqual([(periods.iso(t), o) for t, o in segs[1:]],
                         [("2026-03-29T01:00:00.000Z", 120), ("2026-10-25T01:00:00.000Z", 60)])
        self.assertEqual(segs[0][1], 60)

    def test_local_day_sql_across_daylight_saving(self) -> None:
        segs = periods.transitions(utc("2026-03-01T00:00:00Z"), utc("2026-11-01T00:00:00Z"), madrid)
        expr, args = periods.local_day_sql("ts", segs)
        con = init_db(Path(self.tmp()) / "o.sqlite")
        cases = {
            "2026-03-28T22:59:00.000Z": "2026-03-28",  # 23:59 CET
            "2026-03-28T23:30:00.000Z": "2026-03-29",  # 00:30 CET, the night the clocks go forward
            "2026-03-29T22:30:00.000Z": "2026-03-30",  # 00:30 CEST
            "2026-10-24T22:30:00.000Z": "2026-10-25",  # 00:30 CEST, the night the clocks go back
            "2026-10-25T22:30:00.000Z": "2026-10-25",  # 23:30 CET
        }
        for ts, day in cases.items():
            row = con.execute(f"WITH x(ts) AS (SELECT ?) SELECT {expr} FROM x", (ts, *args)).fetchone()
            self.assertEqual(row[0], day, ts)
        con.close()

    def test_local_midnight_on_daylight_saving_days(self) -> None:
        self.assertEqual(periods.iso(periods.local_midnight_utc(date(2026, 3, 29), madrid)), "2026-03-28T23:00:00.000Z")
        self.assertEqual(periods.iso(periods.local_midnight_utc(date(2026, 3, 30), madrid)), "2026-03-29T22:00:00.000Z")
        self.assertEqual(periods.iso(periods.local_midnight_utc(date(2026, 10, 26), madrid)), "2026-10-25T23:00:00.000Z")

    def test_weeks_start_on_monday_and_cross_the_year(self) -> None:
        self.assertEqual(periods.bucket_start(date(2027, 1, 1), "week"), date(2026, 12, 28))
        b = periods.buckets(date(2026, 12, 20), date(2027, 1, 5), "week")
        self.assertEqual([x["start"] for x in b], ["2026-12-14", "2026-12-21", "2026-12-28", "2027-01-04"])
        self.assertEqual(b[2]["end"], "2027-01-03")
        self.assertEqual([x["partial"] for x in b], [True, False, False, True])
        self.assertEqual((b[0]["from"], b[-1]["to"]), ("2026-12-20", "2027-01-05"))

    def test_months_and_whole_history_first_bucket(self) -> None:
        b = periods.buckets(date(2025, 11, 17), date(2026, 2, 10), "month", clip_start=False)
        self.assertEqual([x["start"] for x in b], ["2025-11-01", "2025-12-01", "2026-01-01", "2026-02-01"])
        self.assertEqual(b[1]["end"], "2025-12-31")
        self.assertEqual([x["partial"] for x in b], [False, False, False, True])

    def test_bucket_kind(self) -> None:
        self.assertEqual(periods.bucket_kind(7, False), "day")
        self.assertEqual(periods.bucket_kind(30, False), "day")
        self.assertEqual(periods.bucket_kind(90, False), "week")
        self.assertEqual(periods.bucket_kind(150, True), "week")
        self.assertEqual(periods.bucket_kind(400, True), "month")

    def tmp(self) -> str:
        d = tempfile.mkdtemp(prefix="periods-")
        self.addCleanup(shutil.rmtree, d, True)
        return d


class StatsPeriodTests(unittest.TestCase):
    NOW = utc("2027-01-05T10:00:00Z")  # Tuesday

    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="stats-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = self.dir / "o.sqlite"
        self.con = init_db(self.db)
        self.st = Store(self.con)
        self.st.upsert_session("claude:a", "2025-06-01T10:00:00.000Z", provider="claude", profile="claude-main",
                               project_label="alpha")
        self.st.upsert_session("codex:b", "2026-12-01T10:00:00.000Z", provider="codex", profile="codex",
                               project_label="beta")
        patch = mock.patch.object(CONFIG, "db_path", self.db)
        patch.start()
        self.addCleanup(patch.stop)
        stats_rollup.HISTORY.clear()
        self.addCleanup(stats_rollup.HISTORY.clear)

    def usage(self, key: str, rid: str, ts: str, out: int = 100) -> None:
        self.st.add_usage(key, rid, ts, "model-x", 10, 20, 0, out, 0, 30)
        self.con.commit()

    def payload(self, days: int = 30, whole: bool = False, origin: str | None = None) -> dict:
        return server.stats_payload(days, origin, whole=whole, offset=madrid, now=self.NOW)

    def test_empty_database(self) -> None:
        for whole in (False, True):
            r = self.payload(7, whole)
            self.assertEqual(r["totals"]["responses"], 0)
            self.assertEqual(r["series"], [])
            self.assertEqual(r["by_model"], [])
            self.assertEqual(r["until"], "2027-01-05")
        self.assertEqual(len(self.payload(7)["buckets"]), 7)
        self.assertEqual(self.payload(7, True)["buckets"][0]["start"], "2027-01-05")

    def test_whole_history_by_month_with_gaps(self) -> None:
        self.usage("claude:a", "r1", "2025-06-01T10:00:00.000Z", 100)
        self.usage("claude:a", "r2", "2025-06-30T22:30:00.000Z", 7)  # 00:30 on 1 July in Madrid (summer time)
        self.usage("codex:b", "r3", "2026-12-31T23:30:00.000Z", 5)   # 00:30 on 1 January (winter time)
        self.usage("codex:b", "r4", "2027-01-05T09:00:00.000Z", 1)   # today
        r = self.payload(whole=True)
        self.assertEqual((r["period"], r["bucket"], r["since"]), ("all", "month", "2025-06-01"))
        self.assertEqual(r["totals"]["output_tokens"], 113)
        self.assertEqual(r["totals"]["responses"], 4)
        self.assertEqual(len(r["buckets"]), 20)  # June 2025 .. January 2027, months without activity included
        series = {(x["bucket"], x["profile"]): x["output_tokens"] for x in r["series"]}
        self.assertEqual(series, {("2025-06-01", "claude-main"): 100, ("2025-07-01", "claude-main"): 7,
                                  ("2027-01-01", "codex"): 6})
        self.assertTrue(r["buckets"][-1]["partial"])
        self.assertFalse(r["buckets"][0]["partial"])
        self.assertEqual(r["tokens"], [])

    def test_ninety_days_by_week_across_the_year(self) -> None:
        self.usage("codex:b", "r1", "2026-12-27T12:00:00.000Z", 3)   # Sunday: week of 21 December
        self.usage("codex:b", "r2", "2026-12-28T12:00:00.000Z", 4)   # Monday: week of 28 December
        self.usage("codex:b", "r3", "2027-01-03T12:00:00.000Z", 5)   # Sunday, next year, same week
        self.usage("claude:a", "r0", "2026-01-01T12:00:00.000Z", 50)  # outside the 90 days
        r = self.payload(90)
        self.assertEqual((r["bucket"], r["since"]), ("week", "2026-10-08"))
        series = {x["bucket"]: x["output_tokens"] for x in r["series"]}
        self.assertEqual(series, {"2026-12-21": 3, "2026-12-28": 9})
        self.assertEqual(r["totals"]["output_tokens"], 12)
        self.assertTrue(r["buckets"][0]["partial"])  # the range starts on a Thursday
        self.assertEqual(r["buckets"][0]["from"], "2026-10-08")

    def test_seven_days_by_local_day(self) -> None:
        self.usage("codex:b", "r1", "2027-01-04T23:30:00.000Z", 2)  # 00:30 on the 5th in Madrid
        self.usage("codex:b", "r2", "2026-12-29T22:59:00.000Z", 9)  # 23:59 on the 29th: first day of the range
        self.usage("codex:b", "r3", "2026-12-29T22:00:00.000Z", 1)  # ... still the 29th
        self.usage("codex:b", "r4", "2026-12-28T22:59:00.000Z", 50)  # the 28th: outside
        r = self.payload(7)
        self.assertEqual((r["since"], r["bucket"], len(r["buckets"])), ("2026-12-30", "day", 7))
        days = {x["day"]: x["output_tokens"] for x in r["tokens"]}
        self.assertEqual(days, {"2027-01-05": 2})
        r8 = self.payload(8)
        self.assertEqual({x["day"]: x["output_tokens"] for x in r8["tokens"]}, {"2026-12-29": 10, "2027-01-05": 2})

    def test_origin_filter_and_models(self) -> None:
        self.usage("codex:b", "r1", "2027-01-02T12:00:00.000Z", 2)
        self.usage("claude:a", "r2", "2027-01-02T12:00:00.000Z", 3)
        r = self.payload(30, origin="local")  # Codex sessions are local by definition
        self.assertEqual(r["totals"]["output_tokens"], 2)
        self.assertEqual([m["provider"] for m in r["by_model"]], ["codex"])
        self.assertEqual({p["profile"]: p["sessions"] for p in r["by_provider"]}, {"codex": 1})

    def test_history_cache_is_reused_and_rebuilt_when_old_rows_change(self) -> None:
        self.usage("claude:a", "r1", "2026-06-01T10:00:00.000Z", 100)
        self.payload(whole=True)
        self.payload(whole=True)
        self.assertEqual(stats_rollup.HISTORY.builds, 1)
        r = self.payload(30)  # a day range reuses the warm cache, filtered to its days
        self.assertEqual(r["totals"]["output_tokens"], 0)
        self.usage("claude:a", "r9", "2026-06-02T10:00:00.000Z", 1)  # late ingestion of an old day
        with mock.patch.object(stats_rollup, "VALIDATE_SECONDS", 0):
            r = self.payload(whole=True)
        self.assertEqual(stats_rollup.HISTORY.builds, 2)
        self.assertEqual(r["totals"]["output_tokens"], 101)

    def test_api_accepts_period_all_and_keeps_days(self) -> None:
        self.usage("codex:b", "r1", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"), 4)
        status, body = http_json(server.app, "/api/stats?period=all", HOST)
        self.assertEqual(status, 200)
        self.assertEqual((body["period"], body["totals"]["output_tokens"]), ("all", 4))
        status, body = http_json(server.app, "/api/stats?days=7", HOST)
        self.assertEqual((status, body["period"], body["days"], body["bucket"]), (200, "days", 7, "day"))
        self.assertIn(body["fx"]["source"], ("builtin", "manual", "ecb"))
        self.assertEqual(http(server.app, "GET", "/api/stats?period=forever", HOST)[0], 422)
        self.assertEqual(http(server.app, "GET", "/api/stats?days=91", HOST)[0], 422)


# ---------------------------------------------------------------- euro rate

ECB_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <gesmes:subject>Reference rates</gesmes:subject>
  <Cube><Cube time='2026-12-07'><Cube currency='USD' rate='1.0812'/><Cube currency='JPY' rate='174.25'/></Cube></Cube>
</gesmes:Envelope>"""


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"", headers: dict | None = None) -> None:
        self.status = status
        self.headers = headers or {}
        self.stream = io.BytesIO(body)

    def getheader(self, name: str, default=None):
        return self.headers.get(name, default)

    def read(self, n: int = -1) -> bytes:
        return self.stream.read(n)


class FakeServer:
    """Stands in for http.client: records each request and answers from a list of responses."""

    def __init__(self, *responses: FakeResponse) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, str, dict]] = []

    def __call__(self, host: str):
        server = self

        class Conn:
            def request(self, method, path, headers=None):
                server.requests.append((host, path, headers or {}))

            def getresponse(self):
                return server.responses.pop(0)

            def close(self):
                pass
        return Conn()


class FxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="fx-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cfg = Config(data_dir=self.dir)

    def test_builtin_rate_is_the_default(self) -> None:
        cur = fx.current(self.cfg)
        self.assertEqual((cur["source"], cur["usd_per_eur"], cur["date"]), ("builtin", fx.BUILTIN_USD_PER_EUR, fx.BUILTIN_DATE))
        self.assertFalse(cur["auto_update"])

    def test_option_off_means_no_network(self) -> None:
        def no_network(*_a, **_k):
            raise AssertionError("network used with the option off")
        with mock.patch.object(socket, "create_connection", no_network), \
                mock.patch.object(socket.socket, "connect", no_network), \
                mock.patch.object(fx.http.client, "HTTPSConnection", no_network):
            self.assertFalse(fx.maybe_update(self.cfg, fetch=no_network))
            self.assertFalse(fx.maybe_update(self.cfg))
            up = fx.Updater(lambda: self.cfg, check_every=0.01)
            up._wake.set()
            up.start()
            up.kick()
            up.stop()
            up._thread.join(2)
        self.assertFalse(fx.state_path(self.dir).exists())

    def test_valid_response_is_stored_and_used(self) -> None:
        self.cfg.fx_auto_update = True
        srv = FakeServer(FakeResponse(200, ECB_XML))
        self.assertTrue(fx.maybe_update(self.cfg, now=1000.0, fetch=lambda: fx.fetch_ecb(srv)))
        host, path, headers = srv.requests[0]
        self.assertEqual((host, path), (fx.ECB_HOST, fx.ECB_PATH))
        self.assertEqual(headers["User-Agent"], fx.USER_AGENT)
        self.assertNotIn("Cookie", headers)
        cur = fx.current(self.cfg)
        self.assertEqual((cur["source"], cur["usd_per_eur"], cur["date"]), ("ecb", 1.0812, "2026-12-07"))
        # At most once a day: a second attempt the same day does not even call the fetcher.
        self.assertFalse(fx.maybe_update(self.cfg, now=1000.0 + 3600, fetch=lambda: self.fail("fetched twice")))

    def test_failures_keep_the_last_valid_rate(self) -> None:
        self.cfg.fx_auto_update = True
        fx.maybe_update(self.cfg, now=0.0, fetch=lambda: ECB_XML)
        bad = [b"<not xml", b"<Cube currency='USD' rate='1.1'/>",
               ECB_XML.replace(b"1.0812", b"108.12"), ECB_XML.replace(b"1.0812", b"abc"),
               b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>',
               ECB_XML.replace(b"2026-12-07", b"2099-01-01")]
        for i, body in enumerate(bad, start=1):
            self.assertFalse(fx.maybe_update(self.cfg, now=i * fx.INTERVAL, fetch=lambda b=body: b), body[:40])
            self.assertEqual(fx.current(self.cfg)["usd_per_eur"], 1.0812)
        self.assertTrue(fx.read_state(self.dir)["last_error"])
        self.assertFalse(fx.maybe_update(self.cfg, now=99 * fx.INTERVAL, fetch=lambda: (_ for _ in ()).throw(OSError("down"))))
        self.assertEqual(fx.current(self.cfg)["source"], "ecb")

    def test_huge_response_is_refused(self) -> None:
        big = ECB_XML + b" " * (fx.MAX_BYTES + 1)
        with self.assertRaises(fx.FxError):
            fx.fetch_ecb(FakeServer(FakeResponse(200, big)))
        with self.assertRaises(fx.FxError):  # announced size
            fx.fetch_ecb(FakeServer(FakeResponse(200, b"", {"Content-Length": str(10**9)})))
        with self.assertRaises(fx.FxError):
            fx.parse_ecb(big)

    def test_redirects(self) -> None:
        for loc in ("https://evil.example/stats/eurofxref/eurofxref-daily.xml", "http://www.ecb.europa.eu/stats/eurofxref/x.xml",
                    "https://www.ecb.europa.eu.evil.example/stats/eurofxref/x.xml", "https://www.ecb.europa.eu/other/x.xml",
                    "https://www.ecb.europa.eu:8443/stats/eurofxref/x.xml"):
            srv = FakeServer(FakeResponse(302, b"", {"Location": loc}), FakeResponse(200, ECB_XML))
            with self.assertRaises(fx.FxError, msg=loc):
                fx.fetch_ecb(srv)
            self.assertEqual(len(srv.requests), 1, loc)
        srv = FakeServer(FakeResponse(301, b"", {"Location": "/stats/eurofxref/eurofxref-daily.xml?x=1"}),
                         FakeResponse(200, ECB_XML))
        self.assertEqual(fx.parse_ecb(fx.fetch_ecb(srv))["usd_per_eur"], 1.0812)
        self.assertEqual([r[0] for r in srv.requests], [fx.ECB_HOST, fx.ECB_HOST])
        loop = FakeServer(*[FakeResponse(302, b"", {"Location": fx.ECB_PATH}) for _ in range(5)])
        with self.assertRaises(fx.FxError):
            fx.fetch_ecb(loop)
        self.assertEqual(len(loop.requests), fx.MAX_REDIRECTS + 1)

    def test_http_error_status(self) -> None:
        with self.assertRaises(fx.FxError):
            fx.fetch_ecb(FakeServer(FakeResponse(503, b"busy")))


class FxSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="fxset-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "config.json").write_text(json.dumps({"schema_version": 1, "discovery": {"t3": False, "standalone": False,
                                                                                            "env": False}}), encoding="utf-8")

    def cfg(self) -> Config:
        return load_config(self.dir, discover=False)

    def test_manual_rate_reset_and_auto_flag(self) -> None:
        doc = settings.merge({}, settings.SettingsIn(fx={"usd_per_eur": 1.1, "auto_update": True}))
        self.assertEqual(doc["fx"]["usd_per_eur"], 1.1)
        self.assertEqual(doc["fx"]["date"], date.today().isoformat())
        self.assertTrue(doc["fx"]["auto_update"])
        doc = settings.merge(doc, settings.SettingsIn(fx={"reset_rate": True}))
        self.assertEqual(doc["fx"], {"auto_update": True})
        (self.dir / "config.json").write_text(json.dumps({**doc, "fx": {"usd_per_eur": 1.2, "date": "2026-12-01"}}),
                                              encoding="utf-8")
        cur = fx.current(self.cfg())
        self.assertEqual((cur["source"], cur["usd_per_eur"], cur["date"], cur["auto_update"]), ("manual", 1.2, "2026-12-01", False))

    def test_rate_out_of_range_is_rejected(self) -> None:
        for v in (0, 0.1, 5, -1):
            with self.assertRaises(ValueError):
                settings.SettingsIn(fx={"usd_per_eur": v})

    def test_put_settings_with_option_off_never_kicks_the_updater(self) -> None:
        with mock.patch.object(CONFIG, "data_dir", self.dir), mock.patch.object(server.fx_updater, "kick") as kick, \
                mock.patch.multiple(CONFIG, fx_usd_per_eur=None, fx_date=None, fx_auto_update=False):
            status, _, body = http(server.app, "PUT", "/api/settings", {**HOST, **ORIGIN, "content-type": "application/json"},
                                   json.dumps({"fx": {"usd_per_eur": 1.15}}).encode())
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["fx"]["source"], "manual")
            kick.assert_not_called()
            # Metrics sees the new rate at once, without waiting for the collector to reload config.json.
            self.assertEqual(fx.current(CONFIG)["usd_per_eur"], 1.15)
            status, _, body = http(server.app, "PUT", "/api/settings", {**HOST, **ORIGIN, "content-type": "application/json"},
                                   json.dumps({"fx": {"auto_update": True}}).encode())
            self.assertEqual(status, 200)
            kick.assert_called_once()
            self.assertTrue(json.loads(body)["fx"]["auto_update"])


if __name__ == "__main__":
    unittest.main()
