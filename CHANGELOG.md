# Changelog

## [Unreleased]

## [0.2.0]

### Added

- Six complete colour palettes with fixed accents: Dark and Light first, then four more from dark to light. On the first visit Dark or Light follows the system appearance. Saved per browser and selectable from the top bar or Settings; previous theme preferences migrate automatically.
- Orca and Herdr support: sessions launched from them are linked to their worktree or pane, marked as observed or inferred, and shown with a harness badge. Their data is read from disk only.
- Harness selector in Settings: detect T3 Code, Orca and Herdr automatically, or choose them manually.
- Works without T3 Code: Claude homes are found from `CLAUDE_CONFIG_DIR` (including the Windows user environment) and next to known homes, sessions are marked as local from per-machine markers, and the fleet groups sessions by project when there are no T3 threads.
- Quota commands, opt-in: after consent in the setup wizard or Settings, accounts used in the last 24 hours whose data is older than 30 minutes are checked in the background with the official zero-token commands `claude -p "/usage" --no-session-persistence` (with the user's hooks disabled for that call) and `agy usage --json` (minimum interval per account, 10 minutes by default). With T3 Code present its cache is used while fresh; a command runs only when T3's reading is older than 30 minutes or a window has reset since, and the newer reading is shown. Credentials are never read.
- Sessions archived in their own app leave the fleet and the open threads, and stay in History and Metrics: Claude Desktop (`isArchived` in its session metadata), Codex CLI and app (`archived_sessions/` and the `threads.archived` column of `state_*.sqlite`), and Antigravity app, IDE and CLI (`annotations/<id>.pbtxt`, with `conversation_summaries.db` as fallback). Read only, checked every 10 seconds; unarchiving or newer activity brings the session back, and subagents follow their thread.
- Desktop chats started without a project (the Codex app's `Documents/Codex/<date>/<slug>` folders and Claude Desktop's `scratch-workspaces`) are grouped under «No project» instead of a made-up project per chat; existing sessions are relabelled on startup.
- Codex sessions take the thread name the Codex CLI or app shows (`session_index.jsonl`), including later renames.
- Web searches keep the domains their results returned (Claude, Codex and Antigravity; domains only, never the content), shown on the map's Internet card as «in search results». A Codex page open or find-in-page is a fetch of that URL, and a Codex call with several searches keeps all of them.
- The map hides plumbing: Antigravity rereading its own truncated tool outputs (`.system_generated`) and Claude Desktop's internal `ccd_turn` MCP server (both stay in the history).
- The map can focus any open session, not only T3 threads: CLI and desktop-app sessions and those launched from Orca or Herdr, each with its subagents (from the selector or by clicking the node).
- Quota views show the source and age of each reading, and the homes behind each account. Claude homes sharing an account are grouped within the same environment only (Windows and WSL stay separate).

### Changed

- Profile ids are kept per home in `profile_ids.json`, so installing or removing T3 Code no longer splits a profile's history.
- Detected Claude homes that are copies of another home are skipped and listed in Settings.
- Accepting or declining consumption queries in Settings is saved at once; other unsaved changes stay pending.
- README and documentation describe use without T3 Code, the Orca and Herdr readers, archive detection and the new stored fields, with new screenshots and a [known issues](docs/known-issues.md) page.
- The demo dataset (`scripts/demo_data.py`) declares its accounts as T3 provider instances, so quota appears as it does with T3, and uses invented home paths.

### Fixed

- Codex subagents (multi-agent v2) are recognised as subagents of their parent and no longer repeat the parent's history copied at the top of their rollout; those read before this fix are reimported.
- Narrow windows: the phone-width «Projects» list opens with its threads instead of an empty strip, and between 760 and 1000 px the sidebar logo fits and the four fleet figures wrap into two rows.
- Claude `/usage` output with progress segments (`· 24m of 5h ·`, `· day 7 of 7 ·`) is parsed; an unrecognized format shows its own warning instead of "command failed".
- Quota commands find Claude Code's native `claude.exe` in `~/.local/bin` when its installer did not add it to `PATH`.
- On Windows, quota commands also look in the `PATH` stored in the registry, so a CLI installed after the server started (such as `agy`) is found without a restart.
- Switching off an agent in Settings no longer affects another agent with the same id, such as a T3 Codex instance and the standalone `~/.codex`. Each saved agent now follows its home folder.
- Orca chats show Orca's chat title when the session has no title of its own, instead of the agent name.
- A Herdr workspace named like its folder is no longer repeated in the group name («demo · Herdr», not «demo · Herdr · demo»).

### Removed

- The "possible loop" warning. It fired on any four calls in a row to the same tool, so batch work such as reading one message after another raised it constantly.
- The Scopes panel in Settings and the scope shown on each thread. Folder scopes, including opaque labels for client names, are still read from `config.json`.

## [0.1.1]

### Added

- Published on PyPI: install with `uv tool install vibeobservatory` or `pipx install vibeobservatory`. Releases are built and uploaded by GitHub Actions through PyPI Trusted Publishing.

### Changed

- README links and images use absolute URLs so they render on PyPI.

## [0.1.0]

### Added

- Local collection of Claude Code, Codex and Gemini / Antigravity transcripts, including archived Codex rollouts and T3 Code thread and subagent metadata.
- A dashboard for live agent status, resource and subagent topology, session history, token and context metrics, and compaction notices and forecasts.
- Quota from local provider caches and Codex logs, API list-price cost estimates from T3's pricing cache, and optional ECB exchange-rate updates.
- Agent discovery and settings for profiles, folder scopes and vaults, with an English and Spanish interface.
- A bundled web UI, a REST API and a live WebSocket feed, with token authentication for remote access.

See the [README](README.md) for installation and documentation.
