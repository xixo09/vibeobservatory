import { useMemo, useState } from 'react'
import { kindLabel } from '../categories'
import { Icon } from '../icons'
import { ago, reasonLabel, t, tn } from '../i18n'
import type { ObsEvent } from '../types'
import { Panel } from './FleetView'

// Agents are in their own tab of the page (Agents); not repeated here.
const TABS = ['folders', 'instructions', 'state', 'vault'] as const
type SourceTab = typeof TABS[number]

function sourceTarget(e: ObsEvent, tab: SourceTab): string | null {
  if (!e.target) return null
  const file = ['file_read', 'file_write'].includes(e.kind)
  if (tab === 'vault') return e.category === 'vault' || (Array.isArray(e.detail?.also) && e.detail.also.includes('vault')) ? e.target : null
  if (tab === 'instructions') return e.kind === 'instructions' || (file && e.category === 'instructions') ? e.target : null
  if (tab === 'state') return file && e.category === 'state' ? e.target : null
  if (file || e.kind === 'instructions') {
    if (e.target === 'base_instructions') return null
    const path = e.target.replaceAll('/', '\\')
    const parent = path.slice(0, path.lastIndexOf('\\') + 1)
    return parent.replace(/(?<![:\\])\\$/, '') || '.'
  }
  if (e.kind === 'file_search' && e.target.includes(' @ ')) {
    const path = e.target.slice(e.target.lastIndexOf(' @ ') + 3).replaceAll('/', '\\')
    return path.replace(/(?<![:\\])\\$/, '') || '.'
  }
  return null
}

export function SourceInventory({ events, now, onTrace, initialTab = 'folders' }: {
  initialTab?: SourceTab; events: ObsEvent[]; now: number; onTrace?: (label: string, match: (e: ObsEvent) => boolean) => void
}) {
  const [tab, setTab] = useState<SourceTab>(initialTab)
  const [query, setQuery] = useState('')
  const groups = useMemo(() => {
    const byTab = new Map<SourceTab, Map<string, ObsEvent[]>>()
    for (const id of TABS) {
      const byTarget = new Map<string, ObsEvent[]>()
      byTab.set(id, byTarget)
      for (const e of [...events].reverse()) {
        const target = sourceTarget(e, id)
        if (!target) continue
        const list = byTarget.get(target) ?? []
        list.push(e)
        byTarget.set(target, list)
      }
    }
    return byTab
  }, [events])
  const matches = [...(groups.get(tab) ?? [])].filter(([target, list]) => {
    const needle = query.trim().toLowerCase()
    return target.toLowerCase().includes(needle) || list.some((e) => e.target?.toLowerCase().includes(needle))
  })

  return (
    <Panel title={t('sources.title')}>
      <div className="source-toolbar">
        <div className="chips" aria-label={t('sources.type')}>
          {TABS.map((id) => (
            <button key={id} className={id === tab ? 'on' : ''} aria-pressed={id === tab}
              onClick={() => { setTab(id); setQuery('') }}>{t(`sources.${id}`)} {groups.get(id)?.size ?? 0}</button>
          ))}
        </div>
        <input aria-label={t('sources.search')} placeholder={t('sources.filter')} value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>
      {tab === 'folders' && <p className="muted small">{t('sources.foldersHelp')}</p>}
      {matches.length === 0 && <p className="muted small pad">{t('sources.empty')}</p>}
      <div className="source-list">
        {matches.map(([target, list]) => {
          const last = list[0]
          const inferred = list.filter((e) => e.evidence === 'inferred').length
          const operations = [...new Set(list.map((e) => kindLabel(e.kind)))]
          const paths = tab === 'folders' ? [...new Set(list.map((e) => e.target))] : []
          const reasons = [...new Set(list.map((e) => e.detail?.load_reason).filter((reason): reason is string => typeof reason === 'string'))]
          return (
            <details key={target} className="source-row">
              <summary>
                <span className="source-path">{target}</span>
                <span className="muted small">{tn('common.events', list.length)} · {ago(last.ts, now)}</span>
              </summary>
              <div className="source-details">
                <p className="small">{operations.join(' · ')} · {tn('sources.observed', list.length - inferred)} · {tn('sources.inferred', inferred)}</p>
                {reasons.length > 0 && <p className="muted small">{t('sources.loadReason')} · {reasons.map(reasonLabel).join(' · ')}</p>}
                {paths.map((path) => <div key={path} className="source-path muted">{path}</div>)}
                {onTrace && <button className="link" onClick={() => onTrace(target, (e) => sourceTarget(e, tab) === target)}>{t('sources.seeEvents')} <Icon name="external" size={11} /></button>}
              </div>
            </details>
          )
        })}
      </div>
    </Panel>
  )
}
