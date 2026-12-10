import type { AgentThread, ProjectSummary, SessionSummary } from './types'

export interface FleetProject extends ProjectSummary {
  threads: AgentThread[]
  sessions: SessionSummary[]
  rank: number
  attentionSince: string
}

/** Without harness status, recent transcript activity is only an inference. */
export function localSessionActive(s: SessionSummary, now: number): boolean {
  const age = now - Date.parse(s.recent?.[0]?.ts ?? s.last_at ?? '')
  return age >= 0 && age < 20_000
}

export function fleetProjects(agents: AgentThread[], projects: ProjectSummary[] = [], outside: SessionSummary[] = [], now = Date.now()): FleetProject[] {
  const groups = new Map<string, FleetProject>(projects.map((p) => [p.id, { ...p, threads: [], sessions: [], rank: 2, attentionSince: '' }]))
  for (const a of agents.filter((a) => !a.snoozed)) {
    const id = a.project_id ?? `legacy:${a.project}`
    if (!groups.has(id)) groups.set(id, { id, title: a.project, last_used_at: null, open_threads: 0, pinned: false, threads: [], sessions: [], rank: 2, attentionSince: '' })
    const p = groups.get(id)!
    p.threads.push(a)
    if (a.status === 'approval' || a.status === 'error') {
      p.rank = 0
      const since = a.status_since ?? a.created_at ?? ''
      if (!p.attentionSince || since < p.attentionSince) p.attentionSince = since
    } else if (a.status !== 'idle') p.rank = Math.min(p.rank, 1)
  }
  for (const s of outside) {
    const id = s.project_id ?? `local:${s.project}`
    if (!groups.has(id)) groups.set(id, { id, title: s.project, last_used_at: s.last_at, open_threads: 0, pinned: false, threads: [], sessions: [], rank: 2, attentionSince: '' })
    const p = groups.get(id)!
    p.sessions.push(s)
    if (localSessionActive(s, now)) p.rank = Math.min(p.rank, 1)
  }
  for (const p of groups.values()) {
    p.threads.sort((a, b) => (a.created_at ?? '').localeCompare(b.created_at ?? '') || a.thread_id.localeCompare(b.thread_id))
    p.open_threads = p.threads.length + p.sessions.length
  }
  return [...groups.values()].sort((a, b) => a.title.localeCompare(b.title) || a.id.localeCompare(b.id))
}

/** Only subagents fold into a parent. Launched threads remain first-class cards. */
export function projectRoots(threads: AgentThread[], all: AgentThread[] = threads): AgentThread[] {
  const ids = new Set(all.map((a) => a.thread_id))
  const children = new Set(all.flatMap((a) => a.children.map((c) => c.thread_id)))
  return threads.filter((a) => !(a.relation === 'subagent' && a.parent_thread && ids.has(a.parent_thread)) && !children.has(a.thread_id))
}

/** Open T3 threads that work for `a`: delegated tasks and native subagents with their own thread. */
export function subagentThreads(a: AgentThread, all: AgentThread[]): AgentThread[] {
  const own = new Set(a.children.map((c) => c.thread_id).filter(Boolean))
  return all.filter((c) => c.thread_id !== a.thread_id && (own.has(c.thread_id) || (c.relation === 'subagent' && c.parent_thread === a.thread_id)))
}

/** Live counts: main threads at work and subagents at work (own thread or transcript only), each one once. */
export function workingCounts(all: AgentThread[]): { roots: AgentThread[]; main: number; subs: number } {
  const visible = all.filter((a) => !a.snoozed)
  const roots = projectRoots(visible)
  const ids = new Set(visible.map((a) => a.thread_id))
  const isRoot = new Set(roots.map((a) => a.thread_id))
  const subs = visible.filter((a) => a.status === 'working' && !isRoot.has(a.thread_id)).length
    + visible.reduce((n, a) => n + a.children.filter((c) => c.status === 'running' && !(c.thread_id && ids.has(c.thread_id))).length, 0)
  return { roots, main: roots.filter((a) => a.status === 'working').length, subs }
}
