import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

const css = readFileSync(new URL('../src/themes.css', import.meta.url), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
const palettes = ['midnight', 'graphite', 'night', 'slate', 'sand', 'daylight']
const surfaces = ['bg', 'bg-2', 'panel', 'panel-2', 'lane-head', 'compact-bg', 'node-bg', 'lane-selected', 'node-tint', 'control-hover', 'error-bg', 'warning-bg']

function tokens(palette) {
  const values = new Map()
  const theme = ['sand', 'daylight'].includes(palette) ? 'light' : 'dark'
  for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (!selector.split(',').some(s => [':root', `:root[data-theme="${theme}"]`, `:root[data-palette="${palette}"]`].includes(s.trim()))) continue
    for (const [, key, value] of body.matchAll(/(--[\w-]+):\s*([^;]+);/g)) values.set(key, value.trim())
  }
  function resolve(key) {
    return values.get(`--${key}`).replace(/var\(--([\w-]+)\)/g, (_, name) => resolve(name))
  }
  return { values, resolve }
}

function rgb(value) {
  if (value.startsWith('#')) return value.slice(1).match(/../g).map(s => parseInt(s, 16))
  return value.match(/[\d.]+/g).map(Number)
}
function luminance(value) {
  const linear = rgb(value).map(c => c / 255).map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
  return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722
}
function contrast(a, b) {
  const [low, high] = [luminance(a), luminance(b)].sort((a, b) => a - b)
  return (high + 0.05) / (low + 0.05)
}

test('closed palettes increase in background luminance and all text and accents meet WCAG AA', () => {
  let previous = -1
  for (const palette of palettes) {
    const { resolve } = tokens(palette)
    assert.ok(luminance(resolve('bg')) > previous, `${palette}: background order`)
    previous = luminance(resolve('bg'))
    let minimum = Infinity
    for (const foreground of ['text', 'text-2', 'muted', 'accent']) {
      for (const surface of surfaces) {
        const ratio = contrast(resolve(foreground), resolve(surface))
        minimum = Math.min(minimum, ratio)
        assert.ok(ratio >= 4.5, `${palette}: ${foreground} on ${surface}: ${ratio.toFixed(2)}:1`)
      }
    }
    assert.ok(contrast(resolve('on-accent'), resolve('accent')) >= 4.5, `${palette}: button label`)
    console.log(`${palette}: minimum text/accent ${minimum.toFixed(2)}:1`)
  }
})

test('data and status colours remain readable on each palette background and panel', () => {
  const failures = []
  for (const palette of palettes) {
    const { values, resolve } = tokens(palette)
    for (const key of values.keys()) {
      if (!key.startsWith('--data-') || key === '--data-fill') continue
      for (const surface of ['bg', 'panel', 'panel-2', 'node-bg']) {
        const ratio = contrast(resolve(key.slice(2)), resolve(surface))
        if (ratio < 4.5) failures.push(`${palette}: ${key} on ${surface}: ${ratio.toFixed(2)}:1`)
      }
    }
  }
  assert.deepEqual(failures, [])
})
