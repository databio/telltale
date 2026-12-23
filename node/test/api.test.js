'use strict'
// The API router's own rules, on an in-memory store: the app pinning of an in-app mount, the standalone router,
// what the running process reports as dropped, the sign-in limit and the console files.
// What the MySQL store puts behind the API is in test/integration/api.test.js.
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const express = require('express')
const { createApiRouter } = require('../telltale')
const { RK, AK, MemoryApiStore, quiet, listen, startApp, apiClient, assertLooksUnknown } = require('./helpers.js')

const draft = (over = {}) => ({ dedupe_key: 'k1', title: 'Search finds nothing', kind: 'ux', ...over })

test('the in-app API is pinned to its app: another ?app= is 404', async (t) => {
  const { base } = await startApp(t, { store: new MemoryApiStore() })
  const api = apiClient(base, '/api/v1/_telltale')
  for (const p of ['/summary', '/queue', '/groups', '/feedback', '/proposals']) assert.equal((await api(`${p}?app=other`)).status, 404, p)
  assert.equal((await api('/feedback?app=demo')).status, 200)
  assert.equal((await api('/proposals', { method: 'POST', body: draft({ app: 'other' }) })).status, 404)
  assert.equal((await api('/proposals', { method: 'POST', body: draft({ app: 'demo' }) })).status, 201)
})

test('dropped records are counted by the running process only, in /health and /summary', async (t) => {
  const store = new MemoryApiStore()
  const lost = await startApp(t, { store, bufferMax: 2 })
  for (let i = 0; i < 5; i++) lost.tt.event({ kind: 'dead_end', code: `c${i}` })
  await lost.tt.flush()
  const api = apiClient(lost.base, '/api/v1/_telltale')
  assert.equal((await api('/health')).body.dropped, 3)
  assert.equal((await api('/summary')).body.dropped_records, 3)
  // another process on the same store starts from zero
  const fresh = await startApp(t, { store })
  const api2 = apiClient(fresh.base, '/api/v1/_telltale')
  assert.equal((await api2('/health')).body.dropped, 0)
  assert.equal((await api2('/summary')).body.dropped_records, 0)
})

test('standalone router', async (t) => {
  const store = new MemoryApiStore()
  const serve = async (o) => apiClient((await listen(express().use('/', createApiRouter({ store, logger: quiet(), ...o })), t)).base)
  const api = await serve({ readKey: RK, adminKey: AK, appsMeta: [{ app: 'a', repo: 'x/a' }, { app: 'b' }] })

  await t.test('with several apps and none named it is 400; ?app= or the body\'s app picks one', async () => {
    assert.equal((await api('/proposals', { method: 'POST', body: draft() })).status, 400) // two configured apps, none named
    assert.equal((await api('/proposals')).status, 400)
    assert.equal((await api('/queue')).status, 400)
    assert.equal((await api('/proposals', { method: 'POST', body: draft({ app: 'a' }) })).status, 201)
    assert.equal((await api('/proposals?app=b', { method: 'POST', body: draft({ dedupe_key: 'z' }) })).status, 201)
  })

  await t.test('meta lists the configured apps; no console is bundled', async () => {
    const meta = (await api('/meta')).body
    assert.equal(meta.console, false); assert.deepEqual(meta.apps.map((a) => a.app), ['a', 'b']); assert.equal(meta.apps[0].repo, 'x/a')
    assert.equal((await api('/admin/')).status, 404)
  })

  await t.test('no key and no hook: the API is not there (the host\'s 404); a key under 16 characters does not count', async () => {
    assert.equal((await (await serve({}))('/meta')).status, 404)
    assert.equal((await (await serve({ readKey: 'short', adminKey: 'short' }))('/meta', { key: 'short' })).status, 404)
  })

  await t.test('with only an admin key, it reads and writes and nothing else gets in', async () => {
    const only = await serve({ adminKey: AK })
    assert.equal((await only('/meta')).status, 200)
    assert.equal((await only('/meta', { key: RK })).status, 404)
  })
})

test('callers without access get the host\'s own 404, as for a path it does not have', async (t) => {
  const { base } = await startApp(t, { store: new MemoryApiStore(), images: true, maxAuthFailsPerMin: 1000, logger: quiet() })
  const api = apiClient(base, '/api/v1/_telltale')
  const routes = [['GET', '/whoami'], ['GET', '/meta'], ['GET', '/health'], ['GET', '/summary'], ['GET', '/queue'], ['GET', '/groups'],
    ['GET', '/groups/0123456789abcdef'], ['GET', '/feedback'], ['GET', '/feedback/00000000-0000-0000-0000-000000000000'],
    ['GET', '/feedback/00000000-0000-0000-0000-000000000000/image'], ['GET', '/proposals'], ['GET', '/proposals/00000000-0000-0000-0000-000000000000'],
    ['PATCH', '/groups/0123456789abcdef'], ['PATCH', '/feedback/00000000-0000-0000-0000-000000000000'], ['POST', '/proposals']]
  for (const key of [null, 'x'.repeat(32), AK.slice(0, 15)]) {
    for (const [method, p] of routes) {
      const body = method === 'GET' ? undefined : method === 'POST' ? draft() : { note: 'x' }
      await assertLooksUnknown(base, await api(p, { key, method, body }), method, `/api/v1/_telltale${p}`)
    }
  }
  await assertLooksUnknown(base, await api('/meta', { key: null, headers: { authorization: `Basic ${AK}` } }), 'GET', '/api/v1/_telltale/meta')
  // a method no route takes: the host's 404, not a 405 that says the path is real
  for (const [method, p] of [['DELETE', '/api/v1/_telltale/meta'], ['PUT', '/api/v1/_telltale/groups/0123456789abcdef'], ['GET', '/api/v1/_telltale/client'],
    ['DELETE', '/api/v1/_telltale/feedback/00000000-0000-0000-0000-000000000000/image'], ['GET', '/api/v1/feedback']]) {
    await assertLooksUnknown(base, await apiClient(base)(p, { method }), method, p)
  }
  assert.deepEqual((await api('/whoami')).body, { access: 'admin', via: 'key' }) // the key still gets in
})

test('console files: off in an installed app unless turned on', async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'tt-console-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  fs.writeFileSync(path.join(dir, 'index.html'), '<!doctype html><title>c</title>')
  const off = await startApp(t, { consoleDir: dir, store: new MemoryApiStore() })
  for (const p of ['/admin/', '/admin', '/admin/index.html']) {
    await assertLooksUnknown(off.base, await apiClient(off.base, '/api/v1/_telltale')(p, { key: null }), 'GET', `/api/v1/_telltale${p}`)
  }
  assert.equal((await apiClient(off.base, '/api/v1/_telltale')('/meta')).body.console, false)
  const on = await startApp(t, { consoleDir: dir, console: true, store: new MemoryApiStore() })
  assert.equal((await apiClient(on.base, '/api/v1/_telltale')('/admin/', { key: null })).status, 200)
  assert.equal((await apiClient(on.base, '/api/v1/_telltale')('/meta')).body.console, true)
})

test('after 20 failed sign-ins in a minute an address is refused even with the right key; other addresses are not touched', async (t) => {
  const logger = quiet()
  const { base } = await startApp(t, { logger, proxyHops: 1, openIntake: false }) // the address is the one the proxy saw, not the proxy's own
  const api = apiClient(base, '/api/v1/_telltale')
  const from = (ip) => ({ 'x-forwarded-for': `9.9.9.9, ${ip}` }) // the first entry is the caller's own claim: ignored
  const codes = []
  for (let i = 0; i < 25; i++) codes.push((await api('/whoami', { key: `wrong-key-number-${i}-xxxxxxxx`, headers: from('10.0.0.1') })).status)
  assert.deepEqual(codes, Array(25).fill(404)) // past the limit too: nothing marks the path as real
  assert.equal((await api('/whoami', { key: RK, headers: from('10.0.0.1') })).status, 404) // locked out: a right guess looks like a wrong one
  assert.equal((await api('/whoami', { key: RK, headers: from('10.0.0.2') })).status, 200)
  assert.equal(logger.logs.length, 1)
  assert.doesNotMatch(logger.logs.join('\n'), /wrong-key-number/)
})

test('console files (turned on): served without a key; only plain file names', async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'tt-console-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  fs.writeFileSync(path.join(dir, 'index.html'), '<!doctype html><title>c</title>')
  fs.writeFileSync(path.join(dir, 'boot.js'), 'x=1')
  fs.writeFileSync(path.join(dir, '.env'), 'k=1')
  fs.mkdirSync(path.join(dir, 'dev')); fs.writeFileSync(path.join(dir, 'dev', 'serve.sh'), 'x')
  const { base } = await startApp(t, { consoleDir: dir, console: true })
  const api = apiClient(base, '/api/v1/_telltale')
  for (const p of ['/admin/', '/admin/boot.js']) assert.equal((await api(p, { key: null })).status, 200, p)
  for (const p of ['/admin/..%2f..%2fpackage.json', '/admin/nope.js', '/admin/dev/serve.sh', '/admin/dev%2fserve.sh', '/admin/.env']) await assertLooksUnknown(base, await api(p, { key: null }), 'GET', `/api/v1/_telltale${p}`)
  const red = await api('/admin', { key: null })
  assert.equal(red.status, 302); assert.equal(red.headers.get('location'), '/api/v1/_telltale/admin/')
})

// A host whose single-page app answers every other GET: telltale hands a refused call back with
// next(), so it gets what a made-up path gets, whatever the host's layout.
test('on a host with a catch-all route, a refused call gets what a made-up path gets and is recorded as one', async (t) => {
  const { createTelltale } = require('../telltale')
  const store = new MemoryApiStore()
  const tt = createTelltale({ app: 'demo', apiPrefix: '/api/v1', secret: 's', adminKey: AK, flushSeconds: 3600, store, images: true, logger: quiet(),
    maxAuthFailsPerMin: 1000, userId: (req) => req.headers['x-user'] || null })
  const app = express()
  tt.install(app)
  app.get('*', (req, res) => res.type('html').send('<!doctype html><title>app</title><div id=root></div>'))
  app.use(tt.errorHandler())
  const { base } = await listen(app, t, tt)
  const unknown = '/api/v1/no-such-thing'
  const json = { 'content-type': 'application/json' }
  const look = async (r, p) => [r.status, r.headers.get('content-type'), r.headers.get('allow'), (await r.text()).split(p).join('<path>')]
  const sameAsUnknown = async (method, p, body, headers = {}) => {
    const init = { method, headers: { ...json, ...headers }, body: body === undefined ? undefined : JSON.stringify(body), redirect: 'manual' }
    assert.deepEqual(await look(await fetch(base + p, init), p), await look(await fetch(base + unknown, init), unknown), `${method} ${p}`)
  }
  const tl = '/api/v1/_telltale'
  for (const [method, p, body] of [['POST', '/api/v1/feedback', { text: 'hi' }], ['GET', '/api/v1/feedback'], ['POST', `${tl}/client`, { events: [] }],
    ['GET', `${tl}/client`], ['GET', `${tl}/whoami`], ['GET', `${tl}/groups`], ['PATCH', `${tl}/groups/0123456789abcdef`, { note: 'x' }],
    ['POST', `${tl}/proposals`, { dedupe_key: 'k' }], ['GET', `${tl}/feedback/00000000-0000-0000-0000-000000000000/image`], ['GET', `${tl}/admin/`]]) {
    await sameAsUnknown(method, p, body)
  }
  // recorded as the host answered it: under the route a made-up path gets, not under the feedback route
  await tt.flush()
  const routes = () => store.rollups.filter((r) => r.method === 'POST').map((r) => r.route)
  assert.deepEqual([...new Set(routes())], ['<unmatched>'])
  assert.deepEqual([...new Set(store.events.map((e) => e.route))], ['<unmatched>'])
  assert.equal((await fetch(base + '/api/v1/feedback', { method: 'POST', headers: { ...json, 'x-user': 'a' }, body: '{"text":"real"}' })).status, 201)
})
