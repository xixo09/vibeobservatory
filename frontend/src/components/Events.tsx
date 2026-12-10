import { useState } from 'react'
import { commandText, isLongTarget } from '../activity'
import { fmtTokens, shortTarget } from '../api'
import { cat, kindLabel } from '../categories'
import { ago, clock, t } from '../i18n'
import type { ObsEvent } from '../types'
import { Icon } from '../icons'

function alsoOf(e: ObsEvent): string[] {
  const a = (e.detail as { also?: unknown } | null | undefined)?.also
  return Array.isArray(a) ? (a as string[]) : []
}

export function CatIcon({ c }: { c: string }) {
  const info = cat(c)
  return <span className="evicon" style={{ background: `color-mix(in srgb, ${info.color} 12.157%, transparent)`, color: info.color, borderColor: `color-mix(in srgb, ${info.color} 26.667%, transparent)` }}><Icon name={info.icon} size={12} /></span>
}

/** What a list shows for an event: a plain phrase for commands, the first line of long texts, else the short target. */
function eventText(e: ObsEvent): { text: string; plain: boolean; fold: boolean } {
  if (e.kind === 'shell') return { text: commandText(e), plain: true, fold: !!e.target }
  if (isLongTarget(e)) {
    const first = (e.target ?? '').trim().split(/\r?\n/)[0]
    return { text: first.length > 100 ? `${first.slice(0, 98)}…` : first, plain: false, fold: true }
  }
  return { text: shortTarget(e.target) || kindLabel(e.kind), plain: false, fold: false }
}

/** Keyboard-accessible toggle that reveals the full command or text under the line. */
function FoldButton({ e, open, onToggle }: { e: ObsEvent; open: boolean; onToggle: () => void }) {
  const label = t(e.kind === 'shell' ? (open ? 'cmd.hide' : 'cmd.show') : (open ? 'cmd.hideText' : 'cmd.showText'))
  return (
    <button type="button" className="evfold" aria-expanded={open} aria-label={label} title={label}
      onClick={(ev) => { ev.stopPropagation(); onToggle() }}>
      <Icon name={open ? 'chevronDown' : 'chevronRight'} size={12} />
    </button>
  )
}

export function EventLine({ e, now, who }: { e: ObsEvent; now: number; who?: string }) {
  const [open, setOpen] = useState(false)
  const c = cat(e.category)
  const also = alsoOf(e)
  const shown = eventText(e)
  return (
    <div className="evitem">
      <div className="evline" title={`${kindLabel(e.kind)} · ${e.tool ?? ''}\n${(e.target ?? '').slice(0, 400)}`}>
        <CatIcon c={e.category} />
        <span className="evcat" style={{ color: c.color }}>
          {c.label}
          {also.map((x) => <span key={x} className="also" style={{ color: cat(x).color }}>+{cat(x).label}</span>)}
        </span>
        {who && <span className="evwho">{who}</span>}
        <span className={`evtarget ${shown.plain ? 'plain' : ''}`}>
          {shown.text}
          {shown.fold && <FoldButton e={e} open={open} onToggle={() => setOpen(!open)} />}
        </span>
        {e.evidence === 'inferred' && <span className="badge inferred" title={t('event.inferredTitle')}>{t('event.inferredShort')}</span>}
        {e.is_error ? <span className="badge err">{t('common.error')}</span> : null}
        <span className="evtime">{ago(e.ts, now)}</span>
      </div>
      {open && <pre className="evfull">{e.target}</pre>}
    </div>
  )
}

export function TimelineRow({ e }: { e: ObsEvent }) {
  const [open, setOpen] = useState(false)
  const also = alsoOf(e)
  const shown = eventText(e)
  return (
    <div className="tl-item">
      <div className="tl-row">
        <span className="tl-time">{clock(e.ts)}</span>
        <CatIcon c={e.category} />
        <span className="tl-kind">{kindLabel(e.kind)}</span>
        <span className={`tl-target ${shown.plain ? 'plain' : ''}`} title={(e.target ?? '').slice(0, 400)}>
          {shown.text}
          {shown.fold && <FoldButton e={e} open={open} onToggle={() => setOpen(!open)} />}
        </span>
        <span className="tl-meta">
          {also.map((x) => <span key={x} className="badge" style={{ color: cat(x).color }}>+{cat(x).label}</span>)}
          {e.evidence === 'inferred' && <span className="badge inferred">{t('common.inferred')}</span>}
          {e.is_error ? <span className="badge err">{t('common.error')}</span> : null}
          {e.result_chars ? <span className="muted small">~{fmtTokens(Math.round(e.result_chars / 4))} tok</span> : null}
          {e.est_tokens ? <span className="muted small">~{fmtTokens(e.est_tokens)} tok</span> : null}
        </span>
      </div>
      {open && <pre className="evfull tl-full">{e.target}</pre>}
    </div>
  )
}
