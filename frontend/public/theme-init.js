// Blocking head script: apply the saved palette before styles or React paint.
// Without a saved choice, the first visit takes Dark or Light from the system appearance.
(() => {
  const palettes = ['midnight', 'daylight', 'graphite', 'night', 'slate', 'sand']
  let palette = null
  try {
    const saved = JSON.parse(localStorage.getItem('vibeobservatory.theme') || 'null')
    if (saved && palettes.includes(saved.palette)) {
      palette = saved.palette
    } else if (saved && ['dark', 'light'].includes(saved.mode)) {
      palette = saved.mode === 'light' ? 'daylight' : 'midnight'
      localStorage.setItem('vibeobservatory.theme', JSON.stringify({ palette }))
    }
  } catch { /* Keep the chosen palette if migration cannot be saved, or fall back to the system appearance. */ }
  if (!palette) {
    try { palette = matchMedia('(prefers-color-scheme: light)').matches ? 'daylight' : 'midnight' } catch { palette = 'midnight' }
  }
  const root = document.documentElement
  root.dataset.palette = palette
  root.dataset.theme = ['sand', 'daylight'].includes(palette) ? 'light' : 'dark'
})()
