'use strict'
// Optional: one picture (a screenshot) attached to a feedback note (SPEC 11). Off unless TELLTALE_IMAGES=true
// (option `images: true`). The whole feature lives here; index.js, intake.js and readapi.js call it at lines marked `images.js`.
// To remove the feature, delete this file and those lines.
//
// A note carries its picture as `image` in the JSON body of POST {api}/feedback: a data URL or bare base64 of a PNG,
// JPEG or WebP of at most 2 MB. It is kept in telltale_feedback_image, created on first use when missing (not a schema migration).
// Past TELLTALE_IMAGES_MAX_MB (default 500) per app, the oldest pictures are deleted; their notes stay. Nothing else
// deletes a picture: notes are never pruned. Only an admin who is a person (the app's login) may read a picture back, so
// the reviewer and the CLI, which use keys, never get it.
const { fail, hidden, sendJson } = require('./http.js')

const MAX_BYTES = 2 * 1024 * 1024
const BODY_EXTRA = Math.floor((MAX_BYTES * 4) / 3) + 1024 // base64 of a full picture, plus its data: prefix
// the answer is a picture and nothing else: no sniffing, no scripts, kept in no cache
const HEADERS = { 'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "default-src 'none'", 'Cache-Control': 'private, no-store' }
const TABLE = `CREATE TABLE IF NOT EXISTS telltale_feedback_image (
  feedback_id VARCHAR(36) NOT NULL PRIMARY KEY, app VARCHAR(64) NOT NULL, ts VARCHAR(32) NOT NULL, mime VARCHAR(16) NOT NULL,
  size INT NOT NULL, data MEDIUMBLOB NOT NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4`
const tables = new WeakMap() // store -> the promise that created its table

/** The picture's type from its first bytes: image/png, image/jpeg or image/webp; null for anything else. */
function sniff(b) {
  if (b.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))) return 'image/png'
  if (b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return 'image/jpeg'
  if (b.toString('latin1', 0, 4) === 'RIFF' && b.toString('latin1', 8, 12) === 'WEBP') return 'image/webp'
  return null
}

/** The feedback route's body cap: room for a picture when the feature is on. */
const bodyLimit = (cfg, base) => (cfg.images ? base + BODY_EXTRA : base)

/** Take the picture out of a feedback body: {data, mime}, or null when there is none or the feature is off. 413 over 2 MB; 422 when it is not base64 of a PNG, JPEG or WebP. */
function take(cfg, body) {
  if (!body || typeof body !== 'object') return null
  const raw = body.image
  delete body.image
  if (raw === undefined || raw === null || raw === '' || !cfg.images) return null
  const bad = () => fail(422, 'image must be a data URL or base64 text')
  if (typeof raw !== 'string') throw bad()
  const s = raw.startsWith('data:') ? raw.slice(raw.indexOf(',') + 1) : raw
  if (s.length > BODY_EXTRA) throw fail(413, 'the image is limited to 2 MB')
  if (s.length % 4 || !/^[A-Za-z0-9+/]*={0,2}$/.test(s)) throw bad()
  const data = Buffer.from(s, 'base64')
  if (data.length > MAX_BYTES) throw fail(413, 'the image is limited to 2 MB')
  const mime = sniff(data)
  if (!mime) throw fail(422, 'image must be a PNG, JPEG or WebP picture')
  return { data, mime }
}

// MySQL refuses CREATE TABLE IF NOT EXISTS to a login without CREATE even when the table is there, so look first.
async function ensureTable(pool) {
  const [[r]] = await pool.query("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback_image'")
  if (!Number(r.n)) await pool.query(TABLE)
}

async function poolOf(store) {
  const pool = await store.ready()
  if (!tables.has(store)) tables.set(store, ensureTable(pool).catch((err) => { tables.delete(store); throw err }))
  await tables.get(store)
  return pool
}

/** Store a note's picture straight away (never through the buffer), then delete this app's oldest pictures past the cap. Never throws. */
async function save(store, cfg, feedbackId, image, warn) {
  if (!image) return
  try {
    const pool = await poolOf(store)
    await pool.query('INSERT INTO telltale_feedback_image (feedback_id, app, ts, mime, size, data) VALUES (?, ?, ?, ?, ?, ?)',
      [feedbackId, cfg.app, new Date().toISOString(), image.mime, image.data.length, image.data])
    const [rows] = await pool.query('SELECT feedback_id, size FROM telltale_feedback_image WHERE app = ? AND feedback_id <> ? ORDER BY ts', [cfg.app, feedbackId])
    let total = image.data.length + rows.reduce((n, r) => n + Number(r.size), 0)
    const drop = []
    for (const r of rows) if (total > cfg.imagesMaxMb * 1024 * 1024) { drop.push(r.feedback_id); total -= Number(r.size) }
    if (drop.length) await pool.query('DELETE FROM telltale_feedback_image WHERE feedback_id IN (?)', [drop])
  } catch (err) {
    warn(`feedback image not saved: ${err && err.message}`) // the note is kept; only its picture is lost
  }
}

/**
 * GET and HEAD {api}/_telltale/feedback/{id}/image, for the API router. False when `p` is another path. Whether a note
 * has a picture is no secret (404 or not); the picture follows the rule for a note's contact: an admin who is a person.
 */
async function serve(req, res, p, url, { store, auth, appOf }) {
  const m = /^\/feedback\/([^/]+)\/image$/.exec(p)
  if (!m) return false
  try {
    if (req.method !== 'GET' && req.method !== 'HEAD') throw hidden() // the host's 404, as for an unknown path
    await auth.requireRead(req)
    const app = await appOf(url.searchParams.get('app'))
    const person = await auth.isSignedInAdmin(req)
    const get = person && req.method === 'GET'
    const pool = await poolOf(store)
    const [[row]] = await pool.query(`SELECT mime, size${get ? ', data' : ''} FROM telltale_feedback_image WHERE feedback_id = ? AND app = ?`, [m[1], app])
    if (!row) throw fail(404, 'no picture for this note')
    if (!person) throw fail(403, 'only an admin signed in to the app may see pictures')
    res.statusCode = 200
    for (const [k, v] of Object.entries({ ...HEADERS, 'Content-Type': row.mime })) res.setHeader(k, v)
    res.end(get ? row.data : undefined)
  } catch (err) {
    if (!err.status || err.hidden) throw err // a caller without access: the router passes it on
    sendJson(res, err.status, { detail: err.message })
  }
  return true
}

module.exports = { MAX_BYTES, TABLE, sniff, bodyLimit, take, save, serve }
