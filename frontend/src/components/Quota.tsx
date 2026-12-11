import { useLayoutEffect, useRef, useState } from 'react'
import type { CSSProperties, RefObject } from 'react'
import { ACCOUNT_PALETTE, knownColor } from '../categories'
import { ago, fmtPctValue, fmtWhen, t, tn } from '../i18n'
import { Icon } from '../icons'
import { href } from '../route'
import type { QuotaAccount, QuotaKind, QuotaResponse, QuotaWindow } from '../types'
import { Panel } from './FleetView'

/** Smallest segment width (px) that still fits its percentage. */
const LABEL_MIN_PX = 38

/** Colour per account: its own, the one the app uses for that profile, else a free palette colour. */
function accountColors(accounts: QuotaAccount[]): Map<string, string> {
  const out = new Map<string, string>()
  const used = new Set<string>()
  for (const a of accounts) {
    const c = a.color ?? knownColor(a.id)
    if (c) { out.set(a.id, c); used.add(c.toLowerCase()) }
  }
  let i = 0
  for (const a of accounts) {
    if (out.has(a.id)) continue
    const free = ACCOUNT_PALETTE.filter((c) => !used.has(c))
    const c = free[0] ?? ACCOUNT_PALETTE[i++ % ACCOUNT_PALETTE.length]
    used.add(c)
    out.set(a.id, c)
  }
  return out
}

function hours(mins: number): string {
  return mins % 60 === 0 ? `${mins / 60} h` : `${mins} min`
}

/** Short name of a window: '5 h', 'Week', 'Month', or what the provider calls it. */
function windowName(w: QuotaWindow): string {
  if (w.kind === 'session') return w.duration_mins ? hours(w.duration_mins) : t('quota.kind.session')
  if (w.kind === 'weekly') return t('quota.kind.weekly')
  if (w.kind === 'monthly') return t('quota.kind.monthly')
  return w.label ?? t('quota.kind.other')
}

function resetText(w: QuotaWindow, now: number): string {
  if (w.expired) return t('quota.expired', { when: fmtWhen(w.resets_at, now) })
  return w.resets_at ? t('quota.resets', { when: fmtWhen(w.resets_at, now) }) : t('quota.noReset')
}

function readText(a: QuotaAccount, now: number): string {
  return a.checked_at ? t('quota.read', { ago: ago(a.checked_at, now) }) : t('quota.readUnknown')
}

const SOURCE_LABEL: Record<string, string> = {
  t3: 'T3 Code', claude_usage: 'Claude /usage', agy_usage: 'agy usage',
  codex_rollout: 'Codex rollout', codex_app_server: 'Codex app-server',
}
const sourceText = (a: QuotaAccount): string => a.source ? SOURCE_LABEL[a.source] ?? a.source : ''

/** Old servers have no group field: recognize only the two known provider labels. */
function modelGroup(a: QuotaAccount, w: QuotaWindow): 'gemini' | 'third_party' | null {
  if (a.driver !== 'gemini') return null
  if (w.group !== undefined) return w.group === 'gemini' || w.group === 'third_party' ? w.group : null
  if (/^Gemini Models(?:\s*·|$)/i.test(w.label ?? '')) return 'gemini'
  if (/^Claude and GPT models(?:\s*·|$)/i.test(w.label ?? '')) return 'third_party'
  return null
}

/** Full text of one account in one window: tooltip and screen readers. */
function describeWindow(a: QuotaAccount, w: QuotaWindow, now: number): string {
  const parts = [a.label]
  const group = modelGroup(a, w)
  if (group) parts.push(t(`quota.group.${group}`))
  if (w.remaining_percent != null && w.used_percent != null) {
    parts.push(t('quota.left', { pct: fmtPctValue(w.remaining_percent) }), t('quota.spent', { pct: fmtPctValue(w.used_percent) }))
  } else {
    parts.push(t('quota.unknownNow'))
  }
  parts.push(resetText(w, now), readText(a, now) + (a.stale ? ` (${t('quota.old')})` : ''))
  return parts.join(' · ')
}

function useWidth<T extends HTMLElement>(): [RefObject<T | null>, number] {
  const ref = useRef<T | null>(null)
  const [w, setW] = useState(0)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    setW(el.clientWidth)
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => setW(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  return [ref, w]
}

interface BarItem { a: QuotaAccount; w: QuotaWindow; color: string }

/**
 * One bar for one window kind, every account with that window taking 1/N: what is left of each, in its vivid
 * colour, on the left; everything already spent, in one grey stretch, on the right. A window that already reset without a new
 * reading takes its whole share as an "unknown" stripe instead of showing the old figure.
 */
function QuotaBar({ name, items, now }: { name: string; items: BarItem[]; now: number }) {
  const [ref, width] = useWidth<HTMLDivElement>()
  const n = items.length
  const share = (pct: number) => `${pct / n} 0 0`
  const fits = (pct: number) => width > 0 && (width * pct) / n / 100 >= LABEL_MIN_PX
  const known = items.filter((x) => x.w.remaining_percent != null)
  const unknown = items.filter((x) => x.w.remaining_percent == null)
  const spent = known.reduce((sum, x) => sum + (x.w.used_percent ?? 0), 0)
  return (
    <div className="qrow">
      <span className="qrow-name">{name}</span>
      <div className="qbar" ref={ref} aria-hidden="true">
        {known.filter((x) => x.w.remaining_percent! > 0).map((x) => (
          <i key={`l-${x.a.id}`} className="qleft" style={{ flex: share(x.w.remaining_percent!), '--c': x.color } as CSSProperties}
            title={describeWindow(x.a, x.w, now)}>
            {fits(x.w.remaining_percent!) ? fmtPctValue(x.w.remaining_percent) : null}
          </i>
        ))}
        {unknown.map((x) => (
          <i key={`u-${x.a.id}`} className="qunknown" style={{ flex: share(100), '--c': x.color } as CSSProperties}
            title={describeWindow(x.a, x.w, now)}>{fits(100) ? '?' : null}</i>
        ))}
        {spent > 0 && <i className="qspent" style={{ flex: share(spent) }} title={known.map((x) => describeWindow(x.a, x.w, now)).join(' | ')} />}
      </div>
      <ul className="sr-only" aria-label={name}>
        {items.map((x) => <li key={x.a.id}>{describeWindow(x.a, x.w, now)}</li>)}
      </ul>
    </div>
  )
}

/** Main window of a kind for an account (the shortest session window, the weekly one). */
function pick(a: QuotaAccount, kind: QuotaKind): QuotaWindow | undefined {
  return a.windows.filter((w) => w.kind === kind && (a.driver !== 'gemini' || modelGroup(a, w) === 'gemini'))
    .sort((x, y) => (x.duration_mins ?? 0) - (y.duration_mins ?? 0))[0]
}

/** Fleet card: one bar for the short window and one for the week, without a single total. Hidden without data. */
export function QuotaCard({ quota, now }: { quota: QuotaResponse | null; now: number }) {
  if (!quota) return null
  const colors = accountColors(quota.accounts)
  const rows = (['session', 'weekly'] as const).map((kind) => ({
    kind,
    items: quota.accounts.flatMap((a) => {
      const w = pick(a, kind)
      return w ? [{ a, w, color: colors.get(a.id)! }] : []
    }),
  })).filter((r) => r.items.length > 0)
  if (rows.length === 0) return null
  const shown = quota.accounts.filter((a) => rows.some((r) => r.items.some((x) => x.a.id === a.id)))
  const stale = shown.filter((a) => a.stale)
  const sessionName = (items: BarItem[]) => {
    const d = new Set(items.map((x) => x.w.duration_mins))
    return d.size === 1 && [...d][0] ? hours([...d][0]!) : t('quota.kind.session')
  }
  return (
    <section className="panel quota-card" aria-labelledby="quota-card-title">
      <header className="panel-head">
        <h2 id="quota-card-title">{t('quota.title')}</h2>
        <a className="link" href={href({ view: 'stats', section: 'quota' })}>{t('quota.more')} <Icon name="arrowRight" size={12} /></a>
      </header>
      {rows.map((r) => (
        <QuotaBar key={r.kind} name={r.kind === 'session' ? sessionName(r.items) : t('quota.kind.weekly')} items={r.items} now={now} />
      ))}
      <div className="qlegend">
        {shown.map((a) => (
          <span key={a.id} title={[sourceText(a), readText(a, now)].filter(Boolean).join(' · ')}>
            <i style={{ background: colors.get(a.id) }} />{a.label}
            <small>{[sourceText(a), readText(a, now)].filter(Boolean).join(' · ')}</small>
            {a.stale && <em className="qold" title={t('quota.oldTitle', { ago: ago(a.checked_at, now) })}>{t('quota.old')}</em>}
          </span>
        ))}
      </div>
      {stale.length > 0 && <p className="qfoot qwarn">{tn('quota.staleCount', stale.length)}</p>}
    </section>
  )
}

function DetailWindow({ w, color, now, providerLabel = false }: { w: QuotaWindow; color: string; now: number; providerLabel?: boolean }) {
  const left = w.remaining_percent
  return (
    <div className={`qw${providerLabel ? ' qw-provider' : ''}`}>
      <span className="qw-name">{providerLabel && w.label ? w.label : windowName(w)}</span>
      <span className="qw-track" aria-hidden="true">
        {left != null ? <i style={{ width: `${left}%`, background: color }} /> : <i className="qunknown" style={{ width: '100%', '--c': color } as CSSProperties} />}
      </span>
      <b className="qw-pct">{left != null ? fmtPctValue(left) : '—'}</b>
      {(w.resets_at || w.expired) && <span className="qw-sub">{resetText(w, now)}</span>}
    </div>
  )
}

const ORDER: Record<QuotaKind, number> = { session: 0, weekly: 1, monthly: 2, other: 3 }

/** Metrics: every window of every account, reset credits and when it was read. */
export function QuotaDetail({ quota, now, showEmpty = false }: { quota: QuotaResponse | null; now: number; showEmpty?: boolean }) {
  if (!quota || quota.accounts.length === 0) {
    if (!showEmpty) return null
    return (
      <Panel title={<span id="quota">{t('quota.detailTitle')}</span>} className="quota-detail">
        <p className="muted small" role="status">
          {!quota ? t('common.loading') : <>{t('quota.empty')} <a className="link" href={href({ view: 'settings' })}>{t('nav.settings')}</a>.</>}
        </p>
      </Panel>
    )
  }
  const colors = accountColors(quota.accounts)
  return (
    <Panel title={<span id="quota">{t('quota.detailTitle')}</span>} className="quota-detail" right={<span className="muted small">{t('quota.detailHint')}</span>}>
      <div className="qgrid">
        {quota.accounts.map((a) => {
          const color = colors.get(a.id)!
          const windows = [...a.windows].sort((x, y) => ORDER[x.kind] - ORDER[y.kind] || (x.duration_mins ?? 0) - (y.duration_mins ?? 0))
          return (
            <article key={a.id} className="qacct" aria-label={a.label}>
              <header><i style={{ background: color }} /><b>{a.label}</b>
                {a.stale && <em className="qold" title={t('quota.oldTitle', { ago: ago(a.checked_at, now) })}>{t('quota.old')}</em>}
              </header>
              {a.profiles?.map((p, i) => <p key={`${p.id}-${i}`} className="qread">{p.label}{p.home ? ` · ${p.home}` : ''}</p>)}
              {a.warning && <p className="qfoot qwarn">{t(a.warning === 'unsafe_claude_usage' ? 'quota.unsafeCommand' : a.warning === 'cli_unavailable' ? 'quota.cliUnavailable' : a.warning === 'unrecognized_usage' ? 'quota.unrecognized' : 'quota.commandFailed')}</p>}
              {windows.length === 0
                ? <p className="muted small">{t('quota.none')}{a.unavailable === 'unsupported' ? ` · ${t('quota.unsupported')}` : ''}</p>
                : a.driver === 'gemini' ? <>
                  {(['gemini', 'third_party'] as const).map((group) => {
                    const grouped = windows.filter((w) => modelGroup(a, w) === group)
                    return grouped.length > 0 && <section key={group} className="qgroup" aria-label={t(`quota.group.${group}`)}>
                      <h3>{t(`quota.group.${group}`)}</h3>
                      {grouped.map((w, i) => <DetailWindow key={i} w={w} color={color} now={now} />)}
                    </section>
                  })}
                  {windows.filter((w) => !modelGroup(a, w)).map((w, i) => (
                    <DetailWindow key={i} w={w} color={color} now={now} providerLabel />
                  ))}
                </> : windows.map((w, i) => <DetailWindow key={i} w={w} color={color} now={now}
                  providerLabel={windows.filter((x) => x.kind === w.kind).length > 1} />)}
              {a.reset_credits && (
                <p className="qcredits">
                  {tn('quota.credits', a.reset_credits.available)}
                  {a.reset_credits.available > 0 && a.reset_credits.next_expires_at
                    ? ` · ${t('quota.creditsExpire', { when: fmtWhen(a.reset_credits.next_expires_at, now) })}` : ''}
                </p>
              )}
              <p className="qread">{sourceText(a)}{a.source ? ' · ' : ''}{readText(a, now)}</p>
            </article>
          )
        })}
      </div>
    </Panel>
  )
}
