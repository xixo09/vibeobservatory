"""Cross-cutting `secrets` tag: marks events that touch a password manager or a secret store.

The tag is added to ``detail.also`` without changing the primary category, so the UI can show
"this shell command used Bitwarden" next to its normal family. It works on the already redacted
target, so it never needs (or stores) the secret itself.
"""
from __future__ import annotations

import re

from . import paths, resources

TAG = "secrets"

SECRET_PROGRAMS = {"bw", "bws", "rbw", "op", "keepassxc-cli", "gopass", "secret-tool",
                   "get-secret", "set-secret", "unlock-secretstore", "get-secretinfo", "pass"}
_SECRET_ENV_RX = re.compile(r"(?i)(?:\$env:|\b)(?:BW_SESSION|BWS_ACCESS_TOKEN|BW_PASSWORD|BW_CLIENTSECRET|BW_CLIENTID|OP_SESSION_\w+|OP_SERVICE_ACCOUNT_TOKEN)\b")
_MCP_SERVER_RX = re.compile(r"(?i)bitwarden|1password|onepassword|keepass|\bbws\b|passbolt|vaultwarden")
_SECRET_FILE_EXT = (".kdbx", ".kdb", ".1pux", ".psafe3", ".opvault", ".agilekeychain")
_WRAPPER_PROGRAMS = {"wsl", "sudo", "env", "doas", "time", "nohup"}


def _shell_programs(command: str):
    for seg in resources._command_segments(command):
        prog, args = resources._seg_program(seg)
        # Look through wrappers: `wsl -e bw list`, `sudo -E bw unlock`, `env X=1 bw ...`
        while prog in _WRAPPER_PROGRAMS and args:
            args = [a for a in args if not a.startswith("-") and "=" not in a]
            if not args:
                break
            prog, args = resources._seg_program(args)
        yield prog


def is_secret_shell(command: str | None) -> bool:
    if not command:
        return False
    if _SECRET_ENV_RX.search(command):
        return True
    try:
        return any(p in SECRET_PROGRAMS for p in _shell_programs(command))
    except Exception:  # noqa: BLE001 - a tag must never break ingestion
        return False


def is_secret_path(path: str | None) -> bool:
    if not path:
        return False
    p = paths.clean(path).lower()
    return p.endswith(_SECRET_FILE_EXT) or "bitwarden" in p


def tags_for(kind: str, category: str, target: str | None, detail: dict | None) -> list[str]:
    detail = detail or {}
    if kind == "shell":
        hit = is_secret_shell(target)
    elif kind in ("mcp", "delegation"):
        hit = bool(_MCP_SERVER_RX.search(str(detail.get("server") or "")))
    elif kind in ("file_read", "file_write"):
        hit = is_secret_path(detail.get("path") or target)
    else:
        hit = False
    return [TAG] if hit else []


def apply(kind: str, category: str, target: str | None, detail: dict | None) -> dict | None:
    """Return ``detail`` with the cross tags merged into ``also`` (unchanged when there are none)."""
    tags = tags_for(kind, category, target, detail)
    if not tags:
        return detail
    detail = dict(detail or {})
    also = list(detail.get("also") or [])
    detail["also"] = also + [t for t in tags if t not in also]
    return detail
