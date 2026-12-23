'use strict'
// An app may create telltale's tables itself (mysqlSchemaSql, run as a user who may) and give telltale a login that only
// reads and writes rows. MySQL refuses CREATE TABLE IF NOT EXISTS to such a login even when the table is there.
const assert = require('node:assert/strict')
const { MysqlStore } = require('../../telltale/stores/mysql.js')
const { mysqlSchemaSql } = require('../../telltale')
const { quiet, startApp } = require('../helpers.js')
const { DB_URL, dbTest, resetDb, sql } = require('./setup.js')

dbTest('a login that only reads and writes rows works once the tables exist', async (t) => {
  await resetDb()
  for (const ddl of mysqlSchemaSql()) await sql(ddl)
  await sql('DELETE FROM telltale_meta') // as a copy of the schema alone would leave it
  const db = new URL(DB_URL).pathname.slice(1)
  await sql("CREATE USER IF NOT EXISTS 'tt_rows'@'%' IDENTIFIED BY 'tt_rows'")
  await sql(`GRANT SELECT, INSERT, UPDATE, DELETE ON \`${db}\`.* TO 'tt_rows'@'%'`)
  t.after(() => sql("DROP USER IF EXISTS 'tt_rows'@'%'"))
  const url = Object.assign(new URL(DB_URL), { username: 'tt_rows', password: 'tt_rows' }).href
  const store = new MysqlStore({ url, app: 'demo' })
  const { base } = await startApp(t, { store, images: true, logger: quiet(), authorize: () => 'admin' })
  const pic = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3])
  const r = await fetch(`${base}/api/v1/feedback`, { method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ text: 'works', image: pic.toString('base64') }) })
  assert.equal(r.status, 201)
  const { id } = await r.json()
  const back = await fetch(`${base}/api/v1/_telltale/feedback/${id}/image`)
  assert.equal(back.status, 200)
  assert.ok(Buffer.from(await back.arrayBuffer()).equals(pic))
  assert.equal(Number((await sql("SELECT v FROM telltale_meta WHERE k = 'version'"))[0].v), 5)
})
