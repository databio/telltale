// Runs the client core on Hermes, React Native's JavaScript engine, with no browser or Node globals.
// Bundled by run.sh; everything here is synchronous, so no event loop is needed.
import * as tt from '../../telltale-core.js'
import cases from '../../../spec/scrub_cases.json'

const say = typeof print === 'function' ? print : console.log
let failed = 0
function check(name, ok) { if (!ok) failed++; say(`${ok ? 'ok' : 'FAIL'} ${name}`) }

// Scrubbing must match Node and Python exactly: a pattern that behaves differently here would leak quietly.
cases.forEach((c, i) => {
  const got = tt.scrub(c.input)
  check(`scrub case ${i}`, got === c.expected)
  if (got !== c.expected) say(`  expected ${JSON.stringify(c.expected)}\n  got      ${JSON.stringify(got)}`)
})

const calls = []
const fakeFetch = (url, init) => { calls.push({ url, init }); return Promise.resolve({ ok: true, status: 201, json: () => Promise.resolve({ id: 'f1' }) }) }
if (typeof setTimeout !== 'function') globalThis.setTimeout = () => 0
if (typeof clearTimeout !== 'function') globalThis.clearTimeout = () => {}

tt.init({ endpoint: 'https://myapp.example/api/v1', release: '3.1.0', client: 'myapp-mobile' })
tt.configure({ authFetch: fakeFetch })
tt.setRoute('Results')
let err
try { null.x } catch (e) { err = e }
tt.report('crash', { message: `boom for bob@x.org: ${err.message}`, detail: tt.errDetail(err) })
tt.flush()
const body = calls[0] && JSON.parse(calls[0].init.body)
check('flush posts to the events endpoint', calls[0] && calls[0].url === 'https://myapp.example/api/v1/_telltale/client')
check('client header names the app', calls[0] && calls[0].init.headers['X-Telltale-Client'] === 'myapp-mobile/3.1.0')
check('report is scrubbed', body && body.events[0].message.indexOf('bob@x.org') < 0 && body.events[0].message.indexOf('[email]') >= 0)
check('report carries the route and error type', body && body.events[0].route === 'Results' && body.events[0].detail.exception_type === 'TypeError')
check('top frame read from a Hermes stack', body && /:/.test(body.events[0].detail.top_frame || '') && !/address at/.test(body.events[0].detail.top_frame))
check('session id made without crypto or storage', /^[A-Za-z0-9._-]{8,64}$/.test(tt.getSession()))
check('routeOf on an absolute URL', tt.routeOf('https://h.example/api/v1/participants/123?release=4') === '/api/v1/participants/{v}')
tt.sendFeedback({ text: 'the chart is confusing' })
check('feedback posts to the feedback endpoint', calls[1] && calls[1].url === 'https://myapp.example/api/v1/feedback')

say(failed ? `${failed} failed` : 'all passed')
if (failed) throw new Error(`${failed} Hermes checks failed`)
