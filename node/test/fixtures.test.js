'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { scrub } = require('../telltale/scrub.js')
const { classify, surfaceFor } = require('../telltale/classify.js')
const scrubCases = require('../../spec/scrub_cases.json')
const uaCases = require('../../spec/ua_cases.json')

scrubCases.forEach((c, i) => {
  test(`scrub fixture ${i}: ${c.input.slice(0, 40)}`, () => {
    assert.equal(scrub(c.input), c.expected)
  })
})

uaCases.forEach((c, i) => {
  test(`ua fixture ${i}: ${JSON.stringify(c.headers).slice(0, 60)} ${c.path}`, () => {
    const client = classify(c.headers, { mcpClientInfo: c.mcp_client_info, ownClients: c.own_clients, allowedOrigins: ['https://app.example.org'] })
    const surface = surfaceFor(client, { path: c.path, mcpPath: '/mcp' })
    assert.deepEqual({ ...client, surface }, c.expected)
  })
})

test('scrub: limit and extra patterns', () => {
  assert.equal(scrub('p-12345 here', { extra: [/p-\d+/] }), '[id] here')
  assert.equal(scrub('abcdefghij', { limit: 4 }), 'abcd')
  assert.equal(scrub(null), null)
})

test('scrub cuts its input before any pattern runs, and the result to the limit', () => {
  const big = 'a'.repeat(128 * 1024)
  assert.ok(scrub(big, { limit: 100 }).length <= 100)
  assert.ok(scrub(big).length <= 4096)
  assert.equal(scrub('x'.repeat(1000) + ' bob@x.org', { limit: 10 }).length, 10)
})
