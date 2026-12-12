# Privacy and security

## Source access

Observatory reads the transcripts and selected metadata its sources already produce. It does not execute recorded commands, visit recorded URLs or open files merely because an agent referenced them. The T3 collector reads selected SQLite projections and supported settings and caches. It leaves encrypted T3 inputs, including `connection-catalog.json` and files under `secrets/`, unopened.

The Orca and Herdr readers take session ids, worktree or pane, state and Orca's chat title from Orca's metadata databases and Herdr's `session.json`. They never read `orca-runtime.json`, Orca's secret stores or keys, environment values, terminal text or prompts, never contact either app and install nothing. Archive state comes from each app's own metadata (Claude Desktop session files, Codex `archived_sessions/` and `state_*.sqlite`, Antigravity annotations). From Claude's `.claude.json` only `oauthAccount.accountUuid` is kept, as a salted hash for grouping homes; Claude's and Codex's credential files are never opened.

The quota reader parses the T3 provider cache JSON and retains `usageLimits` and the display metadata it needs. It discards `auth` and other unneeded account fields. For Codex it can fall back to quota readings in local rollouts. Cost estimates use T3's local model-rate cache. These features make no provider requests.

SQLite connections to T3, Antigravity, Codex and Orca use read-only mode on the source or on a validated local snapshot. Snapshot mode reads source files and performs all writes, including WAL checkpointing, on copies in the Observatory data directory. Direct mode uses SQLite's read locks in the existing SHM file. If the owner closes a WAL database between the sidecar check and opening it, SQLite can recreate the WAL and SHM files before Observatory falls back to a snapshot. Use `sqlite_read_mode: "snapshot"` or a read-only mount with automatic snapshot selection when the source directory must remain untouched. See [Architecture](architecture.md#external-sqlite-reads).

## Stored data and redaction

The audit database records session and thread metadata, project and file paths, titles, tool names, commands, URLs, search queries and the domains their results returned, times, token counts, and relationships. It records sizes and counts where available for prompts, responses and tool output. Full transcripts, prompt and response bodies, raw tool output, and file contents are outside the audit schema. Source SQLite snapshots are private working copies that may contain columns and rows outside that schema.

Before storing targets such as commands, URLs and queries, the ingesters redact recognized patterns. Examples include credential flags and assignments, authorization headers, URL credentials, and signed URL parameters. Coverage is pattern-based and unusual encodings, unknown credential forms or other sensitive metadata can survive. Treat `observatory.sqlite`, its sidecars, source snapshots, logs and local configuration as private.

Client scopes in `clear` mode keep readable names. With `label`, configured client paths and matching text can receive stable opaque labels. Labels use HMAC with a generated local `salt.bin`. Keep that file private and retain it if labels need to stay stable across re-imports. Labeling is scoped to recognized client identifiers. Internal source paths, including those used to resume transcript ingestion, and SQLite snapshots can still contain original paths.

`exclude_markers` match substrings case-insensitively. Where an ingester checks the path or text, a match can suppress an event or replace identifying metadata with `<excluded>`. Session bookkeeping and usage can remain. New classification settings do not scrub prior transcript rows. See [Configuration](configuration.md#user-settings) and the [audit schema](audit-schema.md).

## Browser and API access

- **Host checks.** `TrustedHostMiddleware` limits accepted HTTP and WebSocket hosts to help prevent DNS rebinding. Defaults cover loopback names, with additions from the bind host and `OBSERVATORY_ALLOWED_HOSTS`.
- **Origin checks.** `OriginGuard` requires an allowed Origin for POST, PUT, PATCH and DELETE requests to prevent cross-site writes. It also checks the Origin on WebSocket handshakes that provide it. Browser Origins must match the allowed Host and port or appear in `OBSERVATORY_ALLOWED_ORIGINS`.
- **Token checks.** With `OBSERVATORY_ACCESS_TOKEN` set, `TokenGuard` requires a valid session cookie or `Authorization: Bearer <token>` for protected HTTP requests and WebSockets. The browser sign-in form submits a URL-encoded `token` field to `POST /auth`. `GET /auth` shows sign-in and supports logout. It never authenticates a token from the URL.
- **Session cookie.** A successful sign-in sets an HMAC-derived cookie with `HttpOnly` and `SameSite=Strict`, plus `Secure` when HTTPS is detected. Changing the token invalidates existing cookies. `GET /auth?logout=1` clears the browser cookie.
- **Proxy handling.** Without a token, `TokenGuard` rejects requests bearing `Forwarded`, `X-Forwarded-For` or `X-Real-IP`. A proxy can omit these headers, so configure a token for every remote or proxied deployment. See the [HTTPS proxy guide](configuration.md#https-reverse-proxy-under-a-subpath).

## Outbound traffic

By default the app makes no outbound internet requests. Monitoring adds no model calls, hooks, telemetry, or MCP servers.

After explicit consent in Setup or Settings, quota queries run the official `claude -p "/usage"` and `agy usage --json` commands in the background. Those CLIs contact their providers with the user's own sign-in to report usage; Observatory never reads their credentials, passes no prompt, disables hooks and MCP servers for the Claude call, and rejects any response that is not a zero-cost local `/usage` result. Nothing runs without saved consent, and revoking it stops queued commands. See [Quota queries](../README.md#quota-queries). The optional exchange-rate updater in `fx.py` attempts a download at most once in 24 hours, using a fixed HTTPS endpoint at the European Central Bank and sending no user data or cookies.

The downloader limits the response to 64 KiB, uses a 10-second socket timeout and checks a 20-second elapsed-time budget while reading the body. It permits up to two redirects within the same HTTPS host and reference-rate path prefix. XML containing `DOCTYPE` or `ENTITY` declarations is rejected before parsing, and the USD rate and date are validated. A failed refresh retains the last valid rate.
