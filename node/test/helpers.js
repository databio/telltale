'use strict'
// Shared test setup: in-memory stores, a small Express app and an API client. Nothing here needs a database
// (the MySQL setup is test/integration/setup.js).
const fs = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const test = require('node:test')
const express = require('express')
const Ajv2020 = require('ajv/dist/2020')
const YAML = require('yaml')
const { createTelltale } = require('../telltale')
const { Feedback, Proposal, toDb } = require('../telltale/records.js')

const RK = 'rk-0123456789abcdef'
const AK = 'ak-0123456789abcdef'

// API answers are checked against spec/openapi.yaml and the data-model schema it points to
// (the same two files, resolved the same way, as spec/conformance/suite/schemas.py).
const SPEC = path.join(__dirname, '../../spec')
const BASE = 'https://telltale.invalid/spec/'
const openapi = YAML.parse(fs.readFileSync(path.join(SPEC, 'openapi.yaml'), 'utf8'))
const { $id, ...dataModel } = JSON.parse(fs.readFileSync(path.join(SPEC, 'data-model.schema.json'), 'utf8')) // no $id, so relative refs resolve against the file name
const ajv = new Ajv2020({ strict: false, allErrors: true, validateSchema: false, validateFormats: false })
ajv.addSchema(openapi, `${BASE}openapi.yaml`)
ajv.addSchema(dataModel, `${BASE}data-model.schema.json`)
const pointer = (...parts) => parts.map((p) => `/${encodeURIComponent(String(p).replace(/~/g, '~0').replace(/\//g, '~1'))}`).join('')
function check(ref, data, what) {
  const v = ajv.compile({ $ref: BASE + ref })
  if (!v(data)) throw new Error(`${what}: ${ajv.errorsText(v.errors)}\n${JSON.stringify(data).slice(0, 600)}`)
}

/** Assert `data` matches components.schemas.<name> in openapi.yaml. */
const validate = (name, data) => check(`openapi.yaml#${pointer('components', 'schemas', name)}`, data, name)

/** Assert an API answer {status, body} matches what openapi.yaml documents for that path, method and status. */
function validateResponse(r, apiPath, method = 'get') {
  const what = `${method.toUpperCase()} ${apiPath} ${r.status}`
  const listed = openapi.paths[apiPath][method].responses[String(r.status)]
  if (!listed) throw new Error(`${what}: openapi.yaml does not list this status`)
  const at = listed.$ref ? ['components', 'responses', listed.$ref.split('/').pop()] : ['paths', apiPath, method, 'responses', r.status]
  check(`openapi.yaml#${pointer(...at, 'content', 'application/json', 'schema')}`, r.body, what)
}

/** A store that keeps batches in memory. `fail` makes writes throw: true (an outage) or 'data' (the database refuses the rows). */
class MemoryStore {
  constructor() { this.name = 'memory'; this.batches = []; this.fail = false }
  async writeBatch(b) {
    if (this.fail) throw Object.assign(new Error('boom'), { badData: this.fail === 'data' })
    this.batches.push(b)
  }
  async prune() { return 0 }
  async close() {}
  get events() { return this.batches.flatMap((b) => b.events || []) }
  get rollups() { return this.batches.flatMap((b) => b.rollups || []) }
  get feedback() { return this.batches.flatMap((b) => b.feedback || []) }
}

/**
 * A MemoryStore that also serves the reads the API router makes, for tests of the router itself (keys, the app's
 * login, app pinning). It covers feedback, creating proposals, meta, health and the summary counts (over everything
 * held, whatever the time window). It has no groups, no queue and no proposal reads: those are SQL, tested in test/integration.
 */
class MemoryApiStore extends MemoryStore {
  patches = new Map() // feedback id -> what PATCH calls changed
  proposalRows = []
  groups = {} // no group reads here
  notes(app, contact) { // stored notes as the API shows them (Feedback.fromRow: contact only when asked)
    return this.batches.flatMap((b) => b.feedback || []).filter((f) => !app || f.app === app).map((f) => Feedback.fromRow(
      { status: 'new', external_ref: null, note: null, ...f, ...this.patches.get(f.id), ts: toDb(f.ts), client_type: f.client.type, client_name: f.client.name, client_version: f.client.version }, contact))
  }
  feedback = {
    list: async ({ app, since, status, contact, limit = 50, offset = 0 }) => this.notes(app, contact)
      .filter((f) => new Date(f.ts) >= since && (!status || f.status === status)).sort((a, b) => b.ts.localeCompare(a.ts)).slice(offset, offset + limit),
    get: async (id, { app, contact } = {}) => this.notes(app, contact).find((f) => f.id === id) || null,
    update: async (id, patch, o) => {
      if (await this.feedback.get(id, o)) this.patches.set(id, { ...this.patches.get(id), ...patch })
      return this.feedback.get(id, o)
    },
  }
  proposals = {
    upsert: async (data, { app }) => {
      const cur = this.proposalRows.find((p) => p.app === app && p.dedupe_key === data.dedupe_key)
      if (cur) return [Object.assign(cur, Proposal.fold(cur, data)), false]
      this.proposalRows.push({ external_ref: null, ...Proposal.create(app, data) })
      return [this.proposalRows.at(-1), true]
    },
  }
  async apps() { return [...new Set([...this.events, ...this.rollups, ...this.notes(), ...this.proposalRows].map((r) => r.app))].sort() }
  async meta() { return { schema_version: 5, apps: await this.apps() } }
  async health() { return { ok: true, store: this.name } }
  async summary({ app, since, until }) {
    const mine = (rows) => rows.filter((r) => !app || r.app === app)
    const tally = (rows, key, add) => rows.reduce((out, r) => ({ ...out, [r[key]]: add(out[r[key]], r) }), {})
    const status = (rows) => ({ new: rows.filter((r) => r.status === 'new').length, total: rows.length })
    return {
      app: app || null, since: since.toISOString(), until: until.toISOString(), events_since: since.toISOString(), requests: mine(this.rollups).reduce((n, r) => n + r.count, 0),
      errors_by_kind: tally(mine(this.events), 'kind', (n = 0) => n + 1),
      by_client_type: tally(mine(this.rollups), 'client_type', (c = { requests: 0, errors: 0 }, r) => ({ requests: c.requests + r.count, errors: c.errors + r.error_count })),
      top_groups: [], feedback: status(this.notes(app)), proposals: status(mine(this.proposalRows)), dropped_records: 0,
    }
  }
}

const quiet = () => { const logs = []; return { logs, warn: (m) => logs.push(m) } }

/**
 * A host app with telltale installed and a few routes. Defaults to a MemoryStore (returned as `store`). Intake is open
 * (openIntake: true) unless a test says otherwise, since most tests are about what happens after the caller is let in.
 */
function buildApp(opts = {}) {
  const store = opts.store || new MemoryStore()
  const tt = createTelltale({ app: 'demo', env: 'test', apiPrefix: '/api/v1', secret: 's3', readKey: RK, adminKey: AK, slowMs: 3000, flushSeconds: 3600, openIntake: true, ...opts, store })
  const app = express()
  tt.install(app)
  app.use(express.json())
  app.get('/api/v1/ok', (req, res) => res.json({ ok: true }))
  app.all('/api/v1/any', (req, res) => res.status(404).json({ detail: 'nope' }))
  app.get('/api/v1/items/:id', (req, res) => res.status(404).json({ detail: 'nope' }))
  app.get('/api/v1/boom', () => { throw new TypeError('kaboom for jane@example.org') })
  app.get('/api/v1/search', (req, res) => { tt.deadEnd(req, 'search_empty', { detail: { query_len: 5, result_count: 0, secret_key: 'x' }, entity: ['project', 7] }); res.json([]) })
  app.get('/api/v1/slow', (req, res) => setTimeout(() => res.json({}), 30))
  const r = express.Router()
  r.get('/:namespace/:project', (req, res) => res.status(422).json({ detail: 'bad' }))
  r.get('/:namespace', () => { throw new Error('db down') })
  app.use('/api/v1/projects', r)
  app.use(tt.errorHandler())
  // Host-style error handler (the app's own), must still decide the response.
  app.use((err, req, res, next) => res.status(500).json({ error: 'app handler' }))
  return { tt, app, store }
}

/** Listen on a free port. With a test context `t`, the server (and `closers`, e.g. tt or a store) close when the test ends, pass or fail. */
function listen(app, t, ...closers) {
  return new Promise((resolve) => {
    const server = http.createServer(app).listen(0, '127.0.0.1', () => resolve({ server, base: `http://127.0.0.1:${server.address().port}` }))
    if (t) t.after(async () => { server.close(); server.closeAllConnections(); for (const c of closers) await c.close() })
  })
}

/** buildApp + listen: {tt, app, store, base}, closed when the test ends. */
async function startApp(t, opts) {
  const built = buildApp(opts)
  const { base } = await listen(built.app, t, built.tt)
  return { ...built, base }
}

/**
 * api(path, {key, method, body, headers}) -> {status, body, headers}. `key` defaults to the admin key; null sends none.
 * A body is sent as JSON.
 */
function apiClient(base, prefix = '') {
  return async (p, { key = AK, method = 'GET', body, headers = {} } = {}) => {
    const r = await fetch(`${base}${prefix}${p}`, {
      method, redirect: 'manual',
      headers: { ...(key ? { authorization: `Bearer ${key}` } : {}), ...(body !== undefined ? { 'content-type': 'application/json' } : {}), ...headers },
      body: body === undefined ? undefined : typeof body === 'string' ? body : JSON.stringify(body),
    })
    const text = await r.text()
    let json = null
    try { json = JSON.parse(text) } catch { /* not json */ }
    return { status: r.status, body: json, text, headers: r.headers }
  }
}

/**
 * Assert that `r` (a fetch Response or an apiClient answer) for `method path` is what the host app gives for the same
 * request to a path it does not have (`init`: the request's headers and body, sent again there): the same status (a 404,
 * unless the host's own middleware answers first), type and body, with each request's own path masked (Express's default page names it), and no header that asks for a
 * key or names telltale. So a caller without access learns nothing from it.
 */
async function assertLooksUnknown(base, r, method, path, init = {}) {
  const assert = require('node:assert/strict')
  const unknown = '/api/v1/no-such-thing'
  const probe = await fetch(base + unknown, { ...init, method, redirect: 'manual' })
  const text = typeof r.text === 'function' ? await r.text() : r.text
  const mask = (s, p) => s.split(p).join('<path>')
  const what = `${method} ${path}`
  assert.deepEqual([r.status, r.headers.get('content-type'), mask(text, path)], [probe.status, probe.headers.get('content-type'), mask(await probe.text(), unknown)], what)
  assert.equal(r.headers.get('www-authenticate'), null, what)
  for (const [k, v] of r.headers) assert.doesNotMatch(`${k}: ${v}`, /telltale/i, what)
}

/** One stored event, as the capture side builds it. */
function makeEvent(over = {}) {
  return {
    id: require('node:crypto').randomUUID(), app: 'demo', env: 'test', ts: new Date().toISOString(), kind: 'request_error', code: 'http_404', surface: 'api',
    method: 'GET', route: '/a', status: 404, duration_ms: 1, client: { type: 'script', name: null, version: null }, actor: null, authenticated: false,
    message: null, detail: {}, entity_type: null, entity_id: null, release: null, request_id: null, session: null, fingerprint: 'abcdef0123456789', ...over,
  }
}

/** One stored feedback note. */
function makeFeedback(over = {}) {
  return {
    id: require('node:crypto').randomUUID(), app: 'demo', env: 'test', ts: new Date().toISOString(), text_scrubbed: 'hi', category: null, surface: 'ui',
    page: null, client: { type: 'browser', name: null, version: null }, actor: null, authenticated: false, contact: null, last_error: null, release: null,
    entity_type: null, entity_id: null, ...over,
  }
}

module.exports = { RK, AK, validate, validateResponse, MemoryStore, MemoryApiStore, quiet, buildApp, listen, startApp, apiClient, assertLooksUnknown, makeEvent, makeFeedback }
