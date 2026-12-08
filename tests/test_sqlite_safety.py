"""The source folder of an external SQLite database is never written; URIs, UNC paths, copy pacing, shared
snapshots and WSL detection."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from vibeobservatory import sqlite_reader, t3_backends
from vibeobservatory.db import connect
from vibeobservatory.sqlite_reader import SqliteSource, is_unc, needs_snapshot, sqlite_uri

ODD_NAMES = ["plain", "with#hash", "with%20pct", "with space", "50%"] + ([] if os.name == "nt" else ["with?q"])


def _listing(folder: Path) -> dict:
    return {f.name: (f.stat().st_size, f.stat().st_mtime_ns) for f in folder.iterdir()}


def _closed_wal_db(path: Path, rows: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (x INTEGER)")
    c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    c.commit()
    c.close()  # last connection: WAL checkpointed, -wal and -shm removed


def _open_writer(path: Path, rows: int) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, check_same_thread=False)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA wal_autocheckpoint=0")
    c.execute("CREATE TABLE IF NOT EXISTS t (x INTEGER)")
    c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    c.commit()
    return c


def _count(con: sqlite3.Connection) -> int:
    try:
        return con.execute("SELECT count(*) FROM t").fetchone()[0]
    finally:
        con.close()


class TestSourceFolderUntouched(unittest.TestCase):
    def test_closed_wal_database_is_read_through_a_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for name in ODD_NAMES:
                db = Path(td) / name / "statev2.sqlite"
                _closed_wal_db(db)
                before = _listing(db.parent)
                for mode in ("direct", "auto", "snapshot"):
                    src = SqliteSource(db, Path(td) / "snaps", mode=mode)
                    self.assertEqual(_count(src.connect()), 3, (name, mode))
                    self.assertEqual(_listing(db.parent), before, (name, mode))
                self.assertEqual(src.last_read, "snapshot")

    def test_open_wal_database_is_read_directly_without_new_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "with#hash" / "statev2.sqlite"
            writer = _open_writer(db, 4)
            try:
                names = sorted(f.name for f in db.parent.iterdir())
                self.assertIn("statev2.sqlite-wal", names)
                src = SqliteSource(db, Path(td) / "snaps", mode="direct")
                self.assertEqual(_count(src.connect()), 4)
                self.assertEqual(src.last_read, "direct")
                self.assertEqual(src.copies, 0)
                self.assertEqual(sorted(f.name for f in db.parent.iterdir()), names)
            finally:
                writer.close()

    def test_rollback_journal_database_is_read_directly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "x" / "legacy.sqlite"
            db.parent.mkdir()
            c = sqlite3.connect(db)
            c.execute("CREATE TABLE t (x INTEGER)")
            c.execute("INSERT INTO t VALUES (1)")
            c.commit()
            c.close()
            before = _listing(db.parent)
            src = SqliteSource(db, Path(td) / "snaps", mode="direct")
            self.assertEqual(_count(src.connect()), 1)
            self.assertEqual(src.last_read, "direct")
            self.assertEqual(_listing(db.parent), before)

    def test_owner_closing_while_we_open_falls_back_to_a_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "src" / "statev2.sqlite"
            writer = _open_writer(db, 2)
            try:
                real = sqlite_reader._identity
                calls = {"n": 0}

                def recreated(path):
                    calls["n"] += 1
                    ident = real(path)
                    return ident if calls["n"] <= 2 else (ident, "recreated")  # changed after the first read

                src = SqliteSource(db, Path(td) / "snaps", mode="direct")
                with mock.patch.object(sqlite_reader, "_identity", recreated):
                    self.assertEqual(_count(src.connect()), 2)
                self.assertEqual(src.last_read, "snapshot")
                self.assertEqual(src.copies, 1)
            finally:
                writer.close()


class TestUris(unittest.TestCase):
    def test_special_characters_are_escaped(self) -> None:
        uri = sqlite_uri(Path("/data/a#b/c?d/e%f g.sqlite"), mode="ro")
        for part in ("%23", "%3F", "%25", "%20"):
            self.assertIn(part, uri)
        self.assertTrue(uri.endswith("?mode=ro"))
        self.assertEqual(uri.count("?"), 1)

    def test_unc_uri_has_an_empty_authority(self) -> None:
        self.assertTrue(sqlite_uri(r"\\wsl.localhost\Ubuntu\home\u\db.sqlite").startswith(
            "file:////wsl.localhost/Ubuntu/home/u/db.sqlite"))
        self.assertIn("/wsl%24/", sqlite_uri(r"\\wsl$\Ubuntu\db.sqlite"))

    def test_own_database_in_an_odd_folder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for name in ODD_NAMES:
                path = Path(td) / name / "observatory.sqlite"
                rw = connect(path)
                rw.execute("CREATE TABLE t (x)")
                rw.execute("INSERT INTO t VALUES (7)")
                rw.commit()
                rw.close()
                ro = connect(path, readonly=True)
                self.assertEqual(ro.execute("SELECT x FROM t").fetchone()[0], 7, name)
                ro.close()


class TestUncPaths(unittest.TestCase):
    def test_wsl_and_network_paths_use_a_snapshot(self) -> None:
        for p in (r"\\wsl.localhost\Ubuntu\home\u\.t3\userdata\statev2.sqlite", r"\\wsl$\Ubuntu\home\u\statev2.sqlite",
                  "//wsl.localhost/Ubuntu/home/u/statev2.sqlite", r"\\?\UNC\server\share\statev2.sqlite"):
            self.assertTrue(is_unc(p), p)
            with mock.patch.object(sqlite_reader, "in_container", return_value=False), \
                    mock.patch.object(sqlite_reader.os, "access", return_value=True):
                self.assertTrue(needs_snapshot(Path(p), "auto"), p)
            self.assertFalse(needs_snapshot(Path(p), "direct"), p)
        for p in (r"C:\Users\dev\.t3\userdata\statev2.sqlite", "/home/dev/statev2.sqlite", r"\\?\C:\x\db.sqlite"):
            self.assertFalse(is_unc(p), p)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestCopyPacing(unittest.TestCase):
    def test_at_most_one_copy_per_interval_and_backoff_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "src" / "statev2.sqlite"
            writer = _open_writer(db, 1)
            clock = _Clock()
            src = SqliteSource(db, Path(td) / "snaps", mode="snapshot")
            with mock.patch.object(sqlite_reader.time, "monotonic", clock):
                self.assertEqual(_count(src.connect()), 1)
                writer.execute("INSERT INTO t VALUES (2)")
                writer.commit()
                clock.now += 30
                self.assertEqual(_count(src.connect()), 1)  # changed, but copied 30 s ago: last snapshot
                self.assertEqual(src.copies, 1)
                clock.now += 31
                self.assertEqual(_count(src.connect()), 2)
                self.assertEqual(src.copies, 2)
                # Failing copies: wait 60 s, then 120 s, serving the last good snapshot meanwhile.
                writer.execute("INSERT INTO t VALUES (3)")
                writer.commit()
                attempts = {"n": 0}

                def broken(*a, **k):
                    attempts["n"] += 1
                    raise OSError("copy failed")

                with mock.patch.object(sqlite_reader.shutil, "copyfile", broken):
                    clock.now += 61
                    self.assertEqual(_count(src.connect()), 2)
                    first = attempts["n"]
                    self.assertGreater(first, 0)
                    clock.now += 59
                    src.connect().close()
                    self.assertEqual(attempts["n"], first)
                    clock.now += 2
                    src.connect().close()
                    second = attempts["n"]
                    self.assertGreater(second, first)
                    clock.now += 100  # second failure: 120 s
                    src.connect().close()
                    self.assertEqual(attempts["n"], second)
                    self.assertIsNotNone(src.last_error)
                clock.now += 21
                self.assertEqual(_count(src.connect()), 3)
                self.assertIsNone(src.last_error)
            writer.close()

    def test_direct_mode_is_not_paced(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "src" / "statev2.sqlite"
            writer = _open_writer(db, 1)
            try:
                src = SqliteSource(db, Path(td) / "snaps", mode="direct")
                for n in range(2, 5):
                    writer.execute("INSERT INTO t VALUES (?)", (n,))
                    writer.commit()
                    self.assertEqual(_count(src.connect()), n)
            finally:
                writer.close()

    @mock.patch.object(sqlite_reader, "MIN_COPY_INTERVAL", 0)
    def test_two_instances_share_a_snapshot_without_corrupting_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "src" / "statev2.sqlite"
            writer = _open_writer(db, 200)
            snaps = Path(td) / "snaps"
            readers = [SqliteSource(db, snaps, mode="snapshot") for _ in range(2)]
            stop = threading.Event()

            def write() -> None:  # a busy owner, but not so busy that no copy ever sees a stable source
                n = 0
                while not stop.wait(0.003):
                    n += 1
                    writer.execute("INSERT INTO t VALUES (?)", (n,))
                    writer.commit()

            def refresh(r: SqliteSource) -> None:
                for _ in range(25):
                    r._sig = None  # as a separate process would see it
                    r.refresh()

            w = threading.Thread(target=write)
            w.start()
            workers = [threading.Thread(target=refresh, args=(r,)) for r in readers]
            for t in workers:
                t.start()
            for t in workers:
                t.join()
            stop.set()
            w.join()
            writer.close()
            snap = readers[0].snap
            con = sqlite3.connect(sqlite_uri(snap, mode="ro"), uri=True)
            try:
                self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertGreaterEqual(con.execute("SELECT count(*) FROM t").fetchone()[0], 200)
            finally:
                con.close()
            self.assertEqual(sorted(f.name for f in snaps.iterdir()), [snap.name])  # no temporary copy left


class TestWslDetection(unittest.TestCase):
    def test_container_on_the_wsl2_kernel_is_not_wsl(self) -> None:
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, {"WSL_DISTRO_NAME": "Ubuntu"}):
            with mock.patch.object(sqlite_reader, "in_container", return_value=True):
                self.assertFalse(sqlite_reader.in_wsl())
                self.assertFalse(t3_backends.in_wsl())
            with mock.patch.object(sqlite_reader, "in_container", return_value=False):
                self.assertTrue(sqlite_reader.in_wsl())
                self.assertTrue(t3_backends.in_wsl())


if __name__ == "__main__":
    unittest.main()
