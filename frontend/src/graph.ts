import { fmtTokens, shortModel } from './api'
import { COMPACT_COLOR, compactingLabel } from './compaction'
import { t } from './i18n'
import { projectName } from './project'
import { CHILD_STATUS, stableOrder, STATUS } from './status'
import type { AgentsResponse, AgentThread, ChildAgent, SessionSummary, Touch } from './types'

const HOT_MS = 20_000

export interface GraphAgent {
  id: string
  title: string
  subtitle: string
  sessionKey?: string
  statusColor: string
  active: boolean
  badge?: string
  parentId?: string | null
  project?: string
  resources: Touch[]
  /** Live notice on the card (context compaction running). */
  notice?: string | null
  /** Collapsed subagents (fleet mode): total and running now. */
  subs?: { total: number; running: number }
  /** Batch of finished identical subagents (focus mode). */
  batch?: ChildAgent[]
  /** Source data for the inspector drawer. */
  session?: SessionSummary | null
  thread?: AgentThread
  child?: ChildAgent
}

export function lastActive(s: SessionSummary | null | undefined, now: number): boolean {
  const e = s?.recent?.[0]
  return !!e && now - Date.parse(e.ts) < HOT_MS
}

/** Subagent type from '<type>: <description>'. */
export function subagentType(agentType: string | null | undefined): string {
  return (agentType ?? '').split(': ')[0].trim() || t('sub.name')
}

/** Human label for a subagent without repeating 'subagent subagent'. */
export function subagentLabel(agentType: string | null | undefined, capitalize = false): string {
  const type = subagentType(agentType)
  if (type.toLowerCase() === t('sub.name')) return t(capitalize ? 'sub.nameCap' : 'sub.name')
  return t(capitalize ? 'sub.namedCap' : 'sub.named', { type })
}

/** A child with its own T3 thread shows that thread's title; the others, their subagent type. */
export function childTitle(c: ChildAgent): string {
  return c.thread_id && c.display_title ? c.display_title : subagentType(c.agent_type)
}

export function childCounts(children: ChildAgent[]): { total: number; running: number } {
  return { total: children.length, running: children.filter((c) => c.status === 'running').length }
}

export function threadToGraph(a: AgentThread, now: number, parentId?: string | null): GraphAgent {
  const s = a.session
  const kind = a.is_subagent ? `${subagentType(s?.agent_type)} · ` : ''
  const compacting = a.status === 'working' ? compactingLabel(a.compaction, now, true) : null
  return {
    id: `t:${a.thread_id}`,
    resources: s?.resources ?? [],
    sessionKey: s?.session_key,
    title: a.title,
    subtitle: `${compacting ?? STATUS[a.status].label} · ${kind}${s ? shortModel(s.model) : t('sub.noSession')}`,
    badge: a.is_subagent ? 'sub' : undefined,
    statusColor: compacting ? COMPACT_COLOR : STATUS[a.status].color,
    notice: compacting,
    active: a.status === 'working' || lastActive(s, now),
    parentId: parentId ? `t:${parentId}` : null,
    project: projectName(a.project),
    session: s,
    thread: a,
  }
}

export function sessionToGraph(s: SessionSummary, now: number, parentId?: string | null, title?: string): GraphAgent {
  const hot = lastActive(s, now)
  return {
    id: `s:${s.session_key}`,
    resources: s.resources ?? [],
    sessionKey: s.session_key,
    title: title ?? (s.agent_kind === 'subagent' ? (s.agent_type ?? t('sub.name')) : (s.display_title || s.agent_label)),
    subtitle: `${s.agent_label} · ${shortModel(s.model)} · ${fmtTokens(s.current_context)} ctx`,
    statusColor: hot ? STATUS.working.color : STATUS.idle.color,
    active: hot,
    badge: s.agent_kind === 'subagent' ? 'sub' : undefined,
    parentId,
    project: projectName(s.project),
    session: s,
  }
}

export function childToGraph(c: ChildAgent, parentId: string, project?: string): GraphAgent {
  const st = CHILD_STATUS[c.status]
  // On the map a subagent reads by its task ('Map the auth middleware'); its type goes to the subtitle.
  const task = c.thread_id ? '' : (c.agent_type ?? '').split(': ').slice(1).join(': ').trim()
  return {
    id: c.thread_id ? `t:${c.thread_id}` : `s:${c.session_key}`,
    resources: c.resources ?? [],
    sessionKey: c.session_key,
    title: task || childTitle(c),
    subtitle: `${task ? `${subagentType(c.agent_type)} · ` : ''}${st.label} · ${shortModel(c.model)} · ${t('common.outputTokens', { n: fmtTokens(c.output_tokens) })}`,
    badge: 'sub',
    statusColor: st.color,
    active: c.status === 'running',
    parentId,
    project,
    session: c,
    child: c,
  }
}

/** Finished subagents of the same type become one batch card; running (and lone) ones stay individual. */
export function batchChildren(children: ChildAgent[], parentId: string, project?: string): GraphAgent[] {
  const out: GraphAgent[] = []
  const groups = new Map<string, ChildAgent[]>()
  for (const c of children) {
    if (c.status === 'running' || c.thread_id) continue
    const k = `${subagentType(c.agent_type)}|${c.status}`
    groups.set(k, [...(groups.get(k) ?? []), c])
  }
  const batched = new Set<string>()
  for (const c of children) {
    const k = `${subagentType(c.agent_type)}|${c.status}`
    const g = groups.get(k)
    if (!g || g.length < 2 || c.status === 'running' || c.thread_id) { out.push(childToGraph(c, parentId, project)); continue }
    if (batched.has(k)) continue
    batched.add(k)
    const outTok = g.reduce((n, x) => n + (x.output_tokens ?? 0), 0)
    out.push({
      id: `b:${parentId}:${k}`,
      title: `${subagentType(c.agent_type)} ×${g.length}`,
      subtitle: `${CHILD_STATUS[c.status].label} · ${t('common.outputTokens', { n: fmtTokens(outTok) })}`,
      badge: t('sub.batch'),
      statusColor: CHILD_STATUS[c.status].color,
      active: false,
      parentId,
      project,
      resources: g.flatMap((x) => x.resources ?? []),
      batch: g,
    })
  }
  return out
}

/** Threads drawn as their own node: not snoozed, and not a T3 subagent thread already listed as a child. */
function visibleThreads(data: AgentsResponse): { threads: AgentThread[]; childThreads: Set<string> } {
  const childThreads = new Set(data.agents.flatMap((a) => a.children.map((c) => c.thread_id).filter((x): x is string => !!x)))
  return { threads: stableOrder(data.agents.filter((a) => !a.snoozed && !childThreads.has(a.thread_id)), (a) => a.created_at), childThreads }
}

/**
 * Fleet mode: one node per thread (subagents collapsed inside it, their touches rolled up into its edges),
 * plus the sessions outside T3.
 */
export function fleetGraph(data: AgentsResponse, now: number): GraphAgent[] {
  const out: GraphAgent[] = []
  const { threads } = visibleThreads(data)
  const ids = new Set(threads.map((a) => a.thread_id))
  for (const a of threads) {
    const g = threadToGraph(a, now, a.parent_thread && ids.has(a.parent_thread) ? a.parent_thread : null)
    if (a.children.length) {
      g.subs = childCounts(a.children)
      g.resources = [...g.resources, ...a.children.flatMap((c) => c.resources ?? [])]
      if (g.subs.running) g.active = true
    }
    out.push(g)
  }
  for (const s of data.outside) out.push(sessionToGraph(s, now))
  return out
}

/** Focus mode: one thread → its subagents (finished ones batched) → resources; delegated threads follow it.
 * `s:<session_key>` focuses a session with no T3 thread (CLI, desktop app, Orca or Herdr) and its subagents. */
export function focusGraph(data: AgentsResponse, threadId: string, now: number): GraphAgent[] {
  if (threadId.startsWith('s:')) {
    const s = data.outside.find((x) => `s:${x.session_key}` === threadId)
    if (!s) return []
    const g = sessionToGraph(s, now)
    const kids = s.children ?? []
    if (kids.length) g.subs = childCounts(kids)
    return [g, ...batchChildren(kids, g.id, g.project)]
  }
  const { threads } = visibleThreads(data)
  const root = threads.find((a) => a.thread_id === threadId) ?? data.agents.find((a) => a.thread_id === threadId)
  if (!root) return []
  const out: GraphAgent[] = []
  const visit = (a: AgentThread, parent: string | null, depth: number) => {
    const g = threadToGraph(a, now, parent)
    g.subs = a.children.length ? childCounts(a.children) : undefined
    out.push(g)
    out.push(...batchChildren(a.children, g.id, g.project))
    if (depth > 4) return
    for (const c of threads) if (c.parent_thread === a.thread_id && c.thread_id !== a.thread_id) visit(c, a.thread_id, depth + 1)
  }
  visit(root, null, 0)
  return out
}

export function openGraphNode(id: string): void {
  if (id.startsWith('t:')) location.hash = `#/agent/${encodeURIComponent(id.slice(2))}`
  else if (id.startsWith('s:')) location.hash = `#/session/${encodeURIComponent(id.slice(2))}`
}
