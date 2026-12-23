---
description: The telltale Python package for FastAPI apps: adding it, what it records, upstream calls, dead ends, MCP, and serving the API.
---

# Python package

The Python package adds telltale to a FastAPI app. It records errors, dead ends, slow requests and feedback into telltale's own tables, and it serves the telltale API and console so you can read what was recorded.

It needs Python 3.11 or newer. It stores into Postgres, MySQL or SQLite.

The same package has the `telltale` command and its Python API client ([Command line](cli.md)), and the reviewer ([Reviewer](reviewer.md)). Installed on its own, the package needs only `httpx`. These extras add the rest:

- `server`: what capture and the API need (SQLAlchemy, FastAPI, Pydantic, Starlette, uvicorn).
- `postgres`: the Postgres driver, psycopg 3.
- `mysql`: the MySQL driver, PyMySQL.
- `assertion`: `cryptography`, for a [trusted issuer](#a-trusted-issuer).
- `review`: the Anthropic SDK, which the reviewer falls back to when the `claude` command fails.

A copy made with `scripts/vendor.sh python` leaves out the command, the client and the reviewer.

The settings and hooks are the same as in Node, and are listed in [Configuration](configuration.md).

## Add it to an app

1. Copy the package into your app. Run this from a checkout of the telltale repo:

    ```bash
    scripts/vendor.sh python path/to/myapp/vendor
    ```

    This makes `path/to/myapp/vendor/telltale/`, with the console inside it at `telltale/console/`. A `VENDORED_FROM` file records a hash of what you took. To update later, run the same command again. Do not edit the copy.

    The package uses relative imports, so it can live anywhere inside your app's package.

2. Add its dependencies to your app: `sqlalchemy>=2`, `fastapi>=0.100`, `pydantic>=2`, and a database driver. Use `psycopg[binary]` (psycopg 3) for Postgres or `pymysql` for MySQL. SQLite needs no driver.

3. Turn it on where you create the app:

    ```python
    from fastapi import FastAPI
    from .vendor.telltale import Telltale, Config

    app = FastAPI()

    tt = Telltale(Config.from_env(app="myapp", api_prefix="/api"))
    tt.install(app)
    ```

    Call `tt.install(app)` once, before the app starts serving. `app` is the name telltale files your records under. `api_prefix` is the path your own API is served under.

4. Set the database and the keys in the environment:

    ```bash
    TELLTALE_DB_URL=postgresql://user:password@host/dbname
    TELLTALE_READ_KEY=...     # 16 characters or more; can look
    TELLTALE_ADMIN_KEY=...    # 16 characters or more; can change things
    ```

    [Database URLs](configuration.md#database-urls) lists the URL forms.

5. Look at what came in. Put the console on an admin page of your app, as in [How to put the console inside your app](../how-to/console-in-your-app.md), or use the [CLI](cli.md). To get the standalone console page at `/api/_telltale/admin/` instead, also set `TELLTALE_CONSOLE=true`; it is off by default, so the app does not show the world that it runs telltale.

After these steps the app records every request, accepts feedback at `POST /api/feedback`, accepts browser error reports at `POST /api/_telltale/client`, and serves the API at `/api/_telltale/`. Only signed-in callers may send feedback and error reports; see [Who may send](configuration.md#who-may-send). On shutdown, telltale writes what is still buffered.

telltale never changes a response and never raises into a request. If the database URL is missing or names a database it does not support, it logs a warning and turns itself off.

## What it records by itself

- Every request is counted in a per-minute rollup, by route pattern.
- A response of 500 or above, or an unhandled exception, is stored as a `server_error` event.
- A response in the 400s is stored as a `request_error` event, unless it is a probe (below).
- A request whose answer takes `TELLTALE_SLOW_MS` or longer to start is stored as a `slow_request` event. The clock stops when the status and headers go out, so a stream or a call that stays open after answering is not slow for being long.

A plain Starlette `Route` or a `Mount` (an MCP endpoint, static files, a single-page app) is filed under its own template: `/mcp`, `/assets/*`, or `/*` for a mount at the root. A request that failed before the router ran (a middleware such as a sign-in check answered 400 or more) is filed under the route it was headed for, with `detail.before_route`. Only a request that matches nothing is `<unmatched>`.

A middleware or handler that catches an exception and answers itself can call `tt.note_error(exc)` first. The request's event then has the exception's class and top frame, and a 5xx answer gets code `exception:<Class>`. The `X-Request-ID` header is kept as sent, so an event can be matched to a line in your logs.

Some 4xx answers are probes. A probe is a 4xx from a signed-out caller, on `<unmatched>` or the root mount `/*`, for a path scanners ask for (`robots.txt`, `wp-login.php`, `.env`, `phpmyadmin`, any `.php`...). A probe makes no event. It is counted in the rollup under `<probe>`, not as an error.

## Recording calls to other services

telltale sees requests coming in, not the calls your app makes going out. Wrap each call to another service so a slow page can point at its cause:

```python
with tt.upstream("billing", "GET", "/api/v1/invoices/{id}") as call:
    response = client.get(f"{base}/api/v1/invoices/{invoice_id}")
    call.status = response.status_code
```

It works in sync and async code and outside requests. An exception inside the block is recorded and raised again.

You name the service and give the path template, never the real path. The service name must be short and lowercase: letters, digits, `_`, `.` and `-`, up to 40 characters. The template starts with `/`, and each segment must be one of these:

| Segment | Examples |
|---|---|
| A placeholder | `{id}`, `{rest:path}`, `:id` |
| A fixed word: lowercase letters, joined by `-` or `_` | `invoices`, `nih-awards`, `summary_tasks` |
| A version | `v1`, `v12` |
| `.well-known` | `.well-known` |

Any other template is stored as `<upstream>`. That includes a segment with an id, any other digit or a dot, a query string, and a full URL. A slug of plain words looks like a fixed word, so use a placeholder for every value.

A call that raises or gets a 5xx answer is an `upstream_error` event (code `exception:<Class>` or `http_5xx`). A slow request's event says how many upstream calls it made, how long they took in all, and which was slowest.

To record a call you timed yourself, use `tt.upstream_call(service, method, template, ms, status=None, error=None)`.

## Recording a dead end

A dead end is a request that worked but gave the user nothing, such as a search with no results. Only your code knows when that happens, so you report it:

```python
tt.dead_end(
    "search_empty",
    detail={"query_len": len(q), "result_count": 0},
    entity=("namespace", ns),
)
```

`dead_end` picks up the route and the client from the request in progress. It never raises.

## MCP servers

If your app has an MCP server, telltale can time its tools and give agents a feedback tool.

```python
from .vendor.telltale.mcp import SEND_FEEDBACK_TOOL, handle_send_feedback


@tt.mcp_tool("search")
def search(query: str):
    return run_search(query)
```

`@tt.mcp_tool("name")` times a tool function, sync or async. An exception, or a returned `{"error": ...}`, counts as a failed call. To count a call by hand, use `tt.mcp(tool, ok, code, ms, client_info)`.

To give agents a feedback tool, register `SEND_FEEDBACK_TOOL` as a tool in your MCP server, and answer its calls with `handle_send_feedback(tt, args, client_info)`.

Call `handle_send_feedback` inside the request your MCP server is answering, so telltale can check who is sending (see [Who may send](configuration.md#who-may-send)). Outside a request, or for a caller who may not send, it answers `{"error": "Sign in to send feedback."}` unless intake is open.

Requests under `TELLTALE_MCP_PATH` (default `/mcp`) are filed under the `mcp` surface.

## Showing senders their own notes

`tt.sender_notes(user_id, limit=50, offset=0)` lists the notes one signed-in sender sent, newest first, with each note's status and a maintainer's reply. Pass the id `actor_hook` returns for that user; your own route decides who is asking. It returns `None` when telltale is off or the read failed, and never raises. See [Show senders their own notes](../how-to/sender-notes.md).

## The API

`tt.install` mounts the API at `{api_prefix}/_telltale/` when a read key, an admin key, an `authorize` hook or a trusted issuer is set. With none of them, nothing is mounted. A key shorter than 16 characters is refused at startup: `create_router` raises `ValueError`, and `tt.install` logs a warning and mounts nothing. The console page at `{api_prefix}/_telltale/admin/` is served only with `TELLTALE_CONSOLE=true`.

A caller without access is handed back to your app's router, so it gets your app's own answer for a path it does not have (404, or 405 from a catch-all route that takes only GET); see [Callers without access](api.md#callers-without-access).

[API](api.md) has the endpoints, the access rules and the records.

### A trusted issuer

A trusted issuer is a service that signs short-lived tokens saying who is calling. One example is a central admin site that shows several apps' telltale data to its own signed-in admins. No key is stored on either side. The Node package does not have this.

Set the issuer's address:

```bash
TELLTALE_TRUSTED_ISSUER=https://issuer.example.org
```

This needs the `cryptography` package. The `assertion` extra installs it.

The issuer signs each call with a short-lived token in the `X-Telltale-Assertion` header. The token is an RS256 JWT with a `kid` header. Its `iss` must be the issuer, its `aud` must be this app's telltale name, and its `use` must be `telltale`. telltale checks the signature against the keys at `{issuer}/.well-known/assertion-jwks.json` and fetches them again when the issuer's key changes.

A token with `role: admin` gets admin access as a person (`via: "issuer"`), so it also sees who sent each feedback note.

The token contract is in [spec/SPEC.md](https://github.com/databio/telltale/blob/main/spec/SPEC.md) section 7.1. Any service can implement it. telltale checks these rules:

- `iat` and `exp` must be finite numbers, at most 120 seconds apart. Clocks may differ by 10 seconds.
- Every token needs a `jti`, a random string, and is accepted once.
- The issuer must be `https`, or on localhost. Otherwise the API is not mounted.

The list of seen `jti` values is kept per process, so run an API that trusts an issuer with one worker. The code is in `telltale/api/assertion.py`.

### Mounting the API yourself

`create_router` gives you the API as a FastAPI router. Use it to serve telltale's tables from an app that does no capture, or from a database that holds several apps.

```python
from .vendor.telltale.api import AppMeta, create_router
from .vendor.telltale.stores.sql import SqlStore

router = create_router(
    SqlStore("postgresql://user:password@host/dbname"),
    read_key=read_key,
    admin_key=admin_key,
    apps=[AppMeta("myapp", repo="example-org/myapp")],
)
app.include_router(router, prefix="/telltale")
```

| Argument | Default | What it does |
|---|---|---|
| `store` | required | A `SqlStore`. |
| `read_key`, `admin_key` | `None` | The keys. |
| `apps` | `()` | A list of `AppMeta(app, repo=None, repo_private=False, private_data=False, env=None)`: what `/meta` says about each app. |
| `console` | `True` | Serve the console at `/admin/`. `tt.install` passes `TELLTALE_CONSOLE`, which is off by default. |
| `entity_resolver` | `None` | Same as the hook. |
| `authorize` | `None` | Same as the hook. |
| `hooks` | `None` | A `Hooks` from `telltale/config.py` holding `authorize` and `entity_resolver`, instead of passing them on their own. |
| `issuer` | `None` | An `AssertionVerifier` from `telltale/api/assertion.py`. |
| `address` | socket peer | A function that names the caller of a request, for the lockout. |
| `max_auth_fails_per_min` | `20` | The lockout limit. |

It raises `ValueError` when there is no key, hook or trusted issuer at all.

### Running the API alone

The API can run as its own server, with no capture, against any database that holds telltale's tables. You can start it from a checkout of the telltale repo like this:

```bash
cd python
export TELLTALE_READ_KEY=... TELLTALE_ADMIN_KEY=...      # 16 characters or more each
uv run --extra server --extra postgres telltale serve \
  --db postgresql://user:password@host/dbname \
  --app myapp --repo example-org/myapp --port 8000
```

`python -m telltale.api ...` does the same. From a copy inside your app, use the copy's path, as in `python -m myapp.vendor.telltale.api ...`; your app then needs `uvicorn` too.

| Flag | What it does |
|---|---|
| `--db` | The database URL. `TELLTALE_DB_URL` also works. |
| `--app` | An app name. Repeat it for several apps. |
| `--repo` | The GitHub `owner/name` for the matching `--app`. Give one, or one per app. |
| `--repo-private` | The repo is private. |
| `--private-data` | The app holds private data. |
| `--env` | Environment label shown in `/meta`. |
| `--host` | Address to listen on. Default `127.0.0.1`. |
| `--port` | Port. Default `8000`. |
| `--base` | Path prefix, for example `/telltale`. |
| `--no-console` | Do not serve the console. |
| `--proxy-hops` | Number of trusted reverse proxies in front of the server, so the lockout counts each real caller. `TELLTALE_PROXY_HOPS` also works. |

`TELLTALE_MAX_AUTH_FAILS_PER_MIN` applies here too.

To build the same server in code, use `create_app`. It takes a database URL or a `SqlStore`, then the same options as `create_router`.

```python
from telltale.api import AppMeta, create_app
from telltale.api.app import proxy_address

app = create_app(
    "postgresql://user:password@host/dbname",
    read_key=read_key,
    admin_key=admin_key,
    apps=[AppMeta("myapp", repo="example-org/myapp")],
    address=proxy_address(1),  # one reverse proxy in front
)
```

## The console files

`scripts/vendor.sh python <dest>` copies the console's files to `telltale/console/`. In a checkout of the telltale repo, the API reads them from the repo's `console/` folder. [Console](console.md) describes what it shows and how it is served.

## Storage

The tables, the schema version and upgrades are described in [Tables and upgrades](api.md#tables-and-upgrades).

In the code, the tables and migrations are in `telltale/stores/schema.py`. The reads and writes for each record type are on `store.groups`, `store.feedback` and `store.proposals` in `telltale/stores/sql.py`.
