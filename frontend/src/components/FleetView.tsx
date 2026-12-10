import type { CSSProperties, ReactNode } from 'react'
import { describe } from '../activity'
import { contextColor, contextPct, duration, fmtTokens, shortModel } from '../api'
import { COMPACT_COLOR, compactedLabel, compactedText, compactingLabel, forecastLabel } from '../compaction'
import { OPS, providerColor } from '../categories'
import { localSessionActive, subagentThreads, workingCounts } from '../fleetProjects'
import { childCounts, childTitle } from '../graph'
import { ago, fmtInt, labelOf, t, tn } from '../i18n'
import { Icon } from '../icons'
import type { IconName } from '../icons'
import { href } from '../route'
import { approvalReason, CHILD_STATUS, needsAttention, STATUS } from '../status'
import type { AgentsResponse, AgentThread, Audit } from '../types'
import { ProjectFleet } from './ProjectFleet'
import { useQuota } from '../useQuota'
import { QuotaCard } from './Quota'
import { FleetEmpty } from './FleetEmpty'

export function Panel({ title, right, children, className = '' }: { title: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`panel ${className}`}>
      <header className="panel-head"><h2>{title}</h2>{right}</header>
      {children}
    </section>
  )
}

export function Kpi({ label, value, sub, color }: { label: string; value: ReactNode; sub?: ReactNode; color?: string }) {
  return (
    <div className="kpi">
      <span className="kpi-label">{label}</span>
      <b className="kpi-value" style={{ color }}>{value}</b>
      {sub && <span className="kpi-sub" title={typeof sub === 'string' ? sub : undefined}>{sub}</span>}
    </div>
  )
}

export interface UiConfig {
  secretsVisible: boolean
  hasVault: boolean
  hasState: boolean
}

/** Quiet audit chips: configured sources, lit when the thread touched them in the window. */
export function AuditChips({ audit, ui }: { audit?: Audit; ui: UiConfig }) {
  if (!audit) return null
  const chips: { key: Exclude<keyof Audit, 'failed_check'>; label: string; icon: IconName; color: string; show: boolean }[] = [
    { key: 'instructions', label: t('category.instructions'), icon: 'book', color: 'var(--data-instructions)', show: true },
    { key: 'state', label: t('category.state'), icon: 'pin', color: 'var(--data-state)', show: ui.hasState },
    { key: 'vault', label: t('category.vault'), icon: 'vault', color: 'var(--data-vault)', show: ui.hasVault },
    { key: 'secrets', label: t('category.secrets'), icon: 'key', color: OPS.secrets.color, show: ui.secretsVisible },
    { key: 'internet', label: t('category.internet'), icon: 'globe', color: 'var(--data-internet)', show: true },
    { key: 'writes', label: t('fleet.auditWrites'), icon: 'pencil', color: OPS.write.color, show: true },
  ]
  return (
    <span className="audit">
      {chips.filter((c) => c.show).map((c) => {
        const n = audit[c.key]
        const tip = n ? t('fleet.auditTouched', { label: c.label, n: fmtInt(n) }) : t('fleet.auditUntouched', { label: c.label })
        return (
          <span key={c.key} className={`achip ${n ? 'on' : 'off'}`} style={{ '--c': c.color } as CSSProperties}
            title={tip} aria-label={tip} role="img">
            <Icon name={c.icon} size={11} />{n ? c.label : null}
          </span>
        )
      })}
      {audit.failed_check && (
        <span className="achip on" style={{ '--c': OPS.error.color } as CSSProperties}
          title={t('audit.failedCheckTitle', { kind: (labelOf('intent', audit.failed_check) ?? audit.failed_check).toLowerCase() })}>
          <Icon name="alert" size={11} />{t('audit.failedCheck')}
        </span>
      )}
    </span>
  )
}

/** What the thread and its subagents touched. A quiet thread that touched nothing has no flags to show. */
function familyAudit(a: AgentThread, agents: AgentThread[]): Audit | undefined {
  const seen = new Set<string>()
  let failed = ''
  const total: Audit = { instructions: 0, state: 0, vault: 0, internet: 0, secrets: 0, writes: 0, errors: 0 }
  const add = (key: string | undefined, audit: Audit | undefined) => {
    if (!key || !audit || seen.has(key)) return
    seen.add(key)
    for (const k of Object.keys(total) as Exclude<keyof Audit, 'failed_check'>[]) total[k] += audit[k] ?? 0
  }
  const visited = new Set<string>()
  const walk = (x: AgentThread) => {
    if (visited.has(x.thread_id)) return
    visited.add(x.thread_id)
    add(x.session?.session_key, x.session?.audit)
    failed ||= x.session?.audit?.failed_check ?? ''
    for (const c of subagentThreads(x, agents)) walk(c)
    for (const c of x.children) { add(c.session_key, c.audit); failed ||= c.audit?.failed_check ?? '' }
  }
  walk(a)
  // A failed check only matters once the thread has stopped: while it works, failing and fixing is normal.
  if (a.status !== 'working' && failed) total.failed_check = failed
  if (!seen.size || (a.status === 'idle' && Object.values(total).every((n) => !n))) return undefined
  return total
}

function CtxBar({ a }: { a: AgentThread }) {
  const limit = a.session?.max_context_tokens ?? a.max_context_tokens
  const pct = contextPct(a.session?.current_context, limit)
  const col = contextColor(pct)
  if (a.session?.current_context == null) return null
  return (
    <span className="ctx" title={limit ? t('fleet.ctxTitle', { used: fmtTokens(a.session.current_context), max: fmtTokens(limit), pct: pct ?? 0 }) : t('fleet.currentContext')}>
      <span className="ctx-num" style={col ? { color: col } : undefined}>{pct != null ? `${pct}%` : fmtTokens(a.session.current_context)}</span>
      {pct != null && <span className="ctxbar"><i style={{ width: `${Math.min(100, pct)}%`, background: col ?? 'var(--data-context)' }} /></span>}
    </span>
  )
}

/** Subagents under their parent: the live ones in view, the finished ones folded. */
function Subagents({ a, now, agents, path }: { a: AgentThread; now: number; agents: AgentThread[]; path: string[] }) {
  const threads = subagentThreads(a, agents).filter((c) => !path.includes(c.thread_id))
  const own = new Set(threads.map((c) => c.thread_id))
  const rows = [
    ...threads.map((c) => ({
      key: c.thread_id, live: c.status !== 'idle', color: STATUS[c.status].color, title: c.title, to: href({ view: 'agent', threadId: c.thread_id }),
      pulse: c.status === 'working', session: c.session, thread: c as AgentThread | null,
      text: c.status === 'working' ? describe(c.session?.recent?.[0], c.children) : c.status === 'approval' ? approvalReason(c) : c.status === 'error' ? t('att.error') : c.status === 'waiting' ? tn('projects.waiting', c.waiting_on ?? 0) : '',
      time: c.status !== 'idle' && c.status_since ? duration(c.status_since, now) : ago(c.session?.last_at ?? c.updated_at, now),
    })),
    ...a.children.filter((c) => !c.thread_id || (!own.has(c.thread_id) && !path.includes(c.thread_id))).map((c) => ({
      key: c.session_key, live: c.status === 'running', color: CHILD_STATUS[c.status].color, title: childTitle(c), to: href({ view: 'session', key: c.session_key }),
      pulse: c.status === 'running', session: c as AgentThread['session'], thread: null as AgentThread | null, text: c.status === 'error' ? CHILD_STATUS.error.label : '',
      time: c.status === 'running' ? duration(c.launched_at, now) : ago(c.finished_at ?? c.last_at, now),
    })),
  ]
  const row = (r: (typeof rows)[number]) => (
    <div key={r.key}>
      <a className="fleet-child" href={r.to}>
        <span className="subagent-mark" role="img" title={t('projects.submark', { parent: a.title })} aria-label={t('projects.submark', { parent: a.title })}>↳</span>
        <span className={`sdot small ${r.pulse ? 'pulse' : ''}`} style={{ background: r.color }} />
        <span className="fleet-child-title" title={r.title}>{r.title}</span>
        {r.text && <span className="fleet-child-now" style={{ color: r.color }}>{r.text}</span>}
        {r.session && <span className="ptag mini" style={{ '--c': providerColor(r.session.profile) } as CSSProperties}>{shortModel(r.session.model)}</span>}
        <span className="muted">{r.time}</span>
      </a>
      {r.thread && <div className="nested-agent"><Subagents a={r.thread} now={now} agents={agents} path={[...path, r.thread.thread_id]} /></div>}
    </div>
  )
  const done = rows.filter((r) => !r.live)
  return (
    <>
      {rows.filter((r) => r.live).map(row)}
      {done.length > 0 && <details className="fleet-done"><summary>{tn('projects.doneSubs', done.length)}</summary>{done.map(row)}</details>}
    </>
  )
}

export function AgentCard({ a, now, ui, agents = [] }: { a: AgentThread; now: number; ui: UiConfig; agents?: AgentThread[] }) {
  const st = STATUS[a.status]
  const s = a.session
  const subs = childCounts(a.children)
  const live = a.status === 'working' || a.status === 'approval'
  const compacting = a.status === 'working' ? compactingLabel(a.compaction, now) : null
  const compacted = compactedLabel(a.compaction, now)
  const forecast = compacting ? null : forecastLabel(a.compaction_forecast)
  const activity = a.status === 'approval'
    ? approvalReason(a)
    : a.status === 'error' ? t('att.error') : live ? describe(s?.recent?.[0], a.children) : null
  return (
    <div className="agent-family"><a className={`acard st-${a.status}`} href={href({ view: 'agent', threadId: a.thread_id })}>
      <span className={`sdot ${a.status === 'working' ? 'pulse' : ''}`} style={{ background: st.color }} />
      <span className="acard-main">
        <span className="acard-top">
          <span className="acard-title" title={a.title}>{a.title}</span>
        </span>
        {activity && <span className="acard-now" title={s?.recent?.[0]?.target ?? undefined}>{activity}</span>}
        <span className="acard-meta">
          {compacting
            ? <span className="cmp-now" style={{ color: COMPACT_COLOR }} title={t('compact.title')}>{compacting}</span>
            : <>
              <span style={{ color: st.color }}>{a.status === 'waiting' ? tn('projects.waiting', a.waiting_on ?? subs.running) : st.label}</span>
              <span>· {a.status !== 'idle' && a.status_since ? duration(a.status_since, now) : ago(s?.last_at ?? a.updated_at, now)}</span>
            </>}
          {s && <span className="ptag" style={{ '--c': providerColor(s.profile) } as CSSProperties}>{s.agent_label} · {shortModel(s.model)}</span>}
          {!compacting && compacted && <span className="cmp-tag" title={compactedText(a.compaction?.before, a.compaction?.after)}>{compacted}</span>}
          {forecast && <span className="cmp-tag" title={forecast.title}>{forecast.text}</span>}
          {subs.total > 0 && (
            <span className="subcount" title={tn('sub.countsWindow', subs.total, { running: subs.running })}>
              {subs.running > 0 && <i className="pulse" style={{ background: CHILD_STATUS.running.color }} />}
              {subs.running > 0 ? `${subs.running}/${subs.total}` : subs.total} sub
            </span>
          )}
        </span>
        <AuditChips audit={familyAudit(a, agents)} ui={ui} />
      </span>
      <CtxBar a={a} />
    </a>
      {a.relation === 'launched' && a.parent_thread && (
        <div className="relation-note">{t('projects.launched')} {agents.some((p) => p.thread_id === a.parent_thread)
          ? <a href={href({ view: 'agent', threadId: a.parent_thread })}>{a.parent_title || a.parent_thread}</a>
          : a.parent_title || a.parent_thread}</div>
      )}
      {a.relation === 'subagent' && <div className="relation-note">{t('projects.subagent', { parent: a.parent_title || a.parent_thread || '—' })}</div>}
      <Subagents a={a} now={now} agents={agents} path={[a.thread_id]} />
    </div>
  )
}

export function FleetView({ data, now, ui }: { data: AgentsResponse; now: number; ui: UiConfig }) {
  const quota = useQuota()
  const { roots: open, main, subs: subsRunning } = workingCounts(data.agents)
  const localRunning = data.outside.filter((s) => localSessionActive(s, now)).length

  // Not memoized: they hold translated text and must follow a language change.
  const attention = needsAttention(data.agents, ui.secretsVisible)
  const attentionThreads = new Set(attention.map((x) => x.thread.thread_id)).size
  const top = [...open.map((a) => ({ title: a.title, pct: contextPct(a.session?.current_context, a.session?.max_context_tokens ?? a.max_context_tokens) })),
    ...data.outside.map((s) => ({ title: s.display_title || s.agent_label, pct: contextPct(s.current_context, s.max_context_tokens) }))]
    .filter((x): x is { title: string; pct: number } => x.pct != null)
    .sort((x, y) => y.pct - x.pct)[0]

  return (
    <div className="page fleet">
      <header className="page-head">
        <h1>{t('fleet.title')}</h1>
        <a className="pill-btn" href="#/map"><Icon name="map" size={14} /> {t('fleet.openMap')}</a>
      </header>

      <div className="kpis k4">
        <Kpi label={t('fleet.workingNow')} value={main + subsRunning + localRunning}
          sub={`${subsRunning ? `${tn('fleet.subsRunning', subsRunning)} · ` : ''}${tn('fleet.openThreads', open.length + data.outside.length)}`}
          color={main + subsRunning + localRunning ? STATUS.working.color : undefined} />
        <Kpi label={t('fleet.attention')} value={attentionThreads}
          sub={attention.length ? [...new Set(attention.map((x) => x.kind))].map((k) => t(`attKind.${k}`)).join(' · ') : t('fleet.allGood')}
          color={attentionThreads ? STATUS.approval.color : undefined} />
        <Kpi label={t('fleet.outputToday')} value={fmtTokens(data.today.output_tokens)} sub={`${tn('common.responses', data.today.responses, { n: fmtInt(data.today.responses) })} · ${t('fleet.thisComputer')}`} />
        <Kpi label={t('fleet.topContext')} value={top ? `${top.pct}%` : '—'} sub={top ? top.title : t('fleet.topContextEmpty')}
          color={contextColor(top?.pct ?? null)} />
      </div>

      <QuotaCard quota={quota} now={now} />

      {attention.length > 0 && (
        <section className="attention" aria-label={t('fleet.attention')}>
          <span className="att-head"><Icon name="alert" size={14} /> {t('fleet.attention')}</span>
          <div className="att-list">
            {attention.slice(0, 8).map((x) => (
              <a key={`${x.thread.thread_id}:${x.kind}`} className="att-item" href={href({ view: 'agent', threadId: x.thread.thread_id })}
                style={{ '--c': x.color } as CSSProperties}>
                <i /> <b>{x.thread.title}</b> <span>{x.text}</span>
              </a>
            ))}
            {attention.length > 8 && <span className="muted small">{t('fleet.attentionMore', { n: attention.length - 8 })}</span>}
          </div>
        </section>
      )}

      <Panel title={t('fleet.status')} right={<span className="muted small">{tn('fleet.open', open.length + data.outside.length)}</span>}>
        {open.length === 0 && data.outside.length === 0 && <FleetEmpty data={data} />}
        <ProjectFleet data={data} now={now} ui={ui} />
      </Panel>
    </div>
  )
}
