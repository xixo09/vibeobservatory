/** Context compaction notices: "Compacting context · 35 s" while it runs, "Compacted 3 min ago" for a while after. */
import { duration, fmtTokens } from './api'
import { ago, t } from './i18n'
import type { AgentThread, Compaction, CompactionForecast, ObsEvent, SessionSummary } from './types'

/** Soft, informative tone: not the amber of approvals, not the red of errors. */
export const COMPACT_COLOR = 'var(--data-compact)'
/** How long a finished compaction stays on the thread card. */
export const COMPACTED_WINDOW_MS = 15 * 60_000
/** Browser notifications only for compactions that ended this recently (older ones were missed, not news). */
const NOTIFY_FRESH_MS = 5 * 60_000
const SEEN_KEY = 'vibeobservatory.compactions.notified'

export function compactingLabel(c: Compaction | null | undefined, now: number, short = false): string | null {
  if (c?.state !== 'running') return null
  return t(short ? 'compact.runningShort' : 'compact.running', { t: duration(c.started_at, now) || '0 s' })
}

/** "Compacted 3 min ago" while within COMPACTED_WINDOW_MS. */
export function compactedLabel(c: Compaction | null | undefined, now: number): string | null {
  if (c?.state !== 'done' || !c.completed_at) return null
  if (now - Date.parse(c.completed_at) > COMPACTED_WINDOW_MS) return null
  return t('compact.done', { ago: ago(c.completed_at, now) })
}

/** "Compacts soon · ~40k left", only when close to the level where this agent usually compacts. */
export function forecastLabel(f: CompactionForecast | null | undefined): { text: string; title: string } | null {
  if (f?.state !== 'near' && f?.state !== 'imminent') return null
  return { text: t(`compact.${f.state}`, { n: fmtTokens(f.remaining) }), title: t('compact.forecastTitle', { level: fmtTokens(f.level), samples: f.samples }) }
}

/** "Context compacted: 368k → 17k", or without figures when the source has none. */
export function compactedText(before: unknown, after: unknown): string {
  const b = typeof before === 'number' ? before : null
  const a = typeof after === 'number' ? after : null
  return b != null && a != null ? t('compact.feed', { before: fmtTokens(b), after: fmtTokens(a) }) : t('compact.feedPlain')
}

/** Feed lines for finished compactions the event list does not already show (T3 only, or scrolled out of `recent`). */
export function compactionEvents(sessions: { key: string; c: Compaction | null | undefined }[], events: ObsEvent[]): ObsEvent[] {
  const out: ObsEvent[] = []
  for (const { key, c } of sessions) {
    if (c?.state !== 'done' || !c.completed_at) continue
    const at = Date.parse(c.completed_at)
    const shown = events.some((e) => e.kind === 'compaction' && e.session_key === key && Math.abs(Date.parse(e.ts) - at) <= 180_000)
    if (shown) continue
    out.push({
      id: -hash(c.id), session_key: key, ts: c.completed_at, kind: 'compaction', category: 'instructions', tool: 'compact',
      target: null, evidence: c.evidence, source: c.sources.join('+'), detail: { pre_tokens: c.before, post_tokens: c.after },
    })
  }
  return out
}

function hash(s: string): number {
  let h = 0
  for (let i = 0; i < s.length; i++) h = (Math.imul(31, h) + s.charCodeAt(i)) | 0
  return Math.abs(h) || 1
}

function readSeen(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(SEEN_KEY) ?? '[]')
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : []
  } catch { return [] }
}

/**
 * Finished compactions to announce once: fresh, not announced before (ids kept in localStorage, so a reload or a
 * server restart does not repeat them). Returns them and marks them as announced.
 */
export function takeNewCompactions(agents: AgentThread[], outside: SessionSummary[], now: number): { title: string; text: string; id: string }[] {
  const seen = readSeen()
  const fresh: { title: string; text: string; id: string }[] = []
  const all = [
    ...agents.map((a) => ({ title: a.title, c: a.compaction })),
    ...outside.map((s) => ({ title: s.display_title || s.project, c: s.compaction })),
  ]
  for (const { title, c } of all) {
    if (c?.state !== 'done' || !c.completed_at || seen.includes(c.id)) continue
    if (now - Date.parse(c.completed_at) > NOTIFY_FRESH_MS) continue
    fresh.push({ id: c.id, title, text: compactedText(c.before, c.after) })
  }
  if (fresh.length) {
    try { localStorage.setItem(SEEN_KEY, JSON.stringify([...seen, ...fresh.map((f) => f.id)].slice(-200))) } catch { /* storage blocked */ }
  }
  return fresh
}
