'use strict'
// SPEC 5.2 scrubber. Mirrors python/telltale/scrub.py pattern for pattern (shared fixtures: spec/scrub_cases.json).

const RULES = [
  [/\bBearer\s+[A-Za-z0-9._~+/=-]+/g, '[token]'],
  [/\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*)?/g, '[token]'],
  [/(https?:\/\/[^\s?#]+)[?#][^\s)\]>"']*/g, '$1'], // drop query and fragment
  [/[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,8}/g, '[email]'],
  [/\b(?:ghp_|gho_|github_pat_|sk-|xox[a-z]-)[A-Za-z0-9_-]{10,}/g, '[token]'],
  [/(?<![\w.:/-])(?:\/(?:home|Users|tmp)\/[^\s'"<>)]*|[A-Za-z]:\\[^\s'"<>)]*)/g, '[path]'],
  [/\b[0-9a-fA-F]{32,}\b/g, '[id]'],
  // base64-ish: needs a digit, an upper and a lower letter so slugs and paths survive
  [/(?<![A-Za-z0-9+_=-])(?=[A-Za-z0-9+_=-]*\d)(?=[A-Za-z0-9+_=-]*[A-Z])(?=[A-Za-z0-9+_=-]*[a-z])[A-Za-z0-9+_=-]{40,}/g, '[token]'],
  [/\b(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}\b/g, '[ip]'],
  [/(?<![\w:])(?:[0-9a-fA-F]{1,4}:){1,7}:(?:[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4}){0,6})?(?![\w:])/g, '[ip]'],
  [/(?<![\w:])::(?:[0-9a-fA-F]{1,4}:){0,6}[0-9a-fA-F]{1,4}(?![\w:])/g, '[ip]'],
  [/\b(?:\d{1,3}\.){3}\d{1,3}\b/g, '[ip]'],
  // phones, after IPs. Caught: a leading + with 8+ digits (+44 20 7946 0958, +14345551234), or the North
  // American shapes (434) 555-1234, 434-555-1234, 434.555.1234, 1-800-555-0199 (one separator, used twice).
  // Left alone on purpose: bare digit runs (4345551234 could be a Unix time, an id or a count), groups split
  // only by spaces (batch sizes "128 256 1024"), and anything touching letters or dot/dash-joined digits, so
  // dates, times, versions, ranges and hyphenated codes (AB-25-131, 0000-0002-1825-0097) survive.
  [/(?<![\w.+-])(?:\+(?=(?:[ .()-]*\d){8})\d{1,15}(?:[ .-]?\(\d{1,4}\)[ .-]?\d{1,6})?(?:[ .-]\d{1,6}){0,6}|(?:1[ .-])?(?:\(\d{3}\)[ .-]?\d{3}[ .-]\d{4}|\d{3}([.-])\d{3}\1\d{4}))(?!\w|[.-]\d)/g, '[phone]'],
]

/**
 * scrub(text, {limit, extra}) -> string. extra: RegExps (or source strings) replaced by [id]
 * (app-supplied patterns, e.g. the app's record ids or its own key prefix). Truncates to limit after scrubbing.
 */
function scrub(text, opts = {}) {
  if (text === null || text === undefined) return text
  let s = String(text)
  // Bound the input before any pattern runs (no quadratic blowup on huge bodies).
  s = s.slice(0, opts.limit ? Math.max(2 * opts.limit, 256) : 4096)
  for (const [re, rep] of RULES) s = s.replace(re, rep)
  for (const x of opts.extra || []) s = s.replace(typeof x === 'string' ? new RegExp(x, 'g') : new RegExp(x.source, x.flags.includes('g') ? x.flags : x.flags + 'g'), '[id]')
  return opts.limit ? s.slice(0, opts.limit) : s
}

// Hide user-supplied values in event messages (quoted strings, ns/name[:tag]); mirrors Python mask_values.
const QUOTED = /(['"`])(?:(?!\1).){1,200}\1/g
const SLASHED = /\b[\w.-]+\/[\w.-]+(?::[\w.-]+)?\b/g
function maskValues(text) {
  if (!text) return text
  return String(text).replace(QUOTED, '[value]').replace(SLASHED, '[value]')
}

module.exports = { scrub, maskValues }
