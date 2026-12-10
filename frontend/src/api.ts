import { t } from './i18n'
import { foldSubagentThreads } from './threads'
import type { ActivityResponse, AgentsResponse, CollectorStatus, QuotaResponse, SessionDetail, SessionSummary, SettingsUpdate, SettingsView, StatsResponse } from './types'

/** API paths are written as '/api/...' but resolved against the page URL, so the app also works behind a
 *  reverse proxy that serves it under a sub-path (https://host/observatory/ → the server sees /api/...). */
export function apiUrl(path: string): string {
  return new URL(path.replace(/^\/+/, ''), document.baseURI).href
}

/** WebSocket URL next to the page, with ws/wss following the page protocol. */
export function wsUrl(path = 'ws'): string {
  const u = new URL(apiUrl(path))
  u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:'
  return u.href
}

/** With OBSERVATORY_ACCESS_TOKEN the server answers 401 once the session cookie is gone: go to its sign-in page. */
function checkAuth(r: Response): void {
  if (r.status === 401) window.location.assign(apiUrl('auth'))
}

/** Every request has a deadline: a hung fetch would otherwise hold one of the browser's
 *  six connections to this host forever, and once all six hang the UI stops updating. */
async function get<T>(url: string, timeoutMs = 15000): Promise<T> {
  const ctl = new AbortController()
  const t = setTimeout(() => ctl.abort(), timeoutMs)
  try {
    const r = await fetch(apiUrl(url), { signal: ctl.signal, cache: 'no-store' })
    checkAuth(r)
    if (!r.ok) throw new Error(`${r.status} ${url}`)
    return await (r.json() as Promise<T>)
  } finally {
    clearTimeout(t)
  }
}

/** Write request (Setup / Settings). The server checks Host and Origin; the browser sends Origin itself. */
async function send<T>(method: 'PUT' | 'POST', url: string, body: unknown, timeoutMs = 15000): Promise<T> {
  const ctl = new AbortController()
  const t = setTimeout(() => ctl.abort(), timeoutMs)
  try {
    const r = await fetch(apiUrl(url), { method, signal: ctl.signal, headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) })
    checkAuth(r)
    if (!r.ok) {
      let msg = `${r.status}`
      try { const j = await r.json() as { detail?: unknown }; msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail) } catch { /* plain text */ }
      throw new Error(msg)
    }
    return await (r.json() as Promise<T>)
  } finally {
    clearTimeout(t)
  }
}

/** Display title of a thread without one (the backend sends an empty string), in the current language. */
/** Also folds T3 subagent threads the server did not list as children under their parent. */
const untitled = (r: AgentsResponse): AgentsResponse =>
  foldSubagentThreads({ ...r, agents: r.agents.map((a) => (a.title ? a : { ...a, title: t('common.untitled') })) })

export const api = {
  config: () => get<{ profiles: { id: string; label: string; color?: string | null; driver: string }[]; secrets_visible: boolean; state_files?: string[]; has_vault?: boolean; config_file?: boolean; auth?: boolean }>('/api/config'),
  status: () => get<{ collector: CollectorStatus | null; counts: Record<string, number>; client_mode: string; now: string }>('/api/status'),
  /** Light fleet poll: status, children[] and audit flags, no resource lists. */
  agents: (minutes: number) => get<AgentsResponse>(`/api/agents?minutes=${minutes}`).then(untitled),
  /** Map topology with resources; `thread` focuses one thread and its descendants. */
  map: (minutes: number, opts: { range?: { since: string; until: string } | null; thread?: string | null } = {}) => {
    const q = new URLSearchParams({ minutes: String(minutes) })
    if (opts.range) { q.set('since', opts.range.since); q.set('until', opts.range.until) }
    if (opts.thread) q.set('thread', opts.thread)
    return get<AgentsResponse>(`/api/map?${q}`).then(untitled)
  },
  settings: () => get<SettingsView>('/api/settings'),
  saveSettings: (body: SettingsUpdate) => send<SettingsView>('PUT', '/api/settings', body),
  activity: (minutes: number, keys: string[]) =>
    get<ActivityResponse>(`/api/activity?minutes=${minutes}${keys.map((k) => `&k=${encodeURIComponent(k)}`).join('')}`),
  sessions: (params: Record<string, string>) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== ''))
    return get<{ sessions: SessionSummary[] }>(`/api/sessions?${q}`)
  },
  session: (key: string) => get<SessionDetail>(`/api/sessions/${encodeURIComponent(key)}`),
  quota: () => get<QuotaResponse>('/api/quota'),
  /** A number of days (1..90) or 'all' for the whole history. */
  stats: (period: number | 'all', origin = '') => {
    const q = new URLSearchParams(period === 'all' ? { period: 'all' } : { days: String(period) })
    if (origin) q.set('origin', origin)
    return get<StatsResponse>(`/api/stats?${q}`)
  },
}

export function fmtTokens(n: number | null | undefined): string {
  if (n == null) return '—'
  if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(2).replace(/\.?0+$/, '')}G`
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 1000) return `${Math.round(n / 1000)}k`
  return String(Math.round(n))
}

export function niceMax(raw: number, ticks = 4): number {
  if (!Number.isFinite(raw) || raw <= 0) return ticks
  const step = raw / ticks
  const pow = 10 ** Math.floor(Math.log10(step))
  const norm = step / pow
  const niceStep = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10) * pow
  return niceStep * ticks
}

export function duration(ts: string | null | undefined, now = Date.now()): string {
  if (!ts) return ''
  const s = Math.max(0, Math.round((now - Date.parse(ts)) / 1000))
  if (s < 60) return `${s} s`
  if (s < 3600) return `${Math.floor(s / 60)} min`
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`
}

export function shortModel(m: string | null | undefined): string {
  if (!m) return '—'
  return m
    .replace(/^claude-/, '')
    .replace(/-\d{8}$/, '')
    .replace(/-(high|medium|low|default)$/, '')
}

/** Compact display for noisy internal Antigravity / T3 userdata paths while preserving the tail. */
export function shortTarget(target: string | null | undefined): string {
  if (!target) return ''
  return target
    .replace(/([A-Za-z]:)?[\\/][^\\/\s]+[\\/][^\\/\s]+[\\/]\.t3[\\/]userdata[\\/]providers[\\/]antigravity[\\/][0-9a-f]{16,}[\\/]antigravity-acp[\\/]/gi, '…/antigravity-acp/')
    .replace(/([A-Za-z]:)?[\\/][^\\/\s]+[\\/][^\\/\s]+[\\/]\.t3[\\/]userdata[\\/]/gi, '~/.t3/')
    .replace(/brain[\\/][0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}[\\/]/gi, 'brain/…/')
}

export function contextPct(used: number | null | undefined, max: number | null | undefined): number | null {
  if (used == null || !max || max <= 0) return null
  return Math.round((used / max) * 100)
}

export function contextColor(pct: number | null): string | undefined {
  if (pct == null) return undefined
  if (pct >= 90) return 'var(--data-error)'
  if (pct >= 75) return 'var(--data-warning)'
  return undefined
}

export function fmtPct(rate: number | null | undefined): string {
  if (rate == null) return '—'
  return `${Math.round(rate * 100)}%`
}
