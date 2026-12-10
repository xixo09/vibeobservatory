// Blocking head script: apply the saved preference before styles or React paint.
(() => {
  let palette = 'midnight'
  try {
    const saved = JSON.parse(localStorage.getItem('vibeobservatory.theme') || 'null')
    if (saved && ['system', 'midnight', 'graphite', 'night', 'slate', 'sand', 'daylight'].includes(saved.palette)) {
      palette = saved.palette
    } else if (saved?.mode === 'system') {
      palette = 'system'
    } else if (saved?.mode === 'light') {
      palette = 'daylight'
    }
    if (saved && ['dark', 'light', 'system'].includes(saved.mode)) {
      localStorage.setItem('vibeobservatory.theme', JSON.stringify({ palette }))
    }
  } catch { /* Keep the chosen palette if migration cannot be saved, or the original dark default. */ }
  const root = document.documentElement
  root.dataset.themePreference = palette
  root.dataset.palette = palette === 'system' ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'midnight' : 'daylight') : palette
  root.dataset.theme = ['sand', 'daylight'].includes(root.dataset.palette) ? 'light' : 'dark'
})()
