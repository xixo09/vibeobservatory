"""Agent home discovery with stable profile ids.

Sources, in priority order (deduplicated by normcase(realpath) of the home on disk):
  1. T3 Code `settings.json` -> `providerInstances` (driver, displayName, enabled, config.homePath, accentColor);
     homePath is agent space and goes through OBSERVATORY_PATH_MAP only to touch the disk;
  2. standard standalone CLI homes (~/.claude, CODEX_HOME, ~/.codex);
  3. process env fallback (CLAUDE_CONFIG_DIR), lowest priority.
Without T3 (no settings.json) only 2 and 3 apply.
User pins in config.json (`profiles`) override id, label, scope, color and enabled for the home they name.

The id stored in sessions.profile is immutable: a pinned id, else a stable id derived from the home path,
never a display name.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from . import paths

HOME = Path.home()


@dataclass
class Agent:
    id: str
    driver: str                  # claude | codex | gemini
    home: str = ""               # agent-space path (as configured/reported)
    label: str = ""
    scope: str = "work"
    color: str = ""
    enabled: bool = True
    source: str = "standalone"   # config | t3 | standalone | env
    instance_id: str = ""        # T3 providerInstanceId when known
    exists: bool = False
    t3_enabled: bool | None = None  # informative: a disabled T3 instance still has history to read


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
    value = os.environ.get("CLAUDE_CONFIG_DIR")
    return [Agent(id="", driver="claude", home=value, source="env")] if value else []


def candidates(cfg) -> list[Agent]:
    """Raw discovered homes in priority order (before dedup and pins)."""
    out: list[Agent] = []
    if cfg.discover_t3:
        out += [a for a in t3_instances(cfg) if a.driver != "gemini"]  # Antigravity homes: ingest_gemini roots
    if cfg.discover_standalone:
        out += _standalone(cfg)
    if cfg.discover_env:
        out += _env(cfg)
    return out


def discover_agents(cfg) -> list[Agent]:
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
        if not a.id:
            a.id = a.instance_id or stable_id(a.driver, a.home)
        if not a.label:
            a.label = DRIVER_LABEL.get(a.driver, a.driver)
    # Same id twice (e.g. two codex homes): keep the first, the rest are extra homes of that profile.
    seen: set[tuple[str, str]] = set()
    out = []
    for a in found:
        if (a.driver, a.id) in seen and a.driver == "claude":
            continue
        seen.add((a.driver, a.id))
        out.append(a)
    return out
