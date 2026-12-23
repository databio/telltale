import { describe, it, expect, vi } from 'vitest'
import { createClient, githubIssueUrl, TelltaleError } from '../telltale-client.js'

const json = (status, body) => ({ ok: status < 400, status, json: async () => body })
function setup(opts = {}, reply = () => json(200, {})) {
  const calls = []
  const fetch = vi.fn(async (url, init = {}) => { calls.push({ url: new URL(url), init }); return reply(url, init) })
  return { c: createClient({ apiBase: 'https://h.example/api/_telltale/', fetch, ...opts }), calls }
}

describe('createClient', () => {
  it('builds URLs, drops empty params, and defaults the queue to open', async () => {
    const { c, calls } = setup()
    await c.whoami(); await c.meta(); await c.health('a'); await c.summary({ app: 'a', since: '2026-01-01T00:00:00Z' })
    await c.queue({ app: 'a', limit: 5 }); await c.groups.list({ app: 'a', status: '', offset: 0 }); await c.feedback.list(); await c.proposals.list({ kind: 'bug' })
    const u = calls.map((x) => x.url.pathname.replace('/api/_telltale', '') + x.url.search)
    expect(u).toEqual(['/whoami', '/meta', '/health?app=a', '/summary?app=a&since=2026-01-01T00%3A00%3A00Z', '/queue?status=open&app=a&limit=5',
      '/groups?app=a&offset=0', '/feedback', '/proposals?kind=bug'])
    expect(calls.every((x) => x.init.method === 'GET')).toBe(true)
  })
  it('detail reads encode ids; writes send JSON', async () => {
    const { c, calls } = setup()
    await c.groups.get('a/b c', 'x'); await c.feedback.get('f1'); await c.proposals.get('p 1', 'x')
    await c.groups.patch('fp/1', { status: 'resolved' }, 'x'); await c.feedback.patch('f1', { status: 'triaged' }); await c.proposals.patch('p1', { status: 'accepted' }, 'x')
    await c.proposals.create({ app: 'x', title: 't' })
    expect(calls.map((x) => x.init.method + ' ' + x.url.pathname.replace('/api/_telltale', ''))).toEqual([
      'GET /groups/a%2Fb%20c', 'GET /feedback/f1', 'GET /proposals/p%201', 'PATCH /groups/fp%2F1', 'PATCH /feedback/f1', 'PATCH /proposals/p1', 'POST /proposals'])
    expect(calls[3].init.headers['Content-Type']).toBe('application/json')
    expect(JSON.parse(calls[3].init.body)).toEqual({ status: 'resolved' })
    expect(calls[3].url.searchParams.get('app')).toBe('x')
    expect(JSON.parse(calls[6].init.body)).toEqual({ app: 'x', title: 't' })
  })
  it('key (string or function) becomes a Bearer header; credentials passes through; no key means no header', async () => {
    let k = 'k1'
    const a = setup({ key: () => k }); await a.c.meta(); k = null; await a.c.meta()
    expect(a.calls[0].init.headers.Authorization).toBe('Bearer k1')
    expect('Authorization' in a.calls[1].init.headers).toBe(false)
    const b = setup({ key: 'abc', credentials: 'include' }); await b.c.meta()
    expect(b.calls[0].init.headers.Authorization).toBe('Bearer abc'); expect(b.calls[0].init.credentials).toBe('include')
  })
  it('errors carry the status and the API detail', async () => {
    const { c } = setup({}, () => json(403, { detail: 'this needs admin access' }))
    await expect(c.groups.patch('x', {})).rejects.toMatchObject({ name: 'TelltaleError', status: 403, message: 'this needs admin access' })
    const n = setup({}, () => json(500, null))
    await expect(n.c.meta()).rejects.toBeInstanceOf(TelltaleError)
    const down = createClient({ apiBase: 'https://h.example', fetch: async () => { throw new Error('boom') } })
    await expect(down.meta()).rejects.toMatchObject({ status: 0 })
  })
  it('uses the global fetch when none is given', async () => {
    const g = vi.fn(async () => json(200, { ok: 1 })); vi.stubGlobal('fetch', g)
    expect(await createClient({ apiBase: 'https://h.example' }).meta()).toEqual({ ok: 1 }); expect(g).toHaveBeenCalledOnce()
    vi.unstubAllGlobals()
  })
})

describe('githubIssueUrl', () => {
  it('ends the body with the telltale marker and sets the label', () => {
    const u = new URL(githubIssueUrl('o/r', 'T & t', 'body', 'p-1'))
    expect(u.origin + u.pathname).toBe('https://github.com/o/r/issues/new')
    expect(u.searchParams.get('title')).toBe('T & t'); expect(u.searchParams.get('labels')).toBe('telltale')
    expect(u.searchParams.get('body')).toBe('body\n\n<!-- telltale:id=p-1 -->')
  })
  it('keeps a huge body under the limit and still ends with the marker', () => {
    const s = githubIssueUrl('o/r', 'T', 'x é\n'.repeat(5000), 'p-2')
    expect(s.length).toBeLessThanOrEqual(8000)
    const body = new URL(s).searchParams.get('body')
    expect(body.endsWith('<!-- telltale:id=p-2 -->')).toBe(true); expect(body).toContain('trimmed')
    expect(githubIssueUrl('o/r', 'T', 'y'.repeat(9000), 'p', 500).length).toBeLessThanOrEqual(500)
  })
})
