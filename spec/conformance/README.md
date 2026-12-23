# telltale conformance suite

This suite tests any implementation of the telltale API (API version 3, schema version 5) from the outside. It talks HTTP to a running server and writes test records straight into the database that server reads. It checks each answer's shape against `../openapi.yaml` and `../data-model.schema.json`.

Use it when you write a new implementation of the API, or change one.

## Run it against a server

1. Start your server with a database you can throw away. Give it a read key and an admin key, each 16 characters or more and different from each other. Have it serve the app name you will pass as `--app`.

2. Raise the server's failed-call lockout. The suite makes dozens of refused calls in a few seconds, and the default of 20 a minute would lock it out. For the Python server, set `TELLTALE_MAX_AUTH_FAILS_PER_MIN=100000`.

3. Run the suite from this folder.

   ```bash
   uv run pytest \
     --base http://localhost:8000/_telltale \
     --read-key "$READ_KEY" --admin-key "$ADMIN_KEY" \
     --seed-db postgresql://user:password@host:5432/dbname \
     --dialect postgres \
     --app conformance
   ```

## Options

Five options are required, and each can also be set as an environment variable:

- `--base URL` (`TT_BASE`): the API's base URL.
- `--read-key KEY` (`TT_READ_KEY`): the server's read key.
- `--admin-key KEY` (`TT_ADMIN_KEY`): the server's admin key.
- `--seed-db URL` (`TT_SEED_DB`): the database the server reads, as `postgresql://...`, `mysql://user:password@host:3306/db` or `sqlite:////abs/path.db`.
- `--dialect NAME` (`TT_DIALECT`): `postgres`, `mysql` or `sqlite`.

The other options turn on more tests or change where things are:

- `--app NAME` (`TT_APP`): the app name the test records are stored under. The server must serve it. The default is `conformance`.
- `--other-app NAME` (`TT_OTHER_APP`): also fill a second app, which the server must serve too. This turns on the tests that need two apps, such as "app is required when unclear".
- `--intake MODE` (`TT_INTAKE`): turn on the intake tests and say how the server's intake is set up, as `closed`, `open` or `hook`. Without it those tests are skipped. See "Testing who may send" below.
- `--intake-base URL` (`TT_INTAKE_BASE`): the app's API prefix, where `/feedback` is. The default is `--base` without its trailing `/_telltale`.
- `--max-events-per-day N` (`TT_MAX_EVENTS_PER_DAY`): the server's `TELLTALE_MAX_EVENTS_PER_DAY`, below 50. With `--intake`, this turns on the test that sends browser errors past the daily budget. See "Testing the daily budgets" below.
- `--max-feedback-per-day N` (`TT_MAX_FEEDBACK_PER_DAY`): the server's `TELLTALE_MAX_FEEDBACK_PER_DAY`, below 50. With `--intake`, this turns on the test that sends notes past the daily budget.
- `--flood-ok` (`TT_FLOOD_OK=1`): say that the server is a throwaway one, so the suite may flood it. With `--intake` and both budget options, this turns on the test that floods the server as a signed-out caller. See "Testing the signed-out share" below. Never set it against a live app.
- `--expect-console`: say that the server serves the console (`telltale serve` does; an installed app only with `TELLTALE_CONSOLE=true`). The suite then checks `/admin/`, the `/admin` redirect and `meta.console == true`. Without this flag, `/admin/` must get the same answer as a path the server does not have, and `meta.console` must be false.
- `--background-route ROUTE` (`TT_BACKGROUND_ROUTE`): one route the server lists in `TELLTALE_BACKGROUND_ROUTES`, as `METHOD route`. The fixtures count requests on `GET /api/v1/settings/read-only`, so set that one on the server and pass it here; the suite then checks that `/usage` leaves it out. Without it, only the MCP rule for background traffic is checked.
- `--no-ddl`: do not create the tables before filling them. By default the suite applies the reference tables in `../sql/*.sql`, which is safe to repeat.
- `--spec-dir DIR`: the folder with `openapi.yaml`. The default is the parent folder.

## What it does to the database

At the start the suite deletes every telltale row for `--app` and `--other-app`, in the event, rollup, rollup_hour, feedback, grp and proposal tables. Then it inserts the records in `fixtures.json`: 7 groups with events, rollups (each also added to its hour), 6 feedback items and 6 proposals.

Use a database where that is fine. Rows of other apps are not touched.

The write tests change a few reserved records and add proposals. Running the suite again is safe, because each run fills the database again first.

## What it checks

Each file in `suite/` covers one part of the API:

- `test_auth.py` checks keys. A missing, wrong or truncated key, or the wrong scheme, gets the same answer as a path the server does not have: same status, type, `Allow` header and body, and no header that asks for a key or names telltale. So does a method a route does not take. The read key on a write gets 403 and changes nothing. `GET /whoami` answers the key's access. With `--other-app`, one app's records cannot be read or changed through the other app.
- `test_read.py` checks `/meta`, `/health`, `/summary`, groups, feedback and proposals. It covers their shapes, filters, the 7-day default window, paging, 404s, bad parameters and the error rate. Feedback must never return `text`, `contact` or `sender_key`.
- `test_usage.py` checks `/usage`: every hour or day of the window is listed, days follow the time zone, background traffic is left out unless asked, the route split keeps the busiest 8 plus `other`, and with background traffic included the buckets add up to `/summary`'s requests. It also checks `/summary`'s `events_since`.
- `test_queue.py` checks which items are open, their order and fields, and paging.
- `test_write.py` checks writes. A body that is not JSON gets 415. It also covers PATCH validation and limits, a feedback `reply` and the `updated` time every feedback PATCH sets, and the proposal upsert (201, then 200 with a higher `seen_count`). Marking a proposal issued must also mark its groups and feedback.
- `test_console.py` checks `/admin/`, its redirect, and the headers that stop other sites from framing it. It runs only with `--expect-console`.
- `test_intake.py` checks who may send feedback and browser error reports (SPEC 6.1). A refused caller gets the same answer as the same request to a path the app does not have, nothing it sent is stored, and it uses no share of the rate limits. A signed-in caller gets in, and an intake hook can refuse one. It runs only with `--intake`. With the budget options it also sends past the server's daily budgets: the stored count of a browser error stops growing and `suppressed` grows, and past the feedback budget every caller it lets in gets 429. With `--flood-ok` as well, it floods the server as a signed-out caller and then checks that a signed-in caller's event and note are still stored.

Some rules cannot be tested from outside: the key-length check at startup, the lockout after 20 refused calls a minute (the test servers raise the limit), and the answer when no key is configured. The app-login path of `/whoami` is covered by each implementation's own tests.

## Testing who may send

The intake tests need an API installed in an app, because the standalone API has no feedback or client-events endpoints. They also need a test login on the server: its actor hook must treat the header `X-Conformance-User` as the id of a signed-in user. Run the suite once for each way the server can be set up, and pass that as `--intake`:

- `closed`: the default, with no intake hook.
- `open`: the server runs with `TELLTALE_OPEN_INTAKE=true`.
- `hook`: the server has an intake hook that refuses `X-Conformance-Intake: deny`, raises on `X-Conformance-Intake: raise`, and otherwise lets in only signed-in callers.

The tests read what was stored through the API, so they wait for the server to write its buffer. A short `TELLTALE_FLUSH_SECONDS` makes them faster. Refused intake calls count toward the failed-call lockout too, so raise it as in step 2.

## Testing the daily budgets

The default budgets are too big to send past in a test, so start the intake server with small ones and tell the suite what they are, for example `TELLTALE_MAX_EVENTS_PER_DAY=20` and `TELLTALE_MAX_FEEDBACK_PER_DAY=10`, then `--max-events-per-day 20 --max-feedback-per-day 10`. Both must be below 50. These tests run last, because they use up the server's day: run the suite against a fresh server process each time.

## Testing the signed-out share

Signed-out callers share a fifth of each daily budget and never use the rest (SPEC 3.1, 6). The test for it sends a few dozen requests: 4xx errors as a signed-out caller, then, when intake is open, notes and new browser error codes. It then checks that the signed-out errors stopped at their share and that a signed-in caller's error, note and new code are still stored. It runs only with `--flood-ok`, `--intake` and both budget options below 50, because it is meant for a throwaway server, never a live app. It runs before the budget tests, which use up the rest of the server's day.

## Files

- `fixtures.json` holds the test records. Its timestamps are relative, such as `-2h`.
- `suite/seed.py` inserts the records into each kind of database. You can also use it by itself.
- `suite/schemas.py` checks answers against the OpenAPI file.
- `tests/integration/` runs the suite against the implementations in this repo.

## Testing the implementations in this repo

`tests/integration/` runs the suite against these servers:

- the Python standalone API, on SQLite, on Postgres and on MySQL
- the Python package installed in an app (`tests/integration/intake_app.py`), on SQLite, for the intake tests in each of the three setups
- the same app on two host layouts, for the whole suite with intake closed (`TT_HOST`): a catch-all route that serves a single-page app for any GET, and a site mounted at the root with static files. On both, a POST to a path the app does not have gets the app's 405, not a 404, so the suite checks that a caller without access gets that same 405
- the Node package (`node/test/serve.js`), on MySQL, with the intake tests in each of the three setups
- a copy of the Python API that adds a `text` key to feedback on purpose (`tests/integration/leaky_app.py`), to prove the suite catches the leak

These tests only run when `RUN_INTEGRATION_TESTS=true` and `TELLTALE_TEST_PG_URL` and `TELLTALE_TEST_MYSQL_URL` are set. The script at the repo root starts both databases in Docker and sets these for you, and sets `TT_FLOOD_OK=1`, since its servers are throwaway ones:

```bash
scripts/test-integration.sh conformance
```

The Postgres and MySQL runs each make their own database, named after the one in the URL with `_conformance` added, and drop it afterwards.
