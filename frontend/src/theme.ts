import { useSyncExternalStore } from 'react'

// Ordered from darkest to lightest. Keep the blocking bootstrap in sync.
export const PALETTES = ['midnight', 'graphite', 'night', 'slate', 'sand', 'daylight'] as const
export const THEME_OPTIONS = ['system', ...PALETTES] as const
export type Palette = typeof PALETTES[number]
export type ThemeOption = typeof THEME_OPTIONS[number]
export interface ThemePreference { palette: ThemeOption }

const KEY = 'vibeobservatory.theme'
const root = document.documentElement
const media = matchMedia('(prefers-color-scheme: dark)')
const listeners = new Set<() => void>()

export function parseTheme(value: unknown): ThemePreference {
  const saved = value as { palette?: ThemeOption; mode?: string } | null
  if (THEME_OPTIONS.includes(saved?.palette as ThemeOption)) return { palette: saved!.palette! }
  // The old free accent is deliberately folded into the default light/dark palette.
  if (saved?.mode === 'system') return { palette: 'system' }
  return { palette: saved?.mode === 'light' ? 'daylight' : 'midnight' }
}

let current = parseTheme({ palette: root.dataset.themePreference })

function apply(): void {
  const palette = current.palette === 'system' ? (media.matches ? 'midnight' : 'daylight') : current.palette
  root.dataset.themePreference = current.palette
  root.dataset.palette = palette
  root.dataset.theme = palette === 'sand' || palette === 'daylight' ? 'light' : 'dark'
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
  if (meta) meta.content = getComputedStyle(root).getPropertyValue('--bg').trim()
}

export function setTheme(preference: ThemePreference): void {
  current = parseTheme(preference)
  apply()
  try { localStorage.setItem(KEY, JSON.stringify(current)) } catch { /* Storage blocked: session preference still works. */ }
  for (const listener of listeners) listener()
}

media.addEventListener('change', () => {
  if (current.palette !== 'system') return
  apply()
  for (const listener of listeners) listener()
})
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

/** Widgets with their own theme classes (React Flow) follow system changes as well. */
export function useResolvedTheme(): 'light' | 'dark' {
  return useSyncExternalStore(subscribe, () => root.dataset.theme as 'light' | 'dark')
}
