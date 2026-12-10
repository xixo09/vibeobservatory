import { useEffect, useMemo, useState } from 'react'
import type { CSSProperties } from 'react'
import { api, contextColor, contextPct, duration, fmtTokens, shortModel } from '../api'
import { COMPACT_COLOR, compactedLabel, compactedText, compactingLabel } from '../compaction'
import { cat, kindLabel, providerColor } from '../categories'
import { cleanTarget, describe } from '../activity'
import { focusGraph, openGraphNode, sessionToGraph, subagentLabel, subagentType } from '../graph'
import type { GraphAgent } from '../graph'
import { ago, clock, fmtInt, reasonLabel, t, tn } from '../i18n'
import { Icon } from '../icons'
import { go } from '../route'
import { CHILD_STATUS, loopSuspect, STATUS } from '../status'
import type { AgentsResponse, AgentThread, ChildAgent, ObsEvent, SessionDetail, SessionSummary } from '../types'
import { ContextChart } from './ContextChart'
import { CatIcon, EventLine, TimelineRow } from './Events'
import { ResourceMap } from './ResourceMap'
import { Kpi, Panel } from './FleetView'
import { SourceInventory } from './SourceInventory'
import { ProjectHeader } from './ProjectHeader'
import { HarnessBadges } from './HarnessBadges'

type Tab = 'now' | 'tree' | 'sources' | 'context' | 'timeline'
const TABS: Tab[] = ['now', 'tree', 'sources', 'context', 'timeline']
const NO_CHILDREN: ChildAgent[] = []
const LIVE_MAP_MS = 10_000

/**
 * The agent as the fleet map sees it, from /api/map (resources are not in the fleet poll): the thread with its
 * subagents and delegated threads, or a session outside T3. Null when it is not in the live window.
 */
function useLiveGraph(thread: AgentThread | null, key: string | null, minutes: number, now: number, enabled: boolean): GraphAgent[] | null {
  const [map, setMap] = useState<AgentsResponse | null>(null)
  useEffect(() => {
    if (!enabled) return
    let off = false
    const load = () => api.map(minutes, { thread: thread?.thread_id ?? null }).then((d) => { if (!off) setMap(d) }).catch(() => { /* keep */ })
    load()
    const t = setInterval(load, LIVE_MAP_MS)
    return () => { off = true; clearInterval(t) }
  }, [enabled, minutes, thread?.thread_id])
  return useMemo(() => {
    if (!map) return null
    if (thread) {
      const g = focusGraph(map, thread.thread_id, now)
      return g.length && (g[0].resources.length || g.length > 1) ? g : null
    }
    const s = key ? map.outside.find((x) => x.session_key === key) : null
    return s ? [sessionToGraph(s, now)] : null
  }, [map, thread, key, now])
}

interface Props {
  thread: AgentThread | null
  sessionKey: string | null
  data: AgentsResponse
  feed: ObsEvent[]
  touched: Record<string, number>
  now: number
}

function useDetail(key: string | null, bump: number) {
  // What was loaded belongs to one session: another key starts empty.
  const [loaded, setLoaded] = useState<{ key: string | null; detail: SessionDetail | null; error: string | null }>(
    { key, detail: null, error: null })
  const own = loaded.key === key
  const detail = own ? loaded.detail : null
  const error = own ? loaded.error : null
  const [tick, setTick] = useState(0)
  useEffect(() => {
    const t = setInterval(() => setTick((x) => x + 1), 20000)
    return () => clearInterval(t)
  }, [])
  useEffect(() => {
    if (!key) return
    let alive = true
    const t = setTimeout(() => {
      api.session(key).then((d) => { if (alive) setLoaded({ key, detail: d, error: null }) })
        .catch((e: Error) => {
          if (alive) setLoaded((prev) => ({ key, detail: prev.key === key ? prev.detail : null, error: e.message }))
        })
    }, detail ? 800 : 0)
    return () => { alive = false; clearTimeout(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, bump, tick])
  return { detail, error }
}

/** Where a child session lives: its own open T3 thread if it has one, otherwise the plain session view. */
function openChild(c: SessionSummary, data: AgentsResponse) {
  const t = c.t3_thread_id && data.agents.find((a) => a.thread_id === c.t3_thread_id)
  if (t) go({ view: 'agent', threadId: t.thread_id })
  else go({ view: 'session', key: c.session_key })
}

export function AgentView({ thread, sessionKey, data, feed, touched, now }: Props) {
  const [tab, setTab] = useState<Tab>('now')
  const [filter, setFilter] = useState('')
  const [trace, setTrace] = useState<{ label: string; match: (e: ObsEvent) => boolean } | null>(null)
  const [timelineLimit, setTimelineLimit] = useState(100)
  const { detail, error } = useDetail(sessionKey, sessionKey ? touched[sessionKey] ?? 0 : 0)
  const s: SessionSummary | null = detail?.session ?? thread?.session ?? null
  // children[] already holds the subagents T3 shows as their own thread; childThreads keeps the delegated ones.
  const subagents = thread?.children ?? NO_CHILDREN
  const childThreads = useMemo(() => {
    const own = new Set(subagents.map((c) => c.thread_id).filter(Boolean))
    return thread ? data.agents.filter((a) => a.parent_thread === thread.thread_id && !own.has(a.thread_id)) : []
  }, [data, thread, subagents])
  const live = useLiveGraph(thread, sessionKey, data.minutes, now, tab === 'sources')

  const title = thread?.title ?? s?.display_title ?? s?.agent_label ?? t('agent.session')
  const status = thread ? STATUS[thread.status] : null
  const compacting = thread?.status === 'working' ? compactingLabel(thread.compaction, now) : null
  const compacted = thread ? compactedLabel(thread.compaction, now) : null
  const events = useMemo(() => {
    const merged = new Map((detail?.events ?? []).map((e) => [e.id, e]))
    for (const e of [...(s?.recent ?? []), ...feed]) {
      if (e.session_key === sessionKey && !merged.has(e.id)) merged.set(e.id, e)
    }
    return [...merged.values()].sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts) || a.id - b.id)
  }, [detail, s, feed, sessionKey])
  const recent = useMemo(() => {
    const keys = new Set(subagents.map((x) => x.session_key))
    const extra = feed.filter((e) => e.session_key === sessionKey || keys.has(e.session_key))
    const unique = new Map([...events.slice(-40), ...(s?.recent ?? []), ...extra].map((e) => [`${e.session_key}:${e.id}`, e]))
    return [...unique.values()]
      .sort((a, b) => Date.parse(b.ts) - Date.parse(a.ts)).slice(0, 40)
  }, [events, feed, s, sessionKey, subagents])
  const latest = recent.find((e) => e.session_key === sessionKey)
  const loop = loopSuspect(s?.recent)
  const inCategory = (e: ObsEvent, c: string) => e.category === c || ((e.detail as { also?: string[] } | null)?.also ?? []).includes(c)
  const timeline = [...events].reverse().filter((e) => trace ? trace.match(e) : !filter || inCategory(e, filter))
  /** Loaded events per Log filter (the number shown on each pill). */
  const filterCounts = new Map<string, number>()
  for (const e of events) {
    for (const c of new Set([e.category, ...((e.detail as { also?: string[] } | null)?.also ?? [])])) filterCounts.set(c, (filterCounts.get(c) ?? 0) + 1)
  }

  const showTimeline = (category = '') => {
    setTrace(null)
    setFilter(category)
    setTimelineLimit(100)
    setTab('timeline')
  }

  const maxCtx = s?.max_context_tokens ?? thread?.max_context_tokens
  const ctxPct = contextPct(s?.current_context, maxCtx)
  const ctxCol = contextColor(ctxPct)

  return (
    <div className="page">
      <header className="page-head agent-head">
        <div className="agent-head-main">
          <h1 title={title}>{title}</h1>
          <div className="agent-proj">
            {(thread?.project ?? s?.project) && <ProjectHeader name={(thread?.project ?? s?.project)!} />}
            {(thread ? thread.is_subagent : s?.agent_kind === 'subagent') && <span className="muted small">{subagentLabel(s?.agent_type, true)}</span>}
            {s?.parent_session_key && <button className="link" onClick={() => go({ view: 'session', key: s.parent_session_key! })}><Icon name="arrowUpLeft" size={12} /> {t('agent.parent')}</button>}
            {thread?.parent_thread && <button className="link" onClick={() => go({ view: 'agent', threadId: thread.parent_thread! })}><Icon name="arrowUpLeft" size={12} /> {t('agent.parentThread')}</button>}
          </div>
          <div className="agent-meta">
            {status && compacting && (
              <span className="st-pill" style={{ color: COMPACT_COLOR, borderColor: `color-mix(in srgb, ${COMPACT_COLOR} 40.000%, transparent)`, background: `color-mix(in srgb, ${COMPACT_COLOR} 7.843%, transparent)` }}
                title={t('compact.title')}>
                <i className="pulse" style={{ background: COMPACT_COLOR }} />{compacting}
              </span>
            )}
            {status && !compacting && (
              <span className="st-pill" style={{ color: status.color, borderColor: `color-mix(in srgb, ${status.color} 40.000%, transparent)`, background: `color-mix(in srgb, ${status.color} 7.843%, transparent)` }}>
                {thread!.status === 'working' && <i className="pulse" style={{ background: status.color }} />}
                {status.label}{thread!.status !== 'idle' && thread!.status_since ? ` · ${duration(thread!.status_since, now)}` : ''}
              </span>
            )}
            {!compacting && compacted && (
              <span className="cmp-tag" title={compactedText(thread?.compaction?.before, thread?.compaction?.after)}>{compacted}</span>
            )}
            {loop && <span className="schip warn" title={loop.target ?? ''}>{t('agent.loop', { target: (loop.target ?? '').slice(0, 40) })}</span>}
            {s && <>
              <span className="meta-item prov" style={{ '--c': providerColor(s.profile) } as CSSProperties}>{s.agent_label}</span>
              <span className="meta-item mono">{shortModel(s.model)}</span>
              <span className="meta-item">{s.entrypoint ?? '—'}</span>
              <HarnessBadges session={s} />
              <span className="meta-item">{t('agent.since', { date: clock(s.started_at) })}</span>
              <span className="meta-item">{t('agent.scope', { scope: s.scope ?? '—' })}</span>
            </>}
          </div>
        </div>
      </header>

      {!sessionKey && (
        <Panel title={t('agent.noSession')}>
          <p className="muted small pad">{t('agent.noSessionHelp')}</p>
        </Panel>
      )}
      {error && <p className="muted small">{error}</p>}

      {sessionKey && (
        <>
          <div className="kpis">
            <Kpi
              label={t('agent.currentContext')}
              value={ctxPct != null ? `${fmtTokens(s?.current_context)} (${ctxPct}%)` : fmtTokens(s?.current_context)}
              sub={
                <>
                  <span>{maxCtx ? t('agent.ofMaxPeak', { max: fmtTokens(maxCtx), peak: fmtTokens(s?.peak_context) }) : t('agent.peak', { peak: fmtTokens(s?.peak_context) })}</span>
                  {ctxPct != null && (
                    <span className="ctxbar wide"><i style={{ width: `${Math.min(100, ctxPct)}%`, background: ctxCol ?? 'var(--data-context)' }} /></span>
                  )}
                </>
              }
              color={ctxCol}
            />
            <Kpi label={t('agent.initialLoad')} value={fmtTokens(s?.initial_context)} sub={detail?.instructions_est_tokens ? t('agent.instructionsTokens', { n: fmtTokens(detail.instructions_est_tokens) }) : t('agent.atStart')} />
            <Kpi label={t('agent.output')} value={fmtTokens(s?.output_tokens)} sub={tn('common.responses', s?.responses ?? 0, { n: fmtInt(s?.responses ?? 0) })} />
            <Kpi label={t('agent.inputTotal')} value={fmtTokens(s?.input_total)} sub={t('agent.inclCache')} />
            <Kpi label={t('agent.compactions')} value={s?.compactions ?? 0} sub={tn('common.events', s?.event_count ?? 0, { n: fmtInt(s?.event_count ?? 0) })} color={s?.compactions ? 'var(--data-warning)' : undefined} />
          </div>

          <nav className="tabs">
            {TABS.map((id) => (
              <button key={id} className={tab === id ? 'on' : ''} aria-pressed={tab === id} onClick={() => setTab(id)}>
                {t(`tab.${id}`)}
                {id === 'tree' && (subagents.length + childThreads.length + (detail?.children.length ?? 0)) > 0 &&
                  <span className="tab-count">{Math.max(detail?.children.length ?? 0, subagents.length + childThreads.length)}</span>}
              </button>
            ))}
          </nav>

          {!detail && <p className="muted small pad">{t('common.loading')}</p>}
          {detail && tab === 'now' && (
            <div className="grid-2">
              <Panel title={t('agent.lastAction')} right={latest && <span className="muted small">{ago(latest.ts, now)}</span>}>
                <div className={`nowbox ${thread?.status === 'working' ? 'on' : ''}`}>
                  {latest ? (
                    <>
                      <CatIcon c={latest.category} />
                      <span className="now-main">
                        <span className="now-head" title={latest.target ?? latest.tool ?? undefined}>{describe(latest)}</span>
                        <span className="now-sub" title={latest.target ?? undefined}>
                          <span style={{ color: cat(latest.category).color }}>{kindLabel(latest.kind)}</span>
                          {latest.kind === 'shell' && latest.target ? ` · ${cleanTarget(latest)}` : ''}
                          {latest.kind !== 'shell' && (latest.tool || latest.target) ? ` · ${latest.tool ?? ''}` : ''}
                        </span>
                      </span>
                      {latest.evidence === 'inferred' && <span className="badge inferred">{t('common.inferred')}</span>}
                    </>
                  ) : thread?.status === 'approval' ? (
                    <span style={{ color: STATUS.approval.color }}>{t('agent.awaitingApproval')}{thread.pending_kind ? ` (${thread.pending_kind})` : ''} · {duration(thread.status_since, now)}</span>
                  ) : (
                    <span className="muted">{t('agent.noEvents')}</span>
                  )}
                </div>
                <div className="activity-toolbar">
                  <strong>{t('agent.recent')}</strong>
                  <button className="link" onClick={() => showTimeline()}>{t('agent.seeLog')} <Icon name="external" size={11} /></button>
                </div>
                <div className="feed tall">
                  {recent.map((e) => (
                    <EventLine key={`${e.session_key}:${e.id}`} e={e} now={now}
                      who={e.session_key !== sessionKey ? subagentType(subagents.find((x) => x.session_key === e.session_key)?.agent_type) : undefined} />
                  ))}
                </div>
              </Panel>
              <Panel title={t('agent.subagents')} right={<button className="link" onClick={() => setTab('tree')}>{t('agent.seeRelations')}</button>}>
                {subagents.length === 0 && childThreads.length === 0 && <p className="muted small pad">{t('agent.noSubagents')}</p>}
                <div className="statuslist">
                  {childThreads.map((c) => {
                    const cst = STATUS[c.status]
                    return (
                      <button key={c.thread_id} className="strow" onClick={() => go({ view: 'agent', threadId: c.thread_id })}>
                        <span className="st-pill" style={{ color: cst.color, borderColor: `color-mix(in srgb, ${cst.color} 40.000%, transparent)`, background: `color-mix(in srgb, ${cst.color} 7.843%, transparent)` }}>
                          {c.status === 'working' && <i className="pulse" style={{ background: cst.color }} />}{cst.label}
                        </span>
                        <span className="st-main">
                          <span className="st-title">{c.title}</span>
                          <span className="st-sub">{t('sub.delegated')} · {shortModel(c.session?.model)} · {ago(c.session?.last_at ?? c.updated_at, now)}</span>
                        </span>
                        <span className="st-right"><span className="st-ctx">{fmtTokens(c.session?.output_tokens)}<small>{t('common.output')}</small></span></span>
                      </button>
                    )
                  })}
                  {subagents.map((x) => {
                    const cst = CHILD_STATUS[x.status]
                    return (
                    <button key={x.session_key} className="strow" onClick={() => (x.thread_id ? go({ view: 'agent', threadId: x.thread_id }) : go({ view: 'session', key: x.session_key }))}>
                      <span className="st-pill" style={{ color: cst.color, borderColor: `color-mix(in srgb, ${cst.color} 40.000%, transparent)`, background: `color-mix(in srgb, ${cst.color} 7.843%, transparent)` }}
                        title={x.status_evidence === 'observed' ? t('agent.statusObserved') : t('agent.statusInferred')}>
                        {x.status === 'running' && <i className="pulse" style={{ background: cst.color }} />}{cst.label}
                      </span>
                      <span className="st-main">
                        <span className="st-title">{x.agent_type ?? t('sub.name')}</span>
                        <span className="st-sub">{shortModel(x.model)} · {x.status === 'running' ? duration(x.launched_at, now) : t('sub.finished', { ago: ago(x.finished_at ?? x.last_at, now) })}</span>
                        {x.status === 'running' && x.recent?.[0] && <span className="st-now">{describe(x.recent[0])}</span>}
                      </span>
                      <span className="st-right"><span className="st-ctx">{fmtTokens(x.output_tokens)}<small>{t('common.output')}</small></span></span>
                    </button>
                    )
                  })}
                </div>
              </Panel>
            </div>
          )}

          {detail && tab === 'tree' && <TreeTab detail={detail} thread={thread} childThreads={childThreads} data={data} now={now} />}
          {detail && tab === 'sources' && <>
            {events.length < (s?.event_count ?? 0) && <p className="muted small">{t('agent.eventsAvailable', { n: events.length, total: s?.event_count ?? 0 })}</p>}
            <SourceInventory events={events} now={now} onTrace={(label, match) => {
              showTimeline()
              setTrace({ label, match })
            }} />
            <SourcesTab detail={detail} subagents={detail.children} now={now} title={title} onFilter={showTimeline}
              live={live} minutes={data.minutes}
              onOpen={(id) => {
                const child = detail.children.find((c) => `s:${c.session_key}` === id)
                if (child) openChild(child, data)
                else if (id.startsWith('t:') && id !== `t:${thread?.thread_id}`) openGraphNode(id)
              }} />
          </>}
          {detail && tab === 'context' && <ContextTab detail={detail} maxCtx={maxCtx} />}
          {detail && tab === 'timeline' && (
            <Panel title={t('tab.timeline')} right={
              <div className="chips">
                <button className={!filter && !trace ? 'on' : ''} aria-pressed={!filter && !trace} onClick={() => showTimeline()}>
                  {t('agent.all')} <span className="chip-n">{fmtInt(events.length)}</span>
                </button>
                {Object.keys(detail.breakdown).map((c) => (
                  <button key={c} className={filter === c ? 'on' : ''} aria-pressed={filter === c} onClick={() => showTimeline(filter === c ? '' : c)}
                    style={filter === c ? { borderColor: cat(c).color, color: cat(c).color } : undefined}>
                    {cat(c).label} <span className="chip-n">{fmtInt(filterCounts.get(c) ?? 0)}</span>
                  </button>
                ))}
              </div>
            }>
              {trace && <div className="activity-toolbar"><span className="source-path">{trace.label}</span>
                <button className="link" onClick={() => showTimeline()}>{t('agent.clearFilter')}</button></div>}
              <p className="muted small">{tn('common.events', timeline.length)}{events.length < (s?.event_count ?? 0) ? ` · ${t('agent.loadedOf', { n: events.length, total: s?.event_count ?? 0 })}` : ''}</p>
              <div className="timeline">
                {timeline.slice(0, timelineLimit).map((e) => <TimelineRow key={e.id} e={e} />)}
              </div>
              {timelineLimit < timeline.length && <button className="tb-btn" onClick={() => setTimelineLimit(timelineLimit + 100)}>{t('agent.loadMore')}</button>}
            </Panel>
          )}
        </>
      )}
    </div>
  )
}

function TreeTab({ detail, thread, childThreads, data, now }: {
  detail: SessionDetail; thread: AgentThread | null; childThreads: AgentThread[]; data: AgentsResponse; now: number
}) {
  const s = detail.session
  const known = new Set(detail.children.map((c) => c.t3_thread_id).filter(Boolean))
  const extraThreads = childThreads.filter((c) => !known.has(c.thread_id))
  const total = detail.children.reduce((n, c) => n + (c.output_tokens ?? 0), 0) + (s.output_tokens ?? 0)
  return (
    <Panel title={t('agent.tree')} right={<span className="muted small">{t('agent.treeTotal', { n: fmtTokens(total) })}</span>}>
      <div className="tree">
        <div className="tnode root">
          <span className="dot" style={{ background: thread ? STATUS[thread.status].color : STATUS.idle.color }} />
          <span className="tname">{thread?.title ?? s.display_title ?? s.agent_label}</span>
          <span className="tmeta"><span className="ptag" style={{ '--c': providerColor(s.profile) } as CSSProperties}>{s.agent_label}</span> {shortModel(s.model)}</span>
          <span className="tnum">{fmtTokens(s.output_tokens)} <small>{t('common.output')}</small></span>
          <span className="tnum">{fmtTokens(s.peak_context)} <small>{t('common.peak')}</small></span>
        </div>
        {detail.children.length === 0 && extraThreads.length === 0 && <p className="muted small pad">{t('agent.treeEmpty')}</p>}
        {detail.children.map((c) => {
          const own = c.t3_thread_id ? data.agents.find((a) => a.thread_id === c.t3_thread_id) : undefined
          const color = c.link_kind === 'delegated' ? (own ? STATUS[own.status].color : STATUS.idle.color) : CHILD_STATUS[c.status].color
          return (
            <button key={c.session_key} className="tnode" onClick={() => openChild(c, data)}>
              <span className="tbranch"><Icon name="cornerDownRight" size={13} /></span>
              <span className="dot" style={{ background: color }} />
              <span className="tkind">{c.link_kind === 'delegated' ? t('sub.delegated') : t('sub.name')}</span>
              <span className="tname">{c.link_kind === 'delegated' ? (c.display_title || c.agent_label) : (c.agent_type ?? t('sub.name'))}</span>
              <span className="tmeta">{c.link_kind === 'delegated' ? '' : `${CHILD_STATUS[c.status].label} · `}{c.agent_label} · {shortModel(c.model)} · {ago(c.finished_at ?? c.last_at, now)}{own ? ` · ${t('agent.open')}` : ''}</span>
              <span className="tnum">{fmtTokens(c.output_tokens)} <small>{t('common.output')}</small></span>
              <span className="tnum">{fmtTokens(c.peak_context)} <small>{t('common.peak')}</small></span>
            </button>
          )
        })}
        {extraThreads.map((c) => (
          <button key={c.thread_id} className="tnode" onClick={() => go({ view: 'agent', threadId: c.thread_id })}>
            <span className="tbranch"><Icon name="cornerDownRight" size={13} /></span>
            <span className="dot" style={{ background: STATUS[c.status].color }} />
            <span className="tkind">{t('sub.delegated')}</span>
            <span className="tname">{c.title}</span>
            <span className="tmeta">{STATUS[c.status].label}</span>
            <span className="tnum">{fmtTokens(c.session?.output_tokens)} <small>{t('common.output')}</small></span>
            <span className="tnum">{fmtTokens(c.session?.peak_context)} <small>{t('common.peak')}</small></span>
          </button>
        ))}
      </div>
    </Panel>
  )
}

function SourcesTab({ detail, subagents, now, title, onFilter, onOpen, live, minutes }: {
  detail: SessionDetail; subagents: SessionSummary[]; now: number; title: string
  onFilter: (c: string) => void; onOpen: (id: string) => void
  /** Same live window as the fleet map; null when the agent is outside it. */
  live: GraphAgent[] | null; minutes: number
}) {
  const [scope, setScope] = useState<'live' | 'all'>('live')
  const history = useMemo(() => {
    const root: GraphAgent = sessionToGraph(detail.session, now, null, title)
    return [root, ...subagents.map((x) => sessionToGraph(x, now, root.id))]
  }, [detail, subagents, now, title])
  const useLive = scope === 'live' && !!live
  const graph = useLive ? live : history
  const rows = Object.entries(detail.breakdown).sort((a, b) => b[1].events - a[1].events)
  const max = Math.max(1, ...rows.map(([, v]) => v.events))
  return (
    <div className="grid-sources">
      <Panel title={t('agent.map')} right={
        <div className="seg" role="group" aria-label={t('agent.mapScope')}>
          <button className={useLive ? 'on' : ''} aria-pressed={useLive} disabled={!live} onClick={() => setScope('live')}
            title={live ? t('agent.liveTitle') : t('agent.liveNone')}>
            {t('agent.liveMinutes', { n: minutes })}</button>
          <button className={!useLive ? 'on' : ''} aria-pressed={!useLive} onClick={() => setScope('all')}
            title={t('agent.historyTitle')}>{t('agent.wholeHistory')}</button>
        </div>
      }>
        <ResourceMap agents={graph} now={now} onOpen={onOpen} />
      </Panel>
      <Panel title={t('agent.bySource')}>
        {rows.map(([c, v]) => {
          const info = cat(c)
          return (
            <button key={c} className="bar" onClick={() => onFilter(c)} title={t('agent.seeInLog')}>
              <span className="barlabel"><CatIcon c={c} /> {info.label}</span>
              <span className="bartrack"><span style={{ width: `${(v.events / max) * 100}%`, background: info.color }} /></span>
              <span className="barval">{v.events}{v.result_est_tokens ? ` · ~${fmtTokens(v.result_est_tokens)} tok` : ''}</span>
            </button>
          )
        })}
        <p className="muted small">{t('agent.tokensNote')}</p>
      </Panel>
    </div>
  )
}

function ContextTab({ detail, maxCtx }: { detail: SessionDetail; maxCtx?: number | null }) {
  const instructions = detail.events.filter((e) => e.kind === 'instructions')
  return (
    <div className="context-stack">
      <Panel title={t('chart.label')}>
        <ContextChart usage={detail.usage} events={detail.events} maxContext={maxCtx} />
        <p className="muted small">{maxCtx ? t('agent.chartHelpMax', { max: fmtTokens(maxCtx) }) : t('agent.chartHelp')}</p>
      </Panel>
      <Panel title={t('agent.instructions')}>
        {instructions.length === 0 && <p className="muted small">{t('agent.noInstructions')}</p>}
        {instructions.slice(0, 60).map((e) => (
          <div key={e.id} className="instr">
            <span className="badge">{reasonLabel(e.detail?.load_reason)}</span>
            <span className="instr-path" title={e.target ?? ''}>{e.target}</span>
            <span className="muted small">~{fmtTokens(e.est_tokens)}</span>
          </div>
        ))}
      </Panel>
    </div>
  )
}
