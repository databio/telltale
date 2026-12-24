---
description: Every TELLTALE_* setting, every backend hook, and who may send feedback, for the Python and Node packages.
---

# Configuration

This page lists the settings and hooks of the [Python package](python.md) and the [Node package](node.md). Most are the same in both.

## Settings

In Python, `Config.from_env` reads these environment variables. Each can also be passed as a keyword, as in `Config.from_env(app="myapp", slow_ms=5000)`.

In Node, pass the option in the second column to `createTelltale`. An option wins over the variable. Settings marked "option only" have no environment variable in Node.

| Variable | Node option | Default | Meaning |
|---|---|---|---|
| `TELLTALE_ENABLED` | `enabled` | `true` | `false` turns telltale off completely. |
| `TELLTALE_DB_URL` | `dbUrl` | none | The database. Without it, telltale logs a warning and stays off. See [Database URLs](#database-urls). |
| `TELLTALE_SCHEMA` | Python only | `telltale` | Postgres schema for telltale's tables. On MySQL and SQLite the tables are named `telltale_*`. |
| `TELLTALE_API_PREFIX` | `apiPrefix` | `''` | The path your own API is served under. Node only as a variable; in Python, pass `api_prefix` to `Config.from_env`. |
| `TELLTALE_READ_KEY` | `readKey` | none | Key that can call any GET on the API. At least 16 characters. |
| `TELLTALE_ADMIN_KEY` | `adminKey` | none | Key that can call everything. At least 16 characters. |
| `TELLTALE_SECRET` | `secret` | random at each start | Key for hashing user ids and addresses, and for the feedback sender key. Set it so hashes match across processes and restarts. |
| `TELLTALE_REPO` | `repo` | none | The app's GitHub repo, as `owner/name`. The console uses it to open issues. |
| `TELLTALE_REPO_PRIVATE` | `repoPrivate` | `false` | The repo is private. The reviewer checks draft issues less strictly. |
| `TELLTALE_PRIVATE_DATA` | `privateData` | `false` | The app holds private data. Messages of 4xx errors and dead ends are not stored. |
| `TELLTALE_ENV` | `env` | `local` | Environment label stored with each record. |
| `TELLTALE_RELEASE` | `release` | none | Release label stored with each record. |
| `TELLTALE_SLOW_MS` | `slowMs` | `3000` | A request whose answer takes at least this long to start is recorded as slow. |
| `TELLTALE_FLUSH_SECONDS` | `flushSeconds` | `5` | How often buffered records are written. |
| `TELLTALE_BUFFER_MAX` | `bufferMax` | `10000` | Most records that wait in memory. Past that the oldest are dropped. |
| `TELLTALE_PROXY_HOPS` | `proxyHops` | `0` | Number of trusted reverse proxies in front of the app. See [The caller's address](#the-callers-address). |
| `TELLTALE_TRUST_CF` | `trustCf` | `false` | Read the caller's address from `CF-Connecting-IP`. See [The caller's address](#the-callers-address). |
| `TELLTALE_MAX_EVENTS_PER_FP_MIN` | `maxEventsPerFpMin` | `60` | Most events stored per fingerprint per minute. The rest are only counted. |
| `TELLTALE_MAX_EVENTS_PER_DAY` | `maxEventsPerDay` | `5000` | Most events of each kind stored per day for signed-in callers. Signed-out callers share a fifth of it on top. Past it, only the first event of each problem that day is stored. See [Volume caps](api.md#volume-caps). |
| `TELLTALE_MAX_EVENTS_PER_CALLER_DAY` | Python only (Node: always 500) | `500` | Most events of all kinds stored per caller per day. Past it, only the first event of each problem that day is stored. Raise it to keep a record of a crawler that runs for hours. |
| `TELLTALE_MAX_FEEDBACK_PER_DAY` | `maxFeedbackPerDay` | `200` | Most feedback notes taken per day. Signed-out senders share a fifth of it. Past it, senders get 429. See [Public routes](api.md#public-routes). |
| `TELLTALE_MAX_ROLLUP_KEYS_PER_MIN` | `maxRollupKeysPerMin` | `500` | Most rows the request counts may add per minute. Past it, requests are counted in one `<overflow>` row per status class. |
| `TELLTALE_MAX_AUTH_FAILS_PER_MIN` | `maxAuthFailsPerMin`, option only | `20` | Refused API and intake calls per address per minute before the [lockout](api.md#lockout-after-failed-calls). |
| `TELLTALE_RETENTION_DAYS` | `retentionDays` | `90` | Age at which old records are pruned. See [Retention](#retention). |
| `TELLTALE_ARCHIVE_DAYS` | `archiveDays` | `0` | Age at which the hourly request counts are pruned. `0` keeps them forever. Any other value must be at least `TELLTALE_RETENTION_DAYS`, or telltale refuses to start. See [Retention](#retention). |
| `TELLTALE_BACKGROUND_ROUTES` | `backgroundRoutes` (an array) | empty | Routes that are not real use, such as a poll every open page makes, as `METHOD route` separated by commas: `GET /api/v1/settings/read-only`. The usage chart leaves them out unless asked. See [Usage over time](api.md#usage-over-time). |
| `TELLTALE_ANON_CONTACT` | `anonContact` | `true` | `false` drops any contact a signed-out sender types with feedback. See [Feedback contact](#feedback-contact). |
| `TELLTALE_OPEN_INTAKE` | `openIntake` | `false` | `true` lets anyone send feedback and browser error reports, signed in or not. See [Who may send](#who-may-send). |
| `TELLTALE_CONSOLE` | `console` | `false` | `true` serves the console page at `{api_prefix}/_telltale/admin/`. Leave it off if you [put the console in your app](../how-to/console-in-your-app.md). See [Console](console.md#how-the-page-is-served). |
| `TELLTALE_IMAGES` | `images` | `false` | `true` lets a feedback note carry one picture. See [Take screenshots with feedback](../how-to/feedback-images.md). |
| `TELLTALE_IMAGES_MAX_MB` | `imagesMaxMb` | `500` | Most space an app's pictures may take. Past it, the oldest pictures are deleted; their notes stay. |
| `TELLTALE_OWN_CLIENTS` | `ownClients`, option only | empty | User-Agent prefixes of your own tools, such as `myapp-cli/`. Their requests are filed as `own_client`. There is no built-in list. |
| `TELLTALE_ALLOWED_ORIGINS` | `allowedOrigins`, option only | empty | Origins of your own web pages. A browser request from one of them is filed as your web app. |
| `TELLTALE_MCP_PATH` | `mcpPath`, option only | `/mcp` | Requests under this path are filed under the `mcp` surface. |
| `TELLTALE_EXTRA_SCRUB_PATTERNS` | `extraScrub`, option only | empty | Extra patterns to scrub. A match becomes `[id]`. See [Scrubbing](#scrubbing). |
| `TELLTALE_EXTRA_DETAIL_KEYS` | `detailKeys`, option only | empty | Extra keys allowed in an event's `detail`. |
| `TELLTALE_TRUSTED_ISSUER` | Python only | none | URL of a service whose signed calls get admin access with no stored key. See [A trusted issuer](python.md#a-trusted-issuer). |

List settings (`TELLTALE_OWN_CLIENTS`, `TELLTALE_ALLOWED_ORIGINS`, `TELLTALE_EXTRA_DETAIL_KEYS`) are comma separated. `TELLTALE_EXTRA_SCRUB_PATTERNS` is separated by `;;`, because a regex may hold a comma. In Node these options are arrays.

Node has a few more options of its own, such as a shared database pool. They are listed in [Node package](node.md#node-only-options).

### Database URLs

The Python package stores into Postgres, MySQL or SQLite:

- `postgresql://user:password@host/dbname` uses psycopg 3.
- `mysql://user:password@host/dbname` uses PyMySQL.
- `sqlite:////absolute/path.db` needs no driver.

The Node package stores into MySQL only, with a `mysql://` URL.

### The caller's address

By default the caller's address is the socket peer. Behind a reverse proxy that is the proxy, so every caller looks the same. Then the per-sender feedback limits stop working, and one caller sending bad keys locks everyone out of the API. Set one of these:

- `TELLTALE_PROXY_HOPS=N` takes the address that the outermost of `N` trusted proxies saw. That is the N-th entry from the right of `X-Forwarded-For`.
- `TELLTALE_TRUST_CF=true` believes the `CF-Connecting-IP` header. Use it only when the origin accepts connections from Cloudflare's addresses alone, by firewall or Authenticated Origin Pulls. If the origin can be reached any other way, a caller can set that header freely and get a new address on every request. That defeats the per-sender limits, the per-address limits and the API lockout.

### Scrubbing

Text is scrubbed before it is stored. The scrubber removes emails, bearer tokens, JWTs, URL query strings, file paths, long hex ids, long random-looking tokens, IP addresses and phone numbers. It also removes keys that start with a public vendor prefix: `ghp_`, `gho_`, `github_pat_`, `sk-` and `xox`.

If your app issues its own keys or ids, add their shapes. In Python, set the variable:

```bash
TELLTALE_EXTRA_SCRUB_PATTERNS='\bmyk_[A-Za-z0-9]{10,};;\bP-\d{6}\b'
```

In Node, pass RegExps:

```js
createTelltale({ app: 'myapp', extraScrub: [/\bmyk_[A-Za-z0-9]{10,}/, /\bP-\d{6}\b/] })
```

### Feedback contact

By default anyone can type a name or email with their feedback. With `TELLTALE_ANON_CONTACT=false`, a contact typed by a signed-out sender is dropped. In Python, signed-in users are still named through `sender_hook`. Leave the contact field out of your feedback form too; the server setting also covers direct API calls.

### Buffering and failed writes

Records wait in a buffer and are written every `TELLTALE_FLUSH_SECONDS`, or sooner once 200 are waiting.

- A batch the database cannot take right now stays in the buffer and is retried. The wait starts at 2 seconds and doubles up to 60 seconds. After 20 failed attempts in a row the batch is dropped. In Python, at most 10,000 records wait for a retry.
- A row the database rejects for its data is dropped alone, and the rest of its batch is written.
- Every stored string is cut to its column width first.

The `dropped` count in `/health`, also shown as `dropped_records` in `/summary`, counts all of these. It belongs to the running process, so it starts at zero after a restart.

### Retention

telltale counts requests twice: per minute, kept `TELLTALE_RETENTION_DAYS` (90 by default), and per hour, kept as long
as you like. The hourly counts are small (about 165 rows a day for a typical app, around 12 MB a year), so by default
they are never deleted and the usage chart can show years.

Once a day telltale prunes this app's rows older than `TELLTALE_RETENTION_DAYS`:

- Events and per-minute rollups are deleted. The hourly counts stay, unless `TELLTALE_ARCHIVE_DAYS` is set; then those
  older than that many days are deleted.
- Groups still in status `new` whose last event is that old are deleted.
- Feedback notes are never deleted, read or not, and neither are their pictures. Only the picture cap (`TELLTALE_IMAGES_MAX_MB`) removes the oldest pictures, and their notes stay.

Every write adds to the per-minute and the hourly counts together. When a database is upgraded from schema 4, telltale
copies the per-minute counts it already has into the hourly table at its first start, so the history starts as far back
as they reach.

## Hooks

Hooks are optional functions you give telltale. In Python you set them on `tt`, before or after `install`. In Node you pass them as options to `createTelltale`; `authorize` and `intakeHook` can also be set later, as `tt.authorize = fn`.

In Python, each hook except `authorize` gets a read-only view of the request with `.headers` (lowercased), `.method`, `.path`, `.scope` and `.state` (the request state, as a dict). `authorize` gets the real request. In Node, every hook gets the Express `req`.

### `actor_hook` (Node: `userId`)

`tt.actor_hook(request) -> str | None` returns the signed-in user's id. It is hashed before it is stored. A request counts as signed in only when this returns an id.

In Node, `userId(req)` does the same. Node also takes `isAuthenticated(req) -> boolean`, which says whether a request is signed in. Without it, a request counts as signed in when `userId` returns an id.

### `classify_hook` (Node: `classifyHook`)

`tt.classify_hook(request) -> ClientInfo | None` names the client, as in `ClientInfo("agent", "claude-code")`. It runs on every request before your app's sign-in, so it must read headers only. `None` falls through to telltale's own rules.

### `sender_hook` (Python only)

`tt.sender_hook(request) -> str | None` returns the contact stored with a signed-in user's feedback, usually `"Name <email>"`. It wins over anything typed in the form. Only an admin signed in as a person sees it.

### `authorize`

`tt.authorize(request) -> "admin" | "read" | None` lets your app's own sign-in open the telltale API and console. It may be sync or async; in Node it may return a promise. With this hook set, the API mounts even when no key is set. [The app's own login](api.md#the-apps-own-login) has the rules.

### `intake_hook` (Node: `intakeHook`)

`tt.intake_hook(request, kind) -> bool` decides who may send feedback (`kind` is `"feedback"`) and browser error reports (`"client"`). An exception counts as a refusal. `TELLTALE_OPEN_INTAKE=true` wins over it. See [Who may send](#who-may-send). telltale's intake routes run before the app's own sign-in, so the hook is the place to check the caller's token. If the hook records who the caller is on the request, the user hooks see it, and the note is stored as signed in.

### `entity_resolver` (Node: `entityResolver`)

`tt.entity_resolver(entity_type, entity_id) -> str | None` turns an `(entity_type, entity_id)` pair into a readable label. The API adds these labels to a group's detail as `entities`.

## Who may send

The feedback and error-report routes are public paths in your app, so telltale checks who is calling before it takes anything.

- By default only a signed-in caller may send: one your `actor_hook` (Node: `userId` or `isAuthenticated`) says is signed in.
- Anyone else gets what your app answers for the same request to a path it does not have, and nothing is stored. Usually that is a plain 404; on an app whose catch-all route for its pages takes only GET, it is that route's 405. Nothing in the answer says the route is there.
- The check runs before the body is read and before the rate limits, so a refused call uses none of the limits. A refused caller never gets 413 either, however big its body.
- Refused calls count toward the same lockout as refused API calls (`TELLTALE_MAX_AUTH_FAILS_PER_MIN`), so nobody can try many guesses quickly.
- The `send_feedback` MCP tool checks the request it runs in the same way.

The default is closed because an open route lets anyone on the internet who finds the path write rows into your database: junk notes, fake error groups, and outside text that reaches the reviewer.

You can set it up in one of three ways. The browser side of each is in [Client core](client.md#sending-the-sign-in).

### Signed-in callers only

This is the default. Make sure `actor_hook` (Node: `userId`) identifies the user on telltale's own routes. Those routes run outside your app's auth: in Python they are not under your auth dependencies, and in Node `tt.install(app)` mounts them before your auth middleware. So the hook has to check the session token itself.

### Signed in, or holding something your app accepts

Some apps let people in without an account, for example through a secret link. For those, set the intake hook. It gets the request and the kind of write, and returns true to let the caller in. Once it is set it alone decides, so let signed-in users in yourself. In Python it looks like this:

```python
def may_send(request, kind):
    if session_user(request):
        return True
    return paper_exists(request.headers.get("x-myapp-paper"))


tt.intake_hook = may_send
```

In Python the hook is a plain function, not async. It runs in a worker thread, so it may look things up in your database. In Node it may return a promise:

```js
const tt = createTelltale({
  app: 'myapp',
  apiPrefix: '/api',
  intakeHook: async (req, kind) => !!sessionUser(req) || (await paperExists(req.headers['x-myapp-paper'])),
})
```

If the hook raises, or its promise rejects, the call is refused and the error is logged at most once a minute.

### Anyone

If you really want notes from anybody, set `TELLTALE_OPEN_INTAKE=true`. Then anyone who finds the path can write rows, held back only by the [limits on the public routes](api.md#public-routes). telltale logs a warning when it starts with this on. It wins over the intake hook.

Signed-out senders share a fifth of `TELLTALE_MAX_FEEDBACK_PER_DAY`, so if none of your senders sign in, the app takes 40 notes a day at the default. Set `TELLTALE_MAX_FEEDBACK_PER_DAY` to five times the number of notes a day you want from them.
