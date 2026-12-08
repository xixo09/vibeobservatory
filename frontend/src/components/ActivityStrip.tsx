import { useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent } from 'react'
import type { ActivityResponse } from '../types'
import { OPS } from '../categories'
import { clockTime, t, tn } from '../i18n'

export interface TimeRange { since: string; until: string }

const SERIES = [
  { key: 'read', color: OPS.read.color },
  { key: 'run', color: OPS.run.color },
  { key: 'write', color: OPS.write.color },
] as const

const hhmm = (ts: string) => clockTime(ts)

/** Activity of the agents on the map over the window. Drag to show only a stretch of time on the map. */
export function ActivityStrip({ activity, range, onRange }: {
  activity: ActivityResponse | null; range: TimeRange | null; onRange: (r: TimeRange | null) => void
}) {
  const box = useRef<HTMLDivElement>(null)
  const [drag, setDrag] = useState<{ a: number; b: number } | null>(null)
  if (!activity) return <div className="astrip muted small">{t('strip.loading')}</div>
  const bs = activity.buckets
  const n = bs.length
  const max = Math.max(1, ...bs.map((b) => b.read + b.run + b.write))
  const t0 = Date.parse(activity.start)
  const stepMs = activity.step * 1000
  const at = (i: number) => new Date(t0 + i * stepMs).toISOString()
  const index = (e: ReactPointerEvent) => {
    const r = box.current!.getBoundingClientRect()
    return Math.min(n - 1, Math.max(0, Math.floor(((e.clientX - r.left) / r.width) * n)))
  }
  // Selection shown: the drag in progress, or the active range mapped back onto the buckets.
  const sel = drag
    ? { a: Math.min(drag.a, drag.b), b: Math.max(drag.a, drag.b) }
    : range
      ? { a: Math.max(0, Math.floor((Date.parse(range.since) - t0) / stepMs)), b: Math.min(n - 1, Math.ceil((Date.parse(range.until) - t0) / stepMs) - 1) }
      : null
  const total = bs.reduce((s, b) => s + b.read + b.run + b.write, 0)
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => hhmm(new Date(t0 + f * n * stepMs).toISOString()))

  return (
    <div className="astrip">
      <div className="astrip-head">
        <strong>{t('strip.title')}</strong>
        <span className="muted small">{tn('strip.actions', total)} · {hhmm(activity.start)}–{hhmm(activity.end)}</span>
        <span className="spacer" />
        {range
          ? <><span className="astrip-range">{t('strip.range', { since: hhmm(range.since), until: hhmm(range.until) })}</span>
            <button className="pill-btn" onClick={() => onRange(null)}>{t('strip.backToLive')}</button></>
          : <span className="muted small">{t('strip.hint')}</span>}
      </div>
      <div
        ref={box}
        className="astrip-bars"
        role="slider"
        aria-label={t('strip.sliderLabel')}
        aria-valuetext={range ? t('strip.rangeValue', { since: hhmm(range.since), until: hhmm(range.until) }) : t('strip.wholeWindow')}
        tabIndex={0}
        onKeyDown={(e) => { if (e.key === 'Escape') onRange(null) }}
        onPointerDown={(e) => { box.current!.setPointerCapture(e.pointerId); const i = index(e); setDrag({ a: i, b: i }) }}
        onPointerMove={(e) => { if (drag) setDrag({ ...drag, b: index(e) }) }}
        onPointerUp={() => {
          if (!drag) return
          const a = Math.min(drag.a, drag.b)
          const b = Math.max(drag.a, drag.b)
          setDrag(null)
          // A plain click (one bucket) still selects it: a short, deliberate stretch.
          onRange({ since: at(a), until: at(b + 1) })
        }}
      >
        <svg viewBox={`0 0 ${n} 100`} preserveAspectRatio="none" aria-hidden>
          {sel && <rect x={sel.a} y={0} width={sel.b - sel.a + 1} height={100} className="astrip-sel" />}
          {bs.map((b, i) => {
            let y = 100
            const dim = sel && (i < sel.a || i > sel.b)
            return (
              <g key={i}>
                {SERIES.map((s) => {
                  const v = b[s.key]
                  if (!v) return null
                  const h = (v / max) * 86
                  y -= h
                  return <rect key={s.key} x={i + 0.12} y={y} width={0.76} height={h} fill={s.color} opacity={dim ? 0.3 : 0.85} />
                })}
                {b.err > 0 && (
                  <rect x={i + 0.12} y={Math.max(2, y - 9)} width={0.76} height={6} fill={OPS.error.color} opacity={dim ? 0.35 : 0.95} />
                )}
              </g>
            )
          })}
        </svg>
      </div>
      <div className="astrip-axis" aria-hidden>
        {ticks.map((tick, idx) => <span key={idx}>{tick}</span>)}
      </div>
    </div>
  )
}
