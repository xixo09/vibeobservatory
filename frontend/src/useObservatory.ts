import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, wsUrl } from './api'
import type { AgentsResponse, CollectorStatus, ObsEvent } from './types'

export interface ObservatoryState {
  data: AgentsResponse | null
  connected: boolean
  status: CollectorStatus | null
  clientMode: string
  feed: ObsEvent[]
  now: number
  /** Epoch ms of the last successful reload (0 until the first one). */
  lastOk: number
  /** Bumped on every new event for a session key: lets detail views refetch only when needed. */
  touched: Record<string, number>
}

const POLL_MS = 4000
/** The server pings every 10 s; this long without any message means the socket is dead. */
const WS_SILENCE_MS = 30000

export function useObservatory(minutes: number): ObservatoryState {
  const [data, setData] = useState<AgentsResponse | null>(null)
  const [connected, setConnected] = useState(false)
  const [status, setStatus] = useState<CollectorStatus | null>(null)
  const [clientMode, setClientMode] = useState('label')
  const [feed, setFeed] = useState<ObsEvent[]>([])
  const [touched, setTouched] = useState<Record<string, number>>({})
  const [now, setNow] = useState(() => Date.now())
  const [lastOk, setLastOk] = useState(0)
  const minutesRef = useRef(minutes)
  useLayoutEffect(() => { minutesRef.current = minutes }, [minutes])
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null)
  const inFlight = useRef(false)
  const again = useRef(false)

  /** One reload at a time; a request made meanwhile runs once the current one ends. */
  const reload = useCallback(async () => {
    if (inFlight.current) { again.current = true; return }
    inFlight.current = true
    do {
      again.current = false
      try {
        const [agents, st] = await Promise.all([api.agents(minutesRef.current), api.status()])
        setData(agents)
        setStatus(st.collector)
        setClientMode(st.client_mode)
        setLastOk(Date.now())
      } catch {
        /* server restarting or request timed out: the next poll retries */
      }
    } while (again.current)
    inFlight.current = false
  }, [])

  /** Coalesce bursts of WebSocket messages into one reload. */
  const soon = useCallback(() => {
    if (pending.current) return
    pending.current = setTimeout(() => { pending.current = null; void reload() }, 600)
  }, [reload])

  useEffect(() => {
    void reload()
    const t = setInterval(() => void reload(), POLL_MS)
    return () => clearInterval(t)
  }, [reload, minutes])

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [])

  useEffect(() => {
    let ws: WebSocket | null = null
    let retry: ReturnType<typeof setTimeout> | null = null
    let closed = false
    let lastMsg = Date.now()

    const drop = () => {
      if (!ws) return
      ws.onopen = ws.onclose = ws.onmessage = ws.onerror = null
      try { ws.close() } catch { /* already gone */ }
      ws = null
      setConnected(false)
    }
    const open = () => {
      if (closed) return
      drop()
      lastMsg = Date.now()
      const sock = new WebSocket(wsUrl())
      ws = sock
      sock.onopen = () => { lastMsg = Date.now(); setConnected(true); void reload() }
      sock.onclose = () => {
        if (ws !== sock) return
        ws = null
        setConnected(false)
        if (!closed && !retry) retry = setTimeout(() => { retry = null; open() }, 3000)
      }
      sock.onmessage = (m) => {
        lastMsg = Date.now()
        let msg: { type?: string; event?: ObsEvent }
        try { msg = JSON.parse(m.data as string) } catch { return }
        if (msg.type === 'event' && msg.event) {
          const e = msg.event
          setFeed((prev) => [e, ...prev].slice(0, 120))
          setTouched((prev) => ({ ...prev, [e.session_key]: (prev[e.session_key] ?? 0) + 1 }))
          soon()
        } else if (msg.type === 'sessions') {
          soon()
        }
      }
    }
    /** A socket can die without firing onclose (sleep, frozen tab, half-open TCP): reopen it. */
    const check = () => {
      if (closed || retry) return
      if (!ws || Date.now() - lastMsg > WS_SILENCE_MS) open()
    }
    const watchdog = setInterval(check, 5000)
    /** Background tabs get their timers throttled or frozen: catch up at once when shown again. */
    const onVisible = () => {
      if (document.visibilityState !== 'visible') return
      void reload()
      check()
    }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('online', onVisible)
    open()
    return () => {
      closed = true
      clearInterval(watchdog)
      if (retry) clearTimeout(retry)
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('online', onVisible)
      drop()
    }
  }, [reload, soon])

  return { data, connected, status, clientMode, feed, now, lastOk, touched }
}
