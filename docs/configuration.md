# Configuration

## Data directory and precedence

The CLI selects the data directory in this order:

1. `--data-dir DIR` before the subcommand, as in `vibeobservatory --data-dir ./local-data serve`.
2. The process variable `OBSERVATORY_DATA_DIR`.
3. An existing `data/` directory at the root of a source checkout.
4. The per-user directory for the OS. Windows uses `%LOCALAPPDATA%\vibeobservatory` (with a home-directory fallback), macOS uses `~/Library/Application Support/vibeobservatory`, and Linux uses `$XDG_DATA_HOME/vibeobservatory` or `~/.local/share/vibeobservatory`.

The selected directory holds the collector database, `config.json`, logs and any SQLite snapshots. Keep it writable by the service account. See [Privacy and security](privacy-and-security.md) for data handling.

The optional UTF-8 `<data dir>/.env` accepts `KEY=VALUE` lines. Existing process variables take precedence. The CLI loads this file before resolving the `serve` defaults and log level, so explicit `--host` and `--port` take precedence over their environment values. `--allow-unauthenticated` opts in to the same override as its environment variable. Set `OBSERVATORY_DATA_DIR` in the launching environment to select a directory before its `.env` is read.

| Variable | Purpose |
| --- | --- |
| `OBSERVATORY_DATA_DIR` | Select the writable data directory. |
| `OBSERVATORY_HOST`, `OBSERVATORY_PORT` | Bind address and port, defaulting to `127.0.0.1` and `8765`. |
| `OBSERVATORY_ACCESS_TOKEN` | Shared access token for browsers and API clients. Set a long random value for remote access. |
| `OBSERVATORY_ALLOWED_HOSTS` | Extra allowed Host names, comma separated. Subdomain patterns such as `*.example.com` are supported. |
| `OBSERVATORY_ALLOWED_ORIGINS` | Extra browser origins for writes and WebSockets, comma separated. Use exact origins including scheme and any non-default port. |
| `OBSERVATORY_ALLOW_UNAUTHENTICATED` | `1` or `true` permits a non-loopback bind without a token. Keep it off for shared or proxied deployments. |
| `OBSERVATORY_T3_DIR` | Path to T3's data directory. Defaults to `~/.t3/userdata` with backend detection when enabled. |
| `OBSERVATORY_PATH_MAP` | Semicolon-separated `source=destination` path prefixes for disk access across namespaces. Classification and display use paths as recorded by agents. |
| `OBSERVATORY_LOG_LEVEL`, `OBSERVATORY_LOG_FILE` | Log level (default `INFO`). Set `OBSERVATORY_LOG_FILE=0` to disable the rotating `server.log`. |
| `OBSERVATORY_FRONTEND_DIR` | Directory containing a custom built UI and its `index.html`. |
| `CODEX_HOME` | Codex's primary home. The default lookup checks the process environment, then the Windows user registry on Windows, then `~/.codex`. |

## User settings

Start with [`config.example.json`](../config.example.json) or use the UI's setup and Settings. The JSON file uses `schema_version: 1`. Its settings are optional.

| Key | Purpose |
| --- | --- |
| `profiles` | Agent home pins. Each has a stable `id`, a `driver` (`claude`, `codex` or `gemini`), a `home`, and optional `label`, `scope`, `color` and `enabled`. Keep IDs stable across edits. |
| `discovery` | Boolean switches `t3`, `standalone`, `env` and `detected` enable discovery from T3 settings, standard homes, environment settings and Claude homes found next to known ones. All default to true. |
| `orchestrators` | `mode` is `auto` (read every detected harness) or `manual`; `enabled` lists the harnesses read in manual mode (`t3`, `orca`, `herdr`). Switched-off harnesses keep their stored rows but are hidden. |
| `orca_dir`, `herdr_dir` | Override the Orca and Herdr data folders. Defaults: `%APPDATA%\orca` / `%APPDATA%\herdr` on Windows, `~/Library/Application Support/orca` on macOS, `${XDG_CONFIG_HOME:-~/.config}/orca` / `herdr` on Linux. `ORCA_USER_DATA_PATH` also overrides Orca's folder. |
| `quota_commands_consent`, `quota_commands`, `quota_command_claude`, `quota_command_agy`, `quota_command_interval_minutes` | Consent (`accepted`, `declined` or `null`) and switches for the zero-token usage commands, plus the minimum minutes between attempts per account (default 10, minimum 5). Without accepted consent every switch is off. See [Quota queries](../README.md#quota-queries). |
| `t3_dir`, `codex_home`, `codex_extra_homes`, `antigravity_homes` | Source overrides. `t3_dir` takes precedence over `OBSERVATORY_T3_DIR`. `antigravity_homes` maps entrypoint names to data directories. |
| `vault_roots`, `vault_tools` | Knowledge vault folder roots and associated tools. Vault roots can point to any notes or knowledge directory. |
| `scopes` | Folder rules with `root`, optional display `name`, and `kind` such as `client` or `private`. For client scopes, `label_mode: "clear"` preserves readable names, while `"label"` uses opaque labels for recognized client identifiers. `client_mode` (default `"clear"`) set to `"label"` labels every client scope. Scopes are edited in this file only. |
| `project_roots`, `config_roots`, `state_files` | Workspace roots for relative project labels, extra configuration roots, and state-file names such as `STATE.md`. |
| `exclude_markers` | Case-insensitive substrings used when filtering matching paths and other source metadata. |
| `secrets_visible` | Show or hide the secrets audit in the UI. Secret detection and redaction remain active. |
| `sqlite_read_mode` | `auto` (default), `snapshot` or `direct` for external SQLite sources. See [SQLite reads](architecture.md#external-sqlite-reads). |
| `poll_seconds`, `t3_poll_seconds`, `hot_window_seconds`, `cold_poll_seconds` | Collector timing in seconds, defaulting to 2, 4, 900 and 30. |
| `max_target_chars`, `live_minutes` | Default target length limit (400) and live endpoint lookback (15 minutes). |
| `fx` | `usd_per_eur` and `date` set a manual USD-per-EUR rate and its date. Set `auto_update: true` to enable daily ECB updates. The active rate uses a cached ECB result when enabled and available, otherwise the manual or built-in rate. |

The collector reloads changed settings during discovery, roughly every ten seconds. Classification changes apply as new data is ingested. A re-import into a fresh database is needed to apply new rules throughout transcript history.

## Windows and WSL

T3 Desktop's `desktop-settings.json` provides `wslBackendEnabled` and `wslDistro`. Observatory reads one T3 database at a time. With discovery enabled and no explicit T3 directory, it can use a detected backend when the native database is absent. Use `vibeobservatory agents` or `/api/status` to check the selected backend.

When Observatory runs on Windows and T3 reports Linux paths, set a mapping such as the following in the data directory's `.env`:

```dotenv
OBSERVATORY_PATH_MAP=/home/you=\\wsl.localhost\Ubuntu\home\you
```

In WSL, a Windows T3 data directory can be found under `/mnt/c/Users/you/.t3/userdata`. Put the writable Observatory data directory on the Linux filesystem. The Windows source checkout launcher `start.ps1` uses `/healthz` when waiting for a newly started server.

## HTTPS reverse proxy under a subpath

For `https://observatory.example.ts.net/observatory/`, set `OBSERVATORY_ACCESS_TOKEN` and add `observatory.example.ts.net` to `OBSERVATORY_ALLOWED_HOSTS`. Terminate HTTPS at the proxy, forward WebSocket upgrades, strip `/observatory/` on the way upstream, and forward the remaining path to `http://127.0.0.1:8765/`. Preserve the public Host, including an explicit port if used, and set `X-Forwarded-Proto: https` so the sign-in cookie receives `Secure`.

If the proxy rewrites Host, keep its upstream Host allowed and add `https://observatory.example.ts.net` to `OBSERVATORY_ALLOWED_ORIGINS`. Keep the trailing slash on the public URL so relative asset, API and WebSocket URLs resolve under the prefix. Open the dashboard and enter the token in the sign-in form. Scripts use `Authorization: Bearer <token>`.
