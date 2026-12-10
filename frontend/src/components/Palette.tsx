import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { ago, t } from '../i18n'
import type { Key } from '../i18n'
import { Icon } from '../icons'
import type { IconName } from '../icons'
import { go } from '../route'
import type { Route } from '../route'
import { STATUS } from '../status'
import type { AgentThread, SessionSummary } from '../types'

/** Pages reachable from Ctrl+K, so the keyboard alone can move around the app. */
const PAGES: { route: Route; label: Key; icon: IconName }[] = [
  { route: { view: 'fleet' }, label: 'nav.fleet', icon: 'fleet' },
  { route: { view: 'map' }, label: 'nav.map', icon: 'map' },
  { route: { view: 'history' }, label: 'nav.history', icon: 'history' },
  { route: { view: 'stats' }, label: 'nav.stats', icon: 'stats' },
  { route: { view: 'settings' }, label: 'nav.settings', icon: 'settings' },
]

export function Palette({ agents, onClose }: { agents: AgentThread[]; onClose: () => void }) {
  const [q, setQ] = useState('')
  const [found, setFound] = useState<SessionSummary[]>([])
  const [idx, setIdx] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => { input.current?.focus() }, [])

  useEffect(() => {
    const asked = q.trim()
    if (asked.length < 2) return
    const timer = setTimeout(() => {
      api.sessions({ q: asked, kind: 'main', limit: '15' }).then((r) => setFound(r.sessions))
        .catch(() => setFound([]))
    }, 200)
    return () => clearTimeout(timer)
  }, [q])

  const low = q.toLowerCase()
  // History hits from two characters on; the last answer stays while the next one is on its way.
  const hist = q.trim().length >= 2 ? found : []
  const open = agents.filter((a) => !low || a.title.toLowerCase().includes(low) || a.project.toLowerCase().includes(low))
  const openKeys = new Set(agents.map((a) => a.session?.session_key).filter(Boolean))
  const pages = PAGES.map((p) => ({ ...p, label: t(p.label) }))
    .filter((p) => !low || p.label.toLowerCase().includes(low))
  const items: { key: string; label: string; sub: string; color?: string; icon?: IconName; act: () => void }[] = [
    ...pages.map((p) => ({ key: `p:${p.route.view}`, label: p.label, sub: t('palette.page'), icon: p.icon, act: () => go(p.route) })),
    ...open.map((a) => ({
      key: `t:${a.thread_id}`, label: a.title, sub: `${a.project} · ${STATUS[a.status].label}`, color: STATUS[a.status].color,
      act: () => go({ view: 'agent', threadId: a.thread_id }),
    })),
    ...hist.filter((s) => !openKeys.has(s.session_key)).map((s) => ({
      key: `s:${s.session_key}`, label: s.display_title || s.project, sub: `${s.project} · ${s.agent_label} · ${ago(s.last_at)}`,
      color: 'var(--data-palette)', act: () => go({ view: 'session', key: s.session_key }),
    })),
  ]
  const pick = (i: number) => { items[i]?.act(); onClose() }

  return (
    <div className="overlay" onMouseDown={onClose}>
      <div className="palette" onMouseDown={(e) => e.stopPropagation()}>
        <input ref={input} value={q} placeholder={t('palette.placeholder')}
          onChange={(e) => { setQ(e.target.value); setIdx(0) }}
          onKeyDown={(e) => {
            if (e.key === 'Escape') onClose()
            else if (e.key === 'ArrowDown') { e.preventDefault(); setIdx((i) => Math.min(items.length - 1, i + 1)) }
            else if (e.key === 'ArrowUp') { e.preventDefault(); setIdx((i) => Math.max(0, i - 1)) }
            else if (e.key === 'Enter') pick(idx)
          }} />
        <div className="pal-list">
          {items.length === 0 && <p className="muted small pad">{t('palette.empty')}</p>}
          {items.map((it, i) => (
            <button key={it.key} className={`pal-item ${i === idx ? 'on' : ''}`} onMouseEnter={() => setIdx(i)} onClick={() => pick(i)}>
              {it.icon ? <Icon name={it.icon} size={14} className="pal-icon" /> : <span className="sdot" style={{ background: it.color }} />}
              <span className="pal-label">{it.label}</span>
              <span className="pal-sub">{it.sub}</span>
            </button>
          ))}
        </div>
        <div className="pal-foot"><kbd>↑↓</kbd> {t('palette.move')} <kbd>Enter</kbd> {t('palette.open')} <kbd>Esc</kbd> {t('palette.close')}</div>
      </div>
    </div>
  )
}
