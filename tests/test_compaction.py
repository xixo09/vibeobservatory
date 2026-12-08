"""Context compaction notices: T3 turn items (running / done), transcript events, merging and degradation."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.test_server_collector import _make_fake_t3_db
from vibeobservatory import compaction, ingest_t3, server
from vibeobservatory.config import CONFIG
from vibeobservatory.db import init_db
from vibeobservatory.store import Store

TURN_ITEMS = """CREATE TABLE orchestration_v2_projection_turn_items (
    turn_item_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, ordinal INTEGER NOT NULL, type TEXT NOT NULL,
    status TEXT NOT NULL, updated_at TEXT NOT NULL, payload_json TEXT NOT NULL);
CREATE INDEX orchestration_v2_projection_turn_items_thread_type_idx
    ON orchestration_v2_projection_turn_items(thread_id, type, status);"""


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def _item(con, item_id: str, status: str, started: datetime, done: datetime | None = None,
          before: int | None = None, after: int | None = None, kind: str = "compaction", ordinal: int = 1) -> None:
    payload = {"startedAt": _iso(started), "type": kind}
    if done:
        payload["completedAt"] = _iso(done)
    if before is not None:
        payload["beforeTokenCount"] = before
    if after is not None:
        payload["afterTokenCount"] = after
    con.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,?,?,?,?,?)",
                (item_id, "t1", ordinal, kind, status, _iso(done or started), json.dumps(payload)))


class TestCompaction(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.t3_db = root / "statev2.sqlite"
        self.obs_db = root / "observatory.sqlite"
        _make_fake_t3_db(self.t3_db)  # thread t1, running turn, native session conv-1
        self.now = datetime.now(timezone.utc)

    def tearDown(self) -> None:
        self.td.cleanup()

    def _t3(self, *items) -> None:
        con = sqlite3.connect(str(self.t3_db))
        con.executescript(TURN_ITEMS)
        for it in items:
            _item(con, *it[:4], **(it[4] if len(it) > 4 else {}))
        con.commit()
        con.close()

    def _ingest(self, jsonl: dict | None = None) -> dict:
        con = init_db(self.obs_db)
        with mock.patch.object(CONFIG, "t3_db", self.t3_db):
            res = ingest_t3.refresh(con)
        store = Store(con)
        store.upsert_session("gemini:conv-1", _iso(self.now - timedelta(minutes=5)), provider="gemini", profile="gemini",
                             native_id="conv-1", entrypoint="t3-code", project_label="Observatory", model="m")
        if jsonl is not None:
            store.add_event("gemini:conv-1", jsonl["ts"], "compaction", "instructions", "gemini_jsonl", "cmp-1",
                            tool="compact", target="auto", detail=jsonl.get("detail"))
        store.refresh_stats(store.pop_touched())
        con.commit()
        con.close()
        return res

    def _notice(self) -> dict | None:
        with mock.patch.object(CONFIG, "db_path", self.obs_db):
            return server.agents(minutes=60)["agents"][0]["compaction"]

    def test_running_compaction_from_t3(self) -> None:
        started = self.now - timedelta(seconds=35)
        self._t3(("ti-old", "completed", self.now - timedelta(hours=3), self.now - timedelta(hours=3), {"before": 1, "after": 1}),
                 ("ti-1", "running", started, None, {"before": 400000, "ordinal": 2}))
        self._ingest()
        n = self._notice()
        self.assertEqual(n["state"], "running")
        self.assertEqual(n["id"], "ti-1")
        self.assertEqual(n["sources"], ["t3"])
        self.assertEqual(n["evidence"], "observed")
        self.assertEqual(n["started_at"], _iso(started))

    def test_finished_compaction_with_numbers(self) -> None:
        self._t3(("ti-1", "completed", self.now - timedelta(minutes=4), self.now - timedelta(minutes=3),
                  {"before": 400000, "after": 20000}))
        self._ingest()
        n = self._notice()
        self.assertEqual((n["state"], n["before"], n["after"]), ("done", 400000, 20000))

    def test_finished_without_numbers(self) -> None:
        self._t3(("ti-1", "completed", self.now - timedelta(minutes=4), self.now - timedelta(minutes=3)))
        self._ingest()
        n = self._notice()
        self.assertEqual(n["state"], "done")
        self.assertIsNone(n["before"])
        self.assertIsNone(n["after"])

    def test_old_compaction_is_not_shown(self) -> None:
        self._t3(("ti-1", "completed", self.now - timedelta(hours=5), self.now - timedelta(hours=5), {"before": 9, "after": 1}))
        self._ingest()
        self.assertIsNone(self._notice())

    def test_missing_table_degrades(self) -> None:
        res = self._ingest(jsonl={"ts": _iso(self.now - timedelta(minutes=2)), "detail": {"trigger": "auto"}})
        self.assertIn("compactions", res["schema"]["degraded"])
        n = self._notice()  # the transcript alone still gives the finished notice, without numbers
        self.assertEqual((n["state"], n["sources"], n["before"]), ("done", ["jsonl"], None))

    def test_same_compaction_from_both_sources_is_one_notice(self) -> None:
        done = self.now - timedelta(minutes=3)
        self._t3(("ti-1", "completed", done - timedelta(minutes=1), done))
        self._ingest(jsonl={"ts": _iso(done + timedelta(seconds=1)),
                            "detail": {"trigger": "auto", "pre_tokens": 400000, "post_tokens": 20000}})
        n = self._notice()
        self.assertEqual(n["id"], "ti-1")
        self.assertEqual(n["sources"], ["t3", "jsonl"])
        self.assertEqual((n["before"], n["after"]), (400000, 20000))

    def test_transcript_done_while_t3_still_running(self) -> None:
        started = self.now - timedelta(minutes=1)
        self._t3(("ti-1", "running", started))
        self._ingest(jsonl={"ts": _iso(self.now - timedelta(seconds=5)), "detail": {"pre_tokens": 10, "post_tokens": 2}})
        n = self._notice()
        self.assertEqual((n["id"], n["state"], n["sources"]), ("ti-1", "done", ["t3", "jsonl"]))

    def test_notice_rules(self) -> None:
        now = self.now
        t3 = {"compact_id": "x", "compact_status": "running", "compact_started_at": _iso(now - timedelta(hours=2))}
        self.assertIsNone(compaction.notice(t3, None, now))  # stale running item
        t3["compact_started_at"] = _iso(now - timedelta(seconds=10))
        self.assertIsNone(compaction.notice(t3, None, now, thread_running=False))
        self.assertEqual(compaction.notice(t3, None, now)["state"], "running")
        # A different, later compaction in the transcript wins over an older T3 one.
        t3 = {"compact_id": "x", "compact_status": "completed", "compact_started_at": _iso(now - timedelta(minutes=50)),
              "compact_completed_at": _iso(now - timedelta(minutes=49))}
        ev = {"ts": _iso(now - timedelta(minutes=2)), "ref": "r", "pre": None, "post": None}
        self.assertEqual(compaction.notice(t3, ev, now)["id"], "r")


if __name__ == "__main__":
    unittest.main()
