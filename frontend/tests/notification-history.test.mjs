import { test } from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'

const { outputFiles } = await build({ entryPoints: ['src/application/notification-history.ts'], bundle: true, write: false, format: 'esm', platform: 'node' })
const { pageUrl, refreshHistory } = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString('base64')}`)
const item = (id) => ({ id: String(id), created_at: '2026-01-01T00:00:00Z' })

test('cursor is based on the last fetched record, including an encoded Education ID', () => {
  assert.equal(pageUrl('contest', item(51)), '/contest/notifications?before=51')
  assert.match(pageUrl('edu', item('a:b')), /before_id=a%3Ab/)
})

test('refresh retains older pages and deduplicates records', async () => {
  const old = Array.from({ length: 100 }, (_, i) => item(100 - i))
  const rows = [item(101), ...old]
  const result = await refreshHistory('contest', { items: old, more: true, cursor: old.at(-1) }, async (url) => {
    const before = new URL(url, 'http://localhost').searchParams.get('before')
    return rows.filter((row) => !before || Number(row.id) < Number(before)).slice(0, 50)
  })
  assert.equal(result.items.length, 101)
  assert.equal(new Set(result.items.map((row) => row.id)).size, 101)
  assert.equal(result.cursor.id, '1')
})

test('refresh fetches multiple pages until a known record', async () => {
  const old = [item(1)]
  const calls = []
  const result = await refreshHistory('contest', { items: old, more: false, cursor: old[0] }, async (url) => {
    calls.push(url)
    return calls.length === 1 ? Array.from({ length: 50 }, (_, i) => item(101 - i)) : [item(1)]
  })
  assert.match(calls[1], /before=52/)
  assert.equal(result.items.length, 51)
})

test('refresh reconciles deletions and late commits across the loaded range', async () => {
  const old = Array.from({ length: 100 }, (_, i) => item(200 - i * 2))
  const rows = [...old.filter((row) => row.id !== '150'), item(151)].sort((a, b) => Number(b.id) - Number(a.id))
  const result = await refreshHistory('contest', { items: old, more: true, cursor: old.at(-1) }, async (url) => {
    const before = new URL(url, 'http://localhost').searchParams.get('before')
    return rows.filter((row) => !before || Number(row.id) < Number(before)).slice(0, 50)
  })
  assert.ok(result.items.some((row) => row.id === '151'))
  assert.ok(!result.items.some((row) => row.id === '150'))
  assert.equal(result.more, true)
})

test('refresh terminates when deleted boundary leaves no more records', async () => {
  const old = [item(3), item(2)]
  const result = await refreshHistory('contest', { items: old, more: true, cursor: old[1] }, async () => [item(3)])
  assert.deepEqual(result.items.map((row) => row.id), ['3'])
  assert.equal(result.more, false)
})
