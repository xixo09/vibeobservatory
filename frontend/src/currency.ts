/** Currency of the estimated API cost: US dollars (the price lists) or euros at one reference rate. */
import { useSyncExternalStore } from 'react'
import { fmtDay, fmtDecimal, t } from './i18n'
import type { FxRate } from './types'

export type Currency = 'USD' | 'EUR'

const KEY = 'vibeobservatory.currency'

/**
 * IANA time zones of the places where the euro is the currency (checked December 2026): the 21 euro area
 * countries (Bulgaria since 2026, Croatia since 2023), their outermost regions and overseas territories that use
 * it, and Andorra, Monaco, San Marino, Vatican City and Montenegro. Kosovo uses the euro but has no zone of its
 * own (Europe/Belgrade is Serbia's). Left out on purpose: London, Zurich, Warsaw, Prague, Budapest, Bucharest,
 * Stockholm, Copenhagen, Oslo, Büsingen (Europe/Busingen, a link to Zurich), northern Cyprus (Asia/Famagusta)
 * and Caribbean Netherlands (America/Kralendijk, US dollar). Old aliases browsers may still report are included.
 */
export const EURO_ZONES: ReadonlySet<string> = new Set([
  // Euro area
  'Europe/Vienna', 'Europe/Brussels', 'Europe/Sofia', 'Europe/Zagreb', 'Asia/Nicosia', 'Europe/Nicosia',
  'Europe/Tallinn', 'Europe/Helsinki', 'Europe/Mariehamn', 'Europe/Paris', 'Europe/Berlin', 'Europe/Athens',
  'Europe/Dublin', 'Eire', 'Europe/Rome', 'Europe/Riga', 'Europe/Vilnius', 'Europe/Luxembourg', 'Europe/Malta',
  'Europe/Amsterdam', 'Europe/Lisbon', 'Portugal', 'Atlantic/Azores', 'Atlantic/Madeira', 'Europe/Bratislava',
  'Europe/Ljubljana', 'Europe/Madrid', 'Africa/Ceuta', 'Atlantic/Canary',
  // French overseas regions and territories that use the euro
  'Indian/Reunion', 'Indian/Mayotte', 'America/Martinique', 'America/Guadeloupe', 'America/Cayenne',
  'America/St_Barthelemy', 'America/Marigot', 'America/Miquelon', 'Indian/Kerguelen',
  // Outside the EU, by agreement or unilaterally
  'Europe/Andorra', 'Europe/Monaco', 'Europe/San_Marino', 'Europe/Vatican', 'Europe/Podgorica',
])

export function browserZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || ''
  } catch {
    return ''
  }
}

/** Euros where the browser's time zone is one that uses them, dollars anywhere else. */
export function defaultCurrency(zone = browserZone()): Currency {
  return EURO_ZONES.has(zone) ? 'EUR' : 'USD'
}

function initial(): Currency {
  try {
    const saved = localStorage.getItem(KEY)
    if (saved === 'USD' || saved === 'EUR') return saved
  } catch { /* storage blocked: use the time zone */ }
  return defaultCurrency()
}

let current: Currency = initial()
const listeners = new Set<() => void>()

export function setCurrency(c: Currency): void {
  if (c === current) return
  current = c
  try { localStorage.setItem(KEY, c) } catch { /* storage blocked: only for this page load */ }
  for (const fn of listeners) fn()
}

export function useCurrency(): Currency {
  return useSyncExternalStore((fn) => { listeners.add(fn); return () => { listeners.delete(fn) } }, () => current)
}

/** Rate, date and origin of a USD-per-EUR rate, formatted for the texts that cite it. */
export function rateParts(fx: FxRate): { rate: string; date: string; source: string } {
  return { rate: fmtDecimal(fx.usd_per_eur, 4), date: fx.date ? fmtDay(fx.date, true) : '—', source: t(`fx.source.${fx.source}`) }
}
