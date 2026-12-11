import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import { Background, BackgroundVariant, BaseEdge, Controls, Handle, MarkerType, Position, ReactFlow } from '@xyflow/react'
import type { Edge, EdgeProps, Node, NodeProps, ReactFlowInstance } from '@xyflow/react'
import { describe } from '../activity'
import { duration, fmtTokens, shortModel } from '../api'
import { DEFAULT_HIDDEN, GROUPS, isStateFile, LANE_ORDER, OPS } from '../categories'
import { subagentType } from '../graph'
import type { GraphAgent } from '../graph'
import { ago, labelOf, t, tn } from '../i18n'
import { Icon } from '../icons'
import { CHILD_STATUS } from '../status'
import { useResolvedTheme } from '../theme'
import type { ChildAgent } from '../types'
import { joinWith, lastSegment, sepOf, splitPath } from '../pathUtil'
import type { ResGroup } from '../types'
import { LaneMap } from './LaneMap'
import { auditAgent, buildModel, DEPTH_COLOR, depthLabel, FOLDER_DEPTH, GROUPABLE, itemDepth, itemLabel, itemLimit, itemName, REREAD_MIN, SEARCH_ITEM } from '../resourceModel'
import type { AgentAudit, AgentPos, BlockBox, MapModel, ProjectBox, ResItem, ResNode } from '../resourceModel'
import { projectColor } from '../project'
import { ProjectHeader } from './ProjectHeader'

const HOT_MS = 20_000

const HIDDEN_KEY = 'observatory.mapHidden.v2'
function load(key: string): string | null {
  try { return localStorage.getItem(key) } catch { return null }
}
function store(key: string, value: string) {
  try { localStorage.setItem(key, value) } catch { /* private window: keep it in memory only */ }
}
function readHidden(): Set<ResGroup> {
  try {
    const v = JSON.parse(load(HIDDEN_KEY) ?? 'null')
    if (Array.isArray(v)) return new Set(v.filter((g): g is ResGroup => g in GROUPS))
  } catch { /* fall through */ }
  return new Set(DEFAULT_HIDDEN)
}

type ProjectData = { p: ProjectBox }
type BlockData = { b: BlockBox }
type AgentData = { a: GraphAgent; cls: string; w: number; h: number; slim: boolean; audit?: AgentAudit }
type ResData = { node: ResNode; cls: string; now: number; card: { maxN: number; foldable: boolean; folded: boolean; deep: number; open: boolean; compact: boolean } }

const DETAIL_KEY = 'observatory.map.density.v2'
/** Summary: one card per group and two lines per card (the inspector has the rest); detail shows every card and list. */
type Density = 'summary' | 'detail'
const DENSITIES: Density[] = ['summary', 'detail']
function readDensity(): Density | null {
  const v = load(DETAIL_KEY)
  return v === 'summary' || v === 'detail' ? v : null
}

/** First view: the whole map when it fits at a readable scale, otherwise this scale from the top left (the wheel pans). */
const READ_ZOOM = 0.86
const FIT_PAD = 20

/** V3 heat: background bar as long as the item's share of the busiest item, coloured by its deepest touch. */
function heatStyle(it: ResItem, maxN: number): CSSProperties {
  const pct = Math.max(6, Math.round(Math.sqrt(it.n / maxN) * 100))
  const c = DEPTH_COLOR[itemDepth(it)]
  return { background: `linear-gradient(90deg, color-mix(in srgb, ${c} 24%, transparent) ${pct}%, transparent ${pct}%)` }
}
const tok = (chars: number) => `~${fmtTokens(chars / 4)} tok`
const tokTitle = () => t('map.tokTitle')

/** Handle geometry given up front (React Flow's default 6 px handles, centred on each side).
 *  The nodes are rebuilt every second; without `measured` + `handles` React Flow drops the
 *  measured handle bounds on each rebuild and must re-measure the DOM. When that re-measure
 *  does not happen (throttled or background tab), every edge vanishes while the nodes stay. */
type Side = { id: string; type: 'source' | 'target'; position: Position }
const HS = 6
function handlesFor(sides: Side[], w: number, h: number): NonNullable<Node['handles']> {
  return sides.map(({ id, type, position }) => {
    const x = position === Position.Left ? -HS / 2 : position === Position.Right ? w - HS / 2 : w / 2 - HS / 2
    const y = position === Position.Top ? -HS / 2 : position === Position.Bottom ? h - HS / 2 : h / 2 - HS / 2
    return { id, type, position, x, y, width: HS, height: HS }
  })
}
const RES_SIDES: Side[] = [
  { id: 'tl', type: 'target', position: Position.Left }, { id: 'tr', type: 'target', position: Position.Right },
  { id: 'sr', type: 'source', position: Position.Right },
]
/** Left to right: parents and tools on the left side, children and resources on the right. */
const AGENT_SIDES: Side[] = [
  { id: 'lt', type: 'target', position: Position.Left }, { id: 'ls', type: 'source', position: Position.Left },
  { id: 'rs', type: 'source', position: Position.Right },
]

const isHot = (ts: string, now: number) => !!ts && now - Date.parse(ts) < HOT_MS
const byLast = (a: ResItem, b: ResItem) => b.last.localeCompare(a.last)
const opsText = (it: ResItem) => [...it.ops].map((o) => labelOf('op', o) ?? o).join(' · ')
const resourceItemLabel = (node: ResNode, it: ResItem) => node.group === 'vault' && it.ops.has('run')
  ? t('resource.runs', { name: lastSegment(it.name) })
  : !it.name && node.kind !== 'folder' ? node.label // a hook card keeps no event name: its line is the hook itself
  : itemLabel(node.group, it.name)

/** One line for a summary card: the latest items (or the busiest programs), short names. */
function summaryLine(node: ResNode): { text: string; more: number } {
  if (node.progs) {
    const progs = [...node.progs].sort((x, y) => y[1] - x[1])
    return { text: progs.slice(0, 3).map(([p, n]) => (n > 1 ? `${p} ${n}×` : p)).join(' · '), more: Math.max(0, progs.length - 3) }
  }
  const named = [...node.items.values()].filter((i) => i.name).sort(byLast)
  const short = (it: ResItem) => {
    const label = resourceItemLabel(node, it)
    return (node.kind === 'folder' || node.group === 'vault') && !it.name.endsWith(SEARCH_ITEM) ? lastSegment(label.replace(/[\\/]$/, '')) || label : label
  }
  return { text: named.slice(0, 3).map(short).join(' · '), more: Math.max(0, named.length - 3) }
}

function ProjectNode({ data }: NodeProps<Node<ProjectData>>) {
  const color = projectColor(data.p.name)
  return (
    <div className="pbox" style={{ '--c': color } as CSSProperties}>
      <ProjectHeader name={data.p.name} count={data.p.count} className="pbox-head" />
    </div>
  )
}

/** Frame holding the separate cards of one group (commands, hooks, skills). */
function BlockNode({ data }: NodeProps<Node<BlockData>>) {
  const info = GROUPS[data.b.group]
  return (
    <div className="bbox" style={{ '--c': info.color } as CSSProperties}>
      <div className="bbox-head"><Icon name={info.icon} size={12} />{info.label}<span>{data.b.count}</span></div>
    </div>
  )
}

function AgentNode({ data }: NodeProps<Node<AgentData>>) {
  const a = data.a
  return (
    <div className={`anode ${data.slim ? 'slim' : ''} ${data.cls}`} style={{ '--c': a.statusColor, width: data.w, height: data.h } as CSSProperties}
      title={data.slim ? `${a.title}\n${a.subtitle}` : undefined}>
      {AGENT_SIDES.map(({ id, type, position }) => <Handle key={id} id={id} type={type} position={position} />)}
      <span className="aavatar">{a.badge ? <Icon name={a.batch ? 'layers' : 'bot'} size={14} /> : (a.title.trim()[0] ?? '?').toUpperCase()}</span>
      <span className="abody">
        <span className="atitle" title={a.title}>{a.title}</span>
        <span className="asub">{a.subtitle}</span>
      </span>
      {a.badge && <span className="abadge">{a.badge}</span>}
      {a.subs && a.subs.total > 0 && (
        <span className="asubs" title={tn('sub.countsFolded', a.subs.total, { running: a.subs.running })}>
          {a.subs.running > 0 && <i className="pulse" />}+{a.subs.total} sub
        </span>
      )}
      {a.notice && <span className="anotice" title={t('compact.title')}>{a.notice}</span>}
      {data.audit && <AuditFlags audit={data.audit} done={!a.active} />}
    </div>
  )
}

/** Only what an agent left wrong once it stopped: failing and fixing while it works is normal. */
function AuditFlags({ audit, done }: { audit: AgentAudit; done: boolean }) {
  const flags: { cls: string; text: string; title: string }[] = []
  const kind = (k: string) => (labelOf('intent', k) ?? k).toLowerCase()
  if (done && audit.failedCheck) flags.push({ cls: 'err', text: t('audit.failedCheck'), title: t('audit.failedCheckTitle', { kind: kind(audit.failedCheck) }) })
  else if (done && audit.writeAfterVerify) flags.push({ cls: 'warn', text: t('map.unverified'),
    title: t('map.unverifiedTitle', { kind: kind(audit.verifyKind), ago: ago(audit.lastVerify) }) })
  if (audit.tokens >= 1000) flags.push({ cls: '', text: `~${fmtTokens(audit.tokens)}`, title: `${tokTitle()}. ${t('map.tokAgent')}` })
  if (!flags.length) return null
  return (
    <span className="aflags">
      {flags.map((f) => <span key={f.text} className={`aflag ${f.cls}`} title={f.title}>{f.text}</span>)}
    </span>
  )
}

/** What was done to an item: looked at (read, search, load), edited, or used by a command or run. */
function OpIcons({ ops }: { ops: Set<string> }) {
  const looked = ops.has('read') || ops.has('search') || ops.has('load')
  const ran = ops.has('cmd') || ops.has('run')
  return <>
    {looked && <Icon name="eye" size={10} className="iread" />}
    {ops.has('write') && <Icon name="pencil" size={10} className="iwrite" />}
    {ran && <Icon name="cog" size={10} className="irun" />}
  </>
}

/** Item line: the file first and, for lines folded from a deeper subfolder, that subfolder after it, dimmed. */
function ItemName({ node, it }: { node: ResNode; it: ResItem }) {
  const sep = sepOf(node.path)
  const isDir = /[\\/]$/.test(it.name)
  const parts = node.hiddenFolders && !/^[A-Za-z]:[\\/]|^\\\\|^\//.test(it.name) ? splitPath(it.name) : []
  if (parts.length < 2) return <span className="iname">{resourceItemLabel(node, it)}</span>
  const last = parts.at(-1)!
  const file = last === SEARCH_ITEM ? itemName(last) : isDir ? last : itemLabel(node.group, last)
  return <span className="iname">{file}{isDir ? sep : ''}<small className="idir"> {parts.slice(0, -1).join(sep)}</small></span>
}

/** Folder header: a compressed chain ('Users\x\AppData\…\scratchpad') shows its last folder; the full path stays in the tooltip. */
function folderTitle(label: string): string {
  const parts = splitPath(label.replace(/[\\/]$/, ''))
  return parts.length > 1 ? `…${sepOf(label)}${parts.at(-1)}` : label
}

function ResNodeView({ data }: NodeProps<Node<ResData>>) {
  const { node, cls, now, card } = data
  const info = GROUPS[node.group]
  const named = [...node.items.values()].filter((i) => i.name).sort(byLast)
  const max = itemLimit(node)
  const shown = node.single ? [] : named.slice(0, max)
  const hot = isHot(node.last, now)
  const icon = node.kind === 'folder' ? (node.isRoot ? info.icon : 'folder') : info.icon
  const chars = node.kind === 'instr' ? named.reduce((s, i) => s + i.ch, 0) : 0
  const heat = node.kind === 'folder' || node.group === 'memory'
  const sz = node.kind === 'folder' ? node.totalSz : node.sz
  const sum = card.compact && !node.single ? summaryLine(node) : null
  return (
    <div className={`rnode k-${node.kind} g-${node.group} ${card.compact ? 'compact' : ''} ${hot ? 'hot' : ''} ${node.observed ? '' : 'inferred'} ${card.foldable ? 'foldable' : ''} ${cls}`}
      style={{ '--c': info.color, width: node.w, height: node.h } as CSSProperties}>
      {RES_SIDES.map(({ id, type, position }) => <Handle key={id} id={id} type={type} position={position} />)}
      <div className="rhead">
        <span className="ricon"><Icon name={icon} size={13} /></span>
        <span className="rlabel" title={card.foldable ? `${node.path}\n${card.folded ? t('map.unfoldHint') : t('map.foldHint')}` : node.path}>
          {node.kind === 'folder' ? folderTitle(node.label) : node.label}
          {node.sub && <small className="rsub"> {node.sub}</small>}
        </span>
        {node.single && node.group === 'vault' && <span className="rops"><OpIcons ops={new Set([...node.items.values()].flatMap((i) => [...i.ops]))} /></span>}
        {hot && <i className="rpulse" title={t('map.recent')} />}
        {card.deep > 0 && <span className="rdeep" title={tn('map.deepTitle', card.deep)}><Icon name="chevronRight" size={10} />{card.deep}</span>}
        {card.open && <span className="rdeep open" title={t('map.openTitle')}><Icon name="chevronDown" size={10} /></span>}
        <span className="rcount" title={`${node.kind === 'folder' ? t('map.accessFolder') : t('map.accessRecorded')}${sz ? `\n${tokTitle()}` : ''}`}>
          {node.kind === 'instr' ? `${node.single ? node.n : named.length} · ~${fmtTokens(chars / 4)}` : node.kind === 'folder' ? node.total : node.n}
          {node.kind !== 'instr' && sz >= 400 && !card.compact ? ` · ~${fmtTokens(sz / 4)}` : ''}
        </span>
      </div>
      {sum ? (
        sum.text && <div className="rsum" title={t('map.summaryTitle')}>
          <span className="iname">{sum.text}</span>{sum.more > 0 && <em>+{sum.more}</em>}
        </div>
      ) : node.progs ? (
        <ul className="ritems">
          {[...node.progs].sort((x, y) => y[1] - x[1]).slice(0, max).map(([p, n]) => (
            <li key={p} title={tn('map.runs', n, { name: p })}><span className="iname">{p}</span><em>{n > 1 ? `${n}×` : ''}</em></li>
          ))}
          {node.progs.size > max && <li className="more">{t('common.more', { n: node.progs.size - max })}</li>}
        </ul>
      ) : shown.length > 0 && (
        <ul className="ritems">
          {shown.map((it) => (
            <li key={it.name} className={`${isHot(it.last, now) ? 'hot' : ''} ${it.observed ? '' : 'inf'} ${isStateFile(it.name) ? 'state' : ''}`}
              style={heat ? heatStyle(it, card.maxN) : undefined}
              title={`${it.pats ? `${t('map.patterns')}\n${[...it.pats].slice(0, 8).join('\n')}${it.pats.size > 8 ? `\n${t('common.andMore', { n: it.pats.size - 8 })}` : ''}` : it.name}\n${opsText(it)} · ${it.n}×${heat ? ` · ${depthLabel(it)}` : ''}${it.sz ? ` · ${tok(it.sz)}` : ''}${it.err ? ` · ${t('common.withError', { n: it.err })}` : ''}`}>
              <ItemName node={node} it={it} />
              {node.kind === 'instr' && it.ch > 0 ? <em>~{fmtTokens(it.ch / 4)}</em> : (
                <em>
                  {it.err > 0 && <span className="ierr"><Icon name="alert" size={10} /></span>}
                  {it.reads >= REREAD_MIN && <span className="ireread" title={t('map.readTimes', { n: it.reads })}><Icon name="repeat" size={10} />{it.reads}</span>}
                  <OpIcons ops={it.ops} />{it.n > 1 && !(it.reads >= REREAD_MIN && it.reads === it.n) ? `${it.n}×` : ''}
                </em>
              )}
            </li>
          ))}
          {named.length > max && <li className="more">{t('common.more', { n: named.length - max })}</li>}
        </ul>
      )}
    </div>
  )
}

const nodeTypes = { project: ProjectNode, block: BlockNode, agent: AgentNode, res: ResNodeView }

/** Lane around the nodes standing between an agent and a farther card, so a link never runs behind an unrelated card. */
type LaneData = { x1: number; x2: number; y: number; ty: number }
function LaneEdge({ id, sourceX, sourceY, targetX, targetY, data, style }: EdgeProps<Edge<LaneData>>) {
  const { x1, x2, y } = data!
  // Links run rightwards (tree) or leftwards (fleet tools left of the agents).
  const dir = x2 >= x1 ? 1 : -1
  const k = dir * Math.min(48, Math.max(16, Math.abs(x1 - sourceX) / 2))
  const path = `M${sourceX} ${sourceY}C${sourceX + k} ${sourceY} ${x1 - k} ${y} ${x1} ${y}L${x2} ${y}`
    + `C${x2 + k} ${y} ${targetX - k} ${targetY} ${targetX} ${targetY}`
  return <BaseEdge id={id} path={path} style={style} />
}

const edgeTypes = { lane: LaneEdge }
const LANE_GAP = 14
const LANE_STEP = 7

/** Lanes around the cards (or block frames) standing between each agent and a farther card, so a link never
 *  runs behind an unrelated card; links sharing a lane run side by side. Keyed by `agent>node`. */
function routeLanes(shown: MapModel): Map<string, LaneData> {
  const out = new Map<string, LaneData>()
  const agentAt = new Map(shown.agents.map((p) => [p.a.id, p]))
  const inBlock = (o: { x: number; y: number }, b: BlockBox) => o.x >= b.x && o.x <= b.x + b.w && o.y >= b.y && o.y <= b.y + b.h
  // Obstacles: cards, with the cards of a block replaced by its frame.
  const blockOf = new Map<ResNode, BlockBox>()
  const obstacles: { x: number; y: number; w: number; h: number; block?: BlockBox }[] = []
  for (const n of shown.nodes.values()) {
    const b = shown.blocks.find((x) => inBlock(n, x))
    if (b) blockOf.set(n, b)
    else obstacles.push(n)
  }
  for (const b of shown.blocks) obstacles.push({ ...b, block: b })
  const groups = new Map<string, { key: string; d: LaneData }[]>()
  for (const l of shown.links) {
    const n = shown.nodes.get(l.node)
    const ap = agentAt.get(l.agent)
    if (!n || !ap) continue
    const ax = ap.x
    const left = n.x + n.w <= ax
    const own = blockOf.get(n)
    const column = obstacles.filter((o) => o !== n && (!o.block || o.block !== own)
      && (left ? o.x >= n.x + n.w && o.x + o.w <= ax : o.x >= ax + shown.agentW && o.x + o.w <= n.x))
    if (!column.length) continue
    const sy = ap.y + shown.agentH / 2
    const ty = n.y + n.h / 2
    // The cards a straight link would cross, grown to the stack they belong to (cards closer than two gaps).
    let lo = Math.min(sy, ty) - LANE_GAP
    let hi = Math.max(sy, ty) + LANE_GAP
    let between: typeof column = []
    for (let grew = true; grew;) {
      const next = column.filter((o) => o.y < hi + 2 * LANE_GAP && o.y + o.h > lo - 2 * LANE_GAP)
      grew = next.length > between.length
      between = next
      for (const o of between) { lo = Math.min(lo, o.y); hi = Math.max(hi, o.y + o.h) }
    }
    if (!between.length) continue
    let top = Infinity, bottom = -Infinity, minX = Infinity, maxX = -Infinity
    for (const o of between) {
      top = Math.min(top, o.y); bottom = Math.max(bottom, o.y + o.h)
      minX = Math.min(minX, o.x); maxX = Math.max(maxX, o.x + o.w)
    }
    top -= LANE_GAP; bottom += LANE_GAP; minX -= LANE_GAP; maxX += LANE_GAP
    const y = Math.abs(sy - top) + Math.abs(ty - top) <= Math.abs(sy - bottom) + Math.abs(ty - bottom) ? top : bottom
    const d: LaneData = left ? { x1: maxX, x2: minX, y, ty } : { x1: minX, x2: maxX, y, ty }
    const key = `${l.agent}>${l.node}`
    out.set(key, d)
    const gk = `${l.agent}|${d.x1}|${d.y}`
    const g = groups.get(gk)
    if (g) g.push({ key, d }); else groups.set(gk, [{ key, d }])
  }
  // Links sharing a lane run side by side: the one to the nearest card keeps the inner track and turns first.
  for (const group of groups.values()) {
    if (group.length < 2) continue
    const y0 = group[0].d.y
    const up = group.every((e) => e.d.ty >= y0) ? -1 : 1
    group.sort((a, b) => Math.abs(a.d.ty - y0) - Math.abs(b.d.ty - y0))
    group.forEach(({ key, d }, i) => out.set(key, { ...d, y: d.y + up * i * LANE_STEP, x2: d.x2 + (d.x2 >= d.x1 ? 1 : -1) * i * LANE_STEP }))
  }
  return out
}

/** Items of a folder and of every folder below it, named relative to it. */
function subtreeItems(node: ResNode, nodes: Map<string, ResNode>): { items: ResItem[]; agents: Set<string>; observed: boolean } {
  const items: ResItem[] = []
  const agents = new Set<string>()
  let observed = false
  const sep = sepOf(node.path)
  const walk = (n: ResNode, prefix: string) => {
    for (const it of n.items.values()) {
      items.push({ ...it, name: prefix ? joinWith(sep, prefix, it.name).replace(/[\\/]$/, '') : it.name })
      if (it.observed) observed = true
    }
    for (const a of n.agents) agents.add(a)
    for (const c of n.children) {
      const child = nodes.get(c)
      if (child) walk(child, prefix ? joinWith(sep, prefix, child.label) : child.label)
    }
  }
  walk(node, '')
  return { items, agents, observed }
}

/** Agents that used one item of the detail panel; «all» when every agent of the card did. */
function ItemAgents({ it, all, agents }: { it: ResItem; all: Set<string>; agents: Map<string, GraphAgent> }) {
  const used = [...all].filter((id) => it.agents.has(id))
  if (used.length === all.size) return <span className="iagents"><span className="iagent all" title={t('map.allAgentsTitle')}>{t('map.allAgents')}</span></span>
  return (
    <span className="iagents">
      {used.map((id) => agents.get(id)).filter(Boolean).map((a) => (
        <span key={a!.id} className="iagent" style={{ '--c': a!.statusColor } as CSSProperties} title={a!.title}><i />{a!.title}</span>
      ))}
    </span>
  )
}

function Detail({ node, nodes, agents, now, onClose, onAgent, fold }: {
  node: ResNode; nodes: Map<string, ResNode>; agents: Map<string, GraphAgent>; now: number; onClose: () => void; onAgent: (id: string) => void
  /** Fold or unfold this card's group (only for groups that fold). */
  fold?: { folded: boolean; foldable: boolean; onToggle: () => void }
}) {
  const info = GROUPS[node.group]
  const sub = node.kind === 'folder' ? subtreeItems(node, nodes) : { items: [...node.items.values()], agents: node.agents, observed: node.observed }
  const items = sub.items.sort(byLast)
  return (
    <aside className="map-detail" style={{ '--c': info.color } as CSSProperties} aria-live="polite">
      <header>
        <span className="ricon"><Icon name={info.icon} size={14} /></span>
        <div className="md-title">
          <small>{info.label}</small>
          <strong title={node.path}>{node.label}</strong>
        </div>
        <button className="icon-btn" onClick={onClose} aria-label={t('map.closeDetail')}><Icon name="x" size={14} /></button>
      </header>
      {node.kind === 'folder' && <div className="md-path">{node.path}</div>}
      <div className="md-stats">
        <span><b>{node.kind === 'folder' ? node.total : node.n}</b> {tn('map.accessNoun', node.kind === 'folder' ? node.total : node.n)}</span>
        <span><b>{items.length}</b> {tn('map.itemNoun', items.length)}</span>
        {node.err > 0 && <span className="err"><b>{node.err}</b> {tn('map.errorNoun', node.err)}</span>}
        {fold && (node.kind === 'folder' ? node.totalSz : node.sz) > 0 && <span title={tokTitle()}><b>{tok(node.kind === 'folder' ? node.totalSz : node.sz)}</b></span>}
        {items[0] && <span>{t('common.last', { ago: ago(items[0].last, now) })}</span>}
      </div>
      {fold?.foldable && (
        <button className="pill-btn md-fold" onClick={fold.onToggle}>
          {t(fold.folded ? 'map.unfoldGroup' : 'map.foldGroup', { group: info.label.toLowerCase() })}
        </button>
      )}
      <div className="md-agents">
        {[...sub.agents].map((id) => agents.get(id)).filter(Boolean).map((a) => (
          <button key={a!.id} className="pill" style={{ '--c': a!.statusColor } as CSSProperties} onClick={() => onAgent(a!.id)}>
            <i />{a!.title}
          </button>
        ))}
      </div>
      <ul className="md-items">
        {items.map((it) => (
          <li key={it.name || '·'} className={isHot(it.last, now) ? 'hot' : ''}>
            {sub.agents.size > 1 && <ItemAgents it={it} all={sub.agents} agents={agents} />}
            <span className="iname" title={itemName(it.name)}>{resourceItemLabel(node, it)}</span>
            <span className="imeta">
              {opsText(it)} · {it.n}×{it.ch ? ` · ~${fmtTokens(it.ch / 4)} tok` : fold && it.sz ? ` · ${tok(it.sz)}` : ''}
              {fold && it.reads >= REREAD_MIN ? ` · ${t('map.reread', { n: it.reads })}` : ''} · {ago(it.last, now)}
              {!it.observed && <span className="badge inferred">{t('common.inferred')}</span>}
              {it.err > 0 && <span className="badge err">{it.err} {tn('map.errorNoun', it.err)}</span>}
            </span>
          </li>
        ))}
      </ul>
      {items.length > 0 && !sub.observed && <p className="muted small">{t('map.inferredNote')}</p>}
    </aside>
  )
}

function ChildLine({ c, now }: { c: ChildAgent; now: number }) {
  const st = CHILD_STATUS[c.status]
  return (
    <li>
      <span className={`sdot small ${c.status === 'running' ? 'pulse' : ''}`} style={{ background: st.color }} />
      <span className="iname" title={c.agent_type ?? ''}>{(c.agent_type ?? subagentType(c.agent_type)).replace(/^[^:]*:\s*/, '') || subagentType(c.agent_type)}</span>
      <span className="imeta">
        {st.label}{c.status === 'running' ? ` · ${duration(c.launched_at, now)}` : ` · ${ago(c.finished_at ?? c.last_at, now)}`}
        {' · '}{t('common.outputTokens', { n: fmtTokens(c.output_tokens) })}
        {c.finished_evidence === 'inferred' && c.status !== 'running' && <span className="badge inferred" title={t('map.endInferredTitle')}>{t('common.inferred')}</span>}
      </span>
    </li>
  )
}

/** Master-detail inspector for an agent, batch or thread node: full names, subagents, tokens, recent events. */
function AgentDrawer({ a, now, onClose, onOpen }: { a: GraphAgent; now: number; onClose: () => void; onOpen?: (id: string) => void }) {
  const s = a.session
  const kids: ChildAgent[] = a.batch ?? a.thread?.children ?? []
  const opens = a.id.startsWith('t:') || a.id.startsWith('s:')
  return (
    <aside className="map-detail agent-drawer" style={{ '--c': a.statusColor } as CSSProperties} aria-live="polite">
      <header>
        <span className="ricon"><Icon name={a.badge ? (a.batch ? 'layers' : 'bot') : 'user'} size={14} /></span>
        <div className="md-title">
          <small>{a.batch ? t('map.batch') : a.badge ? t('sub.nameCap') : t('map.thread')}{a.project ? ` · ${a.project}` : ''}</small>
          <strong title={a.title}>{a.title}</strong>
        </div>
        <button className="icon-btn" onClick={onClose} aria-label={t('map.closeInspector')}><Icon name="x" size={14} /></button>
      </header>
      <div className="md-path">{a.subtitle}</div>
      {s && (
        <div className="md-stats">
          <span><b>{shortModel(s.model)}</b></span>
          <span><b>{fmtTokens(s.output_tokens)}</b> {t('common.output')}</span>
          {s.current_context != null && <span><b>{fmtTokens(s.current_context)}</b> {t('common.context')}</span>}
          {a.child && <span>{t('map.launched', { ago: ago(a.child.launched_at, now) })}</span>}
        </div>
      )}
      {a.child && (
        <p className="muted small">
          {t('map.childStatus', { status: CHILD_STATUS[a.child.status].label.toLowerCase(), evidence: a.child.status_evidence === 'observed' ? t('common.observed') : t('common.inferred') })}
          {a.child.finished_at && <> · {t('sub.finished', { ago: ago(a.child.finished_at, now) })} {a.child.finished_evidence === 'observed' ? t('map.byResult') : t('map.byActivity')}</>}
        </p>
      )}
      {opens && onOpen && <button className="pill-btn md-fold" onClick={() => onOpen(a.id)}><Icon name="external" size={12} /> {t('map.openAgent')}</button>}
      {kids.length > 0 && <>
        <h4 className="md-h">{a.batch ? t('map.executions') : t('map.subagents')} <span>{kids.length}</span></h4>
        <ul className="md-items md-kids">{kids.map((c) => <ChildLine key={c.session_key} c={c} now={now} />)}</ul>
      </>}
      {s?.recent && s.recent.length > 0 && <>
        <h4 className="md-h">{t('map.lastEvents')}</h4>
        <ul className="md-items">
          {s.recent.slice(0, 10).map((e) => (
            <li key={e.id}><span className="iname" title={e.target ?? ''}>{describe(e)}</span><span className="imeta">{ago(e.ts, now)}</span></li>
          ))}
        </ul>
      </>}
    </aside>
  )
}

/** While the pointer is over the map, cards keep their places: live data still updates them, but new cards
 *  and agents wait until the pointer leaves, so nothing moves under it. */
function holdLayout(old: MapModel, next: MapModel): { model: MapModel; pending: number } {
  const nodes = new Map<string, ResNode>()
  let pending = 0
  for (const [id, n] of next.nodes) {
    const o = old.nodes.get(id)
    if (o) nodes.set(id, { ...n, x: o.x, y: o.y, w: o.w, h: o.h })
    else pending++
  }
  const before = new Map(old.agents.map((p) => [p.a.id, p]))
  const agents: AgentPos[] = []
  for (const p of next.agents) {
    const o = before.get(p.a.id)
    if (o) agents.push({ ...p, x: o.x, y: o.y })
    else pending++
  }
  const kept = new Set(agents.map((p) => p.a.id))
  const links = next.links.filter((l) => nodes.has(l.node) && kept.has(l.agent))
  return { model: { ...next, nodes, agents, links, projects: old.projects, blocks: old.blocks, agentW: old.agentW, agentH: old.agentH,
    minX: old.minX, minY: old.minY, width: old.width, height: old.height }, pending }
}

export interface MapFocus {
  /** '' = whole fleet. */
  value: string
  options: { id: string; title: string }[]
  onChange: (threadId: string) => void
}

export function ResourceMap({ agents, now, onOpen, focus, height, page, footer }: {
  agents: GraphAgent[]; now: number; onOpen?: (id: string) => void; height?: number
  /** Fleet / single-thread selector (map page). Without it the map shows the agents it is given. */
  focus?: MapFocus
  /** Whole-window map (#/map): fills its parent, no full-screen dialog. */
  page?: boolean
  /** Drawn between the map and the lanes panel (the activity strip). */
  footer?: ReactNode
}) {
  const flowBox = useRef<HTMLDivElement>(null)
  const resolvedTheme = useResolvedTheme()
  const [density, setDensityState] = useState<Density | null>(readDensity)
  /** Groups whose folding differs from what the density decides (double click or detail panel). */
  const [flip, setFlip] = useState<Set<ResGroup>>(new Set())
  const setDensity = (m: Density) => { setDensityState(m); setFlip(new Set()); store(DETAIL_KEY, m) }
  const toggleFold = (g: ResGroup) => setFlip((s) => { const n = new Set(s); if (n.has(g)) n.delete(g); else n.add(g); return n })
  /** Folder cards unfolded one more level (double click on a card with a chevron). */
  const [openFolders, setOpenFolders] = useState<Set<string>>(new Set())
  const toggleOpen = (id: string) => setOpenFolders((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const dialog = useRef<HTMLDialogElement>(null)
  const [expanded, setExpanded] = useState(false)
  const [hover, setHover] = useState('')
  const [selected, setSelected] = useState('')
  const [agentSel, setAgentSel] = useState('')
  const [inferred, setInferred] = useState(true)
  const [lanesOpen, setLanesOpen] = useState(false)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [hidden, setHidden] = useState<Set<ResGroup>>(readHidden)
  const [pointerIn, setPointerIn] = useState(false)
  const present = useMemo(() => {
    const m = new Map<ResGroup, number>()
    for (const a of agents) for (const t of a.resources) m.set(t.g, (m.get(t.g) ?? 0) + t.n)
    return m
  }, [agents])
  const toggleLanes = () => setLanesOpen((o) => !o)
  const toggleGroup = (g: ResGroup) => setHidden((s) => {
    const n = new Set(s)
    if (n.has(g)) n.delete(g); else n.add(g)
    store(HIDDEN_KEY, JSON.stringify([...n]))
    return n
  })
  const list = agents
  const focused = !!focus?.value
  const fleet = !!focus && !focused
  const effective: Density = density ?? 'summary'
  const compact = effective === 'summary'
  const folded = useMemo(() => new Set(GROUPABLE.filter((g) => compact !== flip.has(g))), [compact, flip])
  const model = useMemo(() => buildModel(list, inferred, hidden, {
    grouped: folded, intent: true, slim: true, openFolders, compact,
    folderDepth: compact ? 1 : FOLDER_DEPTH, layout: fleet ? 'fleet' : 'tree',
  }), [list, inferred, hidden, folded, openFolders, compact, fleet])

  // Hold the layout while the pointer is over the canvas (see holdLayout).
  // Only live data is held: what the user asks for (focus, density, folding, filters) is laid out at once.
  const layoutKey = JSON.stringify([focus?.value ?? '', effective, inferred, [...flip], [...hidden], [...openFolders]])
  const [frozen, setFrozen] = useState<{ model: MapModel; key: string } | null>(null)
  if (frozen && frozen.key !== layoutKey) setFrozen({ model, key: layoutKey })
  const { model: shown, pending } = useMemo(
    () => (frozen && frozen.key === layoutKey && frozen.model !== model ? holdLayout(frozen.model, model) : { model, pending: 0 }),
    [model, frozen, layoutKey])

  const audits = useMemo(() => new Map(list.map((a) => [a.id, auditAgent(a.resources)])), [list])
  const agentHandles = useMemo(() => handlesFor(AGENT_SIDES, shown.agentW, shown.agentH), [shown.agentW, shown.agentH])
  const slim = shown.agentH < 60
  const agentById = useMemo(() => new Map(list.map((a) => [a.id, a])), [list])
  const hiddenCount = [...present.keys()].filter((g) => hidden.has(g)).length

  // Lane geometry depends on the layout only: hover, selection and the clock never recompute it.
  const laneOf = useMemo(() => routeLanes(shown), [shown])
  const { nodes, edges } = useMemo(() => {
    const isAgent = (id: string) => agentById.has(id)
    const hoverAgent = isAgent(hover) ? hover : ''
    const focusRes = !hoverAgent ? (hover && shown.nodes.has(hover) ? hover : selected) : ''
    const reachOf = (a: string) => shown.reach.get(a) ?? new Set<string>()
    const related = (a: string, res: string) => reachOf(a).has(res)
    const lit = hoverAgent ? reachOf(hoverAgent) : null
    const multi = list.length > 1

    const nodes: Node[] = []
    for (const p of shown.projects) {
      nodes.push({ id: `proj:${p.name}:${p.y}`, type: 'project', position: { x: p.x, y: p.y }, width: p.w, height: p.h, measured: { width: p.w, height: p.h }, handles: [],
        data: { p }, selectable: false, focusable: false,
        style: { width: p.w, height: p.h, pointerEvents: 'none' }, zIndex: -1 })
    }
    for (const b of shown.blocks) {
      nodes.push({ id: `block:${b.group}`, type: 'block', position: { x: b.x, y: b.y }, width: b.w, height: b.h, measured: { width: b.w, height: b.h }, handles: [],
        data: { b }, selectable: false, focusable: false,
        style: { width: b.w, height: b.h, pointerEvents: 'none' }, zIndex: -1 })
    }
    const agentX = new Map<string, number>()
    for (const p of shown.agents) {
      agentX.set(p.a.id, p.x)
      const dim = (hoverAgent && hoverAgent !== p.a.id) || (focusRes && !related(p.a.id, focusRes))
      nodes.push({ id: p.a.id, type: 'agent', position: { x: p.x, y: p.y }, width: shown.agentW, height: shown.agentH,
        measured: { width: shown.agentW, height: shown.agentH }, handles: agentHandles,
        data: { a: p.a, w: shown.agentW, h: shown.agentH, slim, audit: audits.get(p.a.id), cls: `${p.a.active ? 'hot' : ''} ${dim ? 'dim' : ''} ${hoverAgent === p.a.id || agentSel === p.a.id ? 'lit' : ''}` } })
    }
    for (const n of shown.nodes.values()) {
      const dim = lit ? !lit.has(n.id) : false
      nodes.push({ id: n.id, type: 'res', position: { x: n.x, y: n.y }, width: n.w, height: n.h,
        measured: { width: n.w, height: n.h }, handles: handlesFor(RES_SIDES, n.w, n.h),
        data: { node: n, now, card: { maxN: shown.maxItemN, foldable: GROUPABLE.includes(n.group) && n.kind === 'res', folded: folded.has(n.group), deep: n.hiddenFolders ?? 0, open: openFolders.has(n.id), compact }, cls: `${dim ? 'dim' : ''} ${lit?.has(n.id) ? 'lit' : ''} ${selected === n.id ? 'sel' : ''}` } })
    }

    const edges: Edge[] = []
    for (const l of shown.links) {
      const n = shown.nodes.get(l.node)
      const ax = agentX.get(l.agent)
      if (!n || ax == null) continue
      const left = n.x + n.w <= ax
      const on = hoverAgent === l.agent || (!!focusRes && related(l.agent, focusRes) && (l.node === focusRes || shown.nodes.get(focusRes)?.root === l.node))
      const dim = (!!hoverAgent || !!focusRes) && !on
      const hot = isHot(l.last, now)
      const lane = laneOf.get(`${l.agent}>${l.node}`)
      edges.push({
        id: `l:${l.agent}>${l.node}`, source: l.agent, sourceHandle: left ? 'ls' : 'rs', target: l.node, targetHandle: left ? 'tr' : 'tl',
        ...(lane ? { type: 'lane', data: lane } : {}),
        className: `${on ? 'e-on' : ''} ${dim ? 'e-dim' : ''} ${hot ? 'e-hot' : ''} ${multi ? 'e-multi' : ''}`,
        style: { stroke: GROUPS[l.group].color, strokeWidth: 1.2 + Math.min(2.4, Math.log2(l.n + 1) * 0.45), strokeDasharray: l.observed ? undefined : '6 5' },
      })
    }
    for (const n of shown.nodes.values()) {
      if (!n.parent || !shown.nodes.has(n.parent)) continue
      const on = lit?.has(n.id)
      edges.push({
        id: `t:${n.parent}>${n.id}`, source: n.parent, sourceHandle: 'sr', target: n.id, targetHandle: 'tl', type: 'simplebezier',
        className: `e-tree ${on ? 'e-on' : ''} ${lit && !on ? 'e-dim' : ''}`,
        style: { stroke: GROUPS[n.group].color },
      })
    }
    // True parent → child edges: every child hangs from its parent, never from a sibling.
    for (const p of shown.agents) {
      const parent = p.a.parentId
      if (!parent || !agentX.has(parent)) continue
      edges.push({
        id: `a:${parent}>${p.a.id}`, source: parent, sourceHandle: 'rs', target: p.a.id, targetHandle: 'lt', type: 'smoothstep',
        className: 'e-agent', style: { stroke: 'var(--data-context)', strokeDasharray: p.a.active ? undefined : '4 4' },
        markerEnd: { type: MarkerType.ArrowClosed, color: 'var(--data-context)', width: 14, height: 14 },
      })
    }
    return { nodes, edges }
  }, [shown, laneOf, list, agentById, hover, selected, agentSel, now, audits, folded, openFolders, agentHandles, slim, compact])

  // ---------- viewport: fitted once per scene, then left to the user; live ticks never reset it.
  const rf = useRef<ReactFlowInstance | null>(null)
  /** True until the user pans or zooms: while true, a map that grows is fitted again. */
  const auto = useRef(true)
  const geo = useRef({ minX: 0, minY: 0, width: 1, height: 1 })
  useEffect(() => { geo.current = { minX: model.minX, minY: model.minY, width: model.width, height: model.height } }, [model])
  const fitNow = useCallback((animate: boolean) => {
    const inst = rf.current
    const box = flowBox.current
    if (!inst || !box || !box.clientWidth) return
    const { minX, minY, width, height } = geo.current
    const W = box.clientWidth - FIT_PAD * 2
    const H = box.clientHeight - FIT_PAD * 2
    const zoom = Math.min(1, Math.max(READ_ZOOM, Math.min(W / width, H / height)))
    const x = width * zoom <= W ? FIT_PAD + (W - width * zoom) / 2 - minX * zoom : FIT_PAD - minX * zoom
    const y = height * zoom <= H ? FIT_PAD + (H - height * zoom) / 2 - minY * zoom : FIT_PAD - minY * zoom
    void inst.setViewport({ x, y, zoom }, animate ? { duration: 250 } : undefined)
  }, [])
  const scene = `${focus?.value ?? ''}|${effective}|${expanded}`
  const lastScene = useRef('')
  const lastBounds = useRef('')
  const bounds = `${Math.round(model.minX / 60)},${Math.round(model.minY / 60)},${Math.round(model.width / 60)},${Math.round(model.height / 60)}`
  useEffect(() => {
    if (scene !== lastScene.current) {
      lastScene.current = scene
      lastBounds.current = bounds
      auto.current = true
      fitNow(false)
      return
    }
    if (bounds !== lastBounds.current && auto.current && !pointerIn) {
      lastBounds.current = bounds
      fitNow(true)
    }
  }, [scene, bounds, pointerIn, fitNow])
  useEffect(() => {
    const box = flowBox.current
    if (!box || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => { if (auto.current) fitNow(false) })
    ro.observe(box)
    return () => ro.disconnect()
  }, [fitNow, expanded])

  const sel = shown.nodes.get(selected)
  const agentOpen = agentById.get(agentSel)
  const resCount = shown.nodes.size
  const autoHeight = height ?? Math.max(340, Math.min(640, Math.round(model.height * 0.95 + 70)))

  /** Resources per agent, kept apart from the map (one row per agent, one column per group). */
  function lanes(fill: boolean) {
    if (!lanesOpen) return null
    return (
      <section className={`lanes-panel ${fill ? 'fill' : ''}`}>
        <button className="lanes-head" onClick={toggleLanes} aria-expanded={lanesOpen} title={t('map.lanesTitle')}>
          <Icon name="chevronDown" size={12} /> {t('map.lanes')}
          <span className="muted small"> · {t('map.lanesSub')}</span>
        </button>
        <div className="lanes-host">
          <LaneMap agents={list} now={now} withInferred={inferred} hidden={hidden}
            onOpen={(id) => { dialog.current?.close(); onOpen?.(id) }} />
        </div>
      </section>
    )
  }

  function canvas(h: number | string) {
    const wheel = page || expanded
    return (
      <div className="flow" style={{ height: h }} ref={flowBox}
        onPointerEnter={() => { setPointerIn(true); setFrozen({ model, key: layoutKey }) }}
        onPointerLeave={() => { setPointerIn(false); setFrozen(null); setHover('') }}>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          onInit={(inst) => { rf.current = inst; fitNow(false) }}
          onMoveStart={(e) => { if (e) auto.current = false }}
          // The wheel pans and Ctrl + wheel zooms; embedded in a page it scrolls the page instead (no scroll trapping).
          panOnScroll={wheel}
          zoomOnScroll={false}
          preventScrolling={wheel}
          minZoom={0.08}
          maxZoom={1.8}
          proOptions={{ hideAttribution: true }}
          nodesConnectable={false}
          nodesDraggable={false}
          elementsSelectable={false}
          onNodeMouseEnter={(_e, n) => { if (n.type !== 'project' && n.type !== 'block') setHover(n.id) }}
          onNodeMouseLeave={() => setHover('')}
          onNodeClick={(_e, n) => {
            if (n.type === 'res') { setAgentSel(''); setSelected(selected === n.id ? '' : n.id); return }
            if (n.type !== 'agent') return
            // Fleet mode: a thread opens its focus view; otherwise the inspector.
            // Threads are listed by thread id, sessions outside T3 by their node id (s:<session_key>).
            const fid = n.id.startsWith('t:') ? n.id.slice(2) : n.id
            if (fleet && focus!.options.some((o) => o.id === fid)) { focus!.onChange(fid); return }
            setSelected('')
            setAgentSel(agentSel === n.id ? '' : n.id)
          }}
          onNodeDoubleClick={(_e, n) => {
            if (n.type === 'agent') { dialog.current?.close(); onOpen?.(n.id); return }
            const rn = shown.nodes.get(n.id)
            if (rn && rn.kind === 'folder' && (rn.hiddenFolders || openFolders.has(rn.id))) { toggleOpen(rn.id); setSelected(''); return }
            const g = rn?.group
            if (n.type === 'res' && g && GROUPABLE.includes(g)) { toggleFold(g); setSelected('') }
          }}
          onPaneClick={() => { setSelected(''); setAgentSel(''); setFiltersOpen(false) }}
          forceColorMode={resolvedTheme}
        >
          <Background variant={BackgroundVariant.Dots} gap={26} size={1.2} color="var(--line-a12)" />
          <Controls showInteractive={false} position="bottom-left" fitViewOptions={{ padding: 0.06 }} />
        </ReactFlow>
        {pending > 0 && <span className="map-held" role="status">{tn('map.held', pending)}</span>}
        {sel && <Detail node={sel} nodes={shown.nodes} agents={agentById} now={now} onClose={() => setSelected('')}
          onAgent={(id) => { setSelected(''); setAgentSel(id) }}
          fold={{ folded: folded.has(sel.group), foldable: GROUPABLE.includes(sel.group), onToggle: () => { toggleFold(sel.group); setSelected('') } }} />}
        {!sel && agentOpen && <AgentDrawer a={agentOpen} now={now} onClose={() => setAgentSel('')} onOpen={(id) => { dialog.current?.close(); onOpen?.(id) }} />}
        {resCount === 0 && <div className="map-empty">{t('map.empty')}</div>}
      </div>
    )
  }

  const toolbar = (
    <div className="map-toolbar">
      {focus ? (
        <label className="map-focus">
          <Icon name="layers" size={14} />
          <select value={focus.value} onChange={(e) => focus.onChange(e.target.value)} aria-label={t('map.focusLabel')}>
            <option value="">{tn('map.wholeFleet', focus.options.length)}</option>
            {focus.options.map((o) => <option key={o.id} value={o.id}>{o.title}</option>)}
          </select>
        </label>
      ) : (
        <span className="muted small">{tn('map.agents', list.length)} · {tn('map.nodes', resCount)}</span>
      )}
      {fleet && list.length > 1 && <span className="muted small hint">{t('map.hintFleet')}</span>}
      {focused && <span className="muted small hint">{t('map.hintFocus')}</span>}
      <span className="spacer" />
      <div className="filters-wrap">
        <button className={`pill-btn ${filtersOpen ? 'on' : ''}`} onClick={() => setFiltersOpen((o) => !o)} aria-expanded={filtersOpen}>
          <Icon name="filter" size={13} /> {t('map.filters')}{hiddenCount ? ` · ${tn('map.hidden', hiddenCount)}` : ''}{!inferred ? ` · ${t('map.noInferred')}` : ''}
        </button>
        {filtersOpen && (
          <div className="popover" role="dialog" aria-label={t('map.filtersLabel')}>
            <span className="pop-h">{t('map.groups')}</span>
            <div className="gfilter">
              {LANE_ORDER.filter((g) => present.has(g)).map((g) => (
                <button key={g} className={hidden.has(g) ? 'off' : 'on'} aria-pressed={!hidden.has(g)} onClick={() => toggleGroup(g)}
                  style={{ '--c': GROUPS[g].color } as CSSProperties} title={t(hidden.has(g) ? 'map.show' : 'map.hide', { group: GROUPS[g].label })}>
                  <Icon name={GROUPS[g].icon} size={12} />{GROUPS[g].label}
                </button>
              ))}
              {present.size === 0 && <span className="muted small">{t('map.noResources')}</span>}
            </div>
            <label className="switch" title={t('map.inferredTitle')}>
              <input type="checkbox" checked={inferred} onChange={(e) => setInferred(e.target.checked)} />
              <span className="track"><span /></span>{t('map.showInferred')}
            </label>
          </div>
        )}
      </div>
      <div className="seg" role="group" aria-label={t('map.density')} title={t('map.densityTitle', { groups: GROUPABLE.map((g) => GROUPS[g].label).join(', ') })}>
        {DENSITIES.map((m) => (
          <button key={m} aria-pressed={effective === m} className={effective === m ? 'on' : ''} onClick={() => setDensity(m)}>{t(`density.${m}`)}</button>
        ))}
      </div>
      <button className={`pill-btn ${lanesOpen ? 'on' : ''}`} onClick={toggleLanes} aria-pressed={lanesOpen} title={t('map.lanesTitle')}>
        <Icon name="history" size={13} /> {t('map.lanesShort')}
      </button>
      <span className="depth-legend" title={t('map.legendTitle')}>
        {(['read', 'run', 'write', 'error'] as const).map((k) => <span key={k}><i style={{ background: OPS[k].color }} />{OPS[k].label}</span>)}
      </span>
      {!expanded && !page && <button className="pill-btn" onClick={() => { dialog.current?.showModal(); setExpanded(true) }} title={t('map.expandTitle')}><Icon name="external" size={12} /> {t('map.expand')}</button>}
      {expanded && <button autoFocus className="pill-btn" onClick={() => dialog.current?.close()}>{t('map.close')}</button>}
    </div>
  )

  if (page) return <div className="resmap page-map">{toolbar}{canvas('100%')}{footer}{lanes(true)}</div>

  return (
    <div className="resmap">
      {!expanded && <>{toolbar}{canvas(autoHeight)}{lanes(false)}</>}
      <dialog ref={dialog} className="map-dialog" aria-label={t('map.dialogLabel')} onClose={() => setExpanded(false)}>
        {expanded && <>{toolbar}{canvas('100%')}{lanes(true)}</>}
      </dialog>
    </div>
  )
}
