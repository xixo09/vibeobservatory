import { labelOf, t } from './i18n'
import type { IconName } from './icons'
import type { Category, ResGroup } from './types'

/** Labels are getters: they follow the current language. Read them while rendering; do not copy or spread them. */
export interface CategoryInfo {
  readonly label: string
  icon: IconName
  color: string
}

export const CATEGORIES: Record<Category, CategoryInfo> = {
  internet: { get label() { return t('category.internet') }, icon: 'globe', color: '#56c8f5' },
  vault: { get label() { return t('category.vault') }, icon: 'vault', color: '#b392f0' },
  project: { get label() { return t('category.project') }, icon: 'folder', color: '#5ad19a' },
  instructions: { get label() { return t('category.instructions') }, icon: 'book', color: '#f2c46d' },
  state: { get label() { return t('category.state') }, icon: 'pin', color: '#fb923c' },
  mcp: { get label() { return t('category.mcp') }, icon: 'plug', color: '#f472b6' },
  agent: { get label() { return t('category.agent') }, icon: 'bot', color: '#7aa2ff' },
  shell: { get label() { return t('category.shell') }, icon: 'terminal', color: '#94a3b8' },
  folder: { get label() { return t('category.folder') }, icon: 'folders', color: '#2dd4bf' },
  config: { get label() { return t('category.config') }, icon: 'cog', color: '#a3a3a3' },
  user: { get label() { return t('category.user') }, icon: 'message', color: '#e2e8f0' },
  secrets: { get label() { return t('category.secrets') }, icon: 'key', color: '#facc15' },
  other: { get label() { return t('category.other') }, icon: 'wrench', color: '#64748b' },
}

/** Display name of a stable event kind id. */
export function kindLabel(kind: string): string {
  return labelOf('kind', kind) ?? kind
}

/** Display name of a resource id: shell families or intents, and the fixed ids of memory and web search. */
export function resLabel(group: ResGroup, r: string, intent = false): string {
  if (group === 'shell') return (intent ? labelOf('intent', r) : undefined) ?? labelOf('family', r) ?? labelOf('intent', r) ?? r
  if (group === 'memory' && r === 'memory') return t('resource.memory')
  if (group === 'internet' && r === 'web_search') return t('resource.webSearch')
  if (group === 'internet') return r.replace(/^www\./i, '')
  return r
}

export interface GroupInfo extends CategoryInfo {
  side: 'left' | 'right'
  tree?: boolean
}

/** Resource groups of the map, in drawing order per side. */
export const GROUPS: Record<ResGroup, GroupInfo> = {
  instructions: { get label() { return t('category.instructions') }, icon: 'book', color: '#f2c46d', side: 'left' },
  memory: { get label() { return t('group.memory') }, icon: 'memory', color: '#a3e635', side: 'left' },
  hook: { get label() { return t('group.hook') }, icon: 'hook', color: '#e879f9', side: 'left' },
  skill: { get label() { return t('group.skill') }, icon: 'sparkle', color: '#ff9e7a', side: 'left' },
  mcp: { get label() { return t('category.mcp') }, icon: 'plug', color: '#f472b6', side: 'left' },
  agent: { get label() { return t('category.agent') }, icon: 'bot', color: '#7aa2ff', side: 'left' },
  internet: { get label() { return t('category.internet') }, icon: 'globe', color: '#56c8f5', side: 'left' },
  shell: { get label() { return t('group.shell') }, icon: 'terminal', color: '#94a3b8', side: 'left' },
  project: { get label() { return t('category.project') }, icon: 'folder', color: '#5ad19a', side: 'right', tree: true },
  vault: { get label() { return t('category.vault') }, icon: 'vault', color: '#b392f0', side: 'right', tree: true },
  folder: { get label() { return t('category.folder') }, icon: 'folders', color: '#2dd4bf', side: 'right', tree: true },
}

/** Groups hidden until the user turns them on. Empty: the map shows everything, as it always did. */
export const DEFAULT_HIDDEN: ResGroup[] = []

/** Column order of the lane view. */
export const LANE_ORDER: ResGroup[] = ['instructions', 'memory', 'hook', 'skill', 'mcp', 'agent', 'vault', 'internet', 'shell', 'project', 'folder']

export function cat(c: string): CategoryInfo {
  return CATEGORIES[(c as Category)] ?? CATEGORIES.other
}

/** Profile accent colors from /api/config (user pins or T3 accentColor), keyed by stable profile id. */
const PROFILE_COLORS = new Map<string, string>()
const DRIVER_COLORS: Record<string, string> = { claude: '#60a5fa', codex: '#34d399', gemini: '#a78bfa' }

/** State file names from /api/config (e.g. STATE.md), matched case-insensitively. */
const STATE_FILES = new Set<string>(['state.md'])

export function setStateFiles(names: string[] | undefined): void {
  if (!names?.length) return
  STATE_FILES.clear()
  for (const n of names) STATE_FILES.add(n.toLowerCase())
}

export function isStateFile(name: string): boolean {
  return STATE_FILES.has(name.toLowerCase())
}

export function setProfileColors(profiles: { id: string; color?: string | null }[]): void {
  PROFILE_COLORS.clear()
  for (const p of profiles) if (p.color) PROFILE_COLORS.set(p.id, p.color)
}

/** Colour the app already uses for a profile or driver, if any (no grey fallback). */
export function knownColor(profile: string): string | undefined {
  return PROFILE_COLORS.get(profile) ?? DRIVER_COLORS[profile]
}

/** Extra colours for accounts without one, distinct from the default driver colours. */
export const ACCOUNT_PALETTE = ['#fbbf24', '#f472b6', '#fb923c', '#38bdf8', '#c084fc', '#4ade80', '#f87171', '#facc15']

export function providerColor(profile: string): string {
  return PROFILE_COLORS.get(profile) ?? DRIVER_COLORS[profile] ?? '#94a3b8'
}

/** One operation palette for the Map, the activity strip, the feed and the logs. */
export type Op = 'read' | 'run' | 'write' | 'error' | 'secrets'
export const OPS: Record<Op, { readonly label: string; color: string }> = {
  read: { get label() { return t('ops.read') }, color: '#56c8f5' },
  run: { get label() { return t('ops.run') }, color: '#a78bfa' },
  write: { get label() { return t('ops.write') }, color: '#fb923c' },
  error: { get label() { return t('ops.error') }, color: '#f87171' },
  secrets: { get label() { return t('ops.secrets') }, color: '#facc15' },
}

/** Operation class of an event kind (null: not an operation, e.g. a prompt). */
export function opOf(kind: string): Op | null {
  if (kind === 'file_write') return 'write'
  if (['file_read', 'file_search', 'web_search', 'web_fetch', 'instructions', 'skill'].includes(kind)) return 'read'
  if (['shell', 'mcp', 'subagent', 'delegation', 'agent_message', 'hook', 'tool'].includes(kind)) return 'run'
  return null
}
