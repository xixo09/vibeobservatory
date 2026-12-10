import { t } from '../i18n'
import type { SessionSummary } from '../types'

const LABELS = { t3: 'T3 Code', orca: 'Orca', herdr: 'Herdr' }

/** Pane ids can be `<uuid>:<uuid>`: the last segment, cut to 8 characters, is enough to tell panes apart. */
function shortPane(pane: string): string {
  return (pane.split(':').pop() || pane).slice(0, 8)
}

/** Group several sources of the same attribution, keeping their context and evidence in the tooltip. */
export function HarnessBadges({ session }: { session: SessionSummary }) {
  const links = session.orchestrators ?? []
  const names = [...new Set(links.map((l) => l.orchestrator))]
  return <>{names.map((name) => {
    const own = links.filter((l) => l.orchestrator === name)
    const observed = own.some((l) => l.evidence === 'observed')
    const details = own.map((l) => [t(l.evidence === 'observed' ? 'harness.observed' : 'harness.inferred'), l.label, l.worktree ?? l.workspace,
      l.pane ? t('harness.pane', { pane: shortPane(l.pane) }) : null].filter(Boolean).join(' · '))
    // A line that only names the evidence adds nothing when another line of that badge already gives more detail.
    const evidenceOnly = new Set([t('harness.observed'), t('harness.inferred')])
    const rich = details.filter((d) => !evidenceOnly.has(d))
    const lines = [...new Set(rich.length ? rich : details)]
    return <span key={name} className={`badge ${observed ? '' : 'inferred'}`} title={lines.join('\n')}>{LABELS[name]}</span>
  })}</>
}
