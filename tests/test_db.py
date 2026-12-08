"""Schema helpers: indexes the fleet poll depends on, also on databases created before they existed."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from vibeobservatory.db import init_db


def _plan(con: sqlite3.Connection, sql: str) -> str:
    return " | ".join(r[3] for r in con.execute("EXPLAIN QUERY PLAN " + sql))


class TestIndexes(unittest.TestCase):
    def test_fleet_lookups_use_indexes_on_new_and_existing_databases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "observatory.sqlite"
            con = init_db(path)
            # An existing database from an older release: the indexes are missing.
            con.execute("DROP INDEX ix_t3_native_thread")
            con.execute("DROP INDEX ix_sessions_parent")
            con.commit()
            con.close()
            con = init_db(path)
            try:
                names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
                self.assertIn("ix_t3_native_thread", names)
                self.assertIn("ix_sessions_parent", names)
                plan = _plan(con, "SELECT s.session_key FROM t3_native n JOIN sessions s ON s.native_id = n.native_id"
                                  " WHERE n.thread_id = 'x' AND s.agent_kind = 'main' ORDER BY s.last_at DESC LIMIT 1")
                self.assertIn("ix_t3_native_thread", plan)
                plan = _plan(con, "SELECT session_key FROM sessions WHERE parent_session_key = 'x'")
                self.assertIn("ix_sessions_parent", plan)
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()
