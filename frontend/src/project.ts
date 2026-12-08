import { t } from './i18n'

/** Project monogram and colour, same rules as T3 Code's ProjectMonogram so groups look alike in both apps. */

// Tailwind 400 shades (T3 uses them in dark mode), in T3's palette order: the hash indexes this list.
const PALETTE = [
  '#9ca3af', '#f87171', '#fb923c', '#fbbf24', '#facc15', '#a3e635', '#4ade80', '#34d399', '#2dd4bf',
  '#22d3ee', '#38bdf8', '#60a5fa', '#818cf8', '#a78bfa', '#c084fc', '#e879f9', '#f472b6', '#fb7185',
]
const NO_PROJECT = new Set(['no project', 'sin proyecto'])
const CJK = /^[\p{scx=Han}\p{scx=Hiragana}\p{scx=Katakana}\p{scx=Hangul}]/u

export function projectName(project: string | null | undefined): string {
  const clean = project?.trim()
  // Also an already-translated label (memoised before a language switch) maps back to the current language.
  if (!clean || clean === '—' || NO_PROJECT.has(clean.toLowerCase())) return t('common.noProject')
  return clean
}

export function projectMonogram(name: string): string {
  const words = name.normalize('NFKC').trim().match(/[\p{L}\p{N}]+/gu) ?? []
  const first = words[0]
  if (!first) return 'PR'
  const chars = Array.from(first)
  const a = chars[0] ?? 'P'
  if (CJK.test(a)) return a
  const b = chars.slice(1).find((c) => /\p{N}/u.test(c))
    ?? (words.length > 1 ? Array.from(words[words.length - 1])[0] : chars[chars.length - 1])
    ?? a
  return Array.from(`${a}${b}`.toUpperCase()).slice(0, 2).join('')
}

export function projectColor(name: string): string {
  const key = name.normalize('NFKC').trim().toLocaleLowerCase('en-US') || 'project'
  let n = 0
  for (const ch of key) n = (n * 31 + (ch.codePointAt(0) ?? 0)) % PALETTE.length
  return PALETTE[n] ?? PALETTE[11]
}

/** Groups items by project, keeping the first-seen order of projects and of items inside each one. */
export function groupByProject<T>(items: T[], project: (x: T) => string | null | undefined): [string, T[]][] {
  const groups = new Map<string, T[]>()
  for (const x of items) {
    const k = projectName(project(x))
    const list = groups.get(k) ?? []
    list.push(x)
    groups.set(k, list)
  }
  return [...groups.entries()]
}
