import { useEffect, useState } from 'react'

export type Route =
  | { view: 'fleet' }
  | { view: 'history'; live?: boolean }
  | { view: 'stats'; section?: 'quota' }
  | { view: 'map'; threadId?: string }
  | { view: 'settings' }
  | { view: 'setup' }
  | { view: 'agent'; threadId: string }
  | { view: 'session'; key: string }

export function parseHash(hash: string): Route {
  const h = hash.replace(/^#\/?/, '')
  const [head, ...rest] = h.split('/')
  let arg: string
  try { arg = decodeURIComponent(rest.join('/')) } catch { return { view: 'fleet' } }
  if (head === 'history') return arg === 'live' ? { view: 'history', live: true } : { view: 'history' }
  if (head === 'stats') return arg === 'quota' ? { view: 'stats', section: 'quota' } : { view: 'stats' }
  if (head === 'settings') return { view: 'settings' }
  if (head === 'setup') return { view: 'setup' }
  const map = head || (!hash ? location.pathname.replace(/^\/+|\/+$/g, '') : '')
  // The old trial variants (/map-v2 … /map-v5) now open the single map.
  if (/^map(-v\d)?$/.test(map)) return arg && head === 'map' ? { view: 'map', threadId: arg } : { view: 'map' }
  if (head === 'agent' && arg) return { view: 'agent', threadId: arg }
  if (head === 'session' && arg) return { view: 'session', key: arg }
  return { view: 'fleet' }
}

export function href(r: Route): string {
  switch (r.view) {
    case 'history': return r.live ? '#/history/live' : '#/history'
    case 'stats': return r.section ? `#/stats/${r.section}` : '#/stats'
    case 'map': return r.threadId ? `#/map/${encodeURIComponent(r.threadId)}` : '#/map'
    case 'settings': return '#/settings'
    case 'setup': return '#/setup'
    case 'agent': return `#/agent/${encodeURIComponent(r.threadId)}`
    case 'session': return `#/session/${encodeURIComponent(r.key)}`
    default: return '#/'
  }
}

export function go(r: Route): void {
  location.hash = href(r)
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseHash(location.hash))
  useEffect(() => {
    const on = () => setRoute(parseHash(location.hash))
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}
