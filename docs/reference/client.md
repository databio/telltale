---
description: The client core's functions, how it sends reports and the sign-in, and what the host app adds for its platform.
---

# Client core

`telltale-core.js` is the client side of telltale. It reports errors to your app's backend and sends feedback notes. It runs on any JavaScript platform: browsers, React Native, workers. It has no dependencies, uses no `window`, `document` or storage, and has no UI.

The backend must have telltale installed, with the [Python package](python.md) or the [Node package](node.md).

The core scrubs, batches and sends error reports, and sends feedback notes. The host app does the rest for its platform:

- **Catch errors** and pass them to `report()`. In a browser that is `window` `error` and `unhandledrejection`; in React Native, `ErrorUtils.setGlobalHandler`; in React, an error boundary.
- **Call `flush()`** when the page is hidden or the app goes to the background.
- **Build the feedback form** with its own components, and send with `sendFeedback()`.

Starting points for each platform are in [examples/](https://github.com/databio/telltale/tree/main/examples): a React web app, a React Native app, and a page without React (Astro, Svelte, plain HTML).

## Add it to an app

1. Copy the core into your app. Run this from a checkout of the telltale repo:

    ```bash
    scripts/vendor.sh js path/to/app/src/vendor/telltale
    ```

    To update later, run the same command again. Do not edit the copy. It holds these files:

    - `telltale-core.js`: error reports and feedback.
    - `telltale-client.js`: a client for the telltale API, described in [The JavaScript API client](api.md#the-javascript-api-client).
    - `console/`: the [console](console.md), with its React wrapper `TelltaleConsole.jsx`.
    - `*.d.ts`: TypeScript types.

2. Start it once, as early as you can, with your app's signed-in fetch:

    ```js
    import * as tt from './vendor/telltale/telltale-core.js'

    tt.init({ endpoint: '/api', release: import.meta.env.VITE_RELEASE, authFetch: myAuthedFetch })
    ```

    A phone app passes the full URL of the API as `endpoint`, and also passes `client: 'myapp'`, so its calls are recorded as the app's own client rather than a browser.

3. Pass your platform's errors to `tt.report()`, and call `tt.flush()` when the page is hidden or the app goes to the background. Send feedback from your own form with `tt.sendFeedback()`.

4. Tell telltale the current route or screen when it changes, with `tt.setRoute('/projects/:id')`. Pass the pattern, never the real URL.

5. Optionally, wrap your fetch so the backend can tie a request to a session, and so network failures are reported:

    ```js
    window.fetch = tt.wrapFetch(window.fetch.bind(window))
    ```

## Functions

### `init(options)`

Starts telltale. Call once, before the app renders; later calls do nothing.

| Option | Default | Meaning |
|---|---|---|
| `endpoint` | `''` | The app's API prefix, such as `/api`, or a full URL. |
| `release` | `'dev'` | Release label sent with each report. |
| `client` | `'web'` | Name sent in the `X-Telltale-Client` header. |
| `session` | random | The host's own session id. |
| `flushMs` | `2000` | How long reports wait in the queue before they are sent. |
| `maxBatch` | `20` | Queue size that sends at once. |
| `scrubExtra` | `[]` | Extra regexes to scrub from report text. |
| `reportHttpErrors` | `false` | Also report failed API responses. |
| `authFetch`, `headers` | none | The sign-in, as in `configure` below. |

Reports go to `{endpoint}/_telltale/client` and feedback to `{endpoint}/feedback`. Use a full URL for `endpoint` when the app is not served from the API's origin, as in a phone app.

`client: 'web'` is recorded as the app's web UI. Any other name, such as `myapp-mobile`, is recorded as the app's own client.

Without `session`, each `init` makes a new random id, kept in memory.

Leave `reportHttpErrors` off when the API has telltale, which records failed responses itself.

### `configure({ reportHttpErrors, authFetch, headers })`

Changes `reportHttpErrors`, `authFetch` or `headers` after `init`, for example after the user signs in.

- `authFetch` is your app's own authenticated fetch. Feedback and error reports both go through it, so the server knows who is signed in.
- `headers` is an object, or a function that returns one when each call is made. It is added to feedback and error reports.

After a 404 or 405 (what the server answers a caller it will not take: your app's answer for a path it does not have) or a 401 (from your app's own auth layer), no more error reports are sent until you call `configure` with `authFetch` or `headers` again. See [Sending the sign-in](#sending-the-sign-in).

### `report(code, { message, detail, route })`

Queues one error report. `code` is a short machine code such as `js_error`, `crash` or `render_crash`. Pass `detail: errDetail(error)` so the same error groups together wherever it was caught. It never throws.

### `flush()`

Sends queued reports now, with `keepalive`. Call it when the page is hidden or the app goes to the background.

### `wrapFetch(fetch)`

Returns a fetch that adds the `X-Telltale-Client` and `X-Telltale-Session` headers to calls to your own API, and reports network failures of any call as `fetch_failed`. Your own API means a relative URL, or the API's or the page's origin; other sites never get the headers. In a browser, use it like this:

```js
window.fetch = tt.wrapFetch(window.fetch.bind(window))
```

If your API is on another origin, allow those two headers in your CORS settings.

### `setRoute(pattern)`

Sets the current route pattern, such as `/projects/:id`, or a screen name. Call it on each route change. Pass the pattern, never the real URL.

### `sendFeedback({ text, category, contact, page, entity_type, entity_id })`

Sends a feedback note. Resolves with `{id, message}`.

On failure it rejects with an error whose `status` is the HTTP status (0 when there was no answer) and whose message is the server's detail. The core writes no text for users, so word the error yourself. 404 or 405 means the sender may not send here, usually because they are not signed in (an auth layer of your app may answer 401 instead), and 429 that they sent too many notes.

### Others

- `errDetail(error)` makes the `detail` of a report: `exception_type`, and `top_frame` as `file.js:function` (browser and Hermes stacks).
- `scrub(text)` returns text with private details replaced.
- `routeOf(url)` makes a route pattern from a URL.
- `getSession()` returns the session id.

## How reports are sent

Reports go out in batches, after `flushMs` or once `maxBatch` are queued, and whenever you call `flush()`. They are sent with your `authFetch`, or the plain `fetch`, and `keepalive: true`, so a page that is closing still sends.

A repeat of the same report within 10 seconds is skipped. One session sends at most 100 reports. If the server answers 404, 405 or 401, no more reports are sent, so a signed-out visitor does not keep trying.

Build every report's `detail` with `errDetail(error)`, so the same crash lands in the same group wherever it was caught.

## What leaves the client

Everything is scrubbed in the client and again on the server: emails, tokens, file paths, long ids, IP addresses and phone numbers.

For a failed API call, the report carries a route pattern and the query parameter names, never their values. The route pattern keeps up to the first three plain lowercase path segments, and every other segment becomes `{v}`.

## Sending the sign-in

By default the server takes feedback and error reports only from signed-in callers, and answers anyone else as it answers a path it does not have: a plain 404, or 405 on an app whose catch-all route takes only GET. [Who may send](configuration.md#who-may-send) has the server's side. The client has to send the sign-in along, and how depends on which of the three server setups you chose.

### Signed-in callers only

This is the default on the server. Give telltale your app's own fetch, the one that adds its sign-in:

```js
import { configure } from './vendor/telltale/telltale-core.js'

configure({ authFetch: myAuthedFetch })
```

Feedback and error reports both go through it, so the server knows who is signed in and can attach the sender. telltale passes `keepalive: true` in the options, so your fetch should hand its options on to the real `fetch`.

When a signed-out visitor sends feedback, `sendFeedback` rejects with `status` 404, or 405 if your app ends with a catch-all route that takes only GET. Show them a message such as "Sign in to send feedback." Treat 401 the same, in case an auth layer of your app answers first.

### Signed in, or holding something your app accepts

If the server's intake hook also lets in callers who hold something else, such as a secret link, send it as a header:

```js
configure({ authFetch: myAuthedFetch, headers: () => ({ 'X-Myapp-Paper': currentPaperId() }) })
```

The headers go on feedback and on error reports. If your API is on another origin, allow the header in your CORS settings.

### Anyone

With `TELLTALE_OPEN_INTAKE=true` on the server, you need neither. Without `authFetch` and `headers`, the client sends with the plain `fetch`.

## The console in your app

`scripts/vendor.sh js` also copies the console to `console/`, with a React wrapper, `TelltaleConsole`. Its props, the `mountConsole` options and how to style it are in [Console](console.md).
