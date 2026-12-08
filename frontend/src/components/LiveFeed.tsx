import { useMemo, useState } from 'react'
import { cleanTarget, groupBursts, hasSecrets, isError } from '../activity'
import { COMPACT_COLOR, compactionEvents } from '../compaction'
import { OPS } from '../categories'
import { childTitle } from '../graph'
import { ago, t } from '../i18n'
import { Icon } from '../icons'
import { go } from '../route'
import type { AgentsResponse, ObsEvent } from '../types'
import type { UiConfig } from './FleetView'
import { SubagentMark } from './SubagentMark'

export type FeedFilter = 'all' | 'writes' | 'errors' | 'secrets'

function feedFilters(ui: UiConfig): { id: FeedFilter; label: string }[] {
  return [
    { id: 'all', label: t('fleet.filterAll') }, { id: 'writes', label: t('fleet.filterWrites') }, { id: 'errors', label: t('fleet.filterErrors') },
    ...(ui.secretsVisible ? [{ id: 'secrets' as const, label: t('category.secrets') }] : []),
  ]
}

export function FeedFilterChips({ ui, filter, onFilter }: { ui: UiConfig; filter: FeedFilter; onFilter: (f: FeedFilter) => void }) {
  return (
    <div className="chips" role="group" aria-label={t('fleet.filterLabel')}>
      {feedFilters(ui).map((f) => <button key={f.id} type="button" className={filter === f.id ? 'on' : ''} aria-pressed={filter === f.id} onClick={() => onFilter(f.id)}>{f.label}</button>)}
    </div>
  )
}

/**
 * Live activity: the WebSocket feed plus the latest known events of every tracked session (never empty on load),
 * grouped in bursts. Clicking a row opens its thread; `onNavigate` lets a popover close itself first.
 */
export function LiveFeed({ data, feed, now, filter, onNavigate }: {
  data: AgentsResponse; feed: ObsEvent[]; now: number; filter: FeedFilter; onNavigate?: () => void
}) {
  const [openBurst, setOpenBurst] = useState<string | null>(null)
  const owner = new Map<string, { label: string; parent?: string | null; parentKey?: string | null; to: () => void }>()
  for (const a of data.agents) {
    if (a.session) owner.set(a.session.session_key, { label: a.title, parent: a.relation === 'subagent' ? a.parent_title || a.parent_thread : null, to: () => go({ view: 'agent', threadId: a.thread_id }) })
    for (const c of a.children) {
      owner.set(c.session_key, { label: childTitle(c), parent: a.title,
        to: () => (c.thread_id ? go({ view: 'agent', threadId: c.thread_id }) : go({ view: 'session', key: c.session_key })) })
    }
  }
  for (const s of data.outside) owner.set(s.session_key, { label: s.display_title || s.project, parentKey: s.agent_kind === 'subagent' || s.link_kind === 'subagent' ? s.parent_session_key : null, to: () => go({ view: 'session', key: s.session_key }) })

  const events = useMemo(() => {
    const seen = new Set<string>()
    const all: ObsEvent[] = []
    const sessions = [...data.agents.flatMap((a) => [a.session, ...a.children]), ...data.outside]
    const known = [...feed, ...sessions.flatMap((s) => s?.recent ?? [])]
    const notices = compactionEvents([
      ...data.agents.filter((a) => a.session).map((a) => ({ key: a.session!.session_key, c: a.compaction })),
      ...data.outside.map((s) => ({ key: s.session_key, c: s.compaction })),
    ], known)
    for (const e of [...known, ...notices]) {
      const k = `${e.session_key}:${e.id}`
      if (seen.has(k) || e.kind === 'instructions') continue
      seen.add(k)
      all.push(e)
    }
    const keep = (e: ObsEvent) => filter === 'all' || (filter === 'writes' && e.kind === 'file_write')
      || (filter === 'errors' && isError(e)) || (filter === 'secrets' && hasSecrets(e))
    return all.filter(keep).sort((a, b) => Date.parse(b.ts) - Date.parse(a.ts)).slice(0, 80)
  }, [data, feed, filter])
  const rows = groupBursts(events).slice(0, 40)

  return (
    <>
      <div className="feed2">
        {rows.length === 0 && <p className="muted small pad">{filter === 'all' ? t('fleet.waiting') : t('fleet.nothing')}</p>}
        {rows.map((r) => {
          const e = r.events[0]
          const o = owner.get(e.session_key)
          const err = r.events.some(isError)
          const cmp = e.kind === 'compaction'
          const color = err ? OPS.error.color : cmp ? COMPACT_COLOR : r.op ? OPS[r.op].color : 'var(--muted)'
          const expanded = r.burst && openBurst === r.key
          return (
            <div key={r.key} className={`frow ${r.burst ? 'burst' : ''} ${cmp ? 'cmp' : ''}`}>
              <button type="button" className="frow-main" aria-expanded={r.burst ? expanded : undefined}
                onClick={() => { if (r.burst) setOpenBurst(expanded ? null : r.key); else if (o) { onNavigate?.(); o.to() } }}
                title={r.burst ? t('fleet.burstTitle') : e.target ?? undefined}>
                <span className="fop" style={{ background: color }} />
                <span className="fwho">{(o?.parent || o?.parentKey) && <SubagentMark parent={o.parent} parentKey={o.parentKey} />}{o?.label ?? e.session_key.slice(0, 14)}</span>
                <span className="fwhat">{r.label}{hasSecrets(e) && <Icon name="key" size={11} className="fkey" />}</span>
                {r.burst && <Icon name={expanded ? 'chevronDown' : 'chevronRight'} size={12} />}
                <span className="ftime">{ago(e.ts, now)}</span>
              </button>
              {expanded && (
                <ul className="fburst">
                  {r.events.map((x) => <li key={x.id} title={x.target ?? undefined}>{cleanTarget(x)}<span>{ago(x.ts, now)}</span></li>)}
                </ul>
              )}
            </div>
          )
        })}
      </div>
      <span className="feed-legend">
        {(['read', 'run', 'write', 'error'] as const).map((k) => <span key={k}><i style={{ background: OPS[k].color }} />{OPS[k].label}</span>)}
      </span>
    </>
  )
}
