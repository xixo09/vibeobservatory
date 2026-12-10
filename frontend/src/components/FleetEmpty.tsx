import { t } from '../i18n'
import type { AgentsResponse } from '../types'

export function FleetEmpty({ data }: { data: AgentsResponse }) {
  const sources = data.empty_state?.sources ?? []
  return <div className="muted small pad" role="status">
    <p>{t('fleet.empty')}</p>
    <p>{t('fleet.emptySources')}</p>
    {sources.length > 0 && <p>{sources.map((s) => `${s.label}: ${!s.detected ? t('fleet.sourceMissing') : s.enabled ? t('fleet.sourceRead') : t('fleet.sourceDisabled')}`).join(' · ')}</p>}
  </div>
}
