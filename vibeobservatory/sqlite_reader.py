"""Read-only access to other applications' SQLite databases (T3 statev2.sqlite, Antigravity summaries).

The source folder is never written: no file is created, changed or removed there.

Two modes:
- direct: `mode=ro` on the live file, only while its owner has it open in WAL mode (`-wal` and `-shm` present).
  SQLite would create `-wal` and `-shm` next to a closed WAL database even in read-only mode, so when they are
  missing the read goes through a snapshot instead.
- snapshot: copy `.sqlite` + `-wal` (never `-shm`) into our data dir when their size or mtime changed (at most
  every MIN_COPY_INTERVAL seconds, backing off after failures), verify the source did not change during the copy,
  fold the WAL into the copy and validate it; on any failure keep serving the last known-good snapshot. Each copy
  goes to a temporary name of its own and replaces the snapshot atomically, so two instances sharing a data dir do
  not mix their copies. Default ("auto") on cross-OS, network or read-only locations (WSL `/mnt/c`, `\\\\wsl$`
  and other UNC paths, Docker bind mounts), where WAL reads can be inconsistent without raising an error.

Not covered in direct mode: if the owner closes between our check and our first read (a window of a few
milliseconds), SQLite recreates `-wal`/`-shm`; the read then falls back to a snapshot but those two files stay
until the owner opens the database again. A direct reader also takes its read lock in the owner's `-shm`, as any
SQLite reader does, and while our connection is open the owner closing leaves its `-wal`/`-shm` in place.
"""
from __future__ import annotations

import glob
import hashlib
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlencode

log = logging.getLogger("observatory.sqlite_reader")

MIN_COPY_INTERVAL = 60.0    # seconds between two snapshot copies of a changing source
MAX_BACKOFF = 15 * 60.0     # longest wait after repeated copy failures
_STALE_TMP = 3600.0         # temporary copies older than this were left by a crashed process
_DRIVE_RX = re.compile(r"^[A-Za-z]:")


def in_container() -> bool:
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def in_wsl() -> bool:
    """True in a WSL distribution; False in a container, even one running on the WSL 2 kernel (Docker Desktop)."""
    if not sys.platform.startswith("linux") or in_container():
        return False
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    for proc in ("/proc/sys/kernel/osrelease", "/proc/version"):
        try:
            if "microsoft" in Path(proc).read_text(encoding="utf-8", errors="ignore").lower():
                return True
        except OSError:
            continue
    return False


def is_unc(path: str | os.PathLike) -> bool:
    """`\\\\server\\share\\...` (also `\\\\wsl.localhost\\...` and `\\\\wsl$\\...`) or its forward-slash form."""
    p = str(path)
    if p[:8].upper() in ("\\\\?\\UNC\\", "//?/UNC/"):
        return True
    return p.startswith(("\\\\", "//")) and not p.startswith(("\\\\?\\", "//?/", "\\\\.\\", "//./"))


def sqlite_uri(path: str | os.PathLike, **params: str | int) -> str:
    """`file:` URI for sqlite3.connect(uri=True) with the path percent-encoded, so `#`, `?`, `%` and spaces in folder
    names are part of the path instead of starting the query, the fragment or an escape."""
    p = str(path)
    if p.startswith(("\\\\?\\", "//?/")):  # Win32 long-path prefix: SQLite takes the plain path
        p = p[4:]
        if p.upper().startswith("UNC\\"):
            p = "\\\\" + p[4:]
    if not is_unc(p):
        p = os.path.abspath(p)
    s = p.replace("\\", "/") if os.name == "nt" or is_unc(p) else p
    if _DRIVE_RX.match(s):
        s = "/" + s                     # C:/x -> /C:/x
    elif s.startswith("//"):
        s = "//" + s                    # UNC: empty authority, then //server/share/...
    uri = "file:" + quote(s, safe="/:")
    if params:
        uri += "?" + urlencode(params)
    return uri


def needs_snapshot(path: Path, mode: str = "auto", mapped: bool = False) -> bool:
    """Whether `path` should be read through a snapshot copy."""
    if mode == "snapshot":
        return True
    if mode == "direct":
        return False
    p = str(path)
    if mapped or in_container() or is_unc(p):
        return True
    if in_wsl() and p.startswith("/mnt/"):
        return True
    try:
        return not os.access(path.parent, os.W_OK)  # read-only mount: SQLite cannot even keep its -shm
    except OSError:
        return True


def _sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def _identity(path: Path) -> tuple | None:
    """Which file is at `path` (a deleted and recreated file gets a new one)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    # Not ctime: on POSIX it changes with every write to the file.
    return st.st_dev, st.st_ino, getattr(st, "st_birthtime_ns", None)


def is_wal(path: Path) -> bool:
    """WAL-mode database according to its header (file format versions 2 = WAL, 1 = rollback journal)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(20)
    except OSError:
        return False
    return len(head) == 20 and head[:16] == b"SQLite format 3\x00" and 2 in (head[18], head[19])


class SqliteSource:
    """One external database, read in direct or snapshot mode."""

    def __init__(self, path: Path, snapshot_dir: Path, mode: str = "auto", mapped: bool = False,
                 validate_sql: str = "SELECT count(*) FROM sqlite_master") -> None:
        self.path = Path(path)
        self.mode = mode
        self.mapped = mapped
        self.snapshot_dir = Path(snapshot_dir)
        self.validate_sql = validate_sql
        tag = hashlib.sha256(str(self.path).encode("utf-8")).hexdigest()[:10]
        self.snap = self.snapshot_dir / f"{self.path.stem}-{tag}.sqlite"
        self._sig: tuple | None = None
        self._next_copy = 0.0       # monotonic time before which no new copy is attempted
        self._failures = 0
        self.last_error: str | None = None
        self.last_read: str | None = None   # direct | snapshot: how the latest connect() was served
        self.copies = 0

    @property
    def snapshot_mode(self) -> bool:
        return needs_snapshot(self.path, self.mode, self.mapped)

    def exists(self) -> bool:
        return self.path.is_file()

    def _sidecars(self) -> tuple[Path, Path]:
        return self.path.with_name(self.path.name + "-wal"), self.path.with_name(self.path.name + "-shm")

    def _connect_direct(self, timeout: float) -> sqlite3.Connection | None:
        """mode=ro on the live file while its owner keeps the WAL open; None when that is not safe right now."""
        wal, shm = self._sidecars()
        before = (_identity(wal), _identity(shm))
        if None in before and is_wal(self.path):
            return None  # closed WAL database: even read-only, SQLite would create -wal/-shm here
        con = sqlite3.connect(sqlite_uri(self.path, mode="ro"), uri=True, timeout=timeout, check_same_thread=False)
        try:
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()  # opens -wal/-shm now, not later
        except sqlite3.Error:
            con.close()
            raise
        if (_identity(wal), _identity(shm)) != before:
            # The owner closed between the check and the read, and SQLite recreated the files: read a snapshot.
            con.close()
            log.warning("%s was closed while opening it read-only: reading a snapshot instead", self.path.name)
            return None
        con.row_factory = sqlite3.Row
        return con

    def connect(self, timeout: float = 5.0) -> sqlite3.Connection | None:
        """Read-only connection, or None when the database is missing and no good snapshot exists."""
        if not self.snapshot_mode:
            if not self.exists():
                return None
            con = self._connect_direct(timeout)
            if con is not None:
                self.last_read = "direct"
                return con
        snap = self.refresh()
        if snap is None:
            return None
        con = sqlite3.connect(sqlite_uri(snap, mode="ro"), uri=True, timeout=timeout, check_same_thread=False)
        con.row_factory = sqlite3.Row
        self.last_read = "snapshot"
        return con

    def _tmp_name(self) -> Path:
        return self.snap.with_name(f"{self.snap.name}.{os.getpid()}-{secrets.token_hex(4)}.new")

    def _clean_stale(self) -> None:
        cutoff = time.time() - _STALE_TMP
        for f in self.snapshot_dir.glob(f"{glob.escape(self.snap.name)}.*.new*"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass

    def refresh(self) -> Path | None:
        """Bring the snapshot up to date when the source changed. Returns the good snapshot, if any."""
        wal = self._sidecars()[0]
        sig = (_sig(self.path), _sig(wal))
        good = self.snap if self.snap.is_file() else None
        if sig[0] is None:
            return good
        if sig == self._sig and good:
            return good
        now = time.monotonic()
        if now < self._next_copy:  # copied recently or failing: keep serving what we have
            return good
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self._clean_stale()
        tmp = self._tmp_name()      # private to this attempt: another instance never writes into it
        tmp_wal = tmp.with_name(tmp.name + "-wal")
        extra = [tmp_wal, tmp.with_name(tmp.name + "-shm"), tmp.with_name(tmp.name + "-journal")]
        self.last_error = None
        try:
            for attempt in range(3):
                try:
                    for f in (tmp, *extra):
                        f.unlink(missing_ok=True)
                    shutil.copyfile(self.path, tmp)
                    if sig[1] is not None:
                        shutil.copyfile(wal, tmp_wal)
                    after = (_sig(self.path), _sig(wal))
                    if after != sig:  # mutated mid-copy: try again with the new signature
                        sig = after
                        continue
                    self._finalize(tmp)
                    os.replace(tmp, self.snap)
                    self._sig = sig
                    self.copies += 1
                    self.last_error = None
                    self._failures = 0
                    self._next_copy = time.monotonic() + MIN_COPY_INTERVAL
                    return self.snap
                except (OSError, sqlite3.Error) as exc:
                    self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                    log.warning("snapshot of %s failed (attempt %d): %s", self.path.name, attempt + 1, self.last_error)
        finally:
            for f in (tmp, *extra):
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass
        if self.last_error is None:
            self.last_error = "source kept changing during the copy"
        self._failures += 1
        self._next_copy = time.monotonic() + min(MAX_BACKOFF, MIN_COPY_INTERVAL * 2 ** (self._failures - 1))
        return good  # last known-good snapshot

    def _finalize(self, tmp: Path) -> None:
        """Fold the copied WAL into the copy, switch it to a rollback journal and validate it."""
        con = sqlite3.connect(str(tmp))
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            con.execute("PRAGMA journal_mode=DELETE")
            con.execute(self.validate_sql).fetchall()
        finally:
            con.close()
        for suffix in ("-wal", "-shm"):
            tmp.with_name(tmp.name + suffix).unlink(missing_ok=True)

    def status(self) -> dict:
        return {"mode": "snapshot" if self.snapshot_mode else "direct", "read": self.last_read,
                "copies": self.copies, "error": self.last_error}
