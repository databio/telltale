'use strict'
// Who may call the API (SPEC 7): telltale keys, then the host app's own login.

const crypto = require('node:crypto')
const { fail, hidden } = require('./http.js')
const { RateLimiter, minuteWarner } = require('./limits.js')

const MIN_KEY = 16
const sha = (s) => crypto.createHash('sha256').update(String(s)).digest()
const same = (a, b) => crypto.timingSafeEqual(sha(a), sha(b))

const sameOrigin = (req) => {
  const origin = req.headers.origin
  if (!origin) return true
  try { return new URL(origin).host === req.headers.host } catch { return false }
}

/**
 * `role(req)` answers {access: 'admin' | 'read', via: 'key' | 'app'}, or null for no access.
 * opts: {readKey, adminKey (each at least 16 characters, else ignored with a warning),
 *        hooks: {authorize} (the host's login hook, read on every call, so it can be set later),
 *        address: (req) => string (names the caller for the refused-call limit; default: the socket peer),
 *        maxFailsPerMin (20): after this many refused calls in a minute from one address, every call from it
 *        answers 429 until the minute has passed, right credentials or not,
 *        failures: a RateLimiter of refused calls to share (the intake routes share theirs, SPEC 6.1), logger}
 */
class Authorizer {
  constructor({ readKey, adminKey, hooks, address, maxFailsPerMin = 20, failures = null, logger = console }) {
    this.logger = logger
    this.keys = { admin: this._key('TELLTALE_ADMIN_KEY', adminKey), read: this._key('TELLTALE_READ_KEY', readKey) }
    this.hooks = hooks
    this.address = address || ((req) => (req.socket && req.socket.remoteAddress) || 'unknown')
    this.failures = failures || new RateLimiter(maxFailsPerMin, 60e3)
    this.warnRefused = minuteWarner(logger)
    this.warnedHook = false
    this.roles = new WeakMap() // req -> role, worked out once per request
  }

  _key(name, k) {
    if (!k) return null
    if (String(k).length < MIN_KEY) { try { this.logger.warn(`${name} is shorter than ${MIN_KEY} characters; it is ignored`) } catch { /* ignore */ } return null }
    return String(k)
  }

  async role(req) {
    if (!this.roles.has(req)) this.roles.set(req, await this._role(req))
    return this.roles.get(req)
  }

  // A telltale key wins; any other credential (including a bearer that is the app's own token) goes to the authorize hook.
  async _role(req) {
    const m = /^Bearer\s+(.+)$/i.exec(String(req.headers.authorization || ''))
    const k = m ? m[1].trim() : null
    for (const access of ['admin', 'read']) if (k && this.keys[access] && same(k, this.keys[access])) return { access, via: 'key' }
    const fn = this.hooks.authorize
    if (typeof fn !== 'function') return null
    try {
      const got = await fn(req)
      return got === 'admin' || got === 'read' ? { access: got, via: 'app' } : null
    } catch (err) { // a broken hook means "not authorized", never a 500
      if (!this.warnedHook) { this.warnedHook = true; try { this.logger.warn(`telltale: authorize hook failed (${err && err.message}); treating as no access`) } catch { /* ignore */ } }
      return null
    }
  }

  // Refused calls are counted per address and logged, never with the credential.
  _refused(req) {
    this.warnRefused('API call refused: wrong or missing credentials')
    this.failures.allow(this.address(req))
    return hidden()
  }

  /**
   * The caller's role, or a `hidden()` error, which the router turns into the host's own 404 for a path it does not
   * have: when nothing is configured (no key, no hook), without access, and for an address over the refused-call
   * limit. That check comes before any credential is looked at (key or hook), so guessing past the limit tells
   * nothing: a right key is refused too.
   */
  async requireRead(req) {
    if (!this.keys.read && !this.keys.admin && typeof this.hooks.authorize !== 'function') throw hidden()
    if (this.failures.full(this.address(req))) {
      this.warnRefused('API call refused: too many failed attempts from one address')
      throw hidden()
    }
    const who = await this.role(req)
    if (!who) throw this._refused(req)
    return who
  }

  /**
   * Admin access, a JSON body (so another site cannot send a write as a plain form post), and, for a caller
   * signed in through the app (cookies), a request from this origin.
   */
  async requireWrite(req) {
    const who = await this.requireRead(req)
    if (who.access !== 'admin') throw fail(403, 'this needs admin access')
    if (!/^application\/json\b/i.test(String(req.headers['content-type'] || ''))) throw fail(415, 'the body must be application/json')
    if (who.via !== 'key' && !sameOrigin(req)) throw fail(403, 'cross-site write refused')
    return who
  }

  /** True only for an admin signed in through the app's own login. Key holders never see who sent a note. */
  async isSignedInAdmin(req) {
    const who = await this.role(req)
    return !!who && who.access === 'admin' && who.via === 'app'
  }
}

module.exports = { Authorizer }
