/** Tiny in-house i18n: typed dictionaries, {name} interpolation, one/other plurals and locale-aware formatting. */
import { useSyncExternalStore } from 'react'
import { en } from './locales/en'
import { es } from './locales/es'

export type Lang = 'en' | 'es'
export type Key = keyof typeof en
type PluralOf<K> = K extends `${infer P}.other` ? (`${P}.one` extends Key ? P : never) : never
/** Keys that come as a '<key>.one' / '<key>.other' pair. */
export type PluralKey = PluralOf<Key>
type Vars = Record<string, string | number>

export const LANGS: Lang[] = ['en', 'es']
const LANG_KEY = 'vibeobservatory.lang'
/** en-GB keeps the 24-hour clock and the day/month order, so both languages need the same column widths. */
const LOCALE: Record<Lang, string> = { en: 'en-GB', es: 'es-ES' }
const DICTS: Record<Lang, Record<Key, string>> = { en, es }

function initialLang(): Lang {
  try {
    const saved = localStorage.getItem(LANG_KEY)
    if (saved === 'en' || saved === 'es') return saved
  } catch { /* storage blocked: use the browser language */ }
  return navigator.language?.toLowerCase().startsWith('es') ? 'es' : 'en'
}

let current: Lang = initialLang()
const listeners = new Set<() => void>()
document.documentElement.lang = current

const getLang = (): Lang => current

export function setLang(lang: Lang): void {
  if (lang === current) return
  current = lang
  document.documentElement.lang = lang
  try { localStorage.setItem(LANG_KEY, lang) } catch { /* storage blocked: only for this page load */ }
  for (const fn of listeners) fn()
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

/** Current language; the component re-renders when it changes. App uses it, so the whole tree follows. */
export function useLang(): Lang {
  return useSyncExternalStore(subscribe, getLang)
}

/** Text of a key. Call it while rendering (or from a getter), never once at module load. */
export function t(key: Key, vars?: Vars): string {
  const text = DICTS[current][key]
  return vars ? text.replace(/\{(\w+)\}/g, (m, name: string) => (Object.hasOwn(vars, name) ? String(vars[name]) : m)) : text
}

/** Plural text for a count; {n} is the count unless `vars` brings its own (e.g. already formatted). */
export function tn(key: PluralKey, n: number, vars?: Vars): string {
  return t(`${key}.${n === 1 ? 'one' : 'other'}` as Key, { n, ...vars })
}

/** Label of a stable API id ('kind' + 'file_read'), or undefined for an id without one. */
export function labelOf(ns: 'family' | 'intent' | 'kind' | 'op' | 'reason' | 'verb', id: string): string | undefined {
  const key = `${ns}.${id}`
  return Object.hasOwn(en, key) ? t(key as Key) : undefined
}

// ---------- locale-aware formatting

export function fmtInt(n: number | null | undefined): string {
  if (n == null) return '—'
  // 'always': Spanish skips the separator below 10 000 by default ('6387' next to '11.101').
  return Math.round(n).toLocaleString(LOCALE[current], { useGrouping: 'always' } as Intl.NumberFormatOptions)
}

/** A calendar day ('2026-11-25') as '25 nov' / 'Nov 25', with the year when asked. */
export function fmtDay(day: string | null | undefined, withYear = false): string {
  if (!day) return '—'
  const d = new Date(`${day.slice(0, 10)}T12:00:00`)
  if (Number.isNaN(d.getTime())) return day
  return d.toLocaleDateString(LOCALE[current], { day: 'numeric', month: 'short', ...(withYear ? { year: 'numeric' } : {}) })
}

export function ago(ts: string | null | undefined, now = Date.now()): string {
  if (!ts) return '—'
  const s = Math.max(0, Math.round((now - Date.parse(ts)) / 1000))
  if (s < 60) return t('ago.seconds', { n: s })
  if (s < 3600) return t('ago.minutes', { n: Math.round(s / 60) })
  if (s < 86400) return t('ago.hours', { n: Math.round(s / 3600) })
  return new Date(ts).toLocaleDateString(LOCALE[current], { day: '2-digit', month: 'short' })
}

export function clock(ts: string | null | undefined): string {
  if (!ts) return '—'
  return new Date(ts).toLocaleString(LOCALE[current], { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

export function clockShort(ts: string | null | undefined): string {
  if (!ts) return '—'
  return new Date(ts).toLocaleString(LOCALE[current], { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
}

export function clockTime(ts: string | null | undefined, timeZone?: string): string {
  if (!ts) return ''
  return new Date(ts).toLocaleTimeString(LOCALE[current], { hour: '2-digit', minute: '2-digit', timeZone })
}

/** Why an instruction file was loaded ('initial', 'nested_traversal'…) in plain words; unknown ids pass through. */
export function reasonLabel(reason: unknown): string {
  if (typeof reason !== 'string' || !reason) return '—'
  return labelOf('reason', reason) ?? reason.replace(/_/g, ' ')
}

/** A future or recent moment in local time: '23:39' today, 'Fri 18:59' this week, '10 Dec 23:00' later. */
export function fmtWhen(ts: string | null | undefined, now = Date.now()): string {
  if (!ts) return '—'
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return '—'
  const time = d.toLocaleTimeString(LOCALE[current], { hour: '2-digit', minute: '2-digit' })
  if (d.toDateString() === new Date(now).toDateString()) return time
  if (Math.abs(d.getTime() - now) < 6 * 86400_000) {
    return `${d.toLocaleDateString(LOCALE[current], { weekday: 'short' })} ${time}`
  }
  return `${d.toLocaleDateString(LOCALE[current], { day: 'numeric', month: 'short' })} ${time}`
}

/** US dollars (API list prices are in USD). */
export function fmtUsd(n: number | null | undefined): string {
  if (n == null) return '—'
  const digits = Math.abs(n) < 100 ? 2 : 0
  return n.toLocaleString(LOCALE[current], { style: 'currency', currency: 'USD', minimumFractionDigits: digits, maximumFractionDigits: digits })
}

/** An amount in US dollars or euros, in the current language's format ('1.234,56 €' / '€1,234.56'). */
export function fmtMoney(n: number | null | undefined, currency: 'USD' | 'EUR'): string {
  if (n == null) return '—'
  const digits = Math.abs(n) < 100 ? 2 : 0
  return n.toLocaleString(LOCALE[current], { style: 'currency', currency, minimumFractionDigits: digits, maximumFractionDigits: digits })
}

/** A decimal number with a fixed number of decimals in the current language ('1,0846' / '1.0846'). */
export function fmtDecimal(n: number, digits: number): string {
  return n.toLocaleString(LOCALE[current], { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

/** A calendar month ('2026-12-01') as 'dic 2026' / 'Dec 2026', or 'diciembre de 2026' / 'December 2026' when long. */
export function fmtMonth(day: string, long = false): string {
  const d = new Date(`${day.slice(0, 10)}T12:00:00`)
  if (Number.isNaN(d.getTime())) return day
  return d.toLocaleDateString(LOCALE[current], { month: long ? 'long' : 'short', year: 'numeric' })
}

/** A calendar day with its weekday ('mar, 8 dic 2026' / 'Tue 8 Dec 2026'). */
export function fmtDayLong(day: string): string {
  const d = new Date(`${day.slice(0, 10)}T12:00:00`)
  if (Number.isNaN(d.getTime())) return day
  return d.toLocaleDateString(LOCALE[current], { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })
}

/** A percentage as shown in quota bars: whole numbers, one decimal below 10 when it is not whole. */
export function fmtPctValue(n: number | null | undefined): string {
  if (n == null) return '—'
  const v = n < 10 && !Number.isInteger(n) ? n.toFixed(1) : String(Math.round(n))
  return `${current === 'es' ? v.replace('.', ',') : v}%`  // same style as the context percentages
}
