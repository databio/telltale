'use strict'
// Intake (SPEC 6.1, 7): who may send feedback and error reports, and the routes that take them.

const { fail, sendJson, readJson, requireJson } = require('./http.js')
const { minuteWarner } = require('./limits.js')
const { identOrNull } = require('./context.js')
const images = require('./images.js') // images.js

const FEEDBACK_THANKS = 'Thanks, we read every note.'
const BODY_LIMIT = 32 * 1024
const OWN = Symbol('telltale route') // marks telltale's own route handlers, so a request they hand back is not filed under them
const ROUTE_RE = /^(\/([a-z0-9_-]{1,40}|\{[a-z_]{1,30}\}|:[a-z_]{1,30}))*\/?$/

/** Who may send feedback and error reports (SPEC 6.1). The intake routes call `admitted`; the MCP feedback tool asks `mayWrite`. */
class IntakeGate {
  /** cfg: the settings; hooks: {intake}, read on every call; refusals: refused calls per address, shared with the API's lockout. */
  constructor(cfg, hooks, contexts, refusals) {
    this.cfg = cfg
    this.hooks = hooks
    this.contexts = contexts
    this.refusals = refusals
    this.warn = minuteWarner(cfg.logger)
  }

  /**
   * Whether the caller of `req` may send feedback (`kind` 'feedback') or error reports ('client'). Resolves to a
   * boolean and never rejects. With openIntake anyone may; otherwise the intake hook decides, and without one only a
   * signed-in caller may. Without a request nobody may. A hook that throws refuses (logged at most once a minute).
   */
  async mayWrite(req, kind) {
    if (this.cfg.openIntake) return true
    if (!req) return false
    try {
      const fn = this.hooks.intake
      if (!fn) return !!this.contexts.of(req).authenticated
      const ok = !!(await fn(req, kind))
      // The hook may have signed the caller in on req (it runs before the app's own auth): work out who it is again.
      if (ok && req._tt) delete req._tt.ctx
      return ok
    } catch (err) {
      this.warn(`intake hook failed (${err && err.message}); refusing`)
      return false
    }
  }

  /**
   * Runs before the body is read and before any limit is touched. Refusals count toward the API's per-address lockout,
   * so the gate cannot be probed at speed. True when the caller may go on. A refused caller, and any caller from an
   * address past the lockout, is handed back (next()), so the host answers as for a path it does not have, and the
   * request is recorded as the host answered it, not under this route.
   */
  async admitted(req, kind, next) {
    if (this.cfg.openIntake) return true
    const addr = this.contexts.of(req).ipHash
    if (!this.refusals.full(addr)) {
      if (await this.mayWrite(req, kind)) return true
      this.refusals.allow(addr)
    }
    req._tt = req._tt || {}
    delete req._tt.routeRaw
    req._tt.handedBack = true
    next()
    return false
  }
}

/** The intake routes for one telltale (`tt`): {feedbackHandler, clientHandler}, for POST {api}/feedback and POST {api}/_telltale/client. */
function intakeHandlers(tt, { cfg, gate, contexts, limits, store, cleanDetail, warn }) {
  // The public intake routes answer with an error's own text only when it carries a `status`;
  // anything unexpected is logged and answered with fixed text.
  const intake = (fn) => async (req, res, next) => {
    try { await fn(req, res, next) } catch (err) {
      if (err && err.status) return sendJson(res, err.status, { detail: err.message })
      warn(`intake failed: ${err && err.message}`)
      sendJson(res, 500, { detail: 'could not record' })
    }
  }

  const clientHandler = intake(async (req, res, next) => {
    if (!(await gate.admitted(req, 'client', next))) return
    const c = contexts.of(req)
    requireJson(req)
    const body = await readJson(req, BODY_LIMIT)
    const list = (Array.isArray(body.events) ? body.events.slice(0, 50) : []).filter((e) => e && typeof e === 'object')
    if (!limits.allowClient(c, list.length)) throw fail(429, 'too many reports') // the whole call, or none of it
    const session = identOrNull(body.session) || c.session
    const release = identOrNull(body.release) || cfg.release
    for (const e of list) {
      const code = limits.clientCode(e.code, c.actor, !c.authenticated)
      const { route, detail } = limits.clientShape(code, typeof e.route === 'string' && e.route.length <= 255 && ROUTE_RE.test(e.route) ? e.route : '<client>', cleanDetail(e.detail), c.actor, !c.authenticated)
      let ts = new Date(e.ts)
      if (Number.isNaN(ts.getTime()) || Math.abs(ts - Date.now()) > 86400e3) ts = new Date()
      tt.event({ kind: 'client_error', code, surface: 'ui', req, method: null, route, message: typeof e.message === 'string' ? e.message.slice(0, 200) : null, detail, ts, session, release, status: null })
    }
    sendJson(res, 202, { accepted: list.length })
  })

  const feedbackHandler = intake(async (req, res, next) => {
    if (!(await gate.admitted(req, 'feedback', next))) return
    requireJson(req)
    const body = await readJson(req, images.bodyLimit(cfg, BODY_LIMIT)) // images.js
    const image = images.take(cfg, body) // images.js
    const out = tt.submitFeedback(req, body)
    await images.save(store, cfg, out.id, image, warn) // images.js
    sendJson(res, 201, { id: out.id, message: FEEDBACK_THANKS })
  })
  clientHandler[OWN] = feedbackHandler[OWN] = true
  return { feedbackHandler, clientHandler }
}

module.exports = { IntakeGate, intakeHandlers, OWN, FEEDBACK_THANKS }
