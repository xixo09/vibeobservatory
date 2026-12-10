import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import { api, contextColor, contextPct, fmtTokens, shortModel } from '../api'
import { providerColor } from '../categories'
import { clock, clockShort, fmtDay, fmtInt, t, tn, useLang } from '../i18n'
import { Icon } from '../icons'
import { go } from '../route'
import { projectName } from '../project'
import type { AgentThread, SessionSummary } from '../types'
import { SubagentMark } from './SubagentMark'
import { HarnessBadges } from './HarnessBadges'

function OriginBadge({ origin }: { origin?: string }) {
  const o = origin === 'local' || origin === 'remote' ? origin : 'unknown'
  return <span className={`badge ${o === 'local' ? '' : 'inferred'}`} title={t(`origin.${o}Title`)}>{t(`origin.${o}`)}</span>
}

const LIVE_MS = 4000
/** Minimum gap between two live requests. */
const LIVE_GAP_MS = 1500
/** Scrolled further than this from the top: the reader is reading, the list must not move. */
const READING_PX = 80

const stamp = (s: SessionSummary) => `${s.session_key}|${s.last_at}`

/**
 * History lists sessions (newest activity first), not single events. "Live" keeps refetching the same query, so
 * sessions with new activity rise to the top and new ones appear there, always within the current filters.
 * While the reader is scrolled down the list stays still and a "N new" button brings the update and the top.
 */
export function SessionsView({ onOpen, live, tick, agents = [] }: { onOpen: (k: string) => void; live: boolean; tick: string; agents?: AgentThread[] }) {
  const [rows, setRows] = useState<SessionSummary[]>([])
  const [pending, setPending] = useState<SessionSummary[] | null>(null)
  const [fresh, setFresh] = useState<Set<string>>(new Set())
  const rootRef = useRef<HTMLDivElement>(null)
  const rowsRef = useRef<SessionSummary[]>([])
  const [q, setQ] = useState('')
  const [provider, setProvider] = useState('')
  const [kind, setKind] = useState('main')
  const [day, setDay] = useState('')
  const [origin, setOrigin] = useState('')
  const queryKey = JSON.stringify({ q, provider, kind, day, origin, limit: '300' })
  // Loading while the rows on screen answer an older query (or none yet).
  const [loadedKey, setLoadedKey] = useState<string | null>(null)
  const loading = loadedKey !== queryKey
  const lang = useLang()
  const hasComp = rows.some((s) => (s.compactions ?? 0) > 0)
  const hasFilters = Boolean(q.trim() || provider || day || origin || kind === 'subagent')

  /** The address keeps the mode (#/history/live), so "See in History" and a reload open it live. */
  const setLive = (on: boolean) => {
    setPending(null)
    go({ view: 'history', live: on })
  }

  const scroller = () => rootRef.current?.closest('.content') as HTMLElement | null
  const show = useCallback((next: SessionSummary[], mark: boolean) => {
    if (mark) {
      const before = new Set(rowsRef.current.map(stamp))
      setFresh(new Set(next.filter((s) => !before.has(stamp(s))).map((s) => s.session_key)))
    }
    setRows(next)
    setPending(null)
  }, [])

  // Filters changed: always show the new result at once.
  useEffect(() => {
    let off = false
    const timer = setTimeout(() => {
      api.sessions(JSON.parse(queryKey) as Record<string, string>)
        .then((r) => { if (!off) { setFresh(new Set()); show(r.sessions, false) } })
        .catch(() => { /* keep the previous rows on network failure */ })
        .finally(() => { if (!off) setLoadedKey(queryKey) })
    }, 250)
    return () => { off = true; clearTimeout(timer) }
  }, [queryKey, show])

  // Live: refetch on the fleet tick (events and polls) and on a timer; hold the update while the reader scrolls.
  // The tick changes every second or so while agents work, so it must not restart the timer or drop the request in
  // flight: one request at a time, at most one every LIVE_GAP_MS, and a tick that comes too soon runs once later.
  const queryRef = useRef(queryKey)
  const liveRef = useRef(live)
  // Callbacks read the latest values; refs are only written after render.
  useLayoutEffect(() => {
    rowsRef.current = rows
    queryRef.current = queryKey
    liveRef.current = live
  })
  const lastLive = useRef(0)
  const inFlight = useRef(false)
  const trailing = useRef<ReturnType<typeof setTimeout> | null>(null)
  const retryLive = useRef<() => void>(() => {})
  const loadLive = useCallback(() => {
    if (!liveRef.current) return
    const wait = LIVE_GAP_MS - (Date.now() - lastLive.current)
    if (inFlight.current || wait > 0) {
      if (!trailing.current) trailing.current = setTimeout(() => { trailing.current = null; retryLive.current() }, Math.max(wait, 300))
      return
    }
    inFlight.current = true
    lastLive.current = Date.now()
    const asked = queryRef.current
    api.sessions(JSON.parse(asked) as Record<string, string>).then((r) => {
      // Filters changed or live turned off meanwhile: the filter effect owns the rows now.
      if (!liveRef.current || asked !== queryRef.current) return
      const same = r.sessions.length === rowsRef.current.length && r.sessions.every((x, i) => stamp(x) === stamp(rowsRef.current[i]))
      if (same) { setPending(null); return }
      if ((scroller()?.scrollTop ?? 0) > READING_PX) setPending(r.sessions)
      else show(r.sessions, true)
    }).catch(() => { /* next tick */ })
      .finally(() => { inFlight.current = false })
  }, [show])
  useLayoutEffect(() => { retryLive.current = loadLive }, [loadLive])

  useEffect(() => {
    if (!live) return
    loadLive()
    const timer = setInterval(loadLive, LIVE_MS)
    return () => {
      clearInterval(timer)
      if (trailing.current) { clearTimeout(trailing.current); trailing.current = null }
    }
  }, [live, loadLive])

  useEffect(() => { if (live) loadLive() }, [live, tick, loadLive])

  // Back at the top by hand: apply what was held.
  useEffect(() => {
    const el = scroller()
    if (!el || !pending) return
    const on = () => { if (el.scrollTop <= READING_PX && pending) show(pending, true) }
    el.addEventListener('scroll', on, { passive: true })
    return () => el.removeEventListener('scroll', on)
  }, [pending, show])

  const newCount = pending ? (() => {
    const before = new Set(rows.map(stamp))
    return pending.filter((s) => !before.has(stamp(s))).length
  })() : 0
  const jumpToNew = () => {
    if (pending) show(pending, true)
    scroller()?.scrollTo({ top: 0, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
  }

  return (
    <div className="page" ref={rootRef}>
      <header className="page-head">
        <h1>{t('nav.history')}</h1>
        <button type="button" className={`tb-btn hlive ${live ? 'on' : ''}`} aria-pressed={live} onClick={() => setLive(!live)}
          title={t('history.liveTitle')}>
          <i className={live ? 'beat' : ''} aria-hidden="true" />{t('history.live')}
        </button>
      </header>
      {live && newCount > 0 && (
        <div className="hnew-wrap">
          <button type="button" className="hnew" onClick={jumpToNew} aria-live="polite">
            <Icon name="arrowUp" size={13} /> {tn('history.newCount', newCount)}
          </button>
        </div>
      )}
      <section className="panel sessions">
      <div className="filters">
        <input placeholder={t('history.search')} value={q} onChange={(e) => setQ(e.target.value)} />
        <select value={provider} onChange={(e) => setProvider(e.target.value)}>
          <option value="">{t('history.allProviders')}</option>
          <option value="claude">Claude</option>
          <option value="codex">Codex</option>
          <option value="gemini">Gemini</option>
        </select>
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="main">{t('history.main')}</option>
          <option value="subagent">{t('history.subagents')}</option>
          <option value="">{t('history.all')}</option>
        </select>
        <select value={origin} onChange={(e) => setOrigin(e.target.value)}>
          <option value="">{t('origin.all')}</option>
          <option value="local">{t('origin.here')}</option>
          <option value="remote">{t('origin.other')}</option>
          <option value="unknown">{t('origin.unconfirmed')}</option>
        </select>
        <input type="date" lang={lang} value={day} onChange={(e) => setDay(e.target.value)} aria-label={t('history.day')} title={day ? fmtDay(day, true) : t('history.day')} />
        {loading && <span className="muted small">{t('common.loadingInline')}</span>}
      </div>
      {rows.length === 0 ? (!loading && (
        <p className="muted small pad" role="status">{t(hasFilters ? 'history.emptyFiltered' : 'history.empty')}</p>
      )) : (
        <table>
          <thead>
            <tr>
              <th>{t('history.activity')}</th><th>{t('history.computer')}</th><th>{t('nav.agent')}</th><th>{t('history.projectTitle')}</th><th>{t('history.model')}</th>
              <th className="num">{t('history.initial')}</th><th className="num">{t('history.peak')}</th><th className="num">{t('history.output')}</th>
              {hasComp && <th className="num" title={t('history.compactions')}>{t('history.compactionsShort')}</th>}<th className="num">{t('history.eventsShort')}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((s) => {
              const proj = projectName(s.project)
              const fullTitle = s.display_title ? `${proj} · ${s.display_title}` : proj
              const peakPct = contextPct(s.peak_context, s.max_context_tokens)
              return (
                <tr key={s.session_key} className={live && fresh.has(s.session_key) ? 'hfresh' : undefined} onClick={() => onOpen(s.session_key)}>
                  <td className="hdate" title={clock(s.last_at)}>{clockShort(s.last_at)}</td>
                  <td><OriginBadge origin={s.origin} /> <HarnessBadges session={s} /></td>
                  <td><span className="ptag" style={{ '--c': providerColor(s.profile) } as CSSProperties}>{s.agent_label}</span></td>
                  <td className="ellipsis htitle" title={fullTitle}>{(s.agent_kind === 'subagent' || s.link_kind === 'subagent' || agents.some((a) => a.thread_id === s.t3_thread_id && a.relation === 'subagent')) && <SubagentMark parent={agents.find((a) => a.thread_id === s.t3_thread_id)?.parent_title || rows.find((p) => p.session_key === s.parent_session_key)?.display_title} parentKey={s.parent_session_key} />} <span className="hproj">{proj}</span>{s.display_title ? <> · {s.display_title}</> : null}</td>
                  <td className="mono small" title={s.model ?? undefined}>{shortModel(s.model)}</td>
                  <td className="num">{fmtTokens(s.initial_context)}</td>
                  <td className="num" style={{ color: contextColor(peakPct) }}
                    title={s.max_context_tokens ? `${fmtTokens(s.peak_context)} / ${fmtTokens(s.max_context_tokens)}` : undefined}>
                    {fmtTokens(s.peak_context)}
                    {peakPct != null && <small className="muted"> ({peakPct}%)</small>}
                  </td>
                  <td className="num">{fmtTokens(s.output_tokens)}</td>
                  {hasComp && <td className="num">{s.compactions || ''}</td>}
                  <td className="num">{fmtInt(s.event_count)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
      </section>
    </div>
  )
}
