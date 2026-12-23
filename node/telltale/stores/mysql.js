'use strict'
// MySQL store (SPEC 2, 3.2). Own small pool (connectionLimit 2) so it never competes with the host's pool.
// Tables: telltale_event, telltale_rollup, telltale_rollup_hour, telltale_feedback, telltale_grp, telltale_proposal,
// telltale_meta (created idempotently).
// Schema version 5 (v1 + telltale_proposal; feedback keeps only its scrubbed text, v3; feedback sender_key, reply and
// updated, v4; telltale_rollup_hour, v5). Opening an older database creates the missing tables, drops the feedback `text`
// column, adds the v4 feedback columns and index, and sets the version; backfill.js copies minute history into the new
// hour table. This store never sets sender_key (Python only for now).
// MysqlStore holds the pool, the writes and the cross-type reads; store.groups, store.feedback and store.proposals
// each hold one record type. Reads and changes by id take {app}, so one app never reaches another app's rows.
const { toDb, fromDb, jsonOr, Event, Group, Feedback, Proposal, Rollup, foldToHours, usageOf, floorHour, ceilHour } = require('../records.js')
const { backfillHours } = require('../backfill.js')

const SCHEMA_VERSION = 5
const DAY = 86400e3

const safeKey = (k) => String(k).replace(/["\\]/g, '_').slice(0, 64)

const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS telltale_event (
    id CHAR(36) NOT NULL PRIMARY KEY, app VARCHAR(64) NOT NULL, env VARCHAR(16) NOT NULL, ts DATETIME(3) NOT NULL,
    kind VARCHAR(16) NOT NULL, code VARCHAR(100) NOT NULL, surface VARCHAR(8) NOT NULL, method VARCHAR(16) NULL, route VARCHAR(255) NULL,
    status SMALLINT NULL, duration_ms INT NULL, client_type VARCHAR(16) NOT NULL, client_name VARCHAR(100) NULL, client_version VARCHAR(50) NULL,
    actor VARCHAR(16) NULL, authenticated TINYINT(1) NOT NULL DEFAULT 0, message VARCHAR(500) NULL, detail JSON NULL,
    entity_type VARCHAR(64) NULL, entity_id VARCHAR(128) NULL, \`release\` VARCHAR(100) NULL, request_id VARCHAR(100) NULL,
    session VARCHAR(64) NULL, fingerprint CHAR(16) NOT NULL,
    KEY ix_tt_event_ts (ts), KEY ix_tt_event_fp (fingerprint, ts)
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`,
  `CREATE TABLE IF NOT EXISTS telltale_rollup (
    app VARCHAR(64) NOT NULL, minute DATETIME NOT NULL, method VARCHAR(16) NOT NULL DEFAULT '', route VARCHAR(255) NOT NULL DEFAULT '',
    status_class CHAR(3) NOT NULL, surface VARCHAR(8) NOT NULL, client_type VARCHAR(16) NOT NULL,
    \`count\` INT UNSIGNED NOT NULL DEFAULT 0, error_count INT UNSIGNED NOT NULL DEFAULT 0, total_ms BIGINT UNSIGNED NOT NULL DEFAULT 0, max_ms INT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (app, minute, method, route, status_class, surface, client_type), KEY ix_tt_rollup_minute (minute)
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`,
  `CREATE TABLE IF NOT EXISTS telltale_rollup_hour (
    app VARCHAR(64) NOT NULL, hour DATETIME NOT NULL, method VARCHAR(16) NOT NULL DEFAULT '', route VARCHAR(255) NOT NULL DEFAULT '',
    status_class CHAR(3) NOT NULL, surface VARCHAR(8) NOT NULL, client_type VARCHAR(16) NOT NULL,
    \`count\` INT UNSIGNED NOT NULL DEFAULT 0, error_count INT UNSIGNED NOT NULL DEFAULT 0, total_ms BIGINT UNSIGNED NOT NULL DEFAULT 0, max_ms INT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (app, hour, method, route, status_class, surface, client_type), KEY ix_tt_rollup_hour_hour (hour)
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`,
  `CREATE TABLE IF NOT EXISTS telltale_feedback (
    id CHAR(36) NOT NULL PRIMARY KEY, app VARCHAR(64) NOT NULL, env VARCHAR(16) NOT NULL, ts DATETIME(3) NOT NULL,
    text_scrubbed TEXT NOT NULL, category VARCHAR(16) NULL, surface VARCHAR(8) NOT NULL, page VARCHAR(255) NULL,
    client_type VARCHAR(16) NOT NULL, client_name VARCHAR(100) NULL, client_version VARCHAR(50) NULL, actor VARCHAR(16) NULL,
    authenticated TINYINT(1) NOT NULL DEFAULT 0, contact VARCHAR(255) NULL, last_error CHAR(16) NULL, \`release\` VARCHAR(100) NULL,
    entity_type VARCHAR(64) NULL, entity_id VARCHAR(128) NULL, status VARCHAR(16) NOT NULL DEFAULT 'new',
    external_ref VARCHAR(500) NULL, note VARCHAR(1000) NULL,
    sender_key VARCHAR(16) NULL, reply VARCHAR(1000) NULL, updated DATETIME(3) NULL,
    KEY ix_tt_fb_ts (ts), KEY ix_tt_fb_sender (app, sender_key, ts)
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`,
  `CREATE TABLE IF NOT EXISTS telltale_grp (
    fingerprint CHAR(16) NOT NULL PRIMARY KEY, app VARCHAR(64) NOT NULL, kind VARCHAR(16) NOT NULL, code VARCHAR(100) NOT NULL,
    method VARCHAR(16) NULL, route VARCHAR(255) NULL, first_seen DATETIME(3) NOT NULL, last_seen DATETIME(3) NOT NULL,
    \`count\` BIGINT UNSIGNED NOT NULL DEFAULT 0, client_types JSON NOT NULL, surfaces JSON NOT NULL, samples JSON NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'new', external_ref VARCHAR(500) NULL, note VARCHAR(1000) NULL, KEY ix_tt_grp_status (status)
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`,
  `CREATE TABLE IF NOT EXISTS telltale_proposal (
    id CHAR(36) NOT NULL PRIMARY KEY, app VARCHAR(64) NOT NULL, created DATETIME(3) NOT NULL, updated DATETIME(3) NOT NULL,
    source VARCHAR(16) NOT NULL, dedupe_key VARCHAR(100) NOT NULL, title VARCHAR(200) NOT NULL, kind VARCHAR(24) NOT NULL,
    severity VARCHAR(8) NOT NULL, summary TEXT NULL, suggested_fix TEXT NULL, evidence JSON NOT NULL,
    issue_title VARCHAR(200) NULL, issue_body TEXT NULL, public_safe TINYINT(1) NOT NULL DEFAULT 0, gate_reasons JSON NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'new', external_ref VARCHAR(500) NULL, note VARCHAR(1000) NULL,
    seen_count INT NOT NULL DEFAULT 1, run_id VARCHAR(100) NULL,
    UNIQUE KEY ux_tt_proposal_dedupe (app, dedupe_key), KEY ix_tt_proposal_status (app, status)
  ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`,
  `CREATE TABLE IF NOT EXISTS telltale_meta (k VARCHAR(64) NOT NULL PRIMARY KEY, v BIGINT NOT NULL DEFAULT 0) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`,
]
// v4: the feedback columns and index an older table gets (the same as Python's stores/schema.py)
const FEEDBACK_V4 = { sender_key: 'sender_key VARCHAR(16) NULL', reply: 'reply VARCHAR(1000) NULL', updated: 'updated DATETIME(3) NULL' }

// MySQL errors that mean "this row is wrong", not "the database is unavailable". The buffer drops such rows
// instead of retrying them (err.badData).
const DATA_ERRNO = new Set([1048, 1264, 1265, 1292, 1366, 1406, 3140])
const isDataError = (e) => !!e && (DATA_ERRNO.has(e.errno) || /^22/.test(e.sqlState || ''))

// Rollup writes add to the counts, in the minute table and the hour table alike.
const cols = (list) => list.map((c) => `\`${c}\``).join(', ')
const ADD_COUNTS = 'ON DUPLICATE KEY UPDATE `count`=`count`+VALUES(`count`), error_count=error_count+VALUES(error_count), total_ms=total_ms+VALUES(total_ms), max_ms=GREATEST(max_ms, VALUES(max_ms))'

const strings = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === 'string') : [])
// " AND app = ?" and its parameter, or nothing when no app is named (a store that holds one app).
const andApp = (app, col = 'app') => (app ? { sql: ` AND ${col} = ?`, params: [app] } : { sql: '', params: [] })

// One row of `table` by its key, within `app`; `patch` (already validated columns) is applied first. null when there is no such row.
async function updateRow(pool, table, key, id, patch, app) {
  const a = andApp(app)
  const cols = Object.keys(patch)
  if (cols.length) await pool.query(`UPDATE ${table} SET ${cols.map((c) => `\`${c}\` = ?`).join(', ')} WHERE ${key} = ?${a.sql}`, [...cols.map((c) => patch[c]), id, ...a.params])
  const [[r]] = await pool.query(`SELECT * FROM ${table} WHERE ${key} = ?${a.sql}`, [id, ...a.params])
  return r || null
}

class GroupStore {
  constructor(store) { this.store = store }

  /** Groups with events in the window, most events first. Each has window_count and error_rate. */
  async list({ app, since, until, status, kind, limit = 50, offset = 0 }) {
    const pool = await this.store.ready()
    const a = andApp(app)
    const where = []
    const params = [toDb(since.toISOString()), toDb(until.toISOString()), ...a.params]
    if (app) { where.push('g.app = ?'); params.push(app) }
    if (status) { where.push('g.status = ?'); params.push(status) }
    if (kind) { where.push('g.kind = ?'); params.push(kind) }
    params.push(limit, offset)
    const [rows] = await pool.query(
      `SELECT g.*, w.window_count FROM (SELECT fingerprint, COUNT(*) AS window_count FROM telltale_event WHERE ts >= ? AND ts <= ?${a.sql} GROUP BY fingerprint) w
       JOIN telltale_grp g ON g.fingerprint = w.fingerprint ${where.length ? 'WHERE ' + where.join(' AND ') : ''}
       ORDER BY w.window_count DESC, g.last_seen DESC, g.fingerprint LIMIT ? OFFSET ?`, params)
    const req = await this._routeRequests(pool, app, since, until)
    return rows.map((r) => {
      const n = req.get(`${r.method || ''}\u0001${r.route || ''}`)
      const wc = Number(r.window_count)
      return Group.fromRow(r, { window_count: wc, error_rate: r.method && r.route && n ? Math.min(1, Math.round((wc / n) * 10000) / 10000) : null })
    })
  }

  async _routeRequests(pool, app, since, until) {
    const a = andApp(app)
    const [rows] = await pool.query(`SELECT method, route, SUM(\`count\`) AS n FROM telltale_rollup WHERE minute >= ? AND minute <= ?${a.sql} GROUP BY method, route`,
      [toDb(`${since.toISOString().slice(0, 16)}:00Z`), toDb(until.toISOString()), ...a.params])
    return new Map(rows.map((r) => [`${r.method}\u0001${r.route}`, Number(r.n)]))
  }

  /** One group with its sample events (newest first), or null. */
  async get(fp, { app } = {}) {
    const pool = await this.store.ready()
    const a = andApp(app)
    const [[r]] = await pool.query(`SELECT * FROM telltale_grp WHERE fingerprint = ?${a.sql}`, [fp, ...a.params])
    if (!r) return null
    const g = Group.fromRow(r)
    let samples = []
    if (g.samples.length) {
      const [rows] = await pool.query(`SELECT * FROM telltale_event WHERE id IN (?)${a.sql} ORDER BY ts DESC`, [g.samples, ...a.params])
      samples = rows.map(Event.fromRow)
    }
    return { ...g, samples }
  }

  /** patch: {status?, external_ref?, note?}. Returns the group, or null. */
  async update(fp, patch, { app } = {}) {
    const r = await updateRow(await this.store.ready(), 'telltale_grp', 'fingerprint', fp, patch, app)
    return r && Group.fromRow(r)
  }

  // Part of the event write: add a batch of events to their groups (first/last seen, counts, up to 5 sample ids).
  // A resolved group that gets a new event goes back to new.
  async fold(conn, events) {
    const by = new Map()
    for (const e of events) {
      let g = by.get(e.fingerprint)
      if (!g) { g = { e, first: e.ts, last: e.ts, n: 0, ct: {}, sf: {}, ids: [] }; by.set(e.fingerprint, g) }
      g.n++
      if (e.ts < g.first) g.first = e.ts
      if (e.ts > g.last) g.last = e.ts
      const ct = safeKey(e.client.type); const sf = safeKey(e.surface)
      g.ct[ct] = (g.ct[ct] || 0) + 1
      g.sf[sf] = (g.sf[sf] || 0) + 1
      g.ids.push(e.id)
    }
    for (const [fp, g] of by) {
      const bump = (col, map) => {
        const keys = Object.keys(map)
        const sql = `JSON_SET(${col}${keys.map(() => `, ?, COALESCE(JSON_EXTRACT(${col}, ?), 0) + ?`).join('')})`
        const params = keys.flatMap((k) => [`$."${k}"`, `$."${k}"`, map[k]])
        return { sql, params }
      }
      const a = bump('client_types', g.ct)
      const b = bump('surfaces', g.sf)
      await conn.query(
        `INSERT INTO telltale_grp (fingerprint, app, kind, code, method, route, first_seen, last_seen, \`count\`, client_types, surfaces, samples, status)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', 'new')
         ON DUPLICATE KEY UPDATE
           note = IF(status = 'resolved', LEFT(CONCAT('regressed: ', COALESCE(note, '')), 1000), note),
           status = IF(status = 'resolved', 'new', status),
           first_seen = LEAST(first_seen, VALUES(first_seen)), last_seen = GREATEST(last_seen, VALUES(last_seen)),
           \`count\` = \`count\` + VALUES(\`count\`),
           client_types = ${a.sql}, surfaces = ${b.sql}`,
        [fp, g.e.app, g.e.kind, g.e.code, g.e.method, g.e.route, toDb(g.first), toDb(g.last), g.n, JSON.stringify(g.ct), JSON.stringify(g.sf), ...a.params, ...b.params]
      )
      const [[row]] = await conn.query('SELECT samples FROM telltale_grp WHERE fingerprint = ? FOR UPDATE', [fp])
      const samples = jsonOr(row.samples, []).concat(g.ids).slice(-5)
      await conn.query('UPDATE telltale_grp SET samples = ? WHERE fingerprint = ?', [JSON.stringify(samples), fp])
    }
  }
}

class FeedbackStore {
  constructor(store) { this.store = store }

  // Part of the batch write.
  async write(conn, feedback) {
    await conn.query(
      'INSERT IGNORE INTO telltale_feedback (id, app, env, ts, text_scrubbed, category, surface, page, client_type, client_name, client_version, actor, authenticated, contact, last_error, `release`, entity_type, entity_id, status, external_ref, note) VALUES ?',
      [feedback.map((f) => [f.id, f.app, f.env, toDb(f.ts), f.text_scrubbed, f.category, f.surface, f.page, f.client.type, f.client.name, f.client.version, f.actor, f.authenticated ? 1 : 0, f.contact, f.last_error, f.release, f.entity_type, f.entity_id, f.status || 'new', f.external_ref, f.note])]
    )
  }

  async list({ app, since, status, contact = false, limit = 50, offset = 0 }) {
    const pool = await this.store.ready()
    const a = andApp(app)
    const params = [toDb(since.toISOString()), ...a.params]
    let w = a.sql
    if (status) { w += ' AND status = ?'; params.push(status) }
    params.push(limit, offset)
    const [rows] = await pool.query(`SELECT * FROM telltale_feedback WHERE ts >= ?${w} ORDER BY ts DESC, id LIMIT ? OFFSET ?`, params)
    return rows.map((r) => Feedback.fromRow(r, contact))
  }

  async get(id, { app, contact = false } = {}) {
    const pool = await this.store.ready()
    const a = andApp(app)
    const [[r]] = await pool.query(`SELECT * FROM telltale_feedback WHERE id = ?${a.sql}`, [id, ...a.params])
    return r ? Feedback.fromRow(r, contact) : null
  }

  /** patch: {status?, external_ref?, note?, reply?}. Any change also sets `updated` to now. Returns the feedback item, or null. */
  async update(id, patch, { app, contact = false } = {}) {
    const stamped = Object.keys(patch).length ? { ...patch, updated: toDb(new Date().toISOString()) } : patch
    const r = await updateRow(await this.store.ready(), 'telltale_feedback', 'id', id, stamped, app)
    return r && Feedback.fromRow(r, contact)
  }
}

class ProposalStore {
  constructor(store) { this.store = store }

  async list({ app, status, kind, since, limit = 50, offset = 0 }) {
    const pool = await this.store.ready()
    const where = []; const params = []
    if (app) { where.push('app = ?'); params.push(app) }
    if (status) { where.push('status = ?'); params.push(status) }
    if (kind) { where.push('kind = ?'); params.push(kind) }
    if (since) { where.push('updated >= ?'); params.push(toDb(since.toISOString())) }
    params.push(limit, offset)
    const [rows] = await pool.query(`SELECT * FROM telltale_proposal ${where.length ? 'WHERE ' + where.join(' AND ') : ''} ORDER BY updated DESC, id LIMIT ? OFFSET ?`, params)
    return rows.map(Proposal.fromRow)
  }

  /** One proposal plus the groups and feedback items (of the same app) its evidence points at, or null. */
  async get(id, { app } = {}) {
    const pool = await this.store.ready()
    const a = andApp(app)
    const [[r]] = await pool.query(`SELECT * FROM telltale_proposal WHERE id = ?${a.sql}`, [id, ...a.params])
    if (!r) return null
    const p = Proposal.fromRow(r)
    const fps = strings(p.evidence.fingerprints)
    const fids = strings(p.evidence.feedback_ids)
    const groups = fps.length ? (await pool.query('SELECT * FROM telltale_grp WHERE fingerprint IN (?) AND app = ? ORDER BY last_seen DESC', [fps, r.app]))[0].map((g) => Group.fromRow(g)) : []
    const feedback = fids.length ? (await pool.query('SELECT * FROM telltale_feedback WHERE id IN (?) AND app = ? ORDER BY ts DESC', [fids, r.app]))[0].map((f) => Feedback.fromRow(f)) : []
    return { ...p, groups, feedback }
  }

  /**
   * Insert by (app, dedupe_key), or fold a repeat into the existing one (Proposal.fold says what changes).
   * `data` is what Proposal.check() returned. Returns [proposal, created].
   */
  async upsert(data, { app }) {
    const pool = await this.store.ready()
    const set = (cols) => Object.keys(cols).map((c) => `\`${c}\` = ?`).join(', ')
    for (let attempt = 0; attempt < 2; attempt++) {
      const conn = await pool.getConnection()
      try {
        await conn.beginTransaction()
        const [[cur]] = await conn.query('SELECT * FROM telltale_proposal WHERE app = ? AND dedupe_key = ? FOR UPDATE', [app, data.dedupe_key])
        const cols = Proposal.columns(cur ? Proposal.fold(Proposal.fromRow(cur), data) : Proposal.create(app, data))
        if (cur) await conn.query(`UPDATE telltale_proposal SET ${set(cols)} WHERE id = ?`, [...Object.values(cols), cur.id])
        else await conn.query(`INSERT INTO telltale_proposal SET ${set(cols)}`, Object.values(cols))
        const [[row]] = await conn.query('SELECT * FROM telltale_proposal WHERE app = ? AND dedupe_key = ?', [app, data.dedupe_key])
        await conn.commit()
        return [Proposal.fromRow(row), !cur]
      } catch (err) {
        try { await conn.rollback() } catch { /* ignore */ }
        if (err && err.code === 'ER_DUP_ENTRY' && attempt === 0) continue // lost a race on the unique key: retry as an update
        throw err
      } finally { conn.release() }
    }
  }

  /**
   * patch: {status?, external_ref?, note?, issue_title?, issue_body?}. Returns the proposal, or null.
   * status=issued with an external_ref also marks the evidence groups and feedback (same app) as issued.
   */
  async update(id, patch, { app } = {}) {
    const pool = await this.store.ready()
    const a = andApp(app)
    const conn = await pool.getConnection()
    try {
      await conn.beginTransaction()
      const [[cur]] = await conn.query(`SELECT * FROM telltale_proposal WHERE id = ?${a.sql} FOR UPDATE`, [id, ...a.params])
      if (!cur) { await conn.rollback(); return null }
      const cols = Object.keys(patch)
      const now = toDb(new Date().toISOString())
      await conn.query(`UPDATE telltale_proposal SET updated = ?${cols.map((c) => `, \`${c}\` = ?`).join('')} WHERE id = ?`, [now, ...cols.map((c) => patch[c]), id])
      const [[row]] = await conn.query('SELECT * FROM telltale_proposal WHERE id = ?', [id])
      if (patch.status === 'issued' && row.external_ref) {
        const ev = jsonOr(row.evidence, {})
        const fps = strings(ev.fingerprints)
        const fids = strings(ev.feedback_ids)
        if (fps.length) await conn.query("UPDATE telltale_grp SET status = 'issued', external_ref = ? WHERE fingerprint IN (?) AND app = ?", [row.external_ref, fps, row.app])
        if (fids.length) await conn.query("UPDATE telltale_feedback SET status = 'issued', external_ref = ? WHERE id IN (?) AND app = ?", [row.external_ref, fids, row.app])
      }
      await conn.commit()
      return Proposal.fromRow(row)
    } catch (err) {
      try { await conn.rollback() } catch { /* ignore */ }
      throw err
    } finally { conn.release() }
  }
}

class MysqlStore {
  /** opts: {url} or {pool} (an existing mysql2/promise pool; then telltale does not own it), plus {app, logger}. */
  constructor({ url, pool, app, connectionLimit = 2, logger = console }) {
    this.name = 'sql'
    this.app = app
    this.logger = logger
    if (pool) { this.pool = pool; this.ownsPool = false } else {
      if (!url) throw new Error('telltale: TELLTALE_DB_URL is required for the sql store')
      const mysql = require('mysql2/promise')
      this.pool = mysql.createPool({ uri: url, connectionLimit, waitForConnections: true, queueLimit: 100, timezone: 'Z', dateStrings: true })
      this.ownsPool = true
    }
    this._ready = null
    this.groups = new GroupStore(this)
    this.feedback = new FeedbackStore(this)
    this.proposals = new ProposalStore(this)
  }

  /** Create missing tables, migrate an older database (both idempotent) and set the schema version. Every call below does
   * this first. It runs DDL only for what is missing, so a login without CREATE and ALTER works once the tables exist
   * (SPEC 2): MySQL refuses CREATE TABLE IF NOT EXISTS to such a login even when the table is there. */
  init() {
    if (!this._ready) {
      this._ready = (async () => {
        const [have] = await this.pool.query('SELECT table_name AS t FROM information_schema.tables WHERE table_schema = DATABASE()')
        const exists = new Set(have.map((r) => r.t))
        for (const ddl of SCHEMA) if (!exists.has(/CREATE TABLE IF NOT EXISTS (\w+)/.exec(ddl)[1])) await this.pool.query(ddl)
        // v3: the original feedback text is no longer stored
        const [[raw]] = await this.pool.query("SELECT COUNT(*) AS n FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback' AND column_name = 'text'")
        if (Number(raw.n)) await this.pool.query('ALTER TABLE telltale_feedback DROP COLUMN `text`')
        // v4: a sender key, a reply to the sender, and when the note last changed
        const [cols] = await this.pool.query("SELECT column_name AS c FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback'")
        const haveCols = new Set(cols.map((r) => r.c))
        for (const [name, ddl] of Object.entries(FEEDBACK_V4)) if (!haveCols.has(name)) await this.pool.query(`ALTER TABLE telltale_feedback ADD COLUMN ${ddl}`)
        const [[ix]] = await this.pool.query("SELECT COUNT(*) AS n FROM information_schema.statistics WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback' AND index_name = 'ix_tt_fb_sender'")
        if (!Number(ix.n)) await this.pool.query('ALTER TABLE telltale_feedback ADD KEY ix_tt_fb_sender (app, sender_key, ts)')
        await this.pool.query("INSERT INTO telltale_meta (k, v) VALUES ('version', ?) ON DUPLICATE KEY UPDATE v = GREATEST(v, VALUES(v))", [SCHEMA_VERSION])
        // upgrade only, and never in the way: a failure leaves the hour table to fill from new writes
        if (this.app) await backfillHours(this.pool, this.app).catch((e) => this.logger.warn(`telltale: copying minute history into the hour table failed: ${e.message}`))
      })().catch((e) => { this._ready = null; throw e })
    }
    return this._ready
  }

  async ready() { await this.init(); return this.pool }

  async close() {
    if (this.ownsPool && !this.closed) { this.closed = true; await this.pool.end() }
  }

  // ------------------------------------------------------------------ writes
  /** One transaction for a buffer flush. Throws on failure; err.badData marks an error caused by the data itself. */
  async writeBatch({ events = [], rollups = [], feedback = [] }) {
    const pool = await this.ready()
    const conn = await pool.getConnection()
    try {
      await conn.beginTransaction()
      if (events.length) {
        await conn.query(
          'INSERT IGNORE INTO telltale_event (id, app, env, ts, kind, code, surface, method, route, status, duration_ms, client_type, client_name, client_version, actor, authenticated, message, detail, entity_type, entity_id, `release`, request_id, session, fingerprint) VALUES ?',
          [events.map((e) => [e.id, e.app, e.env, toDb(e.ts), e.kind, e.code, e.surface, e.method, e.route, e.status, e.duration_ms, e.client.type, e.client.name, e.client.version, e.actor, e.authenticated ? 1 : 0, e.message, JSON.stringify(e.detail || {}), e.entity_type, e.entity_id, e.release, e.request_id, e.session, e.fingerprint])]
        )
        await this.groups.fold(conn, events)
      }
      if (rollups.length) {
        await conn.query(`INSERT INTO telltale_rollup (${cols(Rollup.COLUMNS)}) VALUES ? ${ADD_COUNTS}`, [rollups.map((r) => r.toRow())])
        // the same counts into their hours, so the hour table is always complete (SPEC 2)
        await conn.query(`INSERT INTO telltale_rollup_hour (${cols(Rollup.HOUR_COLUMNS)}) VALUES ? ${ADD_COUNTS}`, [foldToHours(rollups).map((r) => r.toRow())])
      }
      if (feedback.length) await this.feedback.write(conn, feedback)
      await conn.commit()
    } catch (err) {
      try { await conn.rollback() } catch { /* ignore */ }
      if (isDataError(err)) err.badData = true
      throw err
    } finally {
      conn.release()
    }
  }

  /**
   * Retention, for this store's app only: delete events and rollups older than `days`, and groups still `new` whose last
   * event is that old. Feedback notes and their pictures are never deleted, read or not. Hour rows go only when
   * `archiveDays` is set (0 keeps them forever). Returns the number of rows deleted.
   */
  async prune(days, archiveDays = 0) {
    if (!this.app) return 0
    const pool = await this.ready()
    const cutoff = toDb(new Date(Date.now() - days * 86400e3).toISOString())
    let n = 0
    for (const sql of [
      'DELETE FROM telltale_event WHERE app = ? AND ts < ?',
      'DELETE FROM telltale_rollup WHERE app = ? AND minute < ?',
      "DELETE FROM telltale_grp WHERE app = ? AND status = 'new' AND last_seen < ?",
    ]) n += (await pool.query(sql, [this.app, cutoff]))[0].affectedRows || 0
    if (archiveDays > 0) {
      const archived = toDb(new Date(Date.now() - archiveDays * DAY).toISOString())
      n += (await pool.query('DELETE FROM telltale_rollup_hour WHERE app = ? AND hour < ?', [this.app, archived]))[0].affectedRows || 0
    }
    return n
  }

  // ------------------------------------------------------------------ cross-type reads
  /** Distinct app names that have any data (used when the caller does not name an app). */
  async apps() {
    const pool = await this.ready()
    const [rows] = await pool.query('SELECT app FROM telltale_event UNION SELECT app FROM telltale_rollup UNION SELECT app FROM telltale_rollup_hour UNION SELECT app FROM telltale_feedback UNION SELECT app FROM telltale_grp UNION SELECT app FROM telltale_proposal ORDER BY app')
    return rows.map((r) => r.app)
  }

  async meta() {
    const pool = await this.ready()
    const [[r]] = await pool.query("SELECT v FROM telltale_meta WHERE k = 'version'")
    const [old] = await pool.query('SELECT app, MIN(hour) AS h FROM telltale_rollup_hour GROUP BY app')
    return { schema_version: r ? Number(r.v) : 1, apps: await this.apps(), oldest_hours: Object.fromEntries(old.map((o) => [o.app, fromDb(o.h)])) }
  }

  async health() {
    try { await this.pool.query('SELECT 1'); return { ok: true, store: this.name } } catch { return { ok: false, store: this.name } }
  }

  /**
   * Totals for a window. Requests come from the hour table, over the window rounded out to whole hours (SPEC 7). Error
   * counts come from events, kept `retentionDays` (0: forever): `events_since` says where they start.
   */
  async summary({ app, since, until, retentionDays = 90 }) {
    const pool = await this.ready()
    const s = toDb(since.toISOString()); const u = toDb(until.toISOString())
    const hours = [toDb(floorHour(since).toISOString()), toDb(ceilHour(until).toISOString())]
    const a = andApp(app)
    const [[tot]] = await pool.query(`SELECT COALESCE(SUM(\`count\`),0) AS n FROM telltale_rollup_hour WHERE hour >= ? AND hour < ?${a.sql}`, [...hours, ...a.params])
    const [kinds] = await pool.query(`SELECT kind, COUNT(*) AS n FROM telltale_event WHERE ts >= ? AND ts <= ?${a.sql} GROUP BY kind`, [s, u, ...a.params])
    const [cts] = await pool.query(`SELECT client_type, SUM(\`count\`) AS n, SUM(error_count) AS e FROM telltale_rollup_hour WHERE hour >= ? AND hour < ?${a.sql} GROUP BY client_type`, [...hours, ...a.params])
    const [[fb]] = await pool.query(`SELECT COUNT(*) AS total, COALESCE(SUM(status = 'new'),0) AS n FROM telltale_feedback WHERE ts >= ? AND ts <= ?${a.sql}`, [s, u, ...a.params])
    const [[pr]] = await pool.query(`SELECT COUNT(*) AS total, COALESCE(SUM(status = 'new'),0) AS n FROM telltale_proposal WHERE 1 = 1${a.sql}`, a.params)
    return {
      app: app || null, since: since.toISOString(), until: until.toISOString(),
      events_since: (retentionDays > 0 && Date.now() - retentionDays * DAY > since ? new Date(Date.now() - retentionDays * DAY) : since).toISOString(),
      requests: Number(tot.n),
      errors_by_kind: Object.fromEntries(kinds.map((r) => [r.kind, Number(r.n)])),
      by_client_type: Object.fromEntries(cts.map((r) => [r.client_type, { requests: Number(r.n), errors: Number(r.e) }])),
      top_groups: await this.groups.list({ app, since, until, limit: 10 }),
      feedback: { new: Number(fb.n), total: Number(fb.total) },
      proposals: { new: Number(pr.n), total: Number(pr.total) },
      dropped_records: 0, // the API fills this from the running process's buffer
    }
  }

  /**
   * Requests over time (GET /usage). `since` and `until` are whole hours; the rest is what usageOf (records.js) takes.
   * Reads only the hour table.
   */
  async usage({ app, since, until, by, ...opts }) {
    const pool = await this.ready()
    const a = andApp(app)
    const group = ['hour', 'method', 'route', 'surface', ...(by === 'client_type' ? ['client_type'] : [])].join(', ')
    const [rows] = await pool.query(
      `SELECT ${group}, SUM(\`count\`) AS n, SUM(error_count) AS e, SUM(total_ms) AS ms, MAX(max_ms) AS mx
       FROM telltale_rollup_hour WHERE hour >= ? AND hour < ?${a.sql} GROUP BY ${group}`,
      [toDb(since.toISOString()), toDb(until.toISOString()), ...a.params])
    const parsed = rows.map((r) => ({ ...r, hour: fromDb(r.hour), n: Number(r.n), e: Number(r.e), ms: Number(r.ms), mx: Number(r.mx) }))
    return usageOf(parsed, { app, since, until, by, ...opts })
  }

  /**
   * Items needing attention, newest first. status 'open' = proposal new/accepted, group new, feedback new/triaged;
   * any other value filters every type to that exact status. `since` applies only when given.
   */
  async queue({ app, status = 'open', since, limit = 50, offset = 0 }) {
    const pool = await this.ready()
    const part = (sql, open, tsCol) => {
      const params = []
      let w = status === 'open' ? `status IN (${open.map((x) => `'${x}'`).join(',')})` : 'status = ?'
      if (status !== 'open') params.push(status)
      if (app) { w += ' AND app = ?'; params.push(app) }
      if (since) { w += ` AND ${tsCol} >= ?`; params.push(toDb(since.toISOString())) }
      return { sql: sql.replace('@W', w), params }
    }
    const parts = [
      part("SELECT 'proposal' AS type, id, app, title, status, severity, NULL AS cnt, updated AS ts FROM telltale_proposal WHERE @W", ['new', 'accepted'], 'updated'),
      part("SELECT 'group' AS type, fingerprint AS id, app, CONCAT_WS(' ', kind, code, NULLIF(method, ''), NULLIF(route, '')) AS title, status, NULL AS severity, `count` AS cnt, last_seen AS ts FROM telltale_grp WHERE @W", ['new'], 'last_seen'),
      part("SELECT 'feedback' AS type, id, app, text_scrubbed AS title, status, NULL AS severity, NULL AS cnt, ts FROM telltale_feedback WHERE @W", ['new', 'triaged'], 'ts'),
    ]
    const [rows] = await pool.query(
      `SELECT * FROM (${parts.map((p) => `(${p.sql})`).join(' UNION ALL ')}) q ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?`,
      [...parts.flatMap((p) => p.params), limit, offset])
    return rows.map((r) => {
      const title = r.type === 'feedback' ? String(r.title || '').split(/\s+/).filter(Boolean).join(' ').slice(0, 100) : r.title
      const o = { type: r.type, id: r.id, app: r.app, title, status: r.status }
      if (r.severity) o.severity = r.severity
      if (r.cnt !== null && r.cnt !== undefined) o.count = Number(r.cnt)
      o.ts = fromDb(r.ts)
      return o
    })
  }
}

/** The SQL that creates current tables, for an app whose own login may not create them: run it once as a user who may. */
const SCHEMA_SQL = [...SCHEMA, `INSERT INTO telltale_meta (k, v) VALUES ('version', ${SCHEMA_VERSION}) ON DUPLICATE KEY UPDATE v = GREATEST(v, VALUES(v))`]

module.exports = { MysqlStore, SCHEMA_SQL }
