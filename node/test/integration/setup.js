'use strict'
// Setup for the tests that need a real MySQL. They run only with RUN_INTEGRATION_TESTS=true and read the server from
// TELLTALE_TEST_MYSQL_URL (scripts/test-integration.sh at the repo root starts one and sets both).
// They use their own database on that server, created when missing, so other packages' tests can share the server.
const test = require('node:test')
const mysql = require('mysql2/promise')

const ON = process.env.RUN_INTEGRATION_TESTS === 'true'
const DB_NAME = 'telltale_node_test'
const TABLES = ['telltale_event', 'telltale_rollup', 'telltale_rollup_hour', 'telltale_feedback', 'telltale_grp', 'telltale_proposal', 'telltale_meta', 'telltale_feedback_image']
const DB_URL = process.env.TELLTALE_TEST_MYSQL_URL ? Object.assign(new URL(process.env.TELLTALE_TEST_MYSQL_URL), { pathname: `/${DB_NAME}` }).href : null

/** A test on MySQL: skipped unless RUN_INTEGRATION_TESTS=true; with it on and no TELLTALE_TEST_MYSQL_URL it fails. */
function dbTest(name, fn) {
  test(name, { skip: ON ? false : 'integration tests are off (set RUN_INTEGRATION_TESTS=true)' }, async (t) => {
    if (!DB_URL) throw new Error('TELLTALE_TEST_MYSQL_URL is not set')
    await fn(t)
  })
}

/** Create the database named in `url` when it is missing. */
async function ensureDatabase(url) {
  const u = new URL(url)
  const name = decodeURIComponent(u.pathname.slice(1))
  u.pathname = '/'
  const c = await mysql.createConnection(u.href)
  await c.query(`CREATE DATABASE IF NOT EXISTS \`${name.replace(/`/g, '')}\``)
  await c.end()
}

/** Drop every telltale table in the test database. */
async function resetDb() {
  await ensureDatabase(DB_URL)
  const c = await mysql.createConnection(DB_URL)
  for (const t of TABLES) await c.query(`DROP TABLE IF EXISTS ${t}`)
  await c.end()
}

/** Run SQL against the test database: rows for a SELECT. */
async function sql(query, params = []) {
  const c = await mysql.createConnection({ uri: DB_URL, dateStrings: true, timezone: 'Z' })
  try { return (await c.query(query, params))[0] } finally { await c.end() }
}

module.exports = { DB_URL, dbTest, ensureDatabase, resetDb, sql }
