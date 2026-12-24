'use strict'
// SPEC section 4: deterministic client classification, first match wins.
// Mirrors python/telltale/classify.py (shared fixtures: spec/ua_cases.json).

const { scrub } = require('./scrub.js')

const AI_AGENTS = ['Claude-User', 'claude-code', 'ChatGPT-User', 'OAI-SearchBot', 'Perplexity-User', 'anthropic-ai', 'openai', 'cursor', 'windsurf', 'copilot']
const CRAWLERS = ['Googlebot', 'bingbot', 'GPTBot', 'ClaudeBot', 'CCBot', 'Bytespider', 'facebookexternalhit']
const SCRIPTS = ['python-requests', 'python-httpx', 'aiohttp', 'httr', 'curl', 'Wget', 'node-fetch', 'undici', 'axios', 'Go-http-client', 'libcurl']

const VER = '(?:/([0-9][^\\s;)]*))?'
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const token = (tok, strict = true) => new RegExp((strict ? '(?<![A-Za-z0-9_-])' : '') + esc(tok.replace(/\/+$/, '')) + VER, 'i')

const AI = AI_AGENTS.map((t) => [t.toLowerCase(), token(t, false)])
const CRAWL = CRAWLERS.map((t) => [t.toLowerCase(), token(t)])
const SCRIPT = SCRIPTS.map((t) => [t.toLowerCase(), token(t)])
const GENERIC_BOT = new RegExp('([A-Za-z0-9_.-]*(?:bot|spider|crawl)[A-Za-z0-9_.-]*)' + VER, 'i')
const R_UA = /(?<![\w-])R \((\d[^\s;)]*)/
const TOKEN = /^[A-Za-z0-9._+-]{1,64}$/

function first(table, ua) {
  for (const [name, rx] of table) {
    const m = rx.exec(ua)
    if (m) return [name, m[1] || null]
  }
  return null
}

function split(value) {
  const s = String(value).trim()
  const i = s.indexOf('/')
  const name = (i < 0 ? s : s.slice(0, i)).trim().toLowerCase().slice(0, 64)
  const ver = i < 0 ? '' : s.slice(i + 1).trim().slice(0, 32)
  return [name, ver || null]
}

function origin(url) {
  const m = /^(https?:\/\/[^/?#]+)/i.exec(url || '')
  return m ? m[1].toLowerCase() : null
}

const info = (type, name, version = null) => ({ type, name, version })

/**
 * A client on none of the lists: type `unknown`, named by the first word of its User-Agent. The word is what the
 * caller typed, so a name must start with a letter, and the name and the version are each kept only when they are
 * plain tokens that the scrubber leaves alone (no address, email or key).
 */
function unlisted(ua) {
  const word = ua.trim().split(/\s+/)[0]
  const i = word.indexOf('/')
  const name = i < 0 ? word : word.slice(0, i)
  const ver = i < 0 ? '' : word.slice(i + 1)
  const plain = (v) => TOKEN.test(v) && scrub(v) === v
  if (!plain(name) || !/^[A-Za-z]/.test(name)) return info('unknown', 'unknown')
  return info('unknown', name.toLowerCase(), plain(ver) ? ver : null)
}

/**
 * classify(headers, opts) -> {type, name, version}
 * headers: any-case object. opts: {path, mcpClientInfo, hook, req, ownClients, allowedOrigins}
 * hook(req) -> {type, name, version} | null runs first (app override).
 */
function classify(headers, opts = {}) {
  const h = {}
  for (const [k, v] of Object.entries(headers || {})) h[k.toLowerCase()] = Array.isArray(v) ? v[0] : v
  let ua = String(h['user-agent'] || '')
  if (opts.hook) {
    try {
      const r = opts.hook(opts.req, h)
      if (r && r.type) return info(r.type, r.name || null, r.version || null)
    } catch { /* a bad hook must not break capture */ }
  }
  for (const header of ['x-telltale-client', 'x-client-name']) {
    if (h[header]) {
      // the caller names itself: keep only plain tokens; anything else falls through to the rules below
      const [name, v] = split(h[header])
      if (!TOKEN.test(name)) continue
      const ver = v && TOKEN.test(v) ? v : null
      if (name === 'web') return info('browser', 'web', ver)
      return info(first(AI, name) ? 'agent' : 'own_client', name, ver)
    }
  }
  for (const prefix of opts.ownClients || []) {
    if (ua.startsWith(prefix)) {
      const [name, ver] = split(ua.split(/\s+/)[0])
      return info('own_client', name, ver)
    }
  }
  ua = ua.replace(/https?:\/\/[^\s;)]*/g, '') // a bot's info URL must not make it an agent
  const mci = opts.mcpClientInfo
  if (mci && mci.name) return info('agent', String(mci.name).toLowerCase().slice(0, 64), String(mci.version || '').slice(0, 32) || null)
  let hit = first(AI, ua)
  if (hit) return info('agent', ...hit)
  hit = first(CRAWL, ua)
  if (hit) return info('crawler', ...hit)
  let m = GENERIC_BOT.exec(ua)
  if (m) return info('crawler', m[1].toLowerCase(), m[2] || null)
  hit = first(SCRIPT, ua)
  if (hit) return info('script', ...hit)
  m = R_UA.exec(ua)
  if (m) return info('script', 'r', m[1])
  if (ua.startsWith('Mozilla/')) {
    const allowed = new Set((opts.allowedOrigins || []).map((o) => String(o).replace(/\/+$/, '').toLowerCase()))
    const seen = [origin(h.origin), origin(h.referer)].filter(Boolean)
    if (seen.some((o) => allowed.has(o))) return info('browser', 'web')
    return info('browser', 'unknown-origin')
  }
  return unlisted(String(h['user-agent'] || ''))
}

/** Surface: mcp if the path is the MCP mount, ui for browsers, cli for own clients, else api. */
function surfaceFor(client, { path = '', mcpPath = '/mcp' } = {}) {
  if (mcpPath && (path === mcpPath || path.startsWith(mcpPath.replace(/\/+$/, '') + '/'))) return 'mcp'
  if (client.type === 'browser') return 'ui'
  if (client.type === 'own_client') return 'cli'
  return 'api'
}

module.exports = { classify, surfaceFor }
