---
description: The telltale Node package for Express apps: adding it, what it records, the calls on tt, MCP, Node-only options, and serving the API.
---

# Node package

The Node package adds telltale to an Express app. It records errors, dead ends, slow requests and feedback into telltale's own tables, and it serves the telltale API and console so you can read what was recorded.

It needs Node 22 or newer and is written as CommonJS. It stores into MySQL. Its one dependency is `mysql2`.

The settings and hooks are the same as in Python, and are listed in [Configuration](configuration.md). In Node they are options to `createTelltale`. This page covers what is specific to Node.

## Add it to an app

1. Copy the package into your app. Run this from a checkout of the telltale repo:

    ```bash
    scripts/vendor.sh node path/to/backend/vendor
    ```

    This makes `path/to/backend/vendor/telltale/`, with the console inside it at `telltale/console/`. A `VENDORED_FROM` file records a hash of what you took. To update later, run the same command again. Do not edit the copy.

2. Add `mysql2` to your app's dependencies:

    ```bash
    npm install mysql2
    ```

3. Turn it on where you create the app:

    ```js
    const express = require('express')
    const { createTelltale } = require('./vendor/telltale')

    const app = express()
    const tt = createTelltale({ app: 'myapp', apiPrefix: '/api' })

    tt.install(app)               // early, before your routers
    // ... your routers ...
    app.use(tt.errorHandler())    // after your routers, before your own error handler
    ```

    `app` is the name telltale files your records under. `apiPrefix` is the path your own API is served under. `tt.errorHandler()` only notes the error and passes it on with `next(err)`.

4. Set the database and the keys in the environment:

    ```bash
    TELLTALE_DB_URL=mysql://user:password@host/dbname
    TELLTALE_READ_KEY=...     # 16 characters or more; can look
    TELLTALE_ADMIN_KEY=...    # 16 characters or more; can change things
    ```

5. Look at what came in. Put the console on an admin page of your app, as in [How to put the console inside your app](../how-to/console-in-your-app.md), or use the [CLI](cli.md). To get the standalone console page at `/api/_telltale/admin/` instead, also pass `console: true` (or set `TELLTALE_CONSOLE=true`); it is off by default, so the app does not show the world that it runs telltale.

6. On shutdown, write what is still buffered:

    ```js
    await tt.close()
    ```

After these steps the app records every request, accepts feedback at `POST /api/feedback`, accepts browser error reports at `POST /api/_telltale/client`, and serves the API at `/api/_telltale/`. Only signed-in callers may send feedback and error reports; see [Who may send](configuration.md#who-may-send).

Without `TELLTALE_DB_URL`, telltale logs one warning and stays off. Capture never throws into your app.

## What it records by itself

- Every request is counted in a per-minute rollup, by route pattern.
- A response of 500 or above is stored as a `server_error` event. With `tt.errorHandler()` in place, the event has the error's type and top stack frame. When the error has a constant `code` (mysql2's `ER_BAD_FIELD_ERROR`, `ECONNREFUSED`), the type includes it: `Error (ER_BAD_FIELD_ERROR)`.
- An error your code catches and answers itself never reaches `tt.errorHandler()`. Call `tt.noteError(req, err)` before answering, and the event has the error's type and top stack frame all the same. It never throws.
- A request that fails before any route runs (a sign-in middleware answers 401 or 500) is filed under the route it was headed for, with `detail.before_route`. Only a path that matches no route at all is `<unmatched>`.
- The `X-Request-ID` header is kept as sent, so an event can be matched to a line in your logs.
- A response in the 400s is stored as a `request_error` event.
- A request that takes `TELLTALE_SLOW_MS` or longer is stored as a `slow_request` event.

## Calls on `tt`

A dead end is a request that worked but gave the user nothing, such as a search with no results. Only your code knows when that happens, so you report it:

```js
tt.deadEnd(req, 'search_empty', {
  detail: { query_len: q.length, result_count: 0 },
  entity: ['project', id],
})
```

These are the other calls on `tt`:

| Call | What it does |
|---|---|
| `tt.event({kind, code, req, ...})` | Records one event. This is the low-level call the others use. |
| `tt.submitFeedback(req, {text, category, contact, page, entity_type, entity_id})` | Records a feedback note and returns `{id}`. `POST /feedback` calls this. |
| `tt.mayWrite(req, kind)` | Resolves to whether this caller may send feedback (`'feedback'`) or error reports (`'client'`), by the rules in [Who may send](configuration.md#who-may-send). |
| `tt.context(req)` | What telltale knows about a request: `{actor, client, surface, ...}`. |
| `tt.health()` | The buffer counts. |
| `tt.flush()` | Writes the buffer now. |
| `tt.close()` | Flushes, stops and closes the store's own pool. |

## MCP servers

If your app has an MCP server, telltale can count its tool calls and give agents a feedback tool. Count each tool call like this:

```js
tt.mcp({
  tool: 'search',
  ok: false,
  code: 'not_found',
  ms: 12,
  clientInfo: { name: 'claude-code', version: '2.1' },
  req,
})
```

A failed call is stored as a dead end. If `code` starts with `exception:`, it is stored as a server error.

`tt.sendFeedbackTool` is a ready tool definition for your MCP server: `{name, description, inputSchema, handler(args, {req, clientInfo})}`. The handler is async.

Pass the handler the `req` your MCP server is answering, so telltale can check who is sending (see [Who may send](configuration.md#who-may-send)). Without one, or for a caller who may not send, it rejects with an error whose `status` is 401 and whose message is `FEEDBACK_SIGN_IN` ("Sign in to send feedback."), unless intake is open.

`tt.mcpHandshake(req, clientInfo)` is optional. It remembers the `clientInfo` of an MCP session so its later calls are filed under the right client.

## Node-only options

Beyond the settings and hooks in [Configuration](configuration.md), `createTelltale` takes these options:

| Option | Default | What it does |
|---|---|---|
| `app` | required | The name your records are filed under. |
| `storeOptions` | none | `{pool}` shares an existing `mysql2` pool. By default telltale opens its own pool of 2 connections. |
| `consoleDir` | `telltale/console` | Where the console files are. |
| `logger` | `console` | Where warnings go. |

## The API

`tt.install(app)` mounts the API at `{apiPrefix}/_telltale`. A key shorter than 16 characters is ignored with a warning. With no usable key and no `authorize` hook, every API call goes on to the rest of your app, as if the API were not there. The console page at `{apiPrefix}/_telltale/admin/` is served only with `console: true` (or `TELLTALE_CONSOLE=true`).

A caller without access also goes on to the rest of your app (`next()`), so your app answers it as it answers a path it does not have, usually with its own 404; see [Callers without access](api.md#callers-without-access). So do refused feedback and error-report calls, and they are recorded under the route your app gives them, not under telltale's.

[API](api.md) has the endpoints, the access rules and the records.

### Running the API alone

`createApiRouter` returns the API as a middleware. Use it to serve telltale's tables from an app that does no capture.

```js
const express = require('express')
const { createApiRouter } = require('./vendor/telltale')
const { MysqlStore } = require('./vendor/telltale/stores/mysql.js')

const store = new MysqlStore({ url: process.env.TELLTALE_DB_URL })
const api = createApiRouter({
  store,
  readKey: process.env.TELLTALE_READ_KEY,
  adminKey: process.env.TELLTALE_ADMIN_KEY,
})

express().use('/', api).listen(8080)
```

| Option | What it does |
|---|---|
| `store` | A `MysqlStore`. |
| `readKey`, `adminKey` | The keys. |
| `authorize` | The app's own login, as in [The app's own login](api.md#the-apps-own-login). |
| `appsMeta` | A list of `{app, repo, repo_private, private_data, env}`: what `/meta` says about each app. |
| `defaultApp` | Pins the router to one app. |
| `entityResolver` | Same as the hook. |
| `console` | Serve the console's files at `/admin/`. Default `true` here; `createTelltale` passes its own `console` setting, which is off by default. |
| `consoleDir` | Where the console files are. |
| `clientAddress` | `(req) => string`, the real caller's address. |
| `maxAuthFailsPerMin` | The lockout limit. Default 20. |

Without `defaultApp` the router serves every app in the store, and `?app=` picks one. If the store holds several apps and no `?app=` is given, the answer is 400.

The lockout counts by socket peer unless you pass `clientAddress`, so pass it behind a reverse proxy.

## The console files

`scripts/vendor.sh node <dest>` copies the console's files to `telltale/console/`. The API serves them from there only with `console: true`; [the console inside your app](../how-to/console-in-your-app.md) imports them from the same folder. [Console](console.md) describes what it shows and how it is served.

## Storage

The tables, the schema version and upgrades are described in [Tables and upgrades](api.md#tables-and-upgrades).

telltale creates its tables when they are missing and upgrades old ones, so its login needs CREATE and ALTER for that. Tables that are already there and current are left alone. If your app's login may only read and write rows, create the tables yourself once, as a user who may, for example in one of your app's migrations. `mysqlSchemaSql()` gives the SQL statements, the feedback image table included:

```js
const { mysqlSchemaSql } = require('./vendor/telltale')
console.log(mysqlSchemaSql().join(';\n') + ';')
```

Do this again when a new telltale version changes the tables (the changelog says so).

In the code, the store is `MysqlStore` in `stores/mysql.js`:

- `store.groups` has `list`, `get` and `update`.
- `store.feedback` has `list`, `get` and `update`.
- `store.proposals` has `list`, `get`, `upsert` and `update`.
- The store itself has `summary`, `queue`, `apps`, `meta`, `health`, `prune` and `writeBatch`.

The rules for what a caller may write, and how a row becomes a record, are on the record types in `records.js`: `Proposal`, `Group`, `Feedback`, `Event` and `Rollup`. Who may call the API is decided by `Authorizer` in `auth.js`.
