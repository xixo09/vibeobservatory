import { useMemo, useState } from 'react'
import type { CSSProperties } from 'react'
import { contextColor, contextPct, duration, fmtTokens, shortModel } from '../api'
import { COMPACT_COLOR, compactingLabel } from '../compaction'
import { providerColor } from '../categories'
import { childCounts, childTitle } from '../graph'
import { ago, t, tn } from '../i18n'
import { Icon } from '../icons'
import { BrandMark, Wordmark } from './Brand'
import type { IconName } from '../icons'
import { fleetProjects, projectRoots } from '../fleetProjects'
import { groupByProject, projectName } from '../project'
import { href } from '../route'
import type { Route } from '../route'
import { CHILD_STATUS, loopSuspect, stableOrder, STATUS } from '../status'
import type { AgentThread, ChildAgent, ProjectSummary, SessionSummary } from '../types'
import { ProjectHeader } from './ProjectHeader'

interface Props {
  projects?: ProjectSummary[]
  agents: AgentThread[]
  outside: SessionSummary[]
  route: Route
  now: number
  onSearch: () => void
}

/** Keep the existing project order, moving only the unassigned groups to the end. */
function noProjectLast<T>(groups: T[], name: (group: T) => string): T[] {
  const noProject = projectName(null)
  return [...groups].sort((a, b) => Number(projectName(name(a)) === noProject) - Number(projectName(name(b)) === noProject))
}

function isSelectedThread(route: Route, id: string) {
  return route.view === 'agent' && route.threadId === id
}

function ChildRow({ c, route, now, depth }: { c: ChildAgent; route: Route; now: number; depth: number }) {
  const st = CHILD_STATUS[c.status]
  const to = c.thread_id ? href({ view: 'agent', threadId: c.thread_id }) : href({ view: 'session', key: c.session_key })
  const sel = (route.view === 'session' && route.key === c.session_key) || (!!c.thread_id && isSelectedThread(route, c.thread_id))
  return (
    <a href={to} className={`srow sub ${sel ? 'sel' : ''}`} style={{ paddingLeft: 30 + depth * 14 }}
      title={`${c.agent_type ?? t('sub.name')}\n${st.label}${c.status_evidence === 'inferred' ? ` (${t('common.inferred')})` : ''}`}>
      <span className={`sdot small ${c.status === 'running' ? 'pulse' : ''}`} style={{ background: st.color }} />
      <span className="sbody">
        <span className="stitle">{childTitle(c)}</span>
        <span className="smeta">{st.label} · {c.status === 'running' ? duration(c.launched_at, now) : ago(c.finished_at ?? c.last_at, now)} · {t('common.outputTokens', { n: fmtTokens(c.output_tokens) })}</span>
      </span>
    </a>
  )
}

function AgentRow({ a, kids, route, now, depth, open, onToggle }: {
  a: AgentThread; kids: Map<string, AgentThread[]>; route: Route; now: number; depth: number
  open: Set<string>; onToggle: (id: string) => void
}) {
  const st = STATUS[a.status]
  const s = a.session
  const loop = loopSuspect(s?.recent)
  const children = kids.get(a.thread_id) ?? []
  const maxCtx = s?.max_context_tokens ?? a.max_context_tokens
  const pct = contextPct(s?.current_context, maxCtx)
  const pctCol = contextColor(pct)
  const subs = childCounts(a.children)
  const expanded = open.has(a.thread_id)
  const compacting = a.status === 'working' ? compactingLabel(a.compaction, now, true) : null
  return (
    <>
      <div className={`srow-wrap ${isSelectedThread(route, a.thread_id) ? 'sel' : ''} ${subs.total ? 'has-subs' : ''}`}>
        <a href={href({ view: 'agent', threadId: a.thread_id })} className={`srow st-${a.status}`} style={{ paddingLeft: 12 + depth * 14 }}>
          <span className={`sdot ${a.status === 'working' ? 'pulse' : ''}`} style={{ background: st.color }} />
          <span className="sbody">
            <span className="srow-top">
              <span className="stitle" title={a.title}>{a.title}</span>
              {pct != null && (
                <span className="sctx" style={pctCol ? { color: pctCol } : undefined}
                  title={t('side.ctxTitle', { used: fmtTokens(s?.current_context), max: fmtTokens(maxCtx), pct })}>{pct}%</span>
              )}
            </span>
            <span className="srow-bot">
              <span className="smeta">
                {compacting
                  ? <span style={{ color: COMPACT_COLOR }} title={t('compact.title')}>{compacting}</span>
                  : <>
                    <span style={{ color: st.color }}>{a.status === 'waiting' ? tn('projects.waiting', a.waiting_on ?? subs.running) : st.label}</span>
                    <span> · {a.status !== 'idle' && a.status_since ? duration(a.status_since, now) : ago(s?.last_at ?? a.updated_at, now)}</span>
                  </>}
              </span>
              {s && <span className="ptag mini" style={{ '--c': providerColor(s.profile) } as CSSProperties} title={`${s.agent_label} · ${s.model ?? ''}`}>{shortModel(s.model)}</span>}
              {loop && <span className="schip warn" title={t('side.repeats', { target: loop.target ?? '' })}>{t('side.loop')}</span>}
            </span>
          </span>
        </a>
        {subs.total > 0 && (
          <button className={`subtoggle ${expanded ? 'on' : ''}`} onClick={() => onToggle(a.thread_id)} aria-expanded={expanded}
            title={tn('sub.counts', subs.total, { running: subs.running })}>
            <Icon name={expanded ? 'chevronDown' : 'chevronRight'} size={11} />
            {subs.running > 0 && <i className="pulse" style={{ background: CHILD_STATUS.running.color }} />}
            {subs.total} sub
          </button>
        )}
      </div>
      {a.children.filter((c) => (expanded || (a.status === 'waiting' && c.status === 'running')) && (!c.thread_id || !children.some((a) => a.thread_id === c.thread_id))).map((c) => <ChildRow key={c.session_key} c={c} route={route} now={now} depth={depth} />)}
      {children.map((c) => <AgentRow key={c.thread_id} a={c} kids={kids} route={route} now={now} depth={depth + 1} open={open} onToggle={onToggle} />)}
    </>
  )
}

const NAV: { view: 'fleet' | 'map' | 'history' | 'stats' | 'settings'; to: string; icon: IconName }[] = [
  { view: 'fleet', to: '#/', icon: 'fleet' },
  { view: 'map', to: '#/map', icon: 'map' },
  { view: 'history', to: '#/history', icon: 'history' },
  { view: 'stats', to: '#/stats', icon: 'stats' },
  { view: 'settings', to: '#/settings', icon: 'settings' },
]

export function Sidebar({ projects, agents, outside, route, now, onSearch }: Props) {
  const [mobileOpen, setMobileOpen] = useState(false)
  const [showSnoozed, setShowSnoozed] = useState(false)
  const [open, setOpen] = useState<Set<string>>(new Set())
  const toggle = (id: string) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const [prefs, setPrefs] = useState<{ filter: string; expanded: string[] }>(() => {
    try { const p = JSON.parse(localStorage.getItem('observatory.sidebar') ?? '{}'); return { filter: ['active', 'open', 'all'].includes(p.filter) ? p.filter : 'open', expanded: Array.isArray(p.expanded) ? p.expanded.filter((x: unknown) => typeof x === 'string') : [] } } catch { return { filter: 'open', expanded: [] } }
  })
  const save = (next: typeof prefs) => { setPrefs(next); try { localStorage.setItem('observatory.sidebar', JSON.stringify(next)) } catch { /* storage blocked */ } }
  const groups = noProjectLast(fleetProjects(agents, projects), (p) => p.title)
  const kids = new Map<string, AgentThread[]>()
  for (const a of agents) if (!a.snoozed && a.relation === 'subagent' && a.parent_thread) kids.set(a.parent_thread, [...(kids.get(a.parent_thread) ?? []), a])
  // Folded projects keep only what is running, waiting or needs the user, with the subagents behind it.
  const busy = (a: AgentThread, depth = 0): boolean => a.status !== 'idle' || (depth < 8 && (kids.get(a.thread_id) ?? []).some((c) => busy(c, depth + 1)))
  const busyKids = new Map([...kids].map(([id, list]) => [id, list.filter((c) => busy(c))]))
  const snoozed = noProjectLast(groupByProject(agents.filter((a) => a.snoozed), (a) => a.project), ([project]) => project)
  const visible = agents.filter((a) => !a.snoozed)
  const outsideStable = useMemo(() => stableOrder(outside, (s) => s.started_at), [outside])
  const outsideGroups = useMemo(() => noProjectLast(groupByProject(outsideStable, (s) => s.project), ([project]) => project), [outsideStable])
  const snoozedCount = snoozed.reduce((n, [, l]) => n + l.length, 0)
  const count = projectRoots(visible).length
  const working = visible.filter((a) => !a.snoozed && a.status === 'working').length

  return (
    <aside className={`side ${mobileOpen ? 'mobile-open' : ''}`}>
      <a className="brand" href="#/">
        <BrandMark size={52} />
        <span>
          <Wordmark />
        </span>
      </a>
      <button type="button" className="mobile-projects" aria-expanded={mobileOpen} onClick={() => setMobileOpen((v) => !v)}>{t('projects.menu')}</button>
      <nav className="snav">
        {NAV.map((n) => (
          <a key={n.view} href={n.to} className={route.view === n.view ? 'on' : ''}><Icon name={n.icon} size={15} /> {t(`nav.${n.view}`)}</a>
        ))}
      </nav>

      <div className="ssection">
        <span>{t('side.open')}</span>
        <button type="button" className="side-search" onClick={onSearch} title={`${t('side.search')} (Ctrl K)`} aria-label={t('side.search')}><Icon name="search" size={14} /></button>
        <span className="scount" title={t('side.working', { n: working })}>{working > 0 && <i className="pulse" style={{ background: STATUS.working.color }} />}{count}</span>
      </div>
      <div className="slist">
        {count === 0 && <p className="sempty">{t('side.empty')}</p>}
        <div className="project-controls">
          <div className="seg" role="group" aria-label={t('projects.filter')}>
            {(['active', 'open', 'all'] as const).map((v) => (
              <button key={v} type="button" className={prefs.filter === v ? 'on' : ''} aria-pressed={prefs.filter === v} onClick={() => save({ ...prefs, filter: v })}>{t(`projects.${v}`)}</button>
            ))}
          </div>
          <button type="button" title={t(prefs.expanded.length ? 'projects.collapse' : 'projects.expand')} aria-label={t(prefs.expanded.length ? 'projects.collapse' : 'projects.expand')} onClick={() => save({ ...prefs, expanded: prefs.expanded.length ? [] : groups.map((p) => p.id) })}><Icon name={prefs.expanded.length ? 'chevronDown' : 'chevronRight'} size={14} /></button>
        </div>
        {groups.filter((p) => prefs.filter === 'all' || (prefs.filter === 'active' ? p.rank < 2 : p.open_threads > 0)).map((p) => {
          const expanded = prefs.expanded.includes(p.id)
          const roots = projectRoots(p.threads, visible)
          return <div key={p.id} className="sgroup">
            <button type="button" className="project-toggle" aria-expanded={expanded} onClick={() => save({ ...prefs, expanded: expanded ? prefs.expanded.filter((id) => id !== p.id) : [...prefs.expanded, p.id] })}>
              <Icon name={expanded ? 'chevronDown' : 'chevronRight'} size={12} /><span className={`sdot small ${p.rank === 1 ? 'pulse' : ''}`} style={{ background: p.rank === 0 ? STATUS.approval.color : p.rank === 1 ? STATUS.working.color : STATUS.idle.color }} /><ProjectHeader name={p.title} className="sgroup-title" /><span className="scount">{roots.length}</span>
            </button>
            {roots.filter((a) => expanded || busy(a)).map((a) => <AgentRow key={a.thread_id} a={a} kids={expanded ? kids : busyKids} route={route} now={now} depth={0} open={open} onToggle={toggle} />)}
          </div>
        })}

        {snoozedCount > 0 && (
          <>
            <button className="ssection toggle" onClick={() => setShowSnoozed(!showSnoozed)} aria-expanded={showSnoozed}>
              <span><Icon name={showSnoozed ? 'chevronDown' : 'chevronRight'} size={11} /> {t('side.snoozed')}</span><span className="scount">{snoozedCount}</span>
            </button>
            {showSnoozed && snoozed.map(([project, list]) => (
              <div key={project} className="sgroup">
                <ProjectHeader name={project} className="sgroup-title" />
                {list.map((a) => <AgentRow key={a.thread_id} a={a} kids={new Map()} route={route} now={now} depth={0} open={open} onToggle={toggle} />)}
              </div>
            ))}
          </>
        )}

        {outside.length > 0 && (
          <>
            <div className="ssection"><span>{t('side.outside')}</span><span className="scount">{outside.length}</span></div>
            {outsideGroups.map(([project, list]) => (
              <div key={project} className="sgroup">
                <ProjectHeader name={project} className="sgroup-title" />
                {list.map((s) => (
                  <a key={s.session_key} href={href({ view: 'session', key: s.session_key })}
                    className={`srow ${route.view === 'session' && route.key === s.session_key ? 'sel' : ''}`}>
                    <span className="sdot small" style={{ background: STATUS.idle.color }} />
                    <span className="sbody">
                      <span className="stitle" title={s.display_title}>{s.display_title || s.project}</span>
                      <span className="srow-bot">
                        <span className="smeta">{ago(s.last_at, now)}</span>
                        <span className="ptag mini" style={{ '--c': providerColor(s.profile) } as CSSProperties}>{s.agent_label}</span>
                      </span>
                    </span>
                  </a>
                ))}
              </div>
            ))}
          </>
        )}
      </div>
    </aside>
  )
}
