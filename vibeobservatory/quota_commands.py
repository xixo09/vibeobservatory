"""Optional zero-token quota commands. No shell, no credentials read, no hooks added, no model requests.

Only normalized readings and attempt times are persisted in Observatory's own data folder.
The API schedules bounded daemon workers and immediately returns the last known reading.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import paths
from .quota import Account, Reading, _is_stale, _iso, _num, _parse, make_window, window_group
from .sqlite_reader import sqlite_uri

TIMEOUT_SECONDS = 30
ACTIVE_SECONDS = 24 * 60 * 60
MAX_WORKERS = 3
HOOKLESS_SETTINGS = '{"disableAllHooks":true}'  # Claude /usage: do not run the user's hooks


class UnsafeUsage(ValueError):
    """The CLI did not guarantee a local, zero-cost command; disable it for this account."""


def _claude_reset(text: str, now: datetime) -> str | None:
    """Known English CLI dates, in the reported IANA zone; unknown dates stay explicitly unknown."""
    direct = _parse(text)
    if direct:
        return _iso(direct)
    match = re.fullmatch(r"\s*(.*?)\s*\(([^()]+)\)\s*", text)
    if not match:
        return None
    try:
        zone = timezone.utc if match[2] in ("UTC", "Etc/UTC") else ZoneInfo(match[2])
    except (ZoneInfoNotFoundError, ValueError):
        return None
    local = now.astimezone(zone)
    value = match[1].strip().lower()
    # 8pm, 8:50pm, 20:50, Dec 10, 8:50pm (optional year).
    clock = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", value)
    if not clock:
        return None
    hour, minute = int(clock[1]), int(clock[2] or 0)
    if clock[3]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if clock[3] == "pm" else 0)
    prefix = value[:clock.start()].strip(" ,")
    try:
        date = local
        if prefix:
            months = {m: i for i, m in enumerate(
                ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
            day = re.fullmatch(r"([a-z]+)\s+(\d{1,2})(?:,?\s+(\d{4}))?", prefix)
            if not day or day[1][:3] not in months:
                return None
            date = local.replace(year=int(day[3] or local.year), month=months[day[1][:3]], day=int(day[2]))
        reset = date.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if not prefix and reset < local:
            reset += timedelta(days=1)
        elif prefix and not day[3] and reset < local - timedelta(days=180):
            reset = reset.replace(year=reset.year + 1)
        return _iso(reset)
    except ValueError:
        return None


def parse_claude_usage(doc: dict, now: datetime) -> Reading:
    if doc.get("local_command") != "usage" or _num(doc.get("total_cost_usd")) != 0:
        raise UnsafeUsage("unsafe_claude_usage")
    if doc.get("is_error"):
        raise ValueError("command_failed")
    windows = []
    for line in str(doc.get("result") or "").splitlines():
        match = re.fullmatch(r"\s*([^:\n]+):\s*(\d+(?:\.\d+)?)\s*%\s*used\b.*?[·•-]\s*resets\s+(.+?)\s*", line, re.I)
        if not match:
            continue
        label = match[1].strip()
        kind = "weekly" if "week" in label.lower() else "session" if "session" in label.lower() else "other"
        w = make_window(kind, label, 10080 if kind == "weekly" else 300 if kind == "session" else None,
                        float(match[2]), _claude_reset(match[3], now), now)
        if w:
            windows.append(w)
    if not windows:
        raise ValueError("unrecognized_usage")
    return Reading("claude_usage", _iso(now), windows)


def parse_agy_usage(doc: dict, now: datetime) -> Reading:
    command = doc.get("command") or {}
    if doc.get("status") != "SUCCESS" or command.get("name") != "usage":
        raise ValueError("command_failed")
    windows = []
    for group in (command.get("data") or {}).get("groups") or []:
        for bucket in group.get("buckets") or []:
            fraction = _num(bucket.get("remaining_fraction"))
            if fraction is None or not 0 <= fraction <= 1:
                continue
            kind = bucket.get("window")
            w = make_window(kind, bucket.get("name"), {"weekly": 10080, "5h": 300}.get(kind),
                            100 * (1 - fraction), bucket.get("reset_time"), now,
                            window_group("gemini", bucket.get("id")))
            if w:
                windows.append(w)
    if not windows:
        raise ValueError("unrecognized_usage")
    return Reading("agy_usage", _iso(now), windows)


def _policy(cfg) -> dict:
    """Saved consent takes effect immediately, before the collector reloads Config."""
    try:
        value = json.loads((cfg.data_dir / "config.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except FileNotFoundError:
        return {"quota_commands_consent": cfg.quota_commands_consent, "quota_commands": cfg.quota_commands,
                "quota_command_agy": cfg.quota_command_agy, "quota_command_claude": cfg.quota_command_claude}
    except (OSError, ValueError):
        return {}  # fail closed


def commands_enabled(cfg) -> bool:
    policy = _policy(cfg)
    if policy.get("quota_commands_consent") != "accepted":
        return False
    # With T3 present its fresh cache wins in quota.collect(); commands only cover readings it left stale.
    return policy.get("quota_commands") is not False


def query_allowed(cfg, account: Account) -> bool:
    return commands_enabled(cfg) and ((account.driver == "claude" and _policy(cfg).get("quota_command_claude", True)) or
                                     (account.driver == "gemini" and _policy(cfg).get("quota_command_agy", True)))


def recent_activity(cfg, now: datetime) -> list[dict]:
    """Only timestamps, profile ids and source paths from our own DB; never open a provider database."""
    if not cfg.db_path or not Path(cfg.db_path).is_file():
        return []
    try:
        con = sqlite3.connect(sqlite_uri(Path(cfg.db_path), mode="ro"), uri=True, timeout=0.1)
        try:
            return [{"profile": r[0], "home_source": r[1], "last_at": r[2]} for r in con.execute(
                "SELECT profile,source_file,MAX(COALESCE(last_at,started_at)) FROM sessions "
                "WHERE COALESCE(last_at,started_at)>=? GROUP BY profile,source_file",
                (_iso(now - timedelta(seconds=ACTIVE_SECONDS)),))]
        finally:
            con.close()
    except sqlite3.Error:
        return []


def active(account: Account, rows: list[dict], now: datetime) -> bool:
    for row in rows:
        stamp = _parse(row.get("last_at"))
        if stamp is None or not 0 <= (now - stamp).total_seconds() <= ACTIVE_SECONDS:
            continue
        source = row.get("home_source")
        if source:
            if any(paths.is_under(str(paths.io_path(source)), str(h)) for h in account.homes):
                return True
        elif row.get("profile") in {p["id"] for p in account.profiles}:
            return True
    return False


def _native_home(home: Path) -> bool:
    value = str(home)
    if os.name == "nt":
        return paths.kind(value) == paths.WINDOWS  # WSL/UNC homes require a separate native process
    return paths.kind(value) == paths.POSIX and not value.startswith("/mnt/")


def command_home(account: Account) -> Path | None:
    native = "windows" if os.name == "nt" else "posix"
    if account.environment and account.environment != native:
        return None  # a path map must not turn a foreign account into a native command target
    return next((h for h in account.homes if _native_home(h)), None)


def preferred_account(account: Account, rows: list[dict]) -> Account:
    """For a shared Claude account, query the home with the newest observed activity first."""
    def rank(home: Path):
        stamps = [r.get("last_at") or "" for r in rows if r.get("home_source") and
                  paths.is_under(str(paths.io_path(r["home_source"])), str(home))]
        return max(stamps, default="")
    return replace(account, homes=sorted(account.homes, key=rank, reverse=True))


def _registry_path() -> str:
    """Windows: the user and machine PATH as stored now, which a process started earlier does not see."""
    if os.name != "nt":
        return ""
    import winreg
    parts = []
    for root, key in ((winreg.HKEY_CURRENT_USER, r"Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(root, key) as handle:
                parts.append(os.path.expandvars(str(winreg.QueryValueEx(handle, "Path")[0])))
        except OSError:
            pass
    return os.pathsep.join(p for p in parts if p)


def find_cli(name: str) -> str | None:
    """PATH first, then the PATH stored in the registry now and the native installers' user folder (~/.local/bin):
    a server started before the installer updated PATH would otherwise never find the CLI."""
    found = shutil.which(name)
    if found:
        return found
    stored = _registry_path()
    found = shutil.which(name, path=stored) if stored else None
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / (name + ".exe" if os.name == "nt" else name)
    return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None


def run_command(account: Account, cfg, now: datetime) -> Reading:
    if not query_allowed(cfg, account):
        raise ValueError("quota_commands_not_allowed")
    data_dir = cfg.data_dir
    home = command_home(account)
    if not home:
        raise ValueError("foreign_environment")
    executable = find_cli("claude" if account.driver == "claude" else "agy")
    if not executable or Path(executable).suffix.lower() in (".cmd", ".bat", ".ps1"):
        raise ValueError("cli_unavailable")  # never silently start a shell on Windows
    keep = {"PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "WINDIR",
            "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "TZ", "XDG_CONFIG_HOME", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS",
            "CLAUDE_CODE_GIT_BASH_PATH", "PROGRAMFILES", "PATHEXT", "COMSPEC"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    if account.driver == "claude":
        # /usage is a local command, but Claude still starts a session and runs the home's SessionStart hooks.
        # Settings passed here apply to this invocation only and are never saved.
        # --strict-mcp-config without --mcp-config: no MCP server is started for this check.
        args = [executable, "-p", "/usage", "--no-session-persistence", "--output-format", "json",
                "--settings", HOOKLESS_SETTINGS, "--strict-mcp-config"]
        env["CLAUDE_CONFIG_DIR"] = str(home)
    elif account.driver == "gemini":
        # agy has no documented home selector. Only query the native CLI's default account.
        defaults = [Path.home() / ".gemini" / "antigravity-cli"]
        if not any(paths.same_file_key(home) == paths.same_file_key(d) for d in defaults):
            raise ValueError("unsupported_home")
        args = [executable, "usage", "--json"]
    else:
        raise ValueError("unsupported_command")
    cwd = data_dir / "quota-work"
    cwd.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT_SECONDS,
                            cwd=cwd, env=env, shell=False, encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("command_failed")
    doc = json.loads(result.stdout)
    if not isinstance(doc, dict):
        raise ValueError("unrecognized_usage")
    return parse_claude_usage(doc, now) if account.driver == "claude" else parse_agy_usage(doc, now)


class CommandManager:
    def __init__(self, data_dir: Path) -> None:
        self.dir = data_dir
        self.lock = threading.Lock()
        self.running: set[str] = set()
        self.state: dict[str, dict] = {}
        try:
            doc = json.loads((data_dir / "quota_commands.json").read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                self.state = {k: v for k, v in doc.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "quota_commands.json.tmp"
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(self.dir / "quota_commands.json")

    def clear_disabled(self) -> None:
        """A new consent decision re-enables sources disabled by an unsafe /usage response."""
        with self.lock:
            changed = False
            for entry in self.state.values():
                if entry.get("disabled"):
                    entry["disabled"] = False
                    entry["warning"] = None
                    changed = True
            if changed:
                try:
                    self._save()
                except OSError:
                    pass

    def warning(self, account: Account) -> str | None:
        with self.lock:
            return self.state.get(account.id, {}).get("warning")

    def _read(self, entry: dict, now: datetime) -> Reading | None:
        data = entry.get("reading")
        if not isinstance(data, dict):
            return None
        try:
            r = Reading(**data)
            r.windows = [make_window(w["kind"], w["label"], w["duration_mins"], w["used_percent"],
                                     w["resets_at"], now, w.get("group")) for w in r.windows]
            r.windows = [w for w in r.windows if w]
            return r
        except (TypeError, KeyError):
            return None

    def select_and_schedule(self, cfg, account: Account, fallback: Reading | None,
                            rows: list[dict], now: datetime) -> Reading | None:
        allowed = query_allowed(cfg, account)
        with self.lock:
            entry = self.state.get(account.id, {})
            cached = self._read(entry, now)
            reading = max((r for r in (cached, fallback) if r and r.windows),
                          key=lambda r: r.checked_at or "", default=fallback)
            checked = _parse(reading.checked_at) if reading else None
            attempt = _parse(entry.get("attempt_at"))
            stale = checked is None or not reading.windows or _is_stale(reading, now)
            due = attempt is None or (now - attempt).total_seconds() >= max(5, cfg.quota_command_interval_minutes) * 60
            if (allowed and stale and due and not entry.get("disabled") and command_home(account)
                    and account.id not in self.running and len(self.running) < MAX_WORKERS and active(account, rows, now)):
                entry["attempt_at"] = _iso(now)
                self.state[account.id] = entry
                self.running.add(account.id)
                try:
                    self._save()
                    threading.Thread(target=self._worker, args=(preferred_account(account, rows), now, cfg), daemon=True,
                                     name="quota-command").start()
                except (OSError, RuntimeError):
                    self.running.discard(account.id)
                    entry["warning"] = "command_failed"
            if reading is None and account.id in self.state:
                return Reading("claude_usage" if account.driver == "claude" else "agy_usage")
            return reading

    def _worker(self, account: Account, now: datetime, cfg) -> None:
        reading, warning, disabled = None, None, False
        try:
            if not query_allowed(cfg, account):
                return  # consent may have been revoked after this worker was queued
            reading = run_command(account, cfg, now)
        except UnsafeUsage:
            warning, disabled = "unsafe_claude_usage", True
        except ValueError as exc:
            warning = str(exc) if str(exc) in ("cli_unavailable", "unrecognized_usage") else "command_failed"
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
            warning = "command_failed"
        finally:
            with self.lock:
                entry = self.state[account.id]
                entry.update(warning=warning, disabled=disabled)
                if reading:
                    entry["reading"] = asdict(reading)
                self.running.discard(account.id)
                try:
                    self._save()
                except OSError:
                    entry["warning"] = "command_failed"


_MANAGERS: dict[str, CommandManager] = {}
_MANAGERS_LOCK = threading.Lock()


def command_manager(cfg) -> CommandManager:
    key = str(cfg.data_dir.resolve())
    with _MANAGERS_LOCK:
        if key not in _MANAGERS:
            _MANAGERS[key] = CommandManager(cfg.data_dir)
        return _MANAGERS[key]
