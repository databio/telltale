'use strict'
// What telltale knows about the request in flight (who, with what client, on which surface), and each
// session's most recent error.

const crypto = require('node:crypto')
const { classify, surfaceFor } = require('./classify.js')

const IDENT_RE = /^[A-Za-z0-9._-]{1,64}$/
const identOrNull = (v) => (typeof v === 'string' && IDENT_RE.test(v) ? v : null)
// X-Request-ID is a random id, so it is kept as sent; any other shape is dropped, never scrubbed
const REQUEST_ID_RE = /^[A-Za-z0-9._:-]{1,100}$/
const requestIdOrNull = (v) => (typeof v === 'string' && REQUEST_ID_RE.test(v) ? v : null)
const utcDate = () => new Date().toISOString().slice(0, 10)
const defaultUserId = (req) => (req.user && (req.user.id || req.user.sub)) || null

// The context when there is no request: a record made outside one gets these values.
const NONE = Object.freeze({
  path: null, client: Object.freeze({ type: 'unknown', name: null, version: null }), surface: 'api',
  actor: null, ipHash: null, authenticated: false, session: null, request_id: null,
})

/** Builds the context of a request: {path, client, surface, actor, ipHash, authenticated, session, request_id}. */
class Contexts {
  /** cfg: the settings; hooks: {classify, userId, isAuthenticated}, read on every request. */
  constructor(cfg, hooks) {
    this.cfg = cfg
    this.hooks = hooks
    this.secret = cfg.secret || crypto.randomBytes(16).toString('hex') // random per process: actors then do not match across restarts
    this.mcpClients = new Map() // mcp-session-id -> clientInfo
  }

  // Changes every UTC day, so an actor cannot be followed from one day to the next.
  hash(msg) {
    return crypto.createHmac('sha256', this.secret + utcDate()).update(String(msg)).digest('hex').slice(0, 12)
  }

  clientIp(req) {
    const h = req.headers || {}
    if (this.cfg.trustCf && h['cf-connecting-ip']) return String(h['cf-connecting-ip']).trim()
    if (this.cfg.proxyHops > 0 && h['x-forwarded-for']) {
      const parts = String(h['x-forwarded-for']).split(',').map((x) => x.trim()).filter(Boolean)
      if (parts.length >= this.cfg.proxyHops) return parts[parts.length - this.cfg.proxyHops] // rightmost N-th, never the spoofable first hop
    }
    return (req.socket && req.socket.remoteAddress) || 'unknown'
  }

  /** Remember the clientInfo of an MCP initialize handshake, so later calls in that MCP session are classified by it. */
  mcpHandshake(req, clientInfo) {
    const sid = req.headers && req.headers['mcp-session-id']
    if (!sid || !clientInfo) return
    this.mcpClients.set(String(sid), clientInfo)
    if (this.mcpClients.size > 2000) this.mcpClients.delete(this.mcpClients.keys().next().value)
  }

  /** The context of `req`, worked out once per request; without a request, the "no request" context. */
  of(req) {
    if (!req) return NONE
    if (req._tt && req._tt.ctx) return req._tt.ctx
    const { cfg, hooks } = this
    const h = req.headers || {}
    const path = String(req.originalUrl || req.url || '').split('?')[0]
    const mcp = !!cfg.mcpPath && (path === cfg.mcpPath || path.startsWith(cfg.mcpPath.replace(/\/$/, '') + '/'))
    const mcpClientInfo = (req._tt && req._tt.mcpClientInfo) || this.mcpClients.get(String(h['mcp-session-id'] || '')) || null
    const client = classify(h, { hook: hooks.classify, req, mcp, mcpClientInfo, ownClients: cfg.ownClients, allowedOrigins: cfg.allowedOrigins })
    let uid = null
    try { uid = (hooks.userId || defaultUserId)(req) } catch { /* ignore */ }
    let authed = false // no hook, no 'authenticated'; header presence never counts
    try { authed = hooks.isAuthenticated ? !!hooks.isAuthenticated(req) : !!hooks.userId && !!uid } catch { /* ignore */ }
    const ip = this.clientIp(req)
    const ctx = {
      path,
      client,
      surface: surfaceFor(client, { path, mcpPath: cfg.mcpPath }),
      actor: this.hash(uid || ip),
      ipHash: this.hash('ip:' + ip),
      authenticated: authed,
      session: identOrNull(h['x-telltale-session']),
      request_id: requestIdOrNull(h['x-request-id']),
    }
    req._tt = req._tt || {}
    req._tt.ctx = ctx
    return ctx
  }
}

/** The latest error of each session (or actor), so a feedback note sent soon after can point at it. */
class LastErrors {
  constructor({ ms = 1800e3, max = 5000 } = {}) { this.ms = ms; this.max = max; this.seen = new Map() } // key -> {fp, t}

  remember(key, fp) {
    if (!key) return
    this.seen.set(key, { fp, t: Date.now() })
    if (this.seen.size > this.max) this.seen.delete(this.seen.keys().next().value)
  }

  /** The fingerprint of `key`'s last error, when it is fresh enough; else null. */
  get(key) {
    const e = key && this.seen.get(key)
    return e && Date.now() - e.t < this.ms ? e.fp : null
  }
}

module.exports = { Contexts, LastErrors, identOrNull }
