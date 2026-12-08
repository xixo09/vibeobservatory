import { useEffect, useId, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { createPortal } from 'react-dom'
import { t } from '../i18n'
import { Icon } from '../icons'
import { getChimeSound, playSound, setChimeSound, SOUND_IDS } from '../sound'
import type { Chime, SoundId } from '../sound'
import type { useAlerts } from '../status'

/** Header button with the two ways to be told about an agent: system notification and sound, each on its own. */
export function AlertsButton({ alerts }: { alerts: ReturnType<typeof useAlerts> }) {
  const [open, setOpen] = useState(false)
  const [soundsOpen, setSoundsOpen] = useState(false)
  const chooseButton = useRef<HTMLButtonElement>(null)
  const id = useId()
  const wrap = useRef<HTMLDivElement>(null)
  const btn = useRef<HTMLButtonElement>(null)
  const on = alerts.notify || alerts.sound

  useEffect(() => {
    if (!open || soundsOpen) return
    const onDown = (e: MouseEvent) => { if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false) }
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.stopPropagation()
      setOpen(false)
      btn.current?.focus()
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [open, soundsOpen])

  const toggle = () => {
    const r = btn.current?.getBoundingClientRect()
    if (r) wrap.current?.style.setProperty('--pop-top', `${Math.round(r.bottom + 8)}px`)
    setOpen((o) => !o)
  }
  return (
    <div className="livewrap" ref={wrap}>
      <button ref={btn} type="button" className={`tb-btn ${on ? 'on' : ''}`} title={t('app.alertsTitle')} onClick={toggle}
        aria-expanded={open} aria-controls={open ? id : undefined} aria-haspopup="dialog">
        <Icon name={on ? 'bell' : 'bellOff'} size={14} /> {t('app.alerts')}
      </button>
      {open && (
        <div id={id} className="livepop alertpop" role="dialog" aria-label={t('app.alerts')}>
          <label className="switch big">
            <input type="checkbox" checked={alerts.notify} onChange={(e) => void alerts.setNotify(e.target.checked)} />
            <span className="track"><span /></span>
            <span><b>{t('alert.notify')}</b><small>{t('alert.notifyHelp')}</small></span>
          </label>
          {alerts.blocked && <p className="livepop-state warn" role="alert">{t('alert.blocked')}</p>}
          <label className="switch big">
            <input type="checkbox" checked={alerts.sound} onChange={(e) => alerts.setSound(e.target.checked)} />
            <span className="track"><span /></span>
            <span><b>{t('alert.sound')}</b><small>{t('alert.soundHelp')}</small></span>
          </label>
          <div className="alert-choose">
            <button ref={chooseButton} type="button" className="pill-btn" aria-haspopup="dialog" onClick={() => setSoundsOpen(true)}>{t('alert.chooseSounds')}</button>
          </div>
        </div>
      )}
      {soundsOpen && <SoundPicker onClose={() => setSoundsOpen(false)} returnFocus={chooseButton} />}
    </div>
  )
}

function SoundPicker({ onClose, returnFocus }: { onClose: () => void; returnFocus: RefObject<HTMLButtonElement | null> }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const groupId = useId()
  const [selected, setSelected] = useState(() => ({ done: getChimeSound('done'), needs: getChimeSound('needs') }))

  useEffect(() => {
    const node = dialog.current!
    const trigger = returnFocus.current
    node.showModal()
    node.querySelector<HTMLInputElement>('input:checked')?.focus()
    return () => { node.close(); trigger?.focus() }
  }, [returnFocus])

  const choose = (kind: Chime, sound: SoundId) => {
    setChimeSound(kind, sound)
    setSelected((value) => ({ ...value, [kind]: sound }))
    void playSound(sound)
  }

  return createPortal(
    <dialog ref={dialog} className="sound-dialog" aria-labelledby={titleId}
      onCancel={(event) => { event.preventDefault(); event.stopPropagation(); onClose() }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); onClose() }
        if (event.key !== 'Tab') return
        const targets = event.currentTarget.querySelectorAll<HTMLElement>('button, input:checked')
        const first = targets[0], last = targets[targets.length - 1]
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
      }}
      onClick={(event) => {
        if (event.target !== event.currentTarget) return
        const rect = event.currentTarget.getBoundingClientRect()
        if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) onClose()
      }}>
      <div className="sound-dialog-header">
        <h2 id={titleId}>{t('alert.chooseSounds')}</h2>
        <button type="button" className="pill-btn" onClick={onClose}>{t('alert.closeSounds')}</button>
      </div>
      <p className="muted small">{t('alert.chooseHelp')}</p>
      {(['done', 'needs'] as const).map((kind) => (
        <fieldset key={kind} className="sound-group">
          <legend>{t(`alert.${kind}`)}</legend>
          <div className="sound-options">
            {SOUND_IDS.map((sound) => (
              <label key={sound} className="sound-option">
                <input type="radio" name={`${groupId}-${kind}`} value={sound} checked={selected[kind] === sound}
                  onChange={() => choose(kind, sound)} />
                <span>{t(`sound.${sound}`)}</span>
              </label>
            ))}
          </div>
          <button type="button" className="pill-btn" onClick={() => void playSound(selected[kind])}>
            {t('alert.previewSound', { sound: t(`sound.${selected[kind]}`) })}
          </button>
        </fieldset>
      ))}
    </dialog>, document.body,
  )
}
