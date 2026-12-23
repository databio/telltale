'use strict'
// Optional feedback images (telltale/images.js, SPEC 11) on MySQL: a picture comes back byte for byte, only to an admin
// signed in to the app, and an app's oldest pictures go past the storage cap while their notes stay.
const assert = require('node:assert/strict')
const crypto = require('node:crypto')
const { MysqlStore } = require('../../telltale/stores/mysql.js')
const { AK, RK, quiet, startApp } = require('../helpers.js')
const { DB_URL, dbTest, resetDb, sql } = require('./setup.js')

const J = { 'content-type': 'application/json' }
const ME = { 'x-admin': 'yes' } // an admin signed in to the app (the authorize hook below)
const png = (n) => Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), crypto.randomBytes(n)])

dbTest('feedback images on MySQL', async (t) => {
  await resetDb()
  const store = new MysqlStore({ url: DB_URL, app: 'demo' })
  const { tt, base } = await startApp(t, { store, images: true, imagesMaxMb: 1, logger: quiet(), authorize: (req) => (req.headers['x-admin'] ? 'admin' : null) })
  const send = async (pic) => (await (await fetch(`${base}/api/v1/feedback`, { method: 'POST', headers: J, body: JSON.stringify({ text: 'see picture', image: `data:image/png;base64,${pic.toString('base64')}` }) })).json()).id
  const image = (id, headers, method = 'GET') => fetch(`${base}/api/v1/_telltale/feedback/${id}/image`, { method, headers })

  await t.test('a full 2 MB picture comes back byte for byte, only to an admin signed in to the app', async () => {
    const pic = png(2 * 1024 * 1024 - 8)
    const id = await send(pic)
    const r = await image(id, ME)
    assert.equal(r.status, 200); assert.equal(r.headers.get('content-type'), 'image/png'); assert.equal(r.headers.get('x-content-type-options'), 'nosniff')
    assert.ok(Buffer.from(await r.arrayBuffer()).equals(pic))
    assert.equal((await image(id, ME, 'HEAD')).status, 200)
    assert.equal((await image(id, { authorization: `Bearer ${AK}` })).status, 403) // key holders: the reviewer, the CLI
    assert.equal((await image(id, { authorization: `Bearer ${RK}` })).status, 403)
    assert.equal((await image(crypto.randomUUID(), { authorization: `Bearer ${AK}` })).status, 404)
  })

  await t.test('past the cap the oldest pictures go, and their notes stay', async () => {
    await sql('DELETE FROM telltale_feedback_image')
    const ids = []
    for (let i = 0; i < 3; i++) ids.push(await send(png(400000)))
    assert.deepEqual(await Promise.all(ids.map(async (id) => (await image(id, ME)).status)), [404, 200, 200])
    await tt.flush()
    assert.equal((await sql('SELECT COUNT(*) AS n FROM telltale_feedback WHERE id IN (?)', [ids]))[0].n, 3)
  })
})
