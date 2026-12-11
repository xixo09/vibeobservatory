"""Configuration: deployment knobs from env/CLI, user preferences from `<data dir>/config.json` (schema_version 1).

Nothing personal lives here: defaults are generic and every user rule (profiles, vaults, scopes, state files)
comes from the local, unversioned `config.json` (see `config.example.json`).

`CONFIG` is a process-wide object that modules read at call time. `reload_config()` / `set_config()` update it
in place, so `from .config import CONFIG` references stay valid. Changing classification rules (scopes, vaults,
state files) applies to new events; historical events keep the category they were stored with until a re-import.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

from . import paths

SCHEMA_VERSION = 1
ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
APP_NAME = "vibeobservatory"
log = logging.getLogger("observatory.config")


# ---------------------------------------------------------------- locations
def _platform_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(HOME / "AppData" / "Local")
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return HOME / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share") / APP_NAME


def resolve_data_dir(explicit: str | os.PathLike | None = None) -> Path:
    """--data-dir / OBSERVATORY_DATA_DIR, then ./data of a source checkout, then the OS user data dir."""
    value = explicit or os.environ.get("OBSERVATORY_DATA_DIR")
    if value:
        return Path(os.path.expandvars(str(value))).expanduser()
    if (ROOT / "data").is_dir() and (ROOT / "pyproject.toml").is_file():
        return ROOT / "data"
    return _platform_data_dir()


def load_dotenv(data_dir: Path) -> None:
    """Optional `<data dir>/.env` (KEY=VALUE lines). Never overrides variables already set."""
    f = data_dir / ".env"
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        if k and k not in os.environ:
            os.environ[k] = v.strip().strip('"').strip("'")


def _registry_user_env(name: str) -> str | None:
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def codex_home_default() -> Path:
    """CODEX_HOME from the process, then the user environment in the registry, then ~/.codex."""
    value = os.environ.get("CODEX_HOME") or _registry_user_env("CODEX_HOME")
    return Path(os.path.expandvars(value)) if value else HOME / ".codex"


def claude_config_dir() -> str | None:
    """CLAUDE_CONFIG_DIR from the process, then the Windows user environment."""
    value = os.environ.get("CLAUDE_CONFIG_DIR") or _registry_user_env("CLAUDE_CONFIG_DIR")
    return str(Path(os.path.expandvars(value)).expanduser()) if value else None


def t3_dir_default() -> Path:
    value = os.environ.get("OBSERVATORY_T3_DIR")
    return Path(os.path.expandvars(value)).expanduser() if value else HOME / ".t3" / "userdata"


# ---------------------------------------------------------------- model
@dataclass
class Scope:
    """A folder tree with its own scope kind. `client` scopes name the first folder below the root as the client."""
    root: str
    kind: str = "private"            # client | private | any custom kind (stored in sessions.scope)
    label_mode: str = "clear"        # clear: names as-is; label: opaque labels (clients only)
    name: str = ""                   # prefix for project labels ('Clients/<name>/...'); default: root folder name

    @property
    def display(self) -> str:
        return self.name or paths.basename(self.root) or self.root


@dataclass
class Profile:
    """User pin/override for an agent home. `id` is stored in sessions.profile and must never change."""
    id: str
    driver: str = "claude"           # claude | codex | gemini
    home: str = ""
    label: str = ""
    scope: str = "work"
    color: str = ""
    enabled: bool = True


@dataclass
class Config:
    data_dir: Path = field(default_factory=resolve_data_dir)
    db_path: Path | None = None
    t3_dir: Path = field(default_factory=t3_dir_default)
    t3_db: Path | None = None
    # User pins/overrides for agent homes (stable ids, labels, scopes, colors). Discovery fills the rest.
    profiles: list[Profile] = field(default_factory=list)
    # Discovery sources (T3 settings.json, standard CLI homes, user env, nearby Claude homes).
    discover_t3: bool = True
    discover_standalone: bool = True
    discover_env: bool = True
    discover_detected: bool = True
    orchestrators_mode: str = "auto"
    quota_commands: bool | None = None  # None: automatic after consent (with T3, only for its stale readings)
    quota_commands_consent: str | None = None
    quota_command_agy: bool = True
    quota_command_claude: bool = True
    quota_command_interval_minutes: int = 10
    orchestrators_enabled: list[str] = field(default_factory=lambda: ["t3", "orca", "herdr"])
    orca_dir: Path | None = None
    herdr_dir: Path | None = None
    # Resolved agent homes (computed by resolve_agents(); kept as plain attributes so tests can patch them).
    claude_profiles: dict[str, Path] = field(default_factory=dict)   # id -> home on disk (I/O space)
    agent_homes: list[str] = field(default_factory=list)              # every agent home in agent space
    profile_scope: dict[str, str] = field(default_factory=dict)
    profile_label: dict[str, str] = field(default_factory=dict)
    profile_color: dict[str, str] = field(default_factory=dict)
    codex_home: Path = field(default_factory=codex_home_default)
    # Other Codex homes still in use; only their threads missing from codex_home are read.
    codex_extra_homes: list[Path] = field(default_factory=lambda: [HOME / ".codex"])
    codex_configured: set[str] = field(default_factory=set)  # keys of the Codex homes named in config.json
    codex_excluded: set[str] = field(default_factory=set)    # keys of the Codex homes that must not be read
    t3_antigravity_root: Path | None = None
    antigravity_homes: dict[str, Path] = field(default_factory=lambda: {
        "antigravity": HOME / ".gemini" / "antigravity",
        "antigravity-cli": HOME / ".gemini" / "antigravity-cli",
    })
    # Agent-space folders (as agents write them).
    vault_roots: list[str] = field(default_factory=list)
    vault_tools: list[str] = field(default_factory=list)       # scripts that index/maintain the vault
    scopes: list[Scope] = field(default_factory=list)
    project_roots: list[str] = field(default_factory=list)     # workspace roots for relative project labels
    config_roots: list[str] = field(default_factory=list)      # extra roots classified as configuration
    state_files: list[str] = field(default_factory=list)       # state file names (category 'state'), e.g. STATE.md
    # Detection & redaction are always on; this only controls UI visibility of the 'secrets' audit.
    secrets_visible: bool = True
    # "clear": real client names, paths and titles; "label": opaque labels (default for client scopes).
    client_mode: str = "clear"
    # Never recorded at all.
    exclude_markers: list[str] = field(default_factory=list)
    # SQLite reads of T3/Antigravity: auto (snapshot on cross-OS or read-only mounts) | snapshot | direct.
    sqlite_read_mode: str = "auto"
    poll_seconds: float = 2.0
    t3_poll_seconds: float = 4.0
    hot_window_seconds: float = 900.0
    cold_poll_seconds: float = 30.0
    max_target_chars: int = 400
    live_minutes: int = 15
    # Estimated cost in euros (Settings): manual USD-per-EUR rate and its date, and the opt-in daily ECB update.
    fx_usd_per_eur: float | None = None
    fx_date: str | None = None
    fx_auto_update: bool = False
    generation: int = 0
    loaded_from: str = ""
    config_mtime: float = 0.0

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        if self.db_path is None:
            self.db_path = self.data_dir / "observatory.sqlite"
        if self.t3_db is None:
            self.t3_db = self.t3_dir / "statev2.sqlite"
        if self.t3_antigravity_root is None:
            self.t3_antigravity_root = self.t3_dir / "providers" / "antigravity"

    # Derived views kept for the classifiers.
    @property
    def client_roots(self) -> list[str]:
        return [s.root for s in self.scopes if s.kind == "client"]

    @property
    def private_roots(self) -> list[str]:
        return [s.root for s in self.scopes if s.kind == "private"]

    def all_config_roots(self) -> list[str]:
        """Configured roots plus every known agent home and standard dot-folders."""
        roots = [*self.config_roots, str(self.codex_home), *map(str, self.codex_extra_homes),
                 *self.agent_homes, *map(str, self.claude_profiles.values()), str(self.t3_dir.parent),
                 str(HOME / ".claude"), str(HOME / ".gemini"), str(HOME / ".t3"), str(HOME / ".codex")]
        return list(dict.fromkeys(r for r in roots if r))


_PATH_FIELDS = {"db_path", "t3_dir", "t3_db", "codex_home", "t3_antigravity_root", "data_dir"}
_SIMPLE_FIELDS = {"vault_roots", "vault_tools", "project_roots", "config_roots", "state_files", "client_mode",
                  "exclude_markers", "poll_seconds", "t3_poll_seconds", "hot_window_seconds", "cold_poll_seconds",
                  "max_target_chars", "live_minutes", "secrets_visible", "sqlite_read_mode"}


def _apply(cfg: Config, data: dict) -> None:
    """Apply a config.json document (schema 1, plus the pre-schema keys of older local files)."""
    consent = data.get("quota_commands_consent")
    cfg.quota_commands_consent = consent if consent in ("accepted", "declined") else None
    if isinstance(data.get("quota_commands"), bool):
        cfg.quota_commands = data["quota_commands"]
    if isinstance(data.get("quota_command_agy"), bool):
        cfg.quota_command_agy = data["quota_command_agy"]
    if isinstance(data.get("quota_command_claude"), bool):
        cfg.quota_command_claude = data["quota_command_claude"]
    interval = data.get("quota_command_interval_minutes")
    if isinstance(interval, int) and not isinstance(interval, bool):
        cfg.quota_command_interval_minutes = max(5, interval)
    if cfg.quota_commands_consent != "accepted":
        cfg.quota_commands = cfg.quota_command_agy = cfg.quota_command_claude = False
    for key in _SIMPLE_FIELDS:
        if key in data:
            setattr(cfg, key, data[key])
    for key in ("t3_dir", "codex_home"):
        if data.get(key):
            setattr(cfg, key, Path(os.path.expandvars(str(data[key]))).expanduser())
    if data.get("t3_dir"):
        cfg.t3_db = cfg.t3_dir / "statev2.sqlite"
        cfg.t3_antigravity_root = cfg.t3_dir / "providers" / "antigravity"
    if "codex_extra_homes" in data:
        cfg.codex_extra_homes = [Path(os.path.expandvars(str(p))).expanduser() for p in data["codex_extra_homes"]]
    named = [cfg.codex_home] if data.get("codex_home") else []
    named += cfg.codex_extra_homes if "codex_extra_homes" in data else []
    cfg.codex_configured = {paths.same_file_key(paths.io_path(str(h))) for h in named}
    if "antigravity_homes" in data:
        cfg.antigravity_homes = {k: Path(os.path.expandvars(str(v))).expanduser()
                                 for k, v in data["antigravity_homes"].items()}
    disc = data.get("discovery") or {}
    cfg.discover_t3 = bool(disc.get("t3", cfg.discover_t3))
    cfg.discover_standalone = bool(disc.get("standalone", cfg.discover_standalone))
    if not cfg.discover_standalone and "antigravity_homes" not in data:
        cfg.antigravity_homes = {}
    cfg.discover_env = bool(disc.get("env", cfg.discover_env))
    cfg.discover_detected = bool(disc.get("detected", cfg.discover_detected))
    harnesses = data.get("orchestrators") or {}
    if isinstance(harnesses, dict):
        cfg.orchestrators_mode = "manual" if harnesses.get("mode") == "manual" else "auto"
        enabled = harnesses.get("enabled")
        if isinstance(enabled, list):
            cfg.orchestrators_enabled = [n for n in ("t3", "orca", "herdr") if n in enabled]
    for name in ("orca_dir", "herdr_dir"):
        if data.get(name):
            setattr(cfg, name, Path(os.path.expandvars(str(data[name]))).expanduser())
    scopes = [Scope(**{k: v for k, v in s.items() if k in Scope.__dataclass_fields__})
              for s in data.get("scopes") or [] if isinstance(s, dict) and s.get("root")]
    # Pre-schema keys: client_roots / private_roots.
    mode = "label" if data.get("client_mode") == "label" else "clear"
    scopes += [Scope(root=r, kind="client", label_mode=mode) for r in data.get("client_roots") or []]
    scopes += [Scope(root=r, kind="private") for r in data.get("private_roots") or []]
    if scopes or "scopes" in data:
        cfg.scopes = scopes
    profiles = [Profile(**{k: v for k, v in p.items() if k in Profile.__dataclass_fields__})
                for p in data.get("profiles") or [] if isinstance(p, dict) and p.get("id")]
    # Pre-schema keys: claude_profiles {id: home} + profile_scope/profile_label.
    for pid, home in (data.get("claude_profiles") or {}).items():
        if not any(p.id == pid for p in profiles):
            profiles.append(Profile(id=pid, driver="claude", home=str(home),
                                    label=(data.get("profile_label") or {}).get(pid, ""),
                                    scope=(data.get("profile_scope") or {}).get(pid, "work")))
    if profiles or "profiles" in data:
        cfg.profiles = profiles
    fx = data.get("fx")
    if isinstance(fx, dict):
        rate = fx.get("usd_per_eur")
        cfg.fx_usd_per_eur = float(rate) if isinstance(rate, (int, float)) and not isinstance(rate, bool) else None
        cfg.fx_date = fx.get("date") if isinstance(fx.get("date"), str) else None
        cfg.fx_auto_update = fx.get("auto_update") is True


def resolve_agents(cfg: Config) -> None:
    """Fill claude_profiles / labels / scopes / colors from pins plus auto-discovery."""
    from .discovery import discover_agents  # local import: discovery reads cfg
    cfg.claude_profiles, cfg.profile_label, cfg.profile_scope, cfg.profile_color = {}, {}, {}, {}
    cfg.agent_homes = []
    codex_keys = {paths.same_file_key(paths.io_path(str(h))) for h in [cfg.codex_home, *cfg.codex_extra_homes]}
    agents = discover_agents(cfg)
    # Codex homes switched off in Settings, or standard ones nobody named while standalone discovery is off.
    state = {paths.same_file_key(paths.io_path(a.home)): a.enabled for a in agents if a.driver == "codex" and a.home}
    cfg.codex_excluded = {k for k, on in state.items() if not on}
    if not cfg.discover_standalone:
        cfg.codex_excluded |= codex_keys - set(state) - cfg.codex_configured
    for agent in agents:
        if not agent.enabled:
            continue
        if agent.home:
            cfg.agent_homes.append(agent.home)
        if agent.driver == "claude":
            cfg.claude_profiles[agent.id] = paths.io_path(agent.home)
        if agent.driver == "codex" and agent.home:
            key = paths.same_file_key(paths.io_path(agent.home))
            if key not in codex_keys:  # e.g. a T3 Codex instance with its own homePath
                codex_keys.add(key)
                cfg.codex_extra_homes = [*cfg.codex_extra_homes, paths.io_path(agent.home)]
        if agent.label:
            cfg.profile_label[agent.id] = agent.label
        cfg.profile_scope[agent.id] = agent.scope
        if agent.color:
            cfg.profile_color[agent.id] = agent.color


def load_config(data_dir: str | os.PathLike | None = None, *, discover: bool = True) -> Config:
    ddir = resolve_data_dir(data_dir)
    load_dotenv(ddir)
    cfg = Config(data_dir=ddir)
    f = ddir / "config.json"
    if f.is_file():
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise TypeError("config.json is not a JSON object")
            if int(data.get("schema_version") or SCHEMA_VERSION) > SCHEMA_VERSION:
                log.warning("config.json schema_version %s is newer than supported (%s)",
                            data.get("schema_version"), SCHEMA_VERSION)
            _apply(cfg, data)
            cfg.loaded_from = str(f)
            cfg.config_mtime = f.stat().st_mtime
        except (OSError, ValueError, TypeError) as exc:
            log.error("config.json ignored: %s", exc)
    explicit_t3 = bool(os.environ.get("OBSERVATORY_T3_DIR")) or bool(cfg.loaded_from and _file_sets_t3_dir(f))
    t3_selected = cfg.orchestrators_mode == "auto" or "t3" in cfg.orchestrators_enabled
    if discover and cfg.discover_t3 and t3_selected and not explicit_t3 and not cfg.t3_db.is_file():
        _use_detected_t3(cfg)
    if discover:
        resolve_agents(cfg)
    return cfg


def _file_sets_t3_dir(f: Path) -> bool:
    try:
        return bool(json.loads(f.read_text(encoding="utf-8")).get("t3_dir"))
    except (OSError, ValueError, AttributeError):
        return False


def _use_detected_t3(cfg: Config) -> None:
    """No statev2.sqlite in the default T3 folder: read the T3 backend found through WSL detection, if any."""
    from .t3_backends import detect
    chosen = next((b for b in detect(cfg.t3_dir) if b.selected), None)
    if chosen and Path(chosen.dir) != cfg.t3_dir:
        log.info("T3 data read from the detected %s backend", chosen.kind)
        cfg.t3_dir = Path(chosen.dir)
        cfg.t3_db = cfg.t3_dir / "statev2.sqlite"
        cfg.t3_antigravity_root = cfg.t3_dir / "providers" / "antigravity"


def set_config(new: Config) -> Config:
    """Replace the process-wide configuration in place (injection for tests and reloads)."""
    gen = CONFIG.generation + 1
    for f in fields(Config):
        setattr(CONFIG, f.name, getattr(new, f.name))
    CONFIG.generation = gen
    return CONFIG


def reload_config(data_dir: str | os.PathLike | None = None) -> Config:
    return set_config(load_config(data_dir or os.environ.get("OBSERVATORY_DATA_DIR")))


def _stale(cfg: Config) -> bool:
    """config.json on disk is not the one `cfg` was loaded from."""
    try:
        mtime = (cfg.data_dir / "config.json").stat().st_mtime
    except OSError:
        mtime = 0.0
    return mtime != cfg.config_mtime


def saved_config(cfg: Config) -> Config:
    """`cfg`, or a fresh load while a saved config.json waits for the collector's reload (up to ~10 s).
    For views of the configuration itself: the live one is never swapped here."""
    return load_config(cfg.data_dir) if _stale(cfg) else cfg


def maybe_reload() -> bool:
    """Reload when config.json changed on disk. Returns True when it did."""
    if not _stale(CONFIG):
        return False
    reload_config(CONFIG.data_dir)
    log.warning("config.json reloaded: new rules apply to new events; re-import to reclassify history")
    return True


CONFIG = load_config()
DATA_DIR = CONFIG.data_dir  # backwards-compatible name; prefer CONFIG.data_dir
