import { useMemo, useState } from 'react'
import type { CSSProperties } from 'react'
import { fmtTokens } from '../api'
import { GROUPS } from '../categories'
import type { GraphAgent } from '../graph'
import { ago, t, tn } from '../i18n'
import { buildLanes } from '../laneModel'
import type { Chip } from '../laneModel'
import type { ResGroup } from '../types'
import { ProjectHeader } from './ProjectHeader'
import { Icon } from '../icons'

const HOT_MS = 20_000
const MAX_CHIPS = 6
const isHot = (ts: string, now: number) => !!ts && now - Date.parse(ts) < HOT_MS

function chipTitle(c: Chip, now: number, users: number): string {
  const head = `${GROUPS[c.group].label}: ${c.full}`
  const stats = `${tn('common.accesses', c.n)} · ${t('common.last', { ago: ago(c.last, now) })}${c.err ? ` · ${t('common.withError', { n: c.err })}` : ''}${c.ch ? ` · ~${fmtTokens(c.ch / 4)} tok` : ''}`
  const items = [...c.items].sort((a, b) => b[1] - a[1]).slice(0, 12).map(([k, n]) => `  · ${k}${n > 1 ? ` (${n}×)` : ''}`)
  const more = c.items.size > 12 ? [`  ${t('common.andMore', { n: c.items.size - 12 })}`] : []
  const shared = users > 1 ? [t('lanes.usedBy', { n: users })] : []
  const inferred = c.observed ? [] : [t('lanes.inferred')]
  return [head, stats, ...items, ...more, ...shared, ...inferred].join('\n')
}

export function LaneMap({ agents, now, onOpen, withInferred, hidden }: {
  agents: GraphAgent[]; now: number; onOpen?: (id: string) => void
  withInferred: boolean; hidden: ReadonlySet<ResGroup>
}) {
  const model = useMemo(() => buildLanes(agents, withInferred, hidden), [agents, withInferred, hidden])
  const [hover, setHover] = useState('')
  const [pinned, setPinned] = useState('')
  const [open, setOpen] = useState<Set<string>>(new Set())
  const focus = hover || pinned
  const cols = model.columns
  const grid = { gridTemplateColumns: `minmax(210px, 250px) repeat(${cols.length}, minmax(150px, 1fr))` } as CSSProperties

  const toggleCell = (k: string) => setOpen((s) => {
    const n = new Set(s)
    if (n.has(k)) n.delete(k); else n.add(k)
    return n
  })

  if (!cols.length) return <div className="lanes-empty muted">{t('lanes.empty')}</div>

  // A project header above the first top-level lane of each project (only when some lane has a project).
  const showProjects = model.lanes.some((l) => l.a.project)
  const headerAt = new Set<number>()
  let prevProject: string | null = null
  model.lanes.forEach(({ depth, project }, i) => {
    if (depth !== 0) return
    if (showProjects && project !== prevProject) headerAt.add(i)
    prevProject = project
  })
  const pinnedUsers = pinned ? [...(model.users.get(pinned) ?? [])] : []
  const pinnedChip = pinned ? model.lanes.flatMap((l) => [...l.cells.values()].flat()).find((c) => c.key === pinned) : undefined

  return (
    <div className="lanes-wrap">
      <div className={`lanes ${focus ? 'focusing' : ''}`} style={grid} role="table" aria-label={t('map.lanes')}>
        <div className="lh lh-agent" role="columnheader">{t('nav.agent')}</div>
        {cols.map((g) => (
          <div key={g} className="lh" role="columnheader" style={{ '--c': GROUPS[g].color } as CSSProperties}>
            <Icon name={GROUPS[g].icon} size={13} />{GROUPS[g].label}
          </div>
        ))}
        {model.lanes.map(({ a, depth, project, cells }, i) => {
          const header = headerAt.has(i)
          const rowLit = !!focus && cols.some((g) => cells.get(g)?.some((c) => c.key === focus))
          return (
            <div key={a.id} className="lrow-group" role="rowgroup" style={{ display: 'contents' }}>
              {header && <div className="lproj" style={{ gridColumn: `1 / span ${cols.length + 1}` }}><ProjectHeader name={project} /></div>}
              <div className={`lagent ${a.active ? 'hot' : ''} ${rowLit ? 'lit' : ''}`} role="rowheader"
                style={{ '--c': a.statusColor, paddingLeft: 12 + depth * 18 } as CSSProperties}>
                {depth > 0 && <Icon name="cornerDownRight" size={11} className="lsub" />}
                <button className="lagent-btn" onClick={() => onOpen?.(a.id)} title={`${a.title}\n${a.subtitle}`}>
                  <i className="ldot" />
                  <span className="lagent-text">
                    <span className="ltitle">{a.title}</span>
                    <span className="lsubtitle">{a.badge ? `${a.badge} · ` : ''}{a.subtitle}</span>
                  </span>
                </button>
              </div>
              {cols.map((g) => {
                const chips = cells.get(g) ?? []
                const ck = `${a.id}|${g}`
                const all = open.has(ck)
                const shown = all ? chips : chips.slice(0, MAX_CHIPS)
                return (
                  <div key={g} className={`lcell ${rowLit ? 'lit' : ''}`} role="cell" style={{ '--c': GROUPS[g].color } as CSSProperties}>
                    {shown.map((c) => {
                      const users = model.users.get(c.key)?.size ?? 1
                      const cls = [
                        'chip2', isHot(c.last, now) ? 'hot' : '', c.observed ? '' : 'inf', c.err ? 'err' : '',
                        focus === c.key ? 'lit' : focus ? 'dim' : '', pinned === c.key ? 'pin' : '',
                      ].join(' ')
                      return (
                        <button key={c.key} className={cls} title={chipTitle(c, now, users)}
                          onMouseEnter={() => setHover(c.key)} onMouseLeave={() => setHover('')}
                          onClick={() => setPinned(pinned === c.key ? '' : c.key)}>
                          <span className="clabel">{c.label}</span>
                          {c.write && <span className="cw" aria-label={t('lanes.writes')} role="img"><Icon name="pencil" size={10} /></span>}
                          {g === 'instructions' && c.ch > 0
                            ? <em>~{fmtTokens(c.ch / 4)}</em>
                            : c.n > 1 && <em>{c.n}</em>}
                          {users > 1 && <span className="cshared" aria-label={t('lanes.shared', { n: users })}>{users}</span>}
                        </button>
                      )
                    })}
                    {chips.length > MAX_CHIPS && (
                      <button className="chip2 more" onClick={() => toggleCell(ck)}>{all ? t('lanes.less') : `+${chips.length - MAX_CHIPS}`}</button>
                    )}
                  </div>
                )
              })}
            </div>
          )
        })}
      </div>
      {pinnedChip && (
        <div className="lanes-pin" style={{ '--c': GROUPS[pinnedChip.group].color } as CSSProperties}>
          <Icon name={GROUPS[pinnedChip.group].icon} size={13} />
          <strong title={pinnedChip.full}>{pinnedChip.full}</strong>
          <span className="muted">{t('lanes.usedByPinned')}</span>
          {pinnedUsers.map((id) => agents.find((x) => x.id === id)).filter(Boolean).map((x) => (
            <button key={x!.id} className="pill" style={{ '--c': x!.statusColor } as CSSProperties} onClick={() => onOpen?.(x!.id)}><i />{x!.title}</button>
          ))}
          <button className="icon-btn" onClick={() => setPinned('')} aria-label={t('lanes.unpin')}><Icon name="x" size={13} /></button>
        </div>
      )}
    </div>
  )
}
