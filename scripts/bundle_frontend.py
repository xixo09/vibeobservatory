"""Copy the compiled web UI (frontend/dist) into the Python package (vibeobservatory/web) before building the wheel.

Usage (from the repository root):
    cd frontend && npm ci && npm run build && cd ..
    python scripts/bundle_frontend.py
    python -m build            # or: uv build
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "frontend" / "dist"
DST = ROOT / "vibeobservatory" / "web"


def main() -> int:
    if not (SRC / "index.html").is_file():
        print(f"missing {SRC.relative_to(ROOT)}/index.html: run `npm run build` in frontend/ first", file=sys.stderr)
        return 1
    if DST.exists():
        shutil.rmtree(DST)
    shutil.copytree(SRC, DST)
    files = sum(1 for p in DST.rglob("*") if p.is_file())
    print(f"bundled {files} files into {DST.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
