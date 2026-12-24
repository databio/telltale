---
description: The telltale HTTP API, its access rules, its records and their statuses, and the Python and JavaScript clients for it.
---

# API

An app with telltale serves the API at `{api_prefix}/_telltale/`. It can also run as its own server with `telltale serve`, against any database that holds telltale's tables. How each package mounts it is in [Python package](python.md#the-api) and [Node package](node.md#the-api).

The full contract is [spec/SPEC.md](https://github.com/databio/telltale/blob/main/spec/SPEC.md), with exact shapes in [spec/openapi.yaml](https://github.com/databio/telltale/blob/main/spec/openapi.yaml). The Python and Node packages both pass the conformance suite in `spec/conformance/`.

## Endpoints

| Endpoint | Returns |
|---|---|
| `GET /whoami` | The caller's access, `{access, via}` |
| `GET /meta` | Versions, the apps served, and each app's repo |
| `GET /health` | Buffer and store counts, including dropped records |
| `GET /summary` | Request and error totals for a window, by client type, with proposal counts |
| `GET /usage` | Requests over time, in hour or day buckets, split by surface, client type or route |
| `GET /queue` | Open items that need a person |
| `GET /groups`, `GET /groups/{fingerprint}` | Problem groups |
| `GET /events` | The stored events of a time window, newest first (Python only) |
| `GET /feedback`, `GET /feedback/{id}` | Feedback notes |
| `GET /proposals`, `GET /proposals/{id}` | Proposed fixes |
| `PATCH /groups/{fingerprint}`, `/feedback/{id}`, `/proposals/{id}` | Change status, note or issue link; a feedback item also takes a `reply` to its sender (admin) |
| `POST /proposals` | Add a proposal, or update the one with the same `dedupe_key` (admin) |
| `GET /admin/` | The [console](console.md), when it is turned on |

Errors come back as `{"detail": "..."}`, except the answer to a caller without access (see [Access](#access)).

An API mounted in an app serves only that app: any other `?app=` is 404. Its reads and changes never touch another app's rows, even in a shared database.

### Parameters

- `since` defaults to 7 days ago for summary, groups, events and feedback, and 30 days ago for usage. Proposals and the queue use `since` only when you pass it, so open items never age out.
- `status` and `kind` filter lists. The queue's `status` defaults to `open`.
- `limit` defaults to 50, with a maximum of 500. `offset` defaults to 0.
- `app` matters only for a server that holds several apps. When the database holds more than one app, a call without it is 400.

### Events by time

`GET /events` lists single events, to see who did what in a given half hour. It takes `since`, `until` (default now), `kind`, `limit` and `offset`. An event at exactly `since` or `until` is included. An event's `ts` is when its request ended, not when it started. `client` names the software, `actor` is the caller's hash, which changes every day at 00:00 UTC, and `detail.param_names` lists the query parameters that were used, never their values.

It lists only what was stored. Events past the [volume caps](#volume-caps) are missing, and `/health` counts them as `suppressed`. The Node package does not have this endpoint. `telltale events` reads it from the [command line](cli.md#who-sent-the-slow-requests).

### Usage over time

`GET /usage` counts requests per hour or per day, split into parts for a stacked bar chart. It reads the hourly counts,
which outlive the per-minute ones (see [Retention](configuration.md#retention)), so it can reach back years.

| Parameter | Default | Meaning |
|---|---|---|
| `since`, `until` | 30 days ago, now | The window. `since` is rounded down to the hour and `until` up, so the hour in progress is included. |
| `bucket` | `hour` for 7 days or less, else `day` | `hour` or `day`. Hours cover at most 31 days. |
| `by` | `surface` | `surface`, `client_type` or `route`. With `route`, the 8 busiest routes keep their own part and the rest are `other`. |
| `tz` | `UTC` | The time zone that cuts days, such as `America/New_York`. An unknown zone is 400. |
| `background` | `exclude` | `include` counts background traffic too. |

```json
{
  "app": "myapp", "since": "2026-11-17T16:00:00Z", "until": "2026-12-17T17:00:00Z",
  "bucket": "day", "by": "surface", "tz": "America/New_York", "background": "exclude",
  "keys": ["api", "ui", "mcp"],
  "buckets": [
    {"start": "2026-12-16", "requests": 1201, "errors": 0, "avg_ms": 212, "max_ms": 9211,
     "by": {"api": {"requests": 1150, "errors": 0}, "ui": {"requests": 45, "errors": 0}, "mcp": {"requests": 6, "errors": 0}}}
  ]
}
```

Every bucket in the window is listed, zeros included. A day's `start` is the local date in `tz`; an hour's is its UTC
start. An hour belongs to the day its start falls in, so in a zone with a half-hour offset each day is off by half an
hour. `keys` lists the parts with the most requests first, and `other` last. A bucket lists only the parts it has.
`avg_ms` and `max_ms` are null in a bucket with no requests.

**Background traffic** is requests that are not use. By default `/usage` leaves out two kinds:

- MCP protocol traffic. An AI tool with your MCP server configured connects, lists tools and pings all day, and each is a
  request on the `mcp` surface. Only tool calls, recorded with method `TOOL`, count as use.
- The routes you list in `TELLTALE_BACKGROUND_ROUTES`, such as a settings poll every open page makes once a minute.

They are still stored, and `/summary` still counts them. With `background=include`, the requests in all buckets add up
to `/summary`'s `requests` for the same window. Nothing records who made a request, so there is no split by caller.

`/summary` takes its request counts from the same hourly counts, over the window rounded out to whole hours. Its error
counts come from events, which are pruned after `TELLTALE_RETENTION_DAYS`; `events_since` says where they start. `/meta`
gives each app's `oldest_hour`, the start of its oldest hourly count.

## Access

Send `Authorization: Bearer <key>`. The read key may call any GET. The admin key may call everything.

- A wrong or missing key gets what your app answers for a path it does not have, usually a plain 404. See [Callers without access](#callers-without-access).
- The read key on a write gets 403.
- A key shorter than 16 characters is not used. Python refuses it at startup, and Node ignores it with a warning.

`GET /whoami` answers `{access, via}`. `access` is `"admin"` or `"read"`. `via` is `"key"`, `"app"` (the app's own login) or `"issuer"` (a [trusted issuer](python.md#a-trusted-issuer), Python only).

### Callers without access

A caller without a valid key, app login or issuer signature gets exactly what your app answers for the same request to a path it does not have. telltale hands the request back to your app as if none of its routes matched: Python sends it through your app's router again with telltale's routes switched off, and Node passes it on with `next()`. So your app's own routes and error handlers answer it. Usually that is a plain 404, with FastAPI's default `{"detail": "Not Found"}`. If your app ends with a catch-all route for its pages that takes only GET, a POST gets your app's 405, as any made-up path would. There is no `WWW-Authenticate` header and no telltale text. A method a route does not take, such as `DELETE /meta`, gets the same answer, and so does a path with a slash added, such as `/meta/`, instead of a redirect.

So someone who probes your app cannot tell from the answers that it runs telltale, or which version. With no key, `authorize` hook or trusted issuer set, the API is not there at all.

The catch: a wrong key and a wrong URL look the same. The CLI says so when it gets a 404.

### Lockout after failed calls

After 20 refused calls in a minute from one address, every call from that address gets the same answer until the minute has passed. This holds even for a call with the right key or a valid app login, so guessing past the limit tells nothing, and the lockout does not show that the path is real. `TELLTALE_MAX_AUTH_FAILS_PER_MIN` changes the number. The refusal is logged at most once a minute, never with the key.

Refused feedback and error-report calls count toward the same lockout.

Behind a reverse proxy, set `TELLTALE_PROXY_HOPS` or `TELLTALE_TRUST_CF` (see [The caller's address](configuration.md#the-callers-address)). Otherwise every caller shares the proxy's address, and one bad client locks all of them out.

### The app's own login

To let people who are signed in to your app use the API without a key, set an `authorize` hook. In Python it looks like this:

```python
def authorize(request):
    user = user_from_token(request.headers.get("authorization"))
    if user and user.is_admin:
        return "admin"
    return None


tt.authorize = authorize
```

In Node, pass it to `createTelltale`:

```js
const tt = createTelltale({
  app: 'myapp',
  apiPrefix: '/api',
  authorize: async (req) => ((await isAdmin(req)) ? 'admin' : null),
})
```

The hook returns `"admin"`, `"read"` or nothing. It may be sync or async.

- A bearer that equals a telltale key is used as that key. Any other credential, such as your own bearer token or a session cookie, goes to the hook.
- No answer from the hook gets your app's answer for an unknown path, as above. `"read"` gets 403 on writes.
- An exception in the hook counts as no answer, and is logged.
- With a hook set, the API works even when no key is set.

The contact on a feedback note is returned only to an admin who is a person: someone signed in through the app, or an admin whose call a trusted issuer signed. A key holder never sees who sent a note. No answer ever has a note's sender key.

### Writes

A write is a PATCH or `POST /proposals`.

- It must send `Content-Type: application/json`, or it gets 415.
- Its body may be at most 256 KB, or it gets 413.
- An unknown enum value is 400. A wrong type, a value that is too long or a missing field is 422.
- In a proposal, `evidence.fingerprints` and `evidence.feedback_ids` take up to 200 strings and `gate_reasons` up to 50. Each string may be up to 200 characters.
- When the caller is signed in through the app or a trusted issuer, a write whose `Origin` header names another host is 403. Calls made with a key are exempt.

A repeat `POST /proposals` with the same `app` and `dedupe_key` is always counted: `seen_count`, `run_id` and `updated` change. While the proposal is `new` or `accepted`, the call also refreshes the content fields it sent: title, kind, severity, summary, suggested_fix, evidence, issue_title, issue_body, public_safe and gate_reasons. It never changes `source` or `note`. Once the proposal is closed, nothing else changes.

## Public routes

Two routes take writes from your app's users. They take no API key:

| Route | Takes |
|---|---|
| `POST {api_prefix}/feedback` | `{text, category?, contact?, page?, entity_type?, entity_id?}`. Answers 201. |
| `POST {api_prefix}/_telltale/client` | Batches of up to 50 browser error reports. |

By default only signed-in callers may use them. [Who may send](configuration.md#who-may-send) has the rules and how to change them.

Even the callers telltale lets in are limited. A body over 32 KB is refused with 413, and a feedback note may be up to 4000 characters.

| Route | Limit |
|---|---|
| Feedback | 10 notes an hour and 20 a day per sender |
| Feedback | 60 notes an hour per address |
| Feedback | 200 notes a day per app (`TELLTALE_MAX_FEEDBACK_PER_DAY`), of which signed-out senders together get 40 |
| Browser events | 50 events per call |
| Browser events | 60 events a minute per sender |
| Browser events | 2000 calls a minute per app |

The feedback limits apply to the HTTP route and the MCP tool alike. Past any of them the answer is 429 and the note is not kept. Browser events are counted one by one, and a call whose events do not all fit is refused whole with 429. A sender over their own limit uses none of the app's share.

Signed-out senders share a fifth of the app's daily feedback budget and never use the rest, so signed-in users always keep their share. If every sender is signed out, as on an app with open intake, that fifth is all the app takes in a day: 40 notes at the default. Raise `TELLTALE_MAX_FEEDBACK_PER_DAY` on such an app.

Browser events are also limited in variety. In one day a process accepts 100 distinct codes and 200 distinct combinations of code, route, exception type and top frame. One sender may bring in at most 5 new codes and 10 new combinations a day, and signed-out senders together at most 20 and 40. A code or combination already seen that day is always accepted. Past these limits, an event is filed under the code `client_other` or the route `<client>`.

Browser events that get in are stored under the volume caps below, like every other event.

## Volume caps

Anyone can make your app record an error: a request to a path that does not exist is a 404, and telltale records it. So telltale caps how many rows it stores, whether or not your app limits requests itself. An event is stored only while all of these hold:

| Cap | Default |
|---|---|
| Events per problem (fingerprint) a minute | 60 (`TELLTALE_MAX_EVENTS_PER_FP_MIN`) |
| Events per caller a day | 500 (`TELLTALE_MAX_EVENTS_PER_CALLER_DAY`, Python only), for events made during a request |
| Events of each kind per app a day | 5000 (`TELLTALE_MAX_EVENTS_PER_DAY`), plus 1000 for signed-out callers |

The first event of each problem each day is stored anyway, so a new problem always shows up. Each kind has its own budget, so a busy day of 404s does not crowd out server errors. Signed-out callers share their own budget of a fifth of the setting, so signed-in users always keep theirs. Events made outside a request, such as by a background job, use the main budget. An event past a cap is not stored; it is counted in `suppressed` in `/health`. The request counts (rollups) stay exact.

The request counts have a cap too. One minute may add at most 500 rows (`TELLTALE_MAX_ROLLUP_KEYS_PER_MIN`). Past that, a request is counted in one row per status class, with the route `<overflow>`, so the totals stay right.

All the limits on this page live in memory and belong to one process. A day is the UTC day. If your app runs as several processes, each one has its own limits.

## Records

| Record | Holds |
|---|---|
| event | One server error, 4xx, dead end, browser error, slow request or failed upstream call |
| rollup | Request counts per minute, by route, status class, surface and client type |
| rollup_hour | The same counts per hour, kept after the per-minute ones are pruned |
| group | All events with one fingerprint: first and last seen, count, client types |
| feedback | One note, as scrubbed text, with the maintainers' internal `note` and their `reply` to the sender |
| proposal | A drafted fix with its evidence and a draft GitHub issue |

Events with the same kind, code, method, route, exception type and top stack frame share a fingerprint, and so form one group.

A group's status is one of `new`, `proposed`, `issued`, `resolved` or `ignored`. A resolved group that gets a new event goes back to `new` and is marked as a regression. A proposal's status is one of `new`, `accepted`, `issued`, `dismissed` or `duplicate`. A `PATCH` of a proposal to `issued` with an `external_ref` also marks the groups and feedback it cites as `issued`.

### What is stored

- telltale stores the route pattern, such as `/api/projects/{namespace}/{project}`, never the raw path or query values.
- Every string is scrubbed (see [Scrubbing](configuration.md#scrubbing)) and cut to its column width before it is stored.
- A request method outside GET, HEAD, POST, PUT, PATCH, DELETE and OPTIONS is stored as `OTHER`. MCP tool calls use the method `TOOL`.
- A client name or version sent in `X-Telltale-Client` or `X-Client-Name` is kept only when it is a plain token: letters, digits and `._+-`, up to 64 characters.
- For software telltale does not know, the client name and version are the first word of its User-Agent. They are kept only when they are plain tokens like the ones above, the name starts with a letter, and the scrubber finds nothing in them. The rest of the User-Agent is never stored.
- A feedback note is stored as its scrubbed text only. The text as typed is never written to the database.
- A feedback `entity_type` must be a short identifier. If it is not, the type and the id are both dropped. The `entity_id` is scrubbed.
- The browser sends `X-Telltale-Session`. A feedback note is linked to that session's latest error. Without a session it falls back to the sender's hash.

Old records are pruned daily; see [Retention](configuration.md#retention).

### Tables and upgrades

telltale keeps its own tables and never touches your app's tables or migrations. On Postgres the tables are in the schema `telltale` (`TELLTALE_SCHEMA`). On MySQL and SQLite they are named `telltale_event`, `telltale_rollup`, `telltale_rollup_hour`, `telltale_feedback`, `telltale_grp`, `telltale_proposal` and `telltale_meta`. The Python and Node packages use the same MySQL columns. The tables are created on first use.

The schema is at version 5. An older database upgrades itself the first time telltale starts: version 1 gets the `proposal` table, version 2 has the `text` column dropped from the feedback table, version 3 gets the feedback columns `sender_key`, `reply` and `updated`, and version 4 gets the `rollup_hour` table, which telltale then fills from the per-minute counts (see [Retention](configuration.md#retention)). Running the upgrade again changes nothing. SQLite must be 3.35 or newer to drop the column.

## Clients

The Python `telltale.client` library and `telltale-client.js` in `js/` wrap the API with the same method names; only the Python one has `events`. The `telltale` command is built on the Python one; see [Command line](cli.md).

```python
from telltale.client import Client

c = Client("https://myapp.example.org/api/_telltale", key)
for item in c.queue():
    print(item["type"], item["title"])
```

### The JavaScript API client

`telltale-client.js` is a `fetch` client for the API, with no UI and no dependencies. Use it to show telltale's data with your own components when the [console](console.md) does not fit your app. The console itself is built on it. `scripts/vendor.sh js <dest>` copies it in with the [client core](client.md).

```js
import { createClient, githubIssueUrl } from './vendor/telltale/telltale-client.js'

const tt = createClient({
  apiBase: '/api/_telltale',
  fetch: authedFetch,          // optional: your fetch that adds your token
  // key: 'a-read-key',        // or an API key, sent as a Bearer token
  // credentials: 'include',   // optional: send cookies cross-origin
})

const { access } = await tt.whoami()                     // 'admin' or 'read'
const { apps } = await tt.meta()
const open = await tt.queue({ app: 'myapp', limit: 50 }) // status defaults to 'open'
const groups = await tt.groups.list({ app: 'myapp', status: 'new' })
const p = await tt.proposals.get(open[0].id, 'myapp')
await tt.proposals.patch(p.id, { status: 'accepted' }, 'myapp')
```

`createClient` takes these options:

- `apiBase`: where the API lives, the folder that holds `/meta` and `/whoami`. A relative path is fine.
- `fetch`: your own authenticated fetch, `(url, init) => Promise<Response>`. The default is the global `fetch`.
- `key`: an API key, sent as a Bearer token, or a function that returns one. It is read on every call.
- `credentials`: the fetch `credentials` mode, such as `'include'` to send cookies cross-origin, or a function that returns it.

Every method resolves to the decoded JSON. On any failure it rejects with a `TelltaleError`, which has the HTTP status in `.status` (0 when no answer came).

| Method | What it calls |
|---|---|
| `whoami()` | `GET /whoami` |
| `meta()` | `GET /meta` |
| `health(app)` | `GET /health` |
| `summary({app, since})` | `GET /summary` |
| `usage({app, since, until, bucket, by, tz, background})` | `GET /usage` |
| `queue(filters)` | `GET /queue` |
| `groups.list(filters)`, `groups.get(fingerprint, app)`, `groups.patch(fingerprint, fields, app)` | `/groups` |
| `feedback.list(filters)`, `feedback.get(id, app)`, `feedback.patch(id, fields, app)` | `/feedback` |
| `proposals.list(filters)`, `proposals.get(id, app)`, `proposals.patch(id, fields, app)` | `/proposals` |
| `proposals.create(proposal, app)` | `POST /proposals` |

The filters are `app`, `since`, `status`, `kind`, `limit` and `offset`. `patch` and `create` need admin access. The types are in `telltale-client.d.ts`.

### Filing a GitHub issue from your own UI

`githubIssueUrl(repo, title, body, id)` builds a link to GitHub's new-issue form with the title, the body and the label `telltale` filled in. The body always ends with `<!-- telltale:id=<id> -->`. A long body is trimmed, with a note, to keep the link under about 8000 characters.

```js
window.open(githubIssueUrl(apps[0].repo, p.issue_title, p.issue_body, p.id), '_blank', 'noopener')
```

Filing stays manual: the person presses Submit on GitHub. Then you record the issue, which also marks the proposal's evidence as `issued`:

```js
await tt.proposals.patch(p.id, { status: 'issued', external_ref: issueUrl }, 'myapp')
```
