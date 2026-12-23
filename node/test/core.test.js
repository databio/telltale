'use strict'
// Capture: what the middleware, the intake routes and the tt.* calls record. Uses an in-memory store.
const test = require('node:test')
const assert = require('node:assert/strict')
const express = require('express')
const { createTelltale, FEEDBACK_SIGN_IN } = require('../telltale')
const { AK, MemoryStore, apiClient, assertLooksUnknown, listen, quiet, startApp } = require('./helpers.js')
const { Limits, RateLimiter } = require('../telltale/limits.js')
const { Rollup } = require('../telltale/records.js')

const UA = { 'user-agent': 'curl/8.0' }
const BROWSER = { 'content-type': 'application/json', 'user-agent': 'Mozilla/5.0 x' }
const get = (base, p, headers = UA) => fetch(base + p, { headers })
const post = (base, p, body, headers = BROWSER) => fetch(base + p, { method: 'POST', headers, body: typeof body === 'string' ? body : JSON.stringify(body) })
const sendFeedback = (base, body, headers) => post(base, '/api/v1/feedback', body, headers)
const sendClient = (base, body, headers) => post(base, '/api/v1/_telltale/client', body, headers)

// telltale with no Express app: for tt.event, tt.mcp, tt.submitFeedback
function mkTt(t, o = {}) {
  const store = o.store || new MemoryStore()
  const tt = createTelltale({ app: 'a', secret: 's', flushSeconds: 3600, logger: quiet(), ...o, store })
  t.after(() => tt.close())
  return { tt, store }
}
const fakeReq = (headers = {}, extra = {}) => ({ headers: { 'user-agent': 'x', ...headers }, socket: { remoteAddress: '5.5.5.5' }, originalUrl: '/', ...extra })

test('request capture through Express', async (t) => {
  const { tt, store, base } = await startApp(t, { slowMs: 20 })
  const nf = await get(base, '/api/v1/items/abc123?token=zzz&page=2')
  const boom = await get(base, '/api/v1/boom')
  const statuses = [nf.status, boom.status]
  const bodies = [await nf.json(), await boom.json()]
  for (const p of ['/api/v1/ok', '/api/v1/projects/ns/proj', '/api/v1/search?q=hello', '/api/v1/slow', '/nothing/here/at/all', '/api/v1/projects/ns']) statuses.push((await get(base, p)).status)
  await tt.flush()
  const ev = store.events
  const by = (code, kind) => ev.find((e) => e.code === code && (!kind || e.kind === kind))

  await t.test('the app\'s responses are unchanged', () => {
    assert.deepEqual(statuses, [404, 500, 200, 422, 200, 200, 404, 500])
    assert.deepEqual(bodies, [{ detail: 'nope' }, { error: 'app handler' }])
  })

  await t.test('a 4xx records the route pattern and parameter names, never values', () => {
    const e = by('http_404', 'request_error')
    assert.equal(e.route, '/api/v1/items/{id}')
    assert.deepEqual(e.detail.param_names, ['token', 'page'])
    assert.equal(e.surface, 'api'); assert.equal(e.client.type, 'script')
    assert.doesNotMatch(JSON.stringify(e), /abc123|zzz/)
    assert.equal(by('http_422').route, '/api/v1/projects/{namespace}/{project}')
  })

  await t.test('an exception records its type and top frame once, with no message', () => {
    const e = by('exception:TypeError')
    assert.equal(e.kind, 'server_error'); assert.equal(e.detail.exception_type, 'TypeError')
    assert.match(e.detail.top_frame, /helpers:/)
    assert.equal(e.message, null)
    assert.equal(ev.filter((x) => x.code === 'exception:TypeError').length, 1)
  })

  await t.test('an error thrown inside a nested router keeps the full route pattern', () => {
    assert.equal(by('exception:Error').route, '/api/v1/projects/{namespace}')
  })

  await t.test('a dead end keeps allowlisted detail and the entity', () => {
    const e = by('search_empty')
    assert.equal(e.kind, 'dead_end'); assert.equal(e.status, 200)
    assert.deepEqual(e.detail, { query_len: 5, result_count: 0 }) // unknown key dropped
    assert.equal(e.entity_type, 'project'); assert.equal(e.entity_id, '7')
  })

  await t.test('slow and unmatched requests are recorded', () => {
    assert.equal(by('slow_request').kind, 'slow_request')
    assert.equal(ev.find((e) => e.route === '<unmatched>').detail.prefix, 'nothing')
    assert.equal(ev.every((e) => e.fingerprint.length === 16 && /Z$/.test(e.ts)), true)
  })

  await t.test('every request is in the rollup; a dead end counts as an error', () => {
    const roll = store.rollups
    assert.equal(roll.reduce((a, r) => a + r.count, 0), 8)
    const sr = roll.find((r) => r.route === '/api/v1/search')
    assert.equal(sr.status_class, '2xx'); assert.equal(sr.error_count, 1)
    assert.equal(roll.find((r) => r.route === '/api/v1/ok').error_count, 0)
  })
})

// A sign-in check mounted in front of whole routers answers before any route runs.
test('a request that fails before routing gets the route it was headed for', async (t) => {
  const { tt, store } = mkTt(t)
  const app = express()
  tt.install(app)
  const signIn = (req, res, next) => {
    const who = req.headers['x-user']
    if (!who) return res.status(401).json({ detail: 'sign in' })
    if (who === 'db-down') {
      tt.noteError(req, Object.assign(new Error('Unknown column for jane@x.org'), { code: 'ER_BAD_FIELD_ERROR' }))
      return res.status(500).json({ detail: 'oops' })
    }
    next()
  }
  const mcp = express.Router()
  mcp.post('/', (req, res) => res.json({}))
  const object = express.Router()
  object.get('/:table', (req, res) => res.json({}))
  const root = express.Router()
  root.use('/mcp', signIn, mcp)
  root.use('/object', signIn, object)
  app.use('/api/v1', root)
  app.use(tt.errorHandler())
  const { base } = await listen(app, t)
  const calls = [['POST', '/api/v1/mcp'], ['GET', '/api/v1/object/users'], ['HEAD', '/api/v1/object/users'], ['POST', '/api/v1/mcp', 'db-down'], ['GET', '/api/v1/mcp']]
  const statuses = []
  for (const [method, p, who] of calls) statuses.push((await fetch(base + p, { method, headers: { ...UA, ...(who ? { 'x-user': who } : {}) } })).status)
  await tt.flush()
  assert.deepEqual(statuses, [401, 401, 401, 500, 401])
  const ev = store.events.map((e) => [e.method, e.route, e.code, e.detail])
  const crash = store.events[3]
  assert.match(crash.detail.top_frame, /^core\.test:/)
  delete crash.detail.top_frame
  assert.deepEqual(ev, [
    ['POST', '/api/v1/mcp', 'http_401', { before_route: true }],
    ['GET', '/api/v1/object/{table}', 'http_401', { before_route: true }],
    ['HEAD', '/api/v1/object/{table}', 'http_401', { before_route: true }],
    ['POST', '/api/v1/mcp', 'exception:Error (ER_BAD_FIELD_ERROR)', { before_route: true, exception_type: 'Error (ER_BAD_FIELD_ERROR)' }],
    ['GET', '<unmatched>', 'http_401', { prefix: 'api' }], // the route takes only POST
  ])
  assert.doesNotMatch(JSON.stringify(store.events), /Unknown column|jane/)
})

test('X-Request-ID is kept as sent when it has the shape of an id, else dropped', async (t) => {
  const { tt, store, base } = await startApp(t)
  const hex = '0123456789abcdef0123456789abcdef'
  for (const id of [hex, 'a b/c']) await get(base, '/api/v1/items/x', { ...UA, 'x-request-id': id })
  await tt.flush()
  assert.deepEqual(store.events.map((e) => e.request_id), [hex, null])
})

test('a request method outside the standard ones is recorded as OTHER', async (t) => {
  const { tt, store, base } = await startApp(t)
  for (const method of ['PROPFIND', 'MKCOL', 'DELETE']) await fetch(base + '/api/v1/any', { method, headers: UA })
  await tt.flush()
  assert.deepEqual(store.events.map((e) => e.method).sort(), ['DELETE', 'OTHER', 'OTHER'])
  assert.deepEqual(store.rollups.map((r) => r.method).sort(), ['DELETE', 'OTHER'])
  assert.equal(new Set(store.events.map((e) => e.fingerprint)).size, 2) // made-up methods share one group
})

test('feedback intake', async (t) => {
  const { tt, store, base } = await startApp(t)
  const H = { ...BROWSER, 'x-telltale-client': 'web/1.0', 'x-telltale-session': 'sess1' }
  await get(base, '/api/v1/boom', H)
  const r = await sendFeedback(base, { text: 'broken, mail me bob@x.org', category: 'bug', contact: 'bob@x.org', page: '/p/{id}', entity_type: 'project', entity_id: 'owned by ann@x.org' }, H)
  const answer = await r.json()
  const bad = [(await sendFeedback(base, '{"text":""}', H)).status, (await sendFeedback(base, '{nope', H)).status, (await sendFeedback(base, { text: 'a'.repeat(40 * 1024) }, H)).status]
  // a stream has no Content-Length, so the size is only known once too much has been read
  const stream = new Blob([JSON.stringify({ text: 'a'.repeat(400 * 1024) })]).stream()
  bad.push((await fetch(base + '/api/v1/feedback', { method: 'POST', headers: { ...H, 'content-type': 'application/json' }, body: stream, duplex: 'half' })).status)
  await sendFeedback(base, { text: 'odd entity', entity_type: 'see bob@x.org', entity_id: '7' }, H)
  await tt.flush()
  const fb = store.feedback[0]

  await t.test('201 with a thank-you; empty text 422, bad JSON 400, over 32 KB 413, with or without a Content-Length', () => {
    assert.equal(r.status, 201); assert.ok(answer.id); assert.equal(typeof answer.message, 'string')
    assert.deepEqual(bad, [422, 400, 413, 413])
  })

  await t.test('the note is stored scrubbed only, classified, and linked to the session\'s last error', () => {
    assert.equal('text' in fb, false); assert.equal(fb.text_scrubbed, 'broken, mail me [email]')
    assert.equal(fb.category, 'bug'); assert.equal(fb.client.type, 'browser'); assert.equal(fb.surface, 'ui')
    assert.equal(fb.last_error, store.events.find((e) => e.code === 'exception:TypeError').fingerprint)
  })

  await t.test('the entity id is scrubbed; an entity type that is not an identifier drops the entity', () => {
    assert.equal(fb.entity_type, 'project'); assert.equal(fb.entity_id, 'owned by [email]')
    const odd = store.feedback[1]
    assert.equal(odd.entity_type, null); assert.equal(odd.entity_id, null)
  })

  await t.test('10 notes per actor per hour, then 429; refused bodies do not count', async () => {
    const codes = []
    for (let i = 0; i < 9; i++) codes.push((await sendFeedback(base, { text: 'again' }, H)).status)
    assert.deepEqual(codes, [...Array(8).fill(201), 429]) // 2 used above + 8 = 10
  })
})

test('last_error falls back to the actor when there is no session header', async (t) => {
  const { tt, store, base } = await startApp(t)
  await get(base, '/api/v1/boom')
  await sendFeedback(base, { text: 'x' }, { ...UA, 'content-type': 'application/json' })
  await tt.flush()
  assert.equal(store.feedback[0].last_error, store.events.find((e) => e.kind === 'server_error').fingerprint)
})

test('a last error older than 30 minutes is not attached', async (t) => {
  const { tt, store } = mkTt(t)
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-11-21T10:00:00Z') })
  const req = () => fakeReq({ 'x-telltale-session': 'S' })
  tt.event({ kind: 'dead_end', code: 'x', req: req() })
  t.mock.timers.setTime(Date.parse('2026-11-21T10:29:00Z'))
  tt.submitFeedback(req(), { text: 'soon after' })
  t.mock.timers.setTime(Date.parse('2026-11-21T10:31:00Z'))
  tt.submitFeedback(req(), { text: 'much later' })
  await tt.flush()
  assert.deepEqual(store.feedback.map((f) => !!f.last_error), [true, false])
})

test('anonContact false drops the contact a signed-out sender typed', async (t) => {
  const { tt, store, base } = await startApp(t, { anonContact: false, isAuthenticated: (req) => req.headers['x-user'] === 'alice' })
  for (const [text, extra] of [['signed in', { 'x-user': 'alice' }], ['anonymous', {}]]) {
    assert.equal((await sendFeedback(base, { text, contact: text + '@x.org' }, { ...BROWSER, ...extra })).status, 201)
  }
  await tt.flush()
  assert.deepEqual(Object.fromEntries(store.feedback.map((f) => [f.text_scrubbed, f.contact])), { 'signed in': 'signed in@x.org', anonymous: null })
})

const noteStatus = (tt, req, text = 'hi') => { try { tt.submitFeedback(req, { text }); return 201 } catch (e) { return e.status } }

test('feedback: signed-out senders together get a fifth of maxFeedbackPerDay; signed-in senders still get through', async (t) => {
  const { tt, store } = mkTt(t, { maxFeedbackPerDay: 10, userId: (req) => req.headers['x-user'] || null })
  const from = (i, headers = {}) => fakeReq(headers, { socket: { remoteAddress: `10.0.0.${i}` } })
  assert.deepEqual([0, 1, 2, 3].map((i) => noteStatus(tt, from(i), `n${i}`)), [201, 201, 429, 429])
  assert.equal(noteStatus(tt, from(9, { 'x-user': 'alice' }), 'n9'), 201)
  await tt.flush()
  assert.deepEqual(store.feedback.map((f) => f.text_scrubbed), ['n0', 'n1', 'n9'])
  const limits = new Limits({ maxFeedbackPerDay: 10 })
  const out = (n) => ({ actor: `addr${n}`, ipHash: `ip${n}`, authenticated: false })
  const signedIn = (n) => ({ actor: `user${n}`, ipHash: `ip${n}`, authenticated: true })
  assert.deepEqual([0, 1, 2].map((n) => limits.allowFeedback(out(n))), [true, true, false])
  assert.ok(Array.from({ length: 10 }, (_, n) => limits.allowFeedback(signedIn(n))).every(Boolean))
  assert.equal(limits.allowFeedback(signedIn(99)), false)
  assert.equal(new Limits().fbAppDay.limit, 200) // the default budget, of which signed-out senders get 40
})

test('intake answers fixed text when recording fails unexpectedly', async (t) => {
  const logger = quiet()
  // an app-supplied scrub pattern that throws stands in for any internal failure
  const { base } = await startApp(t, { logger, extraScrub: [{ get source() { throw new Error('secret internal detail') }, flags: '' }] })
  const fb = await sendFeedback(base, { text: 'hello' })
  const ce = await sendClient(base, { events: [{ code: 'crash', detail: { exception_type: 'E' } }] })
  assert.equal(fb.status, 500); assert.deepEqual(await fb.json(), { detail: 'could not record feedback' })
  assert.equal(ce.status, 500); assert.deepEqual(await ce.json(), { detail: 'could not record' })
  assert.match(logger.logs.join('\n'), /secret internal detail/) // logged for the operator, not sent to the caller
})

// ---------------------------------------------------------------- who may send (SPEC 6.1)
const userId = (req) => req.headers['x-user'] || null // the X-User header names the signed-in user
// a refused caller learns nothing: it gets what the host answers for the same request to a path it does not have
const refusedAt = async (base, p, body, headers = BROWSER) => {
  const raw = typeof body === 'string' ? body : JSON.stringify(body)
  await assertLooksUnknown(base, await post(base, p, raw, headers), 'POST', p, { headers, body: raw })
}
const refused = (base, body, headers) => refusedAt(base, '/api/v1/feedback', body, headers)

test('only signed-in callers may send by default; a refused call reads no body and uses no limit', async (t) => {
  const { tt, store, base } = await startApp(t, { openIntake: false, userId, maxAuthFailsPerMin: 1000 })
  // 12 notes and 5 full batches: past the per-sender limits (10 notes, 200 events), so a refused call that used them would show 429
  for (let i = 0; i < 12; i++) await refused(base, { text: `spam ${i}` })
  for (let i = 0; i < 5; i++) await refusedAt(base, '/api/v1/_telltale/client', { events: Array(50).fill({ code: 'fake_error' }) })
  await refused(base, '{not json') // the host's own body parser answers it, as for any path
  await refused(base, { text: 'empty user' }, { ...BROWSER, 'x-user': '' })
  await tt.flush()
  assert.deepEqual([store.feedback.length, store.events.filter((e) => e.kind === 'client_error').length], [0, 0])
  const me = { ...BROWSER, 'x-user': 'alice' }
  assert.equal((await sendFeedback(base, { text: 'real' }, me)).status, 201)
  assert.equal((await sendClient(base, { events: [{ code: 'real_error' }] }, me)).status, 202)
  assert.equal((await sendFeedback(base, { text: '' }, me)).status, 422)
  await tt.flush()
  assert.deepEqual(store.feedback.map((f) => f.text_scrubbed), ['real'])
  assert.deepEqual(store.events.filter((e) => e.kind === 'client_error').map((e) => e.code), ['real_error'])
})

test('the intake hook decides who may send; it may be async, set later, and a hook that throws refuses', async (t) => {
  const logger = quiet()
  const { tt, store, base } = await startApp(t, { openIntake: false, userId, logger, maxAuthFailsPerMin: 1000 })
  const seen = []
  tt.intakeHook = async (req, kind) => {
    seen.push([kind, req.headers['x-paper'] || null])
    if (req.headers['x-paper'] === 'boom') throw new Error('paper lookup failed')
    return req.headers['x-paper'] === 'p1'
  }
  const fb = async (text, h) => (await sendFeedback(base, { text }, { ...BROWSER, ...h })).status
  assert.equal(await fb('with the link', { 'x-paper': 'p1' }), 201) // signed out, but the app says yes
  assert.equal(await fb('signed in, no link', { 'x-user': 'alice' }), 404) // the hook alone decides
  assert.equal(await fb('bad link', { 'x-paper': 'p2' }), 404)
  assert.equal(await fb('hook fails', { 'x-paper': 'boom' }), 404)
  assert.equal(await fb('hook fails again', { 'x-paper': 'boom' }), 404)
  assert.equal(logger.logs.filter((m) => /intake hook failed \(paper lookup failed\); refusing/.test(m)).length, 1)
  assert.equal((await sendClient(base, { events: [{ code: 'e1' }] }, { ...BROWSER, 'x-paper': 'p1' })).status, 202)
  assert.deepEqual([seen[0], seen.at(-1)], [['feedback', 'p1'], ['client', 'p1']])
  await tt.flush()
  assert.deepEqual(store.feedback.map((f) => f.text_scrubbed), ['with the link'])
})

test('a caller the intake hook signs in is recorded as signed in', async (t) => {
  const userId = (req) => req.account || null
  const { tt, store, base } = await startApp(t, { openIntake: false, userId, logger: quiet() })
  tt.intakeHook = (req) => { if (req.headers['x-key'] === 'k1') req.account = 'bob'; return !!req.account }
  assert.equal((await sendFeedback(base, { text: 'from bob' }, { ...BROWSER, 'x-key': 'k1' })).status, 201)
  await tt.flush()
  assert.deepEqual(store.feedback.map((f) => f.authenticated), [true])
})

test('openIntake lets anyone send and says so at start; TELLTALE_OPEN_INTAKE turns it on', async (t) => {
  const logger = quiet()
  const { base } = await startApp(t, { openIntake: true, intakeHook: () => false, logger })
  assert.match(logger.logs.join('\n'), /TELLTALE_OPEN_INTAKE is on/)
  assert.equal((await sendFeedback(base, { text: 'anyone' })).status, 201)
  assert.equal((await sendClient(base, { events: [{ code: 'x' }] })).status, 202)
  const prev = process.env.TELLTALE_OPEN_INTAKE
  t.after(() => { if (prev === undefined) delete process.env.TELLTALE_OPEN_INTAKE; else process.env.TELLTALE_OPEN_INTAKE = prev })
  delete process.env.TELLTALE_OPEN_INTAKE
  const closedTt = mkTt(t).tt
  assert.equal(await closedTt.mayWrite(fakeReq(), 'feedback'), false)
  process.env.TELLTALE_OPEN_INTAKE = 'true'
  assert.equal(await mkTt(t).tt.mayWrite(null, 'feedback'), true)
})

test('refused intake calls count toward the address lockout the API uses', async (t) => {
  const { base } = await startApp(t, { openIntake: false, userId, maxAuthFailsPerMin: 3, proxyHops: 1, logger: quiet() })
  const away = { ...BROWSER, 'x-forwarded-for': '10.0.0.1' }
  const codes = []
  for (let i = 0; i < 3; i++) codes.push((await sendFeedback(base, { text: 'x' }, away)).status)
  assert.deepEqual(codes, [404, 404, 404])
  // the address is locked out: signed in or with the right key, it waits out the minute, and the answer is still the
  // host's 404, so the lockout does not mark the path as real
  await refused(base, { text: 'x' }, { ...away, 'x-user': 'a' })
  const api = apiClient(base, '/api/v1/_telltale')
  await assertLooksUnknown(base, await api('/whoami', { key: AK, headers: { 'x-forwarded-for': '10.0.0.1' } }), 'GET', '/api/v1/_telltale/whoami')
  assert.equal((await sendFeedback(base, { text: 'ok' }, { ...BROWSER, 'x-user': 'a' })).status, 201)
})

test('the send_feedback tool checks the caller too', async (t) => {
  const { tt, store } = mkTt(t, { openIntake: false, userId })
  const tool = tt.sendFeedbackTool.handler
  await assert.rejects(tool({ text: 'no request' }), { status: 401, message: FEEDBACK_SIGN_IN })
  await assert.rejects(tool({ text: 'signed out' }, { req: fakeReq() }), { status: 401 })
  assert.ok((await tool({ text: 'from an agent' }, { req: fakeReq({ 'x-user': 'owner' }) })).id)
  await tt.flush()
  assert.deepEqual(store.feedback.map((f) => f.text_scrubbed), ['from an agent'])
})

test('client events', async (t) => {
  const { tt, store, base } = await startApp(t)
  const events = [
    { code: 'render_crash', message: 'x at /home/a/b.js', detail: { exception_type: 'Error', evil: 1 }, route: '/projects/{id}' },
    { code: 'Bad Code' }, { code: 'x'.repeat(60) },
    { code: 'a', route: '/projects/alice/secret-study!' }, { code: 'b', route: '/Projects/Alice' }, { code: 'c', route: '/projects/alice' },
  ]
  const r = await sendClient(base, { session: 'bad session!', release: 'v1.2', events }, { ...BROWSER, 'x-telltale-session': 'sess1' })
  const plain = await sendClient(base, { events }, { ...BROWSER, 'content-type': 'text/plain' }) // no preflight, so refused
  const big = await sendClient(base, { events: [{ code: 'a', message: 'a'.repeat(40 * 1024) }] })
  await tt.flush()
  const ev = store.events

  await t.test('202 with the number accepted; over 32 KB is 413', async () => {
    assert.equal(r.status, 202); assert.deepEqual(await r.json(), { accepted: 6 })
    assert.equal(plain.status, 415)
    assert.equal(big.status, 413)
  })

  await t.test('recorded as client_error on the ui surface, scrubbed, with allowlisted detail', () => {
    assert.equal(ev.length, 6)
    assert.equal(ev[0].kind, 'client_error'); assert.equal(ev[0].surface, 'ui'); assert.equal(ev[0].method, null)
    assert.equal(ev[0].message, 'x at [path]'); assert.deepEqual(ev[0].detail, { exception_type: 'Error' })
  })

  await t.test('code, route, session and release are kept only when they have the allowed shape', () => {
    assert.equal(ev[0].code, 'render_crash'); assert.equal(ev[1].code, 'client_other'); assert.equal(ev[2].code, 'client_other')
    assert.equal(ev[0].route, '/projects/{id}'); assert.equal(ev[3].route, '<client>'); assert.equal(ev[4].route, '<client>')
    assert.equal(ev[5].route, '/projects/alice') // a valid shape is kept as sent (routes come from the app's router patterns)
    assert.equal(ev[0].release, 'v1.2'); assert.equal(ev[0].session, 'sess1') // the bad body session falls back to the header
  })
})

// Each call comes from its own address, so the per-actor limit is not what stops it.
const fromMany = (base, n, eventsOf, headersOf = () => ({})) => Promise.all(Array.from({ length: n }, (_, i) => sendClient(base, { events: eventsOf(i) }, { ...BROWSER, 'x-forwarded-for': `10.1.${i >> 8}.${i & 255}`, ...headersOf(i) })))

test('client events: one caller introduces at most 5 new codes a day, the process 100; the rest become client_other', async (t) => {
  const { tt, store, base } = await startApp(t, { proxyHops: 1, userId: (req) => req.headers['x-user'] || null })
  // 25 signed-in callers, 6 new codes each: 5 are kept for each of the first 20, then the process has its 100
  await fromMany(base, 25, (i) => Array.from({ length: 6 }, (_, j) => ({ code: `c${i}_${j}` })), (i) => ({ 'x-user': `u${i}` }))
  await tt.flush()
  const codes = new Set(store.events.map((e) => e.code))
  assert.equal(codes.size, 101); assert.ok(codes.has('client_other'))
  assert.deepEqual(['c0_4', 'c0_5'].map((c) => codes.has(c)), [true, false])
})

test('client events: one caller introduces at most 10 new shapes a day, the process 200; the rest share one group', async (t) => {
  const { tt, store, base } = await startApp(t, { proxyHops: 1, userId: (req) => req.headers['x-user'] || null })
  const answers = await fromMany(base, 25, (i) => Array.from({ length: i ? 10 : 12 }, (_, j) => ({ code: 'crash', route: `/r${i}/p${j}`, detail: { exception_type: `E${i}`, top_frame: `f${j}` } })), (i) => ({ 'x-user': `u${i}` }))
  await tt.flush()
  assert.deepEqual(answers.map((r) => r.status), Array(25).fill(202))
  assert.equal(new Set(store.events.map((e) => e.fingerprint)).size, 201)
  const over = store.events.filter((e) => e.route === '<client>')
  // the first caller's 2 past its 10, and the 50 past the process's 200, share one group
  assert.equal(store.events.length - over.length, 200)
  assert.equal(over.length + tt.health().suppressed, 52)
  assert.equal(store.events.filter((e) => e.route.startsWith('/r0/')).length, 10)
  assert.ok(over.every((e) => !('exception_type' in e.detail) && !('top_frame' in e.detail)))
})

test('client codes and shapes: a caller\'s 6th new code is refused, a known one kept; signed-out callers share a fifth', () => {
  const limits = new Limits()
  assert.deepEqual(Array.from({ length: 7 }, (_, i) => limits.clientCode(`c${i}`, 'alice', false)), ['c0', 'c1', 'c2', 'c3', 'c4', 'client_other', 'client_other'])
  assert.equal(limits.clientCode('b0', 'bob', false), 'b0') // another caller introduces its own
  assert.equal(limits.clientCode('b0', 'alice', false), 'b0') // a code known today is kept for anyone
  assert.equal(limits.clientCode('c2', 'alice', true), 'c2')
  const shape = (who, i) => limits.clientShape('crash', `/p${i}`, { exception_type: 'E', top_frame: `f${i}` }, who, false)
  assert.deepEqual(Array.from({ length: 12 }, (_, i) => shape('alice', i).route), [...Array.from({ length: 10 }, (_, i) => `/p${i}`), '<client>', '<client>'])
  assert.deepEqual(shape('alice', 11), { route: '<client>', detail: {} })
  assert.deepEqual(shape('alice', 3), { route: '/p3', detail: { exception_type: 'E', top_frame: 'f3' } }) // known today
  assert.equal(shape('bob', 20).route, '/p20')

  const anon = new Limits()
  const codes = []
  for (let n = 0; n < 6; n++) for (let i = 0; i < 5; i++) codes.push(anon.clientCode(`a${n}_${i}`, `addr${n}`, true))
  assert.equal(codes.filter((c) => c !== 'client_other').length, 20) // 6 callers x 5, but 20 for all signed-out callers
  assert.equal(anon.clientCode('signed_in_new', 'alice', false), 'signed_in_new')
  const routes = []
  for (let n = 0; n < 6; n++) for (let i = 0; i < 10; i++) routes.push(anon.clientShape('crash', `/a${n}/${i}`, {}, `addr${n}`, true).route)
  assert.equal(routes.filter((r) => r !== '<client>').length, 40)
  assert.equal(anon.clientShape('crash', '/mine', {}, 'alice', false).route, '/mine')
})

test('client events: 60 events per actor per minute; a call that does not fit is refused whole', async (t) => {
  const { tt, store, base } = await startApp(t)
  const call = async (n) => { const r = await sendClient(base, { events: Array.from({ length: n }, () => ({ code: 'crash' })) }); return [r.status, (await r.json()).accepted] }
  const answers = []
  for (const n of [50, 20, 10, 1]) answers.push(await call(n))
  assert.deepEqual(answers, [[202, 50], [429, undefined], [202, 10], [429, undefined]])
  await tt.flush()
  // nothing of a refused call is recorded
  assert.equal(store.events.length + tt.health().suppressed, 60)
})

test('detail is flat and bounded', (t) => {
  const { tt } = mkTt(t, { detailKeys: ['k'] })
  const e = tt.event({ kind: 'dead_end', code: 'x', detail: { query_len: 3, param_names: ['a', { nested: 1 }, 'b'], tool: 'y'.repeat(500), exception_type: { nested: 1 }, k: null } })
  assert.equal(e.detail.tool.length, 200); assert.deepEqual(e.detail.param_names, ['a', 'b']); assert.equal(e.detail.exception_type, undefined); assert.equal(e.detail.k, null)
})

test('stored strings are cut to their column widths', async (t) => {
  const { tt, store } = mkTt(t)
  const long = 'x'.repeat(600)
  const e = tt.event({ kind: 'dead_end', code: long, method: long, route: '/' + long, entity_type: long, entity_id: long, release: long, session: long, request_id: long, client: { type: 'agent', name: long, version: long } })
  assert.deepEqual([e.code, e.method, e.route, e.entity_type, e.entity_id, e.release, e.session, e.request_id, e.client.name, e.client.version].map((s) => s.length), [100, 16, 255, 64, 128, 100, 64, 100, 100, 50])
  tt.submitFeedback(fakeReq(), { text: 'hi', page: '/' + long, contact: long, entity_type: 'project', entity_id: long })
  await tt.flush()
  const f = store.feedback[0]
  assert.deepEqual([f.page, f.contact, f.entity_id].map((x) => x.length), [255, 255, 128])
})

test('messages: none for 5xx; 4xx and dead-end messages only when the app has no private data', (t) => {
  const pub = mkTt(t).tt; const priv = mkTt(t, { privateData: true }).tt
  assert.equal(pub.event({ kind: 'server_error', code: 'x', message: 'boom for jane@x.org' }).message, null)
  assert.equal(pub.event({ kind: 'request_error', code: 'x', message: "bad 'secret' value for jane@x.org" }).message, 'bad [value] value for [email]')
  assert.equal(pub.event({ kind: 'dead_end', code: 'y', message: 'nothing found' }).message, 'nothing found')
  assert.equal(priv.event({ kind: 'request_error', code: 'x', message: 'nothing' }).message, null)
  assert.equal(priv.event({ kind: 'dead_end', code: 'y', message: 'nothing' }).message, null)
  assert.equal(priv.event({ kind: 'client_error', code: 'z', message: 'q'.repeat(400) }).message.length, 200)
})

test('mcp(): rollup under method TOOL, dead end, slow at the threshold; send_feedback tool', async (t) => {
  const { tt, store } = mkTt(t, { slowMs: 100, openIntake: true }) // the tool is called without a request here
  const clientInfo = { name: 'Claude-Code', version: '2.1' }
  tt.mcp({ tool: 'search', ok: true, ms: 12, clientInfo })
  tt.mcp({ tool: 'search', ok: false, code: 'not_found', ms: 100, clientInfo })
  tt.mcp({ tool: 'fetch', ok: false, code: 'exception:TypeError', ms: 5, clientInfo })
  const out = await tt.sendFeedbackTool.handler({ text: 'tool did nothing', category: 'idea', context: 'asked for X' }, { clientInfo: { name: 'cursor' } })
  assert.equal(tt.sendFeedbackTool.name, 'send_feedback'); assert.ok(out.id)
  await tt.flush()
  const ev = store.events
  assert.deepEqual(ev.map((e) => [e.kind, e.code, e.status]), [['dead_end', 'not_found', 400], ['slow_request', 'slow_request', null], ['server_error', 'exception:TypeError', 500]])
  assert.ok(ev.every((e) => e.method === 'TOOL' && e.surface === 'mcp' && e.client.type === 'agent' && e.client.name === 'Claude-Code'))
  assert.equal(ev[0].route, 'mcp:search'); assert.equal(ev[0].detail.tool, 'search')
  const r = store.rollups
  assert.ok(r.every((x) => x.method === 'TOOL'))
  assert.equal(r.reduce((a, x) => a + x.count, 0), 3); assert.equal(r.reduce((a, x) => a + x.error_count, 0), 2)
  assert.deepEqual(r.map((x) => x.status_class).sort(), ['2xx', '4xx', '5xx'])
  assert.equal(store.feedback[0].surface, 'mcp'); assert.match(store.feedback[0].text_scrubbed, /Context: asked for X/)
})

test('capture functions never throw into the app', (t) => {
  const { tt } = mkTt(t)
  assert.doesNotThrow(() => tt.mcp(null))
  assert.doesNotThrow(() => tt.mcp({ tool: 't', ok: false, req: { get headers() { throw new Error('x') } } }))
  assert.doesNotThrow(() => tt.deadEnd({ get _tt() { throw new Error('x') } }, 'c'))
  assert.doesNotThrow(() => tt.event({ get kind() { throw new Error('x') } }))
})

test('per-fingerprint per-minute cap: extra events are counted as suppressed', async (t) => {
  const { tt, store } = mkTt(t, { maxEventsPerFpMin: 5 })
  for (let i = 0; i < 12; i++) tt.event({ kind: 'dead_end', code: 'same', route: '/a' })
  await tt.flush()
  assert.equal(store.events.length, 5)
  assert.equal(tt.health().suppressed, 7)
})

test('events: each kind has a daily budget of stored rows; the first event of a fingerprint each day is always stored', async (t) => {
  const { tt, store } = mkTt(t, { maxEventsPerDay: 5 })
  for (let i = 0; i < 20; i++) tt.event({ kind: 'dead_end', code: 'same', route: '/a' })
  tt.event({ kind: 'dead_end', code: 'other', route: '/a' }) // a new problem still shows up past the budget
  for (let i = 0; i < 3; i++) tt.event({ kind: 'request_error', code: 'http_404', route: '/a' }) // a budget of its own
  await tt.flush()
  const count = (code) => store.events.filter((e) => e.code === code).length
  assert.deepEqual([count('same'), count('other'), count('http_404')], [5, 1, 3])
  assert.equal(tt.health().suppressed, 15)
})

test('events: signed-out callers together store a fifth of a kind\'s daily budget; signed-in repeats are still stored', async (t) => {
  const { tt, store, base } = await startApp(t, { proxyHops: 1, maxEventsPerDay: 50, userId: (req) => req.headers['x-user'] || null })
  for (let i = 0; i < 30; i++) await get(base, '/api/v1/items/missing', { ...UA, 'x-forwarded-for': `10.0.0.${i}` }) // many addresses
  await tt.flush()
  const count = () => store.events.filter((e) => e.code === 'http_404').length
  assert.equal(count(), 10)
  assert.equal(tt.health().suppressed, 20)
  await get(base, '/api/v1/items/missing', { ...UA, 'x-user': 'alice' }) // the same fingerprint: not let in as the first of the day
  await tt.flush()
  assert.equal(count(), 11)
})

test('events: events made outside a request use the main budget, not the signed-out share', async (t) => {
  const { tt, store } = mkTt(t, { maxEventsPerDay: 50 })
  for (let i = 0; i < 30; i++) tt.event({ kind: 'dead_end', code: 'stranger', req: fakeReq({}, { socket: { remoteAddress: `10.0.0.${i}` } }) })
  for (let i = 0; i < 60; i++) tt.event({ kind: 'dead_end', code: 'background' })
  await tt.flush()
  const count = (code) => store.events.filter((e) => e.code === code).length
  assert.deepEqual([count('stranger'), count('background')], [10, 50])
})

test('events: one caller stores at most 500 a day; outside a request nothing is counted per caller', async (t) => {
  const { tt, store } = mkTt(t, { maxEventsPerFpMin: 1e6 })
  const from = (ip) => fakeReq({}, { socket: { remoteAddress: ip } })
  for (let i = 0; i < 600; i++) tt.event({ kind: 'client_error', code: 'flood', req: from('10.0.0.1') })
  tt.event({ kind: 'client_error', code: 'flood', req: from('10.0.0.2') }) // another caller is not held back
  for (let i = 0; i < 600; i++) tt.event({ kind: 'dead_end', code: 'outside' })
  await tt.flush()
  const count = (code) => store.events.filter((e) => e.code === code).length
  assert.deepEqual([count('flood'), count('outside')], [501, 600])
  assert.equal(tt.health().suppressed, 100)
})

test('daily budgets start over each UTC day', async (t) => {
  const { tt } = mkTt(t, { maxEventsPerDay: 2, maxFeedbackPerDay: 1 })
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-12-16T23:59:30Z') })
  const stored = () => tt.event({ kind: 'dead_end', code: 'x' }) !== null
  const note = (ip) => { try { tt.submitFeedback(fakeReq({}, { socket: { remoteAddress: ip } }), { text: 'hi' }); return 201 } catch (e) { return e.status } }
  assert.deepEqual([stored(), stored(), stored(), note('1.1.1.1'), note('2.2.2.2')], [true, true, false, 201, 429])
  t.mock.timers.setTime(Date.parse('2026-12-17T00:00:01Z'))
  assert.deepEqual([stored(), note('2.2.2.2')], [true, 201])
})

test('feedback: 20 notes a day per sender, and maxFeedbackPerDay per app; refused notes are not stored', async (t) => {
  const limits = new Limits()
  limits.fbActor = new RateLimiter(1e6, 3600e3) // lift the hourly limit to reach the daily one
  const one = { actor: 'a1', ipHash: 'i1', authenticated: true }
  assert.deepEqual(Array.from({ length: 25 }, () => limits.allowFeedback(one)), [...Array(20).fill(true), ...Array(5).fill(false)])
  const { tt, store } = mkTt(t, { maxFeedbackPerDay: 3, userId: (req) => req.headers['x-user'] || null })
  const codes = [0, 1, 2, 3].map((i) => noteStatus(tt, fakeReq({ 'x-user': `u${i}` }, { socket: { remoteAddress: `10.0.0.${i}` } }), `n${i}`))
  assert.deepEqual(codes, [201, 201, 201, 429])
  await tt.flush()
  assert.deepEqual(store.feedback.map((f) => f.text_scrubbed), ['n0', 'n1', 'n2'])
})

test('rollups: past maxRollupKeysPerMin keys a minute, requests fold into <overflow> and totals stay exact', async (t) => {
  const limits = new Limits({ maxRollupKeysPerMin: 2 })
  const at = new Date('2026-12-16T10:00:05Z')
  const roll = (route, status = 200, ts = at) => limits.rollup(new Rollup({ app: 'a', ts, method: 'GET', route, status, surface: 'ui', clientType: 'browser', ms: 1, error: false }))
  assert.deepEqual([roll('/a').route, roll('/b').route, roll('/a').route], ['/a', '/b', '/a'])
  const over = roll('/c', 404)
  assert.deepEqual([over.method, over.route, over.status_class, over.surface, over.client_type], ['', '<overflow>', '4xx', 'api', 'unknown'])
  assert.equal(roll('/c', 200, new Date('2026-12-16T10:01:00Z')).route, '/c') // a new minute starts over
  const { tt, store, base } = await startApp(t, { maxRollupKeysPerMin: 2 })
  for (const ua of ['curl/8.0', 'Mozilla/5.0 x']) for (const p of ['/api/v1/ok', '/api/v1/items/abc', '/api/v1/boom', '/nothing']) await get(base, p, { 'user-agent': ua })
  await tt.flush()
  const rows = store.rollups
  assert.equal(rows.reduce((a, r) => a + r.count, 0), 8)
  const folded = rows.filter((r) => r.route === '<overflow>')
  assert.ok(folded.length && rows.length - folded.length <= 4) // 2 keys a minute, in at most 2 minutes
})

test('no TELLTALE_DB_URL: telltale stays off and says so once', () => {
  const logger = quiet()
  const tt = createTelltale({ app: 'x', secret: 's', dbUrl: '', logger })
  assert.equal(tt.health().store, 'none'); assert.equal(logger.logs.length, 1)
  assert.equal(tt.event({ kind: 'dead_end', code: 'c' }), null)
})

test('disabled: nothing is installed or recorded', async (t) => {
  const { tt, store, base } = await startApp(t, { enabled: false })
  assert.equal((await get(base, '/api/v1/ok')).status, 200)
  assert.equal((await get(base, '/api/v1/boom')).status, 500)
  assert.equal((await sendFeedback(base, {})).status, 404)
  await tt.flush()
  assert.equal(store.batches.length, 0)
})

// ---------------------------------------------------------------- actor
test('the actor hash rotates with the UTC date', (t) => {
  const { tt } = mkTt(t)
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-11-21T10:00:00Z') })
  const d1 = tt.context(fakeReq()).actor
  assert.equal(d1.length, 12)
  t.mock.timers.setTime(Date.parse('2026-11-22T10:00:00Z'))
  assert.notEqual(tt.context(fakeReq()).actor, d1)
  t.mock.timers.setTime(Date.parse('2026-11-21T23:00:00Z'))
  assert.equal(tt.context(fakeReq()).actor, d1)
})

test('proxy hops pick the rightmost N-th address; the CF header only when trusted', (t) => {
  const actor = (o, h) => mkTt(t, o).tt.context(fakeReq(h)).actor
  const peer = actor({}, {})
  assert.equal(actor({}, { 'x-forwarded-for': '9.9.9.9' }), peer) // default: ignored
  assert.equal(actor({}, { 'cf-connecting-ip': '8.8.8.8' }), peer)
  // with 1 hop, a spoofed first entry does not matter: only the last entry counts
  assert.equal(actor({ proxyHops: 1 }, { 'x-forwarded-for': '1.1.1.1, 7.7.7.7' }), actor({ proxyHops: 1 }, { 'x-forwarded-for': '2.2.2.2, 7.7.7.7' }))
  assert.notEqual(actor({ proxyHops: 1 }, { 'x-forwarded-for': '1.1.1.1, 7.7.7.7' }), peer)
  assert.equal(actor({ proxyHops: 2 }, { 'x-forwarded-for': '6.6.6.6, 7.7.7.7' }), actor({ proxyHops: 1 }, { 'x-forwarded-for': '6.6.6.6' }))
  assert.notEqual(actor({ trustCf: true }, { 'cf-connecting-ip': '8.8.8.8' }), peer)
})

test('authenticated needs a user hook that returns an id', (t) => {
  const ctx = (o, h) => mkTt(t, o).tt.context(fakeReq(h))
  assert.equal(ctx({}, { authorization: 'Bearer x', cookie: 'a=b', 'x-api-key': 'k' }).authenticated, false)
  assert.equal(ctx({ userId: () => 'u1' }).authenticated, true)
  assert.equal(ctx({ userId: () => null }, { authorization: 'Bearer x' }).authenticated, false)
})

test('a client that names itself in a header is kept only as a plain token', (t) => {
  const client = (h) => mkTt(t).tt.context(fakeReq(h)).client
  assert.deepEqual(client({ 'x-telltale-client': 'labscript/0.3+build.7' }), { type: 'own_client', name: 'labscript', version: '0.3+build.7' })
  assert.deepEqual(client({ 'x-telltale-client': 'bob@x.org/1.0', 'user-agent': 'curl/8.0' }), { type: 'script', name: 'curl', version: '8.0' })
  assert.deepEqual(client({ 'x-client-name': 'tool/<script>' }), { type: 'own_client', name: 'tool', version: null })
})

// ---------------------------------------------------------------- buffer and retry
const clientEvent = (tt, code) => tt.event({ kind: 'client_error', code, req: fakeReq() })

test('store failures never throw; records are kept and retried; the buffer is bounded', async (t) => {
  const logger = quiet()
  const { tt, store } = mkTt(t, { bufferMax: 5, logger })
  store.fail = true
  for (let i = 0; i < 8; i++) clientEvent(tt, `c${i}`)
  await tt.flush(); await tt.flush()
  assert.equal(logger.logs.length, 1) // one warning a minute
  assert.deepEqual([tt.health().dropped, tt.health().buffered], [3, 5])
  store.fail = false
  await tt.flush()
  assert.deepEqual(store.events.map((e) => e.code), ['c3', 'c4', 'c5', 'c6', 'c7']) // oldest dropped
})

test('a failing store is retried, then the batch is dropped after 20 failures in a row', async (t) => {
  const { tt, store } = mkTt(t)
  store.fail = true
  clientEvent(tt, 'c1')
  for (let i = 0; i < 19; i++) await tt.flush()
  assert.deepEqual([tt.health().dropped, tt.health().buffered], [0, 1]) // 19 failures: still kept
  await tt.flush()
  assert.deepEqual([tt.health().dropped, tt.health().buffered], [1, 0]) // the 20th: dropped and counted
  store.fail = false
  clientEvent(tt, 'c2')
  await tt.flush()
  assert.deepEqual(store.events.map((e) => e.code), ['c2'])
})

test('rows the database refuses are dropped at once and do not hold later batches', async (t) => {
  const { tt, store } = mkTt(t)
  // the store refuses any write that holds the bad row, as MySQL does for a value it cannot store
  const write = store.writeBatch.bind(store)
  store.writeBatch = (b) => ((b.events || []).some((e) => e.code === 'bad') ? Promise.reject(Object.assign(new Error('data too long'), { badData: true })) : write(b))
  for (const code of ['good1', 'bad', 'good2']) clientEvent(tt, code)
  await tt.flush()
  assert.deepEqual(store.events.map((e) => e.code), ['good1', 'good2'])
  assert.deepEqual([tt.health().dropped, tt.health().buffered], [1, 0])
  clientEvent(tt, 'later')
  await tt.flush()
  assert.deepEqual(store.events.map((e) => e.code), ['good1', 'good2', 'later'])
})

test('retention: the buffer asks the store to prune with the configured days', async (t) => {
  const store = new MemoryStore()
  let days = null
  store.prune = async (d) => { days = d; return 0 }
  t.mock.timers.enable({ apis: ['setInterval'] })
  mkTt(t, { store, retentionDays: 30, flushSeconds: 5 })
  t.mock.timers.tick(5000)
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(days, 30)
})
