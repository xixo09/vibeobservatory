"""Path and command classification: scope, source category, client labels, redaction."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from functools import lru_cache
from pathlib import Path

from . import paths
from .config import CONFIG, Scope

INSTRUCTION_NAMES = {"CLAUDE.MD", "AGENTS.MD", "GEMINI.MD", "CLAUDE.LOCAL.MD", "MEMORY.MD", "AGENTS.OVERRIDE.MD"}

R = "<redacted>"
_QV = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s'"`;&|,)]+)"""  # a (possibly quoted) value
# Always on, independent of any UI preset. Order matters: specific patterns run before the generic ones.
_SECRET_PATTERNS = [
    # Connection-string Pwd is distinct from the shell's working-directory variable.
    (re.compile(r"(?i)(;\s*pwd\s*=\s*)" + _QV), r"\1" + R),
    (re.compile(r"(?i)^(pwd\s*=\s*)" + _QV + r"(?=;)"), r"\1" + R),
    # Password-manager session/access variables: BW_SESSION=..., $env:BW_SESSION = "...", export/set ...
    (re.compile(r"(?i)\b((?:BW_SESSION|BWS_ACCESS_TOKEN|BW_PASSWORD|BW_CLIENTSECRET|BW_CLIENTID)\s*=\s*)" + _QV), r"\1" + R),
    (re.compile(r"""(?i)(SetEnvironmentVariable\(\s*['"](?:BW_SESSION|BWS_ACCESS_TOKEN|BW_PASSWORD|BW_CLIENTSECRET)['"]\s*,\s*)(?:"[^"]*"|'[^']*'|[^\s,)]+)"""), r"\1" + R),
    # Secret flags, space or '=' separated: --session <v>, --password=<v>, --token <v>, --access-token <v> ...
    (re.compile(r"(?i)(--(?:session|password|passwd|pass|token|access-token|api-key|apikey|secret|client-secret|auth-token)(?:\s+|=))(?!-)" + _QV), r"\1" + R),
    # -p / -P only for tools where it carries a password (mysql -pX, sshpass -p X, 7z -pX, zip -P X).
    (re.compile(r"(?i)\b(sshpass(?:\.exe)?\b[^\n;|&]{0,300}?\s-p\s*)(?!-)" + _QV), r"\1" + R),
    # mysql family: the password is glued to -p (`-p db` prompts and names a database).
    (re.compile(r"(?i)\b((?:mysql|mysqldump|mariadb|mariadb-dump|mysqladmin)(?:\.exe)?\b[^\n;|&]{0,300}?\s-p)(?![\s-])" + _QV), r"\1" + R),
    (re.compile(r"(?i)\b(7za?(?:\.exe)?\b[^\n;|&]{0,300}?\s-p)(?!-)" + _QV), r"\1" + R),
    (re.compile(r"(?i)\b((?:un)?zip(?:\.exe)?\b[^\n;|&]{0,300}?\s-P\s*)(?!-)" + _QV), r"\1" + R),
    # Authorization headers anywhere (Basic, Bearer, Token, Digest) and curl -u user:pass.
    (re.compile(r"(?i)(authorization['\"]?\s*[:=]\s*['\"]?(?:basic|bearer|token|digest)\s+)[A-Za-z0-9._~+/=\-]+"), r"\1" + R),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=\-]{8,}"), r"\1" + R),
    (re.compile(r"""(?i)((?:^|\s)(?:-u|--user)\s+['"]?[^:\s'"]+:)[^\s'"]+"""), r"\1" + R),
    # Credentials in URLs: userinfo and secret query parameters (incl. pre-signed S3/GCS URLs).
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@'\"]+:)[^@\s/'\"]+@"), r"\1" + R + "@"),
    (re.compile(r"(?i)([?&](?:key|api_key|apikey|access_token|token|sig|signature|code|password|passwd|pwd|secret|client_secret"
                r"|x-amz-signature|x-amz-credential|x-amz-security-token|x-goog-signature|x-goog-credential)=)[^&\s'\"#]+"), r"\1" + R),
    # `pwd` only as the end of a longer name (MYSQL_PWD=...): bare PWD / OLDPWD are the shell's working directories.
    (re.compile(r"(?i)((?:api[_-]?key|access[_-]?token|token|secret|password|passwd|(?<=[_.\-])pwd|client[_-]?secret)\s*[=:]\s*)['\"]?[^\s'\"&,;]+"), r"\1" + R),
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9\-]{10,}|AKIA[0-9A-Z]{16}|npm_[A-Za-z0-9]{20,}|0\.[0-9a-f]{8}-[0-9a-f-]{27}\.[A-Za-z0-9+/=:.]{20,})"), R),
    (re.compile(r"(?i)(-H\s+['\"]?(?:authorization|x-api-key|cookie):\s*)[^'\"]+"), r"\1" + R),
    # Registry and cloud logins whose -p is a password (elsewhere -p is a port or a profile).
    (re.compile(r"(?i)\b((?:docker|podman|nerdctl|buildah|az)(?:\.exe|\.cmd)?\s+login\b[^\n;|&]{0,300}?\s-p(?:\s+|=))(?!-)" + _QV),
     r"\1" + R),
    (re.compile(r"(?i)\b(aws(?:\.exe)?\s+(?:--profile(?:\s+|=)[\w.-]+\s+)?configure\s+set\s+(?:[\w-]+\.){0,3}(?:aws_secret_access_key|aws_session_token"
                r"|aws_security_token)\s+)(?!-)" + _QV), r"\1" + R),
    # npm: `//registry/:_authToken=<v>` (.npmrc) and `npm config set //registry/:_authToken <v>`.
    (re.compile(r"(?i)(:_(?:authToken|auth|password)(?:\s*=\s*|\s+))(?!-)" + _QV), r"\1" + R),
    # Incoming webhooks carry their secret in the path.
    (re.compile(r"(?i)(hooks\.slack\.com/(?:services|workflows|triggers)/)[A-Za-z0-9/_\-]+"), r"\1" + R),
    (re.compile(r"(?i)(discord(?:app)?\.com/api/webhooks/\d+/)[A-Za-z0-9_\-]+"), r"\1" + R),
    # JSON Web Tokens (header.payload.signature, base64url).
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.eyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{10,}"), R),
    # PEM private keys: the body up to the END line (or the end of a truncated text). Certificates are public.
    (re.compile(r"(-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----)(?:[^-]|-(?!----END ))*"
                r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----)?"), r"\1" + R),
]

# Assignments to a variable or key whose name says it holds a secret: OPENAI_API_KEY=..., $env:DB_PASSWORD = ...,
# authToken=..., "clientSecret": "...". Known non-secret names are exempt; a trailing word such as
# _ID, _FILE or _COUNT names something else.
_SECRET_ANYWHERE = ("APIKEY", "SECRET", "PASSWORD", "PASSWD", "PASSPHRASE", "CREDENTIAL")  # DBPASSWORD, mysecrets
_SECRET_ENDINGS = ("KEY", "TOKEN", "PASS", "PWD", "CREDS")  # as a word or ending one: AUTHTOKEN, DBPASS
_PLAIN_WORDS = {"MONKEY", "DONKEY", "TURKEY", "HOTKEY", "COMPASS", "BYPASS", "SURPASS", "TRESPASS"}
_NOT_SECRET_LAST = {"ID", "IDS", "COUNT", "COUNTS", "FILE", "FILES", "PATH", "DIR", "NAME", "NAMES", "ENV", "URL", "URI",
                    "LEN", "LENGTH", "SIZE", "LIMIT", "MAX", "MIN", "TYPE", "MODE", "ENABLED", "TTL", "EXPIRY", "EXPIRES",
                    "PREFIX", "HEADER", "FIELD", "VAR", "PROVIDER", "HELPER", "PROMPT", "POLICY", "FORMAT", "ALGORITHM"}
_NOT_SECRET_NAMES = {"PWD", "OLDPWD"}  # the shell's working directories
_NAME_WORD_RX = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_ASSIGN_RX = re.compile(r"(?<![\w$.-])(\$env:|\$)?([A-Za-z_][A-Za-z0-9_]{0,127})(\s*=\s*)(?!=)" + _QV)
_JSON_SECRET_RX = re.compile(r"""(["'])([A-Za-z_][A-Za-z0-9_.-]{0,127})\1(\s*:\s*)(?:"[^"\n]*"|'[^'\n]*')""")


def _secret_name(name: str) -> bool:
    if name.upper() in _NOT_SECRET_NAMES:
        return False
    words = [w.upper() for w in _NAME_WORD_RX.findall(name)]
    if not words or words[-1] in _NOT_SECRET_LAST:
        return False
    return any(x in name.upper() for x in _SECRET_ANYWHERE) or any(
        w.endswith(_SECRET_ENDINGS) and w not in _PLAIN_WORDS for w in words)


def _redact_assignment(m: re.Match) -> str:
    return (m.group(1) or "") + m.group(2) + m.group(3) + R if _secret_name(m.group(2)) else m.group(0)


def _redact_json_value(m: re.Match) -> str:
    return m.group(1) + m.group(2) + m.group(1) + m.group(3) + '"' + R + '"' if _secret_name(m.group(2)) else m.group(0)

# Positional secrets regex alone cannot see: `bw unlock <master password>`, `bw login <email> <password>`.
_BW_POSITIONAL_RX = re.compile(r"(?i)(?<![\w.\-])(bw(?:\.exe)?['\"]?)(\s+)(unlock|login)\b([^\n;|&)]*)")
_BW_VALUE_FLAGS = {"--method", "--code", "--passwordenv", "--passwordfile", "--session", "--server"}
_BW_KEEP_VALUE = {"--passwordenv", "--passwordfile", "--method", "--server"}  # names, paths, numbers: not secrets
_TOKEN_RX = re.compile(r"""\s+|"[^"]*"?|'[^']*'?|[^\s"']+""")


def _redact_bw_args(args: str) -> str:
    out, expect_value = [], None
    for tok in _TOKEN_RX.findall(args):
        if tok.isspace():
            out.append(tok)
            continue
        if expect_value is not None:
            out.append(tok if expect_value in _BW_KEEP_VALUE or tok == R else R)
            expect_value = None
            continue
        flag = tok.split("=", 1)[0].lower()
        if tok.startswith("-"):
            if "=" not in tok and flag in _BW_VALUE_FLAGS:
                expect_value = flag
            out.append(tok if "=" not in tok or flag in _BW_KEEP_VALUE else f"{tok.split('=', 1)[0]}={R}")
            continue
        out.append(tok if tok == R else R)  # positional: master password, email, password, API key
    return "".join(out)


def redact_secrets(text: str) -> str:
    out = text
    for rx, rep in _SECRET_PATTERNS:
        out = rx.sub(rep, out)
    out = _ASSIGN_RX.sub(_redact_assignment, out)
    out = _JSON_SECRET_RX.sub(_redact_json_value, out)
    return _BW_POSITIONAL_RX.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + _redact_bw_args(m.group(4)), out)


def state_names() -> set[str]:
    return {n.upper() for n in CONFIG.state_files}


def safe_names() -> set[str]:
    return INSTRUCTION_NAMES | state_names()


def norm(path: str | None) -> str:
    """Storage/display form (see paths.norm): Windows-like with backslashes, POSIX untouched."""
    return paths.norm(path)


def lower(path: str | None) -> str:
    """Comparison key (see paths.canonical)."""
    return paths.canonical(path)


def is_under(path: str, root: str) -> bool:
    return paths.is_under(path, root)


def is_excluded(*texts: str | None) -> bool:
    for t in texts:
        if t:
            low = str(t).lower()
            if any(m.lower() in low for m in CONFIG.exclude_markers):
                return True
    return False


@lru_cache(maxsize=4)
def _salt_for(data_dir: str) -> bytes:
    d = Path(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    f = d / "salt.bin"
    if not f.exists():
        f.write_bytes(os.urandom(32))
    return f.read_bytes()


def _salt() -> bytes:
    return _salt_for(str(CONFIG.data_dir))


def label_hash(prefix: str, value: str) -> str:
    digest = hmac.new(_salt(), value.lower().encode("utf-8"), hashlib.sha256).hexdigest()[:6]
    return f"{prefix}-{digest}"


# ---------------------------------------------------------------- scopes
def scope_of(path: str | None, kind: str | None = None) -> Scope | None:
    """Deepest configured scope containing the path (optionally of one kind)."""
    if not path:
        return None
    best = None
    for s in CONFIG.scopes:
        if (kind is None or s.kind == kind) and paths.is_under(path, s.root):
            if best is None or len(paths.canonical(s.root)) > len(paths.canonical(best.root)):
                best = s
    return best


def _client_root_of(path: str) -> str | None:
    s = scope_of(path, "client")
    return s.root if s else None


def client_name(path: str) -> str | None:
    root = _client_root_of(path)
    if not root:
        return None
    segs = paths.segments(paths.relative_to(path, root))
    return segs[0] if segs else None


def labels_clients(path: str | None = None) -> bool:
    """True when client names must be replaced by opaque labels (global mode or the path's client scope)."""
    if CONFIG.client_mode != "clear":
        return True
    s = scope_of(path, "client") if path else None
    return bool(s and s.label_mode == "label")


def client_label(name: str, path: str | None = None) -> str:
    return label_hash("client", name) if labels_clients(path) else name


def _root_rx(root: str) -> str:
    return r"[\\/]+".join(re.escape(p) for p in paths.segments(root))


def _slug(root: str) -> str:
    """Claude project folder slug of a path: every non-alphanumeric character becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", paths.norm(root))


@lru_cache(maxsize=8)
def _client_patterns(roots: tuple[str, ...]):
    if not roots:
        return None, None
    rx = re.compile("(?:" + "|".join(_root_rx(r) for r in roots) + r")[\\/]+([^\\/\s'\"]+)([^\s'\"]*)", re.IGNORECASE)
    slug = re.compile("(?:" + "|".join(re.escape(_slug(r)) for r in roots) + r")-([^\\/\s'\"]+)", re.IGNORECASE)
    return rx, slug


def redact_text(text: str | None) -> str:
    """Remove secrets; with labelled clients replace client paths by their label."""
    if not text:
        return ""
    out = redact_secrets(str(text))
    roots = tuple(s.root for s in CONFIG.scopes if s.kind == "client" and (CONFIG.client_mode != "clear" or s.label_mode == "label"))
    rx, slug = _client_patterns(roots)
    if rx is not None:
        out = rx.sub(lambda m: f"<{label_hash('client', m.group(1))}>", out)
        # Claude project slugs (C--work-Clients-<client>-<project>): the client boundary is ambiguous, hash it all.
        out = slug.sub(lambda m: f"<{label_hash('client-slug', m.group(1))}>", out)
    return out


def truncate(text: str, n: int | None = None) -> str:
    n = n or CONFIG.max_target_chars
    return text if len(text) <= n else text[: n - 1] + "…"


def scope_for_path(path: str | None, profile_scope: str) -> str:
    s = scope_of(path)
    return s.kind if s else profile_scope


def project_label(cwd: str | None) -> str:
    if not cwd or paths.is_app_scratch(cwd):
        return "—"
    s = scope_of(cwd, "client")
    name = client_name(cwd)
    if s and name:
        if not labels_clients(cwd):
            rest = paths.relative_to(cwd, s.root)
            return s.display + "/" + "/".join(paths.segments(rest))
        return f"{s.display}/{client_label(name, cwd)}"
    n = norm(cwd).rstrip("\\/")
    for base in CONFIG.project_roots:
        if is_under(n, base) and lower(n) != lower(base):
            return "/".join(paths.segments(paths.relative_to(n, base)))
    return paths.basename(n) or n


def display_path(path: str | None) -> str:
    p = norm(path)
    if not p:
        return ""
    name = client_name(p)
    if name and labels_clients(p):
        base = paths.basename(p)
        tail = base if base.upper() in safe_names() else "…"
        s = paths.sep(p)
        return f"<{client_label(name, p)}>{s}…{s}{tail}"
    return truncate(redact_text(p))


def category_for_path(path: str | None, cwd: str | None) -> str:
    p = norm(path)
    if not p:
        return "other"
    base = paths.basename(p).upper()
    if base in INSTRUCTION_NAMES:
        return "instructions"
    if base in state_names():
        return "state"
    if any(is_under(p, v) for v in CONFIG.vault_roots):
        return "vault"
    if cwd and len(lower(cwd)) > 3 and is_under(p, cwd):
        return "project"
    if not paths.is_abs(p):
        return "project"  # relative paths resolve against cwd
    if any(is_under(p, r) for r in CONFIG.all_config_roots()):
        return "config"
    return "folder"


_WEB_TOOL_RX = re.compile(r"(?i)(invoke-webrequest|invoke-restmethod|\biwr\s|\birm\s|\bcurl(\.exe)?\s|\bwget\s)")
_URL_RX = re.compile(r"(?i)\b(?:https?|wss?)://\[?([a-z0-9.\-_:]+?)\]?(?::\d+)?(?=[/\s'\"?#]|$)")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"}
_PATH_RX = re.compile(r"(?i)(?<![a-z0-9])([a-z]:[\\/][^\s'\"|;&<>\[\](){}]+)(?=$|[\s'\"|;&<>])")
_MSYS_RX = re.compile(r"(?i)(?<![\w.~$/:-])/([a-z])/([^\s'\"|;&<>\[\](){}]+)(?=$|[\s'\"|;&<>])")  # /c/Users/... (Git Bash)
# POSIX absolute paths under a well-known top folder (/home/u/x, /mnt/c/x, /tmp/x), path characters only, so
# sed/awk programs and regexes ('/^}/p', '(a|b)/x') are never read as paths. Single-letter tops are MSYS.
_POSIX_TOPS = ("home", "Users", "mnt", "tmp", "var", "etc", "opt", "srv", "root", "workspace", "workspaces", "data",
               "app", "Volumes", "media", "private", "nix", "snap", "usr", "dev", "proc", "sys", "run")
_POSIX_RX = re.compile(r"(?<![\w.~$/:\\-])(/(?:" + "|".join(_POSIX_TOPS) + r")(?:/[\w.@+%=,-]+)+/?)(?![\w(|^$*?{\[\\])")
_POSIX_SYSTEM_RX = re.compile(r"^/(?:dev|proc|sys|bin|sbin|usr|lib|lib32|lib64|boot|run)(?:/|$)")


def is_command_path(p: str) -> bool:
    """Whether a literal command argument is an absolute path: Windows/UNC/MSYS, or POSIX under a known top."""
    k = paths.kind(p)
    if k in (paths.WINDOWS, paths.UNC, paths.MSYS):
        return True
    return k in (paths.POSIX, paths.WSL) and bool(_POSIX_RX.fullmatch(p))


def command_paths(command: str) -> list[str]:
    """Absolute paths named in a command: Windows drive, MSYS (/c/x -> c:\\x) and POSIX."""
    out = [m.group(1) for m in _PATH_RX.finditer(command)]
    out += [f"{m.group(1)}:\\{m.group(2)}" for m in _MSYS_RX.finditer(command)]
    out += [m.group(1) for m in _POSIX_RX.finditer(command) if not _POSIX_SYSTEM_RX.match(m.group(1))]
    return out


def _is_local_host(host: str) -> bool:
    h = host.lower().strip("[]")
    return h in _LOCAL_HOSTS or h.startswith("127.") or h.startswith("192.168.") or h.startswith("10.") or h.endswith(".local")


_SOURCE_URL_RX = re.compile(r"(?i)\bhttps?://([a-z0-9.-]+\.[a-z]{2,})(?::\d+)?")
_SOURCE_SKIP = ("images.openai.com", "encrypted-tbn", "gstatic.com", "googleusercontent.com", "vertexaisearch.cloud.google.com")
# Antigravity's search results: '[lasexta.com](https://vertexaisearch.cloud.google.com/grounding-api-redirect/...)'.
_REDIRECT_LINK_RX = re.compile(r"(?i)\[([a-z0-9.-]+\.[a-z]{2,})\]\(https?://vertexaisearch\.cloud\.google\.com/[^)\s]*\)")
MAX_SOURCES = 12


def web_sources(values) -> list[str]:
    """Distinct domains, in order, from result text or from a list of domains/URLs (at most MAX_SOURCES)."""
    if isinstance(values, str):
        values = _REDIRECT_LINK_RX.sub(lambda m: f"https://{m[1]}/", values)
    found = _SOURCE_URL_RX.findall(values) if isinstance(values, str) else [
        (_SOURCE_URL_RX.findall(v) or [v])[0] for v in values if isinstance(v, str) and v]
    out: list[str] = []
    for host in found:
        h = host.lower().strip(".")
        h = h[4:] if h.startswith("www.") else h
        if h and "." in h and h not in out and not _is_local_host(h) and not any(s in h for s in _SOURCE_SKIP):
            out.append(h)
            if len(out) == MAX_SOURCES:
                break
    return out


def _touches_internet(command: str) -> bool:
    hosts = [m.group(1) for m in _URL_RX.finditer(command)]
    if hosts:
        return any(not _is_local_host(h) for h in hosts)
    return bool(_WEB_TOOL_RX.search(command))  # web tool with a URL in a variable: assume external


def categories_for_command(command: str, cwd: str | None) -> list[str]:
    """Every source category a shell command touches, most significant first. Always 'inferred'."""
    low = command.lower()
    found: list[str] = []

    def add(c: str) -> None:
        if c not in found:
            found.append(c)

    if _touches_internet(command):
        add("internet")
    paths_in = command_paths(command)
    flipped = low.replace("/", "\\")
    if any(is_under(p, v) for v in CONFIG.vault_roots for p in paths_in) or any(
            paths.is_windows(v) and lower(v) in flipped for v in CONFIG.vault_roots):
        add("vault")
    if any(n.lower() in low for n in CONFIG.state_files):
        add("state")
    if "claude.md" in low or "agents.md" in low or "gemini.md" in low:
        add("instructions")
    for path in paths_in:
        c = category_for_path(path, cwd)
        if c in ("vault", "project", "config", "folder", "state", "instructions"):
            add(c)
    return found or ["shell"]


def category_for_command(command: str, cwd: str | None) -> tuple[str, str | None]:
    """Return (primary category, inferred path) for a shell command. Kept for callers needing one value."""
    cats = categories_for_command(command, cwd)
    found = command_paths(command)
    return cats[0], (found[0] if found else None)


def mcp_category(server: str, tool: str) -> str:
    s, t = server.lower(), tool.lower()
    if "t3" in s and any(k in t for k in ("delegate", "thread_send", "thread_launch", "thread_wait", "task_status", "create_threads")):
        return "agent"
    if "web" in t and "search" in t:
        return "internet"
    return "mcp"
