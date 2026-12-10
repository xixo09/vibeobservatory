"""Agent home discovery with stable profile ids.

Sources, in priority order (deduplicated by normcase(realpath) of the home on disk):
  1. T3 Code `settings.json` -> `providerInstances` (driver, displayName, enabled, config.homePath, accentColor);
     homePath is agent space and goes through OBSERVATORY_PATH_MAP only to touch the disk;
  2. standard standalone CLI homes (~/.claude, CODEX_HOME, ~/.codex);
  3. process / Windows user env fallback (CLAUDE_CONFIG_DIR);
  4. nearby Claude homes with both settings and transcripts (metadata checks only).
Without T3 (no settings.json) only 2, 3 and 4 apply.
User pins in config.json (`profiles`) override id, label, scope, color and enabled for the home they name.

The first id assigned to a canonical home is kept in <data dir>/profile_ids.json, independently of T3.
User pins override the registry without replacing its original assignment. Discovery (including the agents
CLI) writes only this local metadata, atomically and only on change. Call discover_agents(persist_ids=False)
with a Config loaded using discover=False for a strictly read-only inspection.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from . import paths

HOME = Path.home()
log = logging.getLogger("observatory.discovery")
_IDS_LOCK = threading.Lock()


@dataclass
class Agent:
    id: str
    driver: str                  # claude | codex | gemini
    home: str = ""               # agent-space path (as configured/reported)
    label: str = ""
    scope: str = "work"
    color: str = ""
    enabled: bool = True
    source: str = "standalone"   # config | t3 | orca | standalone | env | detected
    instance_id: str = ""        # T3 providerInstanceId when known
    exists: bool = False
    t3_enabled: bool | None = None  # informative: a disabled T3 instance still has history to read
    skipped: str | None = None


DRIVER_LABEL = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini"}


def stable_id(driver: str, home: str) -> str:
    """'claude' for the default ~/.claude, else '<driver>-<hash of the canonical home>'."""
    defaults = {"claude": HOME / ".claude", "codex": HOME / ".codex"}
    if driver in defaults and paths.canonical(str(defaults[driver])) == paths.canonical(home):
        return driver
    digest = hashlib.sha256(paths.canonical(home).encode("utf-8")).hexdigest()[:8]
    return f"{driver}-{digest}"


def _key(home: str, _cfg=None) -> str:
    """Dedup key of a home on disk (OBSERVATORY_PATH_MAP applies: this is I/O)."""
    return paths.same_file_key(paths.io_path(home))


T3_DRIVERS = {"claudeAgent": "claude", "claude": "claude", "codex": "codex", "antigravity": "gemini", "gemini": "gemini"}


def read_t3_settings(t3_dir) -> dict:
    """T3 settings.json, read-only. Never touches encrypted files (connection-catalog.json, secrets/)."""
    try:
        return json.loads(paths.io_path(str(Path(t3_dir) / "settings.json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def read_t3_runtime(t3_dir) -> dict:
    """host/port/origin of the local T3 server (server-runtime.json), for health and links only."""
    try:
        data = json.loads(paths.io_path(str(Path(t3_dir) / "server-runtime.json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: data.get(k) for k in ("host", "port", "origin", "serverVersion") if k in data}


def t3_instances(cfg) -> list[Agent]:
    data = read_t3_settings(cfg.t3_dir)
    inst = data.get("providerInstances")
    items = inst.items() if isinstance(inst, dict) else ((i.get("id"), i) for i in inst or [] if isinstance(i, dict))
    out = []
    for iid, v in items:
        if not iid or not isinstance(v, dict):
            continue
        driver = T3_DRIVERS.get(str(v.get("driver") or ""))
        if not driver:
            continue  # ACP registry, pi, ...: no local transcripts we read
        conf = v.get("config") if isinstance(v.get("config"), dict) else {}
        home = str(conf.get("homePath") or "")
        if driver == "claude" and not home:
            home = str(HOME / ".claude")
        if driver == "codex" and not home:
            home = str(cfg.codex_home)
        out.append(Agent(id="", driver=driver, home=home, label=str(v.get("displayName") or ""),
                         color=str(v.get("accentColor") or ""), t3_enabled=v.get("enabled") is not False,
                         source="t3", instance_id=str(iid)))
    return out


def _standalone(cfg) -> list[Agent]:
    out = [Agent(id="", driver="claude", home=str(HOME / ".claude"))]
    for home in [cfg.codex_home, *cfg.codex_extra_homes]:
        out.append(Agent(id="codex", driver="codex", home=str(home)))
    return out


def _env(cfg) -> list[Agent]:
    from .config import claude_config_dir
    value = claude_config_dir()
    return [Agent(id="", driver="claude", home=value, source="env")] if value else []


def _outside_secrets(home: Path) -> bool:
    """Do not enumerate secrets folders, including aliases into them."""
    return not any(p.casefold() == "secrets" for p in (*home.parts, *home.resolve().parts))


def _claude_home(home: Path) -> bool:
    """Recognize a home by file names only; never open settings, transcripts or credentials."""
    try:
        if not _outside_secrets(home) or not home.is_dir():
            return False
        if not ((home / ".claude.json").is_file() or (home / "settings.json").is_file()):
            return False
        projects = home / "projects"
        if not _outside_secrets(projects):
            return False
        for project in projects.iterdir():
            if _outside_secrets(project) and project.is_dir():
                if any(_outside_secrets(p) and p.is_file() for p in project.glob("*.jsonl")):
                    return True
    except (OSError, RuntimeError):
        pass
    return False


def _claude_identity(home: str) -> str | None:
    """Retain only a hash of the two installation keys, never account or credential data."""
    file = paths.io_path(home) / ".claude.json"
    if not _outside_secrets(file):
        return None
    try:
        with file.open(encoding="utf-8") as stream:
            data = json.load(stream, object_pairs_hook=lambda pairs: {
                k: v for k, v in pairs if k in ("userID", "firstStartTime") and isinstance(v, (str, int, float))})
        if not isinstance(data, dict) or not all(data.get(k) for k in ("userID", "firstStartTime")):
            return None
        return hashlib.sha256(json.dumps([data["userID"], data["firstStartTime"]]).encode()).hexdigest()
    except (OSError, ValueError, RecursionError):
        return None


def _session_ids(home: str) -> set[str]:
    """Direct transcript filenames only; no transcript contents or subagent files."""
    projects = paths.io_path(home) / "projects"
    ids: set[str] = set()
    try:
        if _outside_secrets(projects):
            for project in projects.iterdir():
                if project.is_dir() and _outside_secrets(project):
                    ids.update(p.stem for p in project.glob("*.jsonl") if p.is_file() and _outside_secrets(p))
    except (OSError, RuntimeError):
        pass
    return ids


def _skip_copies(agents: list[Agent]) -> None:
    known: list[Agent] = []
    identities: dict[str, str | None] = {}
    sessions: dict[str, set[str]] = {}
    # Explicit homes and pins are authoritative; nearby guesses must not displace them.
    for agent in sorted(agents, key=lambda a: a.source == "detected"):
        if agent.driver != "claude":
            continue
        fingerprint = _claude_identity(agent.home)
        identities[agent.home] = fingerprint
        if agent.source == "detected":
            for other in known:
                copied = bool(fingerprint and fingerprint == identities[other.home])
                if not fingerprint:
                    if agent.home not in sessions:
                        sessions[agent.home] = _session_ids(agent.home)
                    ids = sessions[agent.home]
                    if other.home not in sessions:
                        sessions[other.home] = _session_ids(other.home)
                    copied = bool(ids and len(ids & sessions[other.home]) / len(ids) > 0.8)
                if copied:
                    agent.skipped = f"copy of {other.id}"
                    agent.enabled = False
                    break
        if not agent.skipped:
            known.append(agent)


def _detected(known: list[Agent], cfg) -> list[Agent]:
    """One level of siblings of known Claude homes plus ~/.claude-*; never scan recursively."""
    hints = [a.home for a in known if a.driver == "claude" and a.home]
    hints += [p.home for p in cfg.profiles if p.driver == "claude" and p.home]
    guesses: dict[str, str] = {}
    try:
        if _outside_secrets(HOME):
            for home in sorted(HOME.glob(".claude-*")):
                guesses.setdefault(_key(str(home)), str(home))
    except (OSError, RuntimeError):
        pass
    parents: set[str] = set()
    for hint in hints:
        parent = paths.split(hint)[0]
        disk = paths.io_path(parent)
        k = _key(parent)
        if k in parents:
            continue
        parents.add(k)
        try:
            if not _outside_secrets(disk):
                continue
            for home in sorted(disk.iterdir()):
                candidate = paths.join(parent, home.name)
                guesses.setdefault(_key(candidate), candidate)
        except (OSError, RuntimeError):
            continue
    return [Agent(id="", driver="claude", home=home, source="detected")
            for home in guesses.values() if _claude_home(paths.io_path(home))]


def candidates(cfg) -> list[Agent]:
    """Raw discovered homes in priority order (before dedup and pins)."""
    out: list[Agent] = []
    from .orchestrators import enabled
    if cfg.discover_t3 and enabled(cfg, "t3"):
        out += [a for a in t3_instances(cfg) if a.driver != "gemini"]  # Antigravity homes: ingest_gemini roots
    from .ingest_orca import homes
    out += [Agent(id="", driver=r["provider"], home=r["home"], source="orca") for r in homes(cfg)]
    if cfg.discover_standalone:
        out += _standalone(cfg)
    if cfg.discover_env:
        out += _env(cfg)
    if cfg.discover_detected:
        out += _detected(out, cfg)
    return out


def _read_profile_ids(file: Path) -> dict[str, str]:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and k and isinstance(v, str) and v}


def _write_profile_ids(file: Path, ids: dict[str, str]) -> None:
    tmp = None
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=file.parent,
                                         prefix=".profile_ids.", suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            json.dump(ids, f, indent=2, sort_keys=True, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, file)
    except OSError:
        log.warning("Could not persist profile ids; discovery will retry on its next run")
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass  # a failed cleanup must not prevent read-only discovery


def discover_agents(cfg, *, persist_ids: bool = True, include_skipped: bool = False) -> list[Agent]:
    """Resolve homes and pins. persist_ids=False reads the registry without creating or changing it."""
    with _IDS_LOCK:
        return _discover_agents(cfg, persist_ids=persist_ids, include_skipped=include_skipped)


def _discover_agents(cfg, *, persist_ids: bool, include_skipped: bool) -> list[Agent]:
    file = cfg.data_dir / "profile_ids.json"
    saved_ids = _read_profile_ids(file)
    found: list[Agent] = []
    keys: dict[str, Agent] = {}
    for a in candidates(cfg):
        if not a.home:
            continue
        k = _key(a.home, cfg)
        if k in keys:
            continue
        a.exists = paths.io_path(a.home).is_dir()
        if a.source != "t3" and not a.exists:
            continue  # standalone/env guesses only count when the folder is there
        keys[k] = a
        a.id = saved_ids.get(k) or a.id or a.instance_id or stable_id(a.driver, a.home)
        found.append(a)
    # Pins: matched by home on disk, else by id / instance id.
    for pin in cfg.profiles:
        target = keys.get(_key(pin.home, cfg)) if pin.home else None
        if target is None:
            target = next((a for a in found if pin.id in (a.id, a.instance_id)), None)
        if target is None:
            if not pin.home:
                continue
            target = Agent(id=pin.id, driver=pin.driver, home=pin.home, source="config",
                           exists=paths.io_path(pin.home).is_dir())
            keys[_key(pin.home, cfg)] = target
            found.append(target)
        target.id = pin.id
        target.driver = pin.driver or target.driver
        target.label = pin.label or target.label
        target.scope = pin.scope or target.scope
        target.color = pin.color or target.color
        target.enabled = pin.enabled
        if target.source != "t3":
            target.source = "config"
    for a in found:
        if not a.label:
            a.label = DRIVER_LABEL.get(a.driver, a.driver)
    _skip_copies(found)
    ids = dict(saved_ids)
    for a in found:
        if not a.skipped:
            ids.setdefault(_key(a.home), a.id)
    if persist_ids and ids != saved_ids:
        _write_profile_ids(file, ids)
    # Same id twice (e.g. two codex homes): keep the first, the rest are extra homes of that profile.
    seen: set[tuple[str, str]] = set()
    out = []
    for a in found:
        if a.skipped and not include_skipped:
            continue
        if (a.driver, a.id) in seen and a.driver == "claude":
            continue
        seen.add((a.driver, a.id))
        out.append(a)
    return out
