"""Deterministic collector: initial import, then polling of transcripts and the T3 database."""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from . import config, ingest_claude, ingest_codex, ingest_gemini, ingest_herdr, ingest_orca, ingest_t3, local_registry
from .config import CONFIG
from .db import init_db
from .store import Store

log = logging.getLogger("observatory.collector")
ARCHIVE_POLL_SECONDS = 10.0


class Collector:
    def __init__(self, notify: Callable[[dict], None] | None = None):
        self.con = init_db(CONFIG.db_path)
        self.store = Store(self.con, notify)
        self.notify = notify
        self.status = {"phase": "starting", "files_total": 0, "files_done": 0, "files_hot": 0, "events": 0,
                       "last_cycle": None, "t3": None, "errors": 0}
        self._stop = threading.Event()
        self._files: list[tuple[str, str, str]] = []  # (provider, profile, path)
        self._known_files: set[str] = set()
        self._hot_until: dict[str, float] = {}
        self._last_discover = 0.0
        self._last_t3 = 0.0
        self._last_cold = 0.0
        self._last_archived = 0.0
        self.last_cycle_mono: float | None = None

    # ------------------------------------------------------------------
    def discover(self) -> None:
        files = [("claude", prof, p) for prof, p in ingest_claude.discover()]
        files += [("codex", "codex", p) for p in ingest_codex.discover()]
        files += [("gemini", entry, p) for entry, p in ingest_gemini.discover()]
        now = time.monotonic()
        paths = {p for _, _, p in files}
        for p in paths - self._known_files:
            # Brand-new files stay hot immediately so new sessions stream live.
            self._hot_until[p] = now + CONFIG.hot_window_seconds
        self._known_files = paths
        for gone in set(self._hot_until) - paths:
            self._hot_until.pop(gone, None)
        self._files = files
        self.status["files_total"] = len(files)
        self._last_discover = now

    def _seed_hot_files(self) -> None:
        """Keep recently modified files hot right after startup without scanning cold history every 2 s."""
        cutoff_wall = time.time() - CONFIG.hot_window_seconds
        now = time.monotonic()
        hot_paths = {
            r[0] for r in self.con.execute("SELECT file_path FROM ingest_state WHERE mtime >= ?", (cutoff_wall,))
        }
        self._hot_until = {p: now + CONFIG.hot_window_seconds for p in self._known_files if p in hot_paths}

    def _ingest(self, provider: str, profile: str, path: str) -> int:
        try:
            if provider == "claude":
                return ingest_claude.ingest_file(self.store, profile, path)
            if provider == "gemini":
                return ingest_gemini.ingest_file(self.store, profile, path)
            return ingest_codex.ingest_file(self.store, path)
        except Exception:  # keep collecting; one bad file must not stop the rest
            self.status["errors"] += 1
            log.exception("ingest failed: %s", path)
            return 0

    def refresh_t3(self) -> None:
        try:
            self.status["t3"] = ingest_t3.refresh(self.con)
        except Exception as exc:
            self.status["t3"] = {"error": str(exc)[:200]}
            log.exception("t3 refresh failed")
        self._last_t3 = time.monotonic()
        for name, module in (("orca", ingest_orca), ("herdr", ingest_herdr)):
            try:
                self.status[name] = module.refresh(self.con)
            except Exception as exc:
                self.status[name] = {"error": type(exc).__name__}
                log.warning("%s refresh failed: %s", name, type(exc).__name__)
        ingest_orca.refresh_entrypoints(self.con)

    def refresh_local(self) -> None:
        try:
            local_registry.refresh(self.con)
        except Exception:
            self.status["errors"] += 1
            log.exception("local session registry failed")

    def refresh_archived(self) -> None:
        """Archived state set in each app, and Codex thread names. It walks every Codex rollout, so the live loop runs it every 10 s, not each cycle."""
        self._last_archived = time.monotonic()
        for name, module in (("claude", ingest_claude), ("codex", ingest_codex), ("gemini", ingest_gemini)):
            try:
                module.refresh_archived(self.store)
            except Exception:
                self.status["errors"] += 1
                log.exception("%s archive refresh failed", name)
        try:
            ingest_codex.refresh_titles(self.store)
        except Exception:
            self.status["errors"] += 1
            log.exception("codex title refresh failed")

    def _mark_running_t3_hot(self, now: float) -> None:
        """Keep transcripts of currently running T3 threads hot so resumed cold sessions stream immediately."""
        for (path,) in self.con.execute(
            """SELECT s.source_file FROM sessions s
               JOIN t3_native n ON n.native_id = s.native_id
               JOIN t3_threads t ON t.thread_id = n.thread_id
               WHERE t.run_status = 'running' AND s.source_file IS NOT NULL"""
        ):
            if path in self._known_files:
                self._hot_until[path] = now + CONFIG.hot_window_seconds

    def cycle(self) -> int:
        now = time.monotonic()
        if now - self._last_discover > 10:
            try:
                if config.maybe_reload():
                    self._last_discover = 0.0  # new profiles or homes: rediscover now
            except Exception:
                log.exception("config reload failed; keeping the previous configuration")
            self.discover()
            now = time.monotonic()
        self.refresh_local()
        if now - self._last_archived >= ARCHIVE_POLL_SECONDS:
            self.refresh_archived()
        cold_sweep = (now - self._last_cold) >= CONFIG.cold_poll_seconds
        if cold_sweep:
            targets = self._files
            self._last_cold = now
        else:
            targets = [item for item in self._files if self._hot_until.get(item[2], 0.0) >= now]
        n = 0
        for provider, profile, path in targets:
            changes_before = self.con.total_changes
            added = self._ingest(provider, profile, path)
            if added:
                n += added
            if added or self.con.total_changes != changes_before:
                self._hot_until[path] = now + CONFIG.hot_window_seconds
        touched = self.store.pop_touched()
        if touched:
            self.store.refresh_stats(touched)
        self.con.commit()
        # Snapshot mode copies the T3 database when it changes: poll it less often.
        t3_every = CONFIG.t3_poll_seconds * (5 if ingest_t3.t3_source().snapshot_mode else 1)
        if now - self._last_t3 > t3_every:
            self.refresh_t3()
            self._mark_running_t3_hot(now)
        if touched and self.store.live and self.notify:
            self.notify({"type": "sessions", "session_keys": sorted(touched)})
        self.status["files_hot"] = sum(1 for _, _, p in self._files if self._hot_until.get(p, 0.0) >= now)
        self.status["events"] += n
        self.status["last_cycle"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        return n

    def initial_import(self) -> None:
        self.status["phase"] = "importing"
        self.discover()
        self.status["files_total"] = len(self._files)
        self.refresh_t3()
        self.refresh_local()
        for i, (provider, profile, path) in enumerate(self._files, 1):
            self.status["events"] += self._ingest(provider, profile, path)
            self.status["files_done"] = i
            if i % 50 == 0:
                touched = self.store.pop_touched()
                if touched:
                    self.store.refresh_stats(touched)
                self.con.commit()
        self.refresh_archived()
        touched = self.store.pop_touched()
        if touched:
            self.store.refresh_stats(touched)
        self.con.commit()
        self._seed_hot_files()
        # Native ids and entrypoints become available only after the transcripts were imported.
        self.refresh_t3()
        self._mark_running_t3_hot(time.monotonic())
        self._last_cold = time.monotonic()
        self.status["files_hot"] = len(self._hot_until)
        self.status["phase"] = "live"
        self.store.live = True

    def run(self) -> None:
        self.initial_import()
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self.cycle()
                self.last_cycle_mono = time.monotonic()
            except Exception as exc:  # the thread must survive a bad cycle (locked db, vanished file...)
                self.status["errors"] += 1
                self.status["last_error"] = f"{time.strftime('%H:%M:%S')} {type(exc).__name__}: {str(exc)[:160]}"
                log.exception("collector cycle failed")
                try:
                    self.con.rollback()
                except Exception:
                    pass
            self._stop.wait(max(0.2, CONFIG.poll_seconds - (time.monotonic() - started)))

    def start(self) -> threading.Thread:
        th = threading.Thread(target=self.run, name="collector", daemon=True)
        th.start()
        return th

    def stop(self) -> None:
        self._stop.set()
