// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, cleanup } from '@testing-library/react'
import { mountConsole } from '../console.js'
import { TelltaleConsole } from '../TelltaleConsole.jsx'

const BASE = 'https://host.example/api/v1/_telltale'
const PROP = { id: 'p1', app: 'demo', title: 'Search finds nothing', status: 'new', severity: 'high', kind: 'ux', source: 'reviewer', seen_count: 2,
  updated: new Date().toISOString(), summary: 's', suggested_fix: '', issue_title: 'It', issue_body: 'b', public_safe: true, gate_reasons: [], evidence: { fingerprints: [], feedback_ids: [] }, groups: [], feedback: [] }
const json = (status, body) => ({ ok: status < 400, status, json: async () => body })

// what the API answers a caller without access: the 404 of a path it does not have
const NO_ACCESS = () => json(404, { detail: 'Not Found' })

// a fake telltale API; `access` is what /whoami answers (null = no access, 404)
function fakeApi(access, { via = 'app', ...extra } = {}) {
  const calls = []
  const fn = vi.fn(async (url, init = {}) => {
    const u = new URL(url)
    const path = u.pathname.replace('/api/v1/_telltale', '')
    calls.push({ path, query: Object.fromEntries(u.searchParams), method: init.method, headers: init.headers || {}, credentials: init.credentials })
    if (path === '/whoami') return access ? json(200, { access, via }) : NO_ACCESS()
    if (!access) return NO_ACCESS()
    if (path === '/meta') return json(200, { api_version: '1', schema_version: 2, telltale_version: 't', apps: [{ app: 'demo', repo: 'o/r', repo_private: true, private_data: false, env: null }], console: true })
    if (path === '/queue') return json(200, [{ type: 'proposal', id: 'p1', app: 'demo', title: PROP.title, status: 'new', severity: 'high', ts: PROP.updated }])
    if (path === '/proposals') return json(200, [PROP, ...(extra.proposals || [])])
    if (path === '/groups') return json(200, extra.groups || [])
    if (path === '/feedback') return json(200, extra.feedback || [])
    if (path === '/summary') return json(200, { requests: 0, since: PROP.updated, until: PROP.updated, errors_by_kind: {}, by_client_type: {}, top_groups: [] })
    if (path === '/health') return json(200, { ok: true, store: 'sqlite', buffered: 0, dropped: 0 })
    if (path === '/usage') return json(200, extra.usage || { bucket: 'day', by: 'surface', keys: [], buckets: [] })
    if (path === '/proposals/p1') return json(200, PROP)
    return json(404, { detail: 'not found' })
  })
  fn.calls = calls
  return fn
}
const flush = () => new Promise((r) => setTimeout(r, 0))
let host
beforeEach(() => { host = document.createElement('div'); document.body.append(host); try { sessionStorage.clear() } catch {} })
afterEach(() => { cleanup(); host.remove(); vi.unstubAllGlobals() })

describe('mountConsole with the host app fetch', () => {
  it('no key prompt; admin actions are enabled when whoami says admin', async () => {
    const f = fakeApi('admin')
    const c = mountConsole(host, { apiBase: BASE, fetch: f, app: 'demo' })
    await waitFor(() => expect(host.textContent).toContain('Search finds nothing'))
    expect(host.querySelector('input[type=password]')).toBeNull()
    expect(host.textContent).toContain('admin login')
    expect(f.calls[0].path).toBe('/whoami')
    expect(f.calls.every((x) => !('Authorization' in x.headers))).toBe(true) // the host fetch adds the app's token itself
    host.querySelector('button.tt-console__row').click()
    await waitFor(() => expect(host.querySelector('[data-tt=panel]').textContent).toContain('Keep'))
    const keep = [...host.querySelectorAll('[data-tt=panel] button')].find((b) => b.textContent === 'Keep')
    expect(keep.disabled).toBe(false)
    c.destroy()
    expect(host.innerHTML).toBe('')
  })

  it('read access switches the change buttons off', async () => {
    mountConsole(host, { apiBase: BASE, fetch: fakeApi('read') })
    await waitFor(() => expect(host.textContent).toContain('Search finds nothing'))
    expect(host.textContent).toContain('read-only login')
    host.querySelector('button.tt-console__row').click()
    await waitFor(() => expect(host.querySelector('[data-tt=panel]').textContent).toContain('Keep'))
    const keep = [...host.querySelectorAll('[data-tt=panel] button')].find((b) => b.textContent === 'Keep')
    expect(keep.disabled).toBe(true)
  })

  it('no access (404) shows "not signed in", never a key prompt', async () => {
    mountConsole(host, { apiBase: BASE, fetch: fakeApi(null) })
    await waitFor(() => expect(host.textContent).toContain('Not signed in'))
    expect(host.querySelector('input[type=password]')).toBeNull()
  })

  // on an app whose catch-all route answers what it does not have with its own page (200) or 405
  it.each([[405, null], [200, 'page']])('no access answered %i by the app shows "not signed in"', async (status, page) => {
    const f = vi.fn(async () => ({ ok: status < 400, status, json: async () => { throw new SyntaxError(page || 'not json') } }))
    mountConsole(host, { apiBase: BASE, fetch: f })
    await waitFor(() => expect(host.textContent).toContain('Not signed in'))
  })

  it('a session that ends while the page is open shows "not signed in"; a missing item still says so', async () => {
    let access = 'admin'
    const f = vi.fn(async (url, init) => (access ? fakeApi('admin')(url, init) : NO_ACCESS()))
    mountConsole(host, { apiBase: BASE, fetch: f, app: 'demo' })
    await waitFor(() => expect(host.textContent).toContain('Search finds nothing'))
    access = null
    host.querySelector('[data-tt=tabs] button:last-child').click()
    await waitFor(() => expect(host.textContent).toContain('Not signed in'))
    cleanup(); host.replaceChildren()
    mountConsole(host, { apiBase: BASE, fetch: fakeApi('admin'), app: 'demo', open: { type: 'proposal', id: 'gone' } })
    await waitFor(() => expect(host.querySelector('[data-tt=panel]').textContent).toContain('Could not load this item'))
    expect(host.textContent).not.toContain('Not signed in')
  })
})

describe('standalone console (no host fetch)', () => {
  it('tries the cookie first (whoami, credentials include, no key) and skips the prompt on 200', async () => {
    const f = fakeApi('admin', { via: 'app' })
    vi.stubGlobal('fetch', f)
    mountConsole(host, { apiBase: BASE })
    await waitFor(() => expect(host.textContent).toContain('Search finds nothing'))
    expect(f.calls[0]).toMatchObject({ path: '/whoami', credentials: 'include' })
    expect('Authorization' in f.calls[0].headers).toBe(false)
    expect(host.querySelector('input[type=password]')).toBeNull()
  })

  it('shows the key prompt only after whoami is 404, then signs in with the key', async () => {
    const calls = []
    vi.stubGlobal('fetch', vi.fn(async (url, init = {}) => {
      const path = new URL(url).pathname.replace('/api/v1/_telltale', '')
      calls.push({ path, auth: (init.headers || {}).Authorization })
      const ok = (init.headers || {}).Authorization === 'Bearer the-admin-key-123456'
      if (path === '/whoami') return ok ? json(200, { access: 'admin', via: 'key' }) : NO_ACCESS()
      if (!ok) return NO_ACCESS()
      if (path === '/meta') return json(200, { api_version: '1', schema_version: 2, telltale_version: 't', apps: [{ app: 'demo' }], console: true })
      return json(200, [])
    }))
    mountConsole(host, { apiBase: BASE })
    await waitFor(() => expect(host.querySelector('input[type=password]')).not.toBeNull())
    expect(calls[0]).toEqual({ path: '/whoami', auth: undefined })
    const input = host.querySelector('input[type=password]')
    input.value = 'the-admin-key-123456'
    host.querySelector('form').dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))
    await waitFor(() => expect(host.textContent).toContain('admin key'))
    expect(host.querySelector('input[type=password]')).toBeNull()
  })

  it('a wrong key is refused, never taken for admin', async () => {
    const calls = []
    vi.stubGlobal('fetch', vi.fn(async (url, init = {}) => {
      calls.push({ path: new URL(url).pathname.replace('/api/v1/_telltale', ''), method: init.method || 'GET' })
      return NO_ACCESS()   // every call: the key is wrong
    }))
    mountConsole(host, { apiBase: BASE })
    await waitFor(() => expect(host.querySelector('input[type=password]')).not.toBeNull())
    host.querySelector('input[type=password]').value = 'a-wrong-key-123456789'
    host.querySelector('form').dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))
    await waitFor(() => expect(host.textContent).toContain('That key was not accepted.'))
    expect(host.querySelector('input[type=password]')).not.toBeNull()
    expect(host.querySelector('[data-tt=role]').textContent).toBe('')   // no access was given
    expect(host.querySelector('[data-tt=tabs]').hidden).toBe(true)
    expect(calls.every((c) => c.method === 'GET')).toBe(true)   // nothing was tried as a write
  })
})

// The key goes to one API and stays in memory. Nothing in the page address can point the console somewhere else.
describe('where the key goes', () => {
  const KEY = 'the-admin-key-123456'
  const signIn = async (el) => {
    await waitFor(() => expect(el.querySelector('input[type=password]')).not.toBeNull())
    el.querySelector('input[type=password]').value = KEY
    el.querySelector('form').dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))
    await waitFor(() => expect(el.textContent).toContain('admin key'))
  }
  it('the standalone page ignores ?api=, never writes the key to storage, and a new console asks again', async () => {
    const sent = []   // [origin, Authorization] of every request
    vi.stubGlobal('fetch', vi.fn(async (url, init = {}) => {
      const u = new URL(url), auth = (init.headers || {}).Authorization
      sent.push([u.origin, auth])
      const path = u.pathname.replace('/api/v1/_telltale', '')
      if (auth !== 'Bearer ' + KEY) return NO_ACCESS()
      if (path === '/whoami') return json(200, { access: 'admin', via: 'key' })
      if (path === '/meta') return json(200, { api_version: '1', schema_version: 2, telltale_version: 't', apps: [{ app: 'demo' }], console: true })
      return json(200, [])
    }))
    localStorage.clear()
    history.replaceState(null, '', '/api/v1/_telltale/admin/?api=https://evil.example/api')
    host.id = 'app'
    await import('../boot.js')
    await signIn(host)
    expect(sent.length).toBeGreaterThan(2)
    expect(sent.every(([origin]) => origin === location.origin)).toBe(true)
    expect(sent.some(([, auth]) => auth === 'Bearer ' + KEY)).toBe(true)
    for (const st of [sessionStorage, localStorage]) expect(JSON.stringify(Object.entries(st))).not.toContain(KEY)
    expect(document.cookie).not.toContain(KEY)

    // what a reload does: a fresh console for the same API has no key, so it asks again
    sent.length = 0
    const again = document.createElement('div'); document.body.append(again)
    const c = mountConsole(again, { apiBase: location.origin + '/api/v1/_telltale' })
    await waitFor(() => expect(again.querySelector('input[type=password]')).not.toBeNull())
    expect(sent.length).toBeGreaterThan(0)
    expect(sent.every(([, auth]) => auth === undefined)).toBe(true)
    c.destroy(); again.remove()
    history.replaceState(null, '', '/')
  })
})

describe('TelltaleConsole (React)', () => {
  it('mounts with props, uses the injected fetch, and does not remount when the fetch identity changes', async () => {
    const f = fakeApi('admin')
    const { rerender, container } = render(<TelltaleConsole apiBase={BASE} fetch={(u, i) => f(u, i)} app="demo" />)
    await waitFor(() => expect(screen.getByText('Search finds nothing')).toBeTruthy())
    expect(container.querySelector('.tt-console')).not.toBeNull()
    const n = f.calls.length
    rerender(<TelltaleConsole apiBase={BASE} fetch={(u, i) => f(u, i)} app="demo" />)
    await flush()
    expect(f.calls.length).toBe(n)
    expect(container.querySelector('input[type=password]')).toBeNull()
  })
})

describe('deep links', () => {
  it('open: {type,id} opens the detail panel straight away, over the Inbox', async () => {
    mountConsole(host, { apiBase: BASE, fetch: fakeApi('admin'), app: 'demo', open: { type: 'proposal', id: 'p1' } })
    await waitFor(() => expect(host.querySelector('[data-tt=panel]').textContent).toContain('Keep'))
    expect(host.querySelector('[data-tt=panel]').hidden).toBe(false)
    expect(host.querySelector('[data-tt=tabs] [aria-current=page]').textContent).toBe('Inbox')
  })
  it('view picks the first tab', async () => {
    mountConsole(host, { apiBase: BASE, fetch: fakeApi('admin'), app: 'demo', view: 'stats' })
    await waitFor(() => expect(host.querySelector('[data-tt=tabs] [aria-current=page]').textContent).toBe('Stats'))
  })
  it('React wrapper passes open and view', async () => {
    render(<TelltaleConsole apiBase={BASE} fetch={fakeApi('admin')} app="demo" open={{ type: 'proposal', id: 'p1' }} />)
    await waitFor(() => expect(document.body.textContent).toContain('Keep'))
    expect(document.querySelector('[data-tt=panel]').hidden).toBe(false)
  })
})

describe('Stats', () => {
  const hour = (start, ui, api, errors) => ({ start, requests: ui + api, errors, by: { ui: { requests: ui, errors: 0 }, api: { requests: api, errors } } })
  const usage = { bucket: 'hour', by: 'surface', keys: ['ui', 'api'], buckets: [hour('2026-01-01T00:00:00Z', 3, 40, 2), hour('2026-01-01T01:00:00Z', 0, 5, 0)] }
  it('asks for the picked window and split, and its table has the numbers', async () => {
    const f = fakeApi('admin', { usage })
    mountConsole(host, { apiBase: BASE, fetch: f, app: 'demo', view: 'stats' })
    const asked = () => f.calls.filter((c) => c.path === '/usage').map((c) => c.query)
    const days = (q) => Math.round((Date.now() - new Date(q.since)) / 864e5)
    await waitFor(() => expect(host.querySelector('[data-tt=usage] table')).toBeTruthy())
    const numbers = [...host.querySelectorAll('[data-tt=usage] tbody tr')].map((r) => [...r.children].slice(1).map((c) => c.textContent))
    expect(numbers).toEqual([['3', '40', '43', '2'], ['0', '5', '5', '0']])
    expect(asked()[0]).toMatchObject({ app: 'demo', bucket: 'hour', by: 'surface', background: 'exclude' })
    expect(days(asked()[0])).toBe(7)

    const win = host.querySelector('[data-tt=winSel]')
    win.value = '30'; win.dispatchEvent(new Event('change'))
    await waitFor(() => expect(asked()).toHaveLength(2))
    expect(asked()[1]).toMatchObject({ bucket: 'day', by: 'surface' })
    expect(days(asked()[1])).toBe(30)
    await flush(); await flush()
    ;[...host.querySelectorAll('[data-tt=usage] .tt-console__chip')].find((b) => b.textContent === 'Client').click()
    await waitFor(() => expect(asked()).toHaveLength(3))
    expect(asked()[2]).toMatchObject({ bucket: 'day', by: 'client_type' })
  })
})

// An answer that comes back after the user has moved on must not be drawn: its buttons would act on the wrong item.
describe('slow answers', () => {
  const FB = (id) => ({ id, ts: '2026-01-01T00:00:00Z', status: 'new', category: 'bug', text_scrubbed: 'note ' + id })
  // fakeApi, but a path in `held` answers only once release(path) is called
  function slowApi(held) {
    const api = fakeApi('admin', { feedback: [FB('a'), FB('b')] })
    const waiting = {}
    const fetch = async (url, init) => {
      const path = new URL(url).pathname.replace('/api/v1/_telltale', '')
      if (held.includes(path)) await new Promise((r) => { waiting[path] = r })
      return /^\/feedback\/./.test(path) ? json(200, FB(path.slice(10))) : api(url, init)
    }
    return { fetch, release: async (path) => { waiting[path](); await flush(); await flush() } }
  }
  const panel = () => host.querySelector('[data-tt=panel]').textContent
  const click = (sel, text) => [...host.querySelectorAll(sel)].find((b) => b.textContent.includes(text)).click()
  const opened = async (held) => {
    const s = slowApi(held)
    const c = mountConsole(host, { apiBase: BASE, fetch: s.fetch, app: 'demo' })
    await waitFor(() => expect(host.textContent).toContain('note a'))
    return { ...s, c }
  }

  it('the panel shows the item opened last', async () => {
    const { release } = await opened(['/feedback/a'])
    click('.tt-console__row', 'note a'); click('.tt-console__row', 'note b')
    await waitFor(() => expect(panel()).toContain('note b'))
    await release('/feedback/a')
    expect(panel()).toContain('note b'); expect(panel()).not.toContain('note a')
  })
  it('the page shows the tab picked last', async () => {
    const { release } = await opened(['/usage'])
    click('.tt-console__tab', 'Stats'); await flush(); click('.tt-console__tab', 'Inbox')
    await waitFor(() => expect(host.textContent).toContain('note a'))
    await release('/usage')
    expect(host.querySelector('[data-tt=main]').textContent).toContain('note a')
  })
  it('a console that was destroyed draws nothing', async () => {
    const { c, release } = await opened(['/usage'])
    click('.tt-console__tab', 'Stats'); await flush(); c.destroy()
    mountConsole(host, { apiBase: BASE, fetch: fakeApi('admin'), app: 'demo' })
    await waitFor(() => expect(host.textContent).toContain('Search finds nothing'))
    await release('/usage')
    expect(host.querySelector('[data-tt=main]').textContent).toContain('Search finds nothing')
  })
})

// The Inbox must show every item that still needs a person, whatever its age, and show each one once.
describe('Inbox stages', () => {
  const G1 = { fingerprint: 'fp1', code: 500, method: 'GET', route: '/a', status: 'new', count: 3, last_seen: new Date().toISOString() }
  const G2 = { fingerprint: 'fp2', code: 404, method: 'GET', route: '/b', status: 'new', count: 1, last_seen: '2020-01-01T00:00:00Z' }
  it('reads every list with no time window', async () => {
    const f = fakeApi('admin')
    mountConsole(host, { apiBase: BASE, fetch: f, app: 'demo' })
    await waitFor(() => expect(host.textContent).toContain('Search finds nothing'))
    const lists = f.calls.filter((c) => ['/proposals', '/groups', '/feedback'].includes(c.path))
    expect(lists.map((c) => c.path).sort()).toEqual(['/feedback', '/groups', '/proposals'])
    expect(lists.every((c) => c.query.since === '1970-01-01T00:00:00Z')).toBe(true)
    expect(f.calls.some((c) => c.path === '/queue')).toBe(false)
  })
  it('To do hides a problem an open suggested fix cites, and keeps old uncited ones', async () => {
    const cites = { ...PROP, id: 'p2', title: 'Fix /a', evidence: { fingerprints: ['fp1'], feedback_ids: [] } }
    mountConsole(host, { apiBase: BASE, fetch: fakeApi('admin', { proposals: [cites], groups: [G1, G2] }), app: 'demo' })
    await waitFor(() => expect(host.textContent).toContain('Fix /a'))
    const titles = [...host.querySelectorAll('[data-tt=main] .tt-console__row-title')].map((e) => e.textContent)
    expect(titles).not.toContain('500 GET /a')
    expect(titles).toContain('404 GET /b')   // two years old, still in To do
    // Reported still lists both problems
    ;[...host.querySelectorAll('.tt-console__stage')].find((b) => b.textContent.startsWith('Reported')).click()
    const reported = [...host.querySelectorAll('[data-tt=main] .tt-console__row-title')].map((e) => e.textContent)
    expect(reported).toEqual(expect.arrayContaining(['500 GET /a', '404 GET /b']))
  })
  it('a dismissed fix no longer hides the problem it cites', async () => {
    const dismissed = { ...PROP, id: 'p3', title: 'Old fix', status: 'dismissed', evidence: { fingerprints: ['fp1'], feedback_ids: [] } }
    mountConsole(host, { apiBase: BASE, fetch: fakeApi('admin', { proposals: [dismissed], groups: [G1] }), app: 'demo' })
    await waitFor(() => expect(host.textContent).toContain('500 GET /a'))
    expect(host.querySelector('[data-tt=main]').textContent).not.toContain('Old fix')
  })
})
