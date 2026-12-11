"""Setup & Settings: the user-editable part of `<data dir>/config.json`.

Editable from the UI: agent pins (label, enabled), Knowledge Vault folders, scopes (folder trees with their own
kind, e.g. client / private), the visibility of the secrets audit and the euro rate of the estimated cost
(manual USD-per-EUR rate, opt-in daily ECB update; see fx.py). Every other key of config.json is preserved
as-is. Scope changes classify new events; history keeps its scope until a re-import. Writes are atomic
(temporary file + replace) and keep the previous file as `config.json.bak`. Detection and redaction of
secrets stay always on; `secrets_visible` only hides the audit in the UI.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import sys
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from . import fx, orchestrators, paths
from .config import SCHEMA_VERSION, Config, load_config
from .discovery import discover_agents
from .security import access_token

ID_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
KIND_RX = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
DRIVERS = {"claude", "codex", "gemini"}
MAX_VAULTS = 20
MAX_SCOPES = 50
_SAVE_LOCK = threading.Lock()
log = logging.getLogger("observatory.settings")


class QuotaConsentError(ValueError):
    """Command switches cannot be enabled before the user accepts consumption queries."""


class AgentPin(BaseModel):
    id: str = Field(max_length=80)
    driver: str
    home: str = Field(default="", max_length=600)
    label: str = Field(default="", max_length=60)
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RX.match(v):
            raise ValueError("invalid agent id")
        return v

    @field_validator("driver")
    @classmethod
    def _driver(cls, v: str) -> str:
        if v not in DRIVERS:
            raise ValueError("unknown driver")
        return v

    @field_validator("home", "label")
    @classmethod
    def _text(cls, v: str) -> str:
        if "\x00" in v or "\n" in v:
            raise ValueError("control characters are not allowed")
        return v.strip()


def _clean_folder(p: str) -> str:
    p = (p or "").strip()
    if len(p) > 600 or "\x00" in p or "\n" in p:
        raise ValueError("invalid folder")
    if p and not paths.is_abs(p):
        raise ValueError(f"folder must be an absolute path: {p[:60]}")
    return p


class ScopeIn(BaseModel):
    """A folder tree with its own scope kind (agent-space path, as the agents write it)."""
    root: str = Field(max_length=600)
    kind: str = Field(default="private", max_length=32)
    label_mode: str = "clear"
    name: str = Field(default="", max_length=60)

    @field_validator("root")
    @classmethod
    def _root(cls, v: str) -> str:
        v = _clean_folder(v)
        if not v:
            raise ValueError("scope root is required")
        return v

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if not KIND_RX.match(v):
            raise ValueError("scope kind: lowercase letters, digits, '-' or '_' (e.g. client, private)")
        return v

    @field_validator("label_mode")
    @classmethod
    def _mode(cls, v: str) -> str:
        if v not in ("clear", "label"):
            raise ValueError("label_mode must be 'clear' or 'label'")
        return v

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if "\x00" in v or "\n" in v:
            raise ValueError("control characters are not allowed")
        return v.strip()


class FxIn(BaseModel):
    """Euro conversion of the estimated cost: a manual USD-per-EUR rate (or back to the built-in one) and the
    opt-in daily ECB update."""
    usd_per_eur: float | None = Field(default=None, ge=fx.MIN_RATE, le=fx.MAX_RATE)
    reset_rate: bool = False
    auto_update: bool | None = None


class OrchestratorsIn(BaseModel):
    mode: Literal["auto", "manual"] = "auto"
    enabled: list[Literal["t3", "orca", "herdr"]] = Field(default_factory=lambda: list(orchestrators.NAMES), max_length=3)


class SettingsIn(BaseModel):
    """PUT /api/settings body. Omitted fields keep their current value; {} only creates the file."""
    agents: list[AgentPin] | None = Field(default=None, max_length=50)
    vault_roots: list[str] | None = Field(default=None, max_length=MAX_VAULTS)
    secrets_visible: bool | None = None
    scopes: list[ScopeIn] | None = Field(default=None, max_length=MAX_SCOPES)
    fx: FxIn | None = None
    orchestrators: OrchestratorsIn | None = None
    quota_commands: bool | None = None
    quota_commands_consent: Literal["accepted", "declined"] | None = None
    quota_command_agy: bool | None = None
    quota_command_claude: bool | None = None
    quota_command_interval_minutes: int | None = Field(default=None, ge=5)

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, v: list[ScopeIn] | None) -> list[ScopeIn] | None:
        if v is None:
            return v
        seen: set[str] = set()
        for s in v:
            key = paths.canonical(s.root)
            if key in seen:
                raise ValueError(f"duplicate scope root: {s.root[:60]}")
            seen.add(key)
        return v

    @field_validator("vault_roots")
    @classmethod
    def _vaults(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        out = [p for p in (_clean_folder(x) for x in v) if p]
        return list(dict.fromkeys(out))


def obsidian_vaults() -> list[str]:
    """Vault folders listed in Obsidian's own obsidian.json, read-only (hints for the Setup step)."""
    home = Path.home()
    candidates = []
    if os.name == "nt":
        candidates.append(Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "obsidian" / "obsidian.json")
    elif sys.platform == "darwin":
        candidates.append(home / "Library" / "Application Support" / "obsidian" / "obsidian.json")
    else:
        candidates.append(Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "obsidian" / "obsidian.json")
        candidates.append(home / ".var" / "app" / "md.obsidian.Obsidian" / "config" / "obsidian" / "obsidian.json")
    out: list[str] = []
    for f in candidates:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        vaults = data.get("vaults") if isinstance(data, dict) else None
        for v in (vaults or {}).values() if isinstance(vaults, dict) else []:
            if isinstance(v, dict) and isinstance(v.get("path"), str) and v["path"]:
                out.append(v["path"])
    return list(dict.fromkeys(out))


def view(cfg: Config) -> dict:
    """What Setup / Settings show: discovered agents, vault folders, secrets visibility."""
    agents = [{"id": a.id, "driver": a.driver, "home": a.home, "label": a.label, "color": a.color or None,
               "source": a.source, "enabled": a.enabled, "exists": a.exists, "t3_enabled": a.t3_enabled,
               "skipped": a.skipped}
              for a in discover_agents(cfg, include_skipped=True)]
    return {"config_file": bool(cfg.loaded_from), "agents": agents, "vault_roots": list(cfg.vault_roots),
            "quota_commands": cfg.quota_commands_consent == "accepted" and cfg.quota_commands is not False,
            "quota_command_agy": cfg.quota_commands_consent == "accepted" and cfg.quota_command_agy,
            "quota_command_claude": cfg.quota_commands_consent == "accepted" and cfg.quota_command_claude,
            "quota_commands_consent": cfg.quota_commands_consent,
            "quota_command_interval_minutes": cfg.quota_command_interval_minutes,
            "vault_hints": [p for p in obsidian_vaults() if p not in cfg.vault_roots],
            "secrets_visible": bool(cfg.secrets_visible),
            "scopes": [{"root": s.root, "kind": s.kind, "label_mode": s.label_mode, "name": s.name} for s in cfg.scopes],
            "auth": bool(access_token()), "fx": fx_view(cfg), "orchestrators": orchestrators.view(cfg)}


def fx_view(cfg: Config) -> dict:
    state = fx.read_state(cfg.data_dir)
    return {**fx.current(cfg), "manual": cfg.fx_usd_per_eur if fx.valid_rate(cfg.fx_usd_per_eur) else None,
            "last_attempt": state.get("last_attempt"), "last_error": state.get("last_error")}


def _quarantine_corrupt(f: Path, reason: str) -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = f.with_name(f"config.json.corrupt-{stamp}")
    if target.exists():
        target = f.with_name(f"config.json.corrupt-{stamp}-{secrets.token_hex(2)}")
    f.replace(target)
    log.warning("corrupt config.json renamed to %s (%s)", target.name, reason)


def _read(f: Path) -> dict:
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"schema_version": SCHEMA_VERSION}
    except ValueError as exc:
        _quarantine_corrupt(f, str(exc))
        return {"schema_version": SCHEMA_VERSION}
    if not isinstance(data, dict):
        _quarantine_corrupt(f, "not a JSON object")
        return {"schema_version": SCHEMA_VERSION}
    return data


def merge(data: dict, body: SettingsIn, scopes: dict[str, str] | None = None) -> dict:
    """New config.json document: the old one with the edited keys replaced. Agent pins are matched by id."""
    out = dict(data)
    out.setdefault("schema_version", SCHEMA_VERSION)
    previous_consent = out.get("quota_commands_consent")
    consent = body.quota_commands_consent or previous_consent
    if body.quota_commands_consent is not None:
        out["quota_commands_consent"] = body.quota_commands_consent
    if consent != "accepted" and any(getattr(body, k) is True for k in (
            "quota_commands", "quota_command_agy", "quota_command_claude")):
        raise QuotaConsentError("quota commands require accepted consent")
    if consent == "accepted" and previous_consent != "accepted":
        out["quota_commands"] = out["quota_command_agy"] = True
        out["quota_command_claude"] = True
    for key in ("quota_commands", "quota_command_agy", "quota_command_claude", "quota_command_interval_minutes"):
        value = getattr(body, key)
        if value is not None:
            out[key] = value
    if consent != "accepted":
        for key in ("quota_commands", "quota_command_agy", "quota_command_claude"):
            if key in out or consent == "declined":
                out[key] = False
    if body.orchestrators is not None:
        out["orchestrators"] = body.orchestrators.model_dump()
    if body.vault_roots is not None:
        out["vault_roots"] = body.vault_roots
    if body.secrets_visible is not None:
        out["secrets_visible"] = body.secrets_visible
    if body.scopes is not None:
        out["scopes"] = [{k: v for k, v in s.model_dump().items() if v != "" or k == "root"} for s in body.scopes]
        # Pre-schema keys would be merged back into `scopes` on load: the list written here replaces them.
        out.pop("client_roots", None)
        out.pop("private_roots", None)
    if body.fx is not None:
        cur = dict(out.get("fx") or {}) if isinstance(out.get("fx"), dict) else {}
        if body.fx.reset_rate:
            cur.pop("usd_per_eur", None)
            cur.pop("date", None)
        elif body.fx.usd_per_eur is not None:
            cur["usd_per_eur"] = round(body.fx.usd_per_eur, 6)
            cur["date"] = date.today().isoformat()
        if body.fx.auto_update is not None:
            cur["auto_update"] = body.fx.auto_update
        out["fx"] = cur
    if body.agents is not None:
        pins = [dict(p) for p in out.get("profiles") or [] if isinstance(p, dict)]
        def home_key(home: object) -> str | None:
            return paths.same_file_key(paths.io_path(home)) if isinstance(home, str) and home else None

        for a in body.agents:
            # Same rule as discovery: a pin belongs to its home. Two agents can share an id (a T3 Codex instance
            # and the standalone ~/.codex), so matching by id alone would switch off the wrong one.
            key = home_key(a.home)
            pin = next((p for p in pins if key and home_key(p.get("home")) == key), None)
            if pin is None:
                pin = next((p for p in pins if p.get("id") == a.id and (not key or not p.get("home"))), None)
            if pin is None:
                pin = {"id": a.id, "driver": a.driver, "home": a.home}
                if scopes and scopes.get(a.id):
                    pin["scope"] = scopes[a.id]  # keep the scope the agent has today (legacy keys included)
                pins.append(pin)
            elif a.home and not pin.get("home"):
                pin["home"] = a.home
            pin["label"] = a.label
            pin["enabled"] = a.enabled
        out["profiles"] = pins
    return out


def save(data_dir: Path, body: SettingsIn, cfg: Config) -> dict:
    """Write config.json atomically (previous copy in config.json.bak). Returns the resulting view.

    The running collector notices the new mtime and reloads on its next cycle; the view returned here comes from
    a fresh load, so the request thread never swaps the live configuration under the collector."""
    with _SAVE_LOCK:
        return _save(data_dir, body, cfg)


def _save(data_dir: Path, body: SettingsIn, cfg: Config) -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    f = data_dir / "config.json"
    doc = merge(_read(f), body, {a.id: a.scope for a in discover_agents(cfg)})
    tmp = f.with_name(f".config.json.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        json.loads(tmp.read_text(encoding="utf-8"))  # never replace a good file with a broken one
        if f.exists():
            shutil.copy2(f, f.with_name("config.json.bak"))
        os.replace(tmp, f)
    finally:
        tmp.unlink(missing_ok=True)
    return view(load_config(data_dir))
