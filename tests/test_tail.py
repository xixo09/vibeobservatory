"""Block-wise tail reader and transcripts with valid JSON lines that are not objects."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from vibeobservatory import ingest_claude, ingest_codex, ingest_gemini, tail
from vibeobservatory.db import init_db
from vibeobservatory.store import Store


def _mem() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE ingest_state (file_path TEXT PRIMARY KEY, offset INTEGER NOT NULL, size INTEGER NOT NULL,"
                " mtime REAL NOT NULL, session_key TEXT, line_no INTEGER NOT NULL DEFAULT 0)")
    return con


def _state(con: sqlite3.Connection, path: Path) -> tuple:
    r = con.execute("SELECT offset, size, line_no FROM ingest_state WHERE file_path = ?", (str(path),)).fetchone()
    return tuple(r) if r else ()


class TestBlockReader(unittest.TestCase):
    def test_blocks_keep_every_line_once_and_save_the_offset_per_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "t.jsonl"
            lines = [f'{{"n": {i}, "pad": "{"x" * (i % 7)}"}}'.encode() for i in range(200)]
            f.write_bytes(b"\n".join(lines) + b"\n")
            con = _mem()
            got, offsets = [], []
            for n, raw in tail.new_lines(con, str(f), block_size=64):
                got.append(raw)
                offsets.append(_state(con, f)[:1])
            self.assertEqual(got, lines)
            self.assertEqual([n for n, _ in enumerate(got, 1)][-1], 200)
            # Offsets were saved while reading (one per block), always on a line boundary.
            saved = sorted({o[0] for o in offsets if o})
            self.assertGreater(len(saved), 10)
            data = f.read_bytes()
            self.assertTrue(all(data[o - 1:o] == b"\n" for o in saved))
            self.assertEqual(_state(con, f), (len(data), len(data), 200))
            self.assertEqual(list(tail.new_lines(con, str(f), block_size=64)), [])  # unchanged: nothing

    def test_line_longer_than_the_block_and_partial_tail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "t.jsonl"
            big = json.dumps({"big": "y" * 1000}).encode()
            f.write_bytes(b'{"a": 1}\n' + big + b'\n{"b": 2}\n{"partial": ')
            con = _mem()
            first = [raw for _, raw in tail.new_lines(con, str(f), block_size=100)]
            self.assertEqual(first, [b'{"a": 1}', big, b'{"b": 2}'])
            off, size, n = _state(con, f)
            self.assertEqual(n, 3)
            self.assertEqual(off, size)  # the unfinished line is not consumed and the size forces a re-read
            with f.open("ab") as fh:
                fh.write(b'3}\n{"c": 4}\n')
            second = list(tail.new_lines(con, str(f), block_size=100))
            self.assertEqual(second, [(4, b'{"partial": 3}'), (5, b'{"c": 4}')])

    def test_an_interrupted_read_resumes_after_the_last_finished_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "t.jsonl"
            lines = [f'{{"n": {i}}}'.encode() for i in range(50)]
            f.write_bytes(b"\n".join(lines) + b"\n")
            con = _mem()
            seen = []
            gen = tail.new_lines(con, str(f), block_size=40)
            for _, raw in gen:
                seen.append(raw)
                if len(seen) == 20:
                    break  # the caller fails mid-way: only finished blocks keep their offset
            gen.close()
            rest = [raw for _, raw in tail.new_lines(con, str(f), block_size=40)]
            # Nothing is lost; lines of the unfinished block come again (inserts are idempotent), earlier ones do not.
            self.assertEqual(sorted(set(seen + rest), key=lines.index), lines)
            self.assertEqual(rest, lines[lines.index(rest[0]):])
            self.assertLessEqual(lines.index(rest[0]), 20)

    def test_json_object(self) -> None:
        self.assertEqual(tail.json_object(b'{"a": 1}'), {"a": 1})
        for raw in (b"[]", b"[1, 2]", b'"text"', b"42", b"null", b"true", b"{bad", b"\xff\xfe", b"[" * 100_000):
            self.assertIsNone(tail.json_object(raw), raw[:10])


class TestNonObjectLines(unittest.TestCase):
    """A valid JSON line that is not an object (or a payload that is not one) is skipped, not fatal."""

    def _ingest_twice(self, ingest, path: Path, append: str) -> tuple[int, int]:
        con = init_db(path.parent / "obs.sqlite")
        store = Store(con)
        first = ingest(store, str(path))
        con.commit()
        with path.open("a", encoding="utf-8") as fh:
            fh.write(append + "\n")
        second = ingest(store, str(path))
        con.commit()
        self.assertEqual(_state(con, path)[0], path.stat().st_size)  # the whole file is consumed
        con.close()
        return first, second

    def test_claude(self) -> None:
        def line(i: int) -> str:
            return json.dumps({"type": "assistant", "uuid": f"a{i}", "timestamp": "2026-12-08T10:00:00.000Z",
                               "message": {"id": f"m{i}", "content": [{"type": "tool_use", "id": f"tu{i}", "name": "Read",
                                                                       "input": {"file_path": f"/home/dev/x/f{i}.py"}}]}})
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "projects" / "x" / "44444444-4444-4444-4444-444444444444.jsonl"
            f.parent.mkdir(parents=True)
            weird = ["[]", '"text"', "7", "null", json.dumps({"type": "assistant", "message": [1]}),
                     json.dumps({"type": "attachment", "attachment": "x"}),
                     json.dumps({"type": "attachment", "attachment": {"type": "instructions", "files": ["x"]}}),
                     json.dumps({"type": "system", "subtype": "compact_boundary", "compactMetadata": []})]
            f.write_text("\n".join([line(1), *weird, line(2)]) + "\n", encoding="utf-8")
            self.assertEqual(self._ingest_twice(lambda s, p: ingest_claude.ingest_file(s, "claude-main", p), f, line(3)),
                             (2, 1))

    def test_codex(self) -> None:
        def item(i: int) -> str:
            return json.dumps({"type": "event_msg", "timestamp": "2026-12-08T10:00:00.000Z", "ordinal": i,
                               "payload": {"type": "item_completed", "item": {"id": f"c{i}", "type": "CommandExecution",
                                                                              "command": ["git", "status"], "exit_code": 0}}})
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "rollout-2026-12-08-55555555-5555-5555-5555-555555555555.jsonl"
            weird = ["[]", "3", json.dumps({"type": "event_msg", "payload": [1, 2]}),
                     json.dumps({"type": "event_msg", "payload": "text"}),
                     json.dumps({"type": "event_msg", "payload": {"type": "item_completed", "item": [1]}}),
                     json.dumps({"type": "world_state", "payload": {"state": "x"}})]
            f.write_text("\n".join([item(1), *weird, item(2)]) + "\n", encoding="utf-8")
            self.assertEqual(self._ingest_twice(ingest_codex.ingest_file, f, item(3)), (2, 1))

    def test_gemini(self) -> None:
        def prompt(i: int) -> str:
            return json.dumps({"step_index": i, "type": "USER_INPUT", "created_at": "2026-12-08T10:00:00Z",
                               "content": f"question {i}"})
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "home" / "brain" / "66666666-6666-6666-6666-666666666666" / ".system_generated" / "logs" \
                / "transcript.jsonl"
            f.parent.mkdir(parents=True)
            f.write_text("\n".join([prompt(0), "[]", '"x"', "1.5", prompt(4)]) + "\n", encoding="utf-8")
            self.assertEqual(self._ingest_twice(lambda s, p: ingest_gemini.ingest_file(s, "t3-code", p), f, prompt(5)),
                             (2, 1))


if __name__ == "__main__":
    unittest.main()
