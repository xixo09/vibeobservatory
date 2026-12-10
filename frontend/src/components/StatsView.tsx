import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties, KeyboardEvent } from 'react'
import { api, fmtPct, fmtTokens, niceMax } from '../api'
import { cat, providerColor } from '../categories'
import { rateParts, setCurrency, useCurrency } from '../currency'
import type { Currency } from '../currency'
import { fmtDay, fmtDayLong, fmtInt, fmtMoney, fmtMonth, t, tn } from '../i18n'
import { projectName } from '../project'
import { href } from '../route'
import type { FxRate, ModelCost, StatsBucket, StatsBucketKind, StatsModelRow, StatsResponse } from '../types'
import { Kpi, Panel } from './FleetView'
import { ProjectMonogram } from './ProjectHeader'
import { Icon } from '../icons'
import { useQuota } from '../useQuota'
import { QuotaDetail } from './Quota'

type Metric = 'output_tokens' | 'input_total' | 'responses'

/** Error state of a reply without totals; translated when shown. */
const INCOMPLETE = 'incomplete'

/** Period buttons: they set the range of the whole page (KPIs, chart, cost and tables); the quota is always current. */
type Period = '7' | '30' | '90' | 'all'
const PERIODS: Period[] = ['7', '30', '90', 'all']
const PERIOD_KEY = 'vibeobservatory.statsPeriod'

function initialPeriod(): Period {
  try {
    const saved = localStorage.getItem(PERIOD_KEY) as Period | null
    if (saved && PERIODS.includes(saved)) return saved
  } catch { /* storage blocked: default period */ }
  return '30'
}

function savePeriod(p: Period): void {
  try { localStorage.setItem(PERIOD_KEY, p) } catch { /* storage blocked: only for this page load */ }
}

/** Width of an element in CSS pixels, so SVG text can be drawn at its real size. */
function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null)
  const [width, setWidth] = useState(0)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    setWidth(el.clientWidth)
    const ro = new ResizeObserver((entries) => setWidth(Math.round(entries[0].contentRect.width)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  return [ref, width] as const
}

const cap = (s: string) => s.charAt(0).toLocaleUpperCase() + s.slice(1)

/** Exact range of a bucket for its tooltip. */
function bucketTitle(b: StatsBucket, kind: StatsBucketKind): string {
  if (kind === 'day') return cap(fmtDayLong(b.start))
  if (kind === 'month') return cap(fmtMonth(b.start, true))
  return t('stats.weekRange', { from: fmtDay(b.start), to: fmtDay(b.end, true) })
}

function bucketPartial(b: StatsBucket, kind: StatsBucketKind): string | null {
  if (!b.partial || kind === 'day') return null
  return t(kind === 'week' ? 'stats.partialWeek' : 'stats.partialMonth', { from: fmtDay(b.from), to: fmtDay(b.to, true) })
}

function bucketLabel(b: StatsBucket, kind: StatsBucketKind): string {
  return kind === 'month' ? fmtMonth(b.start) : fmtDay(b.start)
}

function TrendChart({ data, metric }: { data: StatsResponse; metric: Metric }) {
  const kind: StatsBucketKind = data.bucket ?? 'day'
  const { buckets, profiles, labels, cell, totals, maxV, hasData } = useMemo(() => {
    const buckets = data.buckets ?? []
    const profiles: string[] = []
    const labels = new Map<string, string>()
    for (const p of data.by_provider ?? []) {
      if (!profiles.includes(p.profile)) profiles.push(p.profile)
      labels.set(p.profile, p.label)
    }
    const cell = new Map<string, number>()
    const totals = new Map<string, number>()
    let hasData = false
    for (const r of data.series ?? []) {
      if (!profiles.includes(r.profile)) profiles.push(r.profile)
      const v = metric === 'input_total'
        ? r.input_tokens + r.cache_read_tokens + r.cache_write_tokens
        : metric === 'responses' ? r.responses : r.output_tokens
      if (v > 0) hasData = true
      cell.set(`${r.bucket}|${r.profile}`, (cell.get(`${r.bucket}|${r.profile}`) ?? 0) + v)
      totals.set(r.bucket, (totals.get(r.bucket) ?? 0) + v)
    }
    const maxV = niceMax(Math.max(1, ...totals.values()), 4)
    return { buckets, profiles, labels, cell, totals, maxV, hasData }
  }, [data, metric])
  const [wrapRef, width] = useWidth<HTMLDivElement>()
  const [active, setActive] = useState<number | null>(null)
  const fmt = (v: number) => (metric === 'responses' ? fmtInt(v) : fmtTokens(v))

  if (!hasData || buckets.length === 0) return <p className="muted small pad">{t('stats.noUsage')}</p>

  const W = Math.max(280, width || 900)
  const narrow = W < 560
  const H = narrow ? 200 : 230
  const PL = 46, PR = 6, PT = 12, PB = 26
  const innerW = W - PL - PR
  const innerH = H - PT - PB
  const n = buckets.length
  const step = innerW / n
  const barW = Math.max(2, Math.min(44, step * 0.7))
  const labelW = kind === 'month' ? 64 : 48
  const labelEvery = Math.max(1, Math.ceil(n / Math.max(1, Math.floor(innerW / labelW))))
  const anyPartial = buckets.some((b) => b.partial && kind !== 'day' && (totals.get(b.start) ?? 0) > 0)
  const cur = active != null ? buckets[active] : null

  const onKey = (e: KeyboardEvent<SVGSVGElement>) => {
    const last = n - 1
    const i = active ?? last
    const next = e.key === 'ArrowLeft' ? Math.max(0, i - 1) : e.key === 'ArrowRight' ? Math.min(last, i + 1)
      : e.key === 'Home' ? 0 : e.key === 'End' ? last : e.key === 'Escape' ? null : undefined
    if (next === undefined) return
    e.preventDefault()
    setActive(next)
  }

  return (
    <div className="stats-chart-wrap">
      <div className="trend" ref={wrapRef}>
        <svg className="chart" width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" tabIndex={0}
          aria-label={t('stats.chartLabel', { metric: t(`metric.${metric}`) })} aria-describedby="trend-tip"
          onKeyDown={onKey} onFocus={() => setActive((a) => a ?? n - 1)} onBlur={() => setActive(null)}
          onMouseLeave={() => setActive(null)}>
          <line x1={PL} x2={W - PR} y1={PT + innerH} y2={PT + innerH} stroke="var(--line-a20)" />
          {[0.25, 0.5, 0.75, 1].map((f) => {
            const y = PT + innerH * (1 - f)
            return (
              <g key={f}>
                <line x1={PL} x2={W - PR} y1={y} y2={y} stroke="var(--line-a12)" />
                <text x={PL - 6} y={y + 4} textAnchor="end" fontSize="11" fill="var(--data-chart-label)">{fmt(maxV * f)}</text>
              </g>
            )
          })}
          {buckets.map((b, idx) => {
            const cx = PL + idx * step + step / 2
            const x = cx - barW / 2
            const faded = b.partial && kind !== 'day'
            let acc = 0
            return (
              <g key={b.start} onMouseEnter={() => setActive(idx)}>
                <rect x={PL + idx * step} y={PT} width={step} height={innerH} fill={active === idx ? 'var(--line-a08)' : 'transparent'} />
                {profiles.map((prof) => {
                  const v = cell.get(`${b.start}|${prof}`) ?? 0
                  if (!v) return null
                  const h = (v / maxV) * innerH
                  const y = PT + innerH - acc - h
                  acc += h
                  return <rect key={prof} x={x} y={y} width={barW} height={Math.max(1, h)} rx={Math.min(2, barW / 3)}
                    fill={providerColor(prof)} opacity={faded ? 0.45 : 0.9} pointerEvents="none" />
                })}
                {idx % labelEvery === 0 && (
                  <text x={cx} y={H - 8} textAnchor="middle" fontSize="11" fill="var(--data-chart-label)" pointerEvents="none">{bucketLabel(b, kind)}</text>
                )}
              </g>
            )
          })}
        </svg>
        <div id="trend-tip" className={`trend-tip ${cur ? 'on' : ''}`} role="status" aria-live="polite"
          style={cur ? { left: Math.min(Math.max(0, PL + (active ?? 0) * step + step / 2 - 120), Math.max(0, W - 240)) } : undefined}>
          {cur && <>
            <b>{bucketTitle(cur, kind)}</b>
            {bucketPartial(cur, kind) && <span className="muted">{bucketPartial(cur, kind)}</span>}
            {(totals.get(cur.start) ?? 0) === 0 ? <span className="muted">{t('stats.noActivity')}</span> : <>
              {profiles.filter((p) => cell.get(`${cur.start}|${p}`)).map((p) => (
                <span key={p} className="tip-row"><i style={{ background: providerColor(p) }} />{labels.get(p) ?? p}<em>{fmt(cell.get(`${cur.start}|${p}`) ?? 0)}</em></span>
              ))}
              {profiles.filter((p) => cell.get(`${cur.start}|${p}`)).length > 1 && (
                <span className="tip-row total">{t('stats.total')}<em>{fmt(totals.get(cur.start) ?? 0)}</em></span>
              )}
            </>}
          </>}
        </div>
      </div>
      <div className="legend">
        {profiles.map((prof) => (
          <span key={prof}><i style={{ background: providerColor(prof) }} />{labels.get(prof) ?? prof}</span>
        ))}
      </div>
      <p className="muted small note">{t(`stats.per.${kind}`)}{anyPartial ? ` · ${t('stats.partialLegend')}` : ''}</p>
    </div>
  )
}

/** Amounts of the cost table in the chosen currency; euros divide the USD list prices by one rate for the period. */
function money(usd: number | null | undefined, currency: Currency, fx: FxRate | undefined): string {
  if (usd == null) return '—'
  return currency === 'EUR' && fx ? fmtMoney(usd / fx.usd_per_eur, 'EUR') : fmtMoney(usd, 'USD')
}

function costTitle(c: ModelCost, currency: Currency, fx: FxRate | undefined): string {
  const lines = [
    `${t('stats.input')}: ${money(c.input_tokens, currency, fx)}`, `${t('stats.cacheRead')}: ${money(c.cache_read_tokens, currency, fx)}`,
    `${t('stats.cacheWritten')}: ${money(c.cache_write_tokens, currency, fx)}`, `${t('stats.output')}: ${money(c.output_tokens, currency, fx)}`,
  ]
  if (currency === 'EUR' && fx) lines.push('', t('stats.rateTitle', rateParts(fx)))
  return lines.join('\n')
}

function CurrencySwitch({ fx }: { fx: FxRate | undefined }) {
  const currency = useCurrency()
  const options: [Currency, string][] = [['USD', '$'], ['EUR', '€']]
  return (
    <div className="seg cur-seg" role="group" aria-label={t('stats.currency')}>
      {options.map(([c, sym]) => (
        <button key={c} className={currency === c ? 'on' : ''} aria-pressed={currency === c} onClick={() => setCurrency(c)}
          title={c === 'EUR' && fx ? t('stats.rateTitle', rateParts(fx)) : 'US$'} aria-label={c === 'EUR' ? 'EUR' : 'USD'}>{sym}</button>
      ))}
    </div>
  )
}

/** Tokens per model and, when T3's rate file is there, the cost they would have at API list prices. */
function ModelsPanel({ rows, pricing, fx }: { rows: StatsModelRow[]; pricing: StatsResponse['pricing']; fx: FxRate | undefined }) {
  const priced = !!pricing?.available
  const chosen = useCurrency()
  const currency: Currency = fx ? chosen : 'USD'
  return (
    <Panel title={t('stats.byModel')} right={priced ? (
      <span className="cost-tools">
        <span className="est-badge" title={t('stats.estimateTitle')}>{t('stats.estimate')}</span>
        {fx && <CurrencySwitch fx={fx} />}
      </span>
    ) : undefined}>
      {rows.length === 0 ? <p className="muted small">{t('stats.noProviders')}</p> : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>{t('history.model')}</th>
                <th className="num">{t('metric.responses')}</th>
                <th className="num">{t('stats.input')}</th>
                <th className="num">{t('stats.cacheRead')}</th>
                <th className="num">{t('stats.cacheWritten')}</th>
                <th className="num">{t('stats.output')}</th>
                {priced && <th className="num">{t('stats.cost')}</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={`${r.provider}:${r.model}`} className="static-row">
                  <td><span className="ptag" style={{ '--c': providerColor(r.provider) } as CSSProperties}>{r.model ?? t('stats.noModel')}</span></td>
                  <td className="num">{fmtInt(r.responses)}</td>
                  <td className="num">{fmtTokens(r.input_tokens)}</td>
                  <td className="num">{fmtTokens(r.cache_read_tokens)}</td>
                  <td className="num">{r.cache_write_tokens ? fmtTokens(r.cache_write_tokens) : '—'}</td>
                  <td className="num">{fmtTokens(r.output_tokens)}</td>
                  {priced && (r.cost && r.cost.total != null
                    ? <td className="num" title={costTitle(r.cost, currency, fx)}>{money(r.cost.total, currency, fx)}</td>
                    : <td className="num muted">{t('stats.unpriced')}</td>)}
                </tr>
              ))}
            </tbody>
            {priced && (
              <tfoot>
                <tr className="static-row">
                  <td colSpan={6}>{t('stats.costTotal')}{pricing?.unpriced_models ? ` · ${tn('stats.unpricedCount', pricing.unpriced_models)}` : ''}</td>
                  <td className="num" title={currency === 'EUR' && fx ? t('stats.rateTitle', rateParts(fx)) : undefined}><b>{money(pricing?.total ?? 0, currency, fx)}</b></td>
                </tr>
              </tfoot>
            )}
          </table>
        </div>
      )}
      {priced && (
        <p className="muted small note">
          {t('stats.costNote', { date: pricing?.fetched_at_ms ? fmtDay(new Date(pricing.fetched_at_ms).toISOString(), true) : '—' })}
          {currency === 'EUR' && fx && ` ${t('stats.costNoteEur', rateParts(fx))}`}
        </p>
      )}
    </Panel>
  )
}

export function StatsView({ section, now }: { section?: 'quota'; now: number }) {
  const quota = useQuota()
  const scrolled = useRef(false)
  const [period, setPeriod] = useState<Period>(initialPeriod)
  const [origin, setOrigin] = useState('')
  const [metric, setMetric] = useState<Metric>('output_tokens')
  // The last answer stays on screen while a new period or origin loads; its error only shows for its own query.
  const statsKey = `${period}|${origin}`
  const [answer, setAnswer] = useState<{ key: string | null; data: StatsResponse | null; error: string | null }>(
    { key: null, data: null, error: null })
  const data = answer.data
  const loading = answer.key !== statsKey
  const error = loading ? null : answer.error

  useEffect(() => {
    let off = false
    const key = `${period}|${origin}`
    api.stats(period === 'all' ? 'all' : Number(period), origin)
      .then((r) => {
        if (off) return
        if (!r || !r.totals) setAnswer({ key, data: null, error: INCOMPLETE })
        else setAnswer({ key, data: r, error: null })
      })
      .catch((e) => { if (!off) setAnswer({ key, data: null, error: String(e) }) })
    return () => { off = true }
  }, [period, origin])

  // "More information" from the Fleet quota card: bring the quota section into view once it is there.
  useEffect(() => {
    if (section !== 'quota' || scrolled.current || !data || !quota) return
    scrolled.current = true
    requestAnimationFrame(() => document.getElementById('quota')?.closest('section')?.scrollIntoView({ block: 'start' }))
  }, [section, data, quota])

  const categories = data?.categories ?? []
  const byProject = data?.by_project ?? []
  const byProvider = data?.by_provider ?? []
  const maxCat = Math.max(1, ...categories.map((c) => c.n))
  const maxProj = Math.max(1, ...byProject.map((p) => p.output_tokens))
  const emptyHistory = !!data && !origin && data.totals.sessions === 0 && data.totals.events === 0 && data.totals.responses === 0

  return (
    <div className="page stats-page">
      <header className="page-head">
        <h1>{t('nav.stats')}</h1>
        <span className="spacer" />
        <div className="filters">
          {/* Always there (hidden when idle): the right-aligned buttons must not move under the pointer. */}
          <span className={`muted small stats-loading ${loading ? 'on' : ''}`} aria-hidden={!loading}>{t('common.loadingInline')}</span>
          <div className="seg period-seg" role="group" aria-label={t('stats.period')}>
            {PERIODS.map((p) => (
              <button key={p} className={period === p ? 'on' : ''} aria-pressed={period === p}
                title={p === 'all' ? t('stats.periodAllTitle') : undefined}
                onClick={() => { setPeriod(p); savePeriod(p) }}>
                {p === 'all' ? t('stats.periodAll') : t('stats.periodDays', { n: p })}
              </button>
            ))}
          </div>
          <select aria-label={t('stats.origin')} value={origin} onChange={(e) => setOrigin(e.target.value)}>
            <option value="">{t('origin.all')}</option>
            <option value="local">{t('origin.here')}</option>
            <option value="remote">{t('origin.other')}</option>
            <option value="unknown">{t('origin.unconfirmed')}</option>
          </select>
        </div>
      </header>

      {error && <p className="muted small">{t('stats.loadError', { error: error === INCOMPLETE ? t('stats.incomplete') : error })}</p>}
      {!data && !error && <p className="muted small pad">{t('stats.loading')}</p>}

      {data && (
        <>
          {emptyHistory && (
            <p className="notice" role="status">
              {t('stats.emptyHistory')} <a className="link" href={href({ view: 'settings' })}>{t('nav.settings')}</a>.
            </p>
          )}
          <div className="kpis">
            <Kpi label={t('stats.outputTokens')} value={fmtTokens(data.totals.output_tokens)}
              sub={data.totals.reasoning_tokens ? t('stats.inclReasoning', { n: fmtTokens(data.totals.reasoning_tokens) }) : tn('common.responses', data.totals.responses, { n: fmtInt(data.totals.responses) })} />
            <Kpi label={t('metric.input_total')} value={fmtTokens(data.totals.input_total)}
              sub={t('stats.inputSub', { fresh: fmtTokens(data.totals.input_tokens), cached: fmtTokens(data.totals.cache_read_tokens) })} />
            <Kpi label={t('stats.cacheHit')} value={fmtPct(data.totals.cache_hit_rate)}
              sub={data.totals.cache_write_tokens ? t('stats.cacheWrite', { n: fmtTokens(data.totals.cache_write_tokens) }) : t('stats.ofInput')}
              color={data.totals.cache_hit_rate != null && data.totals.cache_hit_rate >= 0.7 ? 'var(--accent-2)' : undefined} />
            <Kpi label={t('stats.activeSessions')} value={fmtInt(data.totals.sessions)} sub={tn('common.responses', data.totals.responses, { n: fmtInt(data.totals.responses) })} />
            <Kpi label={t('stats.events')} value={fmtInt(data.totals.events)} sub={t('stats.since', { date: fmtDay(data.since, true) })} />
          </div>

          <QuotaDetail quota={quota} now={now} showEmpty={section === 'quota'} />

          <Panel title={t('stats.daily')} right={
            <div className="seg" role="group" aria-label={t('stats.metricLabel')}>
              {(['output_tokens', 'input_total', 'responses'] as Metric[]).map((m) => (
                <button key={m} className={metric === m ? 'on' : ''} aria-pressed={metric === m} onClick={() => setMetric(m)}>{t(`metric.${m}`)}</button>
              ))}
            </div>
          }>
            <TrendChart data={data} metric={metric} />
          </Panel>

          <Panel title={t('stats.byProvider')}>
            {byProvider.length === 0 ? (
              <p className="muted small">{t('stats.noProviders')}</p>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>{t('stats.provider')}</th>
                      <th className="num">{t('stats.sessions')}</th>
                      <th className="num">{t('metric.responses')}</th>
                      <th className="num">{t('stats.input')}</th>
                      <th className="num">{t('stats.cache')}</th>
                      <th className="num">{t('stats.output')}</th>
                      <th className="num">{t('stats.reasoning')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {byProvider.map((p) => {
                      const inpTot = p.input_tokens + p.cache_read_tokens + p.cache_write_tokens
                      return (
                        <tr key={`${p.provider}:${p.profile}`} className="static-row">
                          <td><span className="ptag" style={{ '--c': providerColor(p.profile) } as CSSProperties}>{p.label}</span></td>
                          <td className="num">{fmtInt(p.sessions)}</td>
                          <td className="num">{fmtInt(p.responses)}</td>
                          <td className="num">{fmtTokens(inpTot)}</td>
                          <td className="num">{fmtPct(p.cache_hit_rate)}</td>
                          <td className="num">{fmtTokens(p.output_tokens)}</td>
                          <td className="num">{p.reasoning_tokens ? fmtTokens(p.reasoning_tokens) : '—'}</td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          <ModelsPanel rows={data.by_model ?? []} pricing={data.pricing} fx={data.fx} />

          <div className="grid-2">
            <Panel title={t('stats.topProjects')}>
              {byProject.length === 0 ? (
                <p className="muted small">{t('stats.noProjects')}</p>
              ) : (
                <div className="stats-barlist">
                  {byProject.map((p) => {
                    const name = projectName(p.project)
                    return (
                      <div key={p.project} className="barrow">
                        <div className="barhead">
                          <span className="bar-proj">
                            <ProjectMonogram name={name} />
                            <span className="ellipsis" title={name}>{name}</span>
                          </span>
                          <span className="muted small mono">
                            {t('stats.projectRow', { out: fmtTokens(p.output_tokens), hit: fmtPct(p.cache_hit_rate), n: fmtInt(p.sessions) })}
                          </span>
                        </div>
                        <div className="bartrack"><i style={{ width: `${Math.max(2, Math.round((p.output_tokens / maxProj) * 100))}%`, background: 'var(--bar-proj)' }} /></div>
                      </div>
                    )
                  })}
                </div>
              )}
            </Panel>

            <Panel title={t('stats.categories')}>
              {categories.length === 0 ? (
                <p className="muted small">{t('stats.noEvents')}</p>
              ) : (
                <div className="stats-barlist">
                  {categories.map((c) => {
                    const info = cat(c.category)
                    return (
                      <div key={c.category} className="barrow">
                        <div className="barhead">
                          <span className="ilabel"><Icon name={info.icon} size={13} style={{ color: info.color }} /> {info.label}</span>
                          <span className="muted small mono">{fmtInt(c.n)}</span>
                        </div>
                        <div className="bartrack"><i style={{ width: `${Math.max(2, Math.round((c.n / maxCat) * 100))}%`, background: 'var(--bar-cat)' }} /></div>
                      </div>
                    )
                  })}
                </div>
              )}
            </Panel>
          </div>
        </>
      )}
    </div>
  )
}
