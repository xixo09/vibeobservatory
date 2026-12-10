"""Read-only validation of imported links: --expect provider:native-id=orchestrator[:source]."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from vibeobservatory.sqlite_reader import sqlite_uri


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--expect", action="append", required=True)
    args = parser.parse_args()
    con = sqlite3.connect(sqlite_uri(args.database, mode="ro"), uri=True)
    con.row_factory = sqlite3.Row
    failed = False
    try:
        for expected in args.expect:
            key, harness = expected.split("=", 1)
            provider, sid = key.split(":", 1)
            name, _, source = harness.partition(":")
            rows = [dict(r) for r in con.execute(
                "SELECT s.session_key,l.orchestrator,l.evidence,l.source,l.relation,l.local"
                " FROM sessions s JOIN session_orchestrator_links l ON l.provider=s.provider AND l.native_id=s.native_id"
                " WHERE s.provider=? AND s.native_id=? AND l.orchestrator=? ORDER BY l.source", (provider, sid, name))]
            matched = any(r["evidence"] == "observed" and r["local"] and (not source or r["source"] == source) for r in rows)
            print(json.dumps({"expected": expected, "ok": matched, "links": rows}))
            failed |= not matched
    finally:
        con.close()
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
