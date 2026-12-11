"""OS-agnostic path handling for agent-space paths (what agents wrote) and disk I/O paths (where we read).

Agents on one machine can log Windows (`C:\\x`, `\\\\server\\share`), Git Bash/MSYS (`/c/x`), WSL (`/mnt/c/x`)
and POSIX (`/home/u/x`) paths. Every helper here classifies the path first and then uses the matching flavour:
Windows paths keep backslashes and compare case-insensitively; POSIX paths keep `/` and compare case-sensitively.

Two namespaces, never mixed:
- agent space: paths as written in transcripts (`cwd`, `file_path`, configured vault roots and scopes). They are
  displayed as-is and only compared through `canonical()` so `/mnt/c/x` and `C:\\x` match each other.
- I/O space: where this process can actually open a file. `io_path()` applies `OBSERVATORY_PATH_MAP` and is used
  only to locate T3/agent files on disk (WSL, Docker). It is never used to rewrite a displayed path.
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import re
from functools import lru_cache
from pathlib import Path

WINDOWS, UNC, MSYS, WSL, POSIX, RELATIVE = "windows", "unc", "msys", "wsl", "posix", "relative"

_DRIVE_RX = re.compile(r"^[A-Za-z]:(?:[\\/]|$)")
_MSYS_RX = re.compile(r"^/([A-Za-z])(?:/|$)")
_WSL_RX = re.compile(r"^/mnt/([A-Za-z])(?:/|$)")
_LONG_PREFIX = ("\\\\?\\", "//?/")


def strip_long(path: str) -> str:
    """Drop the Win32 long-path prefix: `\\\\?\\C:\\x` -> `C:\\x` and `\\\\?\\UNC\\server\\share` -> `\\\\server\\share`
    (a bare cut of four characters would leave the relative path `UNC\\server\\share`)."""
    p = str(path)
    for pre in _LONG_PREFIX:
        if p.startswith(pre):
            p = p[len(pre):]
            if p.upper().startswith("UNC\\"):
                p = "\\\\" + p[4:]
    return p


def clean(path: str | None) -> str:
    """Strip quotes, whitespace and the Windows long-path prefix."""
    if not path:
        return ""
    return strip_long(str(path).strip().strip('"').strip("'"))


def kind(path: str | None) -> str:
    """windows | unc | msys | wsl | posix | relative."""
    p = clean(path)
    if not p:
        return RELATIVE
    if _DRIVE_RX.match(p):
        return WINDOWS
    if p.startswith("\\\\") or (p.startswith("//") and not p.startswith("///")):
        return UNC
    if p.startswith("\\") and len(p) > 2 and p[1].isalpha() and p[2] == "\\":
        return MSYS  # \c\Users (MSYS path after a naive slash flip)
    if _WSL_RX.match(p):
        return WSL
    if _MSYS_RX.match(p):
        return MSYS
    if p.startswith("/") or p.startswith("~"):
        return POSIX
    return RELATIVE


def is_windows(path: str | None) -> bool:
    return kind(path) in (WINDOWS, UNC, MSYS)


def is_abs(path: str | None) -> bool:
    k = kind(path)
    return k != RELATIVE and not clean(path).startswith("~")


def norm(path: str | None) -> str:
    """Display/storage form: Windows-like paths with backslashes (MSYS `/c/x` -> `c:\\x`), POSIX untouched."""
    p = clean(path)
    if not p:
        return ""
    k = kind(p)
    if k == MSYS:
        p = p.replace("/", "\\")
        return p[1] + ":" + p[2:] if len(p) > 2 else p[1] + ":\\"
    if k in (WINDOWS, UNC):
        return p.replace("/", "\\")
    if k == RELATIVE and "\\" in p:
        return p  # relative Windows path ('src\\app.py')
    return p


def sep(path: str | None) -> str:
    """Separator of a normalized path: '\\' for Windows-like (and relative backslash) paths, else '/'."""
    p = norm(path)
    if is_windows(p) or (kind(p) == RELATIVE and "\\" in p):
        return "\\"
    return "/"


def flavour(path: str | None):
    return ntpath if sep(path) == "\\" else posixpath


def canonical(path: str | None) -> str:
    """Comparison key: Windows-like and WSL paths -> lower-case `c:\\x`; POSIX keeps its case. No trailing sep."""
    p = norm(path)
    if not p:
        return ""
    k = kind(p)
    if k == WSL:
        m = _WSL_RX.match(p)
        rest = p[m.end():] if m else ""
        p = f"{m.group(1)}:\\{rest}".replace("/", "\\") if m else p
        k = WINDOWS
    if k in (WINDOWS, UNC, MSYS) or (k == RELATIVE and "\\" in p):
        p = re.sub(r"\\+", r"\\", p[2:]) if k == UNC else re.sub(r"\\+", r"\\", p)
        if k == UNC:
            p = "\\\\" + p
        p = p.lower()
        return p if re.fullmatch(r"[a-z]:\\", p) else p.rstrip("\\")
    p = re.sub(r"/+", "/", p)
    return p if p == "/" else p.rstrip("/")


def is_under(path: str | None, root: str | None) -> bool:
    p, r = canonical(path), canonical(root)
    if not r or not p:
        return False
    if p == r:
        return True
    s = "\\" if ("\\" in r or re.fullmatch(r"[a-z]:", r)) else "/"
    return p.startswith(r if r.endswith(s) else r + s)


def windows_form(path: str | None) -> str:
    """`/mnt/c/x/y` -> `C:\\x\\y` keeping case (comparison helper; never used to rewrite what is displayed)."""
    p = norm(path)
    m = _WSL_RX.match(p)
    if not m:
        return p
    return f"{m.group(1).upper()}:\\" + "\\".join(segments(p[m.end():]))


def relative_to(path: str, root: str) -> str:
    """Part of `path` below `root` ('' when equal), in the root's separators. Assumes is_under()."""
    p, r = norm(path), norm(root)
    if (kind(p) == WSL) != (kind(r) == WSL):  # /mnt/c/x under C:\ (or the reverse): compare in Windows form
        p, r = windows_form(p), windows_form(r)
        n = len(segments(r))
        return sep(root).join(segments(p)[n:])
    s = sep(p)
    return p[len(r.rstrip("\\/")):].strip(s) if len(p) >= len(r.rstrip("\\/")) else ""


def split(path: str) -> tuple[str, str]:
    """(folder, name) in the path's own flavour."""
    return flavour(path).split(norm(path))


def basename(path: str | None) -> str:
    p = norm(path).rstrip("\\/")
    return flavour(p).basename(p)


# Folders a desktop app creates for a chat started without a project: the Codex app's
# Documents/Codex/<date>/<slug> and Claude Desktop's scratch-workspaces/... (observed on Windows).
_APP_SCRATCH_RX = re.compile(r"[\\/](?:Documents[\\/]Codex[\\/]\d{4}-\d{2}-\d{2}[\\/][^\\/]+|[^\\/]*scratch-workspaces[\\/].*)[\\/]?$",
                             re.IGNORECASE)


def is_app_scratch(path: str | None) -> bool:
    """True for a folder a desktop app made up for a chat with no project: it names no project."""
    return bool(path) and bool(_APP_SCRATCH_RX.search(norm(path)))


def join(base: str, rel: str) -> str:
    """Join and normalize in the flavour of `base` (or of `rel` when absolute)."""
    if is_abs(rel):
        return normpath(rel)
    if not base:
        return normpath(rel)
    f = flavour(base)
    return normpath(f.join(norm(base), norm(rel).replace("\\", "/") if f is posixpath else norm(rel)))


def normpath(path: str) -> str:
    p = norm(path)
    return flavour(p).normpath(p) if p else ""


def segments(path: str | None) -> list[str]:
    return [s for s in re.split(r"[\\/]+", norm(path)) if s]


# ---------------------------------------------------------------- disk I/O path map
def parse_path_map(spec: str | None) -> list[tuple[str, str]]:
    """`OBSERVATORY_PATH_MAP`: `from=to` pairs separated by `;` or newlines (`C:\\Users\\me=/host/home`).

    `from` is in agent space (what T3/settings say), `to` is where this process can open it.
    """
    out = []
    for part in re.split(r"[;\n]+", spec or ""):
        if "=" not in part:
            continue
        src, dst = part.split("=", 1)
        src, dst = src.strip(), dst.strip()
        if src and dst:
            out.append((src, dst))
    out.sort(key=lambda kv: len(canonical(kv[0])), reverse=True)  # longest prefix first
    return out


@lru_cache(maxsize=1)
def _env_map(spec: str) -> tuple[tuple[str, str], ...]:
    return tuple(parse_path_map(spec))


def io_path(path: str | os.PathLike | None, mapping: list[tuple[str, str]] | None = None) -> Path:
    """Where to open an agent-space path from this process (applies OBSERVATORY_PATH_MAP; I/O only)."""
    p = str(path or "")
    pairs = mapping if mapping is not None else list(_env_map(os.environ.get("OBSERVATORY_PATH_MAP", "")))
    for src, dst in pairs:
        if is_under(p, src):
            rest = relative_to(p, src)
            parts = segments(rest)
            return Path(dst).joinpath(*parts) if parts else Path(dst)
    if os.name != "nt" and kind(p) == MSYS:
        return Path(p)
    return Path(norm(p) if os.name == "nt" else p)


def same_file_key(path: str | os.PathLike) -> str:
    """Dedup key for homes on disk: normcase(realpath), resilient to junctions and symlinks."""
    try:
        return os.path.normcase(os.path.realpath(str(path)))
    except (OSError, ValueError):
        return os.path.normcase(os.path.abspath(str(path)))
