import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const bootstrap = readFileSync(new URL('../public/theme-init.js', import.meta.url), 'utf8')

function initialize(saved, prefersDark = false, blocked = false) {
  const dataset = {}
  vm.runInNewContext(bootstrap, {
    document: { documentElement: { dataset } },
    localStorage: { getItem() { if (blocked) throw new Error('Storage blocked'); return saved } },
    matchMedia: () => ({ matches: prefersDark }),
  })
  return dataset
}

test('the first paint stays dark for existing users and invalid or blocked storage', () => {
  for (const saved of [null, '', 'broken', 'null', '[]', '42', '{"mode":"invalid","accent":"invalid"}']) {
    assert.deepEqual(initialize(saved), { themeMode: 'dark', theme: 'dark', accent: 'indigo' })
  }
  assert.equal(initialize(null, false, true).theme, 'dark')
})

test('the blocking bootstrap restores every supported mode and accent', () => {
  for (const mode of ['light', 'dark', 'system']) {
    for (const accent of ['indigo', 'teal', 'blue', 'green', 'amber', 'rose']) {
      for (const prefersDark of [false, true]) {
        const dataset = initialize(JSON.stringify({ mode, accent }), prefersDark)
        assert.deepEqual(dataset, { themeMode: mode, theme: mode === 'system' ? (prefersDark ? 'dark' : 'light') : mode, accent })
      }
    }
  }
})

test('preferences persist, follow system changes and synchronize storage without requiring storage access', async () => {
  const events = new Map()
  const media = { matches: false, addEventListener(_type, listener) { this.change = listener } }
  const saved = new Map()
  const dataset = initialize(JSON.stringify({ mode: 'system', accent: 'teal' }))
  globalThis.document = { documentElement: { dataset }, querySelector: () => null }
  globalThis.matchMedia = () => media
  globalThis.window = { addEventListener: (type, listener) => events.set(type, listener) }
  globalThis.localStorage = { setItem: (key, value) => saved.set(key, value) }
  const { setTheme } = await import('../src/theme.ts')
  media.matches = true
  media.change()
  assert.equal(dataset.theme, 'dark')
  setTheme({ mode: 'light', accent: 'rose' })
  assert.deepEqual(JSON.parse(saved.get('vibeobservatory.theme')), { mode: 'light', accent: 'rose' })
  media.change()
  assert.equal(dataset.theme, 'light')
  events.get('storage')({ key: 'vibeobservatory.theme', newValue: '{"mode":"dark","accent":"blue"}' })
  assert.equal(dataset.theme, 'dark')
  assert.equal(dataset.accent, 'blue')
  localStorage.setItem = () => { throw new Error('Storage blocked') }
  assert.doesNotThrow(() => setTheme({ mode: 'system', accent: 'green' }))
  assert.equal(dataset.accent, 'green')
  events.get('storage')({ key: 'vibeobservatory.theme', newValue: null })
  assert.deepEqual(dataset, { themeMode: 'dark', theme: 'dark', accent: 'indigo' })
})
