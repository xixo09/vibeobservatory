import { useSyncExternalStore } from 'react'

// Menu order: Dark and Light first, then the other palettes from darkest to lightest. Keep the blocking bootstrap in sync.
export const PALETTES = ['midnight', 'daylight', 'graphite', 'night', 'slate', 'sand'] as const
export type Palette = typeof PALETTES[number]
export interface ThemePreference { palette: Palette }

const KEY = 'vibeobservatory.theme'
const root = document.documentElement
const listeners = new Set<() => void>()

/** Without a saved choice, Dark or Light follows the system appearance (dark when it cannot be read). */
function systemDefault(): Palette {
  try { return matchMedia('(prefers-color-scheme: light)').matches ? 'daylight' : 'midnight' } catch { return 'midnight' }
}

export function parseTheme(value: unknown): ThemePreference {
  const saved = value as { palette?: Palette; mode?: string } | null
  if (PALETTES.includes(saved?.palette as Palette)) return { palette: saved!.palette! }
  // The old free accent is deliberately folded into the Dark or Light palette.
  if (saved?.mode === 'light') return { palette: 'daylight' }
  if (saved?.mode === 'dark') return { palette: 'midnight' }
  return { palette: systemDefault() }
}

let current = parseTheme({ palette: root.dataset.palette })

function apply(): void {
  root.dataset.palette = current.palette
  root.dataset.theme = current.palette === 'sand' || current.palette === 'daylight' ? 'light' : 'dark'
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
  if (meta) meta.content = getComputedStyle(root).getPropertyValue('--bg').trim()
}

export function setTheme(preference: ThemePreference): void {
  current = parseTheme(preference)
  apply()
  try { localStorage.setItem(KEY, JSON.stringify(current)) } catch { /* Storage blocked: session preference still works. */ }
  for (const listener of listeners) listener()
}

window.addEventListener('storage', (event) => {
  if (event.key !== KEY && event.key !== null) return
  try { current = parseTheme(JSON.parse(event.newValue || 'null')) } catch { current = parseTheme(null) }
  apply()
  for (const listener of listeners) listener()
})
apply()

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function useTheme(): ThemePreference {
  return useSyncExternalStore(subscribe, () => current)
}

/** Widgets with their own theme classes (React Flow) follow palette changes as well. */
export function useResolvedTheme(): 'light' | 'dark' {
  return useSyncExternalStore(subscribe, () => root.dataset.theme as 'light' | 'dark')
}
