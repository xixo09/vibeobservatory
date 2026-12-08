"""T3 Code backend detection on Windows + WSL.

T3 Desktop on Windows can run its server inside a WSL distribution (`desktop-settings.json`:
`wslBackendEnabled` + `wslDistro`). That backend keeps its own `~/.t3/userdata` (statev2.sqlite, settings.json)
in the Linux filesystem of the distribution, next to the Windows one. Conversely, Observatory running inside WSL
can see the Windows-side T3 folder under `/mnt/<drive>/Users/<user>/.t3/userdata`.

Detection is read-only and cheap: one small JSON file, then a bounded listing of `home/*` in the distribution
(`\\\\wsl.localhost\\<distro>` or `\\\\wsl$\\<distro>`) only when T3 says a WSL backend is enabled.
Observatory reads one T3 database at a time: OBSERVATORY_T3_DIR / config `t3_dir` win; otherwise the native
folder; when it has no statev2.sqlite, the first detected backend that has one.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .sqlite_reader import in_wsl as _in_wsl

DESKTOP_SETTINGS = "desktop-settings.json"
DB_NAME = "statev2.sqlite"
_DISTRO_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_HOMES = 32


@dataclass
class T3Backend:
    kind: str            # windows | wsl | native
    dir: str             # T3 userdata folder as this process opens it
    distro: str = ""
    has_db: bool = False
    selected: bool = False
    source: str = ""     # default | desktop-settings | wsl-host | config

    def as_dict(self) -> dict:
        return asdict(self)


def in_wsl() -> bool:
    """True in a WSL distribution, False in a container running on the WSL 2 kernel (see sqlite_reader.in_wsl)."""
    return _in_wsl()


def read_desktop_settings(t3_dir: str | os.PathLike) -> dict:
    """`desktop-settings.json` of T3 Desktop (window bounds, WSL backend switch), read-only."""
    try:
        data = json.loads((Path(t3_dir) / DESKTOP_SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def wsl_backend(settings: dict) -> str | None:
    """Distribution name when T3 Desktop runs (or may run) its server in WSL, else None."""
    if settings.get("wslBackendEnabled") is not True:
        return None
    distro = settings.get("wslDistro")
    return distro if isinstance(distro, str) and _DISTRO_RX.match(distro) else None


def _has_db(d: Path) -> bool:
    try:
        return (d / DB_NAME).is_file()
    except OSError:
        return False


def _userdata_under(homes_root: Path) -> list[Path]:
    """`<homes_root>/*/.t3/userdata` folders (bounded), plus `root` for distributions used as root."""
    out: list[Path] = []
    try:
        homes = sorted(p for p in homes_root.iterdir() if p.is_dir())[:_MAX_HOMES]
    except OSError:
        homes = []
    for h in homes:
        d = h / ".t3" / "userdata"
        if _has_db(d):
            out.append(d)
    return out


def wsl_userdata_dirs(distro: str) -> list[Path]:
    """T3 userdata folders inside a WSL distribution, seen from Windows."""
    for prefix in (r"\\wsl.localhost", r"\\wsl$"):
        base = Path(f"{prefix}\\{distro}")
        found = _userdata_under(base / "home")
        root = base / "root" / ".t3" / "userdata"
        if _has_db(root):
            found.append(root)
        if found:
            return found
    return []


def windows_userdata_dirs(mnt: Path = Path("/mnt")) -> list[Path]:
    """Windows-side T3 userdata folders seen from inside WSL (`/mnt/<drive>/Users/*/.t3/userdata`)."""
    out: list[Path] = []
    try:
        drives = sorted(p for p in mnt.iterdir() if len(p.name) == 1)
    except OSError:
        return out
    for drive in drives:
        out += _userdata_under(drive / "Users")
    return out


def _kind_of(d: Path) -> str:
    if os.name == "nt":
        return "wsl" if str(d).lower().startswith(("\\\\wsl.localhost\\", "\\\\wsl$\\")) else "windows"
    if in_wsl():
        return "windows" if str(d).startswith("/mnt/") else "wsl"
    return "native"


def detect(t3_dir: str | os.PathLike, explicit: bool = False) -> list[T3Backend]:
    """Every T3 backend visible from this process; the one Observatory reads is marked `selected`."""
    primary = Path(t3_dir)
    native_kind = _kind_of(primary)
    backends = [T3Backend(kind=native_kind, dir=str(primary), has_db=_has_db(primary),
                          source="config" if explicit else "default")]
    if os.name == "nt":
        distro = wsl_backend(read_desktop_settings(primary))
        if distro:
            backends += [T3Backend(kind="wsl", dir=str(d), distro=distro, has_db=True, source="desktop-settings")
                         for d in wsl_userdata_dirs(distro)]
    elif native_kind == "wsl":
        for d in windows_userdata_dirs():
            distro = wsl_backend(read_desktop_settings(d))
            if distro and os.environ.get("WSL_DISTRO_NAME") not in (None, distro):
                continue  # that Windows T3 runs its WSL backend in another distribution: not us
            backends.append(T3Backend(kind="windows", dir=str(d), has_db=True, source="wsl-host"))
    seen: set[str] = set()
    unique = []
    for b in backends:
        key = os.path.normcase(b.dir)
        if key not in seen:
            seen.add(key)
            unique.append(b)
    chosen = unique[0] if (explicit or unique[0].has_db) else next((b for b in unique if b.has_db), unique[0])
    chosen.selected = True
    return unique


_CACHE: dict[tuple[str, bool], tuple[float, list[T3Backend]]] = {}
CACHE_SECONDS = 60.0


def detect_cached(t3_dir: str | os.PathLike, explicit: bool = False) -> list[dict]:
    """`detect()` for status views, recomputed at most once a minute (UNC listings of WSL are not free)."""
    import time
    key = (str(t3_dir), explicit)
    hit = _CACHE.get(key)
    now = time.monotonic()
    if hit is None or now - hit[0] > CACHE_SECONDS:
        hit = (now, detect(t3_dir, explicit))
        _CACHE[key] = hit
    return [b.as_dict() for b in hit[1]]


def status_view(read_dir: str | os.PathLike) -> list[dict]:
    """Backends seen from the default T3 folder, with `selected` on the one Observatory reads now."""
    from .config import t3_dir_default
    items = detect_cached(t3_dir_default())
    want = os.path.normcase(str(read_dir))
    found = False
    for b in items:
        b["selected"] = os.path.normcase(b["dir"]) == want
        found = found or b["selected"]
    if not found:
        rd = Path(read_dir)
        items.insert(0, T3Backend(kind=_kind_of(rd), dir=str(rd), has_db=_has_db(rd), selected=True,
                                  source="config").as_dict())
    return items
