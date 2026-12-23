'use strict'
// In-memory limits (SPEC 3.1, 6): a sliding-window rate limiter, a daily counter, a once-a-minute warning, and the limits one telltale applies.

const MAX_CLIENT_CODES = 100  // distinct browser-supplied codes per process day
const MAX_CLIENT_SHAPES = 200 // distinct (code, route, exception_type, top_frame) from the client route per process day
const NEW_CODES_PER_CALLER_DAY = 5   // new browser codes one caller may introduce a day
const NEW_SHAPES_PER_CALLER_DAY = 10 // new browser shapes one caller may introduce a day
const ANON_SHARE = 5 // signed-out callers together get a fifth of each per-app budget, and of the day's new codes and shapes
const anonShare = (budget) => Math.max(1, Math.floor(budget / ANON_SHARE))
const CODE_RE = /^[a-z][a-z0-9_:.-]{0,47}$/
const CLIENT_EVENTS_PER_CALLER_MIN = 60 // browser events one caller may send a minute
const EVENTS_PER_CALLER_DAY = 500       // stored events of all kinds one caller may cause a day
const FEEDBACK_PER_CALLER_DAY = 20      // feedback notes one caller may send a day
const MAX_SEEN = 50000                  // fingerprints remembered per process day for the first-of-the-day rule
const ROLLUP_OVERFLOW = '<overflow>'    // the route of requests past the rollup key cap
const utcDay = () => new Date().toISOString().slice(0, 10)

class RateLimiter {
  // `limit` hits per `ms` per key. Holds at most `maxKeys` keys (oldest evicted), so a flood of distinct keys cannot grow memory.
  constructor(limit, ms, maxKeys = 10000) { this.limit = limit; this.ms = ms; this.maxKeys = maxKeys; this.hits = new Map(); this.sweptAt = Date.now() }

  /** Take `n` hits for `key`, or none of them when that would pass the limit. */
  allow(key = '*', n = 1) {
    const now = Date.now()
    if (now - this.sweptAt > this.ms) {
      for (const [k, v] of this.hits) if (!v.length || now - v[v.length - 1] > this.ms) this.hits.delete(k)
      this.sweptAt = now
    }
    const arr = (this.hits.get(key) || []).filter((t) => now - t < this.ms)
    if (arr.length + n > this.limit) { this.hits.set(key, arr); return false }
    for (let i = 0; i < n; i++) arr.push(now)
    this.hits.delete(key); this.hits.set(key, arr) // re-insert: Map order = recency
    while (this.hits.size > this.maxKeys) this.hits.delete(this.hits.keys().next().value)
    return true
  }

  /** True when `key` has used up its hits for this window. Takes none. */
  full(key = '*') {
    const now = Date.now()
    return (this.hits.get(key) || []).filter((t) => now - t < this.ms).length >= this.limit
  }
}

class DailyLimiter {
  // `limit` hits per key per UTC day. Holds at most `maxKeys` keys (oldest evicted).
  constructor(limit, maxKeys = 10000) { this.limit = limit; this.maxKeys = maxKeys; this.day = null; this.counts = new Map() }

  _today() { const day = utcDay(); if (day !== this.day) { this.day = day; this.counts.clear() } }

  /** Take `n` hits for `key`, or none of them when that would pass today's limit. */
  allow(key = '*', n = 1) {
    this._today()
    const got = this.counts.get(key) || 0
    if (got + n > this.limit) return false
    this.counts.delete(key); this.counts.set(key, got + n) // re-insert: Map order = recency
    while (this.counts.size > this.maxKeys) this.counts.delete(this.counts.keys().next().value)
    return true
  }

  /** True when `key` has used up today's limit. Takes none. */
  full(key = '*') { this._today(); return (this.counts.get(key) || 0) >= this.limit }
}

class NewToday {
  // The browser codes (or shapes) known this UTC day: at most `max` in the process. One caller may introduce `perCaller`
  // of them, and signed-out callers together a fifth of `max`.
  constructor(max, perCaller) {
    this.max = max; this.day = null; this.known = new Set()
    this.perCaller = new DailyLimiter(perCaller); this.anon = new DailyLimiter(anonShare(max), 1)
  }

  /** True when `key` is already known today, or may be added now. `caller` null: no per-caller count; `anonymous`: the caller is signed out. */
  allow(key, caller, anonymous) {
    const day = utcDay()
    if (day !== this.day) { this.day = day; this.known.clear() }
    if (this.known.has(key)) return true
    if (this.known.size >= this.max || (caller !== null && this.perCaller.full(caller)) || (anonymous && this.anon.full())) return false
    this.known.add(key)
    if (caller !== null) this.perCaller.allow(caller)
    if (anonymous) this.anon.allow()
    return true
  }
}

/** warn(msg): logs through logger.warn at most once a minute; never throws. */
function minuteWarner(logger) {
  let last = 0
  return (msg) => {
    const now = Date.now()
    if (now - last <= 60000) return
    last = now
    try { logger.warn(`[telltale] ${msg}`) } catch { /* ignore */ }
  }
}

/**
 * Every limit on what callers can make telltale store. Per-caller limits are checked before the per-app ones,
 * so a refused caller never uses up the app's share. Signed-out callers draw on their own share of each per-app budget
 * (a fifth of it), so signed-in users always keep theirs. The per-caller limits are fixed; the per-app
 * budgets are settings.
 */
class Limits {
  constructor({ maxEventsPerFpMin = 60, maxEventsPerDay = 5000, maxFeedbackPerDay = 200, maxRollupKeysPerMin = 500 } = {}) {
    this.maxEventsPerFpMin = maxEventsPerFpMin
    this.maxRollupKeysPerMin = maxRollupKeysPerMin
    this.fbActor = new RateLimiter(10, 3600e3); this.fbIp = new RateLimiter(60, 3600e3)
    this.fbActorDay = new DailyLimiter(FEEDBACK_PER_CALLER_DAY)
    this.fbAppDay = new DailyLimiter(maxFeedbackPerDay, 1); this.fbAppDayAnon = new DailyLimiter(anonShare(maxFeedbackPerDay), 1)
    this.clientActor = new RateLimiter(CLIENT_EVENTS_PER_CALLER_MIN, 60e3); this.clientApp = new RateLimiter(2000, 60e3, 1)
    this.eventsCaller = new DailyLimiter(EVENTS_PER_CALLER_DAY)
    this.eventsKind = new DailyLimiter(maxEventsPerDay, 100); this.eventsKindAnon = new DailyLimiter(anonShare(maxEventsPerDay), 100)
    this.codes = new NewToday(MAX_CLIENT_CODES, NEW_CODES_PER_CALLER_DAY)
    this.shapes = new NewToday(MAX_CLIENT_SHAPES, NEW_SHAPES_PER_CALLER_DAY)
    this.suppressed = 0 // events not stored because of a volume limit
    this.fpCounts = new Map() // fingerprint -> {m, n}
    this.day = null; this.seen = new Set()
    this.rollupMinute = null; this.rollupKeys = new Set()
  }

  /**
   * 10 notes an hour and 20 a day per actor, 60 an hour per address, then the app's daily budget: maxFeedbackPerDay for
   * signed-in senders, and a fifth of it for every signed-out sender together (a note sent outside a request counts as signed out).
   */
  allowFeedback(ctx) {
    if (!(this.fbActor.allow(ctx.actor) && this.fbActorDay.allow(ctx.actor) && this.fbIp.allow(ctx.ipHash))) return false
    return (ctx.authenticated ? this.fbAppDay : this.fbAppDayAnon).allow()
  }

  /** `events` browser events in one call: 60 events per actor a minute, then 2000 calls per app a minute. */
  allowClient(ctx, events) {
    return this.clientActor.allow(ctx.actor, events) && this.clientApp.allow()
  }

  /**
   * Whether an event may be stored (SPEC 3.1): at most maxEventsPerFpMin per fingerprint a minute. Past that, the
   * first event of a fingerprint each day is always stored, so a new problem shows up; any other only while its caller
   * is under 500 a day and its kind under its daily budget: maxEventsPerDay for signed-in callers and events made outside
   * a request, and a fifth of that for every signed-out caller together (`anonymous`). `caller` is the request's actor,
   * or null outside a request (not counted per caller). Nothing is taken from any limit unless the event is stored; the
   * rest are counted.
   */
  allowEvent(kind, fp, caller = null, anonymous = false) {
    const budget = anonymous ? this.eventsKindAnon : this.eventsKind
    const m = Math.floor(Date.now() / 60000)
    let e = this.fpCounts.get(fp)
    if (!e || e.m !== m) {
      e = { m, n: 0 }
      this.fpCounts.delete(fp); this.fpCounts.set(fp, e)
      if (this.fpCounts.size > 10000) this.fpCounts.delete(this.fpCounts.keys().next().value)
    }
    this._today()
    const first = !this.seen.has(fp) && this.seen.size < MAX_SEEN
    const over = (caller !== null && this.eventsCaller.full(caller)) || budget.full(kind)
    if (e.n >= this.maxEventsPerFpMin || (over && !first)) { this.suppressed++; return false }
    e.n++
    if (first) this.seen.add(fp)
    if (caller !== null) this.eventsCaller.allow(caller)
    budget.allow(kind)
    return true
  }

  /**
   * The rollup to count a request in: its own, or past maxRollupKeysPerMin keys in its minute, one row per status
   * class with route `<overflow>`, so the totals stay exact.
   */
  rollup(r) {
    if (r.minute !== this.rollupMinute) { this.rollupMinute = r.minute; this.rollupKeys.clear() }
    const key = r.key
    if (this.rollupKeys.has(key) || this.rollupKeys.size < this.maxRollupKeysPerMin) { this.rollupKeys.add(key); return r }
    return Object.assign(r, { method: '', route: ROLLUP_OVERFLOW, surface: 'api', client_type: 'unknown' })
  }

  _today() {
    const day = utcDay()
    if (day !== this.day) { this.day = day; this.seen.clear() }
  }

  /**
   * A browser-supplied error code: a safe shape, and known today. A new code is kept while its caller has introduced
   * fewer than 5 today, signed-out callers fewer than 20 together, and the process fewer than 100; else 'client_other'.
   * `caller` is the request's actor (null: no per-caller count); `anonymous`: the caller is signed out.
   */
  clientCode(code, caller = null, anonymous = false) {
    return typeof code === 'string' && CODE_RE.test(code) && this.codes.allow(code, caller, anonymous) ? code : 'client_other'
  }

  /**
   * {route, detail} for a browser event. The code, route and two detail keys go into the fingerprint, so an unlimited
   * supply of them would be an unlimited supply of groups. A combination known today is kept; a new one while its caller
   * has introduced fewer than 10 today, signed-out callers fewer than 40 together, and the process fewer than 200.
   * Otherwise the event is filed under route `<client>` without exception_type or top_frame.
   */
  clientShape(code, route, detail, caller = null, anonymous = false) {
    const key = [code, route, detail.exception_type || '', detail.top_frame || ''].join('\u0001')
    if (this.shapes.allow(key, caller, anonymous)) return { route, detail }
    const { exception_type, top_frame, ...rest } = detail
    return { route: '<client>', detail: rest }
  }
}

module.exports = { RateLimiter, DailyLimiter, minuteWarner, Limits }
