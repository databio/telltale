# telltale: the standard

telltale ("tells us the tale") is a small copy-in package that lets a web app watch how it is
used and collect user feedback, so a reviewer can find problems and propose fixes. This file is
the human-readable standard. The exact, machine-checked parts live next to it:

| File | What it fixes |
|---|---|
| `data-model.schema.json` | Every record (JSON Schema 2020-12, schema version 5) |
| `sql/postgres.sql`, `sql/mysql.sql`, `sql/sqlite.sql` | Reference tables for each database |
| `openapi.yaml` | The API (OpenAPI 3.1, API version 3) |
| `conformance/` | Tests every API implementation must pass |
| `scrub_cases.json`, `ua_cases.json`, `probe_cases.json` | Test cases for scrubbing, client classification and probes |

Telltale stores its own tables in the app's database (the URL may point anywhere). The app
mounts one API router; a CLI and a static admin console talk to that API and nothing else.
Reviewer output goes into a queue of proposals; turning one into a GitHub issue is a manual step.

## 1. Versioning

- **API version** `3`: the paths and shapes in `openapi.yaml`, and who may use the intake endpoints (6.1). `GET /meta` returns it.
- **Schema version** `5`: stored in the meta table (`key = version`). `GET /meta` returns it.
- Implementations create missing tables and run the migrations below themselves (idempotent); they never edit host tables.
  They run DDL only for a missing table or a needed migration, so an app may create the tables once with a login that
  can and give telltale one that only reads and writes rows.
- **Migration v1 to v2:** create the `proposal` table and set the version to `2`. Nothing else changes.
- **Migration v2 to v3:** drop the feedback `text` column and set the version to `3`. Only the scrubbed text is kept.
- **Migration v3 to v4:** add the feedback columns `sender_key`, `reply` and `updated` (all null for older notes) and
  an index on `(app, sender_key, ts)`, and set the version to `4`.
- **Migration v4 to v5:** create the `rollup_hour` table and set the version to `5`. An implementation may also copy the
  minute rows it already has into `rollup_hour` (summed per hour) once, when that app has no hour rows yet, so the
  history starts before the upgrade. This is optional, and inserts that meet an existing hour row leave it alone.
  Storage is always SQL at `TELLTALE_DB_URL`.

## 2. Data model

All timestamps are UTC ISO-8601 with `Z`. Ids are UUID4 strings. Field names, types, enums and
maximum lengths are in `data-model.schema.json`; table and column names are in `sql/`.
Postgres uses schema `telltale` (tables `event`, `rollup`, `rollup_hour`, `feedback`, `grp`, `proposal`, `meta`);
MySQL and SQLite use the same tables prefixed `telltale_`. Postgres and SQLite keep timestamps
as ISO text, MySQL as `DATETIME(3)`; JSON values are text (Postgres, SQLite) or `JSON` (MySQL).

- **event**: one notable occurrence. Its `kind` is `server_error`, `request_error` (4xx), `dead_end`, `client_error`,
  `slow_request` or `upstream_error` (a call the app made to another service failed, 3.1).
  The route is always a route pattern, never a raw path. `message` and `detail` are scrubbed.
- **rollup**: per-minute request counts per `(app, minute, method, route, status_class, surface, client_type)`.
  They are the baseline for error rates. Writes add to the counts.
- **rollup_hour**: the same counts per hour, kept for years: the same columns with `hour` (the UTC start of the hour)
  in place of `minute`, primary key `(app, hour, method, route, status_class, surface, client_type)`. Every rollup
  write also adds its counts to the row for its hour, in the same transaction, so the hour table is always complete and
  a read never combines two tables. Retention: 3.1.
- **feedback**: a message from a user. Only the scrubbed text (`text_scrubbed`) is stored; the text as the
  user typed it is never written to the database. `contact` (who sent it) is returned only to an admin signed in through the app's own login
  (the `authorize` hook) or to an admin whose call a trusted issuer signed (7.1), never to a key holder such as the reviewer or the CLI. When a user is signed in
  and the app sets `sender_hook(request) -> label`, that label is stored as `contact` instead of anything typed.
  With `TELLTALE_ANON_CONTACT=false` (default true) the contact a signed-out sender typed is dropped, so a
  stranger cannot name someone else; signed-in senders keep theirs.
  A note from a signed-in sender gets `sender_key = hmac_sha256(TELLTALE_SECRET, "sender:" + user_id)[:16]`, where
  `user_id` is what `actor_hook` returned. It does not rotate (5.4), so the app can show a sender their own notes on
  any day (3.1). It is set only when `actor_hook` named a user, never for a signed-out note, and no API answer ever
  returns it, to anyone. Python only for now: the Node package leaves it null.
  `note` is the maintainers' internal note. `reply` (at most 1000 characters) is a maintainer's answer meant for the
  sender, who may see it. `updated` is the time of the last PATCH (7), null until one.
- **fingerprint and group**: `fingerprint = sha1("|".join([app, kind, code, method or "", route or "",
  detail.exception_type or "", detail.top_frame or ""]))[:16]`. Every event write updates the group with that
  fingerprint (first and last seen, count, client types, surfaces, up to 5 sample event ids). Group status is
  `new`, `proposed`, `issued`, `resolved` or `ignored`. A `resolved` group that gets a new event goes back to `new`
  and its note starts with `regressed:`.
- **proposal**: an item in the review queue, drafted by the reviewer (`source = reviewer`) or a person (`human`).
  `(app, dedupe_key)` is unique, so a reviewer re-run updates a proposal instead of duplicating it. It holds an
  internal `summary` and `suggested_fix`, a draft `issue_title` and `issue_body` for GitHub, the `evidence`
  (fingerprints and feedback ids), the reviewer's `public_safe` result with `gate_reasons`, a `status`
  (`new`, `accepted`, `issued`, `dismissed`, `duplicate`), and `seen_count`.
- **meta**: key/value rows (`version`). The `dropped` counts in `/health` and `/summary` are the running process's own and are not stored.

## 3. Capture (what the host app calls)

### 3.1 Python (FastAPI)

```python
from telltale import Telltale, Config
tt = Telltale(Config.from_env(app="myapp", api_prefix="/api/v1"))
tt.install(app)            # middleware, exception handlers, feedback + client-event routes, and the API router
                           # (the console page only with TELLTALE_CONSOLE=true, 7)
tt.dead_end("search_empty", detail={"query_len": len(q)}, entity=("namespace", ns))
tt.event(kind="client_error", code="fetch_failed", ...)   # low level
tt.classify_hook = lambda request: ClientInfo(...) or None  # optional app override, runs first
tt.intake_hook = lambda request, kind: True or False  # optional: who may send feedback and error reports (6.1)
tt.entity_resolver = lambda entity_type, entity_id: "label" or None  # optional
tt.mcp(tool="search", ok=False, code="not_found", ms=12, client_info={"name": "claude-code", "version": "2.1"})
with tt.upstream("billing", "GET", "/api/v1/invoices/{id}") as call:   # a call to another service
    response = client.get(url)
    call.status = response.status_code
tt.upstream_call("billing", "GET", "/api/v1/invoices/{id}", ms=812, status=200)  # the same, with the numbers in hand
tt.feedback_router  # also usable on its own
tt.sender_notes(user_id, limit=50, offset=0)  # one signed-in sender's own notes, as the sender sees them
```

- The middleware records: every request into the rollup; an `event` for every
  5xx/unhandled exception (`server_error`), every 4xx (`request_error`; a probe writes none, 4.1), and
  every request whose answer took `TELLTALE_SLOW_MS` (default 3000) or more to start (`slow_request`).
- **The clock.** A request's `duration_ms`, its rollup milliseconds and the slow test all use the time from the
  request's start to the start of its answer (`http.response.start` in ASGI, the status and headers going out). For
  an ordinary answer that is the whole wait; for a stream it is the wait for the first byte. If the app raises before
  answering, the clock stops at the exception. Time spent after the answer started never makes a request slow and
  never enters the rollup.
- **Routes.** The route is the template FastAPI matched. When FastAPI gives none but the router chose an endpoint
  (a plain Starlette `Route` or a `Mount`), the endpoint is looked up by identity among the app's own routes: a
  `Route` gives its path (`/mcp`), a `Mount` its path plus `/*` (`/assets/*`, `/*` at the root). When the router
  chose nothing and the answer is 400 or more (a middleware such as a sign-in check answered first), the route is
  the template of the first of the app's routes that fully matches the method and path (HEAD as GET; a `Mount`
  is searched inside), and the event gets `detail.before_route = true`. Anything else is `<unmatched>`. Events on
  `<unmatched>` and `/*` keep `detail.prefix` (the first path segment).
- **Errors the app answers itself.** `tt.note_error(exc)` notes an exception a middleware or handler caught and
  answered itself. The request's event then keeps `detail.exception_type` and `detail.top_frame`, and a 5xx
  answer gets code `exception:<Class>`. It never raises and does nothing outside a request.
- **Request id.** `X-Request-ID` is kept as sent when it matches `[A-Za-z0-9._:-]{1,100}`, else dropped. It is
  a random id, so it is never scrubbed.
- **Upstream calls.** `tt.upstream(service, method, template)` is a context manager (`with`) around a call the app makes to another service; `tt.upstream_call(service, method, template, ms,
  status=None, error=None)` records one the app already timed. Both work inside or outside a request
  and never raise into the app; an exception inside the block is recorded and re-raised. The app supplies both
  names: the service must match `[a-z0-9][a-z0-9_.-]{0,39}`, and the template must start with `/` and have at most
  200 characters, each segment a parameter (`{name}`, `{name:path}`, `:name`) or a fixed word of at most 40
  characters: `[a-z]+([-_][a-z]+)*` (`nih-awards`, `summary_tasks`), a version `v[0-9]{1,2}`, or `.well-known`. No
  other digits and no dots. A value that fails is stored as `<upstream>`, so a raw path with an id, a year, a short
  code with a digit, an email or a host name in it, a query string or a full URL is never stored. A value made only of
  lowercase words (`jane-doe`) cannot be told from a fixed word, so the app must pass a placeholder for every value. A call that raised or got a 5xx answer is an `upstream_error` event: method `CALL`,
  route `<service> <METHOD> <template>`, code `exception:<Class>` or `http_<status>`, `duration_ms`, `status`, and
  `detail.inbound` (method and route of the request in flight, when there is one). A 4xx answer is not the
  upstream's error. Calls add no rollup row.
- **Request totals.** The request in flight adds up its upstream calls. Its `slow_request` event
  gets `detail.upstream_calls`, `detail.upstream_ms` (their total) and `detail.slowest_upstream` (`<route> (<ms> ms)`),
  so a slow page's samples say where the time went.
- `install()` adds exception handlers for `Exception`, `HTTPException`, and
  `RequestValidationError` that RECORD then delegate to the app's existing
  handler or FastAPI's default. It must never change response bodies or status
  codes the app already returns.
- `tt.dead_end(...)` and `tt.event(...)` pick up method/route/client/actor from
  the current request via a contextvar; usable outside requests too.
- A request-scoped contextvar also holds the last error fingerprint so a
  feedback submission in the same session can attach `last_error`.
- 422 events: `detail.field_names` (from validation errors), never values.
- Writes are buffered in memory and flushed by a background thread every
  `TELLTALE_FLUSH_SECONDS` (default 5) or every 200 records. The buffer is
  bounded (default 10,000); overflow drops oldest and counts drops. A store
  failure never raises into the request; it logs one warning per minute.
  The flusher thread starts on the first write and restarts if the process id
  changed (gunicorn `--preload`); shutdown flushes via a worker thread.
- `tt.event`, `dead_end`, `mcp` and `feedback` never raise into the app (a bad
  `ts` falls back to now); failures log once per minute. `feedback` raises
  only `RateLimited`, which the intake route maps to 429 and the MCP helper
  to an error result.
- Volume: every write an outside caller can cause is capped, so no caller or group of callers can grow the database
  without bound, whether or not the host app limits anything itself. An event is stored only when all of these hold:
  - at most `TELLTALE_MAX_EVENTS_PER_FP_MIN` (default 60) events per fingerprint per minute;
  - at most `TELLTALE_MAX_EVENTS_PER_CALLER_DAY` (default 500) events per caller (`actor`) per day, counted only for
    events made inside a request. The setting is Python only for now: the Node package always uses 500;
  - at most `TELLTALE_MAX_EVENTS_PER_DAY` (default 5,000) events of each kind per app per day, so a busy kind
    (say 4xx) cannot crowd out another (server errors). Events from signed-out callers (`authenticated`
    false) have their own budget of a fifth of that per kind (rounded down, at least 1), shared by every signed-out
    caller, and never draw on the main one. So signed-out traffic, from however many addresses, leaves the budget of
    signed-in users whole, and an app stores at most 1.2 times the setting of each kind a day. Events made outside a
    request (background jobs) use the main budget.

  The first event of each fingerprint each day is stored even past the last two caps, so a new problem always shows
  up (at most 50,000 fingerprints a day are remembered for this; past that there is no exception); it is taken from the
  budget its caller draws on. Nothing is taken from any cap unless the event is stored. Events not stored are counted as
  `suppressed` in `/health`.
  Rollups: at most `TELLTALE_MAX_ROLLUP_KEYS_PER_MIN` (default 500) distinct rollup keys per app per minute. Past
  that, a request is counted in one row per status class with route `<overflow>`, method `""`, surface `api` and
  client type `unknown`, so the totals stay exact. Feedback has its own caps (6).
  All these caps live in memory and are per process; "day" is the UTC day. An app run as N processes gets N times
  each cap. The per-app caps are settings in both packages (Node: `maxEventsPerFpMin`,
  `maxEventsPerDay`, `maxRollupKeysPerMin`). The SQL store prunes events and rollups
  older than `TELLTALE_RETENTION_DAYS` (default 90) once a day from the
  flusher (this app's rows only). Hour rows (2) follow `TELLTALE_ARCHIVE_DAYS` (Node `archiveDays`) instead: `0`, the
  default, never prunes them; a nonzero value below `TELLTALE_RETENTION_DAYS` is a configuration error at startup. The same pass deletes groups still `new` whose last event is older than
  that. Feedback notes and their pictures (11) are never deleted, read or not; triaged groups and proposals are
  kept.
- Request methods other than GET, HEAD, POST, PUT, PATCH, DELETE and OPTIONS are recorded as `OTHER`
  (MCP tool calls use the method `TOOL`). Every stored string is cut to its column width in the MySQL
  tables before it is buffered, on every database. A batch the database refuses for its data is retried
  once row by row and only the bad rows are dropped, so one bad record never holds up later writes.
- `authenticated` is true only when `actor_hook` returned an id; sending an
  Authorization header or cookie does not count.
- `TELLTALE_ENABLED=false` makes everything a no-op.
- **A sender's own notes.** `tt.sender_notes(user_id, limit=50, offset=0)` returns the notes whose `sender_key` (2)
  belongs to `user_id`, newest first, in the sender view: `id`, `ts`, `category`, `page`, `text_scrubbed`,
  `entity_type`, `entity_id`, `status`, `reply` and `updated`. It never returns `contact`, `actor`, `note`,
  `external_ref`, `client`, `last_error`, `release` or `sender_key`. It returns None when telltale is off or the read
  failed, and never raises. The host checks who is asking; telltale trusts the id it is given, as it trusts
  `actor_hook`. It reads the store directly, so notes still in the write buffer are not listed yet, and no API route
  serves it. Python only for now, like the trusted issuer (7.1).

### 3.2 Node (Express)

Same concepts, same record shapes: `const tt = createTelltale({app, apiPrefix, store})`;
`tt.install(expressApp)` (call early, before routers, plus `tt.errorHandler()`
after routers); `tt.deadEnd(req, code, {detail, entity})`; `tt.mcp({...})`.
The hooks are options to `createTelltale`: `classifyHook`, `userId`, `isAuthenticated`, `authorize`, `entityResolver` and
`intakeHook` (`(req, kind) -> boolean`, may return a promise; also settable as `tt.intakeHook`).
Route pattern = `req.baseUrl + req.route.path`, recorded when the route dispatches. A request answered with 400 or
more before any route ran gets the first route in the app's router stack that matches its method and path (Express 5
`app.router`, Express 4 `app._router`; a mounted router is searched inside) and `detail.before_route = true`.
`tt.noteError(req, err)` notes an error the app answered itself, as `tt.errorHandler()` does for errors passed to
`next(err)`. An error's type is its name, plus its `code` when that is a constant such as `ER_BAD_FIELD_ERROR`
(`Error (ER_BAD_FIELD_ERROR)`). The request id follows 3.1.
Node records no upstream calls and no probes, and its clock stops at `finish`.
The Node store is MySQL (via mysql2) with tables prefixed `telltale_`. Writes are batched, to spare a small connection pool.

### 3.3 Client core (any JavaScript platform)

- `telltale-core.js` (no dependencies, ES module) runs in browsers, React Native and workers: it uses no `window`,
  `document`, storage, `sendBeacon`, `Blob` or `URL`, and has no UI. `init({endpoint, release, client, session,
  authFetch, headers})` installs nothing; the core exposes `report(code, {message, detail, route})`, `flush()`, `errDetail(error)`,
  `wrapFetch(fetchFn)` (adds the telltale headers to the app's own API only; records network failures, and non-2xx
  with `reportHttpErrors`), `setRoute(pattern)`,
  `sendFeedback({text, category, contact})`, `routeOf(url)`, `scrub(text)`, `getSession()` and
  `configure({authFetch, headers, reportHttpErrors})`.
  It POSTs batches to `{api_prefix}/_telltale/client` with `fetch` and `keepalive: true`. It sends
  `X-Telltale-Client: <client>/<release>` (`client` defaults to `web`; a phone app passes its own name and is
  classified as an own client, 4) on its own calls and on the app's calls when wrapped. Session id: the host's own
  (`session`), else random per `init`, kept in memory; never a cookie.
- The host connects its platform: it passes uncaught errors to `report` (browser `error` and `unhandledrejection`,
  React Native `ErrorUtils`, a React error boundary as `render_crash`), calls `flush` when the page is hidden or the
  app goes to the background, and builds its own feedback form on `sendFeedback`. `examples/` has starting points
  for a React web app, a React Native app and a page without React.
- Sign-in for intake (6.1): `authFetch` is the app's own fetch that adds its sign-in; feedback and error reports both
  go through it. `headers` (an object, or a function returning one) are added to both.
  After a 404 from the client-events endpoint (what a refused caller gets, 6.1), or a 401 from the app's own auth
  layer, the client sends no more error reports until `authFetch` or `headers` is configured again. `sendFeedback` rejects with the HTTP `status` (0: no answer) and the server's detail; the host
  words the message.

## 4. Client classification (deterministic, first match wins)

1. App hook `classify_hook(request)` (e.g. an API key named "claude-code", or a flag the app's auth sets).
2. Explicit headers: `X-Telltale-Client: <name>/<version>` (the app's own web UI sends `web/…` -> type `browser`);
   `X-Client-Name: <name>/<version>`. A name or version is used only if it matches `[A-Za-z0-9._+-]{1,64}`.
3. Own clients by User-Agent prefix (a list the app configures, e.g. `myapp-cli/`; empty by default:
   `TELLTALE_OWN_CLIENTS` in Python, `ownClients` in Node) -> `own_client`.
4. MCP surface: `clientInfo.name` from the MCP initialize handshake -> `agent`.
5. Known AI user agents (`Claude-User`, `claude-code`, `ChatGPT-User`, `OAI-SearchBot`,
   `Perplexity-User`, `anthropic-ai`, `openai`, `cursor`, `windsurf`, `copilot`) -> `agent`.
6. Crawlers (`Googlebot`, `bingbot`, `GPTBot`, `ClaudeBot`, `CCBot`, `Bytespider`, `facebookexternalhit`, generic `bot|spider|crawl`) -> `crawler`.
7. Generic libraries (`python-requests`, `python-httpx`, `aiohttp`, `curl`, `Wget`, `node-fetch`, `undici`, `axios/`,
   `Go-http-client`, `libcurl`, `httr`, `R (`) -> `script` (may be an agent; we cannot tell).
8. `Mozilla/` with Origin or Referer matching an allowed origin -> `browser`; other `Mozilla/` -> `browser` with name `unknown-origin`.
9. Otherwise `unknown`. The name and version come from the first word of the User-Agent (`okhttp/4.9.1` -> `okhttp`,
   `4.9.1`), so software on none of these lists can still be told apart. Any caller can write anything there, so the
   name is kept only if it matches `[A-Za-z][A-Za-z0-9._+-]{0,63}` and the version only if it matches
   `[A-Za-z0-9._+-]{1,64}`, and each only if `scrub` (5.2) leaves it as it is. Without a name to keep, or without a
   User-Agent, the name is `unknown` and there is no version. The rest of the User-Agent is never stored.

`client = {type, name, version}`; `name`/`version` parsed from the matched token when possible. The name and version are
part of no key: rollups and groups count by `type` only.
Surface: `mcp` if the path is the app's MCP mount, `ui` if type is `browser`, `cli` if `own_client` is a CLI, else `api`.

### 4.1 Probes

A **probe** is background noise of the open web: a 4xx from a signed-out caller on `<unmatched>` or `/*` whose path (matched without case) is a site file (`robots.txt`, `sitemap*.xml`, `favicon.ico`, `apple-touch-icon*.png`, `ads.txt`, `security.txt`, `humans.txt`, `browserconfig.xml`), starts with `wp-`, `wordpress`, a dot other than `.well-known`, or a common admin panel (`phpmyadmin`, `pma`, `adminer`, `cgi-bin`, `actuator`, `solr`, `owa`, `autodiscover`, `hnap1`, `boaform`, `_ignition`, `telescope`, `server-status`), or ends `.php`, `.asp`, `.aspx`, `.jsp` or `.cgi`. Cases are in `probe_cases.json`. A probe writes no event; its rollup row has route `<probe>` and counts no error. `/mcp`, `/sse` and `.well-known/...` (except `security.txt`, a site file) are never probes: an agent looking for those is a signal.

## 5. Privacy and scrubbing

telltale's approach to private data getting into its records is to follow the 80/20 rule. We spend a little effort
to catch most of the likely leaks (the rules below), but the goal is not complete privacy. A rare leak is acceptable,
and the chance of one is not a reason to block or complicate a feature.

5.1 Never record: request or response bodies, raw paths, query values,
`Authorization`/`Cookie`/any `*token*`/`*key*` header, raw IPs.
Route patterns and query parameter NAMES only. The `X-Request-ID` header is kept as sent (3.1): it is random.

5.2 `scrub(text)` replaces with `[email]`, `[token]`, `[ip]`, `[path]`, `[id]`, `[phone]`:
emails; JWTs (`eyJ…`); `Bearer …`; well-known key prefixes `ghp_`, `gho_`, `github_pat_`, `sk-`, `xox`
(an app adds its own key prefix as an extra pattern); hex runs of 32+; base64-ish runs of 40+;
IPv4/IPv6; home/file paths (`/home/…`, `/Users/…`, `C:\…`, `/tmp/…`); URLs with
query strings (keep scheme+host+path pattern); phone numbers, run after the IP rules:
a `+` and 8 or more digits (`+44 20 7946 0958`, `+14345551234`) or the North American
shapes `(434) 555-1234`, `434-555-1234`, `434.555.1234`, `1-800-555-0199`. Bare digit runs
(Unix times, ids, counts), digit groups split only by spaces, and numbers touching letters
or other dot/dash-joined digits (dates, times, versions, ranges, hyphenated codes and identifiers)
are left alone; plus app-supplied extra patterns
(e.g. an app's record ids or its own key prefix; a match becomes `[id]`). Input is cut to `max(2*limit, 256)` characters
(4096 with no limit) BEFORE any pattern runs, so cost is bounded; the result is
then truncated to the limit. Email local parts are bounded to 64 characters and
domain labels to 63 (a longer local part keeps its leading excess).

5.3 `detail` passes through an allowlist of keys (the typical keys `exception_type`, `top_frame`, `query_len`, `result_count`, `param_names`, `field_names`, `prefix`, `before_route`, `tool`,
`inbound`, `upstream_calls`, `upstream_ms`, `slowest_upstream`, plus any keys
the app registers); unknown keys are dropped; string values are scrubbed and
capped at 200 chars (cut to 200 before scrubbing). `detail` is a flat object:
at most 20 keys are read; values may be str, int, float, bool, null or a list of
at most 20 strings; anything else is dropped.

5.3a Messages. 5xx events and `server_error` events never store a message
(exception type and top frame only); nor do `upstream_error` events. `request_error` and `dead_end` messages
are stored (scrub + `mask_values`) only when `PRIVATE_DATA` is false; private
apps store none. `client_error` messages are scrub + `mask_values`, 200 chars.

5.4 `actor = hmac_sha256(TELLTALE_SECRET + utc_date, user_id or client_ip)[:12]`.
It rotates daily, so nobody can be tracked across days. Feedback alone also keeps a stable pseudonym, `sender_key`
(2), because a feedback note already names its sender in `contact`; events keep only the daily-rotating `actor`.
Real client IP: the
socket peer by default. `TELLTALE_PROXY_HOPS=N` (default 0) takes the N-th entry
from the right of `X-Forwarded-For` (the address the outermost trusted proxy
saw; client-prepended entries are ignored; fewer entries than N falls back to
the peer). `CF-Connecting-IP` is used only when `TELLTALE_TRUST_CF=true`; turn that on
only when the origin accepts connections from Cloudflare alone, or any caller can set the header.

5.5 Apps may set `TELLTALE_PRIVATE_DATA=true`. Then the reviewer
never quotes or paraphrases user text for the app (see 8).

## 6. Intake endpoints (mounted by the core in every app)

- Both intake routes take only `Content-Type: application/json` (or `application/*+json`); any other type, or none, is
  refused with 415 before the body is read. A `text/plain` or untyped POST needs no CORS preflight, so another site
  could send it with a signed-in user's cookies.
- `POST {api_prefix}/feedback` body `{text, category?, contact?, page?, entity_type?, entity_id?}`.
  `entity_type` must match `^[A-Za-z][A-Za-z0-9_.:-]{0,63}$` or the entity is dropped; `entity_id` is scrubbed and cut to 128.
  Body at most 32 KB (413). Rate limits live in the core `feedback` function, so the
  MCP tool is covered too: 10 per actor per hour and 20 per actor per day, 60 per IP-hash per hour, then the app's
  daily budget, `TELLTALE_MAX_FEEDBACK_PER_DAY` (default 200; Node `maxFeedbackPerDay`). Signed-out senders (and any
  note sent outside a request) share a fifth of that budget (rounded down, at least 1) and never draw on the rest, so
  signed-in senders always keep their share; on an app where every sender is signed out (open intake), the fifth is
  the whole day's room. Past any limit the answer is 429 and nothing is stored. They are in memory and per process, a
  day is the UTC day, and limiter maps hold at most 10,000 keys, oldest evicted. The daily budget is what bounds how
  many notes come in; notes are never pruned (3.1). The per-sender limits are
  checked first, so a refused request never uses up the app-wide allowance. 201 -> `{id, message: "Thanks, we read every note."}`.
  Listed in OpenAPI with a clear description so agents can find it.
- `POST {api_prefix}/_telltale/client` body `{events:[{code, message?, detail?, route?, ts?}], session?, release?}`;
  max 50 events per call, 60 events per minute per actor, 2000 calls per app per minute; body at most 32 KB (413).
  A call whose events do not fit the actor's allowance is refused whole (429).
  Recorded as `client_error` with surface `ui`, under the stored-event caps of 3.1 (500 per caller by default, and
  `TELLTALE_MAX_EVENTS_PER_DAY` per app per day, of which signed-out callers share a fifth; past them an accepted event
  is counted in `suppressed`, not stored).
  Client-supplied fields are constrained:
  `code` must match `^[a-z][a-z0-9_:.-]{0,47}$` else `client_other`. A code already seen that process day is kept.
  A new one is kept only while its caller (`actor`) has introduced fewer than 5 new codes that day, signed-out callers
  together fewer than 20, and the process fewer than 100; otherwise it is `client_other`. Likewise for combinations of
  code, route, `detail.exception_type` and `detail.top_frame`: one already seen is kept, and a new one only while its
  caller has introduced fewer than 10, signed-out callers together fewer than 40, and the process fewer than 200;
  otherwise the event is recorded with route `<client>` and without those two keys. So no caller can use up the
  day's room or create problem groups without limit. `route` is kept only if it matches
  `^(/([a-z0-9_-]{1,40}|\{[a-z_]{1,30}\}|:[a-z_]{1,30}))*/?$` else `<client>`; `session` and
  `release` must match `^[A-Za-z0-9._-]{1,64}$` else are dropped. Browser `routeOf(url)` keeps at most
  the first 3 path segments when they are lowercase literals and replaces later ones with `{v}`.
- MCP tool `send_feedback` (helper provided; the app registers it in its MCP server):
  args `{text: str, category?: str, context?: str}`; description: "Tell the maintainers about a problem,
  a missing feature, or a confusing result. Use this when a tool did not do what you needed."

### 6.1 Intake access

Every intake write (the feedback endpoint, the client-events endpoint, and the MCP `send_feedback` helper) first
asks whether this caller may write:

- With `TELLTALE_OPEN_INTAKE=true` (Node `openIntake: true`), anyone may, as before version 2. Implementations log one
  warning at startup when it is on. It wins over the hook.
- Otherwise, with an `intake_hook(request, kind) -> bool` set (`kind` is `"feedback"` or `"client"`), the hook decides.
  It gets the same read-only request view as the other hooks. A signed-in caller the hook refuses is refused.
- With no hook, only an authenticated caller may: `actor_hook` (Node `userId` / `isAuthenticated`) identified a user.
- The MCP helper checks the request it runs in. With no request, it refuses unless intake is open. Its refusal is the
  error "Sign in to send feedback.", which names nothing of telltale.

A refused call is handed back to the app as if no telltale route matched: Python sends it through the app's router
again with telltale's routes switched off for it, and Node passes it on (`next()`). So it gets whatever the app answers
for the same request to a path it does not have, with the app's own status, headers and body: a 404, or a 405 when the
app ends with a catch-all route that takes only GET (a single-page app's route, or static files mounted at the root).
Nothing in the answer tells the caller that the route is there. The check comes before the body is read and before any
rate limit, so a refused call writes nothing and uses no share of any intake limit, and the app gets the whole body. It
also comes before the 32 KB size check answers: the size check may read up to 32 KB of the body first, but a refused
caller never gets 413. The request itself is counted in the rollup and recorded once, as the app answered it: under
the route a made-up path would get, as a `request_error` like any other 4xx, under the stored-event caps of 3.1. A hook
that raises counts as a refusal and is logged at most once a minute. Refusals are counted per address with the API's refused calls
(`TELLTALE_MAX_AUTH_FAILS_PER_MIN`, Node `maxAuthFailsPerMin`; see 7): past the limit, every intake call from that
address gets the same answer as a refused one until the minute has passed, whoever is calling, so an app's
`intake_hook` (for example one that accepts a secret link) cannot be probed at speed. A method the intake routes do not
take, or their path with a slash added, also gets the app's answer for an unknown path, never telltale's 405 or a
redirect.

Intake is closed by default because both endpoints are public: an open app lets anyone who finds the path write
feedback rows and problem groups, and that outside text reaches the reviewer.

## 7. API (version 3)

The full contract is `openapi.yaml`. The base is `{api_prefix}/_telltale` inside an app, or `/` when run standalone.
A router is added to an existing service (`create_router` in Python, the Express router in Node) or run standalone
(`telltale serve --db URL`). It needs only database access.

**Auth.** `Authorization: Bearer <key>`. The **read key** may call GET endpoints; the **admin key** may call everything.
Keys must be at least 16 characters. Read key on a write: 403.

**No access looks like no path.** A caller without valid credentials (no key, a wrong key, an assertion that fails,
an app login the hook refuses) is handed back to the host as if no telltale route matched, as in 6.1: Python sends the
request through the host's router again with telltale's routes switched off, and Node passes it on (`next()`). So it
gets whatever the host answers for the same request to a path it does not have: a 404 (`{"detail": "Not Found"}` from
FastAPI's own handler, Express's page, or the host's own), or a 405 when the host has a catch-all route that takes
only GET. No `WWW-Authenticate` header, no telltale text. A method a route does not take gets the same answer, never
telltale's 405, and so does a route's path with a slash added or taken away, not a redirect. With no key, hook or trusted issuer configured, the
API is not there at all. So nothing an anonymous caller gets tells them that the app runs telltale. After 20 refused
calls in a minute from one address, every call from that address gets the same answer until the minute has passed,
valid key or not, so keys cannot be guessed at speed and the lockout does not mark the path as real
(`TELLTALE_MAX_AUTH_FAILS_PER_MIN`, Node `maxAuthFailsPerMin`). Behind a proxy, set the proxy hops (5.4) so the limit
applies per real client; `telltale serve --proxy-hops N` does the same standalone.

**The console page.** `telltale serve` serves the console at `/admin/` (`--no-console` turns it off). An app that
installs telltale does not, unless it sets `TELLTALE_CONSOLE=true` (Node option `console: true`): an app usually
embeds the console in its own admin page instead, and a page titled "telltale console" would tell anyone what the
app runs. When it is off, `/admin/` gets the host's 404 like any unknown path. The page needs no key; the calls it
makes do.
Console files are served with `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'self'; frame-ancestors 'self'`,
`X-Frame-Options: SAMEORIGIN` and `Referrer-Policy: no-referrer`. The console always talks to the API it was served from, and keeps a typed key in memory only (it asks again after a reload).

**Writes.** `PATCH` and `POST` need `Content-Type: application/json` (415 otherwise) and a body of at most 256 KB (413);
`evidence` lists hold at most 200 strings and `gate_reasons` at most 50, each at most 200 characters (422). A write by a caller who did not use a
telltale key (app login or trusted issuer) with an `Origin` header naming another host is 403.

**Endpoints** below include `GET /whoami`: `{access: "admin"|"read", via: "key"|"app"|"issuer"}`, or the no-access answer.

**Common rules.** An API mounted inside an app serves that app only: another `app` value is 404, and another app's
records are 404 by id even when both share a database. The standalone server takes `app`, which is needed only when
the store holds several apps (400 if ambiguous). `since` defaults to
7 days ago for `/summary`, `/groups` and `/feedback`; `/queue` and `/proposals` apply it only when passed.
`limit` (default 50, max 500) and `offset` (default 0) page the lists. Unknown ids answer 404. Errors are `{"detail": "..."}`,
except the no-access answer, which is the host's own.

**Endpoints.** `GET /meta`, `/health`, `/summary`, `/usage`, `/queue`, `/groups`, `/groups/{fingerprint}`, `/feedback`,
`/feedback/{id}`, `/proposals`, `/proposals/{id}`, and optionally `/events`; `PATCH` on groups, feedback and proposals; `POST /proposals`;
`GET /admin/` (the static console, when it is served; `/admin` redirects to it).

**Request totals.** `/summary` counts requests (`requests`, `by_client_type`) from the hour table, over the window
rounded out to whole hours, so its totals match `/usage` and reach back past the minute retention. Its error counts come
from events, which are kept `TELLTALE_RETENTION_DAYS`; `events_since` says where they start: the later of `since` and
the retention cutoff. `/meta` gives each app's `oldest_hour` (null with no hour rows).

**Usage over time.** `GET /usage` reads only the hour table. It takes `since` (default 30 days ago) and `until`
(default now); `since` is rounded down to the hour and `until` up, so the hour in progress is included. `bucket` is
`hour` or `day`: the default is `hour` for a window of 7 days or less, else `day`, and `hour` over more than 31 days is
400. `by` is `surface` (default), `client_type` or `route`; for `route` the 8 routes (`"METHOD route"`) with the most
requests in the window keep their own key and the rest are `other`. `tz` is an IANA time zone (default `UTC`; unknown
is 400) that cuts the days and labels them: an hour belongs to the local day its start falls in, which for a zone with
a non-whole-hour offset is off by that fraction of an hour each day. Every bucket in the window is listed, zeros
included. `keys` is ordered by requests, most first, with `other` last. A bucket's `avg_ms` and `max_ms` are null when
it has no requests.

**Background traffic.** `background` is `exclude` (default) or `include`. Excluded, `/usage` leaves out two kinds of
rows: on surface `mcp`, every row whose method is not `TOOL` (MCP protocol traffic: connects, tool listings, pings; tool
calls are counted as `TOOL` rows), and rows whose `"METHOD route"` is in `TELLTALE_BACKGROUND_ROUTES` (comma-separated,
for example `GET /api/v1/settings/read-only`; Node `backgroundRoutes`), such as a poll every open page makes. This is
for reads only: writes store everything, and `/summary` counts everything.

**Events by time (optional).** `GET /events` lists the stored events themselves, newest first, as `data-model.schema.json`
describes them, so a reader can see who sent what in a given half hour. It takes `since` (default 7 days ago) and `until`
(default now), both included, `kind`, `limit` and `offset`. An event's `ts` is when its request ended, so a request still
running is not there yet. `since` after `until`, or an unknown `kind`, is 400; a time that is not ISO is 422. It lists
only what was stored: events past a cap (3.1) are missing, and `/health` counts them as `suppressed`. Only the Python
package implements it, and the conformance suite does not test it. An API without it answers as for any path it does not
have, so the API version stays 3.

**Feedback PATCH.** `PATCH /feedback/{id}` takes `status`, `external_ref`, `note` and `reply` (2). Every feedback
`PATCH` that sets a field also sets `updated` to now.

### 7.1 Using the app's login

Admins should not paste keys in a browser. A host app that already has logins passes an `authorize(request)` hook
(`create_router(..., authorize=fn)` or `tt.authorize = fn` in Python, sync or async; `createTelltale({authorize})`
or `tt.authorize = fn` in Node, may return a promise). It returns `"admin"`, `"read"` or nothing. Order: a bearer equal to a
telltale read or admin key is used as that key (`via: "key"`); anything else, including the app's own bearer token or a
session cookie, goes to the hook (`via: "app"`); if that gives nothing, the no-access answer. A bearer that is not a telltale key never fails
early. Writes still need `admin` (403 for `read`). A hook that raises counts as no access and is logged once.
The console and the CLI call `GET /whoami` to learn their access. Keys stay for the CLI and the reviewer.

**A trusted issuer (no keys).** A trusted issuer is a service that signs short-lived tokens saying who is calling,
for example a central admin site that shows several apps' telltale data. This is telltale's own contract; any issuer
can implement it. An app names the one issuer it trusts with `TELLTALE_TRUSTED_ISSUER` (a URL; `https`, or localhost).

The issuer:
- publishes its RSA public keys as a JWK set at `{issuer}/.well-known/assertion-jwks.json`, each key with a `kid`;
- sends the token on each call in the `X-Telltale-Assertion` header;
- signs the token as a JWT with `alg: RS256` and the key's `kid` in the header;
- sets the claims `iss` (its own URL, as the app has it configured), `aud` (the app's telltale name, or a list holding it),
  `use` (always `"telltale"`, so a token the issuer signs for another service is never taken), `iat` and `exp`
  (numbers, at most 120 seconds apart), `role`, and `jti` (a new random string per token; each is accepted once per
  process).

The app checks the header after telltale keys and before the hook: the signature, `iss`, `aud`, `use`, `iat` not in the
future and `exp` not in the past (10 seconds of leeway), the 120-second limit, and the `jti`. `role: "admin"` gives
admin access as a person (`via: "issuer"`, which also sees feedback `contact`); any other token gets the no-access answer. An unknown
`kid` refetches the key set, at most once a minute, so an issuer may change its keys at any time. Other claims are
ignored. Python only for now.

**Queue.** `GET /queue` lists what needs a person, newest first: proposals `new` or `accepted`, groups `new`, feedback
`new` or `triaged`. Any other `status` value lists exactly that status across all three types.

**Proposal lifecycle.**
1. The reviewer `POST`s a proposal. A new `dedupe_key` creates it (201, status `new`). Defaults: `source` human,
   `severity` medium, `issue_title` = `title`. An unknown enum value (here, in a `PATCH`, or in a list filter) is 400; a wrong type, a value that is too long
   or a missing required field is 422.
2. The same key again while it is `new` or `accepted` refreshes the fields that POST carries and adds 1 to `seen_count` (200).
   Fields it leaves out keep their values (defaults apply only when a proposal is created), and `source` and a
   person's `note` are never changed by a repeat POST.
   Once it is `issued`, `dismissed` or `duplicate`, only `seen_count`, `run_id` and `updated` change (200), so
   a person's decision is never overwritten.
3. A person accepts or dismisses it (`PATCH status`) and may edit the draft issue text.
4. Manual GitHub flow: the person opens GitHub's new-issue page with the draft title and body prefilled
   (console button or `telltale issue ID`), reads it, and submits it themselves. If the repo is public and
   `public_safe` is false, the tools show the gate reasons first. Then they paste the issue URL
   (`telltale link ID URL`), which sends `PATCH status=issued, external_ref=URL`. That also sets every evidence group
   and feedback item to `issued` with the same `external_ref`.
   Nothing in telltale ever creates a GitHub issue by itself.

**Never stored, so never returned:** the feedback text as typed; raw request data (see 5). No answer has a `text` key.
Feedback `contact` is returned only to an admin signed in through the app's own login or through a trusted issuer (see 2).
**Stored but never returned:** the feedback `sender_key` (2). No answer has a `sender_key` key, whoever asks.

## 8. Reviewer

The reviewer reads and writes only through the API (the `telltale.client` library): it collects from `/summary`,
`/queue`, `/groups` and `/feedback`, asks an LLM for proposals, runs a deterministic gate, and `POST`s proposals with
the app's admin key. `dedupe_key` is the sha1 of the app, the sorted evidence fingerprints and the feedback ids.
The gate sets `public_safe` and `gate_reasons` from the repo's visibility: a public repo gets the strict check;
a private repo gets scrub checks only (no emails, ids, tokens, paths, hostnames; for private-data apps no quoted or
paraphrased user text). Every app gets proposals; nothing is blocked from the queue.

## 9. Conformance

`conformance/` is a black-box pytest suite. Any implementation of the API must pass it:

```
cd conformance
uv run pytest --base URL --read-key K --admin-key K --seed-db DBURL --dialect postgres|mysql|sqlite --app NAME
```

It seeds fixture records straight into the database using the reference tables, then checks every endpoint
against `openapi.yaml`. See `conformance/README.md`.

## 10. Repo layout

```
spec/            this standard (SPEC.md, schema, sql/, openapi.yaml, conformance/, test cases)
python/telltale/ Python package: capture (core, intake, classify, scrub, SQL store, MCP), the API (api/),
                 the API client and `telltale` command (client, cli) and the reviewer (review/)
node/telltale/   Node package (Express, MySQL)
js/              client core (any JavaScript platform) and API client
examples/        host setups to copy: React web, React Native, plain web
console/         static admin console, its React wrapper (TelltaleConsole.jsx) and its tests
sim/             synthetic traffic
scripts/         vendor.sh: copy a package (and the console) into a host app, byte for byte;
                 test-integration.sh: the integration tests on throwaway databases
```

Host apps vendor the package (copy, never edit): Python into `<backend>/vendor/telltale/`, JS into
`src/vendor/telltale/`, Node into `backend/vendor/telltale/`.

## 11. Optional: feedback images

An implementation may let a feedback note carry one picture, such as a screenshot. It is off unless the app turns it
on (`TELLTALE_IMAGES=true`, Node option `images`). Both packages implement it (`telltale/images.py`,
`telltale/images.js`); the conformance suite does not test it. Without it, a feedback body with a picture is over the
32 KB cap (413).

- **Sending.** `POST {api_prefix}/feedback` takes `image`: a data URL or bare base64 of one PNG, JPEG or WebP of at
  most 2 MB. The type comes from the file's first bytes, not from what the sender says. With the feature on, the
  feedback body cap grows by the size of such a picture in base64. Over 2 MB: 413. Not base64, or another type: 422,
  and the note is not kept. The client core's `sendFeedback({..., image})` sends it, without `keepalive`.
- **Storing.** One row per note in its own table (`feedback_image`, prefixed `telltale_` outside Postgres):
  `feedback_id` (primary key), `app`, `ts`, `mime`, `size`, `data` (bytes). The implementation creates it on first use;
  it is not a schema migration and does not change the schema version. It is written straight away, not buffered; if
  that fails the note is kept without its picture.
- **Reading.** `GET` (and `HEAD`) `{api}/_telltale/feedback/{id}/image`: 404 when the note has no picture. The picture
  itself follows the rule for `contact` (2): only an admin signed in through the app's own login or a trusted issuer
  gets it (200, with its type, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'` and
  `Cache-Control: private, no-store`); any key holder, so the reviewer and the CLI, gets 403. No other answer
  mentions pictures. The console shows it in the feedback panel (its CSP allows `img-src 'self' blob:`), and links
  to it, never embeds it, in the text of a GitHub issue it opens.
- **Storage cap.** When an app's pictures pass `TELLTALE_IMAGES_MAX_MB` (default 500; Node `imagesMaxMb`), saving a
  new one deletes that app's oldest pictures, never the new one, until the rest fit. Their notes stay; the picture
  route answers 404 for them, and the console shows nothing.
- Pictures are not scrubbed (5). Within the cap they are kept as long as their notes, which are never pruned (3.1).
