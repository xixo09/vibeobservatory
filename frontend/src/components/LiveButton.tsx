import { useEffect, useId, useRef, useState } from 'react'
import { describe } from '../activity'
import { t, tn } from '../i18n'
import { Icon } from '../icons'
import { href } from '../route'
import type { ObservatoryState } from '../useObservatory'
import type { UiConfig } from './FleetView'
import { FeedFilterChips, LiveFeed } from './LiveFeed'
import type { FeedFilter } from './LiveFeed'

type Health = 'ok' | 'warn' | 'off'

/** "Live" only when the page really has fresh data, not merely an open socket. */
function liveness(obs: ObservatoryState): { health: Health; text: string } {
  const dataAge = obs.lastOk ? Math.round((obs.now - obs.lastOk) / 1000) : null
  const cycleAge = obs.status?.cycle_age ?? null
  if (dataAge == null || dataAge > 15) return { health: 'off', text: dataAge == null ? t('live.offline') : t('live.noData', { n: dataAge }) }
  if (obs.status?.phase === 'live' && cycleAge != null && cycleAge > 30) return { health: 'warn', text: t('live.stopped', { n: Math.round(cycleAge) }) }
  if (!obs.connected) return { health: 'warn', text: t('live.polling') }
  return { health: 'ok', text: t('live.ok') }
}

/** Short summary of what the fleet is doing now: the latest working thread, plus how many work. */
function nowSummary(obs: ObservatoryState): string {
  const agents = obs.data?.agents ?? []
  const kids = new Set(agents.flatMap((a) => a.children.map((c) => c.thread_id).filter(Boolean)))
  const open = agents.filter((a) => !a.snoozed && !kids.has(a.thread_id))  // same threads the Fleet KPI counts
  const working = open.filter((a) => a.status === 'working')
  if (working.length === 0) return open.some((a) => a.status === 'approval') ? t('alert.approval') : t('live.quiet')
  const latest = [...working].sort((x, y) => (y.session?.last_at ?? '').localeCompare(x.session?.last_at ?? ''))[0]
  const what = describe(latest.session?.recent?.[0], latest.children)
  return working.length > 1 ? `${tn('live.working', working.length)} · ${what}` : what
}

/**
 * Header button on every page: connection state plus a one-line summary of the current work (fixed width, so the
 * header never jumps). It opens a popover with the live activity, its filters and a link to the live History.
 * Closes with Esc, a click outside or the button itself; focus moves into the panel and back to the button.
 */
export function LiveButton({ obs, ui }: { obs: ObservatoryState; ui: UiConfig }) {
  const [open, setOpen] = useState(false)
  const [filter, setFilter] = useState<FeedFilter>('all')
  const wrap = useRef<HTMLDivElement>(null)
  const btn = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const id = useId()
  const { health, text } = liveness(obs)
  const summary = health === 'ok' ? nowSummary(obs) : text
  const err = obs.status?.last_error

  useEffect(() => {
    if (!open) return
    panel.current?.focus()
    const onDown = (e: MouseEvent) => { if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false) }
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.stopPropagation()
      setOpen(false)
      btn.current?.focus()
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [open])

  const close = () => setOpen(false)
  /** On phones the panel is fixed to the viewport, right below the button (the header wraps there). */
  const toggle = () => {
    const r = btn.current?.getBoundingClientRect()
    if (r) wrap.current?.style.setProperty('--pop-top', `${Math.round(r.bottom + 8)}px`)
    setOpen((o) => !o)
  }
  const label = `${text} · ${summary}`
  return (
    <div className="livewrap live-slot" ref={wrap}>
      <button ref={btn} type="button" className={`livebtn ${health}`} aria-expanded={open} aria-controls={open ? id : undefined}
        aria-haspopup="dialog" title={err ? `${label}\n${t('live.lastError', { error: err })}` : label}
        aria-label={t('live.buttonLabel', { state: text, now: summary })} onClick={toggle}>
        <i className={health === 'ok' ? 'beat' : ''} />
        <b>{health === 'ok' ? t('live.ok') : t(health === 'off' ? 'live.short.off' : 'live.short.warn')}</b>
        <span className="livebtn-now">{summary}</span>
        <Icon name="chevronDown" size={12} className="livebtn-chev" />
      </button>
      {open && obs.data && (
        <div ref={panel} id={id} className="livepop" role="dialog" aria-label={t('live.panelTitle')} tabIndex={-1}>
          <header>
            <strong>{t('live.panelTitle')}</strong>
            <FeedFilterChips ui={ui} filter={filter} onFilter={setFilter} />
          </header>
          {health !== 'ok' && <p className={`livepop-state ${health}`}>{text}</p>}
          <LiveFeed data={obs.data} feed={obs.feed} now={obs.now} filter={filter} onNavigate={close} />
          <footer>
            <a className="link" href={href({ view: 'history', live: true })} onClick={close}>{t('live.toHistory')} <Icon name="arrowRight" size={12} /></a>
          </footer>
        </div>
      )}
    </div>
  )
}
