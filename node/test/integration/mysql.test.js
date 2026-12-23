'use strict'
// The MySQL store itself: writes that must add up, retention, the schema migration, which errors count as bad data,
// and who is shown a note's sender.
const assert = require('node:assert/strict')
const { createTelltale } = require('../../telltale')
const { MysqlStore } = require('../../telltale/stores/mysql.js')
const { Rollup } = require('../../telltale/records.js')
const images = require('../../telltale/images.js')
const { backfillHours, doneKey } = require('../../telltale/backfill.js')
const { validate, makeEvent, makeFeedback } = require('../helpers.js')
const { DB_URL, dbTest, resetDb, sql } = require('./setup.js')

const WINDOW = { since: new Date(Date.now() - 3600e3), until: new Date(Date.now() + 60e3) }
const rollup = (over = {}) => Object.assign(new Rollup({ app: 'demo', ts: new Date('2026-11-21T14:05:00Z'), method: 'GET', route: '/x', status: 200, surface: 'api', clientType: 'script' }), { count: 2, total_ms: 10, max_ms: 7, ...over })
function open(t, opts = {}) {
  const store = new MysqlStore({ url: DB_URL, app: 'demo', ...opts })
  t.after(() => store.close())
  return store
}

dbTest('concurrent batches keep group counts exact', async (t) => {
  await resetDb()
  const store = open(t)
  const tt = createTelltale({ app: 'demo', secret: 's', store, flushSeconds: 3600 })
  const req = { headers: { 'user-agent': 'curl/8' }, socket: {}, originalUrl: '/x', method: 'GET' }
  for (let round = 0; round < 5; round++) {
    for (let i = 0; i < 10; i++) tt.event({ kind: 'request_error', code: 'http_404', req, method: 'GET', route: '/a/{id}', status: 404 })
    await tt.flush()
  }
  const g = await store.groups.list(WINDOW)
  assert.equal(g.length, 1); assert.equal(g[0].count, 50); assert.equal(g[0].window_count, 50); assert.equal(g[0].client_types.script, 50)
  assert.equal(g[0].samples.length, 5)
  await store.init() // creating the tables again changes nothing
  assert.equal((await open(t).groups.list(WINDOW))[0].count, 50)
})

dbTest('rollup writes add to the counts', async (t) => {
  await resetDb()
  const store = open(t)
  await store.writeBatch({ rollups: [rollup()] })
  await store.writeBatch({ rollups: [rollup({ count: 1, total_ms: 5, max_ms: 9 })] })
  assert.deepEqual(await sql('SELECT `count`, total_ms, max_ms FROM telltale_rollup'), [{ count: 3, total_ms: 15, max_ms: 9 }])
  const s = await store.summary({ app: 'demo', since: new Date('2026-11-21T14:00:00Z'), until: new Date('2026-11-21T15:00:00Z') })
  assert.equal(s.requests, 3); validate('Summary', s)
})

dbTest('prune: this app\'s old events, rollups and never-reviewed groups go; feedback and pictures never do; other apps are untouched', async (t) => {
  await resetDb()
  const store = open(t)
  const old = new Date(Date.now() - 40 * 86400e3).toISOString()
  const oldMinute = `${old.slice(0, 16)}:00Z`
  const now = new Date().toISOString()
  const ev = (app, fingerprint, ts) => makeEvent({ app, fingerprint, ts })
  await store.writeBatch({
    events: [ev('demo', 'a000000000000001', old), ev('demo', 'a000000000000002', old), ev('demo', 'a000000000000003', now), ev('other', 'b000000000000001', old)],
    rollups: [rollup({ minute: oldMinute }), rollup({ minute: oldMinute, app: 'other' }), rollup({ minute: `${now.slice(0, 16)}:00Z` })],
    feedback: [makeFeedback({ id: 'f0000000-0000-4000-8000-000000000001', ts: old, text_scrubbed: 'old' }), makeFeedback({ id: 'f0000000-0000-4000-8000-000000000002', ts: now, text_scrubbed: 'fresh' }),
      makeFeedback({ id: 'f0000000-0000-4000-8000-000000000003', app: 'other', ts: old, text_scrubbed: 'theirs' }),
      makeFeedback({ id: 'f0000000-0000-4000-8000-000000000004', ts: old, text_scrubbed: 'triaged' }),
      makeFeedback({ id: 'f0000000-0000-4000-8000-000000000005', ts: old, text_scrubbed: 'replied' })],
  })
  await store.groups.update('a000000000000002', { status: 'issued' }, { app: 'demo' }) // a person acted on this one
  await store.feedback.update('f0000000-0000-4000-8000-000000000004', { status: 'triaged' }, { app: 'demo' })
  await store.feedback.update('f0000000-0000-4000-8000-000000000005', { reply: 'thanks, looking' }, { app: 'demo' }) // still new, but touched
  await sql(images.TABLE)
  for (const [id, app] of [['f0000000-0000-4000-8000-000000000001', 'demo'], ['f0000000-0000-4000-8000-000000000003', 'other'], ['f0000000-0000-4000-8000-000000000004', 'demo']]) {
    await sql('INSERT INTO telltale_feedback_image (feedback_id, app, ts, mime, size, data) VALUES (?, ?, ?, ?, 1, ?)', [id, app, old, 'image/png', Buffer.from('x')])
  }
  await store.prune(30)
  assert.deepEqual(await sql('SELECT app, fingerprint FROM telltale_event ORDER BY app, fingerprint'), [{ app: 'demo', fingerprint: 'a000000000000003' }, { app: 'other', fingerprint: 'b000000000000001' }])
  assert.deepEqual((await sql('SELECT app FROM telltale_rollup ORDER BY app, minute')).map((r) => r.app), ['demo', 'other'])
  assert.deepEqual(await sql('SELECT fingerprint, status FROM telltale_grp ORDER BY fingerprint'), [
    { fingerprint: 'a000000000000002', status: 'issued' }, { fingerprint: 'a000000000000003', status: 'new' }, { fingerprint: 'b000000000000001', status: 'new' }])
  // Feedback is never deleted, read or not: the old note nobody opened stays, and so does its picture.
  assert.deepEqual((await sql('SELECT text_scrubbed FROM telltale_feedback ORDER BY id')).map((r) => r.text_scrubbed), ['old', 'fresh', 'theirs', 'triaged', 'replied'])
  assert.deepEqual((await sql('SELECT feedback_id FROM telltale_feedback_image ORDER BY feedback_id')).map((r) => r.feedback_id.slice(-1)), ['1', '3', '4'])
})

dbTest('prune: with no picture table, none is made, and an old note stays', async (t) => {
  await resetDb()
  const store = open(t)
  await store.writeBatch({ feedback: [makeFeedback({ id: 'f0000000-0000-4000-8000-000000000001', ts: new Date(Date.now() - 40 * 86400e3).toISOString() })] })
  await store.prune(30)
  assert.equal((await sql('SELECT id FROM telltale_feedback')).length, 1)
  assert.equal((await sql("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback_image'"))[0].n, 0)
})

// {hour, route, n, e, ms, mx} of one app's rows; minute rows summed per hour in SQL, independently of foldToHours
async function counts(table, app) {
  const hour = table === 'telltale_rollup_hour' ? 'hour' : "DATE_FORMAT(minute, '%Y-%m-%d %H:00:00')"
  const rows = await sql(`SELECT ${hour} AS h, route, SUM(\`count\`) AS n, SUM(error_count) AS e, SUM(total_ms) AS ms, MAX(max_ms) AS mx
    FROM ${table} WHERE app = ? GROUP BY h, route ORDER BY h, route`, [app])
  return rows.map((r) => ({ hour: String(r.h).slice(0, 19), route: r.route, n: Number(r.n), e: Number(r.e), ms: Number(r.ms), mx: Number(r.mx) }))
}
const minuteAgo = (hours) => `${new Date(Date.now() - hours * 3600e3).toISOString().slice(0, 16)}:00Z`
const at = (base, h, m) => `${new Date(Date.parse(base) + h * 3600e3 + m * 60e3).toISOString().slice(0, 16)}:00Z`

dbTest('hour rows are the sums of their minutes, for that app only', async (t) => {
  await resetDb()
  const store = open(t)
  const base = `${minuteAgo(5).slice(0, 13)}:00:00Z`
  await store.writeBatch({ rollups: [rollup({ minute: at(base, 0, 5), count: 3, error_count: 1, total_ms: 30, max_ms: 13 }), rollup({ minute: at(base, 0, 59), count: 2, total_ms: 20, max_ms: 12 })] })
  await store.writeBatch({ rollups: [rollup({ minute: at(base, 0, 5), count: 4, total_ms: 40, max_ms: 14 }), rollup({ minute: at(base, 1, 0), count: 1, total_ms: 900, max_ms: 901 })] })
  await store.writeBatch({ rollups: [rollup({ minute: at(base, 2, 30), route: '/s', count: 5 }), rollup({ minute: at(base, 0, 5), app: 'other', count: 7, total_ms: 70, max_ms: 17 })] })
  const hours = await counts('telltale_rollup_hour', 'demo')
  assert.deepEqual(hours, await counts('telltale_rollup', 'demo'))
  assert.deepEqual(hours[0], { hour: base.replace('T', ' ').slice(0, 19), route: '/x', n: 9, e: 1, ms: 90, mx: 14 })
  assert.deepEqual((await counts('telltale_rollup_hour', 'other')).map((r) => r.n), [7])
})

dbTest('backfillHours copies minute history into the hour table once, and redoes a copy that did not finish', async (t) => {
  await resetDb()
  const store = open(t)
  await store.init()
  for (const [app, h, n] of [['demo', 100, 3], ['demo', 99.5, 4], ['demo', 10, 2], ['demo', 9.9, 5], ['other', 10, 6]]) { // written before schema 5: no hour rows
    await sql("INSERT INTO telltale_rollup (app, minute, method, route, status_class, surface, client_type, `count`, error_count, total_ms, max_ms) VALUES (?, ?, 'GET', '/x', '2xx', 'api', 'script', ?, ?, ?, ?)",
      [app, minuteAgo(h).replace('T', ' ').slice(0, 19), n, n % 2, 10 * n, n + 7])
  }
  // init's copy found no minutes and was recorded; forget it, as on a database from before schema 5. A live write then
  // adds an hour row, as after a copy that failed: the next copy must still run.
  await sql('DELETE FROM telltale_meta WHERE k = ?', [doneKey('demo')])
  await store.writeBatch({ rollups: [rollup({ minute: minuteAgo(1) })] })
  assert.equal((await counts('telltale_rollup_hour', 'demo')).length, 1)
  await backfillHours(store.pool, 'demo')
  assert.deepEqual(await counts('telltale_rollup_hour', 'demo'), await counts('telltale_rollup', 'demo'))
  assert.deepEqual(await counts('telltale_rollup_hour', 'other'), [])
  await backfillHours(store.pool, 'demo') // a second run changes nothing
  assert.deepEqual(await counts('telltale_rollup_hour', 'demo'), await counts('telltale_rollup', 'demo'))
})

dbTest('prune keeps hour rows unless archiveDays is set', async (t) => {
  await resetDb()
  const store = open(t)
  await store.writeBatch({ rollups: [500, 200, 1].map((d) => rollup({ minute: minuteAgo(d * 24) })) })
  await store.writeBatch({ rollups: [rollup({ minute: minuteAgo(500 * 24), app: 'other' })] })
  await store.prune(90)
  assert.equal((await counts('telltale_rollup', 'demo')).length, 1)
  assert.equal((await counts('telltale_rollup_hour', 'demo')).length, 3)
  assert.equal((await store.summary({ app: 'demo', since: new Date(0), until: new Date() })).requests, 6) // past the minute retention
  await store.prune(90, 365)
  assert.equal((await counts('telltale_rollup_hour', 'demo')).length, 2)
  assert.equal((await counts('telltale_rollup_hour', 'other')).length, 1)
})

dbTest('an error caused by the data is marked badData; an outage is not', async (t) => {
  await resetDb()
  const store = open(t)
  await assert.rejects(store.writeBatch({ rollups: [rollup({ route: 'x'.repeat(300) })] }), (err) => err.badData === true)
  await store.writeBatch({ rollups: [rollup()] }) // the store still works
  const down = new MysqlStore({ url: 'mysql://root:x@127.0.0.1:1/none', app: 'demo' })
  t.after(() => down.close())
  await assert.rejects(down.writeBatch({ rollups: [rollup()] }), (err) => !err.badData)
})

dbTest('migration from v1 keeps data, adds the proposal table and is safe to run again', async (t) => {
  await resetDb()
  // Build a v1 database: the five v1 tables, no proposal table, no version row.
  const s1 = new MysqlStore({ url: DB_URL, app: 'demo' })
  await s1.init()
  await sql('DROP TABLE telltale_proposal')
  await sql("DELETE FROM telltale_meta WHERE k = 'version'")
  await s1.writeBatch({ feedback: [makeFeedback()] })
  await s1.close()
  const s2 = open(t)
  assert.equal((await s2.meta()).schema_version, 5)
  assert.equal((await s2.feedback.list({ since: new Date(0) })).length, 1)
  assert.deepEqual(await s2.proposals.list({}), [])
  assert.equal((await open(t).meta()).schema_version, 5) // run again: nothing changes
  assert.equal((await sql("SELECT COUNT(*) n FROM telltale_meta WHERE k = 'version'"))[0].n, 1)
})

const hasRawText = async () => (await sql("SELECT COUNT(*) n FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback' AND column_name = 'text'"))[0].n === 1

dbTest('migration v2 -> v3 drops the raw feedback text, keeps the scrubbed text and is safe to run again', async (t) => {
  await resetDb()
  // Build a v2 database: today's tables, plus the `text` column on feedback with a row in it, at version 2.
  const s2 = new MysqlStore({ url: DB_URL, app: 'demo' })
  await s2.init()
  await s2.close()
  await sql('ALTER TABLE telltale_feedback ADD COLUMN `text` TEXT NOT NULL AFTER ts')
  await sql("UPDATE telltale_meta SET v = 2 WHERE k = 'version'")
  await sql("INSERT INTO telltale_feedback (id, app, env, ts, `text`, text_scrubbed, surface, client_type) VALUES ('f0000000-0000-4000-8000-000000000001', 'demo', 'test', '2026-11-21 14:05:00', 'mail bob@x.org', 'mail [email]', 'ui', 'browser')")
  assert.equal(await hasRawText(), true)
  const s3 = open(t)
  assert.equal((await s3.meta()).schema_version, 5)
  assert.equal(await hasRawText(), false)
  assert.deepEqual(await sql('SELECT id, text_scrubbed FROM telltale_feedback'), [{ id: 'f0000000-0000-4000-8000-000000000001', text_scrubbed: 'mail [email]' }])
  await s3.writeBatch({ feedback: [makeFeedback()] }) // new notes are written without the column
  assert.equal((await s3.feedback.list({ since: new Date(0) })).length, 2)
  assert.equal((await open(t).meta()).schema_version, 5) // run again: nothing changes
  assert.equal((await sql('SELECT COUNT(*) n FROM telltale_feedback'))[0].n, 2)
})

const v4Columns = async () => (await sql("SELECT column_name AS c FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback' AND column_name IN ('sender_key', 'reply', 'updated') ORDER BY column_name")).map((r) => r.c)

dbTest('migration v3 -> v4 adds the feedback sender_key, reply and updated, keeps old notes and is safe to run again', async (t) => {
  await resetDb()
  // Build a v3 database: today's tables without the v4 feedback columns and index, at version 3, with a note in it.
  const s3 = new MysqlStore({ url: DB_URL, app: 'demo' })
  await s3.init()
  await s3.close()
  await sql('ALTER TABLE telltale_feedback DROP KEY ix_tt_fb_sender, DROP COLUMN sender_key, DROP COLUMN reply, DROP COLUMN updated')
  await sql("UPDATE telltale_meta SET v = 3 WHERE k = 'version'")
  await sql("INSERT INTO telltale_feedback (id, app, env, ts, text_scrubbed, surface, client_type) VALUES ('f0000000-0000-4000-8000-000000000001', 'demo', 'test', '2026-11-21 14:05:00', 'old note', 'ui', 'browser')")
  assert.deepEqual(await v4Columns(), [])
  const s4 = open(t)
  assert.equal((await s4.meta()).schema_version, 5)
  assert.deepEqual(await v4Columns(), ['reply', 'sender_key', 'updated'])
  const old = await s4.feedback.get('f0000000-0000-4000-8000-000000000001', { app: 'demo' })
  assert.equal(old.reply, null); assert.equal(old.updated, null); assert.equal('sender_key' in old, false)
  const replied = await s4.feedback.update(old.id, { reply: 'Fixed, thanks' }, { app: 'demo' })
  assert.equal(replied.reply, 'Fixed, thanks'); assert.match(replied.updated, /^\d{4}-\d{2}-\d{2}T/)
  assert.equal((await open(t).meta()).schema_version, 5) // run again: nothing changes
  assert.equal((await sql("SELECT COUNT(*) n FROM information_schema.statistics WHERE table_schema = DATABASE() AND table_name = 'telltale_feedback' AND index_name = 'ix_tt_fb_sender' AND seq_in_index = 1"))[0].n, 1)
})

dbTest('a note\'s sender (contact) is returned only when the caller asks for it; there is never a text key', async (t) => {
  await resetDb()
  const store = open(t)
  const note = makeFeedback({ contact: 'ann@x.org' })
  await store.writeBatch({ feedback: [note] })
  const reads = (contact) => Promise.all([store.feedback.get(note.id, { app: 'demo', contact }), store.feedback.list({ app: 'demo', since: new Date(0), contact }).then((l) => l[0]), store.feedback.update(note.id, { note: 'n' }, { app: 'demo', contact })])
  assert.deepEqual((await reads(true)).map((f) => [f.contact, f.text]), Array(3).fill(['ann@x.org', undefined]))
  assert.deepEqual((await reads(false)).map((f) => ['contact' in f, 'text' in f]), Array(3).fill([false, false]))
})
