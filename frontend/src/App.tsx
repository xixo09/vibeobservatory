import { Component, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ErrorInfo, ReactNode } from 'react'
import '@xyflow/react/dist/style.css'
import { ResourceMap } from './components/ResourceMap'
import { ActivityStrip } from './components/ActivityStrip'
import type { TimeRange } from './components/ActivityStrip'
import { api } from './api'
import { setProfileColors, setStateFiles } from './categories'
import { fleetGraph, focusGraph, openGraphNode } from './graph'
import { t, useLang } from './i18n'
import { Icon } from './icons'
import type { ActivityResponse, AgentsResponse } from './types'
import { AlertsButton } from './components/AlertsButton'
import { AgentView } from './components/AgentView'
import { FleetView } from './components/FleetView'
import { FleetEmpty } from './components/FleetEmpty'
import type { UiConfig } from './components/FleetView'
import { SettingsPage, SetupWizard } from './components/SettingsView'
import { LangSwitch } from './components/LangSwitch'
import { ThemeSwitch } from './components/ThemeSwitch'
import { LiveButton } from './components/LiveButton'
import { Palette } from './components/Palette'
import { SessionsView } from './components/SessionsView'
import { Sidebar } from './components/Sidebar'
import { StatsView } from './components/StatsView'
import { projectName } from './project'
import { go, useRoute } from './route'
import { useAlerts } from './status'
import { useObservatory } from './useObservatory'


const ACTIVITY_MS = 15_000
const MAP_MS = 5_000

/**
 * Map page: topology on demand from /api/map (fleet, or one thread and its descendants), refreshed every few
 * seconds and when the fleet poll changes; a dragged stretch of the activity strip freezes it on that stretch.
 */
function MapPage({ data, now, minutes, threadId }: { data: AgentsResponse; now: number; minutes: number; threadId: string }) {
  // A frozen stretch belongs to one window and thread: changing either drops it.
  const rangeOwner = `${minutes}|${threadId}`
  const [frozen, setFrozen] = useState<{ owner: string; range: TimeRange | null }>({ owner: rangeOwner, range: null })
  const range = frozen.owner === rangeOwner ? frozen.range : null
  const setRange = useCallback((r: TimeRange | null) => setFrozen({ owner: rangeOwner, range: r }), [rangeOwner])
  const [map, setMap] = useState<AgentsResponse | null>(null)
  const [activity, setActivity] = useState<ActivityResponse | null>(null)
  const tick = data.now.slice(0, 18)  // the fleet poll changed (≈ every 4 s or on events)

  useEffect(() => {
    let off = false
    const load = () => api.map(minutes, { range, thread: threadId || null }).then((d) => { if (!off) setMap(d) }).catch(() => { /* keep the last map */ })
    load()
    if (range) return () => { off = true }
    const t = setInterval(load, MAP_MS)
    return () => { off = true; clearInterval(t) }
  }, [minutes, range, threadId, tick])
  const source = map ?? data
  const agents = useMemo(() => (threadId ? focusGraph(source, threadId, now) : fleetGraph(source, now)), [source, threadId, now])
  const keys = useMemo(() => [...new Set(agents.flatMap((a) => [a.sessionKey, ...(a.batch ?? []).map((c) => c.session_key), ...(a.thread?.children ?? []).map((c) => c.session_key)])
    .filter((k): k is string => !!k))].sort().join('\n'), [agents])
  useEffect(() => {
    let off = false
    const load = () => api.activity(minutes, keys ? keys.split('\n') : []).then((a) => { if (!off) setActivity(a) }).catch(() => { /* next tick */ })
    load()
    const t = setInterval(load, ACTIVITY_MS)
    return () => { off = true; clearInterval(t) }
  }, [minutes, keys])
  const options = useMemo(() => {
    const kids = new Set(data.agents.flatMap((a) => a.children.map((c) => c.thread_id).filter(Boolean)))
    return data.agents.filter((a) => !a.snoozed && !kids.has(a.thread_id) && !(a.parent_thread && data.agents.some((p) => p.thread_id === a.parent_thread)))
      .map((a) => ({ id: a.thread_id, title: `${a.title} · ${a.project}` }))
      .concat(data.outside.map((s) => ({ id: `s:${s.session_key}`, title: `${s.display_title || s.agent_label} · ${projectName(s.project)}` })))
  }, [data])
  const focus = { value: threadId, options, onChange: (id: string) => go({ view: 'map', threadId: id || undefined }) }

  if (agents.length === 0 && !threadId) return <FleetEmpty data={source} />
  if (agents.length === 0) return <p className="muted pad">{t('app.mapThreadGone')} <a className="link" href="#/map">{t('app.seeFleet')}</a></p>
  return (
    <ResourceMap page focus={focus} agents={agents} now={now} onOpen={openGraphNode}
      footer={<ActivityStrip activity={activity} range={range} onRange={setRange} />} />
  )
}

const WINDOW_KEY = 'observatory.minutes'

function readMinutes(): number {
  try { return Number(localStorage.getItem(WINDOW_KEY)) || 30 } catch { return 30 }
}

/** Prevents a view-level render error from blanking the whole shell. */
class ViewBoundary extends Component<{ resetKey: string; children: ReactNode }, { err: string | null; key: string }> {
  state: { err: string | null; key: string } = { err: null, key: this.props.resetKey }
  static getDerivedStateFromError(error: Error) {
    return { err: error?.message || t('app.renderError') }
  }
  /** Moving to another view clears the error. */
  static getDerivedStateFromProps(props: { resetKey: string }, state: { err: string | null; key: string }) {
    return props.resetKey === state.key ? null : { err: null, key: props.resetKey }
  }
  componentDidCatch(_error: Error, _info: ErrorInfo) { /* surfaced in UI */ }
  render() {
    if (this.state.err) {
      return (
        <div className="page">
          <section className="panel">
            <p className="pad">{t('app.viewFailed', { error: this.state.err })} <a className="link" href="#/">{t('app.viewFailedLink')}</a>.</p>
          </section>
        </div>
      )
    }
    return this.props.children
  }
}

export default function App() {
  useLang()  // a language change re-renders the whole tree
  const route = useRoute()
  const [minutes, setMinutesState] = useState(readMinutes)
  const [palette, setPalette] = useState(false)
  const obs = useObservatory(minutes)
  const alerts = useAlerts(obs.data?.agents, obs.data?.outside)
  const importing = obs.status && obs.status.phase !== 'live'
  const [ui, setUi] = useState<UiConfig>({ secretsVisible: true, hasVault: false, hasState: false })
  const [setup, setSetup] = useState(false)
  const [configTick, setConfigTick] = useState(0)

  useEffect(() => {
    api.config().then((c) => {
      setProfileColors(c.profiles)
      setStateFiles(c.state_files)
      setUi({ secretsVisible: c.secrets_visible, hasVault: !!c.has_vault, hasState: !!c.state_files?.length })
      if (!c.config_file) setSetup(true)  // first run: no config.json yet
    }).catch(() => { /* defaults */ })
  }, [configTick])
  // Leaving Settings or the wizard reloads the visibility flags (vault, secrets) once the collector applied them.
  useEffect(() => {
    if (route.view === 'settings' || route.view === 'setup') return
    const t = setTimeout(() => setConfigTick((n) => n + 1), 300)
    return () => clearTimeout(t)
  }, [route.view])

  // Each page starts at its top (the scroll container is shared by every view).
  const contentRef = useRef<HTMLElement>(null)
  const routeKey = JSON.stringify(route)
  useEffect(() => { contentRef.current?.scrollTo({ top: 0 }) }, [routeKey])

  const setMinutes = (m: number) => {
    setMinutesState(m)
    try { localStorage.setItem(WINDOW_KEY, String(m)) } catch { /* storage blocked */ }
  }

  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setPalette((p) => !p) }
    }
    window.addEventListener('keydown', on)
    return () => window.removeEventListener('keydown', on)
  }, [])

  const data = obs.data
  const thread = route.view === 'agent' ? data?.agents.find((a) => a.thread_id === route.threadId) ?? null : null
  const sessionKey = route.view === 'agent' ? thread?.session?.session_key ?? null : route.view === 'session' ? route.key : null

  const overlays = <>
    <div className="toasts">
      {alerts.toasts.map((toast) => (
        <div key={toast.id} className="toast" style={{ borderColor: toast.color }}
          onClick={() => { go({ view: 'agent', threadId: toast.threadId }); alerts.dismiss(toast.id) }}>
          <span className="sdot" style={{ background: toast.color }} />
          <span><b>{toast.title}</b><small>{toast.text}</small></span>
        </div>
      ))}
    </div>
    {palette && <Palette agents={data?.agents ?? []} onClose={() => setPalette(false)} />}
  </>

  if (route.view === 'map') {
    return (
      <div className="mapshell">
        <header className="topbar">
          <a className="pill-btn" href="#/"><Icon name="arrowLeft" size={13} /> {t('nav.fleet')}</a>
          <span className="spacer" />
          <label className="tb-item" title={t('app.windowMapTitle')}>
            {t('app.window')}
            <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              <option value={5}>5 min</option>
              <option value={30}>30 min</option>
              <option value={120}>2 h</option>
              <option value={720}>12 h</option>
            </select>
          </label>
          <ThemeSwitch />
          <AlertsButton alerts={alerts} />
          <LangSwitch />
          <LiveButton obs={obs} ui={ui} />
        </header>
        {!data ? <p className="muted pad">{t('common.loading')}</p>
          : <MapPage data={data} now={obs.now} minutes={minutes} threadId={route.threadId ?? ''} />}
        {overlays}
      </div>
    )
  }

  return (
    <div className="shell">
      <Sidebar projects={data?.projects} agents={data?.agents ?? []} outside={data?.outside ?? []} route={route} now={obs.now} onSearch={() => setPalette(true)} />
      <div className="main">
        <header className="topbar">
          {route.view === 'fleet' && <h1 className="tb-title">{t('fleet.title')}</h1>}
          <span className="spacer" />
          {route.view === 'fleet' && <a className="pill-btn" href="#/map"><Icon name="map" size={14} /> {t('fleet.openMap')}</a>}
          {importing && obs.status && <span className="tb-item">{t('app.importing', { done: obs.status.files_done, total: obs.status.files_total })}</span>}
          {obs.clientMode !== 'clear' && <span className="tb-item" title={t('app.clientsHiddenTitle')}>{t('app.clientsHidden')}</span>}
          {(route.view === 'fleet' || route.view === 'agent' || route.view === 'session') && (
            <label className="tb-item" title={t('app.windowTitle')}>
              {t('app.window')}
              <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
                <option value={5}>5 min</option>
                <option value={30}>30 min</option>
                <option value={120}>2 h</option>
                <option value={720}>12 h</option>
              </select>
            </label>
          )}
          <ThemeSwitch />
          <AlertsButton alerts={alerts} />
          <LangSwitch />
          <LiveButton obs={obs} ui={ui} />
        </header>

        <main className="content" ref={contentRef}>
          <ViewBoundary resetKey={routeKey}>
            {!data && <p className="muted pad">{t('common.loading')}</p>}
            {data && route.view === 'fleet' && <FleetView data={data} now={obs.now} ui={ui} />}
            {route.view === 'settings' && <SettingsPage />}
            {data && route.view === 'history' && <SessionsView agents={data.agents} live={!!route.live} tick={data.now} onOpen={(k) => go({ view: 'session', key: k })} />}
            {data && route.view === 'stats' && <StatsView section={route.section} now={obs.now} />}
            {data && (route.view === 'agent' || route.view === 'session') && (
              route.view === 'agent' && !thread ? (
                <div className="page">
                  <section className="panel"><p className="pad">{t('app.threadGone')} <a href="#/">{t('app.backToFleet')}</a></p></section>
                </div>
              ) : (
                <AgentView key={route.view === 'agent' ? route.threadId : route.key} thread={thread} sessionKey={sessionKey}
                  data={data} feed={obs.feed} touched={obs.touched} now={obs.now} />
              )
            )}
          </ViewBoundary>
        </main>
      </div>

      {overlays}
      {(setup || route.view === 'setup') && <SetupWizard firstRun={setup} onDone={() => { setSetup(false); setConfigTick((n) => n + 1) }} />}
    </div>
  )
}
