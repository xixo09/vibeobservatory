# vibeobservatory · Database and API reference

Database and API reference for `0.2.x`. See [Architecture](architecture.md) for collection and [Privacy and security](privacy-and-security.md) for data handling.

- **Database:** `<data dir>/observatory.sqlite`, in WAL mode. Open it read-only when auditing: `file:...?mode=ro`.
- **Writer:** only the collector (`vibeobservatory serve` or `vibeobservatory import`).
- **Sources**, all read-only: Claude Code JSONL transcripts (including subagents), Codex rollouts (including archived `.zst`), Antigravity / Gemini transcripts, T3's SQLite database for threads, projects and delegations (optional), Orca and Herdr metadata (optional), and each app's own archive metadata.
- **Cost:** no hooks, OpenTelemetry or MCP tools. Monitoring uses no tokens.

## Tables

| Table | One row per | Key columns |
|---|---|---|
| `sessions` | Conversation or subagent | `session_key` (`claude:<sessionId>`, `claude:<sessionId>/<agentId>`, `codex:<threadId>`, `gemini:<conversationId>`), `provider`, `profile` (stable id), `agent_kind` (`main` / `subagent`), `parent_session_key`, `parent_tool_use_id`, `agent_type`, `cwd`, `project_label`, `scope`, `client_label`, `account_label` (opaque hash), `model`, `title`, `entrypoint`, `started_at`, `last_at`, `archived`, `archived_at`, `archived_evidence` (where the app recorded it) |
| `events` | Agent action | `ts`, `kind`, `category`, `tool`, `target` (path, URL, query or command, with secrets redacted), `evidence` (`observed` / `inferred`), `source`, `tool_use_id`, `result_at`, `result_chars` (output size), `is_error`, `est_tokens` (estimate: characters / 4), `detail` (JSON; `detail.also` holds cross-cutting tags such as `secrets`; `detail.sources` the domains a web search returned) |
| `usage` | Model response | `input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `reasoning_tokens`, `context_tokens` (prompt size of that request) |
| `session_stats` | Session | Materialized totals: responses, initial / current / peak context, output, input, compactions, events |
| `ingest_state` | Source transcript file | File path, offset, size, modification time and line number |
| `t3_threads`, `t3_native`, `t3_links`, `t3_subagents` | T3 thread, native session, link, native subagent | Thread title, project and status; native session id to thread; `delegated` / `app_subagent` links; subagent status |
| `t3_projects` | Non-archived, non-deleted T3 project | `project_id`, `title`, `pinned`; refreshed from T3 without publishing workspace paths |
| `orchestrator_contexts` | Orca worktree or Herdr pane | `orchestrator`, `context_id`, `workspace`, `worktree`, `cwd`, `pane`, `agent`, `state`, `state_at`, `label`, `active` |
| `session_orchestrator_links` | Session linked to a context | `orchestrator`, `provider`, `native_id`, `context_id`, `relation` (`created` / `resumed` / `associated`), `evidence` (`observed` / `inferred`), `source`, `local` |
| `local_sessions` | Claude session seen running on this machine | `native_id`, `profile`, `host`, `entrypoint`, `source` (marker that proved it), `evidence`, `first_seen`, `last_seen` |
| `v_session_tokens` (view) | Session | `initial_context_tokens` (first request), `current_context_tokens`, `peak_context_tokens` and token totals |

### `events.kind`

- **Messages:** `prompt` (size only, never the text).
- **Files:** `file_read`, `file_write`, `file_search`.
- **Commands and tools:** `shell`, `tool`, `mcp`, `hook`.
- **Web:** `web_search`, `web_fetch`.
- **Agents:** `subagent`, `delegation`, `agent_message`.
- **Context:** `skill`, `instructions` (with `detail.load_reason`), `hook_context`, `compaction` (with `detail.pre_tokens` and `post_tokens`), `compaction_summary`.

### `events.category`

| Value | Meaning |
|---|---|
| `internet` | Searches and URLs |
| `vault` | Configured vault folders and associated tools |
| `project` | The session's working folder |
| `instructions` | `CLAUDE.md`, `AGENTS.md`, skills and hook context |
| `state` | Configured state files (`state_files`) |
| `mcp` | MCP server calls |
| `agent` | Other agents |
| `shell` | Commands |
| `folder` | Other folders |
| `config` | Agent configuration folders (`.claude`, `.codex`, `.t3`, `config_roots`) |
| `user` | User messages |
| `other` | Remaining tools |

The map computes its own resource groups from these events (for example `memory`, which is not a stored category).

## Fleet relations and projects

`GET /api/agents` and `/api/map` include `projects[]` with `id`, `title`, `last_used_at`,
`open_threads` and `pinned`. Activity is the latest thread `updated_at` (including closed threads),
not the project's edit timestamp. Projects without threads have a null activity timestamp.
Project ids, rather than titles, distinguish projects with the same title.

Each agent exposes `project_id`, `parent_thread`, `parent_title`, `relation`, `waiting_on` and
`status_since`. Parent titles are resolved from stored threads, including closed and archived parents.
`relation=subagent` is observed from T3's `lineage.relationshipToParent=subagent` and
`lineage.parentThreadId`, with the app-owned/native subagent projection as a fallback.
`delegatedFrom.threadId` alone denotes a separately launched thread (`relation=launched`);
it must not be interpreted as a delegation merely because of its field name. Unknown relations are null.

Status precedence is `approval > working > waiting > error > idle`. Waiting is derived from
direct active subagents, including descendants waiting in turn, with cycle-safe propagation.
`waiting_on` deduplicates transcript children already represented by T3 threads; launched threads
never make their launcher wait. For waiting, `status_since` is the oldest active child's start.
A cycle without independently observed activity does not create waiting. Native `idle` means finished.
The ingestion tolerates absent optional project columns and absent lineage JSON fields.

## Compaction notice and forecast

Each item of `agents[]` and `outside[]` carries `compaction` (an observed notice of a compaction running or
finished in the last hour) and `compaction_forecast`, an estimate of how close the session is to the context size at
which its agent usually compacts by itself. A thread only shows a running compaction while its own turn runs
(`status = working`), not while it waits on a subagent.

`compaction_forecast` is `null` or:

| Field | Meaning |
|---|---|
| `level` | Usual context size, in tokens, at the last response before an automatic compaction |
| `current` | Context of the session's last response (`session_stats.current_context`) |
| `remaining` | `level - current`, never below 0 |
| `ratio` | `current / level`, three decimals |
| `state` | `far` (< 0.85), `near` (0.85–0.95), `imminent` (0.95–1.05) or `past` (> 1.05: beyond the usual level without compacting, for example inside one long turn, since agents compact between turns, or with another setting) |
| `samples` | Compactions behind the level |
| `basis` | Group the level comes from: `profile` (provider + profile + model + window), `model` (provider + model + window) or `any_window` (session with an unknown window, when the model shows a single known one) |
| `evidence` | Always `inferred` |

How the level is learnt (`compaction_forecast.py`, cached for ten minutes):

- Only `compaction` events with `detail.trigger = 'auto'` from the last 60 days. Manual ones are ignored, and so are
  T3 compaction items, which have no trigger and repeat what the transcript records.
- A sample is the context of the last response before the compaction, or `pre_tokens` when there is none close to it.
  The same compaction seen twice (a transcript copied into a resumed session, or two lines within three minutes with
  the same session or `pre_tokens`) counts once.
- Per group, the newest eight samples; the median of the newest three is the anchor and only samples within 8 % of it
  count. The level is their median, and it needs at least three. Otherwise the next broader group is tried, and with
  no group the field is `null`. A new threshold therefore wins after three agreeing compactions, and a lone outlier is
  ignored.
- The field is `null` right after a compaction, until the next response gives a new context size.

## Data handling

- Besides the database, the data directory holds `profile_ids.json` (stable profile id per home) and `quota_commands.json` (last normalized command reading, attempt time and warnings per account; no command output or credentials).

- The audit schema records sizes or token counts where available for message bodies, reasoning and tool output.
- Pattern-based redaction applies to recognized secrets in commands, URLs, queries and titles. Keep the database private.
- Client identifiers may be preserved or replaced by opaque labels according to the scope's `label_mode`. See [Configuration](configuration.md#user-settings) for the scope fields.

## Useful queries

```sql
-- Tokens each conversation loads at start, and its peak
SELECT session_key, project_label, model, initial_context_tokens, peak_context_tokens, output_tokens
FROM v_session_tokens WHERE agent_kind = 'main' ORDER BY started_at DESC LIMIT 50;

-- Instructions loaded by a session, with estimated tokens
SELECT target, json_extract(detail, '$.load_reason') AS reason, est_tokens
FROM events WHERE kind = 'instructions' AND session_key = :key;

-- What an agent consulted, by category
SELECT category, COUNT(*), SUM(result_chars) / 4 AS est_result_tokens
FROM events WHERE session_key = :key GROUP BY category ORDER BY 2 DESC;

-- Compactions and tokens recovered
SELECT session_key, ts, json_extract(detail, '$.trigger') AS trigger,
       json_extract(detail, '$.pre_tokens') AS pre, json_extract(detail, '$.post_tokens') AS post
FROM events WHERE kind = 'compaction' ORDER BY ts DESC;

-- Agent tree: subagents and T3 delegations
SELECT session_key, parent_session_key, agent_type FROM sessions WHERE parent_session_key IS NOT NULL;
SELECT kind, parent_thread, child_thread FROM t3_links;
```

## API (`http://127.0.0.1:8765`)

| Endpoint | Returns |
|---|---|
| `GET /api/agents` | Threads with status, `children[]` and audit flags (polled by the UI) |
| `GET /api/map?minutes=&since=&until=&thread=` | Topology with the resources each agent touched; `thread` focuses a T3 thread id or a session (`s:<session_key>`) |
| `GET /api/activity?minutes=&k=&buckets=` | Bucketed activity of the given sessions |
| `GET /api/live?minutes=` | Recently active sessions with their last actions |
| `GET /api/sessions?q=&provider=&scope=&kind=&day=&origin=&limit=&offset=` | Session history |
| `GET /api/sessions/{session_key}` | Session detail: events, usage per request, children, categories |
| `GET /api/stats?days=&origin=` | Tokens per day and profile, events per category, and tokens per model (`by_model`) with an estimated cost at API list prices when T3's `usage-model-rates.json` is there (`pricing`; an unpriced model has `cost: null`) |
| `GET /api/quota` | Subscription quota per enabled account: windows (`session` / `weekly` / `monthly` / `other`, by duration), reset time, reset credits and read time (`stale` when old). From T3's `caches/<instance>.json` and Codex rollouts, plus consented `claude`/`agy` usage commands for stale readings (the only part that starts a process and lets the CLI contact its provider) |
| `GET /api/config`, `GET` / `PUT /api/settings` | Display configuration; user settings (writes need a valid `Host` and `Origin`, and the session when a token is set) |
| `GET /api/status`, `GET /healthz` | Collector, cache and T3 backend status, plus a separate unauthenticated health check |
| `GET /auth`, `POST /auth` | Browser sign-in page and logout via GET, and token form submission via POST |
| `WS /ws` | New events and session changes in real time |
