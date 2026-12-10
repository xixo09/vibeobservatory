import { useLayoutEffect, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import { providerColor } from '../categories'
import { ago, t, tn } from '../i18n'
import { fleetProjects, localSessionActive, projectRoots } from '../fleetProjects'
import { href } from '../route'
import { STATUS } from '../status'
import type { AgentsResponse, AgentThread } from '../types'
import { AgentCard } from './FleetView'
import type { UiConfig } from './FleetView'
import { ProjectHeader } from './ProjectHeader'

/** A project that just finished stays in place this long, in case it starts again. */
const FINISHED_MS = 6000

interface Held { rank: number; since: number; attentionSince: string }
/** Place of a project on the page. Active ones take the full width, quiet ones share a row. */
interface Place { id: string; wide: boolean }
const sign = (places: Place[]) => places.map((p) => `${p.id}:${p.wide}`).join('|')
const isActive = (a: AgentThread) => a.status !== 'idle' || a.children.some((c) => c.status === 'running')

/**
 * Projects ordered by what they need: the user first (longest wait on top), then running or waiting, then quiet.
 * They only move when that changes, never with each action, and never under the pointer or keyboard focus.
 */
export function ProjectFleet({ data, now, ui }: { data: AgentsResponse; now: number; ui: UiConfig }) {
  const projects = fleetProjects(data.agents, data.projects, data.outside, now)
  const list = useRef<HTMLDivElement>(null)
  const positions = useRef(new Map<string, { x: number; y: number }>())
  const [previous, setPrevious] = useState(new Map<string, Held>())
  const [hover, setHover] = useState(false)
  const [focus, setFocus] = useState(false)
  const [order, setOrder] = useState<Place[]>([])

  const desired = projects.filter((p) => p.open_threads).map((p) => {
    const old = previous.get(p.id)
    const ended = p.rank === 2 && !!old && old.rank < 2
    const since = ended ? old.since || now : 0
    const holding = ended && now - since < FINISHED_MS
    let attentionSince = ''
    if (holding) attentionSince = old.attentionSince
    // A project already on top keeps its turn; a new request goes behind the ones that were waiting.
    else if (p.rank === 0) attentionSince = old?.rank === 0 ? old.attentionSince : old ? new Date(now).toISOString() : p.attentionSince
    return { id: p.id, title: p.title, rank: holding ? old.rank : p.rank, since, holding, attentionSince }
  })
  const finished = new Set(desired.filter((p) => p.holding).map((p) => p.id))
  const next: Place[] = [...desired]
    .sort((a, b) => a.rank - b.rank || (a.rank === 0 ? a.attentionSince.localeCompare(b.attentionSince) : 0)
      || a.title.localeCompare(b.title) || a.id.localeCompare(b.id))
    .map((p) => ({ id: p.id, wide: p.rank < 2 }))

  // Runs after every render on purpose (no deps): it records ranks and applies the new order unless the pointer
  // or focus holds it. Every write is guarded, so this settles in one extra render.
  // oxlint-disable-next-line react-hooks/exhaustive-deps
  useLayoutEffect(() => {
    const changed = desired.some((p) => {
      const old = previous.get(p.id)
      return old?.rank !== p.rank || old.since !== p.since || old.attentionSince !== p.attentionSince
    })
    // oxlint-disable-next-line react/set-state-in-effect
    if (changed) setPrevious(new Map(desired.map((p) => [p.id, { rank: p.rank, since: p.since, attentionSince: p.attentionSince }])))
    if (!hover && !focus && sign(order) !== sign(next)) setOrder(next)
  })

  // FLIP, measured inside the list: scrolling, or content appearing above, is not a move.
  const placed = sign(order)
  const animated = useRef('')
  useLayoutEffect(() => {
    const move = animated.current !== '' && animated.current !== placed && !window.matchMedia('(prefers-reduced-motion: reduce)').matches
    animated.current = placed
    for (const el of list.current?.querySelectorAll<HTMLElement>('[data-project]') ?? []) {
      const id = el.dataset.project!
      const at = { x: el.offsetLeft, y: el.offsetTop }
      const was = positions.current.get(id)
      if (move && was && (was.x !== at.x || was.y !== at.y)) {
        el.animate([{ transform: `translate(${was.x - at.x}px, ${was.y - at.y}px)` }, { transform: 'none' }], { duration: 450, easing: 'cubic-bezier(.2, .8, .2, 1)' })
      }
      positions.current.set(id, at)
    }
  })

  const byId = new Map(projects.map((p) => [p.id, p]))
  const known = new Set(order.map((p) => p.id))
  const shown = [...order, ...next.filter((p) => !known.has(p.id))]
  const visible = data.agents.filter((a) => !a.snoozed)
  const unused = projects.filter((p) => !p.open_threads).sort((a, b) => (b.last_used_at ?? '').localeCompare(a.last_used_at ?? ''))
  return (
    <>
      <div ref={list} className="project-fleet" onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}
        onFocusCapture={() => setFocus(true)} onBlurCapture={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setFocus(false) }}>
        {shown.map(({ id, wide }) => {
          const p = byId.get(id)
          if (!p?.open_threads) return null
          // Stable partition: keep creation order within active and idle families.
          const roots = projectRoots(p.threads, visible).sort((a, b) => Number(isActive(b)) - Number(isActive(a)))
          if (!roots.length && !p.sessions.length) return null // its only threads are subagents shown inside a parent of another project
          return (
            <section key={id} data-project={id} className={`fleet-project ${wide ? 'wide' : ''} ${p.rank === 0 ? 'needs-user' : p.rank === 1 ? 'running' : ''}`}>
              <header className="fleet-project-head">
                <ProjectHeader name={p.title} />
                {finished.has(id) && <span className="finished">{t('projects.finished')}</span>}
              </header>
              <div className="cards">
                {roots.map((a) => <AgentCard key={a.thread_id} a={a} now={now} ui={ui} agents={visible} />)}
                {p.sessions.map((s) => (
                  <a className="acard st-idle" key={s.session_key} href={href({ view: 'session', key: s.session_key })}
                    title={s.workspace?.worktree ?? s.cwd ?? undefined}>
                    <span className={`sdot small ${localSessionActive(s, now) ? 'pulse' : ''}`}
                      title={t('common.inferred')} style={{ background: localSessionActive(s, now) ? STATUS.working.color : STATUS.idle.color }} />
                    <span className="acard-main">
                      <b>{s.display_title || s.agent_label}</b>
                      <span className="muted small">{s.workspace?.worktree || s.cwd}</span>
                      <span className="ptag mini" style={{ '--c': providerColor(s.profile) } as CSSProperties}>{s.agent_label}</span>
                    </span>
                    <span className="muted small">{ago(s.last_at, now)}</span>
                  </a>
                ))}
              </div>
            </section>
          )
        })}
      </div>
      {unused.length > 0 && (
        <details className="unused-projects">
          <summary>{tn('projects.unused', unused.length)}</summary>
          <div className="unused-grid">
            {unused.map((p) => <div key={p.id}><ProjectHeader name={p.title} /><span className="muted">{p.last_used_at ? ago(p.last_used_at, now) : '—'}</span></div>)}
          </div>
        </details>
      )}
    </>
  )
}
