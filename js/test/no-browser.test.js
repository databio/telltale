// @vitest-environment node
// The core must run where there is no browser (React Native, workers): no window, document, storage, sendBeacon or
// Blob, and no URL object (React Native's has no pathname or searchParams).
import { describe, it, expect, vi, afterAll } from 'vitest'

describe('core without a browser', () => {
  afterAll(() => vi.unstubAllGlobals())
  it('starts, reports, flushes and sends feedback', async () => {
    for (const name of ['navigator', 'Blob', 'URL']) vi.stubGlobal(name, undefined)
    for (const name of ['window', 'document', 'sessionStorage', 'localStorage', 'navigator', 'Blob', 'URL']) expect(globalThis[name]).toBeUndefined()
    const calls = []
    const authFetch = vi.fn(async (url, init) => { calls.push({ url, init }); return { ok: true, status: 201, json: async () => ({ id: 'f1' }) } })
    const tt = await import('../telltale-core.js')
    tt.init({ endpoint: 'https://myapp.example/api/v1', release: '3.1.0', client: 'myapp-mobile' })
    tt.configure({ authFetch })
    tt.setRoute('Results')
    tt.report('crash', { message: 'boom for bob@x.org', detail: tt.errDetail(new TypeError('boom')) })
    tt.flush()
    expect(calls[0].url).toBe('https://myapp.example/api/v1/_telltale/client')
    const body = JSON.parse(calls[0].init.body)
    expect(body.events[0]).toMatchObject({ code: 'crash', message: 'boom for [email]', route: 'Results', detail: { exception_type: 'TypeError' } })
    expect(body.session).toBe(tt.getSession())
    await expect(tt.sendFeedback({ text: 'the chart is confusing' })).resolves.toEqual({ id: 'f1' })
    expect(calls[1].url).toBe('https://myapp.example/api/v1/feedback')
  })
})
