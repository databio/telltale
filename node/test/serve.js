'use strict'
// Start an Express app with telltale installed, for the conformance suite (spec/conformance) and for trying things by hand.
//   TELLTALE_DB_URL=mysql://user:pw@host:port/db TELLTALE_APP=name TELLTALE_READ_KEY=... TELLTALE_ADMIN_KEY=... PORT=8080 node test/serve.js
// The database is created when missing and the telltale tables are created at start. The API is at
// http://127.0.0.1:$PORT/api/v1/_telltale, with the console from the repo's console/ folder at .../admin/.
// For the suite's intake tests, the header X-Conformance-User names the signed-in user. TELLTALE_OPEN_INTAKE=true
// opens intake; TT_INTAKE=hook sets the suite's test intake hook (spec/conformance/suite/test_intake.py).
const path = require('node:path')
const express = require('express')
const { createTelltale } = require('../telltale')
const { MysqlStore } = require('../telltale/stores/mysql.js')
const { ensureDatabase } = require('./integration/setup.js')

// Refuses X-Conformance-Intake: deny, throws on raise, else lets in signed-in callers.
function conformanceIntakeHook(req) {
  const say = req.headers['x-conformance-intake']
  if (say === 'raise') throw new Error('the conformance intake hook threw, as asked')
  return say !== 'deny' && !!req.headers['x-conformance-user']
}

async function main() {
  const env = process.env
  for (const name of ['TELLTALE_DB_URL', 'TELLTALE_APP', 'PORT']) if (!env[name]) throw new Error(`${name} is not set`)
  await ensureDatabase(env.TELLTALE_DB_URL)
  const store = new MysqlStore({ url: env.TELLTALE_DB_URL, app: env.TELLTALE_APP })
  await store.init()
  const tt = createTelltale({
    app: env.TELLTALE_APP, apiPrefix: '/api/v1', store, console: true, consoleDir: path.join(__dirname, '../../console'),
    // a test client sends many wrong keys on purpose from one address; do not answer them with 429
    maxAuthFailsPerMin: 100000,
    userId: (req) => req.headers['x-conformance-user'] || null,
    intakeHook: env.TT_INTAKE === 'hook' ? conformanceIntakeHook : null,
  })
  const app = express()
  tt.install(app)
  app.use(tt.errorHandler())
  const server = app.listen(Number(env.PORT), '127.0.0.1', () => console.log(`telltale test app on http://127.0.0.1:${env.PORT}/api/v1/_telltale`))
  for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { server.close(); server.closeAllConnections(); tt.close().finally(() => process.exit(0)) })
}

main().catch((err) => { console.error(err.message); process.exit(1) })
