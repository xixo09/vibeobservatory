import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const bootstrap = readFileSync(new URL('../public/theme-init.js', import.meta.url), 'utf8')
const palettes = ['midnight', 'graphite', 'night', 'slate', 'sand', 'daylight']
const options = ['system', ...palettes]

function initialize(saved, prefersDark = false, blocked = false) {
  const dataset = {}
  let persisted = saved
  vm.runInNewContext(bootstrap, {
    document: { documentElement: { dataset } },
    localStorage: {
      getItem() { if (blocked === true) throw new Error('Storage blocked'); return saved },
      setItem(_key, value) { if (blocked) throw new Error('Storage read-only'); persisted = value },
    },
    matchMedia: () => ({ matches: prefersDark }),
  })
  return { dataset, persisted }
}

function expected(palette, dark = false) {
  const resolved = palette === 'system' ? (dark ? 'midnight' : 'daylight') : palette
  return { themePreference: palette, palette: resolved, theme: ['sand', 'daylight'].includes(resolved) ? 'light' : 'dark' }
}

test('new, invalid and blocked storage preserve the existing dark default before first paint', () => {
  for (const saved of [null, '', 'broken', 'null', '[]', '42', '{"palette":"invalid"}']) {
    assert.deepEqual(initialize(saved).dataset, expected('midnight'))
  }
  assert.deepEqual(initialize(null, false, true).dataset, expected('midnight'))
})

test('the blocking bootstrap restores all six palettes and resolves System before first paint', () => {
  for (const palette of options) {
    for (const dark of [false, true]) {
      assert.deepEqual(initialize(JSON.stringify({ palette }), dark).dataset, expected(palette, dark))
    }
  }
})

test('all legacy modes and accents migrate to the default palettes or System', () => {
  for (const mode of ['light', 'dark', 'system']) {
    const palette = mode === 'system' ? 'system' : mode === 'light' ? 'daylight' : 'midnight'
    for (const accent of ['indigo', 'teal', 'blue', 'green', 'amber', 'rose', 'invalid']) {
      for (const dark of [false, true]) {
        const result = initialize(JSON.stringify({ mode, accent }), dark)
        assert.deepEqual(result.dataset, expected(palette, dark))
        assert.deepEqual(JSON.parse(result.persisted), { palette })
      }
    }
  }
  assert.deepEqual(initialize('{"mode":"light"}', false, 'write').dataset, expected('daylight'))
})

test('runtime persists palettes, follows System live, synchronizes legacy storage and tolerates blocked writes', async () => {
  const events = new Map()
  const media = { matches: false, addEventListener(_type, listener) { this.change = listener } }
  const saved = new Map()
  const { dataset } = initialize('{"palette":"system"}')
  const meta = { content: '' }
  globalThis.document = { documentElement: { dataset }, querySelector: () => meta }
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => dataset.theme === 'dark' ? '#0a0c16' : '#f4f6fc' })
  globalThis.matchMedia = () => media
  globalThis.window = { addEventListener: (type, listener) => events.set(type, listener) }
  globalThis.localStorage = { setItem: (key, value) => saved.set(key, value) }
  const { setTheme, parseTheme, PALETTES, THEME_OPTIONS } = await import('../src/theme.ts')
  assert.deepEqual(PALETTES, palettes)
  assert.deepEqual(THEME_OPTIONS, options)
  for (const palette of options) {
    setTheme({ palette })
    assert.deepEqual(dataset, expected(palette))
    assert.deepEqual(JSON.parse(saved.get('vibeobservatory.theme')), { palette })
  }
  for (const value of [null, [], 42, 'broken', { palette: 'unknown' }]) {
    assert.deepEqual(parseTheme(value), { palette: 'midnight' })
  }
  setTheme({ palette: 'system' })
  media.matches = true
  media.change()
  assert.deepEqual(dataset, expected('system', true))
  assert.equal(meta.content, '#0a0c16')
  setTheme({ palette: 'sand' })
  media.change()
  assert.deepEqual(dataset, expected('sand'))
  events.get('storage')({ key: 'other', newValue: '{"palette":"night"}' })
  assert.equal(dataset.palette, 'sand')
  for (const mode of ['light', 'dark', 'system']) {
    const value = { mode, accent: 'teal' }
    events.get('storage')({ key: 'vibeobservatory.theme', newValue: JSON.stringify(value) })
    assert.deepEqual(dataset, expected(parseTheme(value).palette, true))
  }
  events.get('storage')({ key: 'vibeobservatory.theme', newValue: '{"palette":"graphite"}' })
  assert.equal(dataset.palette, 'graphite')
  localStorage.setItem = () => { throw new Error('Storage blocked') }
  assert.doesNotThrow(() => setTheme({ palette: 'slate' }))
  assert.equal(dataset.palette, 'slate')
  for (const newValue of [null, 'broken']) {
    events.get('storage')({ key: 'vibeobservatory.theme', newValue })
    assert.deepEqual(dataset, expected('midnight'))
  }
  events.get('storage')({ key: null, newValue: null })
  assert.deepEqual(dataset, expected('midnight'))
})
