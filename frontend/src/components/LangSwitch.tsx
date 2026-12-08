import { LANGS, setLang, t, useLang } from '../i18n'

/** Compact EN / ES toggle (top bar, Settings and the setup wizard). */
export function LangSwitch() {
  const lang = useLang()
  return (
    <div className="seg lang" role="group" aria-label={t('lang.label')}>
      {LANGS.map((l) => (
        <button key={l} type="button" className={lang === l ? 'on' : ''} aria-pressed={lang === l} title={t(`lang.${l}`)}
          onClick={() => setLang(l)}>{l.toUpperCase()}</button>
      ))}
    </div>
  )
}
