import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const bootstrap = readFileSync(new URL('../public/theme-init.js', import.meta.url), 'utf8')
const palettes = ['midnight', 'daylight', 'graphite', 'night', 'slate', 'sand']

/** prefersLight mirrors `prefers-color-scheme: light`; a dark or missing preference resolves to Dark. */
function mediaFor(prefersLight) {
  return (query) => ({ matches: query.includes('light') ? prefersLight : !prefersLight })
}

function initialize(saved, prefersLight = false, blocked = false) {
  const dataset = {}
  let persisted = saved
  vm.runInNewContext(bootstrap, {
    document: { documentElement: { dataset } },
    localStorage: {
      getItem() { if (blocked === true) throw new Error('Storage blocked'); return saved },
      setItem(_key, value) { if (blocked) throw new Error('Storage read-only'); persisted = value },
    },
    matchMedia: mediaFor(prefersLight),
  })
  return { dataset, persisted }
}

function expected(palette) {
  return { palette, theme: ['sand', 'daylight'].includes(palette) ? 'light' : 'dark' }
}

test('first visit, invalid and blocked storage follow the system appearance before first paint', () => {
  for (const saved of [null, '', 'broken', 'null', '[]', '42', '{"palette":"invalid"}', '{"palette":"system"}', '{"mode":"system"}']) {
    assert.deepEqual(initialize(saved, false).dataset, expected('midnight'))
    const light = initialize(saved, true)
    assert.deepEqual(light.dataset, expected('daylight'))
    assert.equal(light.persisted, saved, 'the system default is not saved, so it keeps following the system until chosen')
  }
  assert.deepEqual(initialize(null, true, true).dataset, expected('daylight'))
})

test('the blocking bootstrap restores all six palettes regardless of the system appearance', () => {
  for (const palette of palettes) {
    for (const light of [false, true]) {
      assert.deepEqual(initialize(JSON.stringify({ palette }), light).dataset, expected(palette))
    }
  }
})

test('legacy light and dark modes with any accent migrate to Light and Dark', () => {
  for (const mode of ['light', 'dark']) {
    const palette = mode === 'light' ? 'daylight' : 'midnight'
    for (const accent of ['indigo', 'teal', 'blue', 'green', 'amber', 'rose', 'invalid']) {
      for (const light of [false, true]) {
        const result = initialize(JSON.stringify({ mode, accent }), light)
        assert.deepEqual(result.dataset, expected(palette))
        assert.deepEqual(JSON.parse(result.persisted), { palette })
      }
    }
  }
  assert.deepEqual(initialize('{"mode":"light"}', false, 'write').dataset, expected('daylight'))
})

test('runtime persists palettes, synchronizes legacy storage and tolerates blocked writes', async () => {
  const events = new Map()
  let prefersLight = true
  const saved = new Map()
  const { dataset } = initialize(null, prefersLight)
  const meta = { content: '' }
  globalThis.document = { documentElement: { dataset }, querySelector: () => meta }
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => dataset.theme === 'dark' ? '#0a0c16' : '#f4f6fc' })
  globalThis.matchMedia = (query) => mediaFor(prefersLight)(query)
  globalThis.window = { addEventListener: (type, listener) => events.set(type, listener) }
  globalThis.localStorage = { setItem: (key, value) => saved.set(key, value) }
  const { setTheme, parseTheme, PALETTES } = await import('../src/theme.ts')
  assert.deepEqual(PALETTES, palettes)
  assert.deepEqual(dataset, expected('daylight'))
  assert.equal(meta.content, '#f4f6fc')
  for (const palette of palettes) {
    setTheme({ palette })
    assert.deepEqual(dataset, expected(palette))
    assert.deepEqual(JSON.parse(saved.get('vibeobservatory.theme')), { palette })
  }
  prefersLight = false
  for (const value of [null, [], 42, 'broken', { palette: 'unknown' }, { palette: 'system' }]) {
    assert.deepEqual(parseTheme(value), { palette: 'midnight' })
  }
  setTheme({ palette: 'sand' })
  events.get('storage')({ key: 'other', newValue: '{"palette":"night"}' })
  assert.equal(dataset.palette, 'sand')
  for (const mode of ['light', 'dark']) {
    events.get('storage')({ key: 'vibeobservatory.theme', newValue: JSON.stringify({ mode, accent: 'teal' }) })
    assert.deepEqual(dataset, expected(mode === 'light' ? 'daylight' : 'midnight'))
  }
  events.get('storage')({ key: 'vibeobservatory.theme', newValue: '{"palette":"graphite"}' })
  assert.equal(dataset.palette, 'graphite')
  localStorage.setItem = () => { throw new Error('Storage blocked') }
  assert.doesNotThrow(() => setTheme({ palette: 'slate' }))
  assert.equal(dataset.palette, 'slate')
  prefersLight = true
  for (const newValue of [null, 'broken']) {
    events.get('storage')({ key: 'vibeobservatory.theme', newValue })
    assert.deepEqual(dataset, expected('daylight'))
  }
  events.get('storage')({ key: null, newValue: null })
  assert.deepEqual(dataset, expected('daylight'))
})
