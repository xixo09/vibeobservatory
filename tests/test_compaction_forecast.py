"""Compaction forecast: learnt level per provider + profile + model + window, fallbacks, outliers and the API field."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.test_server_collector import _make_fake_t3_db
from vibeobservatory import compaction_forecast as F
from vibeobservatory import ingest_t3, server
from vibeobservatory.config import CONFIG
from vibeobservatory.db import init_db
from vibeobservatory.store import Store

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
WIN = 1_000_000


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def _s(level: int, hours_ago: float, profile: str = "p1", model: str = "m1", window: int | None = WIN,
       session: str | None = None, pre: int | None = None, provider: str = "claude") -> dict:
    at = NOW - timedelta(hours=hours_ago)
    return {"session_key": session or f"s-{profile}-{hours_ago}", "ts": _iso(at), "at": at, "provider": provider,
            "profile": profile, "model": model, "window": window, "level": level, "pre": pre}


def _est(samples: list[dict], profile: str = "p1", model: str = "m1", window: int | None = WIN) -> dict | None:
    return F.estimate(F.build(samples), "claude", profile, model, window)


class TestEstimate(unittest.TestCase):
    def test_no_samples(self) -> None:
        self.assertIsNone(_est([]))
        self.assertIsNone(F.forecast(None, 300_000))

    def test_too_few_samples_everywhere(self) -> None:
        self.assertIsNone(_est([_s(400_000, 1), _s(400_000, 2)]))

    def test_fallback_to_model_group(self) -> None:
        samples = [_s(400_000, 1, "p1"), _s(404_000, 2, "p2"), _s(396_000, 3, "p2")]
        self.assertEqual(_est(samples), {"level": 400_000, "samples": 3, "basis": "model"})
        samples += [_s(410_000, 4, "p1"), _s(410_000, 5, "p1")]
        self.assertEqual(_est(samples)["basis"], "profile")  # enough of its own now

    def test_outlier_is_ignored(self) -> None:
        samples = [_s(400_000, h) for h in (2, 3, 4, 5)] + [_s(900_000, 1)]
        self.assertEqual(_est(samples), {"level": 400_000, "samples": 4, "basis": "profile"})

    def test_recent_change_of_threshold_wins(self) -> None:
        old = [_s(600_000, 100 + h) for h in range(5)]
        self.assertEqual(_est(old + [_s(400_000, h) for h in (1, 2, 3)])["level"], 400_000)
        # Only two compactions at the new level: neither the old nor the new one is trusted yet.
        self.assertIsNone(_est(old + [_s(400_000, h) for h in (1, 2)]))

    def test_inconsistent_samples_give_nothing(self) -> None:
        self.assertIsNone(_est([_s(level, h) for h, level in enumerate((200_000, 480_000, 650_000, 300_000), 1)]))

    def test_two_windows_of_one_model_do_not_mix(self) -> None:
        samples = [_s(180_000, h, window=200_000) for h in (1, 3, 5)] + [_s(370_000, h) for h in (2, 4, 6)]
        self.assertEqual(_est(samples, window=200_000)["level"], 180_000)
        self.assertEqual(_est(samples, window=WIN)["level"], 370_000)
        # An unknown window cannot be told apart when the model runs with two windows...
        self.assertIsNone(_est(samples, window=None))
        # ...but borrows the level when the model only shows one.
        one = [_s(370_000, h) for h in (2, 4, 6)]
        self.assertEqual(_est(one, window=None), {"level": 370_000, "samples": 3, "basis": "any_window"})

    def test_other_model_or_provider_is_separate(self) -> None:
        samples = [_s(370_000, h) for h in (1, 2, 3)]
        self.assertIsNone(_est(samples, model="m2"))
        self.assertIsNone(F.estimate(F.build(samples), "codex", "p1", "m1", WIN))

    def test_newest_samples_only(self) -> None:
        samples = [_s(400_000, h) for h in range(1, F.MAX_RECENT + 1)] + [_s(405_000, 50 + h) for h in range(5)]
        self.assertEqual(_est(samples)["samples"], F.MAX_RECENT)


class TestDedupe(unittest.TestCase):
    def test_duplicates(self) -> None:
        a = _s(370_000, 1, session="a", pre=372_000)
        copy = {**a, "session_key": "b"}  # the same line copied into a resumed transcript
        twin = {**a, "at": a["at"] + timedelta(seconds=30), "pre": None}  # two lines, one compaction
        later = _s(370_000, 0.5, session="a", pre=371_000)
        out = F.dedupe([a, copy, twin, later])
        self.assertEqual([x["at"] for x in out], [a["at"], later["at"]])
        # Three copies of one compaction cannot pass for three agreeing samples.
        self.assertIsNone(_est(F.dedupe([a, copy, {**a, "session_key": "c"}])))


class TestForecast(unittest.TestCase):
    EST = {"level": 400_000, "samples": 5, "basis": "profile"}

    def test_states(self) -> None:
        cases = {200_000: "far", 339_000: "far", 340_000: "near", 379_000: "near", 380_000: "imminent",
                 400_000: "imminent", 420_000: "imminent", 421_000: "past"}
        for current, state in cases.items():
            self.assertEqual(F.forecast(self.EST, current)["state"], state, current)

    def test_field(self) -> None:
        self.assertEqual(F.forecast(self.EST, 360_000), {
            "level": 400_000, "current": 360_000, "remaining": 40_000, "ratio": 0.9, "state": "near",
            "samples": 5, "basis": "profile", "evidence": "inferred"})
        past = F.forecast(self.EST, 480_000)
        self.assertEqual((past["state"], past["remaining"]), ("past", 0))
        self.assertIsNone(F.forecast(self.EST, None))
        self.assertIsNone(F.forecast(self.EST, 0))

    def test_stale_current_after_compaction(self) -> None:
        groups = F.build([_s(400_000, h) for h in (1, 2, 3)])
        s = {"session_key": "x", "provider": "claude", "profile": "p1", "model": "m1", "max_context_tokens": WIN,
             "current_context": 395_000}
        self.assertEqual(F.for_session(groups, s, _iso(NOW), None)["state"], "imminent")
        self.assertIsNone(F.for_session(groups, s, _iso(NOW), _iso(NOW + timedelta(seconds=5))))
        self.assertEqual(F.for_session(groups, s, _iso(NOW), _iso(NOW - timedelta(minutes=5)))["state"], "imminent")


class TestLoad(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.con = init_db(Path(self.td.name) / "observatory.sqlite")
        self.store = Store(self.con)
        self.now = datetime.now(timezone.utc)

    def tearDown(self) -> None:
        self.con.close()
        self.td.cleanup()

    def _compaction(self, key: str, minutes_ago: int, trigger: str, pre: int, last: int | None,
                    window: int | None = WIN) -> None:
        at = self.now - timedelta(minutes=minutes_ago)
        self.store.upsert_session(key, _iso(at), provider="claude", profile="p1", model="m1", native_id=key,
                                  max_context_tokens=window)
        if last is not None:
            self.store.add_usage(key, f"r-{minutes_ago}", _iso(at - timedelta(seconds=20)), "m1", 1, last, 0, 1, 0, last)
        self.store.add_event(key, _iso(at), "compaction", "instructions", "claude_jsonl", f"{key}:c{minutes_ago}",
                             tool="compact", target=trigger, detail={"trigger": trigger, "pre_tokens": pre})
        self.con.commit()

    def test_sample_values(self) -> None:
        self._compaction("claude:a", 30, "auto", 372_000, 366_000)   # last response close: its context
        self._compaction("claude:b", 20, "auto", 372_000, 100_000)   # last response far below: pre_tokens
        self._compaction("claude:c", 10, "auto", 371_000, None)      # no usage: pre_tokens
        self._compaction("claude:d", 5, "manual", 220_000, 219_000)  # manual: ignored
        old = self.now - timedelta(days=F.MAX_AGE_DAYS + 1)
        self.store.add_event("claude:a", _iso(old), "compaction", "instructions", "claude_jsonl", "claude:a:old",
                             tool="compact", target="auto", detail={"trigger": "auto", "pre_tokens": 900_000})
        self.con.commit()
        samples = F.load_samples(self.con, self.now)
        self.assertEqual([(s["session_key"], s["level"], s["window"]) for s in samples],
                         [("claude:a", 366_000, WIN), ("claude:b", 372_000, WIN), ("claude:c", 371_000, WIN)])

    def test_cache(self) -> None:
        fc = F.Forecaster(ttl=3600)
        self.assertEqual(fc.refresh(self.con), {})
        for i, key in enumerate(("claude:a", "claude:b", "claude:c")):
            self._compaction(key, 30 - 10 * i, "auto", 372_000 + i, 368_000)
        self.assertEqual(fc.refresh(self.con), {})  # cached
        self.assertIn(("claude", "p1", "m1", WIN), fc.refresh(self.con, force=True))


class TestFleetField(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.t3_db = root / "statev2.sqlite"
        self.obs_db = root / "observatory.sqlite"
        _make_fake_t3_db(self.t3_db)  # thread t1 (running turn) -> native conv-1, window 1048576
        self.now = datetime.now(timezone.utc)
        con = init_db(self.obs_db)
        with mock.patch.object(CONFIG, "t3_db", self.t3_db):
            ingest_t3.refresh(con)
        store = Store(con)
        for i in range(3):  # three earlier automatic compactions of the same setup
            key = f"gemini:old-{i}"
            at = _iso(self.now - timedelta(days=1, hours=i))
            store.upsert_session(key, at, provider="gemini", profile="gemini", model="g1", native_id=f"old-{i}",
                                 max_context_tokens=1048576)
            store.add_event(key, at, "compaction", "instructions", "gemini_jsonl", f"{key}:c", tool="compact",
                            target="auto", detail={"trigger": "auto", "pre_tokens": 500_000})
        last = _iso(self.now - timedelta(minutes=1))
        store.upsert_session("gemini:conv-1", last, provider="gemini", profile="gemini", native_id="conv-1",
                             entrypoint="t3-code", project_label="Observatory", model="g1")
        store.add_usage("gemini:conv-1", "r1", last, "g1", 1, 460_000, 0, 1, 0, 460_000)
        store.refresh_stats(store.pop_touched())
        con.commit()
        con.close()
        F.forecaster.clear()

    def tearDown(self) -> None:
        F.forecaster.clear()
        self.td.cleanup()

    def _agent(self) -> dict:
        with mock.patch.object(CONFIG, "db_path", self.obs_db):
            return server.agents(minutes=60)["agents"][0]

    def test_field_in_agents(self) -> None:
        f = self._agent()["compaction_forecast"]
        self.assertEqual((f["level"], f["current"], f["state"], f["samples"], f["basis"], f["evidence"]),
                         (500_000, 460_000, "near", 3, "profile", "inferred"))

    def test_waiting_thread_is_not_compacting(self) -> None:
        con = init_db(self.obs_db)
        started = _iso(self.now - timedelta(seconds=30))
        con.execute("UPDATE t3_threads SET compact_id = 'ti-1', compact_status = 'running', compact_started_at = ?"
                    " WHERE thread_id = 't1'", (started,))
        con.commit()
        con.close()
        self.assertEqual(self._agent()["compaction"]["state"], "running")
        with mock.patch.object(server, "_thread_status", return_value="waiting"):
            self.assertIsNone(self._agent()["compaction"])


if __name__ == "__main__":
    unittest.main()
