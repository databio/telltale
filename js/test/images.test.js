// Optional feedback images (SPEC 11): the client core sends the picture, and never with keepalive.
import { it, expect, vi } from 'vitest'

it('sendFeedback sends an image without keepalive, and a plain note with it', async () => {
  vi.resetModules()
  globalThis.fetch = vi.fn(async () => ({ ok: true, status: 201, json: async () => ({ id: 'abc' }) }))
  const web = await import('../telltale-core.js')
  web.init({ endpoint: '/api/v1' })
  await web.sendFeedback({ text: 'see picture', image: 'data:image/png;base64,iVBORw0KGgo=' })
  await web.sendFeedback({ text: 'no picture' })
  const [[, withImage], [, plain]] = globalThis.fetch.mock.calls
  expect(JSON.parse(withImage.body).image).toBe('data:image/png;base64,iVBORw0KGgo=')
  expect(withImage.keepalive).toBe(false) // browsers refuse keepalive bodies over 64 KB
  expect('image' in JSON.parse(plain.body)).toBe(false)
  expect(plain.keepalive).toBe(true)
})
