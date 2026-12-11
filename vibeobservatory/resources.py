"""Per-session resource touches for the map: what an agent touched, not which commands it ran.

Each touch is one aggregated row:
  g     group: mcp | skill | memory | instructions | project | folder | vault | internet | agent | shell
  r     resource inside the group (MCP server, skill, domain, folder path…)
  i     item inside the resource (MCP tool, file name, URL, query, command…)
  op    read | write | search | load | call | fetch | run | delegate | cmd
  ev    observed | inferred
  n, err, last, ch (characters, instructions only)
  base  tree root for project / vault (cwd, vault root); rel = folder path below it
"""
from __future__ import annotations

import json
import ntpath
import os
import re
from functools import lru_cache
from urllib.parse import urlsplit

from . import classify as C
from . import paths
from .config import CONFIG

KINDS = ("file_read", "file_write", "file_search", "instructions", "hook_context", "shell", "web_search",
         "web_fetch", "mcp", "delegation", "subagent", "agent_message", "skill", "hook")

_OP = {"file_read": "read", "file_write": "write", "file_search": "search"}
_EXT_RX = re.compile(r"\.[A-Za-z0-9]{1,8}$")


def _is_abs(p: str) -> bool:
    return paths.is_abs(p) and not p.startswith("<")


def _clean(path: str) -> str:
    """Normalised path without repeated separators, truncated tails ('…') or glob segments."""
    p = C.norm(path)
    s = paths.sep(p)
    if s == "\\":
        p = p[:2] + re.sub(r"\\+", r"\\", p[2:])
    else:
        p = re.sub(r"/+", "/", p)
    if p.startswith("<"):  # client label: '<client-x>\…\name' is deliberate
        return p.rstrip("\\/")
    parts = []
    for seg in p.split(s):
        if "…" in seg or "*" in seg or "?" in seg:
            break
        parts.append(seg)
    out = s.join(parts)
    return out if out == "/" else out.rstrip(s)


def _has_ext(name: str) -> bool:
    return bool(_EXT_RX.search(name)) and not name.startswith(".")


def _split(path: str, cwd: str) -> tuple[str, str, str] | None:
    """(group, base, rel) for a folder path. rel uses backslashes and may be ''."""
    p = _clean(path)
    if re.fullmatch(r"[A-Za-z]:", p):  # a drive root ('C:\' loses its backslash in _clean): absolute, not relative
        p += "\\"
    if p.startswith("\\") and not p.startswith("\\\\"):  # rootless fragment such as '\work'
        return None
    if not p or C.is_excluded(p):
        return None
    if not _is_abs(p) and not p.startswith("<"):
        if not cwd:
            return None
        return "project", cwd, "" if p in (".", "") else p.lstrip(".\\/")
    for v in CONFIG.vault_roots:
        if C.is_under(p, v):
            return "vault", C.norm(v), paths.relative_to(p, v)
    if cwd and len(cwd) > 3 and C.is_under(p, cwd):
        return "project", cwd, paths.relative_to(p, cwd)
    if paths.sep(p) == "/" and not p.startswith("<"):
        return "folder", "/", p.strip("/")  # POSIX: one tree under '/'
    head, _, rest = p.partition("\\")
    return "folder", head.upper() if len(head) == 2 and head[1] == ":" else head, rest


def _file_touch(path: str, cwd: str, op: str) -> tuple[str, str, str, str] | None:
    """(group, base, rel folder, file name) for a file path."""
    raw = C.norm(path)
    raw = raw if raw == "/" else raw.rstrip("\\/")
    p = _clean(raw)
    if p != raw and not p.startswith("<"):  # truncated or glob: keep only the folder part
        where = _split(p, cwd)
        return (*where, "") if where else None
    folder, name = ntpath.split(p) if p.startswith("<") else paths.split(p)
    if not name:
        return None
    where = _split(folder or ".", cwd)
    return (*where, name) if where else None


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or url[:60]
    except ValueError:
        return url[:60]


_ARG_TRIM = "'\"`),;]}*"
_PROGRAM_RX = re.compile(r"(?i)\.(exe|cmd|bat|com)$")
# Hidden from the map (kept in the history): Antigravity's spilled tool outputs and Claude Desktop's turn MCP.
_AGENT_SPILL_RX = re.compile(r"(?i)[\\/]brain[\\/][^\\/]+[\\/]\.system_generated[\\/]")
INTERNAL_MCP_SERVERS = {"ccd_turn"}
_SYSTEM_RX = re.compile(r"(?i)^[a-z]:\\(windows|program( files( \(x86\))?)?|programdata)(\\|$)|^/(?:dev|proc|sys|bin|sbin|usr|lib|lib32|lib64|boot|run)(?:/|$)")


def _command_paths(command: str) -> list[str]:
    # Keep quoted paths with spaces intact before the general path matcher runs.
    command = _HERE_RX.sub(" ", command)
    quoted = []
    def take_quoted(match: re.Match) -> str:
        path = match[0][1:-1]
        if C.is_command_path(path.strip()):
            quoted.append(path)
            return " "
        return match[0]
    command = _QUOTED_ARG_RX.sub(take_quoted, command)
    out = C.command_paths(command)
    clean = []
    # A quoted path is already whole: trimming it would cut 'C:\Program Files (x86)' to '...(x86'.
    for p in [q.strip() for q in quoted] + [p.rstrip(_ARG_TRIM) for p in out]:
        p = C.norm(p).rstrip("\\/")
        if len(p) <= 3 or p in clean or C.is_excluded(p) or _PROGRAM_RX.search(p) or _SYSTEM_RX.search(p):
            continue
        clean.append(p)
    return clean


def _command_urls(command: str) -> list[str]:
    urls = [u.rstrip(".,;:") for u in re.findall(r"(?i)\b(?:https?|wss?)://[^\s'\"<>|)]+", command)]
    # A host built from a variable ('http://$env:ADDR/...', '${HOST}') names no site.
    return [u for u in dict.fromkeys(urls)
            if not C._is_local_host(_host(u)) and not re.search(r"[$%{}]", urlsplit(u).netloc if "://" in u else u)]


# ---- command families ---------------------------------------------------------------
# A shell command goes to one family: the most significant program it runs. Heuristic, always 'inferred'.
FAMILIES = [  # (label, programs), in priority order
    ("agent_scripts", ()),  # scripts under an agent home or configured config root (hooks, helpers)
    ("agent_cli", ("claude", "codex", "t3", "gemini", "copilot", "ollama", "lms")),
    ("git", ("git", "gh")),
    ("docker", ("docker", "docker-compose", "podman")),
    ("cloud", ("aws", "az", "gcloud", "terraform", "kubectl")),
    ("python", ("python", "python3", "py", "pip", "pip3", "uv", "uvx", "pytest", "ruff")),
    ("node", ("npm", "npx", "node", "pnpm", "yarn", "tsc", "vite", "bun")),
    ("dotnet", ("dotnet", "msbuild")),
    ("powershell", ()),
    ("linux", ("wsl", "bash", "sh", "ssh", "scp", "systemctl", "tmux", "sudo", "apt", "apt-get")),
    ("network", ("curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod", "ping", "nslookup",
                    "test-netconnection", "resolve-dnsname", "tracert", "openssl", "winrm", "get-netipconfiguration")),
    ("file_write", ("cp", "mv", "rm", "mkdir", "touch", "copy-item", "move-item", "remove-item", "new-item",
                               "set-content", "out-file", "add-content", "rename-item", "tar", "zip", "unzip",
                               "expand-archive", "compress-archive", "ln", "chmod", "rmdir", "del", "copy", "move",
                               "robocopy", "xcopy", "mklink", "patch")),
    ("system", ("get-process", "stop-process", "start-process", "get-ciminstance", "get-wmiobject",
                           "get-winevent", "winget", "hostname", "get-service", "restart-service", "reg", "schtasks",
                           "get-scheduledtask", "tasklist", "taskkill", "systeminfo", "get-itemproperty", "netstat",
                           "get-nettcpconnection", "whoami", "add-type", "icacls", "setx", "syncthing",
                           "adb", "wezterm", "start", "explorer", "code", "timeout")),
    ("file_read", ("cat", "head", "tail", "grep", "rg", "ls", "dir", "find", "wc", "sed", "awk", "cut",
                             "sort", "uniq", "diff", "cmp", "tree", "stat", "du", "file", "jq", "get-content",
                             "get-childitem", "gci", "select-string", "test-path", "get-item", "resolve-path",
                             "get-filehash", "type", "pdftotext", "strings", "xxd", "od", "realpath", "basename",
                             "dirname", "measure-object", "select-object", "format-hex", "less", "more",
                             "compare-object", "sha256sum", "md5sum", "get-acl", "split-path")),
]
_FAMILY_OF = {p: label for label, progs in FAMILIES for p in progs}
_RANK = {label: i for i, (label, _) in enumerate(FAMILIES)}
OTHER_FAMILY = "other"
_FILLER = {"for", "foreach", "foreach-object", "%", "do", "done", "if", "then", "else", "elif", "fi", "while", "{", "}",
           "echo", "printf", "write-host", "write-output", "true", "false", "exit", "set", "export", "cd", "pushd",
           "popd", "set-location", "sl", "sleep", "start-sleep", "date", "get-date", "get-location", "pwd", "try",
           "catch", "finally", "where-object", "?", "return", "function", "param", "local", "read", "wait", "time",
           "env", "get-command", "which", "where", "command", "source", ".", "out-null", "cls", "clear", "case",
           "esac", "new-object", "join-path", "format-table", "format-list", "sort-object", "group-object",
           "convertto-json", "convertfrom-json", "out-string", "tee", "xargs", "test", "[", "[["}
_SEG_SPLIT_RX = re.compile(r"\r?\n|&&|\|\||;|\|")
_WRAP_RX = re.compile(r"""(?is)^\s*["']?[^"'\s]*(?:powershell|pwsh)(?:\.exe)?["']?((?:\s+-\w+(?:\s+(?!-)[^\s-]\S*)?)*?)\s+-(?:command|c)\s+(.*)$""")
_WSL_RX = re.compile(r"""(?is)^\s*wsl(?:\.exe)?\b(?:\s+-(?:d|u|-distribution|-user|-cd)\s+\S+)*\s+(?:--\s+|-e\s+|--exec\s+)?(.*)$""")
_BASHC_RX = re.compile(r"""(?is)^\s*(?:ba)?sh\s+-l?c\s+(['"])(.*?)(?:\1\s*)?$""")
_ASSIGN_RX = re.compile(r"""^(?:(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|'[^']*'|\S*)(?:\s+|$))+""")
# Here-strings and heredocs are data; targets may be truncated, so an unclosed one runs to the end.
_HERE_RX = re.compile(r"""(?s)@(['"])\r?\n.*?(?:\r?\n\1@|$)|<<-?\s*(['"]?)(\w+)\2[^\n]*\n.*?(?:\n\3\b|$)""")
_SCRIPT_TAIL = r"""[\\/][^\s'"]*?([^\\/\s'"]+\.(?:py|ps1|sh|js))\b"""
_PS_SCRIPT_RX = re.compile(r"""(?i)([^'"\s\\/]+\.ps1)\b""")
_PY_SCRIPT_RX = re.compile(r"""(?i)\bpy(?:thon[\d.]*)?(?:\.exe)?["']?\s+(?:-[a-zA-Z]+\s+)*["']?([^'"\s]+\.py)\b|\s-m\s+([\w.]+)""")
_FILE_READERS = {"get-content", "gc", "cat", "type", "head", "tail"}
_FILE_SEARCHERS = {"rg", "grep", "select-string"}
_QUOTED_ARG_RX = re.compile("'[^'\\r\\n]*'|\"[^\"\\r\\n]*\"")
_COMMAND_ARG_RX = re.compile(_QUOTED_ARG_RX.pattern + r"""|(?<!\S)#[^\r\n]*|[;\r\n|&]+|[><]+|[^\s'";|&><]+""")


@lru_cache(maxsize=8)
def _agent_script_rx(roots: tuple[str, ...]) -> re.Pattern:
    """Scripts under an agent home or configured config root (hooks, helper scripts), plus any '.claude' folder."""
    alts = [r"[\\/]\.claude"] + [C._root_rx(r) for r in roots if len(paths.segments(r)) > 1 or paths.kind(r) == "posix"]
    msys = [r"/" + r[0].lower() + r"/" + r"/".join(map(re.escape, paths.segments(r)[1:]))
            for r in roots if paths.kind(r) == "windows" and len(paths.segments(r)) > 1]
    return re.compile("(?i)(?:" + "|".join(alts + msys) + ")" + _SCRIPT_TAIL)


def agent_script_rx() -> re.Pattern:
    roots = [*CONFIG.config_roots, *CONFIG.agent_homes, *map(str, CONFIG.claude_profiles.values())]
    return _agent_script_rx(tuple(dict.fromkeys(roots)))


def memory_path(path: str, cwd: str) -> str:
    """Canonical memory files and the memory directories of configured agent homes."""
    resolved = paths.join(cwd, path) if cwd else paths.normpath(path)
    if C.is_excluded(path, resolved):
        return ""
    if paths.basename(resolved).casefold() == "memory.md":
        return C.display_path(resolved)
    homes = [CONFIG.codex_home, *CONFIG.codex_extra_homes, *CONFIG.agent_homes, *CONFIG.claude_profiles.values()]
    for home in homes:
        if C.is_under(resolved, str(home)):
            rel = [s.lower() for s in paths.segments(paths.relative_to(resolved, str(home)))] or [""]
            if rel[0] == "memories" or (len(rel) >= 3 and rel[0] == "projects" and rel[2] == "memory"):
                return C.display_path(resolved)
    return ""


def skill_name_for_path(path: str, cwd: str = "", *, entrypoint: bool = True) -> str:
    """Name of the skill that owns a path, with entrypoints required for inferred loads."""
    if C.is_excluded(path):
        return ""
    path = paths.join(cwd, path) if cwd else paths.normpath(path)
    if C.is_excluded(path):
        return ""
    parts = path.split(paths.sep(path))
    roots = [i for i, part in enumerate(parts[:-(2 if entrypoint else 1)]) if part.lower() == "skills"]
    if not roots or (entrypoint and parts[-1].lower() != "skill.md"):
        return ""
    root = roots[-1]
    name = parts[root + 1]
    if name == ".system" and root + 2 < len(parts) - int(entrypoint):
        name = parts[root + 2]
    # Plugin caches store <marketplace>/<plugin>/<version>/skills/<name>/SKILL.md.
    if root >= 5 and [p.lower() for p in parts[root - 5:root - 3]] == ["plugins", "cache"]:
        name = f"{parts[root - 2]}:{name}"
    return C.truncate(C.redact_text(name), 160)


def _command_segments(command: str):
    """Direct commands and literal arguments, with quoted separators kept inside arguments."""
    command = _HERE_RX.sub(" ", command)
    wrapper = _WRAP_RX.match(command)
    if wrapper:
        command = wrapper[2].strip()
        if command[:1] == command[-1:] and command[:1] in ("'", '"'):
            command = command[1:-1]
    args = []
    for arg in _COMMAND_ARG_RX.findall(command):
        if arg[0] in ";\r\n|&":
            if args:
                yield args
            args = []
        elif arg[0] in "><#":
            if args:
                yield args
            args = None
        elif args is not None:
            args.append(arg.strip("'\"").rstrip(","))
    if args:
        yield args


def _literal_path(path: str) -> bool:
    return bool(path) and not path.startswith("-") and not any(c in path for c in "$*?") and "://" not in path


def command_skill_reads(command: str, cwd: str = "") -> list[str]:
    if "skill.md" not in command.lower() or C.is_excluded(command):
        return []
    names: dict[str, str] = {}
    for program, *args in _command_segments(command):
        if _program(f'"{program}"') not in _FILE_READERS:
            continue
        for path in args:
            if _literal_path(path) and (name := skill_name_for_path(path, cwd)):
                names.setdefault(name.casefold(), name)
    return list(names.values())


def command_memory_touches(command: str, cwd: str) -> dict[str, str]:
    if "memor" not in command.lower() and "memor" not in cwd.lower():
        return {}
    found = {}
    for program, *args in _command_segments(command):
        prog = _program(f'"{program}"')
        if prog not in _FILE_READERS | _FILE_SEARCHERS:
            continue
        named = args if prog in _FILE_READERS else [
            arg for arg in args if _literal_path(arg)
        ][1:]
        for path in named:
            if not _literal_path(path) or not _has_ext(paths.basename(path)):
                continue
            if name := memory_path(path, cwd):
                found[name] = "read" if prog in _FILE_READERS else "search"
    return found


def command_vault_indexer(command: str, cwd: str) -> str:
    tools = CONFIG.vault_tools
    low = command.lower()
    if not tools or not any(paths.basename(t).lower() in low for t in tools):
        return ""
    for program, *args in _command_segments(command):
        if _program(f'"{program}"') not in ("python", "python3", "py"):
            continue
        index = next((i for i, arg in enumerate(args) if not arg.startswith("-")), len(args))
        if index == len(args) or {"-c", "-m"}.intersection(args[:index]):
            continue
        script = args[index]
        path = paths.join(cwd, script) if cwd else paths.normpath(script)
        if any(C.lower(path) == C.lower(t) for t in tools) and not C.is_excluded(path):
            return C.display_path(path)
    return ""


def command_resource_detail(command: str, cwd: str) -> dict:
    """Keep resource attribution even when the displayed command is truncated."""
    data = {}
    if skills := command_skill_reads(command, cwd):
        data["skill_reads"] = skills
    if memory := command_memory_touches(command, cwd):
        data["memory_touches"] = memory
    if script := command_vault_indexer(command, cwd):
        data["vault_indexer"] = script
    return data


def _program(seg: str) -> str:
    s = _ASSIGN_RX.sub("", seg.strip())
    s = s.lstrip("&({ ").strip()
    if re.match(r"^\$[\w:]+\s*=", s):  # PowerShell assignment: look at what it runs, if anything
        s = s.split("=", 1)[1].strip()
        if not s or s[0] in "'\"@$[0-9-":
            return ""
        s = s.lstrip("&( ")
    if not s:
        return ""
    if s[0] in "\"'":  # quoted program path ("C:\Program Files\...\aws.exe")
        end = s.find(s[0], 1)
        w = s[1:end] if end > 0 else s[1:]
    else:
        w = re.split(r"[\s(]", s, maxsplit=1)[0].strip("`")
    w = w.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    w = re.sub(r"\.(exe|cmd|bat|com)$", "", w)
    return "python" if re.match(r"^python[\d.]*$", w) else w


def _family_of_segment(seg: str, depth: int = 0) -> tuple[str, str]:
    """(family, program) of one command segment, or ('', '') for filler."""
    seg = _ASSIGN_RX.sub("", seg).lstrip("& ")
    m = _WRAP_RX.match(seg)
    if m and depth < 3:  # powershell -Command <script>: classify the script
        return _family_of_text(m.group(2).strip().strip("'\""), depth + 1)
    w = _WSL_RX.match(seg)
    if w and _program(seg) == "wsl" and depth < 3:
        inner = w.group(1)
        b = _BASHC_RX.match(inner)
        fam, prog = _family_of_text(b.group(2) if b else inner, depth + 1)
        return (fam, prog) if fam and _RANK.get(fam, 99) < _RANK["linux"] else ("linux", prog or "wsl")
    prog = _program(seg)
    if not prog or prog in _FILLER or prog[0] in "$#@[(-0123456789" or "=" in prog:
        return "", ""
    if prog in ("powershell", "pwsh"):
        ps = _PS_SCRIPT_RX.search(seg)
        return ("powershell", ps.group(1)) if ps else ("", "")
    if prog.endswith(".ps1"):
        return "powershell", prog
    if prog == "sed" and re.search(r"\s-i\b", seg):
        return "file_write", "sed -i"
    if prog == "python":
        py = _PY_SCRIPT_RX.search(seg)
        if py:
            return "python", (paths.basename(py.group(1)) if py.group(1) else f"-m {py.group(2)}")
    return _FAMILY_OF.get(prog, OTHER_FAMILY), prog


def _family_of_text(text: str, depth: int = 0) -> tuple[str, str]:
    text = _HERE_RX.sub(" ", text)  # here-strings and heredocs are data, not commands
    best, best_prog, best_rank = "", "", len(FAMILIES) + 1
    for seg in _SEG_SPLIT_RX.split(text):
        fam, prog = _family_of_segment(seg.strip(), depth)
        if not fam:
            continue
        r = _RANK.get(fam, len(FAMILIES))
        if r < best_rank:
            best, best_prog, best_rank = fam, prog, r
    return best, best_prog


def command_family(command: str) -> tuple[str, str]:
    """(family, item) for a shell command: item is the script or the program that decided the family."""
    sc = agent_script_rx().search(_HERE_RX.sub(" ", command or ""))
    if sc:
        return "agent_scripts", sc.group(1)
    fam, prog = _family_of_text(command or "")
    return (fam or OTHER_FAMILY), prog


# ---- command intent -----------------------------------------------------------------
# What a command is for (tests, build, checks…) rather than which program runs it. Map V3 groups by this.
VERIFY_INTENTS = ("tests", "build", "verify")
# Matched at the start of each command segment (the program), never anywhere in the text:
# 'Where-Object { $_.Name -match "msbuild" }' is not a build.
_P = r"(?:\S*[\\/])?"  # optional program path
_X = r"(?:\.exe|\.cmd)?\b"
_RUNNER = r"(?:(?:npx|uvx|uv\s+run|poetry\s+run|bunx)\s+(?:-y\s+)?)?"
_PY_M = rf"{_P}py(?:thon[\d.]*)?{_X}\s+(?:-\w+\s+)*-m\s+"
_INTENT_RX = [
    ("tests", re.compile(rf"(?i){_RUNNER}{_P}(?:pytest|vitest|jest){_X}|{_PY_M}(?:pytest|unittest)\b|"
                           rf"{_RUNNER}playwright\s+test\b|{_P}(?:npm|pnpm|yarn|bun){_X}\s+(?:run\s+)?test\b|"
                           rf"{_P}(?:dotnet|go|cargo){_X}\s+test\b")),
    ("build", re.compile(rf"(?i){_P}(?:npm|pnpm|yarn|bun){_X}\s+(?:run\s+)?build\b|{_RUNNER}vite\s+build\b|"
                               rf"{_P}(?:dotnet|cargo){_X}\s+build\b|{_P}(?:msbuild|make|pyinstaller){_X}|{_PY_M}build\b|"
                               rf"{_RUNNER}tsc{_X}(?![^\n]*--noemit)")),
    ("verify", re.compile(rf"(?i){_RUNNER}{_P}(?:ruff|eslint|oxlint|mypy|pyright){_X}|{_RUNNER}prettier\s+--check\b|"
                                rf"{_PY_M}(?:py_compile|compileall|mypy|ruff)\b|{_RUNNER}tsc{_X}[^\n]*--noemit|"
                                rf"{_P}(?:npm|pnpm|yarn){_X}\s+(?:run\s+)?(?:lint|check|typecheck)\b|git\s+diff\s+--check\b|"
                                rf"{_P}(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod){_X}[^\n]*(?:127\.0\.0\.1|localhost)")),
    ("install", re.compile(rf"(?i){_P}pip3?{_X}\s+install\b|{_PY_M}pip\s+install\b|uv\s+(?:add|sync|pip\s+install)\b|"
                               rf"{_P}(?:npm|pnpm|yarn|bun){_X}\s+(?:install|i|ci|add)\b|winget\s+install\b|"
                               r"(?:sudo\s+)?apt(?:-get)?\s+install\b|choco\s+install\b")),
    ("services", re.compile(rf"(?i){_P}(?:docker|docker-compose|podman|uvicorn){_X}|start-process\b|stop-process\b|"
                                        rf"restart-service\b|(?:sudo\s+)?systemctl\b|taskkill\b|"
                                        rf"{_P}(?:npm|pnpm|yarn){_X}\s+(?:run\s+)?(?:dev|start|serve)\b")),
]
_FAMILY_INTENT = {
    "git": "git", "agent_cli": "agent_cli", "agent_scripts": "agent_scripts",
    "network": "network", "file_read": "files", "file_write": "files",
    "python": "programs", "node": "programs", "dotnet": "programs",
    "powershell": "programs", "docker": "services", "cloud": "system",
    "linux": "system", "system": "system",
}


def command_intent(command: str, family: str) -> str:
    """Purpose of a shell command. Heuristic, like its family."""
    if family not in ("agent_cli", "agent_scripts"):
        segs = list(_intent_segments(_HERE_RX.sub(" ", command or "")))
        for label, rx in _INTENT_RX:
            if any(rx.match(s) for s in segs):
                return label
    return _FAMILY_INTENT.get(family, "other")


@lru_cache(maxsize=4096)
def command_info(command: str) -> dict:
    """Family, deciding program or script, and intent of a shell command, for readable labels in the UI."""
    fam, prog = command_family(command or "")
    return {"family": fam, "prog": prog, "intent": command_intent(command or "", fam)}


def _intent_segments(text: str, depth: int = 0):
    """Each command segment, starting at its program (wrappers, 'cd' prefixes and assignments removed)."""
    for seg in _SEG_SPLIT_RX.split(text):
        seg = _ASSIGN_RX.sub("", seg.strip()).lstrip("&({ ").strip()
        seg = re.sub(r"^\$[\w:]+\s*=\s*\(?\s*&?\s*", "", seg)
        m = _WRAP_RX.match(seg)
        if m and depth < 3:
            yield from _intent_segments(m.group(2).strip().strip("'\""), depth + 1)
            continue
        if seg.startswith(("'", '"')):  # quoted program path: & 'C:\Program Files\…\npm.cmd' run build
            end = seg.find(seg[0], 1)
            seg = seg[1:end] + seg[end + 1:] if end > 0 else seg[1:]
        if seg:
            yield seg


# ---- file commands ------------------------------------------------------------------
# Reads and writes done by shell (cat, Get-Content, rg, Copy-Item…) belong to the folders they touch,
# not to «Commands». Relative paths are resolved against the cwd and any 'cd' earlier in the command.
FILE_FAMILIES = ("file_read", "file_write")
STANDALONE_FAMILIES = ("git", "docker", "cloud", "network", "system", "linux", "agent_cli")
# Families whose runs never count as a test, build or check, whatever words they carry: a search for
# 'pytest|build' or a curl that gets a 401 is not a failed check.
NON_CHECK_FAMILIES = (*FILE_FAMILIES, "network")
_CMD_READ = {"cat", "gc", "get-content", "type", "head", "tail", "less", "more", "wc", "diff", "cmp", "stat", "file",
             "jq", "sed", "awk", "cut", "sort", "uniq", "get-filehash", "sha256sum", "md5sum", "get-item", "test-path",
             "get-acl", "format-hex", "xxd", "od", "strings", "pdftotext", "compare-object", "resolve-path"}
_CMD_SEARCH = {"rg", "grep", "select-string", "ls", "dir", "find", "tree", "get-childitem", "gci", "du"}
_CMD_WRITE = {"cp", "mv", "rm", "mkdir", "touch", "copy-item", "move-item", "remove-item", "new-item", "set-content",
              "out-file", "add-content", "rename-item", "rmdir", "del", "copy", "move", "ln", "chmod", "patch",
              "robocopy", "xcopy", "tar", "zip", "unzip", "expand-archive", "compress-archive"}
_CMD_CD = {"cd", "set-location", "sl", "pushd"}
_CMD_PATTERN_FIRST = {"rg", "grep", "select-string", "sed", "awk", "jq"}  # first positional is a pattern or script
_GREP_VALUE = {"-g", "--glob", "-t", "--type", "-e", "--regexp", "-f", "--file", "-A", "-B", "-C", "-m", "--max-count"}
_CMD_VALUE_FLAGS = {"rg": _GREP_VALUE, "grep": _GREP_VALUE, "sed": {"-e", "-f"}, "head": {"-n", "-c"},
                    "tail": {"-n", "-c"}, "find": {"-name", "-iname", "-type", "-maxdepth", "-mindepth", "-path"},
                    "du": {"-d"}, "tree": {"-L", "-I"}}
# PowerShell parameters that take a value (the value is never the path).
_PS_VALUE_FLAGS = {"-encoding", "-totalcount", "-tail", "-head", "-first", "-last", "-skip", "-filter", "-include",
                   "-exclude", "-depth", "-pattern", "-itemtype", "-value", "-erroraction", "-algorithm", "-delimiter",
                   "-readcount", "-context", "-expandproperty", "-property", "-newname", "-warningaction"}
_CMD_PATH_FLAGS = {"-path", "-literalpath", "-destination", "-filepath", "-target"}
_MSYS_ARG_RX = re.compile(r"(?i)^/([a-z])(?:/(.*))?$")


def _seg_program(args: list[str]) -> tuple[str, list[str]]:
    """Program and arguments of one segment, skipping a leading PowerShell assignment ('$x = Get-Content …')."""
    if args and (m := re.match(r"^\$[\w:]+=(.+)$", args[0])):
        args = [m[1], *args[1:]]
    elif len(args) > 2 and args[0].startswith("$") and args[1] == "=":
        args = args[2:]
    if not args:
        return "", []
    prog = args[0].lstrip("&(").replace("/", "\\").rsplit("\\", 1)[-1].lower()
    return re.sub(r"\.(exe|cmd|bat|com)$", "", prog), args[1:]


def _cmd_abs(arg: str, base: str) -> str:
    """Absolute path for a literal command argument, or '' when it does not look like a path."""
    if m := _MSYS_ARG_RX.match(arg):
        arg = f"{m[1]}:\\{m[2] or ''}"
    p = C.norm(arg.rstrip(_ARG_TRIM))
    if not _literal_path(p) or p.startswith("~") or "{" in p:
        return ""
    if paths.kind(p) in (paths.POSIX, paths.WSL) and paths.sep(base) != "/" and not C.is_command_path(p):
        p = p.replace("/", "\\")  # rooted fragment on a Windows base ('/x' -> '\x'), as Windows shells read it
    if p.startswith("\\\\") or _is_abs(p) or re.match(r"^[A-Za-z]:$", p):
        return paths.normpath(p) if not re.match(r"^[A-Za-z]:$", p) else ntpath.normpath(p)
    if not base or not ("\\" in p or "/" in p or _has_ext(paths.basename(p)) or p in (".", "..")):
        return ""
    return paths.join(base, p)


@lru_cache(maxsize=4096)
def _exists(path: str) -> bool:
    """Disk check for relative-path resolution; goes through OBSERVATORY_PATH_MAP (I/O space)."""
    try:
        return os.path.exists(paths.io_path(path))
    except (OSError, ValueError):
        return False


def command_file_touches(command: str, cwd: str) -> tuple[list[tuple[str, str]], set[str]]:
    """([(absolute path, read|search|write)], cd targets) for the file programs of a shell command."""
    base = cwd
    found: dict[str, tuple[str, str]] = {}
    cds: set[str] = set()
    rank = {"search": 0, "read": 1, "write": 2}
    for seg in _command_segments(command):
        prog, args = _seg_program(seg)
        if prog in _CMD_CD:
            target = next((a for a in args if not a.startswith("-")), "")
            if path := _cmd_abs(target, base):
                base = path
                cds.add(C.lower(path))
            continue
        op = "read" if prog in _CMD_READ else "search" if prog in _CMD_SEARCH else "write" if prog in _CMD_WRITE else ""
        if prog == "sed" and "-i" in args:
            op = "write"
        if not op:
            continue
        named, skip, pattern_pending = [], False, prog in _CMD_PATTERN_FIRST
        for i, arg in enumerate(args):
            low = arg.lower()
            if skip:
                skip = False
                continue
            if low in _CMD_PATH_FLAGS:
                continue  # the next argument is the path
            if arg.startswith("-") and len(arg) > 1:
                if arg in ("-e", "--regexp", "-f", "--file") or low == "-pattern":
                    pattern_pending = False  # the pattern comes with the flag, not as the first positional
                skip = (arg in _CMD_VALUE_FLAGS.get(prog, ())) or (len(arg) > 2 and low in _PS_VALUE_FLAGS)
                continue
            if pattern_pending:
                pattern_pending = False
                continue
            for part in arg.split(",") if prog.startswith(("get-", "copy-", "move-", "remove-", "test-")) else [arg]:
                path = _cmd_abs(part, base)
                # A relative path may depend on a 'cd' from an earlier call: reads must point at something real.
                rooted = C.is_command_path(part.rstrip(_ARG_TRIM)) or (paths.sep(base) == "/" and part.startswith("/"))
                relative = path and not rooted and not _MSYS_ARG_RX.match(part)
                if path and (op == "write" or not relative or _exists(path)):
                    named.append(path)
        if not named and op == "search" and base:
            named = [base]  # 'ls', 'rg pattern' with no path: the current folder
        for p in named:
            if C.is_excluded(p) or _SYSTEM_RX.search(p) or _PROGRAM_RX.search(p) or len(p) <= 3:
                continue
            k = C.lower(p)
            if k not in found or rank[op] > rank[found[k][1]]:
                found[k] = (p, op)
    return list(found.values()), cds


# Launches whose child session is known (tool_use_id <-> parent_tool_use_id): the child is drawn in the agent
# hierarchy, so the launch is not repeated in the «agent» resource group. Unresolved launches stay.
RESOLVED_SPAWN_SQL = """NOT (kind = 'subagent' AND tool_use_id IS NOT NULL AND tool_use_id IN (
    SELECT parent_tool_use_id FROM sessions WHERE parent_session_key = ? AND parent_tool_use_id IS NOT NULL))"""


def session_resources(con, key: str, cutoff: str = "", cwd: str | None = None, until: str | None = None,
                      dedup: bool = True) -> list[dict]:
    """Aggregated touches of one session. dedup: hide launches of, and messages to, subagents that have their
    own session (they are children in the hierarchy)."""
    cwd = C.display_path(cwd).rstrip("\\/") if cwd else ""
    marks = ",".join("?" * len(KINDS))
    rows = con.execute(f"""
        SELECT kind, category, target, evidence, COUNT(*) AS n, MAX(ts) AS last, MIN(ts) AS first,
               SUM(COALESCE(result_chars, 0)) AS sz,
               SUM(CASE WHEN is_error OR json_extract(detail, '$.exit_code') != 0 THEN 1 ELSE 0 END) AS err,
               MAX(CASE WHEN COALESCE(is_error, 0) OR COALESCE(json_extract(detail, '$.exit_code'), 0) != 0 THEN ts END) AS last_err,
               MAX(CASE WHEN COALESCE(is_error, 0) OR COALESCE(json_extract(detail, '$.exit_code'), 0) != 0 THEN NULL ELSE ts END) AS last_ok,
               MAX(COALESCE(json_extract(detail, '$.chars'), 0)) AS ch,
               json_extract(detail, '$.server') AS server, COALESCE(json_extract(detail, '$.tool'), json_extract(detail, '$.hook')) AS mtool,
               json_extract(detail, '$.skill_reads') AS skill_reads, json_extract(detail, '$.exit_code') AS exit_code,
               json_extract(detail, '$.memory_touches') AS memory_touches,
               json_extract(detail, '$.vault_indexer') AS vault_indexer,
               json_extract(detail, '$.memory_type') AS memory_type,
               MAX(json_extract(detail, '$.sources')) AS sources
        FROM events WHERE session_key = ? AND ts >= ? AND ts <= ? AND target IS NOT NULL AND target != ''
          AND kind IN ({marks}) {"AND " + RESOLVED_SPAWN_SQL if dedup else ""}
        GROUP BY kind, category, target, evidence, server, mtool, skill_reads, exit_code,
                 memory_touches, vault_indexer, memory_type
    """, (key, cutoff, until or "9999", *KINDS, *([key] if dedup else []))).fetchall()

    # Subagents of this session by agent id, so a message to 'a85e5f…' reads as the task it was given.
    subs = {r[0][len(key) + 1:]: r[1] for r in con.execute(
        "SELECT session_key, agent_type FROM sessions WHERE parent_session_key = ? AND agent_type IS NOT NULL", (key,))
        if r[0].startswith(key + "/")}
    # Text a hook put into the context belongs to that hook: its script, when the session ran only one for that hook name.
    # When one hook name runs several scripts, the run just before the text is the one that wrote it.
    hook_runs: dict[str, list[tuple[str, str]]] = {}
    for name, script, ts in (con.execute(
            "SELECT json_extract(detail, '$.hook'), target, ts FROM events WHERE session_key = ? AND kind = 'hook' ORDER BY ts",
            (key,)) if any(r["kind"] == "hook_context" for r in rows) else ()):
        if name and script:
            hook_runs.setdefault(name, []).append((ts or "", paths.basename(script) or script))

    def hook_for(name: str, at: str) -> str:
        runs = hook_runs.get(name)
        if not runs:
            return name
        before = [s for ts, s in runs if ts <= at]
        return before[-1] if before else runs[0][1]
    out: list[dict] = []

    def add(g: str, r: str, i: str, op: str, row, ev: str | None = None, **extra) -> None:
        # sz: characters the tool returned (what entered the context). Only on the primary touch, never on
        # what is inferred from it, so a command's output is not counted again in every folder it names.
        out.append({"g": g, "r": r, "i": i, "op": op, "ev": ev or row["evidence"], "n": row["n"],
                    "err": row["err"] or 0, "last": row["last"], "first": row["first"],
                    "sz": 0 if ev else (row["sz"] or 0), **extra})

    def add_file(path: str, op: str, row, ev: str | None = None, item: str | None = None) -> None:
        if _AGENT_SPILL_RX.search(path):
            return  # the agent rereading its own truncated tool output, not a file of the user
        if item is None:
            t = _file_touch(path, cwd, op)
            if not t:
                return
            g, base, rel, name = t
        else:
            where = _split(path, cwd)
            if not where:
                return
            (g, base, rel), name = where, item
        add(g, rel, name, op, row, ev, base=base)

    for row in rows:
        kind, cat, target = row["kind"], row["category"], row["target"]
        indexer = row["vault_indexer"] or (command_vault_indexer(target, cwd) if kind == "shell" else "")
        if indexer and CONFIG.vault_roots:
            add("vault", "", indexer, "run", row, ev="inferred", base=C.display_path(CONFIG.vault_roots[0]))
        skills = []
        if kind in ("file_read", "shell") and row["exit_code"] in (None, 0) and row["err"] != row["n"]:
            if row["skill_reads"] is not None:
                skills = json.loads(row["skill_reads"])
            elif kind == "shell":
                skills = command_skill_reads(target, cwd)
            elif name := skill_name_for_path(target, cwd):
                skills = [name]
        for name in skills:
            add("skill", name, "", "load", row, ev="inferred")
        memories = json.loads(row["memory_touches"]) if row["memory_touches"] else (
            command_memory_touches(target, cwd) if kind == "shell" else {})
        if kind == "file_read":
            memories.pop(memory_path(target, cwd), None)  # direct read below is the primary event
        for path, op in memories.items():
            add("memory", "memory", path, op, row, ev="inferred")
        if kind in ("file_read", "file_write"):
            if kind == "file_read" and skill_name_for_path(target, cwd) in skills:
                continue
            if mem := memory_path(target, cwd):
                add("memory", "memory", mem, _OP[kind], row)
            elif skill := skill_name_for_path(target, cwd, entrypoint=False):
                add("skill", skill, target, _OP[kind], row)
            elif cat == "instructions":
                add("instructions", "instructions", target, "read", row)
            else:
                add_file(target, _OP[kind], row)
        elif kind == "file_search":
            pattern, _, where = target.rpartition(" @ ")
            where = where or cwd or "."
            if mem := memory_path(where, cwd):
                add("memory", "memory", mem, "search", row)
            elif skill := skill_name_for_path(where, cwd, entrypoint=False):
                add("skill", skill, where, "search", row)
            elif _has_ext(paths.basename(where)):
                add_file(where, "search", row)
            else:
                add_file(where, "search", row, item=pattern or target)
        elif kind == "instructions":
            mem = memory_path(target, cwd)
            if mem or str(row["memory_type"]).casefold() == "automem":
                add("memory", "memory", mem or target, "load", row, ch=row["ch"] or 0)
            else:
                add("instructions", "instructions", target, "load", row, ch=row["ch"] or 0)
        elif kind == "hook_context":
            add("hook", hook_for(row["mtool"] or target, row["last"] or ""), "", "load", row, ch=row["ch"] or 0)
        elif kind == "skill":
            add("skill", target, "", "load", row)
        elif kind == "mcp":
            server = row["server"] or target.split(".", 1)[0]
            tool = row["mtool"] or target[len(server) + 1:]
            if server in INTERNAL_MCP_SERVERS:
                continue  # the app's own plumbing, not a source the agent consulted
            add("mcp", server, tool, "call", row)
        elif dedup and kind == "agent_message" and target in subs:
            continue  # a message to a child already drawn in the hierarchy
        elif kind == "subagent" or (kind == "agent_message" and target in subs):
            # '<type>: <description>': one node per subagent type, one line per task it was given.
            label = subs.get(target) or (target.split(" · ", 1)[1] if " · " in target else target)
            typ, sep, desc = label.partition(": ")
            add("agent", typ if sep else label, desc if sep else "", "spawn" if kind == "subagent" else "message", row)
        elif kind in ("delegation", "agent_message"):
            label = target.split(" · ", 1)[1] if " · " in target else target
            add("agent", label, row["mtool"] or kind, "delegate", row)
        elif kind == "web_fetch":
            add("internet", _host(target), target, "fetch", row)
        elif kind == "web_search":
            add("internet", "web_search", target, "search", row)
            # Domains the search returned: seen in its results, not opened (opening a page is a fetch).
            for domain in json.loads(row["sources"]) if row["sources"] else ():
                add("internet", domain, target, "result", row, ev=row["evidence"])
        elif kind == "hook":
            add("hook", paths.basename(target) or target, row["mtool"] or "", "run", row)
        elif kind == "shell":
            fam, script = command_family(target)
            shell = {"g": "shell", "r": fam, "i": target, "op": "run", "ev": "observed", "n": row["n"],
                     "err": row["err"] or 0, "last": row["last"], "first": row["first"], "sz": row["sz"] or 0,
                     "p": script, "it": command_intent(target, fam)}
            if fam in NON_CHECK_FAMILIES and shell["it"] in VERIFY_INTENTS:
                shell["it"] = ""
            if shell["err"] and shell["it"] in VERIFY_INTENTS:
                # When it last failed and last succeeded: did the agent leave a failed build, test or check behind?
                shell["le"] = row["last_err"]
                if row["last_ok"]:
                    shell["lo"] = row["last_ok"]
            out.append(shell)  # the run is observed; only its paths are inferred
            before = len(out)
            files, cds = command_file_touches(target, cwd) if fam in FILE_FAMILIES else ([], set())
            seen = {C.lower(p) for p, _ in files} | cds
            for p, op in files:
                if (indexer and C.lower(p) == C.lower(indexer)) or memory_path(p, cwd) or skill_name_for_path(p, cwd, entrypoint=False):
                    continue
                add_file(p, op, row, ev="inferred", item=None if _has_ext(paths.basename(p)) else "")
            filed = len(out) - before
            for t in out[before:]:
                t["c"] = 1  # read/search/write inferred from a command: hidden with «inferred» off, like 'cmd'
            on_files = False
            for p in _command_paths(target):
                if C.lower(p) in seen or (indexer and C.lower(p) == C.lower(indexer)) or memory_path(p, cwd) or skill_name_for_path(p, cwd, entrypoint=False):
                    continue
                if _has_ext(paths.basename(p)):
                    n = len(out)
                    add_file(p, "cmd", row, ev="inferred")
                    on_files |= len(out) > n
                else:
                    add_file(p, "cmd", row, ev="inferred", item="")
            # A command applied to files is drawn on those files (with what was done to them), not in «Commands»:
            # file programs (cat, sed, ls...; also when their path cannot be resolved) and scripts or checks run on
            # a file that shows in its folder. Commands
            # that stand on their own (git, system, network, agents...) stay, even when they name a file.
            # Tests, builds and checks stay: «ended failing» points at them.
            if shell["it"] not in VERIFY_INTENTS and (fam in FILE_FAMILIES or filed or (on_files and fam not in STANDALONE_FAMILIES)):
                shell["abs"] = 1
            for u in _command_urls(target):
                add("internet", _host(u), u, "cmd", row, ev="inferred")
    return out
