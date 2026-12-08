/**
 * Lane view: one row per agent, one column per resource group, one chip per thing touched.
 * The chip key is shared across agents so hovering one lights the same resource in every lane.
 * Pure functions, no React.
 */
import { LANE_ORDER, resLabel } from './categories'
import type { GraphAgent } from './graph'
import { t as text } from './i18n'
import { joinWith, lastSegment, sepOf, splitPath } from './pathUtil'
import { itemLabel, orderAgents, visibleTouch } from './resourceModel'
import type { ResGroup, Touch } from './types'

export interface Chip {
  key: string
  group: ResGroup
  label: string
  /** Full path or name, for the tooltip. */
  full: string
  n: number
  err: number
  last: string
  observed: boolean
  write: boolean
  ch: number
  /** Sub-items (tools, files, programs, hook events…) with their counts. */
  items: Map<string, number>
}

export interface Lane {
  a: GraphAgent
  depth: number
  project: string
  cells: Map<ResGroup, Chip[]>
}

export interface LaneModel {
  lanes: Lane[]
  columns: ResGroup[]
  /** Per chip key: the agents whose lane has it. */
  users: Map<string, Set<string>>
}

const last = lastSegment

function chipFor(t: Touch): { key: string; label: string; full: string; item: string } {
  const sep = sepOf(t.base || t.r || t.i)
  const join = (...parts: string[]) => joinWith(sep, ...parts)
  switch (t.g) {
    case 'instructions':
      return { key: `instructions|${t.i}`, label: itemLabel('instructions', t.i), full: t.i, item: '' }
    case 'memory':
      return { key: `memory|${t.i.toLowerCase()}`, label: itemLabel('memory', t.i), full: t.i, item: '' }
    case 'vault': {
      if (t.op === 'run') return { key: `vault|run|${t.i}`, label: text('resource.runs', { name: last(t.i) }), full: t.i, item: '' }
      const folder = join(t.base ?? '', t.r)
      const full = join(folder, t.i)
      return { key: `vault|${full}`, label: t.i ? t.i.replace(/\.md$/i, '') : `${last(folder)}${sep}`, full, item: '' }
    }
    case 'project': { // one chip per top-level folder of the working directory
      const top = splitPath(t.r)[0] ?? ''
      const full = join(t.base ?? '', top)
      return { key: `project|${full}`, label: top ? `${top}${sep}` : text('resource.root'), full, item: join(t.r, t.i) || text('resource.folder') }
    }
    case 'folder': { // other folders: first two levels ('C:\Tools\Common', '/home/u')
      const segs = splitPath(t.r)
      const depth = /^users$/i.test(segs[0] ?? '') ? 3 : 2
      const full = join(t.base ?? '', ...segs.slice(0, depth))
      return { key: `folder|${full.toLowerCase()}`, label: full, full, item: join(...segs.slice(depth), t.i) || text('resource.folder') }
    }
    case 'shell':
      return { key: `shell|${t.r}`, label: resLabel('shell', t.r), full: resLabel('shell', t.r), item: t.p || text('resource.misc') }
    case 'skill':
    case 'agent':
      return { key: `${t.g}|${t.r}`, label: t.r, full: t.r, item: t.i }
    default: // mcp, hook, internet
      return { key: `${t.g}|${t.r}`, label: resLabel(t.g, t.r), full: resLabel(t.g, t.r), item: t.i }
  }
}

export function buildLanes(agents: GraphAgent[], withInferred: boolean, hidden: ReadonlySet<ResGroup>): LaneModel {
  const users = new Map<string, Set<string>>()
  const used = new Set<ResGroup>()
  const lanes: Lane[] = []
  let project = ''
  for (const { a, depth } of orderAgents(agents)) {
    if (depth === 0) project = a.project ?? ''
    const cells = new Map<ResGroup, Map<string, Chip>>()
    for (const t of a.resources) {
      if (!visibleTouch(t, withInferred, hidden)) continue
      if (t.g === 'folder' && !t.i && !t.r && /^(?:[a-z]:\\?|\/)$/i.test(t.base ?? '')) continue
      const { key, label, full, item } = chipFor(t)
      const cell = cells.get(t.g) ?? new Map<string, Chip>()
      cells.set(t.g, cell)
      const c = cell.get(key) ?? { key, group: t.g, label, full, n: 0, err: 0, last: '', observed: false, write: false, ch: 0, items: new Map() }
      c.n += t.n
      c.err += t.err
      if (t.last > c.last) c.last = t.last
      if (t.ev === 'observed') c.observed = true
      if (t.op === 'write') c.write = true
      c.ch = Math.max(c.ch, t.ch ?? 0)
      if (item) c.items.set(item, (c.items.get(item) ?? 0) + t.n)
      cell.set(key, c)
      used.add(t.g)
      const u = users.get(key) ?? new Set<string>()
      u.add(a.id)
      users.set(key, u)
    }
    const sorted = new Map<ResGroup, Chip[]>()
    for (const [g, cell] of cells) sorted.set(g, [...cell.values()].sort((x, y) => y.last.localeCompare(x.last)))
    lanes.push({ a, depth, project, cells: sorted })
  }
  return { lanes, columns: LANE_ORDER.filter((g) => used.has(g)), users }
}
