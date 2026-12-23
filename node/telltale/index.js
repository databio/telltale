'use strict'
// telltale for Node/Express (SPEC 3.2). CommonJS, Node 22. Vendored byte for byte; never edit in a host app.

const crypto = require('node:crypto')
const { scrub, maskValues } = require('./scrub.js')
const { classify, surfaceFor } = require('./classify.js')
const { createApiRouter } = require('./readapi.js')
const { fail } = require('./http.js')
const { RateLimiter, minuteWarner, Limits } = require('./limits.js')
const { Buffer } = require('./buffer.js')
const { Contexts, LastErrors, identOrNull } = require('./context.js')
const { IntakeGate, intakeHandlers, OWN, FEEDBACK_THANKS } = require('./intake.js')
const { KINDS, SURFACES, CATEGORIES, DETAIL_KEYS, requestMethod, fit, entityOf, Rollup } = require('./records.js')

const FEEDBACK_SIGN_IN = 'Sign in to send feedback.' // what the MCP tool tells a caller who may not send (SPEC 6.1); names nothing of telltale
const MCP_FEEDBACK_DESCRIPTION = 'Tell the maintainers about a problem, a missing feature, or a confusing result. Use this when a tool did not do what you needed.'

const bool = (v, d) => (v === undefined || v === null || v === '' ? d : ['1', 'true', 'yes', 'on'].includes(String(v).toLowerCase()))
const num = (v, d) => (v === undefined || v === null || v === '' || Number.isNaN(Number(v)) ? d : Number(v))
const ENTITY_TYPE_RE = /^[A-Za-z][A-Za-z0-9_.:-]{0,63}$/
const or = (v, dflt) => (v !== undefined ? v : dflt)

function pathString(p) {
  return typeof p === 'string' ? p : Array.isArray(p) ? String(p[0]) : p instanceof RegExp ? p.source : String(p)
}

function normalizeRoute(s) {
  s = s.replace(/:([A-Za-z0-9_]+)(\([^)]*\))?\??/g, '{$1}')
  if (s.length > 1 && s.endsWith('/')) s = s.slice(0, -1)
  return s || '/'
}

// Express resets req.baseUrl when an error leaves a nested router, so by res 'finish' the prefix is
// gone. Record baseUrl + route.path at the moment a route dispatches (patched once, see install()).
function patchRouteDispatch() {
  if (patchRouteDispatch.done) return
  patchRouteDispatch.done = true
  const path = require('node:path')
  let expressDir
  try { expressDir = path.dirname(require.resolve('express/package.json')) } catch { return }
  for (const mod of ['router/lib/route', './lib/router/route']) {
    let Route
    try { Route = require(require.resolve(mod, { paths: [expressDir] })) } catch { continue }
    if (!Route || !Route.prototype || typeof Route.prototype.dispatch !== 'function' || Route.prototype.dispatch._tt) continue
    const orig = Route.prototype.dispatch
    const dispatch = function (req, res, done) {
      try { req._tt = req._tt || {}; req._tt.routeRaw = (req.baseUrl || '') + pathString(this.path) } catch { /* never break routing */ }
      return orig.call(this, req, res, done)
    }
    dispatch._tt = true
    Route.prototype.dispatch = dispatch
  }
}

// The route `path` was headed for, by walking the app's router stack as Express matches it: a route counts only
// if it takes the method (HEAD as GET); a mounted router is searched with its matched part moved to the prefix;
// plain middleware is skipped, and so are telltale's own routes for a request they handed back (`skipOwn`).
// Express 5 keeps the router at app.router, Express 4 at app._router (its app.router throws, so _router goes first).
// Null when nothing matches, or on any surprise: it must never break a request.
function wouldMatch(app, method, path, skipOwn = false) {
  try {
    const router = app._router || app.router
    return walkStack(router && router.stack, method, path, '', skipOwn)
  } catch { return null }
}

const isOwn = (route) => Array.isArray(route.stack) && route.stack.some((l) => l && l.handle && l.handle[OWN])

function walkStack(stack, method, path, prefix, skipOwn) {
  if (!Array.isArray(stack)) return null
  for (const layer of stack) {
    if (!layer || typeof layer.match !== 'function' || !layer.match(path)) continue
    if (layer.route) {
      if (skipOwn && isOwn(layer.route)) continue
      if (handlesMethod(layer.route, method)) return prefix + pathString(layer.route.path)
    } else if (layer.handle && Array.isArray(layer.handle.stack)) {
      const part = layer.path || '' // the matched part, which Express moves to req.baseUrl
      let rest = path.slice(part.length)
      if (rest[0] !== '/') rest = '/' + rest
      const found = walkStack(layer.handle.stack, method, rest, prefix + part.replace(/\/$/, ''), skipOwn)
      if (found !== null) return found
    }
  }
  return null
}

function handlesMethod(route, method) {
  const fn = route._handlesMethod || route._handles_method // Express 5 (the router package), Express 4
  if (typeof fn !== 'function') return false
  return !!fn.call(route, method) || (method === 'HEAD' && !!fn.call(route, 'GET'))
}

// The route pattern of a request. A request that failed (status 400 or more) before any route ran, say in a
// sign-in middleware, gets the route it was headed for, and req._tt.beforeRoute is set.
function routePattern(req, app, status) {
  const t = req._tt || {}
  if (t.routeRaw) return normalizeRoute(t.routeRaw)
  if (req.route && req.route.path !== undefined && !t.handedBack) return normalizeRoute((req.baseUrl || '') + pathString(req.route.path))
  if (app && status >= 400) {
    const raw = wouldMatch(app, req.method, String(req.originalUrl || req.url || '').split('?')[0], !!t.handedBack)
    if (raw !== null) {
      req._tt = req._tt || {}
      req._tt.beforeRoute = true
      return normalizeRoute(raw)
    }
  }
  return '<unmatched>'
}

// An error's type for grouping. A constant-like `code` (mysql2's ER_BAD_FIELD_ERROR, ECONNREFUSED) joins the
// name, so different causes make different groups. Never the message.
const ERROR_CODE_RE = /^[A-Z][A-Z0-9_]{2,39}$/
function errorType(err) {
  const name = String(err.name || (err.constructor && err.constructor.name) || 'Error').slice(0, 100)
  return typeof err.code === 'string' && ERROR_CODE_RE.test(err.code) ? `${name} (${err.code})` : name
}

function topFrame(err) {
  const lines = String((err && err.stack) || '').split('\n')
  for (const l of lines) {
    const m = /^\s*at (?:async )?(?:(.+?) \()?(.*?):\d+:\d+\)?$/.exec(l)
    if (!m || /node_modules|node:internal|^node:/.test(m[2])) continue
    const mod = m[2].split(/[\\/]/).pop().replace(/\.[cm]?[jt]sx?$/, '')
    const fn = (m[1] || '<anonymous>').split('.').pop()
    return `${mod}:${fn}`
  }
  return null
}

function configFromEnv(o = {}, env = process.env) {
  const c = {
    app: o.app,
    env: o.env || env.TELLTALE_ENV || 'local',
    apiPrefix: (o.apiPrefix !== undefined ? o.apiPrefix : env.TELLTALE_API_PREFIX || '').replace(/\/$/, ''),
    release: o.release || env.TELLTALE_RELEASE || null,
    enabled: o.enabled !== undefined ? o.enabled : bool(env.TELLTALE_ENABLED, true),
    store: o.store && typeof o.store === 'object' ? o.store : null,
    dbUrl: o.dbUrl || env.TELLTALE_DB_URL || null,
    readKey: o.readKey || env.TELLTALE_READ_KEY || null,
    adminKey: o.adminKey || env.TELLTALE_ADMIN_KEY || null,
    repo: o.repo || env.TELLTALE_REPO || null,
    repoPrivate: o.repoPrivate !== undefined ? o.repoPrivate : bool(env.TELLTALE_REPO_PRIVATE, false),
    secret: o.secret || env.TELLTALE_SECRET || null,
    slowMs: num(o.slowMs, num(env.TELLTALE_SLOW_MS, 3000)),
    flushSeconds: num(o.flushSeconds, num(env.TELLTALE_FLUSH_SECONDS, 5)),
    bufferMax: num(o.bufferMax, num(env.TELLTALE_BUFFER_MAX, 10000)),
    proxyHops: Math.max(0, Math.floor(num(o.proxyHops, num(env.TELLTALE_PROXY_HOPS, 0)))), // 0 = socket peer
    trustCf: o.trustCf !== undefined ? o.trustCf : bool(env.TELLTALE_TRUST_CF, false),
    maxEventsPerFpMin: num(o.maxEventsPerFpMin, num(env.TELLTALE_MAX_EVENTS_PER_FP_MIN, 60)),
    maxEventsPerDay: num(o.maxEventsPerDay, num(env.TELLTALE_MAX_EVENTS_PER_DAY, 5000)), // stored events of each kind a day (SPEC 3.1)
    maxFeedbackPerDay: num(o.maxFeedbackPerDay, num(env.TELLTALE_MAX_FEEDBACK_PER_DAY, 200)), // feedback notes a day (signed-out senders together get a fifth), then 429
    maxRollupKeysPerMin: num(o.maxRollupKeysPerMin, num(env.TELLTALE_MAX_ROLLUP_KEYS_PER_MIN, 500)), // rollup rows a minute, then <overflow>
    retentionDays: num(o.retentionDays, num(env.TELLTALE_RETENTION_DAYS, 90)),
    archiveDays: num(o.archiveDays, num(env.TELLTALE_ARCHIVE_DAYS, 0)), // hour rows (usage over time); 0 keeps them forever
    // "METHOD route" of polls and other traffic that is not use; /usage leaves them out unless asked (SPEC 7)
    backgroundRoutes: o.backgroundRoutes || String(env.TELLTALE_BACKGROUND_ROUTES || '').split(',').map((x) => x.trim()).filter(Boolean),
    maxAuthFailsPerMin: num(o.maxAuthFailsPerMin, 20), // failed API sign-ins per address before 429
    privateData: o.privateData !== undefined ? o.privateData : bool(env.TELLTALE_PRIVATE_DATA, false),
    anonContact: o.anonContact !== undefined ? o.anonContact : bool(env.TELLTALE_ANON_CONTACT, true), // false: drop the contact a signed-out sender typed
    openIntake: o.openIntake !== undefined ? !!o.openIntake : bool(env.TELLTALE_OPEN_INTAKE, false), // true: anyone may send feedback and error reports (SPEC 6.1)
    console: o.console !== undefined ? !!o.console : bool(env.TELLTALE_CONSOLE, false), // true: serve the standalone console at {api}/_telltale/admin/
    images: o.images !== undefined ? !!o.images : bool(env.TELLTALE_IMAGES, false), // images.js: one picture with each feedback note (SPEC 11)
    imagesMaxMb: num(o.imagesMaxMb, num(env.TELLTALE_IMAGES_MAX_MB, 500)), // images.js: past this, an app's oldest pictures are deleted
    mcpPath: o.mcpPath !== undefined ? o.mcpPath : '/mcp',
    ownClients: o.ownClients || [], // User-Agent prefixes of the app's own clients, e.g. 'myapp-cli/'
    allowedOrigins: o.allowedOrigins || [],
    extraScrub: o.extraScrub || [],
    detailKeys: o.detailKeys || [],
    logger: o.logger || console,
  }
  if (!c.app) throw new Error('telltale: app is required')
  if (c.archiveDays && c.archiveDays < c.retentionDays) throw new Error('telltale: archiveDays (TELLTALE_ARCHIVE_DAYS) must be 0 or at least retentionDays')
  return c
}

// The host's own functions, apart from the settings. Each is read when it is needed, so one set later is used.
const hooksFrom = (o) => ({
  classify: o.classifyHook || null,
  entityResolver: o.entityResolver || null,
  authorize: o.authorize || null, // (req) => 'admin' | 'read' | null (or a promise): the app's own login for the API
  userId: o.userId || null,
  isAuthenticated: o.isAuthenticated || null,
  intake: o.intakeHook || null, // (req, kind) => boolean (or a promise); kind 'feedback' or 'client': who may send (SPEC 6.1)
})

function createTelltale(options = {}) {
  const cfg = configFromEnv(options)
  const hooks = hooksFrom(options)
  const contexts = new Contexts(cfg, hooks)
  const lastErrors = new LastErrors() // a feedback note attaches the session's last error if it is under 30 minutes old
  const detailAllow = new Set([...DETAIL_KEYS, ...cfg.detailKeys])
  const warn = minuteWarner(cfg.logger)
  let hostApp = null // the app install() was given: where a failed request's route is looked up
  const tt = {
    /** The app's own login for the API; may be set after creation. */
    get authorize() { return hooks.authorize },
    set authorize(fn) { hooks.authorize = fn },
    /** Who may send feedback and error reports; may be set after creation. */
    get intakeHook() { return hooks.intake },
    set intakeHook(fn) { hooks.intake = fn },
  }

  // ---------------------------------------------------------------- store + buffer
  let store = cfg.store
  if (!store && cfg.enabled) {
    // Storage is always MySQL. Without a DB URL (or a shared pool) telltale stays off and says so once.
    if (cfg.dbUrl || (options.storeOptions && options.storeOptions.pool)) {
      const { MysqlStore } = require('./stores/mysql.js')
      store = new MysqlStore({ url: cfg.dbUrl, app: cfg.app, logger: cfg.logger, ...(options.storeOptions || {}) })
    } else {
      try { cfg.logger.warn('telltale: TELLTALE_DB_URL is not set; capture is off') } catch { /* ignore */ }
    }
  }
  const on = cfg.enabled && !!store
  const buffer = on ? new Buffer({ store, max: cfg.bufferMax, flushSeconds: cfg.flushSeconds, retentionDays: cfg.retentionDays, archiveDays: cfg.archiveDays, warn }) : null
  const limits = new Limits({ maxEventsPerFpMin: cfg.maxEventsPerFpMin, maxEventsPerDay: cfg.maxEventsPerDay, maxFeedbackPerDay: cfg.maxFeedbackPerDay, maxRollupKeysPerMin: cfg.maxRollupKeysPerMin })
  const refusals = new RateLimiter(cfg.maxAuthFailsPerMin, 60e3) // refused calls per address, for the API and the intake routes alike
  const gate = new IntakeGate(cfg, hooks, contexts, refusals)

  /** Write everything buffered now. */
  tt.flush = () => (buffer ? buffer.flush() : Promise.resolve())
  /** Flush and stop; closes the store's own pool. */
  tt.close = async () => {
    if (!buffer) return
    await buffer.close()
    await store.close()
  }
  tt.health = () => ({ ok: true, store: store ? store.name : 'none', buffered: buffer ? buffer.size : 0, dropped: buffer ? buffer.dropped : 0, suppressed: limits.suppressed })

  // Capture must never throw into the app: failures are logged (once a minute) and the call returns orElse().
  // Errors with a `status` are answers for the caller and pass through.
  const guarded = (what, fn, orElse = () => null) => (...args) => {
    try { return fn(...args) } catch (err) {
      if (err && err.status) throw err
      warn(`${what} capture failed: ${err && err.message}`)
      return orElse()
    }
  }

  /** Remember the clientInfo of an MCP initialize handshake, so later calls in that MCP session are classified by it. */
  tt.mcpHandshake = (req, clientInfo) => contexts.mcpHandshake(req, clientInfo)
  /** What telltale knows about a request: {path, client, surface, actor, ipHash, authenticated, session, request_id}. */
  tt.context = (req) => contexts.of(req)

  // ---------------------------------------------------------------- records
  const clean = (s, limit) => scrub(s, { limit, extra: cfg.extraScrub })

  function cleanDetail(d) {
    const out = {}
    if (d && typeof d === 'object') {
      if (Array.isArray(d)) return out
      const short = (x) => clean(x.slice(0, 200), 200) // cut before scrubbing, so the cost is bounded
      for (const [k, v] of Object.entries(d).slice(0, 20)) {
        if (!detailAllow.has(k)) continue
        if (typeof v === 'string') out[k] = short(v)
        else if (typeof v === 'number' && Number.isFinite(v)) out[k] = v
        else if (typeof v === 'boolean') out[k] = v
        else if (v === null) out[k] = null
        else if (Array.isArray(v)) out[k] = v.slice(0, 20).filter((x) => ['string', 'number', 'boolean'].includes(typeof x)).map((x) => (typeof x === 'string' ? short(x) : x))
      }
    }
    while (JSON.stringify(out).length > 2048 && Object.keys(out).length) delete out[Object.keys(out).pop()]
    return out
  }

  const fingerprintOf = (e) => crypto.createHash('sha1').update([e.app, e.kind, e.code, e.method || '', e.route || '', e.detail.exception_type || '', e.detail.top_frame || ''].join('|')).digest('hex').slice(0, 16)

  /** Low-level: record one event. `req` is optional; explicit fields win over request-derived ones. */
  tt.event = guarded('event', (f) => {
    if (!on) return null
    const req = f.req
    const c = contexts.of(req)
    const kind = KINDS.includes(f.kind) ? f.kind : 'client_error'
    // Never a message for 5xx or slow requests; 4xx and dead-end messages only for apps without private data.
    let message = f.message
    if (kind === 'server_error' || kind === 'slow_request' || ((kind === 'request_error' || kind === 'dead_end') && cfg.privateData)) message = null
    const client = f.client || c.client
    const route = f.route !== undefined ? f.route : req ? routePattern(req, hostApp, f.status) : null
    const ev = fit('event', {
      id: crypto.randomUUID(),
      app: cfg.app,
      env: cfg.env,
      ts: (f.ts || new Date()).toISOString(),
      kind,
      code: clean(f.code || 'unknown', 100),
      surface: SURFACES.includes(f.surface) ? f.surface : c.surface,
      method: f.method !== undefined ? f.method : req ? requestMethod(req.method) : null,
      route: route ? clean(route, 255) : route,
      status: f.status !== undefined ? f.status : null,
      duration_ms: f.duration_ms !== undefined && f.duration_ms !== null ? Math.round(f.duration_ms) : null,
      client: { type: client.type, name: client.name, version: client.version },
      actor: or(f.actor, c.actor),
      authenticated: !!or(f.authenticated, c.authenticated),
      message: message ? maskValues(clean(String(message), kind === 'client_error' ? 200 : 500)) : null,
      detail: cleanDetail(f.detail),
      entity_type: f.entity_type ?? null,
      entity_id: f.entity_id ?? null,
      release: f.release || cfg.release,
      request_id: or(f.request_id, c.request_id),
      session: or(f.session, c.session),
    })
    ev.fingerprint = fingerprintOf(ev)
    if (!limits.allowEvent(kind, ev.fingerprint, req ? c.actor : null, req ? !c.authenticated : false)) return null // rollups stay exact, the event is not stored
    buffer.addEvent(ev)
    lastErrors.remember(ev.session || (ev.actor ? `a:${ev.actor}` : null), ev.fingerprint)
    return ev
  })

  /** The app says "this went nowhere", even though the status may be 200. */
  tt.deadEnd = guarded('dead_end', (req, code, opts = {}) => {
    if (req && req._tt) req._tt.deadEnds = (req._tt.deadEnds || 0) + 1
    else if (req) req._tt = { deadEnds: 1 }
    return tt.event({ kind: 'dead_end', code, req, detail: opts.detail, message: opts.message, status: opts.status !== undefined ? opts.status : (req && req.res ? req.res.statusCode : null), ...entityOf(opts.entity) })
  })

  // One request (or tool call) into the per-minute rollup.
  const rollup = (r) => { if (on) buffer.addRollup(limits.rollup(new Rollup({ app: cfg.app, ...r }))) }

  /**
   * Record one MCP tool call: always a rollup; a failed call is a dead_end (a server_error when `code` starts
   * with "exception:"); a slow call is a slow_request.
   */
  tt.mcp = guarded('mcp', (args) => {
    const { tool, ok = true, code, ms, clientInfo, req, detail, entity, message } = args || {}
    if (!on) return null
    const client = clientInfo && clientInfo.name
      ? { type: 'agent', name: String(clientInfo.name), version: clientInfo.version ? String(clientInfo.version) : null }
      : req ? contexts.of(req).client : { type: 'agent', name: null, version: null }
    if (req && clientInfo) contexts.mcpHandshake(req, clientInfo)
    const route = `mcp:${clean(tool || 'unknown', 80)}`
    const status = ok ? 200 : String(code || '').startsWith('exception:') ? 500 : 400
    rollup({ method: 'TOOL', route, status, surface: 'mcp', clientType: client.type, ms, error: !ok })
    const base = { surface: 'mcp', method: 'TOOL', route, client, duration_ms: ms, req, detail: { tool, ...(detail || {}) }, message, ...entityOf(entity) }
    let ev = null
    if (!ok) ev = tt.event({ ...base, kind: status === 500 ? 'server_error' : 'dead_end', code: code || 'tool_failed', status })
    if (ms >= cfg.slowMs) ev = tt.event({ ...base, kind: 'slow_request', code: 'slow_request', status: null }) || ev
    return ev
  })

  // ---------------------------------------------------------------- feedback
  /** Whether the caller of `req` may send feedback (`kind` 'feedback') or error reports ('client'); see IntakeGate.mayWrite. */
  tt.mayWrite = (req, kind) => gate.mayWrite(req, kind)

  /** Build and buffer a feedback record. Returns {id}. Throws an error with a `status` on bad input, a limit, or failure. */
  tt.submitFeedback = guarded('feedback', (req, body, opts = {}) => {
    if (!on) throw fail(503, 'telltale disabled')
    const b = body && typeof body === 'object' ? body : {}
    if (typeof b.text !== 'string' || !b.text.trim()) throw fail(422, 'text is required')
    const c = contexts.of(req)
    if (!limits.allowFeedback(c)) throw fail(429, 'too many notes, try again later')
    const text = b.text.slice(0, 4000)
    const session = identOrNull(b.session) || c.session
    // an entity is a type that looks like an identifier plus an id; the id is scrubbed like any other caller text
    const entity = typeof b.entity_type === 'string' && ENTITY_TYPE_RE.test(b.entity_type) && b.entity_id !== null && b.entity_id !== undefined && b.entity_id !== ''
    const fb = fit('feedback', {
      id: crypto.randomUUID(),
      app: cfg.app,
      env: cfg.env,
      ts: new Date().toISOString(),
      text_scrubbed: clean(text, 4000), // the only copy kept: the original text is never stored
      category: CATEGORIES.includes(b.category) ? b.category : null,
      surface: opts.surface || c.surface,
      page: b.page ? clean(b.page, 255) : null,
      client: { type: c.client.type, name: c.client.name, version: c.client.version },
      actor: c.actor,
      authenticated: c.authenticated,
      contact: b.contact && (cfg.anonContact || c.authenticated) ? String(b.contact) : null,
      last_error: lastErrors.get(session || `a:${c.actor}`),
      release: cfg.release,
      entity_type: entity ? b.entity_type : null,
      entity_id: entity ? clean(String(b.entity_id), 128) : null,
      status: 'new',
      external_ref: null,
      note: null,
    })
    buffer.addFeedback(fb)
    return { id: fb.id }
  }, () => { throw fail(500, 'could not record feedback') })

  /** MCP tool definition for `send_feedback`; the app registers it in its MCP server. */
  tt.sendFeedbackTool = {
    name: 'send_feedback',
    description: MCP_FEEDBACK_DESCRIPTION,
    inputSchema: {
      type: 'object',
      properties: {
        text: { type: 'string', description: 'What happened or what you need.' },
        category: { type: 'string', enum: CATEGORIES },
        context: { type: 'string', description: 'Optional: what you were trying to do.' },
      },
      required: ['text'],
    },
    handler: async (args, { req, clientInfo } = {}) => {
      if (!(await tt.mayWrite(req, 'feedback'))) throw fail(401, FEEDBACK_SIGN_IN)
      const a = args || {}
      const text = a.context ? `${a.text}\n\nContext: ${a.context}` : a.text
      const r = req || { headers: {}, socket: {} }
      if (clientInfo) { r._tt = r._tt || {}; r._tt.mcpClientInfo = clientInfo; if (r._tt.ctx) delete r._tt.ctx }
      const out = tt.submitFeedback(r, { text, category: a.category }, { surface: 'mcp' })
      return { id: out.id, message: FEEDBACK_THANKS }
    },
  }

  // ---------------------------------------------------------------- Express
  const prefix = cfg.apiPrefix
  const tellPath = `${prefix}/_telltale`

  function middleware(req, res, next) {
    const start = process.hrtime.bigint()
    res.on('finish', () => {
      try {
        const path = String(req.originalUrl || req.url || '').split('?')[0]
        if (req.method === 'OPTIONS' || path === tellPath || path.startsWith(tellPath + '/')) return
        const c = contexts.of(req)
        const status = res.statusCode
        const ms = Number(process.hrtime.bigint() - start) / 1e6
        const method = requestMethod(req.method)
        const route = routePattern(req, hostApp, status)
        const t = req._tt || {}
        const isErr = status >= 400
        rollup({ method, route, status, surface: c.surface, clientType: c.client.type, ms, error: isErr || !!t.deadEnds })
        const detail = {}
        if (route === '<unmatched>') detail.prefix = path.split('/').filter(Boolean)[0] || ''
        if (t.beforeRoute) detail.before_route = true
        if (isErr) {
          const q = req.query && typeof req.query === 'object' ? Object.keys(req.query) : []
          if (q.length) detail.param_names = q
          if (t.err) { detail.exception_type = t.err.type; detail.top_frame = t.err.top_frame }
        }
        const common = { req, status, duration_ms: ms, detail, method, route }
        if (status >= 500) tt.event({ ...common, kind: 'server_error', code: t.err ? `exception:${t.err.type}` : `http_${status}`, message: null })
        else if (status >= 400) tt.event({ ...common, kind: 'request_error', code: `http_${status}`, message: null })
        if (ms >= cfg.slowMs) tt.event({ ...common, kind: 'slow_request', code: 'slow_request', detail: { ...detail } })
      } catch (err) { warn(`request capture failed: ${err && err.message}`) }
    })
    next()
  }

  /**
   * Note an error on its request, so the request's event names it: code `exception:<type>` for a 5xx, and
   * detail.exception_type and detail.top_frame. For an error the app catches and answers itself, which never
   * reaches errorHandler(). Never responds, never throws.
   */
  tt.noteError = (req, err) => {
    try {
      if (on && req && err) {
        req._tt = req._tt || {}
        req._tt.err = { type: errorType(err), top_frame: topFrame(err) }
      }
    } catch { /* never break the app's error flow */ }
  }

  /** Express error middleware: notes the error (never responds, never changes it) and passes it on. */
  tt.errorHandler = () => function telltaleErrorHandler(err, req, res, next) {
    tt.noteError(req, err)
    next(err)
  }

  /** Mount everything on an Express app: capture middleware, the two intake routes and API v1 (pinned to this app). */
  tt.install = (app) => {
    if (!on) return tt
    if (cfg.openIntake) { try { cfg.logger.warn('telltale: TELLTALE_OPEN_INTAKE is on: anyone may send feedback and error reports') } catch { /* ignore */ } }
    patchRouteDispatch()
    hostApp = app
    const { feedbackHandler, clientHandler } = intakeHandlers(tt, { cfg, gate, contexts, limits, store, cleanDetail, warn })
    app.use(middleware)
    app.post(`${prefix}/feedback`, feedbackHandler)
    app.post(`${tellPath}/client`, clientHandler)
    app.use(tellPath, createApiRouter({
      store, readKey: cfg.readKey, adminKey: cfg.adminKey, defaultApp: cfg.app, hooks, logger: cfg.logger,
      appsMeta: [{ app: cfg.app, repo: cfg.repo, repo_private: cfg.repoPrivate, private_data: cfg.privateData, env: cfg.env }],
      health: tt.health, console: cfg.console, consoleDir: options.consoleDir,
      clientAddress: (req) => contexts.of(req).ipHash, maxAuthFailsPerMin: cfg.maxAuthFailsPerMin, failures: refusals,
      images: cfg.images, // images.js
      backgroundRoutes: cfg.backgroundRoutes, retentionDays: cfg.retentionDays,
    }))
    return tt
  }

  return tt
}

/** telltale's MySQL tables as SQL statements (the feedback image table included), for an app that creates them itself. */
const mysqlSchemaSql = () => [...require('./stores/mysql.js').SCHEMA_SQL, require('./images.js').TABLE]

module.exports = { createTelltale, createApiRouter, scrub, classify, surfaceFor, mysqlSchemaSql, FEEDBACK_SIGN_IN }
