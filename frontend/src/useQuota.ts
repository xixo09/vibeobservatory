import { useEffect, useState } from 'react'
import { api } from './api'
import type { QuotaResponse } from './types'

const QUOTA_MS = 60_000

/** /api/quota, refreshed every minute and when the tab comes back. null until the first answer. */
export function useQuota(): QuotaResponse | null {
  const [data, setData] = useState<QuotaResponse | null>(null)
  useEffect(() => {
    let off = false
    const load = () => api.quota().then((d) => { if (!off) setData(d) }).catch(() => { /* keep the last reading */ })
    load()
    const timer = setInterval(load, QUOTA_MS)
    const onVisible = () => { if (document.visibilityState === 'visible') load() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { off = true; clearInterval(timer); document.removeEventListener('visibilitychange', onVisible) }
  }, [])
  return data
}
