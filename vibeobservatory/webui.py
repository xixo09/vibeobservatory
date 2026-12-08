"""Where the compiled web UI lives.

1. `OBSERVATORY_FRONTEND_DIR` (explicit override, e.g. a custom build).
2. `frontend/dist` of a source checkout (so `npm run build` is picked up while developing).
3. `vibeobservatory/web` inside the installed package (the wheel bundles the build there; read through
   `importlib.resources`, so nothing assumes a layout next to site-packages).
Returns None when no build exists: the API still works and `/` answers 404.
"""
from __future__ import annotations

import atexit
import os
from contextlib import ExitStack
from importlib import resources
from pathlib import Path

from .config import ROOT

_STACK = ExitStack()
atexit.register(_STACK.close)


def _valid(d: Path | None) -> bool:
    return d is not None and (d / "index.html").is_file()


def packaged_dir() -> Path | None:
    try:
        res = resources.files("vibeobservatory").joinpath("web")
    except (ModuleNotFoundError, TypeError):
        return None
    if isinstance(res, Path):
        return res if _valid(res) else None
    if not res.joinpath("index.html").is_file():
        return None
    return Path(_STACK.enter_context(resources.as_file(res)))  # zip import: extracted once for the process


def frontend_dir() -> Path | None:
    value = os.environ.get("OBSERVATORY_FRONTEND_DIR")
    if value:
        d = Path(os.path.expandvars(value)).expanduser()
        return d if _valid(d) else None
    dev = ROOT / "frontend" / "dist"
    if (ROOT / "pyproject.toml").is_file() and _valid(dev):
        return dev
    return packaged_dir()


def mount_frontend(app, directory: Path) -> None:
    """Serve the SPA: hashed bundles under /assets, other files as-is, index.html (no-cache) for everything else."""
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    root = directory.resolve()
    if (directory / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=directory / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = directory / path
        if path and f.is_file() and root in f.resolve().parents:
            return FileResponse(f)
        # index.html names the hashed bundles: never let the browser reuse a stale copy after a rebuild.
        return FileResponse(directory / "index.html", headers={"Cache-Control": "no-cache"})
