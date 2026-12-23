// telltale setup for a web app. Import this once, first thing in main.jsx.
import * as tt from './vendor/telltale/telltale-core.js'
import { apiFetch } from './api' // your fetch that adds the sign-in; the server takes reports only from signed-in callers

tt.init({ endpoint: '/api/v1', release: import.meta.env.VITE_RELEASE || 'dev', authFetch: apiFetch })

window.addEventListener('error', (e) =>
  tt.report('js_error', { message: e.error?.message || e.message, detail: tt.errDetail(e.error) }))
window.addEventListener('unhandledrejection', (e) =>
  tt.report('unhandled_rejection', { message: e.reason?.message || String(e.reason), detail: tt.errDetail(e.reason) }))
// send what is queued when the tab is hidden or closed
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') tt.flush() })

// Optional: wrap fetch so network failures are reported and calls to your API carry the session id.
window.fetch = tt.wrapFetch(window.fetch.bind(window))

// Tell telltale the route pattern (never the real URL) when it changes, e.g. with React Router:
//   router.subscribe((s) => tt.setRoute('/' + s.matches.map((m) => m.route.path || '').filter(Boolean).join('/')))
