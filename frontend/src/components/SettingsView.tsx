import { useEffect, useMemo, useState } from 'react'
import type { CSSProperties } from 'react'
import { api, apiUrl } from '../api'
import { providerColor } from '../categories'
import { rateParts } from '../currency'
import { fmtDecimal, t, tn, useLang } from '../i18n'
import { Icon } from '../icons'
import { BrandMark } from './Brand'
import { go } from '../route'
import type { OrchestratorSettings, SettingsAgent, SettingsFx, SettingsScope, SettingsUpdate, SettingsView as View } from '../types'
import { Panel } from './FleetView'
import { LangSwitch } from './LangSwitch'
import { ThemeSwitch } from './ThemeSwitch'

const SOURCE_LABEL: Record<Exclude<SettingsAgent['source'], 'env' | 'detected'>, string> = { t3: 'T3 Code', orca: 'Orca', standalone: 'CLI', config: 'config.json' }
const DRIVER_LABEL: Record<SettingsAgent['driver'], string> = { claude: 'Claude', codex: 'Codex', gemini: 'Gemini' }

interface Draft {
  quota_commands_consent: 'accepted' | 'declined' | null
  quota_commands: boolean
  quota_command_agy: boolean
  quota_command_claude: boolean
  quota_command_interval_minutes: number
  agents: SettingsAgent[]
  orchestrators: OrchestratorSettings
  vault_roots: string[]
  secrets_visible: boolean
  scopes: SettingsScope[]
  /** Manual USD-per-EUR rate as typed ('' = the built-in one) and the opt-in daily ECB update. */
  fx_rate: string
  fx_auto: boolean
}

/** A typed rate ('1,08' or '1.08') in the range the server accepts, or null. */
function parseRate(text: string): number | null {
  const v = Number(text.trim().replace(',', '.'))
  return text.trim() && Number.isFinite(v) && v >= 0.5 && v <= 3 ? v : null
}

const rateInput = (n: number | null | undefined): string => (n == null ? '' : String(n).replace('.', t('fx.decimal')))

const draftOf = (v: View): Draft => ({
  quota_commands_consent: v.quota_commands_consent,
  quota_commands: v.quota_commands, quota_command_agy: v.quota_command_agy,
  quota_command_claude: v.quota_command_claude,
  quota_command_interval_minutes: v.quota_command_interval_minutes,
  agents: v.agents.map((a) => ({ ...a })), vault_roots: [...v.vault_roots], secrets_visible: v.secrets_visible,
  scopes: (v.scopes ?? []).map((s) => ({ ...s })),
  orchestrators: { ...v.orchestrators, enabled: [...v.orchestrators.enabled] },
  fx_rate: rateInput(v.fx?.manual), fx_auto: !!v.fx?.auto_update,
})

/** Same rules as the server (absolute path: drive, UNC or POSIX; kind slug). */
const ABS_PATH = /^(?:[A-Za-z]:[\\/]|\\\\|\/)/
const KIND_RX = /^[a-z][a-z0-9_-]{0,31}$/
const KIND_PRESETS = ['client', 'private']
const agentKey = (a: SettingsAgent): string => `${a.id}\0${a.home}`

/** Only what changed, so untouched agents are never pinned into config.json. */
function diff(v: View, d: Draft): SettingsUpdate {
  const out: SettingsUpdate = {}
  if (v.quota_commands_consent !== d.quota_commands_consent && d.quota_commands_consent) out.quota_commands_consent = d.quota_commands_consent
  const accepting = out.quota_commands_consent === 'accepted'
  if (accepting || v.quota_commands !== d.quota_commands) out.quota_commands = d.quota_commands
  if (accepting || v.quota_command_agy !== d.quota_command_agy) out.quota_command_agy = d.quota_command_agy
  if (accepting || v.quota_command_claude !== d.quota_command_claude) out.quota_command_claude = d.quota_command_claude
  if (v.quota_command_interval_minutes !== d.quota_command_interval_minutes) out.quota_command_interval_minutes = d.quota_command_interval_minutes
  if (v.orchestrators.mode !== d.orchestrators.mode || JSON.stringify(v.orchestrators.enabled) !== JSON.stringify(d.orchestrators.enabled)) {
    out.orchestrators = { mode: d.orchestrators.mode, enabled: d.orchestrators.enabled }
  }
  const changed = d.agents.filter((a) => {
    const o = v.agents.find((x) => agentKey(x) === agentKey(a))
    return !o || o.label !== a.label || o.enabled !== a.enabled
  })
  if (changed.length) out.agents = changed.map(({ id, driver, home, label, enabled }) => ({ id, driver, home, label, enabled }))
  if (JSON.stringify(v.vault_roots) !== JSON.stringify(d.vault_roots)) out.vault_roots = d.vault_roots
  if (v.secrets_visible !== d.secrets_visible) out.secrets_visible = d.secrets_visible
  if (JSON.stringify(v.scopes ?? []) !== JSON.stringify(d.scopes)) out.scopes = d.scopes
  if (v.fx) {
    const fx: NonNullable<SettingsUpdate['fx']> = {}
    if (d.fx_auto !== v.fx.auto_update) fx.auto_update = d.fx_auto
    const rate = parseRate(d.fx_rate)
    if (!d.fx_rate.trim()) {
      if (v.fx.manual != null) fx.reset_rate = true
    } else if (rate != null && rate !== v.fx.manual) {
      fx.usd_per_eur = rate
    }
    if (Object.keys(fx).length) out.fx = fx
  }
  return out
}

function useSettings() {
  const [view, setView] = useState<View | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [error, setError] = useState<{ text: string; save: boolean } | null>(null)
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    api.settings().then((v) => { setView(v); setDraft(draftOf(v)) }).catch((e: Error) => setError({ text: e.message, save: false }))
  }, [])
  const changes = useMemo(() => (view && draft ? diff(view, draft) : {}), [view, draft])
  const save = async (body: SettingsUpdate = changes) => {
    setSaving(true)
    setError(null)
    try {
      const v = await api.saveSettings(body)
      setView(v)
      setDraft(draftOf(v))
      return true
    } catch (e) {
      setError({ text: (e as Error).message, save: true })
      return false
    } finally {
      setSaving(false)
    }
  }
  const errorText = error && (error.save ? t('set.notSaved', { error: error.text }) : error.text)
  return { view, draft, setDraft, error: errorText, saving, changes, dirty: Object.keys(changes).length > 0, save }
}

function OrchestratorsEditor({ draft, setDraft }: { draft: Draft; setDraft: (d: Draft) => void }) {
  const o = draft.orchestrators
  const manual = o.mode === 'manual'
  return <>
    <p className="muted small">{t('harness.help')}</p>
    <select value={o.mode} aria-label={t('harness.mode')} onChange={(e) => {
      const mode = e.target.value as OrchestratorSettings['mode']
      // Entering manual mode starts from what auto mode was reading, not from the saved list (all three by default).
      const enabled = mode === 'manual' && o.mode !== 'manual' ? o.available.filter((h) => h.detected).map((h) => h.id) : o.enabled
      setDraft({ ...draft, orchestrators: { ...o, mode, enabled } })
    }}>
      <option value="auto">{t('harness.auto')}</option>
      <option value="manual">{t('harness.manual')}</option>
    </select>
    <div className="setlist">
      {o.available.map((h) => <div key={h.id} className="setrow">
        <label className="switch" title={t('harness.read', { name: h.label })}>
          <input type="checkbox" aria-label={t('harness.read', { name: h.label })} disabled={!manual}
            checked={manual ? o.enabled.includes(h.id) : h.detected}
            onChange={(e) => setDraft({ ...draft, orchestrators: { ...o, enabled: e.target.checked ? [...o.enabled, h.id] : o.enabled.filter((id) => id !== h.id) } })} />
          <span className="track"><span /></span>
        </label>
        <span className="setmain"><b>{h.label}</b><span className="sethome mono" title={h.path}>{h.path}</span></span>
        <span className="badge">{h.detected ? t('harness.detected') : t('harness.missing')}</span>
      </div>)}
    </div>
  </>
}

function QuotaCommandsEditor({ draft, setDraft, wizard = false }: { draft: Draft; setDraft: (d: Draft) => void; wizard?: boolean }) {
  const accepted = draft.quota_commands_consent === 'accepted'
  const choose = (consent: 'accepted' | 'declined') => setDraft({ ...draft, quota_commands_consent: consent,
    quota_commands: consent === 'accepted', quota_command_agy: consent === 'accepted', quota_command_claude: consent === 'accepted' })
  const commandLabel = (key: 'quota_commands' | 'quota_command_agy' | 'quota_command_claude') =>
    t(key === 'quota_commands' ? 'quota.commands' : key === 'quota_command_claude' ? 'quota.claudeCommand' : 'quota.agyCommand')
  return <>
    <p className="muted small">{t('quota.consentHelp')}</p>
    <p>{t(accepted ? 'quota.consentAccepted' : draft.quota_commands_consent === 'declined' ? 'quota.consentDeclined' : 'quota.consentUnknown')}</p>
    <div className="consent-actions">
      <button className="pill-btn primary" onClick={() => choose('accepted')} disabled={accepted}>{t('quota.acceptConsent')}</button>
      <button className="pill-btn" onClick={() => choose('declined')} disabled={draft.quota_commands_consent === 'declined'}>{t(accepted ? 'quota.revokeConsent' : 'quota.declineConsent')}</button>
    </div>
    {!wizard && <p className="muted small">{t('quota.commandsHelp')}</p>}
    <div className="setlist">
      {(['quota_commands', 'quota_command_claude', 'quota_command_agy'] as const).map((key) => {
        const disabled = key === 'quota_commands' ? !accepted : !accepted || !draft.quota_commands
        return <div key={key} className={`setrow${disabled ? ' off' : ''}`}>
          <label className="switch">
            <input type="checkbox" disabled={disabled} checked={accepted && draft[key]} aria-label={commandLabel(key)}
              onChange={(e) => setDraft({ ...draft, [key]: e.target.checked })} />
            <span className="track"><span /></span>
          </label>
          <span className="setmain"><b>{commandLabel(key)}</b></span>
        </div>
      })}
      <label className={`setrow setpick${!accepted || !draft.quota_commands ? ' off' : ''}`}><span className="setmain">{t('quota.commandInterval')}</span>
        <select disabled={!accepted || !draft.quota_commands} value={draft.quota_command_interval_minutes}
          onChange={(e) => setDraft({ ...draft, quota_command_interval_minutes: Number(e.target.value) })}>
          {[...new Set([5, 10, 15, 30, 60, draft.quota_command_interval_minutes])].sort((a, b) => a - b)
            .map((n) => <option key={n} value={n}>{n} min</option>)}
        </select>
      </label>
    </div>
  </>
}

function AgentsEditor({ draft, setDraft }: { draft: Draft; setDraft: (d: Draft) => void }) {
  const update = (key: string, patch: Partial<SettingsAgent>) =>
    setDraft({ ...draft, agents: draft.agents.map((a) => (agentKey(a) === key ? { ...a, ...patch } : a)) })
  if (!draft.agents.length) return <p className="muted small pad">{t('set.noAgents')}</p>
  return (
    <div className="setlist">
      {draft.agents.map((a) => (
        <div key={agentKey(a)} className={`setrow ${a.enabled ? '' : 'off'}`} style={{ '--c': a.color ?? providerColor(a.id) } as CSSProperties}>
          <label className="switch" title={a.enabled ? t('set.readAgent') : t('set.ignoreAgent')}>
            <input type="checkbox" checked={a.enabled} disabled={!!a.skipped} onChange={(e) => update(agentKey(a), { enabled: e.target.checked })} />
            <span className="track"><span /></span>
          </label>
          <span className="setmain">
            <input className="setlabel" value={a.label} disabled={!!a.skipped} maxLength={60} aria-label={t('set.nameOf', { id: a.id })}
              onChange={(e) => update(agentKey(a), { label: e.target.value })} />
            <span className="sethome mono" title={a.home}>{a.home || '—'}</span>
            {a.skipped && <span className="muted small">{t('set.copySkipped', { id: a.skipped.replace(/^copy of /, '') })}</span>}
          </span>
          <span className="setbadges">
            <span className="ptag" style={{ '--c': a.color ?? providerColor(a.id) } as CSSProperties}>{DRIVER_LABEL[a.driver]}</span>
            <span className="badge">{a.source === 'env' ? t('set.envVar') : a.source === 'detected' ? t('harness.detected') : SOURCE_LABEL[a.source]}</span>
            {!a.exists && <span className="badge warn" title={t('set.noFolderTitle')}>{t('set.noFolder')}</span>}
            {a.t3_enabled === false && <span className="badge" title={t('set.offInT3Title')}>{t('set.offInT3')}</span>}
          </span>
        </div>
      ))}
    </div>
  )
}

function VaultEditor({ draft, setDraft, hints }: { draft: Draft; setDraft: (d: Draft) => void; hints: string[] }) {
  const [input, setInput] = useState('')
  const add = (p: string) => {
    const v = p.trim()
    if (!ABS_PATH.test(v) || draft.vault_roots.includes(v)) return
    setDraft({ ...draft, vault_roots: [...draft.vault_roots, v] })
    setInput('')
  }
  const free = hints.filter((h) => !draft.vault_roots.includes(h))
  return (
    <div className="vault">
      {draft.vault_roots.length === 0 && <p className="muted small">{t('set.noVault')}</p>}
      <ul className="vlist">
        {draft.vault_roots.map((p) => (
          <li key={p}>
            <Icon name="vault" size={14} />
            <span className="mono" title={p}>{p}</span>
            <button className="icon-btn" onClick={() => setDraft({ ...draft, vault_roots: draft.vault_roots.filter((x) => x !== p) })} aria-label={t('set.remove', { path: p })}><Icon name="x" size={13} /></button>
          </li>
        ))}
      </ul>
      {free.length > 0 && (
        <div className="vhints">
          <span className="muted small">{t('set.obsidianHints')}</span>
          {free.map((h) => <button key={h} className="pill-btn" onClick={() => add(h)} title={h}><Icon name="plus" size={12} /> {h}</button>)}
        </div>
      )}
      <form className="vadd" onSubmit={(e) => { e.preventDefault(); add(input) }}>
        <input value={input} onChange={(e) => setInput(e.target.value)} placeholder={t('set.vaultPlaceholder')} aria-label={t('set.vaultFolder')} />
        <button className="pill-btn" type="submit" disabled={!ABS_PATH.test(input.trim())}><Icon name="plus" size={12} /> {t('set.addFolder')}</button>
      </form>
    </div>
  )
}

const kindLabel = (kind: string) => (kind === 'client' ? t('scope.client') : kind === 'private' ? t('scope.private') : kind)

function ScopesEditor({ draft, setDraft }: { draft: Draft; setDraft: (d: Draft) => void }) {
  const [root, setRoot] = useState('')
  const [kind, setKind] = useState('client')
  const update = (i: number, patch: Partial<SettingsScope>) =>
    setDraft({ ...draft, scopes: draft.scopes.map((s, j) => (j === i ? { ...s, ...patch } : s)) })
  const r = root.trim()
  const k = kind.trim().toLowerCase()
  const dup = draft.scopes.some((s) => s.root.toLowerCase().replace(/[\\/]+$/, '') === r.toLowerCase().replace(/[\\/]+$/, ''))
  const problem = !r ? '' : !ABS_PATH.test(r) ? t('scope.needAbs') : dup ? t('scope.duplicate') : !KIND_RX.test(k) ? t('scope.badKind') : ''
  const add = () => {
    if (!r || problem) return
    setDraft({ ...draft, scopes: [...draft.scopes, { root: r, kind: k, label_mode: 'clear', name: '' }] })
    setRoot('')
  }
  return (
    <div className="scopes">
      {draft.scopes.length === 0 && <p className="muted small">{t('scope.none')}</p>}
      {draft.scopes.length > 0 && (
        <div className="scope-list" role="table" aria-label={t('scope.title')}>
          <div className="scope-row head" role="row">
            <span role="columnheader">{t('scope.root')}</span>
            <span role="columnheader">{t('scope.kind')}</span>
            <span role="columnheader">{t('scope.name')}</span>
            <span role="columnheader">{t('scope.labels')}</span>
            <span />
          </div>
          {draft.scopes.map((s, i) => (
            <div className="scope-row" role="row" key={s.root}>
              <span className="mono scope-root" title={s.root}><Icon name="folder" size={13} /> {s.root}</span>
              <input value={s.kind} list="scope-kinds" maxLength={32} aria-label={t('scope.kindOf', { path: s.root })}
                className={KIND_RX.test(s.kind) ? '' : 'invalid'}
                onChange={(e) => update(i, { kind: e.target.value.toLowerCase() })} />
              <input value={s.name} maxLength={60} placeholder={t('scope.namePlaceholder')} aria-label={t('scope.nameOf', { path: s.root })}
                onChange={(e) => update(i, { name: e.target.value })} />
              <select value={s.label_mode} aria-label={t('scope.labelsOf', { path: s.root })}
                onChange={(e) => update(i, { label_mode: e.target.value as SettingsScope['label_mode'] })}>
                <option value="clear">{t('scope.clear')}</option>
                <option value="label">{t('scope.label')}</option>
              </select>
              <button className="icon-btn" onClick={() => setDraft({ ...draft, scopes: draft.scopes.filter((_, j) => j !== i) })}
                aria-label={t('set.remove', { path: s.root })}><Icon name="x" size={13} /></button>
            </div>
          ))}
        </div>
      )}
      <datalist id="scope-kinds">{KIND_PRESETS.map((p) => <option key={p} value={p}>{kindLabel(p)}</option>)}</datalist>
      <form className="vadd" onSubmit={(e) => { e.preventDefault(); add() }}>
        <input value={root} onChange={(e) => setRoot(e.target.value)} placeholder={t('scope.rootPlaceholder')} aria-label={t('scope.root')} />
        <select value={KIND_PRESETS.includes(kind) ? kind : '_custom'} aria-label={t('scope.kind')}
          onChange={(e) => setKind(e.target.value === '_custom' ? '' : e.target.value)}>
          {KIND_PRESETS.map((p) => <option key={p} value={p}>{kindLabel(p)}</option>)}
          <option value="_custom">{t('scope.custom')}</option>
        </select>
        {!KIND_PRESETS.includes(kind) && (
          <input className="scope-kind" value={kind} maxLength={32} placeholder={t('scope.customPlaceholder')} aria-label={t('scope.kind')}
            onChange={(e) => setKind(e.target.value.toLowerCase())} />
        )}
        <button className="pill-btn" type="submit" disabled={!r || !!problem}><Icon name="plus" size={12} /> {t('scope.add')}</button>
      </form>
      {problem && <p className="small warn-text">{problem}</p>}
      <p className="muted small">{t('scope.help')}</p>
    </div>
  )
}

function SecretsToggle({ draft, setDraft }: { draft: Draft; setDraft: (d: Draft) => void }) {
  return (
    <div className="secrets">
      <label className="switch big">
        <input type="checkbox" checked={draft.secrets_visible} onChange={(e) => setDraft({ ...draft, secrets_visible: e.target.checked })} />
        <span className="track"><span /></span>
        <span>
          <b>{t('set.secretsTitle')}</b>
          {/* Text between backticks is code. */}
          <small>{t('set.secretsHelp').split('`').map((s, i) => (i % 2 ? <code key={i}>{s}</code> : s))}</small>
        </span>
      </label>
      <p className="muted small"><Icon name="key" size={12} /> {t('set.secretsNote')}</p>
    </div>
  )
}

function FxEditor({ draft, setDraft, fx }: { draft: Draft; setDraft: (d: Draft) => void; fx: SettingsFx }) {
  useLang()
  const bad = !!draft.fx_rate.trim() && parseRate(draft.fx_rate) == null
  const builtin = { rate: fmtDecimal(fx.builtin.usd_per_eur, 4), date: rateParts({ ...fx, ...fx.builtin, source: 'builtin' }).date }
  return (
    <div className="fx-block">
      <p className="small">{t('fx.inUse', rateParts(fx))}</p>
      <div className="fx-rate">
        <label htmlFor="fx-rate" className="small">{t('fx.rateLabel')}</label>
        <input id="fx-rate" inputMode="decimal" autoComplete="off" value={draft.fx_rate} maxLength={12}
          placeholder={builtin.rate} className={bad ? 'invalid' : ''} aria-invalid={bad}
          aria-describedby="fx-help" onChange={(e) => setDraft({ ...draft, fx_rate: e.target.value })} />
        {draft.fx_rate.trim() !== '' && (
          <button className="pill-btn" onClick={() => setDraft({ ...draft, fx_rate: '' })}>{t('fx.reset')}</button>
        )}
      </div>
      {bad && <p className="small warn-text" role="alert">{t('fx.invalid')}</p>}
      <p id="fx-help" className="muted small">{t('fx.help', builtin)}</p>
      <label className="switch big">
        <input type="checkbox" checked={draft.fx_auto} onChange={(e) => setDraft({ ...draft, fx_auto: e.target.checked })} />
        <span className="track"><span /></span>
        <span>
          <b>{t('fx.autoTitle')}</b>
          <small>{t('fx.autoHelp')}</small>
        </span>
      </label>
      {draft.fx_auto && <p className="muted small">{t('fx.autoWins')}</p>}
      {fx.auto_update && fx.last_error && <p className="small warn-text">{t('fx.lastError', { error: fx.last_error })}</p>}
    </div>
  )
}

export function SettingsPage() {
  const st = useSettings()
  const [saved, setSaved] = useState(false)
  if (st.error && !st.view) return <div className="page"><p className="muted pad">{st.error}</p></div>
  if (!st.view || !st.draft) return <div className="page"><p className="muted pad">{t('common.loading')}</p></div>
  const draft = st.draft
  const set = (d: Draft) => { st.setDraft(d); setSaved(false) }
  return (
    <div className="page settings">
      <header className="page-head">
        <h1>{t('nav.settings')}</h1>
        <div className="set-actions">
          <a className="link" href="#/setup">{t('set.repeatWizard')}</a>
          <button className="pill-btn primary" disabled={!st.dirty || st.saving || draft.scopes.some((s) => !KIND_RX.test(s.kind)) || (!!draft.fx_rate.trim() && parseRate(draft.fx_rate) == null)}
            onClick={async () => { if (await st.save()) setSaved(true) }}>
            <Icon name="check" size={13} /> {st.saving ? t('set.saving') : t('set.save')}
          </button>
        </div>
      </header>
      {saved && <p className="notice ok">{t('set.saved')}</p>}
      {st.error && <p className="notice err">{st.error}</p>}
      {!st.view.config_file && <p className="notice">{t('set.noConfig')}</p>}
      <Panel title={t('harness.title')}><OrchestratorsEditor draft={draft} setDraft={set} /></Panel>
      <Panel title={t('quota.commands')}><QuotaCommandsEditor draft={draft} setDraft={set} /></Panel>
      <Panel title={t('set.agents')} right={<span className="muted small">{t('set.activeCount', { n: draft.agents.filter((a) => a.enabled).length, total: draft.agents.length })}</span>}>
        <p className="muted small">{t('set.agentsHelp')}</p>
        <AgentsEditor draft={draft} setDraft={set} />
      </Panel>
      <div className="grid-2">
        <Panel title={t('set.vault')}><VaultEditor draft={draft} setDraft={set} hints={st.view.vault_hints} /></Panel>
        <Panel title={t('set.secretsAudit')}><SecretsToggle draft={draft} setDraft={set} /></Panel>
      </div>
      <Panel title={t('scope.title')} right={<span className="muted small">{tn('scope.count', draft.scopes.length)}</span>}>
        <ScopesEditor draft={draft} setDraft={set} />
      </Panel>
      {st.view.fx && <Panel title={t('fx.title')}><FxEditor draft={draft} setDraft={set} fx={st.view.fx} /></Panel>}
      <div className="grid-2">
        <Panel title={t('lang.label')} right={<LangSwitch />}><p className="muted small">{t('lang.help')}</p></Panel>
        <Panel title={t('theme.label')} right={<ThemeSwitch />}><p className="muted small">{t('theme.help')}</p></Panel>
      </div>
      {st.view.auth && (
        <Panel title={t('auth.title')} right={<a className="link" href={apiUrl('auth?logout=1')}>{t('auth.signOut')}</a>}>
          <p className="muted small">{t('auth.help')}</p>
        </Panel>
      )}
    </div>
  )
}

/** First run: detected agents, watched sources, explicit quota command consent. */
export function SetupWizard({ onDone, firstRun }: { onDone: () => void; firstRun: boolean }) {
  const st = useSettings()
  const [step, setStep] = useState<1 | 2 | 3>(1)
  const finish = async (body?: SettingsUpdate) => { if (await st.save(body ?? st.changes)) { onDone(); go({ view: 'fleet' }) } }
  return (
    <div className="setup-backdrop" role="dialog" aria-modal="true" aria-labelledby="setup-title">
      <div className="setup">
        <header>
          <BrandMark />
          <div>
            <h1 id="setup-title">{t('setup.title')}</h1>
            <p className="muted small">{t('setup.step', { n: step })} · {step === 1 ? t('setup.agents') : step === 2 ? t('setup.sources') : t('quota.commands')}</p>
          </div>
          <span className="spacer" />
          <LangSwitch />
          <ol className="steps" aria-hidden>{[1, 2, 3].map((n) => <li key={n} className={step === n ? 'on' : step > n ? 'done' : ''}>{n}</li>)}</ol>
        </header>
        {!st.draft && <p className="muted pad">{st.error ?? t('setup.detecting')}</p>}
        {st.draft && step === 1 && <>
          {st.draft.agents.length > 0 && <p className="muted small">{t('setup.agentsHelp')}</p>}
          <AgentsEditor draft={st.draft} setDraft={st.setDraft} />
        </>}
        {st.draft && step === 2 && <>
          <h2 className="setup-h">{t('set.vault')} <small className="muted">{t('setup.optional')}</small></h2>
          <VaultEditor draft={st.draft} setDraft={st.setDraft} hints={st.view?.vault_hints ?? []} />
          <h2 className="setup-h">{t('setup.passwords')}</h2>
          <SecretsToggle draft={st.draft} setDraft={st.setDraft} />
        </>}
        {st.draft && step === 3 && <QuotaCommandsEditor draft={st.draft} setDraft={st.setDraft} wizard />}
        {st.draft && step === 3 && !st.draft.quota_commands_consent && <p className="muted small" role="status">{t('setup.chooseConsent')}</p>}
        {st.error && st.draft && <p className="notice err">{st.error}</p>}
        <footer>
          {firstRun
            ? (step < 3 && <button className="link" disabled={st.saving} onClick={() => setStep(3)} title={t('setup.skipTitle')}>{t('setup.skip')}</button>)
            : <button className="link" onClick={() => { onDone(); go({ view: 'settings' }) }}>{t('setup.cancel')}</button>}
          <span className="spacer" />
          {step > 1 && <button className="pill-btn" onClick={() => setStep(step === 3 ? 2 : 1)}><Icon name="arrowLeft" size={13} /> {t('setup.back')}</button>}
          {step < 3
            ? <button className="pill-btn primary" disabled={!st.draft} onClick={() => setStep(step === 1 ? 2 : 3)}>{t('setup.next')} <Icon name="chevronRight" size={13} /></button>
            : <button className="pill-btn primary" disabled={st.saving || !st.draft?.quota_commands_consent} onClick={() => void finish()}><Icon name="check" size={13} /> {st.saving ? t('set.saving') : t('setup.finish')}</button>}
        </footer>
      </div>
    </div>
  )
}
