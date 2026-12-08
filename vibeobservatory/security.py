"""Baseline protection for a loopback web app: Host allowlist, WebSocket Origin check, write-endpoint guard.

Even on 127.0.0.1 a browser tab can reach local endpoints (cross-origin WebSockets, DNS rebinding), so:
- every HTTP/WebSocket request must carry an allowed Host (Starlette TrustedHostMiddleware);
- a WebSocket handshake with an Origin header must come from an allowed host;
- unsafe methods (POST/PUT/PATCH/DELETE) must carry an allowed Origin (browsers always send it), so a page on
  another site cannot drive future Setup/Settings endpoints.
Extra hosts: OBSERVATORY_ALLOWED_HOSTS (comma separated, `*.example.com` wildcards allowed).

Remote use adds OBSERVATORY_ACCESS_TOKEN: the sign-in form sets an HttpOnly, SameSite=Strict
session cookie (Secure on HTTPS); the REST API also accepts `Authorization: Bearer <token>`; the WebSocket needs
the cookie (or the Bearer header for non-browser clients).
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import os
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _bracket(host: str) -> str:
    h = host.strip().lower()
    if h.startswith("["):
        return h
    try:
        if isinstance(ipaddress.ip_address(h), ipaddress.IPv6Address):
            return f"[{h}]"
    except ValueError:
        pass
    return h


def allowed_hosts(bind_host: str | None = None, extra: str | None = None) -> list[str]:
    hosts = list(LOOPBACK_HOSTS)
    value = extra if extra is not None else os.environ.get("OBSERVATORY_ALLOWED_HOSTS", "")
    hosts += [_bracket(h) for h in value.split(",") if h.strip()]
    bind = bind_host if bind_host is not None else os.environ.get("OBSERVATORY_HOST", "")
    if bind and bind not in ("0.0.0.0", "::", "[::]"):
        hosts.append(_bracket(bind))
    return list(dict.fromkeys(hosts))


def host_matches(host: str, hosts: list[str]) -> bool:
    h = _bracket(host)
    for pattern in hosts:
        if pattern == "*" or h == pattern or (pattern.startswith("*.") and len(h) > len(pattern) - 1 and h.endswith(pattern[1:])):
            return True
    return False


def origin_allowed(origin: str | None, hosts: list[str], authority: str = "") -> bool:
    if not origin or origin == "null":
        return False
    try:
        parts = urlsplit(origin)
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
        target = urlsplit(f"{parts.scheme}://{authority}")
        target_port = target.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    if parts.username or parts.password or parts.path or parts.query or parts.fragment:
        return False
    explicit = os.environ.get("OBSERVATORY_ALLOWED_ORIGINS", "").split(",")
    return (origin in [o.strip() for o in explicit] or
            (host_matches(host, hosts) and host.lower() == (target.hostname or "").lower() and port == target_port))


def scope_headers(scope: Scope) -> dict[str, str]:
    """Join split HTTP/2 Cookie fields while preserving the other header semantics."""
    headers: dict[str, str] = {}
    for key, value in scope.get("headers") or []:
        k, v = key.decode("latin-1").lower(), value.decode("latin-1")
        headers[k] = headers[k] + "; " + v if k == "cookie" and k in headers else v
    return headers


class ResponseHeaders:
    """Add baseline browser protections to HTTP responses, including guard rejections."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def protected_send(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                for k, v in ((b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                             (b"referrer-policy", b"same-origin")):
                    if k not in present:
                        headers.append((k, v))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, protected_send)


class OriginGuard:
    """ASGI middleware: Origin check on WebSocket handshakes and on unsafe HTTP methods."""

    def __init__(self, app: ASGIApp, hosts: list[str] | None = None) -> None:
        self.app = app
        self.hosts = hosts if hosts is not None else allowed_hosts()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = scope_headers(scope)
        origin = headers.get("origin")
        if scope["type"] == "websocket":
            if origin is not None and not origin_allowed(origin, self.hosts, headers.get("host", "")):
                await send({"type": "websocket.close", "code": 1008})
                return
        elif scope.get("method", "GET").upper() in UNSAFE_METHODS and not origin_allowed(origin, self.hosts, headers.get("host", "")):
            await PlainTextResponse("Forbidden origin", status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


# ---------------------------------------------------------------- optional access token (remote use)
COOKIE_NAME = "vibeobservatory_session"
COOKIE_MAX_AGE = 30 * 24 * 3600
OPEN_PATHS = {"/healthz", "/auth", "/favicon.svg", "/apple-touch-icon.png"}
MIN_TOKEN_LENGTH = 16


def access_token() -> str:
    """OBSERVATORY_ACCESS_TOKEN, read at call time (empty = local loopback use only)."""
    return os.environ.get("OBSERVATORY_ACCESS_TOKEN", "").strip()


def session_value(token: str) -> str:
    """Cookie value derived from the token: the cookie never carries the token itself, and changing the token
    invalidates every session."""
    return hmac.new(token.encode("utf-8"), b"vibeobservatory-session-v1", hashlib.sha256).hexdigest()


def _cookie(header: str | None, name: str) -> str | None:
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v.strip().strip('"')
    return None


def token_matches(candidate: str | None, token: str | None = None) -> bool:
    token = access_token() if token is None else token
    return bool(token) and candidate is not None and hmac.compare_digest(candidate.encode("utf-8"), token.encode("utf-8"))


def is_authenticated(headers) -> bool:
    """True without a configured token; otherwise a valid session cookie or `Authorization: Bearer <token>`.
    `headers` is any mapping with lower-case keys (ASGI scope headers or Starlette Headers)."""
    token = access_token()
    if not token:
        return True
    auth = headers.get("authorization") or ""
    if auth[:7].lower() == "bearer " and token_matches(auth[7:].strip(), token):
        return True
    cookie = _cookie(headers.get("cookie"), COOKIE_NAME)
    return cookie is not None and hmac.compare_digest(cookie.encode("utf-8"), session_value(token).encode("utf-8"))


def is_https(headers, scheme: str) -> bool:
    return scheme in ("https", "wss") or (headers.get("x-forwarded-proto") or "").split(",")[0].strip() == "https"


def session_cookie(token: str, secure: bool) -> str:
    """Set-Cookie value. No Path: the browser scopes it to the directory of /auth, i.e. the proxy sub-path."""
    return (f"{COOKIE_NAME}={session_value(token)}; Max-Age={COOKIE_MAX_AGE}; HttpOnly; SameSite=Strict"
            + ("; Secure" if secure else ""))


def clear_cookie(secure: bool) -> str:
    return f"{COOKIE_NAME}=; Max-Age=0; HttpOnly; SameSite=Strict" + ("; Secure" if secure else "")


_LOGIN_TEXT = {
    "en": ("Sign in", "Access token", "Open dashboard", "Invalid token.",
           "This vibeObservatory instance requires the access token set in OBSERVATORY_ACCESS_TOKEN."),
    "es": ("Acceso", "Token de acceso", "Abrir el panel", "Token no válido.",
           "Esta instancia de vibeObservatory exige el token de acceso definido en OBSERVATORY_ACCESS_TOKEN."),
}


def login_page(accept_language: str | None, error: bool = False) -> str:
    """Self-contained sign-in page (only the local favicon; relative form action so sub-paths keep working)."""
    lang = "es" if (accept_language or "").lower().startswith("es") else "en"
    title, label, button, invalid, hint = _LOGIN_TEXT[lang]
    err = f'<p class="err" role="alert">{invalid}</p>' if error else ""
    return f"""<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>vibeObservatory · {title}</title><link rel="icon" type="image/svg+xml" href="favicon.svg"><style>
:root{{color-scheme:light dark;--bg:#f6f7f9;--fg:#1f2328;--muted:#59636e;--card:#fff;--line:#d1d9e0;--accent:#2563eb;--err:#c62828}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f1115;--fg:#e6e8eb;--muted:#9aa4af;--card:#171a21;--line:#2a2f3a;--accent:#60a5fa;--err:#f87171}}}}
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,sans-serif}}
form{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:24px;width:min(360px,calc(100vw - 32px));box-sizing:border-box}}
h1{{font-size:16px;margin:12px 0 4px}}p{{color:var(--muted);margin:0 0 16px}}label{{display:block;margin-bottom:6px}}
input{{width:100%;box-sizing:border-box;padding:8px 10px;border:1px solid var(--line);border-radius:6px;background:transparent;color:inherit;font:inherit}}
button{{margin-top:14px;width:100%;padding:8px;border:0;border-radius:6px;background:var(--accent);color:#fff;font:inherit;cursor:pointer}}
.err{{color:var(--err);margin:12px 0 0}}</style></head><body>
<form method="post" action="auth"><img src="favicon.svg" alt="" width="40" height="40"><h1>vibeObservatory · {title}</h1><p>{hint}</p>
<label for="token">{label}</label><input id="token" name="token" type="password" autocomplete="current-password" required autofocus>
<button type="submit">{button}</button>{err}</form></body></html>"""


class TokenGuard:
    """ASGI middleware: with OBSERVATORY_ACCESS_TOKEN set, every request except /healthz and /auth needs the
    session cookie or a Bearer token. API calls get 401 JSON, page loads get the sign-in page, WebSockets are
    closed (1008) before accept."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = scope_headers(scope)
        if not access_token():
            if any(k in headers for k in ("x-forwarded-for", "forwarded", "x-real-ip")):
                logging.getLogger(__name__).warning("Proxy headers rejected: configure OBSERVATORY_ACCESS_TOKEN")
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await PlainTextResponse("Proxy access requires OBSERVATORY_ACCESS_TOKEN", status_code=403)(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        if is_authenticated(headers):
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or "/"
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if path in OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        if path.startswith("/api/") or "text/html" not in (headers.get("accept") or ""):
            resp = JSONResponse({"detail": "authentication required"}, status_code=401,
                                headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
        else:
            resp = HTMLResponse(login_page(headers.get("accept-language")), status_code=401,
                                headers={"Cache-Control": "no-store"})
        await resp(scope, receive, send)


def require_write_guard(request: Request) -> None:
    """FastAPI dependency for write endpoints (defence in depth on top of the middlewares)."""
    if not is_authenticated(request.headers):
        raise HTTPException(401, "authentication required")
    hosts = allowed_hosts()
    host = (request.headers.get("host") or "").rsplit(":", 1)[0] if not (request.headers.get("host") or "").startswith("[") \
        else (request.headers.get("host") or "").split("]")[0] + "]"
    if not host_matches(host, hosts) or not origin_allowed(request.headers.get("origin"), hosts, request.headers.get("host", "")):
        raise HTTPException(403, "write requests need an allowed Host and Origin")
