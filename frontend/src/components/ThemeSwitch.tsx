import { useLayoutEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { t } from '../i18n'
import { Icon } from '../icons'
import { ACCENTS, MODES, setTheme, useTheme } from '../theme'

/** Native radio groups provide arrow-key navigation and announce the selected values. */
export function ThemeSwitch() {
  const theme = useTheme()
  const [open, setOpen] = useState(false)
  const id = useId()
  const container = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    if (!open) return
    const position = () => {
      const bounds = trigger.current?.getBoundingClientRect()
      if (bounds && menu.current) {
        const { width, height } = menu.current.getBoundingClientRect()
        menu.current.style.setProperty('--theme-menu-top', `${Math.max(12, Math.min(bounds.bottom + 8, window.innerHeight - height - 12))}px`)
        menu.current.style.setProperty('--theme-menu-left', `${Math.max(12, Math.min(bounds.right - width, window.innerWidth - width - 12))}px`)
      }
    }
    position()
    menu.current?.querySelector<HTMLInputElement>('input:checked')?.focus()
    const outside = (event: PointerEvent) => {
      if (!container.current?.contains(event.target as Node) && !menu.current?.contains(event.target as Node)) setOpen(false)
    }
    const close = () => setOpen(false)
    document.addEventListener('pointerdown', outside)
    window.addEventListener('resize', position)
    window.addEventListener('scroll', position, true)
    window.addEventListener('hashchange', close)
    return () => {
      document.removeEventListener('pointerdown', outside)
      window.removeEventListener('resize', position)
      window.removeEventListener('scroll', position, true)
      window.removeEventListener('hashchange', close)
    }
  }, [open])

  return (
    <div className="theme-switch" ref={container}
      onBlur={(event) => {
        // Only a known focus target outside closes it. A null target (focus moved by the browser, an extension or
        // another window) left the menu closing as it opened in some Edge setups; outside clicks still close it.
        const next = event.relatedTarget
        if (next && !container.current?.contains(next) && !menu.current?.contains(next)) setOpen(false)
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && open) {
          event.preventDefault()
          event.stopPropagation()
          setOpen(false)
          trigger.current?.focus()
        }
      }}>
      <button ref={trigger} type="button" className={`tb-btn theme-trigger ${open ? 'on' : ''}`}
        title={t('theme.label')} aria-label={t('theme.label')} aria-haspopup="dialog"
        aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}>
        <Icon name="palette" size={16} />
      </button>
      {open && createPortal(<div className="theme-menu" ref={menu} id={id} role="dialog" aria-label={t('theme.label')}>
        <fieldset>
          <legend>{t('theme.mode')}</legend>
          <div className="theme-modes">
            {MODES.map((mode) => <label key={mode}>
              <input type="radio" name={`${id}-mode`} value={mode} checked={theme.mode === mode}
                onChange={() => setTheme({ ...theme, mode })} />
              <span>{t(`theme.${mode}`)}</span>
            </label>)}
          </div>
        </fieldset>
        <fieldset>
          <legend>{t('theme.accent')}</legend>
          <div className="theme-accents">
            {ACCENTS.map((accent) => <label key={accent} data-swatch={accent}>
              <input type="radio" name={`${id}-accent`} value={accent} checked={theme.accent === accent}
                onChange={() => setTheme({ ...theme, accent })} />
              <span><i aria-hidden="true">{theme.accent === accent ? <Icon name="check" size={13} /> : null}</i>{t(`theme.${accent}`)}</span>
            </label>)}
          </div>
        </fieldset>
      </div>, document.body)}
    </div>
  )
}
