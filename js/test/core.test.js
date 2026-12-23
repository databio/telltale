import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { scrub } from '../telltale-core.js'

const cases = JSON.parse(readFileSync(resolve(process.cwd(), '../spec/scrub_cases.json'), 'utf8'))

describe('scrub parity with the shared fixtures', () => {
  cases.forEach((c, i) => it(`case ${i}: ${c.input.slice(0, 40)}`, () => expect(scrub(c.input)).toBe(c.expected)))
})

describe('client', () => {
  let web, calls
  beforeEach(async () => {
    vi.resetModules(); vi.useFakeTimers()
    calls = []
    globalThis.fetch = vi.fn(async (url, init) => { calls.push({ url, init }); return { ok: true, status: 200, json: async () => ({}) } })
    web = await import('../telltale-core.js')
    web.init({ endpoint: '/api/v1', release: '1.2.3' })
  })
  afterEach(() => { vi.useRealTimers() })
  const sent = () => calls.filter((c) => String(c.url).endsWith('/_telltale/client')).flatMap((c) => JSON.parse(c.init.body).events)

  it('batches reports and flushes on the timer, scrubbed', async () => {
    web.setRoute('/projects/{id}')
    web.report('render_crash', { message: 'oops bob@x.org at /home/a/b.js', detail: { exception_type: 'Error' } })
    web.report('fetch_failed', { message: 'net down' })
    expect(calls.length).toBe(0)
    await vi.advanceTimersByTimeAsync(2100)
    expect(calls.length).toBe(1)
    const body = JSON.parse(calls[0].init.body)
    expect(calls[0].url).toBe('/api/v1/_telltale/client')
    expect(body.release).toBe('1.2.3'); expect(body.session).toBe(web.getSession())
    expect(body.events.map((e) => e.code)).toEqual(['render_crash', 'fetch_failed'])
    expect(body.events[0].message).toBe('oops [email] at [path]'); expect(body.events[0].route).toBe('/projects/{id}')
  })

  it('flushes at 20 events, dedupes bursts, caps per session', async () => {
    for (let i = 0; i < 20; i++) web.report(`c${i}`)
    expect(calls.length).toBe(1)
    web.report('dup'); web.report('dup'); await vi.advanceTimersByTimeAsync(2100)
    expect(sent().filter((e) => e.code === 'dup').length).toBe(1)
    for (let i = 0; i < 200; i++) web.report(`z${i}`)
    await vi.advanceTimersByTimeAsync(2100)
    expect(sent().length).toBeLessThanOrEqual(100)
  })

  it('session id is per init, or the host\'s own', async () => {
    expect(web.getSession()).toMatch(/^[A-Za-z0-9._-]{8,64}$/)
    vi.resetModules()
    const w = await import('../telltale-core.js')
    w.init({ session: 'host-session_1' })
    expect(w.getSession()).toBe('host-session_1')
  })

  it('wrapFetch adds headers and reports non-2xx and network failures, but not its own calls', async () => {
    web.configure({ reportHttpErrors: true })
    const inner = vi.fn(async (u) => (String(u).includes('missing') ? { ok: false, status: 404, statusText: 'Not Found' } : { ok: true, status: 200 }))
    const f = web.wrapFetch(inner)
    await f('/api/v1/projects/123456?token=abc', { headers: { Accept: 'x' } })
    const h = inner.mock.calls[0][1].headers
    expect(h.get('X-Telltale-Client')).toBe('web/1.2.3'); expect(h.get('X-Telltale-Session')).toBe(web.getSession()); expect(h.get('Accept')).toBe('x')
    await f('/api/v1/missing/99')
    const down = web.wrapFetch(async () => { throw new TypeError('Failed to fetch') })
    await expect(down('/api/v1/x')).rejects.toThrow('Failed to fetch')
    await f('/api/v1/_telltale/client')
    await vi.advanceTimersByTimeAsync(2100)
    const s = sent()
    expect(s.map((e) => e.code)).toEqual(['http_404', 'fetch_failed'])
    expect(s[0].route).toBe('/api/v1/missing/{v}')
    expect(JSON.stringify(s)).not.toMatch(/abc/)
  })

  it('routeOf and param names work on absolute URLs without the URL object', async () => {
    expect(web.routeOf('https://h.example:8443/api/v1/participants/123?release=4&x=1#top')).toBe('/api/v1/participants/{v}')
    expect(web.routeOf('https://h.example')).toBe('/')
    web.configure({ reportHttpErrors: true })
    const f = web.wrapFetch(async () => ({ ok: false, status: 500, statusText: '' }))
    await f('https://h.example/api/v1/things/7?release=4&q=bob%20smith&a+b=1')
    await vi.advanceTimersByTimeAsync(2100)
    expect(sent()[0]).toMatchObject({ code: 'http_500', route: '/api/v1/things/{v}', detail: { param_names: ['release', 'q', 'a b'] } })
    expect(JSON.stringify(sent())).not.toMatch(/smith|h\.example/)
  })

  it('wrapFetch adds the telltale headers only to the app\'s own API', async () => {
    const inner = vi.fn(async () => ({ ok: true, status: 200 }))
    const f = web.wrapFetch(inner)
    await f('/api/v1/items')
    await f('https://maps.example/tiles/1')
    expect(inner.mock.calls[0][1].headers.get('X-Telltale-Session')).toBe(web.getSession())
    expect(inner.mock.calls[1][1].headers).toBeUndefined()
    vi.resetModules()
    const w = await import('../telltale-core.js')
    w.init({ endpoint: 'https://api.example/api/v1' })
    const g = w.wrapFetch(inner)
    await g('https://API.example/api/v1/items'); await g('https://other.example/api/v1/items')
    expect(inner.mock.calls[2][1].headers.get('X-Telltale-Client')).toBe('web/dev')
    expect(inner.mock.calls[3][1].headers).toBeUndefined()
  })

  it('sendFeedback rejects with the status and the server\'s detail, no wording of its own', async () => {
    globalThis.fetch.mockImplementation(async () => ({ ok: false, status: 429, json: async () => ({ detail: 'rate limited' }) }))
    await expect(web.sendFeedback({ text: 'x' })).rejects.toMatchObject({ status: 429, message: 'rate limited' })
    globalThis.fetch.mockImplementation(async () => { throw new TypeError('Network request failed') })
    await expect(web.sendFeedback({ text: 'x' })).rejects.toMatchObject({ status: 0 })
  })

  it('init takes the sign-in options too', async () => {
    vi.resetModules()
    const w = await import('../telltale-core.js')
    const authFetch = vi.fn(async () => ({ ok: true, status: 202 }))
    w.init({ endpoint: '/api', authFetch, headers: { 'X-Paper': 'p' } })
    w.report('js_error', { message: 'x' }); w.flush()
    expect(authFetch.mock.calls[0][1].headers['X-Paper']).toBe('p')
  })

  it('a client name other than web goes in X-Telltale-Client', async () => {
    vi.resetModules()
    const w = await import('../telltale-core.js')
    w.init({ endpoint: 'https://api.example/api/v1', release: '2.0', client: 'myapp-mobile' })
    w.report('crash', { message: 'x' }); w.flush()
    const last = calls[calls.length - 1]
    expect(last.url).toBe('https://api.example/api/v1/_telltale/client')
    expect(last.init.headers['X-Telltale-Client']).toBe('myapp-mobile/2.0')
  })

  it('errDetail reads Hermes stack lines', () => {
    const err = new TypeError('x')
    err.stack = 'TypeError: x\n    at loadResults (address at index.android.bundle:1:23456)\n    at anonymous (address at index.android.bundle:1:9)'
    expect(web.errDetail(err)).toEqual({ exception_type: 'TypeError', top_frame: 'index.android.bundle:loadResults' })
  })

  it('routeOf keeps only the first 3 lowercase literal segments', () => {
    expect(web.routeOf('/api/v1/projects/alice/secret-study?x=1')).toBe('/api/v1/projects/{v}/{v}')
    expect(web.routeOf('/Projects/Alice/x')).toBe('/{v}/{v}/x')
    expect(web.routeOf('/api/v1/123')).toBe('/api/v1/{v}')
    expect(web.routeOf('/')).toBe('/')
  })

  it('scrub cuts a huge string before and after the patterns run', () => {
    expect(web.scrub('a'.repeat(128 * 1024), { limit: 100 }).length).toBeLessThanOrEqual(100)
    expect(web.scrub('a'.repeat(128 * 1024)).length).toBeLessThanOrEqual(4096)
  })

  it('by default only network failures are reported; aborts never are', async () => {
    web.configure({ reportHttpErrors: false })
    const f = web.wrapFetch(async () => ({ ok: false, status: 404, statusText: 'Not Found' }))
    await f('/api/v1/missing/1')
    const aborted = web.wrapFetch(async () => { const e = new Error('aborted'); e.name = 'AbortError'; throw e })
    await expect(aborted('/api/v1/x')).rejects.toThrow('aborted')
    const down = web.wrapFetch(async () => { throw new TypeError('Network request failed') })
    await expect(down('/api/v1/t/2')).rejects.toThrow()
    await vi.advanceTimersByTimeAsync(2100)
    expect(sent().map((e) => e.code)).toEqual(['fetch_failed'])
  })

  it('sendFeedback posts JSON and surfaces failures', async () => {
    const ok = vi.fn(async () => ({ ok: true, status: 201, json: async () => ({ id: 'abc', message: 'Thanks, we read every note.' }) }))
    vi.resetModules(); globalThis.fetch = ok
    const w1 = await import('../telltale-core.js'); w1.init({ endpoint: '/api/v1' }); w1.setRoute('/search')
    const out = await w1.sendFeedback({ text: 'hi', category: 'bug', contact: 'a@b.c' })
    expect(out.id).toBe('abc')
    const [url, init] = ok.mock.calls[0]
    expect(url).toBe('/api/v1/feedback')
    expect(JSON.parse(init.body)).toMatchObject({ text: 'hi', category: 'bug', contact: 'a@b.c', page: '/search' })
    expect(init.headers['X-Telltale-Session']).toBe(w1.getSession())
    vi.resetModules()
    globalThis.fetch = vi.fn(async () => ({ ok: false, status: 429, json: async () => ({}) }))
    const w2 = await import('../telltale-core.js'); w2.init({ endpoint: '/x' })
    await expect(w2.sendFeedback({ text: 'x' })).rejects.toThrow()
  })

  it('with authFetch, reports go through it with keepalive and the host headers; feedback carries them too', async () => {
    const authFetch = vi.fn(async () => ({ ok: true, status: 202, json: async () => ({ id: 'n1' }) }))
    web.configure({ authFetch, headers: () => ({ 'X-Paper': 'p1' }) })
    web.report('js_error', { message: 'x' })
    await vi.advanceTimersByTimeAsync(2100)
    expect(calls.length).toBe(0) // not the plain fetch
    const [url, init] = authFetch.mock.calls[0]
    expect(url).toBe('/api/v1/_telltale/client')
    expect(init.keepalive).toBe(true)
    expect(init.headers).toMatchObject({ 'X-Paper': 'p1', 'Content-Type': 'application/json' })
    await web.sendFeedback({ text: 'hi' })
    expect(authFetch.mock.calls[1][0]).toBe('/api/v1/feedback')
    expect(authFetch.mock.calls[1][1].headers['X-Paper']).toBe('p1')
  })

  it('headers alone go on the plain fetch, as an object too', async () => {
    web.configure({ headers: { 'X-Paper': 'p2' } })
    web.report('js_error', { message: 'x' })
    await vi.advanceTimersByTimeAsync(2100)
    expect(calls[0].init.headers['X-Paper']).toBe('p2')
  })

  // the server answers a caller it will not take as for a path it does not have: 404, or 405 on an app whose catch-all
  // route takes only GET; an app's own auth layer may say 401
  it.each([404, 405, 401])('stops sending error reports after a %i, until the sign-in is configured again', async (status) => {
    globalThis.fetch.mockImplementation(async (url, init) => { calls.push({ url, init }); return { ok: false, status, json: async () => ({ detail: 'Not Found' }) } })
    web.report('first', { message: 'x' })
    await vi.advanceTimersByTimeAsync(2100)
    expect(calls.length).toBe(1)
    web.report('second', { message: 'x' }); web.flush()
    await vi.advanceTimersByTimeAsync(2100)
    expect(calls.length).toBe(1)
    await expect(web.sendFeedback({ text: 'hi' })).rejects.toMatchObject({ status }) // feedback still tries, and says why
    const authFetch = vi.fn(async () => ({ ok: true, status: 202 }))
    web.configure({ authFetch })
    web.report('after_sign_in', { message: 'x' })
    await vi.advanceTimersByTimeAsync(2100)
    expect(authFetch).toHaveBeenCalledOnce()
  })

  it('never throws when not initialised', async () => {
    vi.resetModules()
    const w = await import('../telltale-core.js')
    expect(() => w.report('x')).not.toThrow()
  })
})
