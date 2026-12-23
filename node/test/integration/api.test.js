'use strict'
// API v1 on the MySQL store. The shared contract (auth, shapes, filters, paging, validation, upsert, cascade) is checked
// by spec/conformance against test/serve.js; this file covers what that suite cannot see: what capture puts behind the
// API, and that the SQL keeps each app's records apart. The router's own rules (keys, pinning, the app's login) need no
// database: test/api.test.js and test/authorize.test.js.
const assert = require('node:assert/strict')
const express = require('express')
const { createApiRouter } = require('../../telltale')
const { MysqlStore } = require('../../telltale/stores/mysql.js')
const { RK, AK, validateResponse, quiet, listen, startApp, apiClient, makeEvent, makeFeedback } = require('../helpers.js')
const { DB_URL, dbTest, resetDb, sql } = require('./setup.js')

const UA = { 'user-agent': 'curl/8.0' }
const J = { 'content-type': 'application/json' }
const OTHER_FP = 'eeeeeeeeeeeeeeee'
const draft = (over = {}) => ({ dedupe_key: 'k1', title: 'Search finds nothing', kind: 'ux', ...over })

dbTest('in-app API on MySQL', async (t) => {
  await resetDb()
  const store = new MysqlStore({ url: DB_URL, app: 'demo' })
  const { tt, base } = await startApp(t, { store, repo: 'example-org/demo', repoPrivate: true, privateData: true, entityResolver: (type, id) => (type === 'project' ? `Project #${id}` : null) })
  const api = apiClient(base, '/api/v1/_telltale')

  // traffic for this app
  for (let i = 0; i < 3; i++) await fetch(`${base}/api/v1/items/${i}`, { headers: UA })
  await fetch(`${base}/api/v1/boom`, { headers: { 'user-agent': 'Claude-User/1.0', 'x-telltale-session': 'S1' } })
  await fetch(`${base}/api/v1/search?q=a`, { headers: UA })
  await fetch(`${base}/api/v1/ok`, { headers: { 'user-agent': 'Mozilla/5.0', 'x-telltale-client': 'web/2' } })
  await fetch(`${base}/api/v1/feedback`, { method: 'POST', headers: { ...J, ...UA, 'x-telltale-session': 'S1' }, body: JSON.stringify({ text: 'help   me\nbob@x.org', category: 'question', contact: 'bob@x.org' }) })
  await tt.flush()
  // another app's records in the same tables
  const otherFb = makeFeedback({ app: 'other', text_scrubbed: 'theirs' })
  await store.writeBatch({ events: [makeEvent({ app: 'other', fingerprint: OTHER_FP })], feedback: [otherFb] })
  const [otherProposal] = await store.proposals.upsert({ dedupe_key: 'k1', title: 'Theirs', kind: 'bug', severity: 'low' }, { app: 'other' })

  const groupList = await api('/groups')
  const groups = groupList.body
  const g404 = groups.find((g) => g.code === 'http_404')
  const fbList = await api('/feedback')
  const fb = fbList.body

  await t.test('summary counts the captured requests, errors, clients and feedback of this app only', async () => {
    const sum = await api('/summary')
    assert.equal(sum.status, 200); validateResponse(sum, '/summary')
    assert.equal(sum.body.requests, 7) // 6 GETs and the feedback POST
    assert.deepEqual(sum.body.errors_by_kind, { request_error: 3, server_error: 1, dead_end: 1 })
    assert.deepEqual(sum.body.by_client_type.agent, { requests: 1, errors: 1 })
    assert.equal(sum.body.by_client_type.script.requests, 5)
    assert.deepEqual(sum.body.feedback, { new: 1, total: 1 })
    assert.deepEqual(sum.body.proposals, { new: 0, total: 0 })
    assert.equal(sum.body.top_groups[0].window_count, 3)
  })

  await t.test('a group carries its counts, samples and error rate', async () => {
    validateResponse(groupList, '/groups')
    assert.equal(groups.length, 3)
    assert.equal(g404.count, 3); assert.equal(g404.route, '/api/v1/items/{id}')
    assert.equal(g404.client_types.script, 3); assert.equal(g404.surfaces.api, 3)
    assert.equal(g404.samples.length, 3); assert.equal(g404.error_rate, 1) // 3 errors / 3 requests on that route
    const detail = await api(`/groups/${g404.fingerprint}`)
    validateResponse(detail, '/groups/{fingerprint}')
    assert.equal(detail.body.samples.length, 3); assert.equal(detail.body.samples[0].route, '/api/v1/items/{id}')
  })

  await t.test('group detail labels entities through the app\'s resolver', async () => {
    const dead = groups.find((g) => g.kind === 'dead_end')
    assert.deepEqual((await api(`/groups/${dead.fingerprint}`)).body.entities, [{ type: 'project', id: '7', label: 'Project #7' }])
  })

  await t.test('feedback shows scrubbed text only; the contact stays in the database and the raw text is not stored', async () => {
    assert.equal(fb.length, 1); validateResponse(fbList, '/feedback')
    assert.equal(fb[0].text_scrubbed, 'help   me\n[email]')
    assert.equal('text' in fb[0], false); assert.equal('contact' in fb[0], false)
    assert.ok(fb[0].last_error) // session S1 saw the 500 first
    assert.deepEqual(await sql("SELECT text_scrubbed, contact FROM telltale_feedback WHERE app = 'demo'"), [{ text_scrubbed: 'help   me\n[email]', contact: 'bob@x.org' }])
    assert.equal((await sql("SELECT COUNT(*) n FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback' AND column_name = 'text'"))[0].n, 0)
    assert.equal((await sql("SELECT COUNT(*) n FROM telltale_event WHERE route LIKE '%abc%' OR message LIKE '%@%'"))[0].n, 0)
  })

  await t.test('queue titles: kind, code, method and route for a group; the first 100 characters on one line for feedback', async () => {
    const q = (await api('/queue')).body
    assert.equal(q.length, 4)
    assert.equal(q.find((x) => x.id === g404.fingerprint).title, 'request_error http_404 GET /api/v1/items/{id}')
    assert.equal(q.find((x) => x.type === 'feedback').title, 'help me [email]')
  })

  await t.test('meta lists this app only; health names the store', async () => {
    const meta = (await api('/meta', { key: RK })).body
    const hour = new Date(Math.floor(Date.now() / 3600e3) * 3600e3).toISOString().replace('.000', '') // the requests above
    assert.deepEqual(meta, { api_version: '3', schema_version: 5, telltale_version: require('../../package.json').version, apps: [{ app: 'demo', repo: 'example-org/demo', repo_private: true, private_data: true, env: 'test', oldest_hour: hour }], console: false })
    const h = await api('/health', { key: RK })
    validateResponse(h, '/health'); assert.equal(h.body.store, 'sql')
  })

  await t.test('other apps\' records in the same tables cannot be read or changed', async () => {
    for (const p of [`/groups/${OTHER_FP}`, `/feedback/${otherFb.id}`, `/proposals/${otherProposal.id}`]) {
      assert.equal((await api(p)).status, 404, p)
      assert.equal((await api(p, { method: 'PATCH', body: { note: 'from the wrong app' } })).status, 404, p)
    }
    assert.deepEqual(await sql("SELECT note FROM telltale_grp WHERE app = 'other' UNION ALL SELECT note FROM telltale_feedback WHERE app = 'other' UNION ALL SELECT note FROM telltale_proposal WHERE app = 'other'"), [{ note: null }, { note: null }, { note: null }])
  })

  await t.test('issuing a proposal never marks another app\'s evidence', async () => {
    const p = (await api('/proposals', { method: 'POST', body: draft({ evidence: { fingerprints: [OTHER_FP, g404.fingerprint], feedback_ids: [otherFb.id] } }) })).body
    const url = 'https://github.com/example-org/demo/issues/9'
    assert.equal((await api(`/proposals/${p.id}`, { method: 'PATCH', body: { status: 'issued', external_ref: url } })).status, 200)
    assert.equal((await api(`/groups/${g404.fingerprint}`)).body.status, 'issued')
    assert.deepEqual((await api(`/proposals/${p.id}`)).body.groups.map((g) => g.fingerprint), [g404.fingerprint])
    assert.deepEqual(await sql("SELECT status FROM telltale_grp WHERE app = 'other' UNION ALL SELECT status FROM telltale_feedback WHERE app = 'other'"), [{ status: 'new' }, { status: 'new' }])
  })

  await t.test('a resolved group that gets a new event goes back to new; samples keep the 5 most recent', async () => {
    const p = await api(`/groups/${g404.fingerprint}`, { method: 'PATCH', body: { status: 'resolved', note: 'fixed' } })
    validateResponse(p, '/groups/{fingerprint}', 'patch'); assert.equal(p.body.status, 'resolved')
    for (let i = 0; i < 5; i++) await fetch(`${base}/api/v1/items/x${i}`, { headers: UA })
    await tt.flush()
    const again = (await api(`/groups/${g404.fingerprint}`)).body
    assert.equal(again.status, 'new'); assert.equal(again.note, 'regressed: fixed'); assert.equal(again.count, 8)
    assert.equal(again.samples.length, 5)
  })
})

dbTest('standalone router on MySQL: ?app= picks the app\'s rows; meta lists the apps', async (t) => {
  await resetDb()
  const store = new MysqlStore({ url: DB_URL })
  t.after(() => store.close())
  const router = createApiRouter({ store, logger: quiet(), readKey: RK, adminKey: AK, appsMeta: [{ app: 'a', repo: 'x/a' }, { app: 'b' }] })
  const api = apiClient((await listen(express().use('/', router), t)).base)
  assert.equal((await api('/proposals', { method: 'POST', body: draft({ app: 'a' }) })).status, 201)
  assert.equal((await api('/proposals?app=b', { method: 'POST', body: draft({ dedupe_key: 'z' }) })).status, 201)
  assert.deepEqual((await api('/proposals?app=a')).body.map((p) => p.dedupe_key), ['k1'])
  assert.deepEqual((await api('/queue?app=b')).body.map((x) => x.app), ['b'])
  const meta = (await api('/meta')).body
  assert.deepEqual(meta.apps.map((a) => a.app), ['a', 'b']); assert.equal(meta.apps[0].repo, 'x/a')
  assert.equal((await api('/health')).body.store, 'sql')
})
