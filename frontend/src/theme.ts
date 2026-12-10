import { useSyncExternalStore } from 'react'

export const MODES = ['light', 'dark', 'system'] as const
export const ACCENTS = ['indigo', 'teal', 'blue', 'green', 'amber', 'rose'] as const
export type ThemeMode = typeof MODES[number]
export type Accent = typeof ACCENTS[number]
export interface ThemePreference { mode: ThemeMode; accent: Accent }

const KEY = 'vibeobservatory.theme'
const root = document.documentElement
const media = matchMedia('(prefers-color-scheme: dark)')
const listeners = new Set<() => void>()

function parse(value: unknown): ThemePreference {
  const saved = value as Partial<ThemePreference> | null
  return {
    mode: MODES.includes(saved?.mode as ThemeMode) ? saved!.mode! : 'dark',
    accent: ACCENTS.includes(saved?.accent as Accent) ? saved!.accent! : 'indigo',
  }
}

let current = parse({ mode: root.dataset.themeMode, accent: root.dataset.accent })

function apply(): void {
  root.dataset.themeMode = current.mode
  root.dataset.theme = current.mode === 'system' ? (media.matches ? 'dark' : 'light') : current.mode
  root.dataset.accent = current.accent
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
  if (meta) meta.content = getComputedStyle(root).getPropertyValue('--bg').trim()
}

export function setTheme(preference: ThemePreference): void {
  current = parse(preference)
  apply()
  try { localStorage.setItem(KEY, JSON.stringify(current)) } catch { /* Storage blocked: session preference still works. */ }
  for (const listener of listeners) listener()
}

media.addEventListener('change', () => {
  if (current.mode !== 'system') return
  apply()
  for (const listener of listeners) listener()
})
window.addEventListener('storage', (event) => {
  if (event.key !== KEY && event.key !== null) return
  try { current = parse(JSON.parse(event.newValue || 'null')) } catch { current = parse(null) }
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
