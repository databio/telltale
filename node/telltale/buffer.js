'use strict'
// In-memory buffer between capture and the store: bounded, flushed on a timer, and the one owner of retry.
// Store writes throw; the buffer keeps the records and tries again.

const MAX_ATTEMPTS = 20 // consecutive failures (about 15 minutes of backoff) before a batch is dropped
const FLUSH_AT = 200    // buffered events + feedback that trigger an early flush
const DAY = 86400e3

class Buffer {
  /** opts: {store, max, flushSeconds, retentionDays, archiveDays, warn}. `warn(msg)` should throttle itself. */
  constructor({ store, max, flushSeconds, retentionDays, archiveDays = 0, warn }) {
    this.store = store
    this.max = max
    this.retentionDays = retentionDays
    this.archiveDays = archiveDays
    this.warn = warn
    this.events = []
    this.feedback = []
    this.rollups = new Map()
    this.dropped = 0 // records lost in this process: overflow, 20 failed writes, or rows the database refused
    this.failures = 0
    this.retryAt = 0
    this.flushing = null
    this.lastPrune = 0
    this.timer = setInterval(() => { this.flush({ auto: true }).catch(() => {}); this.prune() }, flushSeconds * 1000)
    if (this.timer.unref) this.timer.unref()
  }

  get size() { return this.events.length + this.feedback.length + this.rollups.size }

  addEvent(e) { this.events.push(e); this._added() }
  addFeedback(f) { this.feedback.push(f); this._added() }
  /** r: a Rollup (records.js); the buffer keeps one per key and adds the rest to it. */
  addRollup(r) {
    const cur = this.rollups.get(r.key)
    if (cur) cur.merge(r); else this.rollups.set(r.key, r)
    this._bound()
  }

  _added() {
    this._bound()
    if (this.events.length + this.feedback.length >= FLUSH_AT) setImmediate(() => this.flush({ auto: true }).catch(() => {}))
  }

  // Oldest records go first when the buffer is full.
  _bound() {
    while (this.events.length + this.feedback.length > this.max) {
      if (this.events.length) this.events.shift(); else this.feedback.shift()
      this.dropped++
    }
    while (this.rollups.size > this.max) { this.rollups.delete(this.rollups.keys().next().value); this.dropped++ }
  }

  /**
   * Write everything buffered. A failed write keeps the records and backs off (2, 4, ... 60 s); timer flushes
   * (`auto`) respect the backoff, an explicit flush() always tries. After MAX_ATTEMPTS failures in a row the batch is dropped.
   */
  flush({ auto = false } = {}) {
    if (auto && Date.now() < this.retryAt) return Promise.resolve()
    if (this.flushing) return this.flushing
    this.flushing = (async () => {
      // Loop so one flush() also covers records that arrived during the write.
      while (this.size) {
        const batch = { events: this.events, rollups: [...this.rollups.values()], feedback: this.feedback }
        this.events = []; this.feedback = []; this.rollups.clear()
        try {
          await this._write(batch)
          this.failures = 0; this.retryAt = 0
        } catch (err) {
          this.failures++
          this.retryAt = Date.now() + Math.min(60, 2 ** Math.min(this.failures, 10)) * 1000
          const n = batch.events.length + batch.feedback.length + batch.rollups.length
          if (this.failures >= MAX_ATTEMPTS) {
            this.failures = 0; this.retryAt = 0
            this.dropped += n
            this.warn(`store write failed ${MAX_ATTEMPTS} times (${err && err.message}); dropped ${n} records`)
            return
          }
          this.events = batch.events.concat(this.events); this.feedback = batch.feedback.concat(this.feedback)
          for (const r of batch.rollups) this.addRollup(r)
          this._bound()
          this.warn(`store write failed (${err && err.message}); will retry`)
          return
        }
      }
    })().finally(() => { this.flushing = null })
    return this.flushing
  }

  // A batch the database refuses for its data (err.badData) must not hold later batches behind it:
  // write its rows one at a time, once, and drop the rows that are refused. Rows already written leave the
  // batch, so an outage in the middle retries only the rest.
  async _write(batch) {
    try { return await this.store.writeBatch(batch) } catch (err) { if (!err || !err.badData) throw err }
    let bad = 0
    for (const kind of ['events', 'rollups', 'feedback']) {
      const rows = batch[kind]
      while (rows.length) {
        try { await this.store.writeBatch({ [kind]: [rows[0]] }) } catch (err) {
          if (!err || !err.badData) throw err
          bad++
        }
        rows.shift()
      }
    }
    if (bad) { this.dropped += bad; this.warn(`the database refused ${bad} records; dropped`) }
  }

  /** Once a day: the store deletes this app's rows older than the retention windows. */
  prune() {
    if (Date.now() - this.lastPrune < DAY) return
    this.lastPrune = Date.now()
    Promise.resolve().then(() => this.store.prune(this.retentionDays, this.archiveDays)).catch((err) => this.warn(`prune failed: ${err && err.message}`))
  }

  async close() {
    clearInterval(this.timer)
    await this.flush()
  }
}

module.exports = { Buffer }
