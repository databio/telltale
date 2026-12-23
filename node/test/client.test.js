'use strict'
// The real client core (js/telltale-core.js) against a real server, so the two agree on field names and headers.
const test = require('node:test')
const assert = require('node:assert/strict')
const { startApp } = require('./helpers.js')

test('what the client core sends is what the server stores', async (t) => {
  const { tt, store, base } = await startApp(t)
  const core = await import('../../js/telltale-core.js')
  core.init({ endpoint: base + '/api/v1', release: 'r7', client: 'demo-app', session: 'sess-1' })
  core.report('render_crash', { message: 'failed for jane@example.org', route: '/projects/{id}', detail: core.errDetail(new TypeError('x')) })
  core.flush()
  for (let i = 0; i < 100 && !(await tt.flush(), store.events.length); i++) await new Promise((r) => setTimeout(r, 10)) // flush() does not say when it is done
  const answer = await core.sendFeedback({ text: 'mail me at jane@example.org', category: 'bug', contact: 'jane@example.org', page: '/projects/{id}', entity_type: 'project', entity_id: '7' })
  await tt.flush()

  const e = store.events[0]
  assert.equal(store.events.length, 1)
  assert.deepEqual([e.kind, e.code, e.surface, e.route, e.message, e.session, e.release], ['client_error', 'render_crash', 'ui', '/projects/{id}', 'failed for [email]', 'sess-1', 'r7'])
  assert.equal(e.detail.exception_type, 'TypeError')
  assert.match(e.detail.top_frame, /^client\.test\.js:/)
  assert.deepEqual([e.client.type, e.client.name], ['own_client', 'demo-app'])

  const f = store.feedback[0]
  assert.equal(answer.id, f.id)
  assert.deepEqual([f.text_scrubbed, f.category, f.contact, f.page, f.entity_type, f.entity_id], ['mail me at [email]', 'bug', 'jane@example.org', '/projects/{id}', 'project', '7'])
  assert.equal(f.client.name, 'demo-app')
  assert.equal(f.last_error, e.fingerprint) // the session ties the note to the error before it
})
