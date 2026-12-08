"""Incremental line reader with persisted offsets (append-only JSONL files)."""
from __future__ import annotations

import json
import os
import sqlite3
from typing import Iterator

# Read size. A big transcript is read and parsed one block at a time, with the offset saved after each block, so
# memory stays around a few blocks whatever the file size (a single line longer than a block is kept whole).
BLOCK_SIZE = 16 * 1024 * 1024


def long_path(path: str) -> str:
    p = os.path.abspath(path)
    if os.name == "nt" and not p.startswith("\\\\?\\"):
        if p.startswith("\\\\"):
            return "\\\\?\\UNC\\" + p[2:]
        return "\\\\?\\" + p
    return p


def json_object(raw: bytes | str) -> dict | None:
    """The line as a JSON object, or None when it is not JSON or is valid JSON of another type (list, string,
    number...): ingesters skip such lines instead of failing on them, which would block the file for good."""
    try:
        d = json.loads(raw)
    except (ValueError, RecursionError):  # ValueError covers UnicodeDecodeError
        return None
    return d if isinstance(d, dict) else None


def _save(con: sqlite3.Connection, path: str, offset: int, size: int, mtime: float, line_no: int) -> None:
    con.execute(
        "INSERT INTO ingest_state (file_path, offset, size, mtime, line_no) VALUES (?,?,?,?,?)"
        " ON CONFLICT(file_path) DO UPDATE SET offset=excluded.offset, size=excluded.size, mtime=excluded.mtime,"
        " line_no=excluded.line_no",
        (path, offset, size, mtime, line_no))


def _read(lp: str, pos: int, n: int) -> bytes:
    # Open per block: no handle stays open on the transcript while the caller ingests (Windows would refuse to
    # delete or rename it meanwhile).
    with open(lp, "rb") as fh:
        fh.seek(pos)
        return fh.read(n)


def new_lines(con: sqlite3.Connection, path: str, block_size: int = BLOCK_SIZE) -> Iterator[tuple[int, bytes]]:
    """Yield (line_no, raw_line) appended since the last call. Reads up to the size seen at the start, one block at a
    time; the offset of each block is saved once the caller has taken all its lines (same transaction as what the
    caller writes), and a trailing line without its newline is left for the next call."""
    lp = long_path(path)
    try:
        st = os.stat(lp)
    except OSError:
        return
    row = con.execute("SELECT offset, size, mtime, line_no FROM ingest_state WHERE file_path = ?", (path,)).fetchone()
    offset, line_no = (row["offset"], row["line_no"]) if row else (0, 0)
    if row and st.st_size == row["size"] and st.st_mtime == row["mtime"]:
        return
    if st.st_size < offset:  # truncated or rewritten: start again (inserts are idempotent)
        offset, line_no = 0, 0
    end_at = st.st_size
    pos = offset                # next byte to read
    parts: list[bytes] = []     # start of a line not finished yet (several blocks only for a line longer than a block)
    while pos < end_at:
        try:
            chunk = _read(lp, pos, min(block_size, end_at - pos))
        except OSError:
            break
        if not chunk:  # shrank while reading: the next call sees the new size
            break
        pos += len(chunk)
        nl = chunk.rfind(b"\n")
        if nl < 0:
            parts.append(chunk)
            continue
        parts.append(chunk[:nl + 1])
        data = b"".join(parts)
        parts = [chunk[nl + 1:]] if nl + 1 < len(chunk) else []
        del chunk
        for raw in data.split(b"\n"):
            if raw.strip():
                line_no += 1
                yield line_no, raw
        offset += len(data)
        del data
        _save(con, path, offset, offset, st.st_mtime, line_no)
    _save(con, path, offset, st.st_size if offset == end_at else offset, st.st_mtime, line_no)
