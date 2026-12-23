'use strict'
// Upgrade helper (schema 5): copies minute history into rollup_hour, once per app, and records that in telltale_meta.
// Delete once every app is past schema 5.
// MysqlStore.init() runs it once per process, before any write. The record, not the presence of hour rows, says it is
// done: live writes add hour rows right after a failed copy (a lock timeout, a killed pod), and the next start must
// still redo it. INSERT IGNORE: two processes starting at once, or a redo, cannot count an hour twice. An hour that
// live writes reached first keeps only those counts, so part of the upgrade hour may be lost.

/** The telltale_meta key that records an app's finished copy (k is VARCHAR(64)). */
const doneKey = (app) => `backfill_hours:${app}`.slice(0, 64)

/** Copy this app's minute rows into the hour table, summed per hour, unless an earlier copy finished. */
async function backfillHours(pool, app) {
  const [[done]] = await pool.query('SELECT v FROM telltale_meta WHERE k = ?', [doneKey(app)])
  if (done) return 0
  const [r] = await pool.query(
    `INSERT IGNORE INTO telltale_rollup_hour (app, hour, method, route, status_class, surface, client_type, \`count\`, error_count, total_ms, max_ms)
     SELECT app, DATE_FORMAT(minute, '%Y-%m-%d %H:00:00'), method, route, status_class, surface, client_type,
            SUM(\`count\`), SUM(error_count), SUM(total_ms), MAX(max_ms)
     FROM telltale_rollup WHERE app = ? GROUP BY 1, 2, 3, 4, 5, 6, 7`, [app])
  await pool.query('INSERT INTO telltale_meta (k, v) VALUES (?, 1) ON DUPLICATE KEY UPDATE v = 1', [doneKey(app)])
  return r.affectedRows
}

module.exports = { backfillHours, doneKey }
