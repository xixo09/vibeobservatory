// Blocking head script: apply the saved preference before styles or React paint.
(() => {
  let mode = 'dark'
  let accent = 'indigo'
  try {
    const saved = JSON.parse(localStorage.getItem('vibeobservatory.theme') || 'null')
    if (saved && ['dark', 'light', 'system'].includes(saved.mode)) mode = saved.mode
    if (saved && ['indigo', 'teal', 'blue', 'green', 'amber', 'rose'].includes(saved.accent)) accent = saved.accent
  } catch { /* Invalid or blocked storage: preserve the original dark theme. */ }
  const root = document.documentElement
  root.dataset.themeMode = mode
  root.dataset.theme = mode === 'system' ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : mode
  root.dataset.accent = accent
})()
