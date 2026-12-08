"""Safe snapshot reader for external SQLite files and schema-tolerant T3 queries."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vibeobservatory import ingest_t3, sqlite_reader
from vibeobservatory.config import CONFIG
from vibeobservatory.db import init_db
from vibeobservatory.sqlite_reader import SqliteSource, needs_snapshot


def _wal_db(path: Path, rows: int) -> sqlite3.Connection:
    con = sqlite3.connect(str(path))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE IF NOT EXISTS t (x INTEGER)")
    con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    con.commit()
    return con


class TestSnapshot(unittest.TestCase):
    def test_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.sqlite"
            self.assertTrue(needs_snapshot(p, "snapshot"))
            self.assertFalse(needs_snapshot(p, "direct"))
            self.assertTrue(needs_snapshot(p, "auto", mapped=True))
            # Writable native folder (patched so the suite also passes inside a container).
            with mock.patch.object(sqlite_reader, "in_container", return_value=False):
                self.assertFalse(needs_snapshot(p, "auto"))
            with mock.patch.object(sqlite_reader, "in_container", return_value=True):
                self.assertTrue(needs_snapshot(p, "auto"))

    @mock.patch.object(sqlite_reader, "MIN_COPY_INTERVAL", 0)
    def test_snapshot_includes_wal_and_never_writes_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src" / "state.sqlite"
            src.parent.mkdir()
            writer = _wal_db(src, 3)  # rows live only in the -wal file (no checkpoint)
            self.assertTrue(Path(str(src) + "-wal").stat().st_size > 0)
            before = {f.name: f.stat().st_mtime_ns for f in src.parent.iterdir()}
            reader = SqliteSource(src, Path(td) / "snaps", mode="snapshot")
            con = reader.connect()
            self.assertEqual(con.execute("SELECT count(*) FROM t").fetchone()[0], 3)
            con.close()
            self.assertEqual(before, {f.name: f.stat().st_mtime_ns for f in src.parent.iterdir()})
            # Unchanged source: no new copy.
            reader.connect().close()
            self.assertEqual(reader.copies, 1)
            # New rows: copied again.
            writer.execute("INSERT INTO t VALUES (99)")
            writer.commit()
            con = reader.connect()
            self.assertEqual(con.execute("SELECT count(*) FROM t").fetchone()[0], 4)
            con.close()
            self.assertEqual(reader.copies, 2)
            writer.close()

    @mock.patch.object(sqlite_reader, "MIN_COPY_INTERVAL", 0)
    def test_falls_back_to_last_good_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "state.sqlite"
            _wal_db(src, 2).close()
            reader = SqliteSource(src, Path(td) / "snaps", mode="snapshot")
            reader.connect().close()
            # Corrupt source: the copy fails validation, the previous snapshot keeps serving.
            os.remove(src)
            Path(str(src) + "-wal").unlink(missing_ok=True)
            src.write_bytes(b"not a database" * 100)
            con = reader.connect()
            self.assertEqual(con.execute("SELECT count(*) FROM t").fetchone()[0], 2)
            con.close()
            self.assertIsNotNone(reader.last_error)

    def test_source_changing_during_copy_retries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "state.sqlite"
            _wal_db(src, 1).close()
            reader = SqliteSource(src, Path(td) / "snaps", mode="snapshot")
            real = Path.stat
            calls = {"n": 0}

            def flaky_stat(self, *a, **k):
                st = real(self, *a, **k)
                if self == src:
                    calls["n"] += 1
                    if calls["n"] == 2:  # the 'after' check of the first attempt sees a different size
                        return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid,
                                               st.st_size + 1, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
                return st

            with mock.patch.object(Path, "stat", flaky_stat):
                snap = reader.refresh()
            self.assertIsNotNone(snap)
            self.assertGreaterEqual(calls["n"], 3)


class TestT3SchemaTolerance(unittest.TestCase):
    def test_missing_tables_degrade_with_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t3 = Path(td) / "statev2.sqlite"
            con = sqlite3.connect(str(t3))
            con.executescript("""
                CREATE TABLE orchestration_v2_projection_threads (
                    thread_id TEXT PRIMARY KEY, project_id TEXT, title TEXT, provider_instance_id TEXT,
                    created_at TEXT, archived_at TEXT, updated_at TEXT, deleted_at TEXT, payload_json TEXT);
                INSERT INTO orchestration_v2_projection_threads VALUES
                    ('t1', 'p1', 'A thread', 'codex', '2026-01-01T00:00:00Z', NULL, '2026-01-01T00:00:00Z', NULL, '{}');
            """)
            con.commit()
            con.close()
            obs = init_db(Path(td) / "obs.sqlite")
            with mock.patch.multiple(CONFIG, t3_db=t3, data_dir=Path(td), sqlite_read_mode="direct"):
                res = ingest_t3.refresh(obs)
            self.assertEqual(res["threads"], 1)
            self.assertIn("provider_turns", res["schema"]["degraded"])
            self.assertIn("projection_projects", res["schema"]["missing"])
            self.assertEqual(len(res["schema"]["fingerprint"]), 12)
            self.assertEqual(obs.execute("SELECT title FROM t3_threads").fetchone()[0], "A thread")
            obs.close()

    def test_missing_t3_database(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            obs = init_db(Path(td) / "obs.sqlite")
            with mock.patch.multiple(CONFIG, t3_db=Path(td) / "nope.sqlite", data_dir=Path(td)):
                self.assertEqual(ingest_t3.refresh(obs)["t3"], "missing")
            obs.close()


if __name__ == "__main__":
    unittest.main()
