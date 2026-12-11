export type Category =
  | 'internet' | 'vault' | 'project' | 'instructions' | 'state' | 'mcp' | 'agent'
  | 'shell' | 'folder' | 'config' | 'user' | 'secrets' | 'other'

export interface ObsEvent {
  id: number
  session_key: string
  ts: string
  kind: string
  category: Category
  tool: string | null
  target: string | null
  evidence: 'observed' | 'inferred'
  source?: string
  result_chars?: number | null
  is_error?: number | null
  est_tokens?: number | null
  /** Shell commands: family, deciding program and intent, as the server classifies them. */
  cmd?: { family: string; prog: string; intent: string }
  detail?: Record<string, unknown> | null
}

export type ResGroup = 'instructions' | 'memory' | 'hook' | 'skill' | 'mcp' | 'agent' | 'internet' | 'shell' | 'project' | 'folder' | 'vault'

/** One aggregated thing an agent touched (see vibeobservatory/resources.py). */
export interface Touch {
  g: ResGroup
  r: string
  i: string
  op: string
  ev: ObsEvent['evidence']
  n: number
  err: number
  last: string
  ch?: number
  base?: string
  /** Shell: program or script that decided the command family. */
  p?: string
  /** Read, search or write inferred from a shell command. */
  c?: 1
  /** Shell: file command whose paths are already drawn in their folders. */
  abs?: 1
  /** Shell: what the command is for (tests, build, verify…). */
  it?: string
  /** First use in the window. */
  first?: string
  /** Characters the tool returned (estimated context cost: sz / 4 tokens). Only on primary touches. */
  sz?: number
  /** Failed test, build or check runs: when it last failed and when it last succeeded. */
  le?: string
  lo?: string
}

export interface ActivityBucket { t: string; read: number; write: number; run: number; err: number }
export interface ActivityResponse { start: string; end: string; step: number; buckets: ActivityBucket[] }

/** Context compaction of a thread or session: running (T3 only) or done recently (T3 and/or transcript). */
export interface Compaction {
  id: string
  state: 'running' | 'done'
  started_at: string | null
  completed_at: string | null
  before: number | null
  after: number | null
  sources: ('t3' | 'jsonl')[]
  evidence: 'observed' | 'inferred'
}

export interface SessionSummary {
  /** Fleet poll, sessions outside T3: their latest recent compaction. */
  compaction?: Compaction | null
  resources?: Touch[]
  session_key: string
  provider: string
  profile: string
  agent_kind: 'main' | 'subagent'
  agent_type: string | null
  parent_session_key: string | null
  link_kind: 'subagent' | 'delegated' | null
  agent_label: string
  origin?: 'local' | 'remote' | 'unknown'
  project: string
  project_id?: string
  project_evidence?: 'inferred'
  workspace?: { orchestrator: string; workspace: string | null; worktree: string | null; label: string | null; evidence: 'observed' | 'inferred' }
  display_title: string
  cwd: string | null
  scope: string | null
  model: string | null
  entrypoint: string | null
  orchestrators?: OrchestratorLink[]
  started_at: string | null
  last_at: string | null
  responses: number
  initial_context: number | null
  current_context: number | null
  peak_context: number | null
  max_context_tokens?: number | null
  output_tokens: number | null
  input_total: number | null
  compactions: number
  event_count: number
  t3_thread_id: string | null
  recent?: ObsEvent[]
  cats?: Record<string, { n: number; last: string }>
  /** Workflow-audit counts in the window (0 = not touched). */
  audit?: Audit
  parent_tool_use_id?: string | null
}

export interface Audit {
  instructions: number
  state: number
  vault: number
  internet: number
  secrets: number
  writes: number
  errors: number
  /** Intent (tests, build, verify) whose latest run failed with no later successful run; '' otherwise. */
  failed_check?: string
}

export type ChildStatus = 'running' | 'done' | 'error'

/** A subagent of a thread (Claude JSONL, Codex, Antigravity, with or without its own T3 thread). */
export interface ChildAgent extends SessionSummary {
  /** Its own open T3 thread (thread:subagent:*), when T3 shows it as one. */
  thread_id: string | null
  launched_at: string | null
  status: ChildStatus
  /** observed: the parent's tool_result or the T3 thread status; inferred: transcript recency. */
  status_evidence: 'observed' | 'inferred'
  finished_at: string | null
  finished_evidence: 'observed' | 'inferred' | null
}

export interface UsageRow {
  ts: string
  model: string | null
  input_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  output_tokens: number
  reasoning_tokens: number
  context_tokens: number
}

export interface SessionDetail {
  session: SessionSummary
  events: ObsEvent[]
  usage: UsageRow[]
  children: ChildAgent[]
  breakdown: Record<string, { events: number; result_chars: number; est_tokens: number; result_est_tokens: number }>
  instructions_est_tokens: number
}

export interface CollectorStatus {
  phase: string
  files_total: number
  files_done: number
  files_hot?: number
  events: number
  errors: number
  /** Seconds since the collector last finished a cycle (null until the first one). */
  cycle_age?: number | null
  last_error?: string
}

export type AgentStatus = 'working' | 'approval' | 'waiting' | 'error' | 'idle'

export interface AgentThread {
  project_id?: string | null
  relation?: 'subagent' | 'launched' | null
  parent_title?: string | null
  waiting_on?: number
  thread_id: string
  title: string
  project: string
  provider_instance: string | null
  parent_thread: string | null
  status: AgentStatus
  status_since: string | null
  pending_kind: string | null
  snoozed: boolean
  updated_at: string | null
  created_at: string | null
  max_context_tokens?: number | null
  session: SessionSummary | null
  /** Subagents of this thread's session: current turn plus the window, finished ones included. */
  children: ChildAgent[]
  /** Provider-native subagent that T3 shows as its own thread (thread:subagent:*). */
  is_subagent?: boolean
  /** Latest context compaction: running now or finished recently. */
  compaction?: Compaction | null
  compaction_forecast?: CompactionForecast | null
}

/** How close the agent is to the context level where it usually compacts (inferred from its own history). */
export interface CompactionForecast {
  level: number
  current: number
  remaining: number
  ratio: number
  state: 'far' | 'near' | 'imminent' | 'past'
  samples: number
}

export interface AgentsResponse {
  empty_state?: { reason: 'no_active_sessions'; sources: { id: string; label: string; detected: boolean; enabled: boolean }[] } | null
  projects?: ProjectSummary[]
  now: string
  minutes: number
  today: { output_tokens: number; input_tokens: number; responses: number }
  agents: AgentThread[]
  /** Sessions with no open T3 thread; `children` is filled only when the map focuses one of them. */
  outside: (SessionSummary & { children?: ChildAgent[] })[]
}

export interface ProjectSummary {
  local_sessions?: number
  id: string
  title: string
  last_used_at: string | null
  open_threads: number
  pinned: boolean
}

export interface SettingsAgent {
  skipped?: string | null
  id: string
  driver: 'claude' | 'codex' | 'gemini'
  home: string
  label: string
  color: string | null
  source: 'config' | 't3' | 'orca' | 'standalone' | 'env' | 'detected'
  enabled: boolean
  exists: boolean
  t3_enabled: boolean | null
}

/** A folder tree with its own scope kind (client, private or a custom one), as the agents write the path. */
export interface SettingsScope {
  root: string
  kind: string
  label_mode: 'clear' | 'label'
  name: string
}

export type OrchestratorId = 't3' | 'orca' | 'herdr'
export interface OrchestratorLink {
  orchestrator: OrchestratorId
  context_id: string
  relation: 'created' | 'resumed' | 'associated'
  evidence: 'observed' | 'inferred'
  worktree?: string | null
  pane?: string | null
  workspace?: string | null
  label?: string | null
}
export interface OrchestratorSettings {
  mode: 'auto' | 'manual'
  enabled: OrchestratorId[]
  available: { id: OrchestratorId; label: string; path: string; detected: boolean; enabled: boolean }[]
}

export interface SettingsView {
  quota_commands_consent: 'accepted' | 'declined' | null
  quota_commands: boolean
  quota_command_agy: boolean
  quota_command_claude: boolean
  quota_command_interval_minutes: number
  config_file: boolean
  agents: SettingsAgent[]
  orchestrators: OrchestratorSettings
  vault_roots: string[]
  vault_hints: string[]
  secrets_visible: boolean
  scopes: SettingsScope[]
  /** OBSERVATORY_ACCESS_TOKEN is set (show the sign-out link). */
  auth?: boolean
  fx?: SettingsFx
}

export interface SettingsUpdate {
  quota_commands_consent?: 'accepted' | 'declined'
  quota_commands?: boolean
  quota_command_agy?: boolean
  quota_command_claude?: boolean
  quota_command_interval_minutes?: number
  orchestrators?: Pick<OrchestratorSettings, 'mode' | 'enabled'>
  agents?: Pick<SettingsAgent, 'id' | 'driver' | 'home' | 'label' | 'enabled'>[]
  vault_roots?: string[]
  secrets_visible?: boolean
  scopes?: SettingsScope[]
  fx?: { usd_per_eur?: number; reset_rate?: boolean; auto_update?: boolean }
}

export interface StatsProviderRow {
  profile: string
  provider: string
  label: string
  sessions: number
  responses: number
  input_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  output_tokens: number
  reasoning_tokens: number
  cache_hit_rate: number | null
}

export interface StatsProjectRow {
  project: string
  sessions: number
  responses: number
  output_tokens: number
  input_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  input_total: number
  cache_hit_rate: number | null
}

export interface StatsDayRow {
  day: string
  profile: string
  output_tokens: number
  input_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  reasoning_tokens: number
  responses: number
}

export interface StatsResponse {
  since: string
  until?: string
  days: number
  origin: string
  totals: {
    sessions: number
    responses: number
    events: number
    input_tokens: number
    cache_read_tokens: number
    cache_write_tokens: number
    input_total: number
    output_tokens: number
    reasoning_tokens: number
    cache_hit_rate: number | null
  }
  by_provider: StatsProviderRow[]
  by_project: StatsProjectRow[]
  tokens: StatsDayRow[]
  categories: { category: string; n: number }[]
  by_model?: StatsModelRow[]
  pricing?: { available: boolean; fetched_at_ms: number | null; total?: number; unpriced_models?: number }
  /** 'days' (the last `days` local days) or 'all' (whole history from its first day). */
  period?: 'days' | 'all'
  bucket?: StatsBucketKind
  /** Every chart bucket of the range, with activity or not, oldest first. */
  buckets?: StatsBucket[]
  /** Sums per bucket (its `start`) and profile. */
  series?: StatsSeriesRow[]
  fx?: FxRate
}

export type StatsBucketKind = 'day' | 'week' | 'month'

export interface StatsBucket {
  /** Own bounds of the day, Monday-to-Sunday week or calendar month (local days, inclusive). */
  start: string
  end: string
  /** Part of it inside the range. */
  from: string
  to: string
  /** Cut by the range: the current week or month, or the first one of a range. */
  partial: boolean
}

export interface StatsSeriesRow extends Omit<StatsDayRow, 'day'> {
  bucket: string
}

/** US dollars per euro used for the cost in euros. */
export interface FxRate {
  usd_per_eur: number
  date: string | null
  source: 'builtin' | 'manual' | 'ecb'
  auto_update: boolean
  builtin: { usd_per_eur: number; date: string }
  fetched_at?: string | null
}

export interface SettingsFx extends FxRate {
  manual: number | null
  last_attempt: number | null
  last_error: string | null
}

export interface ModelCost {
  input_tokens: number | null
  cache_read_tokens: number | null
  cache_write_tokens: number | null
  output_tokens: number | null
  total: number | null
}

export interface StatsModelRow {
  model: string | null
  provider: string
  responses: number
  input_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  output_tokens: number
  reasoning_tokens: number
  /** Absent when no rate file; null when the model has no price. */
  cost?: ModelCost | null
  rate_key?: string | null
}

export type QuotaKind = 'session' | 'weekly' | 'monthly' | 'other'

export interface QuotaWindow {
  kind: QuotaKind
  /** Optional for compatibility with servers predating model groups. */
  group?: 'gemini' | 'third_party' | null
  label: string | null
  duration_mins: number | null
  /** null when unknown or when the window already reset (expired) */
  used_percent: number | null
  remaining_percent: number | null
  resets_at: string | null
  expired: boolean
}

export interface QuotaAccount {
  id: string
  label: string
  color: string | null
  driver: string
  source: string | null
  observed: boolean
  profiles: { id: string; label: string; home: string | null }[]
  homes: string[]
  warning: string | null
  checked_at: string | null
  stale: boolean
  windows: QuotaWindow[]
  reset_credits: { available: number; next_expires_at: string | null } | null
  unavailable: string | null
}

export interface QuotaResponse {
  now: string
  stale_after_seconds: number
  accounts: QuotaAccount[]
}
