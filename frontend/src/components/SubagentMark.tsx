import { useEffect, useState } from 'react'
import { api } from '../api'
import { t } from '../i18n'

const titles = new Map<string, string>()
const requests = new Map<string, Promise<string>>()
export function SubagentMark({ parent, parentKey }: { parent?: string | null; parentKey?: string | null }) {
  const [resolved, setResolved] = useState('')
  useEffect(() => {
    if (parent || !parentKey) return
    let active = true
    if (!requests.has(parentKey)) requests.set(parentKey, api.session(parentKey).then((r) => {
      const title = r.session.display_title || r.session.project
      titles.set(parentKey, title)
      return title
    }).catch(() => parentKey))
    void requests.get(parentKey)!.then((title) => { if (active) setResolved(title) })
    return () => { active = false }
  }, [parent, parentKey])
  const label = t('projects.submark', { parent: parent || (parentKey && titles.get(parentKey)) || resolved || parentKey || '—' })
  return <span className="subagent-mark" role="img" title={label} aria-label={label}>↳</span>
}
