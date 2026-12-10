"""Observatory test suite (run with `python -m unittest discover -s tests -t .` or `pytest`).

The suite is hermetic: before any `observatory` module is imported it points the data dir at a
throwaway folder with a generic config, disables auto-discovery and hides the local T3 install,
so results never depend on the developer's own data/config.json, agent homes or T3 database.
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import tempfile
from pathlib import Path

TEST_CONFIG = {
    "quota_commands": False,
    "schema_version": 1,
    "discovery": {"t3": False, "standalone": False, "env": False, "detected": False},
    "orchestrators": {"mode": "manual", "enabled": ["t3"]},
    "profiles": [
        {"id": "claude-main", "driver": "claude", "home": r"C:\Users\dev\.claude", "label": "Claude Main",
         "scope": "work", "color": "#60a5fa"},
    ],
    "vault_roots": [r"C:\Users\dev\Notes"],
    "vault_tools": [],
    "scopes": [
        {"root": r"C:\work\Clients", "kind": "client", "label_mode": "clear", "name": "Clients"},
        {"root": r"C:\work\Private", "kind": "private"},
    ],
    "project_roots": [r"C:\work"],
    "config_roots": [r"C:\Users\dev\.agents"],
    "state_files": ["STATE.md"],
    "secrets_visible": True,
    "client_mode": "clear",
}

if not os.environ.get("OBSERVATORY_TEST_KEEP_ENV"):
    _tmp = Path(tempfile.mkdtemp(prefix="observatory-tests-"))
    atexit.register(shutil.rmtree, _tmp, True)
    (_tmp / "data").mkdir()
    (_tmp / "data" / "config.json").write_text(json.dumps(TEST_CONFIG, indent=2), encoding="utf-8")
    os.environ["OBSERVATORY_DATA_DIR"] = str(_tmp / "data")
    os.environ["OBSERVATORY_T3_DIR"] = str(_tmp / "no-t3")
    os.environ["CODEX_HOME"] = str(_tmp / "codex")
    os.environ["ORCA_USER_DATA_PATH"] = str(_tmp / "no-orca")
    os.environ.pop("OBSERVATORY_PATH_MAP", None)
    os.environ.pop("CLAUDE_CONFIG_DIR", None)
