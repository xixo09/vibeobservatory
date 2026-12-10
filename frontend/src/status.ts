import { useEffect, useRef, useState } from 'react'
import { t, tn } from './i18n'
import { takeNewCompactions } from './compaction'
import { playChime, unlockAudio } from './sound'
import type { AgentStatus, AgentThread, ChildStatus, ObsEvent, SessionSummary } from './types'

/** Labels are getters: they follow the current language. */
export const STATUS: Record<AgentStatus, { readonly label: string; color: string }> = {
  waiting: { get label() { return t('status.waiting') }, color: 'var(--data-success)' },
  working: { get label() { return t('status.working') }, color: 'var(--data-success)' },
  approval: { get label() { return t('status.approval') }, color: 'var(--data-error)' },
  error: { get label() { return t('status.error') }, color: 'var(--data-error)' },
  idle: { get label() { return t('status.idle') }, color: 'var(--muted)' },
}

/** Worth a look, but nobody is blocked waiting for the user. */
const WARN = 'var(--data-warning)'

/** Same target repeated in a row: a cheap signal of an agent stuck in a loop. */
export function loopSuspect(recent: ObsEvent[] | undefined, n = 4): ObsEvent | null {
  const r = (recent ?? []).filter((e) => e.kind !== 'prompt' && e.kind !== 'instructions')
  if (r.length < n) return null
  const first = r[0]
  if (!first.target) return null
  return r.slice(0, n).every((e) => e.target === first.target && e.kind === first.kind) ? first : null
}

export interface Toast {
  id: number
  threadId: string
  title: string
  text: string
  color: string
}

const NOTIFY_KEY = 'observatory.notify'
const SOUND_KEY = 'observatory.sound'

export function approvalReason(a: AgentThread): string {
  return /question|input|ask_user/i.test(a.pending_kind ?? '') ? t('alert.question') : t('alert.approval')
}

function readPref(key: string): boolean {
  try { return localStorage.getItem(key) === '1' } catch { return false }
}

function writePref(key: string, on: boolean) {
  try { localStorage.setItem(key, on ? '1' : '0') } catch { /* storage blocked */ }
}

/** Silent: the sound is its own switch. `renotify` shows it again when the thread's previous one is still listed. */
function systemNotification(title: string, body: string, tag: string) {
  const options: NotificationOptions & { renotify: boolean } = { body, tag, silent: true, renotify: true }
  try { new Notification(title, options) } catch { /* not supported */ }
}

/**
 * Watches status transitions of open T3 threads and raises in-page toasts and, each if switched on,
 * system notifications and a sound. Pure client side: no tokens, no hooks.
 */
export function useAlerts(agents: AgentThread[] | undefined, outside?: SessionSummary[]) {
  const prev = useRef<Map<string, AgentThread['status']> | null>(null)
  const [toasts, setToasts] = useState<Toast[]>([])
  const [notify, setNotifyState] = useState<boolean>(() => readPref(NOTIFY_KEY) && typeof Notification !== 'undefined' && Notification.permission === 'granted')
  const [blocked, setBlocked] = useState(false)  // the browser refused the notification permission
  const [sound, setSoundState] = useState<boolean>(() => readPref(SOUND_KEY))
  const seq = useRef(0)

  const setNotify = async (on: boolean) => {
    const granted = !on || (typeof Notification !== 'undefined'
      && (Notification.permission === 'granted' || await Notification.requestPermission() === 'granted'))
    setBlocked(!granted)
    writePref(NOTIFY_KEY, on && granted)
    setNotifyState(on && granted)
  }

  const setSound = (on: boolean) => {
    writePref(SOUND_KEY, on)
    setSoundState(on)
    if (on) void playChime('done')
  }

  // After a reload the browser keeps audio locked until the first click or key press.
  useEffect(() => {
    if (!sound) return
    window.addEventListener('pointerdown', unlockAudio)
    window.addEventListener('keydown', unlockAudio)
    return () => { window.removeEventListener('pointerdown', unlockAudio); window.removeEventListener('keydown', unlockAudio) }
  }, [sound])

  useEffect(() => {
    if (!agents) return
    const next = new Map(agents.map((a) => [a.thread_id, a.status]))
    const before = prev.current
    prev.current = next
    if (!before) return // first load: no alerts for the existing state
    const fresh: Toast[] = []
    let needs = false  // someone waits for the user: wins over a plain finish
    for (const a of agents) {
      const was = before.get(a.thread_id)
      if (!was || was === a.status) continue
      let text = ''
      if (a.status === 'approval') text = approvalReason(a)
      else if (a.status === 'error') text = t('alert.error')
      else if ((was === 'working' || was === 'waiting') && a.status === 'idle') text = t('alert.done')
      if (!text) continue
      if (a.status !== 'idle') needs = true
      fresh.push({ id: ++seq.current, threadId: a.thread_id, title: a.title, text, color: STATUS[a.status].color })
    }
    if (!fresh.length) return
    // A status transition seen in the poll raises a toast together with its sound and system notification.
    // oxlint-disable-next-line react/set-state-in-effect
    setToasts((list) => [...fresh, ...list].slice(0, 5))
    if (notify && typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      for (const f of fresh) systemNotification(f.title, f.text, f.threadId)
    }
    if (sound) void playChime(needs ? 'needs' : 'done')
    const ids = fresh.map((f) => f.id)
    setTimeout(() => setToasts((list) => list.filter((x) => !ids.includes(x.id))), 12000)
  }, [agents, notify, sound])

  // Finished compactions: one browser notification each (ids remembered across reloads), only with notifications on.
  useEffect(() => {
    if (!agents || !notify || typeof Notification === 'undefined' || Notification.permission !== 'granted') return
    for (const c of takeNewCompactions(agents, outside ?? [], Date.now())) {
      systemNotification(c.title, c.text, `compaction:${c.id}`)
    }
  }, [agents, outside, notify])

  const dismiss = (id: number) => setToasts((list) => list.filter((x) => x.id !== id))
  return { toasts, dismiss, notify, setNotify, blocked, sound, setSound }
}

/** Subagent lifecycle (children[]): dots carry live status only, never the provider. */
export const CHILD_STATUS: Record<ChildStatus, { readonly label: string; color: string }> = {
  running: { get label() { return t('child.running') }, color: STATUS.working.color },
  done: { get label() { return t('child.done') }, color: 'var(--data-other)' },
  error: { get label() { return t('child.error') }, color: STATUS.error.color },
}

/** Context share above which a thread is flagged before compaction. */
export const CTX_WARN = 70

export interface Attention {
  thread: AgentThread
  kind: 'approval' | 'error' | 'loop' | 'context' | 'secrets'
  text: string
  color: string
}

/** Threads that need the user: approvals, errors, suspected loops, context above CTX_WARN %, secrets accesses. */
export function needsAttention(agents: AgentThread[], secretsVisible: boolean): Attention[] {
  const out: Attention[] = []
  for (const a of agents) {
    if (a.snoozed) continue
    const s = a.session
    if (a.status === 'approval') out.push({ thread: a, kind: 'approval', color: STATUS.approval.color, text: approvalReason(a) })
    if (a.status === 'error') out.push({ thread: a, kind: 'error', color: STATUS.error.color, text: t('att.error') })
    const loop = loopSuspect(s?.recent)
    if (loop && a.status === 'working') out.push({ thread: a, kind: 'loop', color: WARN, text: t('att.loop', { target: (loop.target ?? '').slice(0, 40) }) })
    const max = s?.max_context_tokens ?? a.max_context_tokens
    const pct = s?.current_context != null && max ? Math.round((s.current_context / max) * 100) : null
    if (pct != null && pct >= CTX_WARN) out.push({ thread: a, kind: 'context', color: pct >= 90 ? STATUS.error.color : WARN, text: t('att.context', { pct }) })
    if (secretsVisible && (s?.audit?.secrets ?? 0) > 0) out.push({ thread: a, kind: 'secrets', color: 'var(--data-secrets)', text: tn('att.secrets', s!.audit!.secrets) })
  }
  const rank = { approval: 0, error: 1, loop: 2, context: 3, secrets: 4 }
  return out.sort((x, y) => rank[x.kind] - rank[y.kind])
}

/**
 * Stable order across live ticks: by an immutable creation time (newest first), never by updated_at, so rows
 * do not jump under the cursor when an agent becomes active. Ties keep the server order.
 */
export function stableOrder<T>(items: T[], created: (x: T) => string | null | undefined): T[] {
  return items.map((x, i) => ({ x, i, k: created(x) ?? '' }))
    .sort((a, b) => b.k.localeCompare(a.k) || a.i - b.i)
    .map((r) => r.x)
}
