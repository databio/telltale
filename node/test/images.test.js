'use strict'
// Optional feedback images (telltale/images.js, SPEC 11): the checks that need no database. The round trip, who may
// read a picture and the storage cap are on MySQL, in test/integration/images.test.js.
const test = require('node:test')
const assert = require('node:assert/strict')
const { MAX_BYTES, sniff } = require('../telltale/images.js')
const { AK, quiet, startApp } = require('./helpers.js')

const J = { 'content-type': 'application/json' }
const PNG = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), Buffer.alloc(100000)]) // over 32 KB once encoded
const dataUrl = (b, mime = 'image/png') => `data:${mime};base64,${b.toString('base64')}`
const send = (base, image) => fetch(`${base}/api/v1/feedback`, { method: 'POST', headers: J, body: JSON.stringify({ text: 'x', image }) })

test('off by default: the field is ignored, the body cap stays and there is no picture route', async (t) => {
  const { tt, store, base } = await startApp(t, { logger: quiet() })
  assert.equal((await send(base, dataUrl(PNG.subarray(0, 1000)))).status, 201)
  assert.equal((await send(base, dataUrl(PNG))).status, 413)
  await tt.flush()
  const r = await fetch(`${base}/api/v1/_telltale/feedback/${store.feedback[0].id}/image`, { headers: { authorization: `Bearer ${AK}` } })
  assert.equal(r.status, 404)
})

test('a picture that is too big or not a PNG, JPEG or WebP is refused, and the note is not kept', async (t) => {
  const { tt, store, base } = await startApp(t, { images: true, logger: quiet() })
  const bad = [
    [dataUrl(Buffer.from('GIF89a0000000000'), 'image/gif'), 422],
    [dataUrl(Buffer.from('<script>alert(1)</script>')), 422], // says PNG, is not
    ['data:image/png;base64,not base64!', 422],
    [12345, 422],
    [dataUrl(Buffer.concat([PNG.subarray(0, 8), Buffer.alloc(MAX_BYTES)])), 413],
  ]
  for (const [image, status] of bad) assert.equal((await send(base, image)).status, status, String(image).slice(0, 40))
  await tt.flush()
  assert.equal(store.feedback.length, 0)
})

test('sniff', () => {
  assert.equal(sniff(Buffer.from('RIFF\0\0\0\0WEBPVP8 ', 'latin1')), 'image/webp')
  assert.equal(sniff(Buffer.from([0xff, 0xd8, 0xff, 0xe0])), 'image/jpeg')
  assert.equal(sniff(Buffer.from('RIFF\0\0\0\0WAVEfmt ', 'latin1')), null)
})
