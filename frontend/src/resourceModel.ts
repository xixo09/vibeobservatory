/**
 * Turns the touches of a set of agents into a resource map: one node per thing touched
 * (MCP server, skill, domain, folder…), folder trees per root, and positions for React Flow.
 * Pure functions, no React.
 */
import { GROUPS, OPS, resLabel } from './categories'
import type { GraphAgent } from './graph'
import { t as text } from './i18n'
import { joinWith, lastSegment, sepOf, splitPath } from './pathUtil'
import type { ResGroup, Touch } from './types'

export interface ResItem {
  name: string
  ops: Set<string>
  n: number
  err: number
  last: string
  observed: boolean
  ch: number
  agents: Set<string>
  /** Reads only (rereads signal). */
  reads: number
  /** Characters returned by the tool (estimated tokens: sz / 4). */
  sz: number
  /** Search patterns gathered in a single «searches» line. */
  pats?: Set<string>
}

/** Search patterns ('(?i)keepass|kdbx', '*.md') are not files: they share one line per folder.
 *  This is a stable id; itemName() gives the text to show. */
export const SEARCH_ITEM = '(searches)'
export const itemName = (name: string) => (name.endsWith(SEARCH_ITEM) ? name.slice(0, -SEARCH_ITEM.length) + text('resource.searches') : name)
const PATTERN_RX = /[*?|^$[\]{}]|\(\?|\\[dswbDSWB.]/
const fileItem = (t: Touch) => (t.op === 'search' && t.i && PATTERN_RX.test(t.i) ? SEARCH_ITEM : t.i)

/** Deepest touch of an item: what it says about the file at a glance. */
export type Depth = 'write' | 'read' | 'search' | 'other'
export function itemDepth(it: ResItem): Depth {
  if (it.ops.has('write')) return 'write'
  if (it.ops.has('read') || it.ops.has('load')) return 'read'
  if (it.ops.has('search')) return 'search'
  return 'other'
}
export const DEPTH_COLOR: Record<Depth, string> = { write: OPS.write.color, read: OPS.read.color, search: OPS.read.color, other: 'var(--data-shell)' }
export const depthLabel = (it: ResItem) => text(`depth.${itemDepth(it)}`)

/** Groups that can fold into one card (one line per skill, hook, command intent, server or task). */
export const GROUPABLE: ResGroup[] = ['skill', 'hook', 'shell', 'mcp', 'agent']
/** Always one card: Internet, one line per domain. */
const ALWAYS_GROUPED: ResGroup[] = ['internet']
const DEFAULT_GROUPED: ReadonlySet<ResGroup> = new Set(GROUPABLE)
/** Folder cards down to this depth (a top folder and its subfolders); deeper subfolders become lines of their folder. */
export const FOLDER_DEPTH = 2

/** Slim (one-line) agent cards from this many agents on. */
export const SLIM_FROM = 7
export const SLIM_H = 42
export const VERIFY_INTENTS = new Set(['tests', 'build', 'verify'])
/** Notes, logs and state files: writing them after a check leaves nothing unverified. */
const NOTE_FILE = /\.(md|markdown|txt|log|rst)$/i
export const REREAD_MIN = 4

export interface BuildOptions {
  /** Groups folded into a single card (default: skills, hooks and commands). */
  grouped?: ReadonlySet<ResGroup>
  /** Commands by intent (tests, build…) instead of by program family. */
  intent?: boolean
  /** One-line agent cards when there are many agents. */
  slim?: boolean
  /** Folder cards down to this depth (default FOLDER_DEPTH; 0 = every folder a card). */
  folderDepth?: number
  /** Folder cards unfolded one more level (double click). */
  openFolders?: ReadonlySet<string>
  /** 'fleet': tools left of the threads and folders right of them; 'tree' (focus, embedded): agents, then every resource. */
  layout?: 'fleet' | 'tree'
  /** Summary cards: a header and one line with the latest items (the full list is in the inspector). */
  compact?: boolean
}

export interface AgentAudit {
  errors: number
  /** Intent of a test, build or check whose latest run failed with no later successful run. */
  failedCheck: string
  lastWrite: string
  lastVerify: string
  verifyKind: string
  /** Wrote code (not notes or state files) after its last test, build or check. */
  writeAfterVerify: boolean
  /** Estimated tokens returned by its tools in the window. */
  tokens: number
}

/** Process signals for one agent, from its touches (only primary touches count errors and size). */
export function auditAgent(touches: Touch[]): AgentAudit {
  const a: AgentAudit = { errors: 0, failedCheck: '', lastWrite: '', lastVerify: '', verifyKind: '', writeAfterVerify: false, tokens: 0 }
  const fail = new Map<string, string>()
  const ok = new Map<string, string>()
  const later = (m: Map<string, string>, k: string, ts = '') => { if (ts > (m.get(k) ?? '')) m.set(k, ts) }
  for (const t of touches) {
    if (t.ev !== 'inferred') a.errors += t.err
    a.tokens += (t.sz ?? 0) / 4
    if (t.op === 'write' && t.i && !NOTE_FILE.test(t.i) && t.last > a.lastWrite) a.lastWrite = t.last
    if (t.g === 'shell' && t.it && VERIFY_INTENTS.has(t.it)) {
      if (t.last > a.lastVerify) { a.lastVerify = t.last; a.verifyKind = t.it }
      if (t.err) { later(fail, t.it, t.le ?? t.last); later(ok, t.it, t.lo) } else later(ok, t.it, t.last)
    }
  }
  let failedAt = ''
  for (const [it, ts] of fail) if (ts > (ok.get(it) ?? '') && ts > failedAt) { failedAt = ts; a.failedCheck = it }
  a.writeAfterVerify = !!a.lastVerify && a.lastWrite > a.lastVerify
  return a
}

export interface ResNode {
  id: string
  group: ResGroup
  kind: 'res' | 'folder' | 'instr'
  label: string
  path: string
  items: Map<string, ResItem>
  n: number
  /** n plus everything below it (folders). */
  total: number
  /** Characters returned, this node and (folders) everything below it. */
  sz: number
  totalSz: number
  err: number
  last: string
  observed: boolean
  agents: Set<string>
  parent?: string
  root?: string
  isRoot?: boolean
  children: string[]
  /** Shell families: runs per program or script. */
  progs?: Map<string, number>
  /** One card per file (instructions, memory): no item lines, the file is the card. */
  single?: boolean
  /** Where a single card's file lives, shown small after its name ('Redes › Fortinet'). */
  sub?: string
  /** Touched subfolders shown as lines of this card instead of cards of their own. */
  hiddenFolders?: number
  x: number
  y: number
  w: number
  h: number
}

export interface AgentPos { a: GraphAgent; x: number; y: number; depth: number }
export interface ProjectBox { name: string; x: number; y: number; w: number; h: number; count: number }
/** Frame around the separate cards of one group (commands, hooks, skills), so they read as one block. */
export interface BlockBox { group: ResGroup; x: number; y: number; w: number; h: number; count: number }
export interface AgentLink { agent: string; node: string; group: ResGroup; last: string; observed: boolean; n: number }

export interface MapModel {
  nodes: Map<string, ResNode>
  /** Frames around the threads of each project (fleet layout). */
  projects: ProjectBox[]
  blocks: BlockBox[]
  agents: AgentPos[]
  links: AgentLink[]
  /** Per agent: every node it touched, plus the ancestors of touched folders. */
  reach: Map<string, Set<string>>
  /** Highest access count of a single item (heat scale). */
  maxItemN: number
  agentW: number
  agentH: number
  /** Bounding box of everything drawn. */
  minX: number
  minY: number
  width: number
  height: number
}

export const AGENT_W = 250
export const AGENT_H = 60
const SLIM_W = 224
const RES_W = 230
const FOLDER_W = 240
const INSTR_W = 320
const SUMMARY_W = 224
const SUMMARY_INSTR_W = SUMMARY_W
const SUMMARY_FOLDER_W = 256 // room for the name next to the pulse, depth and count badges
/** Summary card: header and one line of items. */
export const SUMMARY_H = 56
const TREE_GAP = 56
const ROW_GAP = 12
const AGENT_GAP = 22
/** Columns of the agent tree (parent → children). */
const DEPTH_GAP = 64
/** Agents ↔ resource cards, and between columns of cards. */
const COL_GAP = 110
const ZONE_GAP = 40
/** Cards stack in one column up to this height (or the agents' height if taller) before a second column. */
const ZONE_MIN_H = 520
/** Leaf children of one parent in a single column up to this many; more become a grid. */
const GRID_ROWS = 10
const PROJ_PAD = 10
const PROJ_HEAD = 30
const PROJ_GAP = 12
export const MAX_LINES = 3
export const MAP_LEFT_GROUPS: ResGroup[] = ['instructions', 'memory', 'skill', 'hook', 'mcp', 'agent', 'internet', 'shell', 'vault']
/** Groups whose separate cards sit together inside a frame. */
const BLOCK_GROUPS: ResGroup[] = ['shell', 'mcp', 'instructions', 'hook', 'skill', 'memory', 'vault']
/** Groups drawn as one card per file, so each link shows which file an agent loaded. */
const PER_FILE: ResGroup[] = ['instructions', 'memory']
const SINGLE_W = 280
/** Cards per block before the rest fold into a «+N» card. */
const BLOCK_MAX = 20
const MORE = '+more'
/** Tool columns, left to right on screen: commands, MCP (with subagents and Internet), the vault, then the agent's own setup. */
const TOOL_COLUMNS: ResGroup[][] = [['shell'], ['mcp', 'agent', 'internet'], ['vault'], ['instructions', 'hook', 'skill', 'memory']]
const BLOCK_PAD = 10
const BLOCK_HEAD = 30
const BLOCK_GAP = 8

const RIGHT: ResGroup[] = ['project', 'vault', 'folder']
const DRIVE_ROOT = /^[a-z]:\\?$/i

function newNode(id: string, group: ResGroup, kind: ResNode['kind'], label: string, path: string): ResNode {
  return { id, group, kind, label, path, items: new Map(), n: 0, total: 0, sz: 0, totalSz: 0, err: 0, last: '', observed: false, agents: new Set(), children: [], x: 0, y: 0, w: 0, h: 0 }
}

function addItem(node: ResNode, t: Touch, agent: string, name: string) {
  const it = node.items.get(name) ?? { name, ops: new Set(), n: 0, err: 0, last: '', observed: false, ch: 0, agents: new Set(), reads: 0, sz: 0 }
  it.ops.add(t.op)
  it.n += t.n
  if (t.op === 'read') it.reads += t.n
  it.sz += t.sz ?? 0
  node.sz += t.sz ?? 0
  it.err += t.err
  if (t.last > it.last) it.last = t.last
  if (t.ev === 'observed') it.observed = true
  it.ch = Math.max(it.ch, t.ch ?? 0)
  it.agents.add(agent)
  if (t.i && name.endsWith(SEARCH_ITEM)) (it.pats ??= new Set()).add(t.i)
  node.items.set(name, it)
  if (t.op !== 'result') node.n += t.n // a domain seen in search results is not one more access
  node.err += t.err
  if (t.last > node.last) node.last = t.last
  if (t.ev === 'observed') node.observed = true
  node.agents.add(agent)
}

export function itemLimit(node: ResNode): number {
  if (node.kind === 'instr') return 3
  if (node.group === 'skill' || node.group === 'hook') return 5
  if (node.id.endsWith('|*') && node.kind === 'res' && !node.progs) return 5 // folded Internet, MCP or Agents
  return node.progs ? 4 : MAX_LINES
}

function size(node: ResNode, compact: boolean) {
  if (node.single) { node.w = SINGLE_W; node.h = 48; return }
  if (compact) {
    node.w = node.kind === 'instr' ? SUMMARY_INSTR_W : node.kind === 'folder' ? SUMMARY_FOLDER_W : SUMMARY_W
    node.h = SUMMARY_H
    return
  }
  node.w = node.kind === 'instr' ? INSTR_W : node.kind === 'folder' ? FOLDER_W : RES_W
  const named = node.progs ? node.progs.size : [...node.items.keys()].filter(Boolean).length
  const limit = itemLimit(node)
  const l = Math.min(named, limit) + (named > limit ? 1 : 0)
  node.h = node.kind === 'instr' ? 54 + l * 20 : 48 + l * 18 + (l ? 6 : 0)
}

function basename(p: string): string {
  return p === '/' ? p : lastSegment(p)
}

interface Trie {
  seg: string
  key: string
  /** Separator of the tree ('\' for Windows roots, '/' for POSIX ones). */
  sep: string
  isRoot: boolean
  children: Map<string, Trie>
  hits: { t: Touch; agent: string }[]
  emitted?: string
}

/** Top-level agents grouped by project (first-seen order), each followed by its children, indented. */
export function orderAgents(agents: GraphAgent[]): { a: GraphAgent; depth: number }[] {
  const byId = new Map(agents.map((a) => [a.id, a]))
  const ordered: { a: GraphAgent; depth: number }[] = []
  const seen = new Set<string>()
  const visit = (a: GraphAgent, depth: number) => {
    if (seen.has(a.id)) return
    seen.add(a.id)
    ordered.push({ a, depth })
    for (const c of agents.filter((x) => x.parentId === a.id)) visit(c, depth + 1)
  }
  const isRoot = (a: GraphAgent) => !a.parentId || !byId.has(a.parentId)
  const projOrder: string[] = []
  for (const a of agents) {
    const p = a.project ?? ''
    if (isRoot(a) && !projOrder.includes(p)) projOrder.push(p)
  }
  for (const p of projOrder) for (const a of agents) if ((a.project ?? '') === p && isRoot(a)) visit(a, 0)
  for (const a of agents) visit(a, 0)
  return ordered
}

/** Whether a touch is drawn with the current filters. */
export function visibleTouch(t: Touch, withInferred: boolean, hidden: ReadonlySet<ResGroup>): boolean {
  if (hidden.has(t.g)) return false
  return withInferred || !(t.ev === 'inferred' && (t.op === 'cmd' || t.c))
}

export function buildModel(agents: GraphAgent[], withInferred: boolean, hidden: ReadonlySet<ResGroup> = new Set(),
  opts: BuildOptions = {}): MapModel {
  const folded = opts.grouped ?? DEFAULT_GROUPED
  const folderDepth = opts.folderDepth ?? FOLDER_DEPTH
  const nodes = new Map<string, ResNode>()
  const links = new Map<string, AgentLink>()
  const reach = new Map<string, Set<string>>()
  const tries = new Map<ResGroup, Map<string, Trie>>()

  const link = (agent: string, node: string, group: ResGroup, t: Touch) => {
    const k = `${agent}>${node}`
    const l = links.get(k) ?? { agent, node, group, last: '', observed: false, n: 0 }
    l.n += t.n
    if (t.last > l.last) l.last = t.last
    if (t.ev === 'observed') l.observed = true
    links.set(k, l)
  }

  for (const a of agents) {
    for (const t of a.resources) {
      if (!visibleTouch(t, withInferred, hidden)) continue
      // A file command already shows in its folders; «Commands» keeps only real programs.
      if (t.abs && withInferred && !hidden.has('folder') && !hidden.has('project') && !hidden.has('vault')) continue
      const info = GROUPS[t.g]
      if (!info) continue
      if (t.g === 'vault') {
        // Notes, not folders: one card per note (Detail) or per top-level area (Summary); searches and listings in one card.
        const base = t.base || '?'
        const note = t.op !== 'search' && t.op !== 'run' && /\.[a-z0-9]+$/i.test(t.i)
        const parts = splitPath(t.r)
        const area = parts[0] || basename(base)
        const id = !note ? `vault|${base}|search` : opts.compact ? `vault|${base}|area|${area}` : `vault|${joinWith(sepOf(base), base, t.r, t.i)}`
        let node = nodes.get(id)
        if (!node) {
          const label = !note ? text('map.vaultSearches') : opts.compact ? area : t.i.replace(/\.md$/i, '')
          node = newNode(id, 'vault', 'res', label, note && !opts.compact ? joinWith(sepOf(base), base, t.r, t.i) : base)
          if (note && !opts.compact) { node.single = true; node.sub = parts.join(' › ') || basename(base) }
          nodes.set(id, node)
        }
        addItem(node, t, a.id, note ? (opts.compact ? joinWith(sepOf(base), ...parts.slice(1), t.i) : t.i) : t.i || t.r || basename(base))
        link(a.id, id, 'vault', t)
        const r = reach.get(a.id) ?? new Set<string>()
        r.add(id)
        reach.set(a.id, r)
        continue
      }
      if (info.tree) {
        const base = t.base || splitPath(t.r)[0] || '?'
        const sep = sepOf(base)
        const groupTries = tries.get(t.g) ?? new Map<string, Trie>()
        tries.set(t.g, groupTries)
        let cur = groupTries.get(base)
        if (!cur) {
          cur = { seg: base, key: base, sep, isRoot: true, children: new Map(), hits: [] }
          groupTries.set(base, cur)
        }
        for (const seg of splitPath(t.r)) {
          let next: Trie | undefined = cur.children.get(seg)
          if (!next) {
            next = { seg, key: joinWith(sep, cur.key, seg), sep, isRoot: false, children: new Map(), hits: [] }
            cur.children.set(seg, next)
          }
          cur = next
        }
        cur.hits.push({ t, agent: a.id })
        continue
      }
      const grouped = folded.has(t.g) || ALWAYS_GROUPED.includes(t.g)
      const allCommands = grouped && t.g === 'shell'
      const byIntent = t.g === 'shell' && !!opts.intent && !!t.it
      const res = byIntent ? t.it! : t.r
      const resName = resLabel(t.g, res, byIntent)
      const file = PER_FILE.includes(t.g) ? t.i || t.r : ''
      // Summary: one card per folder (its files as lines); Detail: one card per file.
      const dir = file && opts.compact ? splitPath(file).slice(0, -1) : []
      const dirPath = dir.length ? joinWith(sepOf(file), ...dir) : ''
      const id = dirPath ? `${t.g}|dir|${dirPath}` : file ? `${t.g}|${file}` : grouped ? `${t.g}|*` : `${t.g}|${res}`
      let node = nodes.get(id)
      if (!node) {
        const label = dirPath ? dir.slice(-2).join(sepOf(file)) : file ? itemLabel(t.g, file) : grouped ? info.label : resName
        node = newNode(id, t.g, t.g === 'instructions' ? 'instr' : 'res', label, dirPath || file || label)
        node.single = !!file && !dirPath
        nodes.set(id, node)
      }
      // Subagent launches keep their task. Grouped cards keep the destination in each item;
      // folded Internet and MCP list one line per domain or server.
      // Hooks show only which hook ran (its event and timing are not worth a line).
      const name = t.g === 'hook' ? (grouped ? resName : '')
        : grouped ? (t.g === 'internet' || t.g === 'mcp' ? resName : [resName, t.i].filter(Boolean).join(' · ')) : t.i
      addItem(node, t, a.id, t.g === 'agent' && t.op !== 'spawn' && t.op !== 'message' ? '' : name)
      if (t.g === 'shell') {
        node.progs ??= new Map()
        const p = allCommands ? resName : t.p || text('resource.misc')
        node.progs.set(p, (node.progs.get(p) ?? 0) + t.n)
      }
      link(a.id, id, t.g, t)
      const r = reach.get(a.id) ?? new Set<string>()
      r.add(id)
      reach.set(a.id, r)
    }
  }

  // Folder trees: compress chains of single-child folders without hits ('C:\Users\x\.codex').
  for (const [group, roots] of tries) {
    const reachUp = (agent: string, node: ResNode) => {
      const r = reach.get(agent) ?? new Set<string>()
      for (let cur: ResNode | undefined = node; cur; cur = cur.parent ? nodes.get(cur.parent) : undefined) r.add(cur.id)
      reach.set(agent, r)
    }
    const emit = (tr: Trie, parent: string | undefined, prefix: string, rootId: string | undefined, depth = 0) => {
      if (group === 'folder' && tr.isRoot && (DRIVE_ROOT.test(tr.seg) || tr.seg === '/')) {
        for (const child of tr.children.values()) emit(child, undefined, '', undefined)
        // Files genuinely stored at the root still have a destination. Bare drive hits are omitted.
        if (tr.hits.some(({ t }) => t.i)) emit({ ...tr, seg: text('resource.rootFiles'), isRoot: false, children: new Map(), hits: tr.hits.filter(({ t }) => t.i) }, undefined, '', undefined)
        return
      }
      const keepRoot = tr.isRoot && group !== 'folder'
      if (!keepRoot && tr.hits.length === 0 && tr.children.size === 1) {
        emit([...tr.children.values()][0], parent, `${prefix}${tr.seg}${tr.seg.endsWith(tr.sep) ? '' : tr.sep}`, rootId, depth)
        return
      }
      const id = `${group}|${tr.key}`
      const label = keepRoot ? basename(tr.seg) : `${prefix}${tr.seg}`
      const node = newNode(id, group, 'folder', label, tr.key)
      node.parent = parent
      node.root = rootId ?? id
      node.isRoot = !parent
      nodes.set(id, node)
      if (parent) nodes.get(parent)!.children.push(id)
      tr.emitted = id
      for (const h of tr.hits) {
        addItem(node, h.t, h.agent, fileItem(h.t))
        link(h.agent, node.root, group, h.t)
        reachUp(h.agent, node)
      }
      // Deep branches fold into their folder: one line per file, named from the folder ('components\\ResourceMap.tsx').
      if (folderDepth && depth >= folderDepth - 1 && tr.children.size && !opts.openFolders?.has(id)) {
        let hiddenFolders = 0
        const absorb = (sub: Trie, rel: string) => {
          if (sub.hits.length) hiddenFolders++
          for (const h of sub.hits) {
            const file = fileItem(h.t)
            addItem(node, h.t, h.agent, file ? `${rel}${tr.sep}${file}` : `${rel}${tr.sep}`)
            link(h.agent, node.root!, group, h.t)
            reachUp(h.agent, node)
          }
          for (const c of sub.children.values()) absorb(c, `${rel}${tr.sep}${c.seg}`)
        }
        for (const c of tr.children.values()) absorb(c, c.seg)
        node.hiddenFolders = hiddenFolders
        return
      }
      for (const child of [...tr.children.values()].sort((x, y) => x.seg.localeCompare(y.seg))) emit(child, id, '', node.root, depth + 1)
    }
    for (const root of [...roots.values()].sort((x, y) => x.key.localeCompare(y.key))) emit(root, undefined, '', undefined)
  }

  // Blocks show their busiest cards; the rest fold into one «+N» card (its lines and the side panel list them all).
  for (const g of BLOCK_GROUPS) {
    const list = [...nodes.values()].filter((n) => n.group === g && !n.id.endsWith('|*') && !n.isRoot && n.kind !== 'folder')
    if (list.length <= BLOCK_MAX) continue
    list.sort((x, y) => y.n - x.n || y.last.localeCompare(x.last))
    const rest = list.slice(BLOCK_MAX - 1)
    const moreId = `${g}|${MORE}`
    const more = newNode(moreId, g, g === 'instructions' ? 'instr' : 'res', text('map.moreCards', { n: rest.length }), text('map.moreCards', { n: rest.length }))
    const gone = new Set(rest.map((n) => n.id))
    for (const n of rest) {
      for (const it of n.items.values()) {
        const name = it.name || n.label
        const o = more.items.get(name)
        if (!o) { more.items.set(name, { ...it, name, ops: new Set(it.ops), agents: new Set(it.agents) }); continue }
        for (const op of it.ops) o.ops.add(op)
        for (const a of it.agents) o.agents.add(a)
        o.n += it.n; o.err += it.err; o.reads += it.reads; o.sz += it.sz; o.ch = Math.max(o.ch, it.ch)
        if (it.last > o.last) o.last = it.last
        o.observed ||= it.observed
      }
      more.n += n.n; more.err += n.err; more.sz += n.sz
      if (n.last > more.last) more.last = n.last
      more.observed ||= n.observed
      for (const a of n.agents) more.agents.add(a)
      nodes.delete(n.id)
    }
    nodes.set(moreId, more)
    for (const [k, l] of [...links]) {
      if (!gone.has(l.node)) continue
      links.delete(k)
      const nk = `${l.agent}>${moreId}`
      const o = links.get(nk)
      if (!o) { links.set(nk, { ...l, node: moreId }); continue }
      o.n += l.n
      if (l.last > o.last) o.last = l.last
      o.observed ||= l.observed
    }
    for (const r of reach.values()) {
      let hit = false
      for (const id of gone) if (r.delete(id)) hit = true
      if (hit) r.add(moreId)
    }
  }
  for (const n of nodes.values()) size(n, !!opts.compact)
  const total = (n: ResNode): void => {
    n.total = n.n
    n.totalSz = n.sz
    for (const c of n.children) {
      const child = nodes.get(c)!
      total(child)
      n.total += child.total
      n.totalSz += child.totalSz
    }
  }
  for (const n of nodes.values()) if (!n.parent) total(n)
  let maxItemN = 1
  for (const n of nodes.values()) if (n.kind === 'folder' || n.group === 'memory') for (const it of n.items.values()) maxItemN = Math.max(maxItemN, it.n)

  // ---------- agents, left to right: each parent, then its children in the next column (a grid when many)
  const ordered = orderAgents(agents)
  const slim = !!opts.slim && agents.length >= SLIM_FROM
  const agentW = slim ? SLIM_W : AGENT_W
  const agentH = slim ? SLIM_H : AGENT_H
  const fleet = opts.layout === 'fleet'
  const kids = new Map<string, GraphAgent[]>()
  for (const { a, depth } of ordered) {
    if (depth === 0 || !a.parentId) continue
    kids.set(a.parentId, [...(kids.get(a.parentId) ?? []), a])
  }
  const slot = new Map<string, { col: number; y: number }>()
  const step = agentH + AGENT_GAP
  let maxCol = 0
  let blockCol = 0
  const place = (a: GraphAgent, col: number, top: number): number => {
    maxCol = Math.max(maxCol, col)
    blockCol = Math.max(blockCol, col)
    const ch = kids.get(a.id) ?? []
    if (!ch.length) { slot.set(a.id, { col, y: top }); return top + agentH }
    let bottom = top
    if (ch.length > GRID_ROWS && ch.every((c) => !kids.get(c.id)?.length)) {
      // Many leaf children: a grid whose columns are offset by half a row, so every line from the parent
      // runs through a gap instead of behind a sibling (siblings never look chained).
      const cols = Math.ceil(ch.length / GRID_ROWS)
      const rows = Math.ceil(ch.length / cols)
      ch.forEach((c, i) => {
        const k = Math.floor(i / rows)
        slot.set(c.id, { col: col + 1 + k, y: top + (i % rows) * step + (k % 2 ? step / 2 : 0) })
        maxCol = Math.max(maxCol, col + 1 + k)
        blockCol = Math.max(blockCol, col + 1 + k)
      })
      bottom = top + rows * step - AGENT_GAP + (cols > 1 ? step / 2 : 0)
    } else {
      let y = top
      for (const c of ch) { bottom = place(c, col + 1, y); y = bottom + AGENT_GAP }
    }
    slot.set(a.id, { col, y: top + Math.max(0, (bottom - top - agentH) / 2) })
    return Math.max(bottom, top + agentH)
  }
  const colX = (col: number) => col * (agentW + DEPTH_GAP)
  const roots = ordered.filter((o) => o.depth === 0).map((o) => o.a)
  const projects: ProjectBox[] = []
  let top = 0
  if (fleet) {
    // One frame per project around its threads (first-seen order).
    const byProject = new Map<string, GraphAgent[]>()
    for (const a of roots) byProject.set(a.project ?? '', [...(byProject.get(a.project ?? '') ?? []), a])
    for (const [name, list] of byProject) {
      const frameTop = top
      top += PROJ_HEAD
      blockCol = 0
      for (const a of list) top = place(a, 0, top) + AGENT_GAP
      top += PROJ_PAD - AGENT_GAP
      projects.push({ name, x: -PROJ_PAD, y: frameTop, w: colX(blockCol) + agentW + PROJ_PAD * 2, h: top - frameTop, count: list.length })
      top += PROJ_GAP
    }
    top -= PROJ_GAP
  } else {
    for (const a of roots) top = place(a, 0, top) + AGENT_GAP * 2
    top -= AGENT_GAP * 2
  }
  const agentPos: AgentPos[] = ordered.map(({ a, depth }) => {
    const s = slot.get(a.id) ?? { col: depth, y: 0 }
    return { a, depth, x: colX(s.col), y: s.y }
  })
  const agentsRight = colX(maxCol) + agentW
  const agentsBottom = Math.max(agentH, top)

  // ---------- resources: each card (or folder tree) next to the agents that use it, in columns
  const agentY = new Map(agentPos.map((p) => [p.a.id, p.y + agentH / 2]))
  const want = (ids: Set<string>): number => {
    let sum = 0
    let weight = 0
    for (const l of links.values()) {
      const ay = agentY.get(l.agent)
      if (ay == null || !ids.has(l.node)) continue
      const k = 1 + Math.log2(l.n + 1)
      sum += ay * k
      weight += k
    }
    return weight ? sum / weight : agentsBottom / 2
  }
  const unit = (key: string, members: ResNode[], w: number, h: number): Unit =>
    ({ key, members, w, h, want: want(new Set(members.map((m) => m.id))), x: 0, y: 0 })
  const toolUnits: Unit[] = []
  const blockUnits = new Map<Unit, ResGroup>()
  const unitGroup = new Map<Unit, ResGroup>()
  for (const g of MAP_LEFT_GROUPS) {
    const list = [...nodes.values()].filter((x) => x.group === g).sort((x, y) => x.label.localeCompare(y.label))
    if (BLOCK_GROUPS.includes(g) && list.length && !list[0].id.endsWith('|*')) {
      // Separate cards of one group, stacked inside a frame (busiest first).
      list.sort((x, y) => Number(x.id.endsWith(MORE)) - Number(y.id.endsWith(MORE)) || y.n - x.n || x.label.localeCompare(y.label))
      const w = Math.max(...list.map((n) => n.w))
      let y = BLOCK_HEAD
      for (const n of list) { n.w = w; n.x = BLOCK_PAD; n.y = y; y += n.h + BLOCK_GAP }
      const u = unit(`block|${g}`, list, w + BLOCK_PAD * 2, y - BLOCK_GAP + BLOCK_PAD)
      blockUnits.set(u, g)
      unitGroup.set(u, g)
      toolUnits.push(u)
      continue
    }
    for (const n of list) {
      n.x = 0
      n.y = 0
      const u = unit(n.id, [n], n.w, n.h)
      unitGroup.set(u, g)
      toolUnits.push(u)
    }
  }
  const treeUnit = (root: ResNode): Unit => {
    let maxDepth = 0
    const colW = Math.max(...[...nodes.values()].filter((n) => (n.root ?? n.id) === root.id).map((n) => n.w))
    const placeTree = (n: ResNode, depth: number, at: number): number => {
      maxDepth = Math.max(maxDepth, depth)
      n.x = depth * (colW + TREE_GAP)
      if (!n.children.length) { n.y = at; return n.h + ROW_GAP }
      let used = 0
      for (const c of n.children) used += placeTree(nodes.get(c)!, depth + 1, at + used)
      n.y = at + Math.max(0, (used - ROW_GAP - n.h) / 2)
      return Math.max(used, n.h + ROW_GAP)
    }
    const h = placeTree(root, 0, 0) - ROW_GAP
    const members = [...nodes.values()].filter((n) => (n.root ?? n.id) === root.id)
    return unit(root.id, members, (maxDepth + 1) * colW + maxDepth * TREE_GAP, h)
  }
  const folderUnits: Unit[] = []
  for (const g of RIGHT) {
    for (const r of [...nodes.values()].filter((n) => n.group === g && n.isRoot).sort((x, y) => x.label.localeCompare(y.label))) folderUnits.push(treeUnit(r))
  }

  const zoneH = Math.max(agentsBottom, ZONE_MIN_H)
  /** Columns of cards: as many as the height needs, each card as close as it can to its agents' height. */
  const columns = (units: Unit[]): Unit[][] => {
    if (!units.length) return []
    const total = units.reduce((s, u) => s + u.h + ROW_GAP, -ROW_GAP)
    // Never more columns than cards: a single tall folder tree would leave empty ones.
    const k = Math.min(units.length, Math.max(1, Math.ceil(total / zoneH)))
    const sorted = [...units].sort((a, b) => a.want - b.want || a.key.localeCompare(b.key))
    const cols: Unit[][] = Array.from({ length: k }, () => [])
    sorted.forEach((u, i) => cols[i % k].push(u))
    for (const col of cols) {
      let bottom = -Infinity
      for (const u of col) { u.y = Math.max(u.want - u.h / 2, bottom + ROW_GAP, 0); bottom = u.y + u.h }
      // Pull the column back up towards the agents it serves, never above the top.
      const drift = col.reduce((s, u) => s + (u.y + u.h / 2 - u.want), 0) / col.length
      const up = Math.min(Math.max(0, drift), col[0].y)
      for (const u of col) u.y -= up
    }
    return cols
  }
  /** Places columns from `edge` outwards (dir -1: to the left, cards right-aligned); returns the far edge. */
  const lay = (cols: Unit[][], edge: number, dir: 1 | -1): number => {
    let at = edge
    for (const col of cols) {
      const w = Math.max(...col.map((u) => u.w))
      for (const u of col) {
        u.x = dir > 0 ? at : at - u.w
        for (const m of u.members) { m.x += u.x; m.y += u.y }
      }
      at += dir * (w + ZONE_GAP)
    }
    return at - dir * ZONE_GAP
  }
  // Tools in fixed columns, each stacked in its fixed order from the top.
  const toolCols = TOOL_COLUMNS.map((groups) => {
    const col = toolUnits.filter((u) => groups.includes(unitGroup.get(u)!))
      .sort((a, b) => groups.indexOf(unitGroup.get(a)!) - groups.indexOf(unitGroup.get(b)!))
    let y = 0
    for (const u of col) { u.y = y; y += u.h + ROW_GAP }
    return col
  }).filter((col) => col.length)
  // Columns are laid from the agents outwards: right of them in the tree (same order), left of them in the fleet (reversed).
  if (fleet) toolCols.reverse()
  const folderCols = columns(folderUnits)
  if (fleet) {
    lay(toolCols, -COL_GAP, -1)
    lay(folderCols, agentsRight + COL_GAP, 1)
  } else {
    const end = lay(toolCols, agentsRight + COL_GAP, 1)
    lay(folderCols, toolCols.length ? end + COL_GAP * 0.6 : agentsRight + COL_GAP, 1)
  }

  const blocks: BlockBox[] = [...blockUnits].map(([u, group]) => ({ group, x: u.x, y: u.y, w: u.w, h: u.h, count: u.members.length }))
  const rects = [
    ...projects,
    ...blocks,
    ...agentPos.map((p) => ({ x: p.x, y: p.y, w: agentW, h: agentH })),
    ...[...nodes.values()].map((n) => ({ x: n.x, y: n.y, w: n.w, h: n.h })),
  ]
  const minX = Math.min(0, ...rects.map((r) => r.x))
  const minY = Math.min(0, ...rects.map((r) => r.y))
  const maxX = Math.max(agentW, ...rects.map((r) => r.x + r.w))
  const maxY = Math.max(agentH, ...rects.map((r) => r.y + r.h))
  return { nodes, projects, blocks, agents: agentPos, links: [...links.values()], reach, maxItemN, agentW, agentH,
    minX, minY, width: maxX - minX, height: maxY - minY }
}

interface Unit { key: string; members: ResNode[]; w: number; h: number; want: number; x: number; y: number }

/** Short, readable name for an item inside a node. */
export function itemLabel(group: ResGroup, name: string): string {
  if (!name) return text('resource.thisFolder')
  if (name.endsWith(SEARCH_ITEM)) return itemName(name)
  if (group === 'vault') return name.replace(/\.md$/i, '')
  if (group === 'internet') {
    if (!name.includes('://')) return name // a domain line (Internet is always one card)
    try {
      const u = new URL(name)
      return (u.pathname + u.search).replace(/^\/$/, '/') || name
    } catch { return name }
  }
  if (group === 'instructions' || group === 'memory') {
    if (name === 'base_instructions') return text('resource.baseInstructions')
    if (name.startsWith('hook ')) return `Hook ${name.slice(5)}`
    const parts = splitPath(name)
    return parts.length > 2 ? `${parts.at(-1)} · ${parts.slice(-3, -1).join(sepOf(name))}` : name
  }
  return name
}
