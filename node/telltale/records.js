'use strict'
// The record types, defined once for capture, the store and the API (spec/data-model.schema.json, spec/sql/mysql.sql):
// enums and stored widths, how a database row becomes a record, and the rules for what a caller may write.
const crypto = require('node:crypto')
const { fail } = require('./http.js')

const KINDS = ['server_error', 'request_error', 'dead_end', 'client_error', 'slow_request', 'upstream_error']
const SURFACES = ['ui', 'api', 'mcp', 'cli']
const CATEGORIES = ['bug', 'idea', 'question', 'other']
const DETAIL_KEYS = ['exception_type', 'top_frame', 'query_len', 'result_count', 'param_names', 'field_names', 'prefix', 'before_route', 'tool']
const GROUP_STATUS = ['new', 'proposed', 'issued', 'resolved', 'ignored']
const FEEDBACK_STATUS = ['new', 'triaged', 'proposed', 'issued', 'resolved', 'dismissed']
const PROPOSAL_STATUS = ['new', 'accepted', 'issued', 'dismissed', 'duplicate']
const PROPOSAL_KINDS = ['bug', 'ux', 'docs', 'agent_experience', 'idea', 'ops']
const PROPOSAL_SEVERITY = ['high', 'medium', 'low']
const PROPOSAL_SOURCE = ['reviewer', 'human']

// Request methods recorded as sent; anything else is stored as OTHER, so made-up methods cannot create groups.
const METHODS = ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']
const requestMethod = (m) => (METHODS.includes(m) ? m : 'OTHER')

// Column widths of the string fields telltale writes. fit() cuts a record to them before it is buffered,
// so one long value can never fail a whole batch.
const WIDTHS = {
  event: { app: 64, env: 16, kind: 16, code: 100, surface: 8, method: 16, route: 255, actor: 16, message: 500, entity_type: 64, entity_id: 128, release: 100, request_id: 100, session: 64 },
  feedback: { app: 64, env: 16, text_scrubbed: 4000, category: 16, surface: 8, page: 255, actor: 16, contact: 255, last_error: 16, release: 100, entity_type: 64, entity_id: 128 },
  rollup: { app: 64, method: 16, route: 255, status_class: 3, surface: 8, client_type: 16 },
}
const CLIENT_WIDTHS = { type: 16, name: 100, version: 50 }
// What the API accepts for text a caller writes: longer is refused (422), not cut. The first seven are column widths.
const LIMITS = { external_ref: 500, note: 1000, reply: 1000, dedupe_key: 100, title: 200, issue_title: 200, run_id: 100, summary: 4000, suggested_fix: 4000, issue_body: 8000 }

const cut = (row, widths) => {
  for (const [k, n] of Object.entries(widths)) if (row[k] !== null && row[k] !== undefined) row[k] = String(row[k]).slice(0, n)
}
function fit(table, row) {
  cut(row, WIDTHS[table])
  if (row.client) cut(row.client, CLIENT_WIDTHS)
  return row
}


// Timestamps are ISO strings in records and 'YYYY-MM-DD HH:MM:SS.mmm' (UTC) in the database.
const toDb = (iso) => String(iso).replace('T', ' ').replace('Z', '')
const fromDb = (s) => (s === null || s === undefined ? null : `${String(s).replace(' ', 'T')}Z`)
const jsonOr = (v, d) => (v === null || v === undefined ? d : typeof v === 'string' ? JSON.parse(v) : v)
const clientOf = (r) => ({ type: r.client_type, name: r.client_name, version: r.client_version })

// {entity_type, entity_id} from ['type', id] or {type, id}; nothing when there is no entity.
function entityOf(entity) {
  if (!entity) return {}
  const [type, id] = Array.isArray(entity) ? entity : [entity.type, entity.id]
  return { entity_type: type, entity_id: id === undefined || id === null ? null : String(id) }
}

// ---- what a caller may write: an unknown enum value is 400; a wrong type, a value that is too long (LIMITS)
// or a missing required field is 422. Each helper copies body[key] to out[key] when the caller sent it.
function optText(body, key, out) {
  const max = LIMITS[key]
  if (body[key] === undefined) return
  const v = body[key]
  if (v === null) { out[key] = null; return }
  if (typeof v !== 'string' && typeof v !== 'number') throw fail(422, `${key} must be text`)
  if (String(v).length > max) throw fail(422, `${key} is limited to ${max} characters`)
  out[key] = String(v)
}
function reqText(body, key, out) {
  const max = LIMITS[key]
  if (body[key] === undefined) return
  if (body[key] === null) throw fail(422, `${key} cannot be null`)
  if (typeof body[key] !== 'string') throw fail(422, `${key} must be text`)
  if (body[key].length > max) throw fail(422, `${key} is limited to ${max} characters`)
  out[key] = body[key]
}
function enumField(body, key, allowed, out) {
  if (body[key] === undefined) return
  if (body[key] === null) throw fail(422, `${key} cannot be null`)
  if (!allowed.includes(body[key])) throw fail(400, `bad ${key}`)
  out[key] = body[key]
}
function strList(v, key, max = 200) {
  if (!Array.isArray(v) || v.length > max || v.some((x) => typeof x !== 'string' || x.length > 200)) throw fail(422, `${key} must be a list of up to ${max} short strings`)
  return v
}
// The fields of a PATCH body: status, external_ref and note, plus the `texts` a type allows.
function checkPatch(body, statuses, texts = []) {
  const out = {}
  enumField(body, 'status', statuses, out)
  optText(body, 'external_ref', out)
  optText(body, 'note', out)
  for (const key of texts) reqText(body, key, out)
  return out
}

const Event = {
  fromRow(r) {
    return {
      id: r.id, app: r.app, env: r.env, ts: fromDb(r.ts), kind: r.kind, code: r.code, surface: r.surface, method: r.method, route: r.route,
      status: r.status, duration_ms: r.duration_ms, client: clientOf(r),
      actor: r.actor, authenticated: !!r.authenticated, message: r.message, detail: jsonOr(r.detail, {}),
      entity_type: r.entity_type, entity_id: r.entity_id, release: r.release, request_id: r.request_id, session: r.session, fingerprint: r.fingerprint,
    }
  },
}

const Group = {
  fromRow(r, extra = {}) {
    return {
      fingerprint: r.fingerprint, app: r.app, kind: r.kind, code: r.code, method: r.method, route: r.route,
      first_seen: fromDb(r.first_seen), last_seen: fromDb(r.last_seen), count: Number(r.count),
      client_types: jsonOr(r.client_types, {}), surfaces: jsonOr(r.surfaces, {}), samples: jsonOr(r.samples, []),
      status: r.status, external_ref: r.external_ref, note: r.note, ...extra,
    }
  },
  checkPatch: (body) => checkPatch(body, GROUP_STATUS),
}

const Feedback = {
  // `contact` (who sent it) only when asked: the API asks only for an admin signed in
  // through the app's own login, never for a key holder. `sender_key` never (SPEC 2).
  // `note` is internal; `reply` is meant for the sender; `updated` is the time of the last PATCH.
  fromRow(r, contact = false) {
    const f = {
      id: r.id, app: r.app, env: r.env, ts: fromDb(r.ts), text_scrubbed: r.text_scrubbed, category: r.category, surface: r.surface, page: r.page,
      client: clientOf(r), actor: r.actor, authenticated: !!r.authenticated,
      last_error: r.last_error, release: r.release, entity_type: r.entity_type, entity_id: r.entity_id, status: r.status,
      external_ref: r.external_ref, note: r.note, reply: r.reply ?? null, updated: fromDb(r.updated),
    }
    if (contact) f.contact = r.contact
    return f
  },
  checkPatch(body) {
    const out = checkPatch(body, FEEDBACK_STATUS)
    optText(body, 'reply', out)
    return out
  },
}

// An item in the review queue. The rules for writing one (SPEC 7, proposal lifecycle) live here.
const Proposal = {
  // what a repeat POST of the same dedupe_key may change, and only while the proposal is open
  REFRESHED: ['title', 'kind', 'severity', 'summary', 'suggested_fix', 'evidence', 'issue_title', 'issue_body', 'public_safe', 'gate_reasons'],
  OPEN: ['new', 'accepted'],

  /** The fields of a POST body that the caller sent, validated. No defaults: create() fills those. */
  check(body) {
    const d = {}
    reqText(body, 'dedupe_key', d)
    reqText(body, 'title', d)
    if (!d.dedupe_key) throw fail(422, 'dedupe_key is required')
    if (!d.title) throw fail(422, 'title is required')
    enumField(body, 'kind', PROPOSAL_KINDS, d)
    if (!d.kind) throw fail(422, 'kind is required')
    enumField(body, 'severity', PROPOSAL_SEVERITY, d)
    enumField(body, 'source', PROPOSAL_SOURCE, d)
    for (const key of ['summary', 'suggested_fix', 'issue_title', 'issue_body']) reqText(body, key, d)
    optText(body, 'note', d)
    optText(body, 'run_id', d)
    if (body.public_safe !== undefined) {
      if (typeof body.public_safe !== 'boolean') throw fail(422, 'public_safe must be true or false')
      d.public_safe = body.public_safe
    }
    const ev = body.evidence
    if (ev !== undefined && ev !== null) {
      if (typeof ev !== 'object' || Array.isArray(ev)) throw fail(422, 'evidence must be an object')
      d.evidence = { fingerprints: strList(ev.fingerprints ?? [], 'evidence.fingerprints'), feedback_ids: strList(ev.feedback_ids ?? [], 'evidence.feedback_ids') }
    }
    if (body.gate_reasons !== undefined && body.gate_reasons !== null) d.gate_reasons = strList(body.gate_reasons, 'gate_reasons', 50)
    return d
  },

  checkPatch: (body) => checkPatch(body, PROPOSAL_STATUS, ['issue_title', 'issue_body']),

  /** A new proposal for `app` from check()ed fields. Defaults: source human, severity medium, issue_title = title. */
  create(app, d) {
    const now = new Date().toISOString()
    return {
      id: crypto.randomUUID(), app, created: now, updated: now, source: 'human', severity: 'medium', summary: '', suggested_fix: '',
      evidence: { fingerprints: [], feedback_ids: [] }, issue_body: '', public_safe: false, gate_reasons: [],
      status: 'new', note: null, seen_count: 1, run_id: null, ...d, issue_title: d.issue_title || d.title,
    }
  },

  /**
   * The changes a repeat POST of the same dedupe_key makes to `current` (`d` from check()). It is always counted.
   * The content is refreshed only while the proposal is open, and only the fields the caller sent, so a person's
   * decision is never overwritten.
   */
  fold(current, d) {
    const changes = { seen_count: current.seen_count + 1, updated: new Date().toISOString() }
    if ('run_id' in d) changes.run_id = d.run_id
    if (Proposal.OPEN.includes(current.status)) for (const k of Proposal.REFRESHED) if (k in d) changes[k] = d[k]
    return changes
  },

  /** Proposal fields as database values. */
  columns(d) {
    const out = { ...d }
    for (const k of ['evidence', 'gate_reasons']) if (k in out) out[k] = JSON.stringify(out[k])
    for (const k of ['created', 'updated']) if (k in out) out[k] = toDb(out[k])
    if ('public_safe' in out) out.public_safe = out.public_safe ? 1 : 0
    return out
  },

  fromRow(r) {
    return {
      id: r.id, app: r.app, created: fromDb(r.created), updated: fromDb(r.updated), source: r.source, dedupe_key: r.dedupe_key,
      title: r.title, kind: r.kind, severity: r.severity, summary: r.summary || '', suggested_fix: r.suggested_fix || '',
      evidence: jsonOr(r.evidence, { fingerprints: [], feedback_ids: [] }), issue_title: r.issue_title || '', issue_body: r.issue_body || '',
      public_safe: !!r.public_safe, gate_reasons: jsonOr(r.gate_reasons, []), status: r.status, external_ref: r.external_ref,
      note: r.note, seen_count: Number(r.seen_count), run_id: r.run_id,
    }
  },
}

/** One request (or tool call) counted in its minute; rollups with the same key add up. */
class Rollup {
  constructor({ app, ts = new Date(), method, route, status, surface, clientType, ms, error }) {
    const dur = Math.round(ms || 0)
    Object.assign(this, fit('rollup', {
      app, minute: `${ts.toISOString().slice(0, 16)}:00Z`, method, route, status_class: `${Math.floor(status / 100)}xx`, surface,
      client_type: clientType, count: 1, error_count: error ? 1 : 0, total_ms: dur, max_ms: dur,
    }))
  }

  get key() { return Rollup.KEY.map((k) => this[k] || '').join('\u0001') }

  merge(o) {
    this.count += o.count; this.error_count += o.error_count; this.total_ms += o.total_ms; this.max_ms = Math.max(this.max_ms, o.max_ms)
  }

  /** Database values, in the order of Rollup.COLUMNS. */
  toRow() {
    return [this.app, toDb(this.minute), this.method || '', this.route || '', this.status_class, this.surface, this.client_type, this.count, this.error_count, this.total_ms, this.max_ms]
  }
}
Rollup.KEY = ['app', 'minute', 'method', 'route', 'status_class', 'surface', 'client_type']
Rollup.COLUMNS = [...Rollup.KEY, 'count', 'error_count', 'total_ms', 'max_ms']
// The hour table (telltale_rollup_hour) has the same columns with `hour` for `minute`.
Rollup.HOUR_COLUMNS = Rollup.COLUMNS.map((c) => (c === 'minute' ? 'hour' : c))
/** The UTC start of the hour a minute falls in: '2026-12-17T14:05:00Z' -> '2026-12-17T14:00:00Z'. */
Rollup.hourOf = (minute) => `${String(minute).replace(' ', 'T').slice(0, 13)}:00:00Z`

/**
 * Minute rollups added up per hour. Each result is a Rollup whose `minute` holds the start of its hour, so its toRow()
 * fills Rollup.HOUR_COLUMNS. Sorted by key, so writers that run at once lock the hour rows in the same order.
 */
function foldToHours(rollups) {
  const by = new Map()
  for (const r of rollups) {
    const h = Object.assign(Object.create(Rollup.prototype), r, { minute: Rollup.hourOf(r.minute) })
    const cur = by.get(h.key)
    if (cur) cur.merge(h); else by.set(h.key, h)
  }
  return [...by.values()].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0))
}

// ---- usage over time (SPEC 7, GET /usage)
const HOUR_MS = 3600e3
const USAGE_BY = ['surface', 'client_type', 'route']
const TOP_ROUTES = 8
const floorHour = (d) => new Date(Math.floor(d.getTime() / HOUR_MS) * HOUR_MS)
const ceilHour = (d) => new Date(Math.ceil(d.getTime() / HOUR_MS) * HOUR_MS)
const isoSeconds = (d) => d.toISOString().replace(/\.\d{3}Z$/, 'Z')

// 'YYYY-MM-DD' of an instant in a time zone (throws RangeError for an unknown zone).
function localDate(tz) {
  const f = new Intl.DateTimeFormat('en-US', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit' })
  return (d) => {
    const p = Object.fromEntries(f.formatToParts(d).map((x) => [x.type, x.value]))
    return `${p.year}-${p.month}-${p.day}`
  }
}

/** Is this traffic in the background (SPEC 7): MCP protocol calls, or a route the app named? */
const isBackground = (r, routes) => (r.surface === 'mcp' && r.method !== 'TOOL') || routes.has(`${r.method} ${r.route}`)

/**
 * The /usage answer from hour rows. `rows` are {hour (ISO), method, route, surface, client_type?, n, e, ms, mx}, summed
 * per hour and already limited to [since, until), both whole hours. Background rows are dropped unless asked for, routes
 * past the busiest 8 fold into `other`, and hours are grouped into buckets: UTC hours, or local days in `tz` (an hour
 * belongs to the day its start falls in). Every bucket of the window is listed.
 */
function usageOf(rows, { app, since, until, bucket, by, tz, background, backgroundRoutes = [] }) {
  const bg = new Set(backgroundRoutes)
  const kept = background === 'include' ? rows : rows.filter((r) => !isBackground(r, bg))
  const keyOf = by === 'route' ? (r) => `${r.method} ${r.route}`.trim() : (r) => r[by]
  const totals = new Map()
  for (const r of kept) totals.set(keyOf(r), (totals.get(keyOf(r)) || 0) + r.n)
  const ranked = [...totals].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0)).map(([k]) => k)
  let keys = ranked
  let fold = (k) => k
  if (by === 'route' && ranked.length > TOP_ROUTES) {
    const top = new Set(ranked.slice(0, TOP_ROUTES))
    keys = [...ranked.slice(0, TOP_ROUTES), 'other']
    fold = (k) => (top.has(k) ? k : 'other')
  }
  // bucket starts: every hour, or every local date from the first hour's to the last hour's
  const starts = []
  let label = isoSeconds
  if (bucket === 'hour') {
    for (let t = since.getTime(); t < until.getTime(); t += HOUR_MS) starts.push(isoSeconds(new Date(t)))
  } else {
    const local = localDate(tz)
    const memo = new Map()
    label = (d) => { const k = d.getTime(); if (!memo.has(k)) memo.set(k, local(d)); return memo.get(k) }
    const last = Date.parse(`${local(new Date(until.getTime() - HOUR_MS))}T00:00:00Z`)
    for (let t = Date.parse(`${local(since)}T00:00:00Z`); t <= last; t += 86400e3) starts.push(new Date(t).toISOString().slice(0, 10))
  }
  const buckets = new Map(starts.map((s) => [s, { start: s, requests: 0, errors: 0, ms: 0, max: 0, by: new Map() }]))
  for (const r of kept) {
    const b = buckets.get(label(new Date(r.hour)))
    if (!b) continue
    b.requests += r.n; b.errors += r.e; b.ms += r.ms; b.max = Math.max(b.max, r.mx)
    const k = fold(keyOf(r))
    const part = b.by.get(k) || { requests: 0, errors: 0 }
    part.requests += r.n; part.errors += r.e
    b.by.set(k, part)
  }
  return {
    app: app || null, since: isoSeconds(since), until: isoSeconds(until), bucket, by, tz, background, keys,
    buckets: [...buckets.values()].map((b) => ({
      start: b.start, requests: b.requests, errors: b.errors,
      avg_ms: b.requests ? Math.floor((2 * b.ms + b.requests) / (2 * b.requests)) : null, // rounded half up
      max_ms: b.requests ? b.max : null,
      by: Object.fromEntries(keys.filter((k) => b.by.has(k)).map((k) => [k, b.by.get(k)])),
    })),
  }
}

module.exports = {
  KINDS, SURFACES, CATEGORIES, DETAIL_KEYS, GROUP_STATUS, FEEDBACK_STATUS, PROPOSAL_STATUS, PROPOSAL_KINDS, LIMITS,
  requestMethod, fit, toDb, fromDb, jsonOr, entityOf, Event, Group, Feedback, Proposal, Rollup,
  foldToHours, usageOf, USAGE_BY, floorHour, ceilHour, localDate,
}
