'use strict'
// API v1 (SPEC 7, spec/openapi.yaml): whoami, meta, health, summary, usage, queue, groups, feedback, proposals, plus the console's static files at /admin/.
// createApiRouter() returns a plain (req, res, next) middleware. Mount it at {apiPrefix}/_telltale in an app, or at / on its own Express app.
// Keys: read key (GET only) and admin key (everything), both at least 16 characters. A caller without access, a method
// no route takes, and every call when there is no key and no authorize hook are passed on (next()), so the host answers
// as for a path it does not have.

const fs = require('node:fs')
const path = require('node:path')
const { fail, sendJson, readJson } = require('./http.js')
const { Authorizer } = require('./auth.js')
const images = require('./images.js') // images.js
const { KINDS, GROUP_STATUS, FEEDBACK_STATUS, PROPOSAL_STATUS, PROPOSAL_KINDS, USAGE_BY, Group, Feedback, Proposal, floorHour, ceilHour, localDate } = require('./records.js')

const API_VERSION = '3'
const TELLTALE_VERSION = '0.2.0' // written here because apps copy this folder without its package.json (scripts/bump-version.sh)
const BODY_LIMIT = 256 * 1024
const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon', '.txt': 'text/plain; charset=utf-8', '.map': 'application/json' }
// Console files: no sniffing, no inline or third-party script, no framing by another site.
const CONSOLE_HEADERS = {
  'X-Content-Type-Options': 'nosniff',
  'Content-Security-Policy': "default-src 'self'; img-src 'self' blob:; frame-ancestors 'self'", // blob: images.js
  'X-Frame-Options': 'SAMEORIGIN',
  'Referrer-Policy': 'no-referrer',
  'Cache-Control': 'no-cache',
}

function parseTs(v, dflt) {
  if (v === undefined || v === null || v === '') return dflt
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) throw fail(400, `bad timestamp: ${v}`)
  return d
}

const intParam = (v, dflt, min, max, name) => {
  if (v === null || v === undefined || v === '') return dflt
  if (!/^-?\d+$/.test(v)) throw fail(400, `${name} must be a whole number`)
  const n = parseInt(v, 10)
  if (n < min || n > max) throw fail(400, `${name} must be between ${min} and ${max}`)
  return n
}

const DAY = 86400e3

const FP_RE = /^[0-9a-f]{16}$/
const UUID_RE = /^[0-9a-fA-F-]{36}$/
const IDS = { '{fp}': FP_RE, '{id}': UUID_RE } // what the id in a path must look like, else 404

/**
 * opts: {store, readKey, adminKey, appsMeta: [{app, repo, repo_private, private_data, env}], defaultApp, logger,
 *        console: serve the console's files at /admin/ (default true; createTelltale passes its `console` setting, off by default),
 *        consoleDir: where they are (default: the vendored console/ next to this file),
 *        authorize: (req) => 'admin' | 'read' | null (or a promise): the host app's own login; used when the bearer is not a telltale key,
 *        entityResolver: (type, id) => label,
 *        hooks: {authorize, entityResolver} in place of those two, when the host may set them later (createTelltale passes its own),
 *        health: () => object (the capture side's /health answer; its `dropped` is also /summary's dropped_records),
 *        clientAddress: (req) => string (for the failed sign-in limit; default: the socket peer), maxAuthFailsPerMin (20),
 *        failures: a RateLimiter of refused calls per address, to share with the intake routes (createTelltale passes its own),
 *        images: serve the pictures sent with feedback notes (images.js, SPEC 11),
 *        backgroundRoutes: ["METHOD route", ...] that /usage leaves out unless asked (SPEC 7),
 *        retentionDays: how long events are kept (90), for /summary's events_since}
 * With `defaultApp` the API is pinned to that app: any other ?app= answers 404. Without it (a standalone server) ?app= picks the app.
 */
function createApiRouter(opts) {
  const { store, appsMeta = [], defaultApp = null } = opts
  const logger = opts.logger || console
  const hooks = opts.hooks || { authorize: opts.authorize || null, entityResolver: opts.entityResolver || null }
  const auth = new Authorizer({ readKey: opts.readKey, adminKey: opts.adminKey, hooks, address: opts.clientAddress, maxFailsPerMin: opts.maxAuthFailsPerMin, failures: opts.failures, logger })
  const consoleDir = opts.consoleDir || path.join(__dirname, 'console')
  const hasConsole = () => opts.console !== false && fs.existsSync(path.join(consoleDir, 'index.html'))

  async function appOf(named) {
    if (defaultApp) {
      if (named && named !== defaultApp) throw fail(404, 'not found')
      return defaultApp
    }
    if (named) return named
    let apps = await store.apps()
    if (!apps.length) apps = appsMeta.map((a) => a.app)
    if (apps.length === 1) return apps[0]
    throw fail(400, apps.length ? 'this store has more than one app; pass ?app=NAME' : 'no app named; pass ?app=NAME')
  }

  const metaOf = (name) => {
    const a = appsMeta.find((x) => x.app === name) || {}
    return { app: name, repo: a.repo || null, repo_private: !!a.repo_private, private_data: !!a.private_data, env: a.env || null }
  }

  function serveConsole(req, res, rel) {
    if (req.method !== 'GET' && req.method !== 'HEAD') return false
    if (!hasConsole()) return false
    if (rel === '') { res.statusCode = 302; res.setHeader('Location', `${req.baseUrl || ''}/admin/`); res.end(); return true }
    let name
    try { name = decodeURIComponent(rel.slice(1)) } catch { return false }
    if (name === '') name = 'index.html'
    // only a file directly inside the console folder, by its plain name (as in Python's api/router.py)
    if (/[/\\]/.test(name) || name.startsWith('.')) return false
    const file = path.join(consoleDir, name)
    let data
    try { data = fs.readFileSync(file) } catch { return false }
    res.statusCode = 200
    res.setHeader('Content-Type', MIME[path.extname(file).toLowerCase()] || 'application/octet-stream')
    res.setHeader('Content-Length', data.length)
    for (const [k, v] of Object.entries(CONSOLE_HEADERS)) res.setHeader(k, v)
    res.end(req.method === 'HEAD' ? undefined : data)
    return true
  }

  async function entitiesOf(samples) {
    const seen = new Set()
    const entities = []
    for (const e of samples) {
      if (!e.entity_type || e.entity_id === null || e.entity_id === undefined) continue
      const k = `${e.entity_type}\u0001${e.entity_id}`
      if (seen.has(k)) continue
      seen.add(k)
      let label = null
      try { label = await hooks.entityResolver(e.entity_type, e.entity_id) } catch { /* resolver failures are not fatal */ }
      entities.push({ type: e.entity_type, id: e.entity_id, label: label || null })
    }
    return entities
  }

  // What a handler reads from one call. Query parameters are parsed (and refused with 400) when a handler asks for them.
  function callOf(url, id, body, who, contact) {
    const q = url.searchParams
    const now = new Date()
    const oneOf = (name, allowed) => {
      const v = q.get(name) || undefined
      if (v && !allowed.includes(v)) throw fail(400, `bad ${name}`)
      return v
    }
    return {
      id, body, who, now, code: 200,
      contact, // who sent a note is shown only to an admin signed in through the app's own login, never to a key holder
      app: (fromBody) => appOf(q.get('app') || fromBody),
      get since() { return parseTs(q.get('since') || undefined, new Date(now - 7 * 24 * 3600e3)) },
      get sinceIfGiven() { return q.get('since') ? this.since : undefined },
      get page() { return { limit: intParam(q.get('limit'), 50, 1, 500, 'limit'), offset: intParam(q.get('offset'), 0, 0, 1e9, 'offset') } },
      status: (allowed) => oneOf('status', allowed),
      kind: (allowed) => oneOf('kind', allowed),
      anyStatus: () => q.get('status') || undefined,
      // GET /usage: the window in whole hours (since down, until up) and the checked options (SPEC 7)
      get usage() {
        const since = parseTs(q.get('since') || undefined, new Date(now - 30 * DAY))
        const until = parseTs(q.get('until') || undefined, now)
        if (since >= until) throw fail(400, 'since must be before until')
        const span = until - since
        const bucket = oneOf('bucket', ['hour', 'day']) || (span <= 7 * DAY ? 'hour' : 'day')
        if (bucket === 'hour' && span > 31 * DAY) throw fail(400, 'bucket=hour covers at most 31 days')
        const tz = q.get('tz') || 'UTC'
        try { localDate(tz) } catch { throw fail(400, `unknown time zone: ${tz}`) }
        return { since: floorHour(since), until: ceilHour(until), bucket, tz, by: oneOf('by', USAGE_BY) || 'surface', background: oneOf('background', ['exclude', 'include']) || 'exclude' }
      },
    }
  }

  // [method, path, handler(call)]. A handler returns the answer's body; nothing means 404.
  const ROUTES = [
    ['GET', '/whoami', (c) => ({ access: c.who.access, via: c.who.via })],
    ['GET', '/meta', async () => {
      const m = await store.meta()
      const names = defaultApp ? [defaultApp] : [...new Set([...appsMeta.map((a) => a.app), ...m.apps])].sort()
      const apps = names.map((n) => ({ ...metaOf(n), oldest_hour: (m.oldest_hours || {})[n] || null }))
      return { api_version: API_VERSION, schema_version: m.schema_version, telltale_version: TELLTALE_VERSION, apps, console: hasConsole() }
    }],
    ['GET', '/health', async () => (opts.health ? opts.health() : { ...(await store.health()), buffered: 0, dropped: 0, suppressed: 0 })],
    ['GET', '/summary', async (c) => {
      const out = await store.summary({ app: await c.app(), since: c.since, until: c.now, retentionDays: opts.retentionDays })
      if (opts.health) out.dropped_records = opts.health().dropped
      return out
    }],
    ['GET', '/usage', async (c) => store.usage({ app: await c.app(), ...c.usage, backgroundRoutes: opts.backgroundRoutes || [] })],
    ['GET', '/queue', async (c) => store.queue({ app: await c.app(), status: c.anyStatus() || 'open', since: c.sinceIfGiven, ...c.page })],
    ['GET', '/groups', async (c) => store.groups.list({ status: c.status(GROUP_STATUS), kind: c.kind(KINDS), app: await c.app(), since: c.since, until: c.now, ...c.page })],
    ['GET', '/groups/{fp}', async (c) => {
      const g = await store.groups.get(c.id, { app: await c.app() })
      if (g && hooks.entityResolver) g.entities = await entitiesOf(g.samples)
      return g
    }],
    ['PATCH', '/groups/{fp}', async (c) => store.groups.update(c.id, Group.checkPatch(c.body), { app: await c.app() })],
    ['GET', '/feedback', async (c) => store.feedback.list({ status: c.status(FEEDBACK_STATUS), app: await c.app(), since: c.since, contact: c.contact, ...c.page })],
    ['GET', '/feedback/{id}', async (c) => store.feedback.get(c.id, { app: await c.app(), contact: c.contact })],
    ['PATCH', '/feedback/{id}', async (c) => store.feedback.update(c.id, Feedback.checkPatch(c.body), { app: await c.app(), contact: c.contact })],
    ['GET', '/proposals', async (c) => store.proposals.list({ status: c.status(PROPOSAL_STATUS), kind: c.kind(PROPOSAL_KINDS), app: await c.app(), since: c.sinceIfGiven, ...c.page })],
    ['GET', '/proposals/{id}', async (c) => store.proposals.get(c.id, { app: await c.app() })],
    ['POST', '/proposals', async (c) => {
      const data = Proposal.check(c.body)
      const [proposal, created] = await store.proposals.upsert(data, { app: await c.app(typeof c.body.app === 'string' ? c.body.app : undefined) })
      if (created) c.code = 201
      return proposal
    }],
    ['PATCH', '/proposals/{id}', async (c) => store.proposals.update(c.id, Proposal.checkPatch(c.body), { app: await c.app() })],
  ].map(([method, pattern, run]) => {
    const [idName] = /\{\w+\}/.exec(pattern) || []
    return { method, re: new RegExp(`^${pattern.replace(/\{\w+\}/, '([^/]+)')}$`), idRe: IDS[idName], run }
  })

  async function handle(req, res, next) {
    const url = new URL(req.url, 'http://x')
    const p = url.pathname.replace(/\/+$/, '') || '/'
    if (p === '/admin' || p.startsWith('/admin/')) {
      if (serveConsole(req, res, url.pathname === '/admin' ? '' : url.pathname.slice('/admin'.length))) return
      return next()
    }
    try {
      if (opts.images && await images.serve(req, res, p, url, { store, auth, appOf })) return // images.js
    } catch (err) {
      if (err.hidden) return next()
      throw err
    }
    // a method no route takes is passed on too: a 405 would say the path is real
    const hit = ROUTES.map((r) => ({ r, m: r.re.exec(p) })).find((x) => x.m && x.r.method === req.method)
    if (!hit) return next()
    const { r: route, m: [, id] } = hit

    try {
      const write = route.method !== 'GET'
      const who = write ? await auth.requireWrite(req) : await auth.requireRead(req)
      const body = write ? await readJson(req, BODY_LIMIT) : null
      if (route.idRe && !route.idRe.test(id)) throw fail(404, 'not found')
      const call = callOf(url, id, body, who, await auth.isSignedInAdmin(req))
      const out = await route.run(call)
      if (!out) throw fail(404, 'not found')
      return sendJson(res, call.code, out)
    } catch (err) {
      if (err.hidden) return next()
      if (!err.status) throw err
      return sendJson(res, err.status, { detail: err.message })
    }
  }

  return (req, res, next) => {
    handle(req, res, next).catch((err) => {
      try { logger.warn(`telltale api error: ${err && err.message}`) } catch { /* ignore */ }
      sendJson(res, 500, { detail: 'internal error' })
    })
  }
}

module.exports = { createApiRouter }
