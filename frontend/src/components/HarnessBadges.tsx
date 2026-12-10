import { t } from '../i18n'
import type { SessionSummary } from '../types'

const LABELS = { t3: 'T3 Code', orca: 'Orca', herdr: 'Herdr' }

/** Group several sources of the same attribution, keeping their context and evidence in the tooltip. */
export function HarnessBadges({ session }: { session: SessionSummary }) {
  const links = session.orchestrators ?? []
  const names = [...new Set(links.map((l) => l.orchestrator))]
  return <>{names.map((name) => {
    const own = links.filter((l) => l.orchestrator === name)
    const observed = own.some((l) => l.evidence === 'observed')
    const details = own.map((l) => [t(l.evidence === 'observed' ? 'harness.observed' : 'harness.inferred'), l.label, l.worktree ?? l.workspace,
      l.pane ? t('harness.pane', { pane: l.pane }) : null].filter(Boolean).join(' · '))
    return <span key={name} className={`badge ${observed ? '' : 'inferred'}`} title={[...new Set(details)].join('\n')}>{LABELS[name]}</span>
  })}</>
}
