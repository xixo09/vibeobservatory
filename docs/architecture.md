# Architecture

## Collection and storage

`vibeobservatory serve` starts a deterministic collector in a background thread. It discovers inputs, refreshes T3 and local session metadata, and imports available history before entering its live polling loop. `vibeobservatory import` runs the initial import and exits. Both write to the local WAL-mode `observatory.sqlite`.

- `ingest_claude.py` reads Claude Code JSONL files, including subagent transcripts.
- `ingest_codex.py` reads Codex rollouts and supports archived `.jsonl.zst` files.
- `ingest_gemini.py` reads Antigravity transcript JSONL and uses `conversation_summaries.db` for conversation metadata when available. It supports the IDE, CLI and the T3 Antigravity provider.
- Each of these three also reads, every 10 seconds, whether a session was archived in its own app: Claude Desktop's session metadata (`claude-code-sessions` and `local-agent-mode-sessions`), Codex's `archived_sessions/` and `state_*.sqlite` (`threads.archived`), and Antigravity's `annotations/<id>.pbtxt` or `conversation_summaries.db`. An archived session leaves the fleet until it is unarchived or shows newer activity; its subagents follow it.
- `ingest_t3.py` reads selected T3 projections from `statev2.sqlite` for projects, threads, runtime state and relationships. Native session IDs connect transcript sessions to T3 threads. T3 is optional: without it, the fleet groups sessions by project and `local_registry.py` marks Claude sessions as local from per-machine markers.
- `ingest_orca.py` and `ingest_herdr.py` read Orca's metadata databases and Herdr's `session.json`, and `orchestrators.py` links sessions to their worktree or pane with `observed` or `inferred` evidence. Both are optional and read from disk only.
- `quota.py` reads quota from T3's provider caches and Codex rollouts. After consent, `quota_commands.py` refreshes stale readings with the official zero-token usage commands in background workers.

For plain JSONL, `tail.py` resumes at the byte offset in `ingest_state`, retaining an incomplete final line for the next read. Archived Codex rollouts use file size and modification time to skip unchanged compressed files. Hot transcripts are checked each collector cycle (default 2 seconds). New files, changing files and known transcripts of running T3 threads are kept hot. A cold sweep checks every discovered file every 30 seconds by default. T3 has its own refresh interval, with slower polling in snapshot mode. The store records events and usage, refreshes materialized session statistics and distinguishes observed events from inferred ones.

## External SQLite reads

`sqlite_reader.py` handles every external database: T3, Antigravity, Codex's `state_*.sqlite` and Orca. In direct mode it opens the source with `mode=ro`. For WAL databases it checks for existing WAL and SHM sidecars and falls back to a snapshot if they are missing or change identity during opening. Direct reads participate in SQLite's SHM locking. The [privacy and security guide](privacy-and-security.md#source-access) describes the source sidecar caveat.

In snapshot mode the reader copies the database and any WAL to temporary files under `<data dir>/snapshots`, checks that the source signatures stayed stable, checkpoints the copied WAL and validates the copy before replacing the previous snapshot. A failed refresh can serve the last valid snapshot. The default `auto` mode selects snapshots for UNC paths, Windows drive mounts in WSL, detected containers, mapped T3 paths and directories that are read-only to the process.

## API and live updates

FastAPI serves REST views for the fleet, topology, history, session detail, metrics and settings. The `/ws` hub forwards live event messages and notifications that session data changed. It sends heartbeats and drops slow or disconnected clients. The browser combines live updates with periodic REST polling.

- `ResourceCache` memoizes per-session resource summaries by session, latest event, time window, working directory and configuration generation.
- `stats_rollup` caches aggregates for older history and combines them with queries over recent rows.
- `compaction_forecast` caches inferred thresholds from recent automatic compactions. A forecast depends on the available comparable samples.

See the [audit schema and API](audit-schema.md) for the read model and endpoint reference.

## Frontend and packaging

The React and TypeScript frontend uses Vite. Fleet groups live threads by project. Map uses React Flow for the fleet graph and a focused thread or session with its descendants, with a matrix view for comparing resource use. History lists sessions, Metrics shows usage and cost estimates, Agent Detail shows activity and context, and Settings manages discovery and classification preferences. The UI has English and Spanish translations and six colour palettes.

`scripts/bundle_frontend.py` copies the Vite build from `frontend/dist` into `vibeobservatory/web` before wheel packaging. `webui.py` selects the explicit `OBSERVATORY_FRONTEND_DIR` override when set, otherwise a source checkout's built frontend when present, then the assets bundled in the installed package. The API can run without a frontend build. See the [README](../README.md#development) for build commands.
