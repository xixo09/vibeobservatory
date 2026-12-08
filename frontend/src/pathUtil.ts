/** Path helpers for agent-space paths, which may be Windows (`C:\x`) or POSIX (`/home/u/x`). */

export const PATH_SPLIT = /[\\/]/

export function splitPath(p: string): string[] {
  return p.split(PATH_SPLIT).filter(Boolean)
}

/** Separator to rebuild a path: '/' for POSIX-looking paths, '\' otherwise. */
export function sepOf(p?: string | null): string {
  if (!p) return '\\'
  if (p.startsWith('/')) return '/'
  return !p.includes('\\') && p.includes('/') ? '/' : '\\'
}

export function joinWith(sep: string, ...parts: string[]): string {
  const kept = parts.filter(Boolean)
  return kept.reduce((acc, part) => (acc ? (acc.endsWith(sep) ? acc + part : `${acc}${sep}${part}`) : part), '')
}

export function lastSegment(p: string): string {
  return splitPath(p).at(-1) ?? p
}
