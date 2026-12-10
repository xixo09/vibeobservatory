import { fmtTokens, niceMax } from '../api'
import { clock, clockTime, t } from '../i18n'
import type { ObsEvent, UsageRow } from '../types'

/** Context size per model request, with compaction markers. Plain SVG, no chart library. */
export function ContextChart({ usage, events, maxContext }: { usage: UsageRow[]; events: ObsEvent[]; maxContext?: number | null }) {
  if (usage.length < 2) return <div className="muted small">{t('chart.tooFew')}</div>
  const W = 1200, H = 205, PL = 52, PR = 20, PT = 18, PB = 28
  const innerW = W - PL - PR
  const innerH = H - PT - PB
  const t0 = Date.parse(usage[0].ts), t1 = Date.parse(usage[usage.length - 1].ts) || t0 + 1
  const span = Math.max(1, t1 - t0)
  const peak = Math.max(...usage.map((u) => u.context_tokens), 1)
  const showLimit = !!maxContext && maxContext > 0 && peak >= maxContext * 0.4
  const max = niceMax(showLimit ? Math.max(peak, maxContext!) : peak, 4)
  const x = (ts: string) => PL + ((Date.parse(ts) - t0) / span) * innerW
  const y = (v: number) => PT + innerH - (v / max) * innerH
  const path = usage.map((u, i) => `${i ? 'L' : 'M'}${x(u.ts).toFixed(1)},${y(u.context_tokens).toFixed(1)}`).join(' ')
  const area = `${path} L${x(usage[usage.length - 1].ts).toFixed(1)},${PT + innerH} L${x(usage[0].ts).toFixed(1)},${PT + innerH} Z`
  const compactions = events.filter((e) => e.kind === 'compaction')
  const xTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => ({
    x: PL + f * innerW,
    label: clockTime(new Date(t0 + f * span).toISOString()),
    anchor: f === 0 ? 'start' : f === 1 ? 'end' : 'middle' as 'start' | 'middle' | 'end',
  }))
  return (
    <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={t('chart.label')}>
      <defs>
        <linearGradient id="ctxfill" x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor="var(--data-context)" stopOpacity="0.35" />
          <stop offset="100%" stopColor="var(--data-context)" stopOpacity="0" />
        </linearGradient>
      </defs>
      <line x1={PL} x2={W - PR} y1={PT + innerH} y2={PT + innerH} stroke="var(--line-a20)" />
      {[0.25, 0.5, 0.75, 1].map((f) => (
        <g key={f}>
          <line x1={PL} x2={W - PR} y1={y(max * f)} y2={y(max * f)} stroke="var(--line-a12)" />
          <text x={PL - 8} y={y(max * f) + 3} textAnchor="end" fontSize="11" fill="var(--muted)">{fmtTokens(max * f)}</text>
        </g>
      ))}
      {showLimit && maxContext && (
        <g>
          <line x1={PL} x2={W - PR} y1={y(maxContext * 0.75)} y2={y(maxContext * 0.75)} stroke="var(--warning-a35)" strokeDasharray="4 4" />
          <line x1={PL} x2={W - PR} y1={y(maxContext)} y2={y(maxContext)} stroke="var(--error-a50)" strokeDasharray="5 3" />
          <text x={W - PR - 4} y={y(maxContext) - 4} textAnchor="end" fontSize="11" fill="var(--data-error)">{t('chart.limit', { n: fmtTokens(maxContext) })}</text>
        </g>
      )}
      <path d={area} fill="url(#ctxfill)" />
      <path d={path} fill="none" stroke="var(--data-context)" strokeWidth="1.8" />
      {usage.map((u, i) => (
        <circle key={i} cx={x(u.ts)} cy={y(u.context_tokens)} r={4.5} fill="var(--data-context)" fillOpacity={0} stroke="none">
          <title>{`${clock(u.ts)} · ${fmtTokens(u.context_tokens)}${maxContext ? ` (${Math.round((u.context_tokens / maxContext) * 100)}%)` : ''}`}</title>
        </circle>
      ))}
      {compactions.map((c) => (
        <g key={c.id}>
          <line x1={x(c.ts)} x2={x(c.ts)} y1={PT - 6} y2={PT + innerH} stroke="var(--data-warning)" strokeDasharray="3 3" />
          <text x={x(c.ts) + 3} y={PT} fontSize="11" fill="var(--data-warning)">{t('chart.compaction')}</text>
        </g>
      ))}
      {xTicks.map((tick, i) => (
        <text key={i} x={tick.x} y={H - 8} textAnchor={tick.anchor} fontSize="10.5" fill="var(--muted)">{tick.label}</text>
      ))}
    </svg>
  )
}
