import type { AgentsResponse, AgentThread, ChildAgent, ChildStatus, SessionSummary } from './types'

function placeholderSession(a: AgentThread): SessionSummary {
  return {
    session_key: `t3:${a.thread_id}`, provider: '', profile: '', agent_kind: 'subagent', agent_type: null,
    parent_session_key: null, link_kind: 'subagent', agent_label: '', project: a.project, display_title: a.title,
    cwd: null, scope: null, model: null, entrypoint: null, started_at: a.created_at, last_at: a.updated_at,
    responses: 0, initial_context: null, current_context: null, peak_context: null, output_tokens: null,
    input_total: null, compactions: 0, event_count: 0, t3_thread_id: a.thread_id,
  }
}

/** A T3 subagent thread seen as a child of its parent (status from T3, so observed). */
function asChild(a: AgentThread): ChildAgent {
  const status: ChildStatus = a.status === 'working' || a.status === 'waiting' || a.status === 'approval' ? 'running' : a.status === 'error' ? 'error' : 'done'
  const s = a.session ?? placeholderSession(a)
  return {
    ...s,
    display_title: a.title || s.display_title,
    thread_id: a.thread_id,
    launched_at: a.created_at ?? s.started_at,
    status,
    status_evidence: 'observed',
    finished_at: status === 'running' ? null : a.status_since ?? s.last_at ?? a.updated_at,
    finished_evidence: status === 'running' ? null : 'observed',
  }
}

/**
 * Provider-native subagents that T3 shows as threads of their own (thread:subagent:*) but that the server
 * could not tie to a launch in the parent's transcript (Antigravity, Codex) are added to the parent's
 * children[], so every view folds them under it instead of listing them as open threads.
 * Delegations (threads started by another thread) are not subagents and stay visible.
 */
export function foldSubagentThreads(r: AgentsResponse): AgentsResponse {
  const byId = new Map(r.agents.map((a) => [a.thread_id, a]))
  const listed = new Set(r.agents.flatMap((a) => a.children.map((c) => c.thread_id).filter(Boolean)))
  const extra = new Map<string, ChildAgent[]>()
  for (const a of r.agents) {
    if (!(a.relation === 'subagent' || a.is_subagent) || !a.parent_thread || listed.has(a.thread_id)) continue
    if (!byId.has(a.parent_thread) || a.parent_thread === a.thread_id) continue
    extra.set(a.parent_thread, [...(extra.get(a.parent_thread) ?? []), asChild(a)])
  }
  if (!extra.size) return r
  return { ...r, agents: r.agents.map((a) => (extra.has(a.thread_id) ? { ...a, children: [...a.children, ...extra.get(a.thread_id)!] } : a)) }
}
