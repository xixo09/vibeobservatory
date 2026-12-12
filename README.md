<h1 align="center"><img src="https://raw.githubusercontent.com/xixo09/vibeobservatory/main/docs/assets/banner.svg" alt="vibeObservatory: see what your coding agents are doing" width="100%"></h1>

Local-first, read-only observability for AI coding agents: Claude Code, Codex and Gemini / Antigravity, whether you run them on their own, from their desktop apps or through T3 Code, Orca or Herdr. It shows what every agent is doing right now, which files, tools, MCP servers and web sources it touched, how subagents fan out, and how much context and tokens each thread uses.

> **Unofficial project.** vibeObservatory is not affiliated with, endorsed by or maintained by T3 Tools, Inc., Anthropic, OpenAI, Google or the makers of Orca and Herdr. T3 Code and the other product names belong to their owners and are used only to say what it works with. It reads local histories and can optionally run official usage commands after consent.

<p align="center">
  <img src="https://raw.githubusercontent.com/xixo09/vibeobservatory/main/docs/assets/screenshot-fleet.png" alt="Fleet page: working-now KPIs, a 'Quota left' card with one bar for the 5-hour window and one for the week shared by every account, a 'Need attention' bar and the open threads grouped by project, outlined in red when they need you and in green while they work; the header 'Live' button sums up the current work" width="100%">
</p>
<p align="center">
  <img src="https://raw.githubusercontent.com/xixo09/vibeobservatory/main/docs/assets/screenshot-map-focus.png" alt="Map in focus mode: one thread on the left, its parallel subagents stacked in the middle and the internet, instructions, MCP, commands and folders they used on the right" width="49%">
  <img src="https://raw.githubusercontent.com/xixo09/vibeobservatory/main/docs/assets/screenshot-metrics.png" alt="Metrics page: output, input, cache hit rate and sessions, quota by account with every window, reset credits and read time, 7, 30 and 90 day or all-time periods, and the trend per provider" width="49%">
</p>

<sub>Screenshots use invented projects and threads (`scripts/demo_data.py`), not real data.</sub>

## Privacy and safety

- **Read-only monitoring.** The collector reads existing transcripts and SQLite databases, using read-only connections or local snapshots. Encrypted T3 files are outside the collector's inputs.
- **Quota and cost estimates.** Quota uses T3 provider caches while fresh, Codex logs, and optional zero-token CLI usage commands after consent. Cost estimates use pricing already cached by T3 (without T3, no cost estimate).
- **Zero token overhead.** The app makes no model calls and adds no hooks or MCP server. It makes no outbound internet requests by default. After consent, official usage commands contact their providers; Settings can also enable a daily public exchange-rate download from the European Central Bank.
- **Private local data.** The audit stores metadata such as paths, tool names, commands, URLs, search queries, thread titles, timings and token counts. Pattern-based redaction covers recognized secrets. Treat the entire data directory, including SQLite snapshots and logs, as private.
- **Local by default.** The server binds to `127.0.0.1`, checks the `Host` header (DNS-rebinding protection) and the `Origin` of WebSockets and write requests. Set an access token for remote use.
- **Local storage.** The collector keeps its database and snapshots in the configured data directory.

### Quota queries

The setup wizard asks whether to accept consumption queries. `quota_commands_consent` is `"accepted"`, `"declined"` or `null` (not asked). Existing configurations without the field have no consent: no commands run until accepted in Settings. Accepting enables the command switches by default; they can then be turned off individually. Declining or revoking consent turns them off and disables them. The backend rejects attempts to enable queries without consent, and workers recheck saved consent immediately before launching a command.

Quota commands run in the background only for accounts used in the last 24 hours whose reading is older than 30 minutes. With T3 present its cache is used while fresh; when T3's reading is older than 30 minutes or one of its windows has reset, a consented command refreshes it and the newer reading is shown; Orca is not a quota source. In Settings or `config.json`, `quota_commands` controls CLI queries after consent. `quota_command_interval_minutes` sets the minimum between attempts per account: 10 minutes by default, at least 5, including failed attempts and server restarts. Every command has a 30-second timeout. Claude uses `claude -p "/usage" --no-session-persistence --output-format json --settings '{"disableAllHooks":true}' --strict-mcp-config`: `/usage` is a local command, but Claude still starts a session and would run your `SessionStart` hooks and start your MCP servers on every check, so hooks and MCP servers are disabled for that call only (nothing is saved). The CLI must be a native executable, found on `PATH` or in `~/.local/bin` (where Claude Code's native installer puts `claude.exe` without always adding it to `PATH`); npm `.cmd` wrappers are never started, and Settings shows that as its own warning. `agy usage` opens no session. A response without `local_command: "usage"` and zero cost disables that source for the account and displays a warning; revoking and accepting consent again re-enables it. Codex currently uses rollout rate limits only; the app-server fallback is not enabled. Antigravity has its own `quota_command_agy` switch, enabled by default after consent and subject to the main switch. Observatory executes the official `agy usage --json` binary and never reads its credentials.

Claude homes are grouped using a salted hash of `oauthAccount.accountUuid` from `.claude.json`, only within the same environment; Windows homes mounted under `/mnt/c` remain separate from native WSL homes. Only that salted hash is kept: emails and other fields of `.claude.json` are discarded when it is parsed, and credential files are never opened. Codex has one quota per physical home: identical paths/junctions merge, different homes remain separate because Observatory does not read `auth.json`. The account detail lists profiles, homes, source and reading age. Commands run only against native homes; run Observatory separately in Windows and WSL. Antigravity CLI queries support its default local home only (the CLI has no documented home selector).

`quota_command_claude` independently controls Claude queries after consent. Turning off command queries leaves passive T3 cache and Codex rollout readings available. A query already in progress may finish after consent is revoked; queued workers recheck consent and do not start a new command.

## Quick start

Requires Python 3.11+ (3.14 recommended). Archived Codex sessions (`.jsonl.zst`) use the standard library on 3.14 and the `zstandard` package below that (installed automatically).

Install it from [PyPI](https://pypi.org/project/vibeobservatory/) (the package includes the web UI) and run it:

```bash
uvx vibeobservatory serve            # run without installing
# or
uv tool install vibeobservatory      # or: pipx install vibeobservatory
vibeobservatory serve
```

Each [release](https://github.com/xixo09/vibeobservatory/releases) also attaches the same wheel, which installs the same way from its file path. On Windows, follow [Windows setup](#windows-setup). To run from source, see [Development](#development).

Open <http://127.0.0.1:8765>. On first start, setup lists discovered agent homes, lets you configure vault folders and the visibility of the password-manager audit, and asks whether to allow [quota queries](#quota-queries). You can change these options later under **Settings**, along with the interface language (English or Spanish) and the colour palette (also in the top bar). Folder scopes (for example, opaque labels for client names) are set only in `config.json`; see [configuration](docs/configuration.md).

**Alerts**, in the header, tells you when an agent finishes, fails or waits for you, with a system notification, a sound of your choice or both. It works while the page is open and is set per browser.

**Pages.** **Fleet** shows the open threads and sessions grouped by project and what each one is doing; **Map** shows the files, commands, MCP servers, web sources and subagents behind them (pick a thread or session in its selector to focus it); **History** and **Metrics** cover past sessions, tokens and quota; **Settings** holds agent homes, harnesses and quota consent. Sessions archived in their own app leave Fleet and stay in History.

**Installing with a coding agent.** If an agent installs it for you, ask it to finish by starting `vibeobservatory serve`, opening the URL and walking you through setup and the pages above.

Other commands:

| Command | What it does |
|---|---|
| `vibeobservatory serve [--host H] [--port P]` | Collector + web UI (default `127.0.0.1:8765`). |
| `vibeobservatory import` | Import the whole history once and exit. |
| `vibeobservatory agents` | Print the discovered agent homes and T3 backends. |
| `vibeobservatory --data-dir DIR …` | Use another data directory. |

## Configuration

Deployment options come from environment variables, including an optional `.env` file in the data directory. User preferences live in `<data dir>/config.json` (see [`config.example.json`](https://github.com/xixo09/vibeobservatory/blob/main/config.example.json)) and common options can be changed in the UI.

| Variable | Purpose |
|---|---|
| `OBSERVATORY_HOST`, `OBSERVATORY_PORT` | Bind address and port (`127.0.0.1`, `8765`). |
| `OBSERVATORY_DATA_DIR` | Data directory (database, `config.json`, snapshots). |
| `OBSERVATORY_T3_DIR` | T3 data folder (default `~/.t3/userdata`, or the detected WSL backend). |
| `OBSERVATORY_PATH_MAP` | `from=to` pairs (`;` separated) to open agent paths from another namespace (for example WSL). Applied to disk access only, never to displayed paths. |
| `OBSERVATORY_ALLOWED_HOSTS` | Extra host names allowed in `Host` (comma separated, `*.example.com` allowed). |
| `OBSERVATORY_ALLOWED_ORIGINS` | Extra exact browser origins for writes and WebSockets (comma separated). |
| `OBSERVATORY_ACCESS_TOKEN` | Access token for remote use (see below). |
| `OBSERVATORY_LOG_LEVEL`, `OBSERVATORY_LOG_FILE` | Log level; `OBSERVATORY_LOG_FILE=0` disables the rotating `server.log`. |
| `OBSERVATORY_FRONTEND_DIR` | Serve a custom web UI build. |

## T3 Code, Orca and Herdr

None of them is required: without a harness, sessions are grouped by project. **Settings › Orchestrators (harnesses)** offers automatic detection or a manual selection of T3 Code, Orca and Herdr. Automatic mode checks whether their data folders exist. Manual mode reads only the selected harnesses; saved attribution history is retained. The agent switches separately control transcript reading, including standalone CLIs. Existing `discovery.t3` preferences still limit discovery of agent homes from T3.

```json
{
  "orchestrators": { "mode": "manual", "enabled": ["orca", "herdr"] }
}
```

Orca defaults to `%APPDATA%\orca` on Windows, `~/Library/Application Support/orca` on macOS, and `${XDG_CONFIG_HOME:-~/.config}/orca` on Linux. `ORCA_USER_DATA_PATH` overrides its default. Herdr defaults to `%APPDATA%\herdr` on Windows and `${XDG_CONFIG_HOME:-~/.config}/herdr` elsewhere. Optional `orca_dir` and `herdr_dir` keys in `config.json` override these paths; `t3_dir` keeps its existing meaning. Detection covers the current OS; point these keys at mounted folders to read another installation.

Attribution uses provider + native session id from Orca's metadata databases or Herdr v3 `session.json`. Explicit Orca account homes are also discovered. Each session exposes an `orchestrators` list in the API, with context, source, relation and `observed`/`inferred` evidence. Fleet groups each session under its worktree or workspace, and the history and session detail show harness badges; an Orca chat without a title of its own shows Orca's. Folder and time matching is used only within 120 seconds and with a unique session and pane candidate; it never proves local execution. Orca transcript entrypoints also establish observed attribution without an installed Orca, but only local disk metadata proves execution on this machine for Claude.

The readers never contact the harness servers, install hooks or launch agents. Orca databases are read through temporary SQLite snapshots in Observatory's own data directory; the copies are removed after the metadata query. Only selected metadata (ids, worktree or pane, state and chat title) is cached. `orca-runtime.json`, Orca's secret stores, environment values, terminal text and prompts are not read by these integrations. Herdr socket polling and Windows named pipes are not implemented. Orca automations and bots are not identified as such yet: their runs appear as ordinary Orca sessions.

## Remote access

Every proxy, tunnel and exposed deployment requires a long random access token, even when the app binds to loopback. A proxy can rewrite Host and omit forwarding headers, so the app cannot always detect exposure. Add the public name to the allowed hosts:

```bash
export OBSERVATORY_ACCESS_TOKEN=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
export OBSERVATORY_ALLOWED_HOSTS=observatory.example.ts.net
vibeobservatory serve --host 0.0.0.0
```

- Browsers sign in at `/auth` using the form; never put tokens in URLs (logs and browser history retain them). The server sets an `HttpOnly; SameSite=Strict` session cookie (`Secure` over HTTPS). `/auth?logout=1` signs out.
- Scripts can call the REST API with `Authorization: Bearer <token>`.
- The live WebSocket requires the session cookie (or the Bearer header).
- `/healthz` stays open and returns no sensitive data.
- Non-loopback startup without a token is refused unless `--allow-unauthenticated` or `OBSERVATORY_ALLOW_UNAUTHENTICATED=1` is set. Requests with `Forwarded`, `X-Forwarded-For` or `X-Real-IP` are rejected and logged when no token is configured.

Browser writes and WebSockets require an Origin matching Host **and port**. If a TLS proxy rewrites Host, set `OBSERVATORY_ALLOWED_ORIGINS=https://observatory.example.com` (comma-separated exact origins), keep its upstream Host allowed, and configure the token. Preserve the public Host where possible. For Vite development, explicitly allow `http://localhost:5173` (or its actual origin); other localhost ports are not trusted automatically.

The UI uses relative URLs, so it works under a sub-path: a proxy that maps `https://host/observatory/` to `http://127.0.0.1:8765/` (stripping the prefix) needs no extra setting. Keep the trailing slash in the public URL.

## Windows setup

Tested on Windows 11 with Windows PowerShell 5.1. Run these commands in a normal (non-administrator) PowerShell window.

**1. Install uv.** [uv](https://docs.astral.sh/uv/) installs the app in its own environment and downloads a suitable Python if none is installed:

```powershell
winget install --id astral-sh.uv --source winget
```

Close and reopen PowerShell so `uv` is on the `PATH`.

**2. Install vibeObservatory.**

```powershell
uv tool install vibeobservatory
uv tool update-shell
```

`uv tool update-shell` adds the tool folder (`%USERPROFILE%\.local\bin`) to your user `PATH`. Reopen PowerShell after it. If you prefer pipx, `pipx install vibeobservatory` works the same way. To install a downloaded wheel instead, pass its path: `uv tool install "$env:USERPROFILE\Downloads\vibeobservatory-<version>-py3-none-any.whl"`.

**3. Check what it finds and start it.**

```powershell
vibeobservatory agents     # discovered agent homes and the T3 backend
vibeobservatory serve      # keep this window open; Ctrl+C stops it
```

Open <http://127.0.0.1:8765> and complete the first-run setup.

**Where things live**

| What | Default location |
|---|---|
| Observatory data (database, `config.json`, `.env`, `server.log`) | `%LOCALAPPDATA%\vibeobservatory` (change with `--data-dir` or `OBSERVATORY_DATA_DIR`) |
| T3 Code | `%USERPROFILE%\.t3\userdata` (or the WSL backend T3 reports) |
| Claude Code | `%USERPROFILE%\.claude`, plus `CLAUDE_CONFIG_DIR` if set |
| Codex (CLI and desktop app) | `CODEX_HOME` (process or user environment variable), else `%USERPROFILE%\.codex` |
| Antigravity | `%USERPROFILE%\.gemini\antigravity` and `%USERPROFILE%\.gemini\antigravity-cli` |

Homes configured as provider instances in T3 Code are discovered automatically. If you keep several Claude Code or Codex homes elsewhere (for example one per account), add them to `profiles` in `%LOCALAPPDATA%\vibeobservatory\config.json`, then rename or hide them under **Settings**:

```json
{
  "schema_version": 1,
  "profiles": [
    { "id": "claude-work", "driver": "claude", "home": "D:\\agents\\claude-work", "label": "Claude work" },
    { "id": "codex-main", "driver": "codex", "home": "D:\\agents\\codex", "label": "Codex" }
  ]
}
```

Keep each `id` unchanged once history has been imported; it is stored with every session. The first `serve` (or `vibeobservatory import`) reads the whole existing history, which can take a few minutes with large histories.

**Run it in the background.** `pythonw.exe` from the tool's environment runs the server without any window. Warnings and errors still go to `server.log`:

```powershell
# start
$pyw = Join-Path (uv tool dir) 'vibeobservatory\Scripts\pythonw.exe'
Start-Process -FilePath $pyw -ArgumentList '-m', 'vibeobservatory', 'serve'
# stop
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'vibeobservatory(\.exe)?"? .*serve' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

To start it when you sign in, register a scheduled task for your user (no administrator rights needed). Remove it with `Unregister-ScheduledTask vibeObservatory`:

```powershell
$pyw     = Join-Path (uv tool dir) 'vibeobservatory\Scripts\pythonw.exe'
$action  = New-ScheduledTaskAction -Execute $pyw -Argument '-m vibeobservatory serve'
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$opts    = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName vibeObservatory -Action $action -Trigger $trigger -Settings $opts
```

With pipx, use `pythonw.exe` under `pipx environment --value PIPX_LOCAL_VENVS` instead (`…\vibeobservatory\Scripts\pythonw.exe`).

**Update or uninstall.** Update with `uv tool upgrade vibeobservatory` (or `uv tool install --force <wheel>` for a downloaded file). `uv tool uninstall vibeobservatory` removes the app but keeps `%LOCALAPPDATA%\vibeobservatory`; delete that folder too to remove all collected data.

**Troubleshooting**

- *Port in use*: `vibeobservatory serve --port 8766`.
- *An agent is missing*: run `vibeobservatory agents`; if its home is not listed, add it to `profiles` as above. Settings changes are picked up within about ten seconds.
- *Logs*: `%LOCALAPPDATA%\vibeobservatory\server.log`.
- *`ImportError` or "an Application Control policy has blocked this file" for `_pydantic_core` (or for `python.exe` / `vibeobservatory.exe`)*: Windows Smart App Control, or an App Control for Business policy, is enforcing and blocks unsigned native files. Check with `(Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy').VerifiedAndReputablePolicyState`: `1` (on) blocks; `2` (evaluation) and `0` (off) do not. A signed python.org interpreter and `python -m vibeobservatory serve` avoid the launcher and uv's Python, but `pydantic_core` is still blocked. The only fix is to turn Smart App Control off (Windows Security › App & browser control) or ask the policy owner for an exception. That is the user's decision; do not change it on their behalf.

### T3 Code on WSL

T3 Desktop can run its server inside a WSL distribution. Observatory reads one T3 database at a time and reports the selected backend in `vibeobservatory agents` and `/api/status`. See [Windows and WSL](https://github.com/xixo09/vibeobservatory/blob/main/docs/configuration.md#windows-and-wsl) for backend detection and a path mapping example.

SQLite sources on read-only or cross-OS mounts are read through validated snapshots automatically. WSL cross-OS paths and read-only mounts require copying the database and WAL to local storage when sources change; allow temporary disk space and additional I/O proportional to their size.

## Status

The database schema, `config.json` format and API may change before `1.0`. Used daily on Windows 11 and checked on Ubuntu under WSL 2, including Orca, Herdr and T3 Code running there; macOS and native Orca and Herdr on Windows have not been tested yet. Action coverage varies with the transcript format; older Codex sessions may show token counts with few recorded actions.

## Documentation

- [Architecture](https://github.com/xixo09/vibeobservatory/blob/main/docs/architecture.md) covers ingestion, SQLite access, the API, frontend and wheel.
- [Configuration](https://github.com/xixo09/vibeobservatory/blob/main/docs/configuration.md) covers settings and deployment on Windows, WSL and behind an HTTPS proxy.
- [Privacy and security](https://github.com/xixo09/vibeobservatory/blob/main/docs/privacy-and-security.md) covers collected data, redaction, authentication and outbound traffic.
- [Audit schema and API](https://github.com/xixo09/vibeobservatory/blob/main/docs/audit-schema.md) lists stored fields, queries and endpoints.
- [Known issues](https://github.com/xixo09/vibeobservatory/blob/main/docs/known-issues.md) lists current limitations and open bugs.
- [Changelog](https://github.com/xixo09/vibeobservatory/blob/main/CHANGELOG.md) records public releases.

## Development

Building the frontend requires Node.js **^20.19.0 or >=22.12.0**, matching Vite's engine requirement.

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"    # Windows: .venv\Scripts\pip
cd frontend && npm ci && npm run build && cd ..
.venv/bin/python -m vibeobservatory serve                       # uses ./data when that folder exists
.venv/bin/pytest && .venv/bin/ruff check .
cd frontend && npx oxlint && npx tsc -b
```

Building the wheel with the UI inside:

```bash
cd frontend && npm ci && npm run build && cd ..
python scripts/bundle_frontend.py      # copies frontend/dist into vibeobservatory/web
python -m build                        # or: uv build
```

Screenshots and UI checks: `python scripts/demo_data.py <empty-dir>` writes a fictional dataset (its own data directory and fake T3 database, discovery off); its docstring shows how to serve it on a separate port.

## Author

[xixo09](https://github.com/xixo09) · [@xixo_u](https://x.com/xixo_u) on X · [github.com/xixo09/vibeobservatory](https://github.com/xixo09/vibeobservatory).

## License

[MIT](https://github.com/xixo09/vibeobservatory/blob/main/LICENSE). The wordmark uses outlines of Gabarito (SIL Open Font License 1.1).
