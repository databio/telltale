'use strict'
// The host app's own login (the authorize hook) next to telltale keys: who gets in, who sees a sender's contact,
// and the same-origin rule for writes made with the app's login. All on an in-memory store.
const assert = require('node:assert/strict')
const express = require('express')
const test = require('node:test')
const { createApiRouter } = require('../telltale')
const { RK, AK, MemoryApiStore, quiet, listen, startApp, apiClient, assertLooksUnknown, makeFeedback } = require('./helpers.js')

const P = { dedupe_key: 'k', title: 't', kind: 'bug', severity: 'low' }

test('authorize hook on the API router', async (t) => {
  const store = new MemoryApiStore()
  const logger = quiet()
  const seen = []
  const authorize = async (req) => {
    const h = req.headers.authorization
    seen.push(h)
    if (h === 'Bearer app-admin') return 'admin'
    if (h === 'Bearer app-read') return 'read'
    if (h === 'Bearer boom') throw new Error('db down')
    if (req.headers.cookie === 'user=admin') return 'admin'
    return null
  }
  const app = express().use(express.json()).use(createApiRouter({ store, readKey: RK, adminKey: AK, defaultApp: 'demo', authorize, logger }))
  const { base } = await listen(app, t, store)
  const api = apiClient(base)
  const note = makeFeedback({ contact: 'ann@x.org' })
  await store.writeBatch({ feedback: [note] })

  await t.test('a telltale key is used as that key and never reaches the hook', async () => {
    assert.deepEqual((await api('/whoami', { key: AK })).body, { access: 'admin', via: 'key' })
    assert.deepEqual((await api('/whoami', { key: RK })).body, { access: 'read', via: 'key' })
    assert.deepEqual(seen, [])
  })

  await t.test('any other credential goes to the hook: the app\'s own bearer or a cookie', async () => {
    assert.deepEqual((await api('/whoami', { key: 'app-admin' })).body, { access: 'admin', via: 'app' })
    assert.deepEqual((await api('/whoami', { key: 'app-read' })).body, { access: 'read', via: 'app' })
    assert.deepEqual((await api('/whoami', { key: null, headers: { cookie: 'user=admin' } })).body, { access: 'admin', via: 'app' })
    assert.equal((await api('/whoami', { key: 'unknown' })).status, 404)
    assert.equal((await api('/whoami', { key: null })).status, 404)
  })

  await t.test('writes need admin: read from the hook gets 403', async () => {
    assert.equal((await api('/proposals', { key: 'app-read', method: 'POST', body: P })).status, 403)
    assert.equal((await api('/proposals', { key: 'app-admin', method: 'POST', body: P })).status, 201)
    assert.equal((await api('/meta', { key: 'app-read' })).status, 200)
  })

  await t.test('a hook that throws counts as no access and is logged once', async () => {
    assert.equal((await api('/meta', { key: 'boom' })).status, 404)
    assert.equal((await api('/meta', { key: 'boom' })).status, 404)
    assert.equal(logger.logs.filter((m) => /authorize hook/.test(m)).length, 1)
    assert.equal((await api('/meta', { key: AK })).status, 200)
  })

  await t.test('who sent a note is shown to an admin signed in through the app, never to a key holder or a reader', async () => {
    const contactSeenBy = async (key) => {
      const one = (await api(`/feedback/${note.id}`, { key })).body
      const list = (await api('/feedback', { key })).body[0]
      assert.deepEqual('contact' in one, 'contact' in list)
      return one.contact
    }
    assert.equal(await contactSeenBy('app-admin'), 'ann@x.org')
    assert.equal(await contactSeenBy('app-read'), undefined)
    assert.equal(await contactSeenBy(AK), undefined)
    assert.equal(await contactSeenBy(RK), undefined)
    assert.equal((await api(`/feedback/${note.id}`, { key: 'app-admin' })).body.text, undefined) // there is no `text` key
  })

  await t.test('a write made with the app\'s login must come from the same origin; a key holder is not bound by it', async () => {
    const patch = (o) => api(`/feedback/${note.id}`, { method: 'PATCH', body: { note: 'n' }, ...o }).then((r) => r.status)
    const cookie = { cookie: 'user=admin' }
    assert.equal(await patch({ key: null, headers: { ...cookie, origin: 'https://other.example' } }), 403)
    assert.equal(await patch({ key: null, headers: { ...cookie, origin: base } }), 200)
    assert.equal(await patch({ key: null, headers: cookie }), 200) // no Origin header: not a browser cross-site request
    assert.equal(await patch({ key: AK, headers: { origin: 'https://other.example' } }), 200)
  })
})

test('the app login set on tt, with no keys at all', async (t) => {
  await t.test('tt.authorize = fn works after install; before it the API is not there (the host\'s 404)', async (t2) => {
    const { tt, base } = await startApp(t2, { readKey: null, adminKey: null })
    const api = apiClient(base, '/api/v1/_telltale')
    await assertLooksUnknown(base, await api('/whoami', { key: 'app-admin' }), 'GET', '/api/v1/_telltale/whoami')
    tt.authorize = (req) => (req.headers.authorization === 'Bearer app-admin' ? 'admin' : null)
    assert.deepEqual((await api('/whoami', { key: 'app-admin' })).body, { access: 'admin', via: 'app' })
    assert.equal((await api('/whoami', { key: 'x' })).status, 404)
  })

  await t.test('createTelltale({authorize}) does the same', async (t2) => {
    const { base } = await startApp(t2, { readKey: null, adminKey: null, authorize: () => 'read' })
    assert.deepEqual((await apiClient(base, '/api/v1/_telltale')('/whoami', { key: 'anything' })).body, { access: 'read', via: 'app' })
  })
})
