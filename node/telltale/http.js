'use strict'
// Small HTTP helpers shared by the intake routes and the API router.

const fail = (status, detail) => Object.assign(new Error(detail), { status })
// A caller without access: the router passes the request on (next()), so the host answers as for a path it does not
// have, and nothing tells the caller that telltale is here.
const hidden = () => Object.assign(fail(404, 'not found'), { hidden: true })

function sendJson(res, status, body) {
  const s = JSON.stringify(body)
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json; charset=utf-8')
  res.setHeader('Content-Length', Buffer.byteLength(s))
  res.end(s)
}

/**
 * Refuse (415) a body that is not application/json or application/*+json. Anything else, or no type, needs no CORS
 * preflight, so another site could send it with a signed-in user's cookies.
 */
function requireJson(req) {
  const main = String((req.headers && req.headers['content-type']) || '').split(';')[0].trim().toLowerCase()
  if (main !== 'application/json' && !(main.startsWith('application/') && main.endsWith('+json'))) throw fail(415, 'expected application/json')
}

/**
 * The request body as a JSON object; callers that need JSON check the content type first (requireJson). Over `limit` bytes: 413. Not a JSON object: 400.
 * Uses req.body when the host's body parser already ran.
 */
function readJson(req, limit) {
  return new Promise((resolve, reject) => {
    const tooBig = () => reject(fail(413, 'too large'))
    if (Number(req.headers && req.headers['content-length']) > limit) return tooBig()
    if (req.body !== undefined && req.body !== null && typeof req.body === 'object' && !Buffer.isBuffer(req.body)) {
      if (Object.keys(req.body).length || req.readableEnded || req.complete) {
        let n = 0
        try { n = JSON.stringify(req.body).length } catch { /* ignore */ }
        if (n > limit) return tooBig()
        return Array.isArray(req.body) ? reject(fail(400, 'bad json')) : resolve(req.body)
      }
    }
    let size = 0
    const chunks = []
    req.on('data', (c) => {
      size += c.length
      // the rest is read and thrown away: closing the connection here would lose the 413
      if (size > limit) { chunks.length = 0; return tooBig() }
      chunks.push(c)
    })
    req.on('end', () => {
      const raw = Buffer.concat(chunks).toString('utf8')
      if (!raw) return resolve({})
      let v
      try { v = JSON.parse(raw) } catch { return reject(fail(400, 'bad json')) }
      if (!v || typeof v !== 'object' || Array.isArray(v)) return reject(fail(400, 'bad json'))
      resolve(v)
    })
    req.on('error', reject)
  })
}

module.exports = { fail, hidden, sendJson, readJson, requireJson }
