import { test } from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'

test('logout renews expired access once and revokes the refreshed session', async () => {
  const { outputFiles } = await build({
    entryPoints: ['src/infrastructure/api.ts'], bundle: true, write: false, format: 'esm',
    banner: { js: `
      const BroadcastChannel = class { postMessage() {} }
      const localStorage = { setItem() {}, removeItem() {} }
      let locked = false
      const navigator = { locks: { async request(name, task) {
        if (locked) throw new Error('recursive session lock')
        locked = true
        try { return await task() } finally { locked = false }
      } } }
    ` },
  })
  const { session } = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString('base64')}`)
  const requests = []
  const original = globalThis.fetch
  globalThis.fetch = async (url, options) => {
    requests.push([url, options.headers?.Authorization])
    if (url.endsWith('/login')) return Response.json({ access_token: 'expired' })
    if (url.endsWith('/refresh')) return Response.json({ access_token: 'fresh' })
    return new Response(null, { status: requests.length === 2 ? 401 : 204 })
  }
  try {
    await session.login('test@example.com', 'test')
    await session.logout()
    assert.equal(session.get(), null)
    assert.deepEqual(requests.slice(1), [
      ['/api/auth/logout', 'Bearer expired'],
      ['/api/auth/refresh', undefined],
      ['/api/auth/logout', 'Bearer fresh'],
    ])
  } finally {
    globalThis.fetch = original
  }
})
