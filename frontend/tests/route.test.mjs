import assert from 'node:assert/strict'
import { test } from 'node:test'
import { parseHash } from '../src/route.ts'

test('malformed percent escapes fall back to the fleet', () => {
  for (const hash of ['#/agent/%', '#/session/%E0%A4%A', '#/agent/%GG']) {
    assert.deepEqual(parseHash(hash), { view: 'fleet' })
  }
})

test('valid encoded session keys still open their session', () => {
  assert.deepEqual(parseHash('#/session/claude%3Ademo%2Fchild'), { view: 'session', key: 'claude:demo/child' })
})
