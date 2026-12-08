import { shortTarget } from './api'
import { kindLabel, opOf } from './categories'
import type { Op } from './categories'
import { compactedText } from './compaction'
import { subagentType } from './graph'
import { labelOf, t, tn } from './i18n'
import { lastSegment, splitPath } from './pathUtil'
import type { ChildAgent, ObsEvent } from './types'

const alsoOf = (e: ObsEvent): string[] => {
  const a = (e.detail as { also?: unknown } | null | undefined)?.also
  return Array.isArray(a) ? (a as string[]) : []
}

export const hasSecrets = (e: ObsEvent) => e.category === 'secrets' || alsoOf(e).includes('secrets')
export const isError = (e: ObsEvent) => !!e.is_error || (typeof e.detail?.exit_code === 'number' && e.detail.exit_code !== 0)

function host(url: string): string {
  try { return new URL(url).host || url } catch { return url.replace(/^https?:\/\//, '').split('/')[0] }
}

/** First line of a command, without long inline scripts. */
function command(text: string): string {
  const first = mainSegments(text).join(' && ') || text.split(/\r?\n/)[0].trim()
  return first.length > 90 ? `${first.slice(0, 88)}…` : first
}

// ---------- shell commands in plain words ("Running tests (pytest)", "Checking git status")
interface CmdInfo { family: string; prog: string; intent: string }

/** Segments that set things up rather than do the work: variables, cd, set -e… */
const SETUP_RX = /^(?:cd|pushd|popd|set-location|sl|set|export|source|setlocal|chcp)(?=\s|$)|^\$[\w:]+\s*=|^\w+=("[^"]*"|'[^']*'|\S+)$/i
const ASSIGN_PREFIX_RX = /^(?:(?:export\s+)?\w+=(?:"[^"]*"|'[^']*'|\S+)\s+)+/
const READ_GIT = new Set(['status', 'log', 'diff', 'show', 'branch', 'remote', 'rev-parse', 'blame', 'ls-files', 'describe', 'tag', 'shortlog', 'reflog', 'grep', 'config'])

/** The command's working segments: first line only (heredocs and here-strings are data), setup segments dropped. */
function mainSegments(text: string): string[] {
  const first = text.split(/\r?\n/)[0]
  return first.split(/\s*(?:&&|\|\||;)\s*/).map((s) => s.trim().replace(/^[&(\s]+/, '').replace(ASSIGN_PREFIX_RX, ''))
    .filter((s) => s && !SETUP_RX.test(s))
}

const INTENT_RX: Record<string, RegExp> = {
  tests: /\b(pytest|vitest|jest|unittest)\b|\b(npm|pnpm|yarn|bun)\s+(run\s+)?test\b|\b(dotnet|go|cargo)\s+test\b/i,
  build: /\b(npm|pnpm|yarn|bun)\s+(run\s+)?build\b|\bvite\s+build\b|\b(cargo|dotnet)\s+build\b|^(\S*[\\/])?(msbuild|make)\b|\btsc\b(?![^\n]*--noemit)/i,
  verify: /\b(ruff|eslint|oxlint|mypy|pyright)\b|\btsc\b[^\n]*--noemit|\b(npm|pnpm|yarn)\s+(run\s+)?(lint|check|typecheck)\b|\b(curl|wget)\b[^\n]*(127\.0\.0\.1|localhost)/i,
  install: /\b(pip3?|npm|pnpm|yarn|bun)\s+(install|i|ci|add)\b|\bwinget\s+install\b|\bapt(-get)?\s+install\b/i,
  services: /^(\S*[\\/])?(docker|docker-compose|podman|uvicorn|systemctl|taskkill)\b|\b(start|stop)-process\b|\b(npm|pnpm|yarn)\s+(run\s+)?(dev|start|serve)\b/i,
}
const RUNNERS = new Set(['npx', 'uvx', 'bunx', 'sudo'])

/** Program of the segment that decided an intent ('npx tsc -b' → tsc, 'python -m pytest' → pytest). */
function intentProg(segs: string[], intent: string): string {
  const rx = INTENT_RX[intent]
  const seg = rx && segs.find((s) => rx.test(s))
  if (!seg) return ''
  const words = seg.split(/\s+/).map((w) => programOf(w))
  let i = 0
  while (i < words.length - 1 && (RUNNERS.has(words[i]) || words[i] === '-y')) i++
  if (words[i] === 'python' && words[i + 1] === '-m' && words[i + 2]) return words[i + 2]
  if ((words[i] === 'uv' || words[i] === 'poetry') && words[i + 1] === 'run' && words[i + 2]) return words[i + 2]
  return words[i] ?? ''
}

function programOf(seg: string): string {
  const s = seg.replace(/^[&(\s]+/, '')
  const word = s[0] === '"' || s[0] === "'" ? s.slice(1, s.indexOf(s[0], 1) > 0 ? s.indexOf(s[0], 1) : undefined) : s.split(/\s+/)[0]
  const base = word.replace(/^.*[\\/]/, '').toLowerCase().replace(/\.(exe|cmd|bat|com)$/, '')
  return /^python[\d.]*$/.test(base) ? 'python' : base
}

/** Fallback when the event comes without the server's classification (older servers). */
function guessInfo(text: string): CmdInfo {
  const segs = mainSegments(text)
  const seg = segs[0] ?? ''
  const prog = programOf(seg)
  const intent = Object.keys(INTENT_RX).find((k) => segs.some((s) => INTENT_RX[k].test(s))) ?? ''
  const family = prog === 'git' || prog === 'gh' ? 'git'
    : prog === 'powershell' || prog === 'pwsh' || /^[a-z]+-[a-z]+$/i.test(prog) || prog.endsWith('.ps1') ? 'powershell'
      : prog === 'curl' || prog === 'wget' ? 'network'
        : prog === 'python' ? 'python' : prog === 'node' ? 'node' : 'other'
  return { family, prog, intent: intent || family }
}

const PLAIN_PROG = /^[\w.+@-]{1,32}$/

/** "Running tests (pytest)", "Checking git status", "Running a PowerShell script"… Never more specific than the
 *  command allows: anything unclear gets a sober generic label. */
export function commandText(e: ObsEvent): string {
  const text = e.target ?? ''
  const info: CmdInfo = e.cmd ?? guessInfo(text)
  const segs = mainSegments(text)
  const seg = segs.find((s) => programOf(s) === info.prog) ?? segs[0] ?? ''
  const words = seg.replace(/^[&(\s]+/, '').split(/\s+/)
  const prog = PLAIN_PROG.test(info.prog) ? info.prog : ''
  const heredoc = /<<-?\s*['"]?\w+/.test(text.split(/\r?\n/)[0]) || /@['"]\s*$/.test(text.split(/\r?\n/)[0])
  const intent = info.intent
  if (intent === 'tests' || intent === 'build' || intent === 'verify' || intent === 'install' || intent === 'services') {
    const p = intentProg(segs, intent) || prog
    return PLAIN_PROG.test(p) ? t(`cmd.${intent}`, { prog: p }) : t('cmd.generic')
  }
  if (info.family === 'git' && prog) {
    const sub = words.slice(1).find((w) => /^[a-z][\w-]*$/.test(w)) ?? ''
    if (!sub) return t('cmd.run', { prog })
    return t(READ_GIT.has(sub) || prog === 'gh' ? 'cmd.gitRead' : 'cmd.gitRun', { prog, sub })
  }
  if (info.family === 'network') {
    const url = text.match(/https?:\/\/[^\s"'`)]+/)
    return url ? t('cmd.host', { host: host(url[0]) }) : prog ? t('cmd.network', { prog }) : t('cmd.generic')
  }
  if (info.family === 'agent_scripts') return prog ? t('cmd.script', { prog }) : t('cmd.generic')
  if (info.family === 'powershell' || ['powershell', 'pwsh'].includes(info.prog)) {
    return info.prog.endsWith('.ps1') && PLAIN_PROG.test(info.prog) ? t('cmd.run', { prog: info.prog }) : t('cmd.powershell')
  }
  if (heredoc && info.family === 'python') return t('cmd.python')
  if (heredoc && info.family === 'node') return t('cmd.node')
  // 'cat > file <<EOF' writes: a plain output redirection turns a reading program into a writer.
  if (info.family === 'file_read') return prog ? t(/(^|[^\d&>])>>?\s*[^\s&>]/.test(seg) ? 'cmd.write' : 'cmd.read', { prog }) : t('cmd.generic')
  if (info.family === 'file_write') return prog ? t('cmd.write', { prog }) : t('cmd.generic')
  if (info.family === 'python' && /\s-[ce]\s/.test(` ${seg} `)) return t('cmd.python')
  if (info.family === 'node' && /\s-e\s/.test(` ${seg} `)) return t('cmd.node')
  // Python modules come as '-m pkg.mod' from the server.
  if (/^-m [\w.]{1,40}$/.test(info.prog)) return t('cmd.run', { prog: `python ${info.prog}` })
  return prog ? t('cmd.run', { prog }) : t('cmd.generic')
}

/** Long or multi-line targets (scripts, prompts) fold behind a toggle in lists. */
export const isLongTarget = (e: ObsEvent) => {
  const s = e.target ?? ''
  return s.length > 110 || /\r?\n/.test(s.trim())
}

/** Short, human target of an event: a file name, a command line, a domain or a tool. */
export function cleanTarget(e: ObsEvent): string {
  const target = e.target ?? ''
  switch (e.kind) {
    case 'file_read': case 'file_write': case 'instructions': return lastSegment(target) || target
    case 'file_search': return target.split(' @ ')[0]
    case 'shell': return command(target)
    case 'web_fetch': return host(target)
    case 'subagent': return target
    case 'delegation': case 'agent_message': return target.split(' · ').slice(-1)[0]
    default: return shortTarget(target) || e.tool || kindLabel(e.kind)
  }
}

/** "Reading architecture.md", "Running pytest -q", "3 subagents running: web-fetch"… */
export function describe(e: ObsEvent | undefined, children: ChildAgent[] = []): string {
  const running = children.filter((c) => c.status === 'running')
  if (running.length) {
    const types = [...new Set(running.filter((c) => c.agent_type).map((c) => subagentType(c.agent_type)))].filter((x) => x !== t('sub.name'))
    if (!types.length) return tn('fleet.subsRunning', running.length)
    return tn('activity.subagents', running.length, { types: `${types.slice(0, 2).join(', ')}${types.length > 2 ? '…' : ''}` })
  }
  if (!e) return t('activity.none')
  if (e.kind === 'prompt') return e.category === 'user' ? t('activity.thinking') : t('activity.receivesTask')
  if (e.kind === 'subagent') return t('activity.launching', { type: subagentType(e.target) })
  if (e.kind === 'shell') return commandText(e)
  if (e.kind === 'compaction') return compactedText(e.detail?.pre_tokens, e.detail?.post_tokens)
  const verb = labelOf('verb', e.kind)
  const target = cleanTarget(e)
  if (!verb) return target
  return e.kind === 'compaction' || e.kind === 'compaction_summary' ? verb : `${verb} ${target}`
}

export interface FeedItem {
  key: string
  events: ObsEvent[]
  /** Several consecutive similar events of one agent collapsed into one row. */
  burst: boolean
  label: string
  op: Op | null
}

const BURST_MIN = 3

/** Folder of a file event, or the tool of any other one: what makes consecutive events "the same thing". */
function burstKey(e: ObsEvent): string {
  if (e.kind === 'file_read' || e.kind === 'file_write' || e.kind === 'file_search') {
    const parts = splitPath((e.target ?? '').split(' @ ').slice(-1)[0])
    return `${e.session_key}|${e.kind}|${parts.slice(0, -1).join('/')}`
  }
  return `${e.session_key}|${e.kind}|${e.tool ?? ''}`
}

type BurstKind = 'file_read' | 'file_write' | 'file_search' | 'shell' | 'web_fetch' | 'web_search' | 'mcp'
const BURST_KINDS: ReadonlySet<string> = new Set<BurstKind>(['file_read', 'file_write', 'file_search', 'shell', 'web_fetch', 'web_search', 'mcp'])

function burstLabel(events: ObsEvent[]): string {
  const e = events[0]
  const n = events.length
  const what = BURST_KINDS.has(e.kind) ? t(`burst.${e.kind as BurstKind}`, { n }) : tn('common.events', n)
  if (e.kind.startsWith('file_')) {
    const parts = splitPath((e.target ?? '').split(' @ ').slice(-1)[0])
    const dir = parts.slice(-3, -1).join('/')
    return dir ? t('burst.in', { what, dir }) : what
  }
  if (e.kind === 'mcp') return `${what} · ${(e.tool ?? '').split('.').slice(-1)[0]}`
  if (e.kind === 'shell') { const p = e.cmd?.prog ?? programOf(mainSegments(e.target ?? '')[0] ?? ''); return p && PLAIN_PROG.test(p) ? `${what} · ${p}` : what }
  return what
}

/** Newest-first events → feed rows, collapsing runs of BURST_MIN or more similar events of the same agent. */
export function groupBursts(events: ObsEvent[]): FeedItem[] {
  const out: FeedItem[] = []
  let run: ObsEvent[] = []
  const flush = () => {
    if (!run.length) return
    if (run.length >= BURST_MIN) {
      out.push({ key: `b:${run[0].session_key}:${run[0].id}`, events: run, burst: true, label: burstLabel(run), op: opOf(run[0].kind) })
    } else {
      for (const e of run) out.push({ key: `${e.session_key}:${e.id}`, events: [e], burst: false, label: describe(e), op: opOf(e.kind) })
    }
    run = []
  }
  for (const e of events) {
    if (run.length && burstKey(run[0]) !== burstKey(e)) flush()
    run.push(e)
  }
  flush()
  return out
}
