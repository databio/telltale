---
description: The telltale command and the Python API client, which read and triage an app's telltale data from outside the app.
---

# Command line

The `telltale` command and the `telltale.client` Python library read and update a telltale API from outside the app: what went wrong, what feedback came in, and which fixes are proposed. Both come with the telltale Python package, whose only required dependency is `httpx`. It needs Python 3.11 or newer.

The same command also runs the API on its own (`telltale serve`, which needs the `server` extra) and the [reviewer](reviewer.md) (`telltale review`).

The API is described in [spec/SPEC.md](https://github.com/databio/telltale/blob/main/spec/SPEC.md) and `spec/openapi.yaml`.

## Set it up

1. Install the command from a checkout of the telltale repo.

   ```bash
   uv tool install ./python
   ```

   Or run it in place, without installing:

   ```bash
   cd python
   uv run telltale --help
   ```

2. Put your key in an environment variable. A read key is enough to look. Actions need the admin key.

   ```bash
   export MYAPP_TELLTALE_KEY=...
   ```

3. Save the app's API as a remote. You give it a name, the API's URL, and the name of the variable that holds the key.

   ```bash
   telltale remote add myapp https://myapp.example.org/api/_telltale MYAPP_TELLTALE_KEY
   ```

4. Look at what needs attention.

   ```bash
   telltale queue
   ```

## Remotes

Remotes are saved in `~/.config/telltale/config.toml`, or under `$XDG_CONFIG_HOME` if that is set. The file stores the name of the environment variable, never the key itself.

```bash
telltale remote list
telltale remote remove myapp
```

With one saved remote, the command uses it. With several, pick one with `-r NAME` or set `TELLTALE_REMOTE`.

For a one-off call, skip the remote and pass `--url URL --key-env VAR`.

`--app NAME` is needed only when the API serves several apps.

A key is only sent over `https`. With a key, a URL that is not `https` is refused before any request is made. The command prints the reason and exits 1. A server on this computer is allowed over plain `http`: `http://localhost`, `http://127.0.0.1` and `http://[::1]`.

## Commands

Reading:

```bash
telltale meta                  # versions, apps, repos
telltale health
telltale summary [--since ISO]
telltale queue [--status open]
telltale groups [--status new] [--kind server_error]
telltale group FINGERPRINT
telltale events [--kind slow_request] [--since ISO] [--until ISO] [--by client|address|route]
telltale feedback [--status new]
telltale proposals [--status new] [--kind bug]
telltale proposal ID
```

The list commands also take `--since ISO`, `--limit N` and `--offset N`. Every read command takes `--json` to print the raw answer.

### Who sent the slow requests

`telltale events` lists stored events, newest first, with the time, route, client, address and the names of the query parameters. With `--by` it adds them up instead, one line per client, address or route, most seconds first.

```bash
# who made the slow requests between 15:20 and 15:50 (leave out --by to see each request)
telltale events --kind slow_request --since 2026-12-24T15:20Z --until 2026-12-24T15:50Z --by address

# the 10 clients that took the most time today
telltale events --kind slow_request --since $(date -u +%F) --by client --limit 10
```

- Times are UTC, and an event's time is when its request ended.
- `address` is the caller's hash: of the network address, or of the user id for someone signed in. It changes every day at 00:00 UTC, so a caller seen on two days has two. Use `--by client` when a crawler keeps changing its address, and `--by address` for one busy caller.
- `seconds` and `longest` count slow requests only, or the kind you name with `--kind`. A request that was both slow and failed is two events, and this way its time counts once.
- With `--by`, `--limit` cuts the lines printed, not the events added up. Requests to the MCP path are left out unless they are tool calls, as in [usage](api.md#usage-over-time).
- A note below the table says when events are missing because of the [volume caps](api.md#volume-caps) or because the database did not take them. The counts come from the app's running process, so they start at zero after a restart, and `telltale serve` always says zero.

The app needs the Python package, version 0.2.0 or newer. The Node package does not list events.

Acting, which needs the admin key:

```bash
telltale resolve FINGERPRINT       # group -> resolved
telltale ignore FINGERPRINT        # group -> ignored
telltale dismiss feedback ID
telltale dismiss proposal ID
telltale accept ID                 # proposal -> accepted
telltale issue ID [--open] [--repo owner/name] [--yes]
telltale link ID https://github.com/example-org/myapp/issues/12
```

Exit codes:

| Code | Meaning |
|---|---|
| 0 | It worked. |
| 1 | The API or the network failed. The message names 403, 404 and 422. A wrong or missing key gets 404, like a wrong URL. |
| 2 | The command line was wrong. |

## Opening a GitHub issue

telltale never creates an issue. You do it in three steps.

1. Run `telltale issue ID`. It prints a link to GitHub's new-issue form with the proposal's draft title and body filled in and the label `telltale` set. The repo comes from the API's `meta`. Add `--open` to open the link in your browser.
2. Read the draft and press Submit on GitHub.
3. Run `telltale link ID <issue URL>`. This marks the proposal `issued`, along with the groups and feedback it cites.

The body ends with `<!-- telltale:id=<id> -->`. A long body is trimmed to keep the link under about 8000 characters.

If the repo is public and the draft is not marked `public_safe`, `issue` shows the reasons and refuses. Repeat it with `--yes` once you have read them.

## The Python library

```python
from telltale.client import Client, github_issue_url

c = Client("https://myapp.example.org/api/_telltale", key)

open_items = c.queue()
groups = c.groups.list(status="new")
proposal = c.proposals.get(open_items[0]["id"])
c.proposals.patch(proposal["id"], status="accepted")
```

`Client(base_url, key=None, timeout=10)` makes no request until you call a method. Every method returns the decoded JSON.

| Method | Arguments |
|---|---|
| `c.meta()` | |
| `c.health(app=None)` | |
| `c.summary(app=None, since=None)` | |
| `c.usage(app=None, ...)` | `since`, `until`, `bucket`, `by`, `tz`, `background` |
| `c.events(app=None, ...)` | `since`, `until`, `kind`, `limit`, `offset` |
| `c.queue(status="open", app=None, since=None, limit=None, offset=None)` | |
| `c.groups.list(...)` | `app`, `since`, `status`, `kind`, `limit`, `offset` |
| `c.groups.get(fingerprint, app=None)` | |
| `c.groups.patch(fingerprint, app=None, ...)` | `status`, `external_ref`, `note` |
| `c.feedback.list(...)` | `app`, `since`, `status`, `limit`, `offset` |
| `c.feedback.get(id, app=None)` | |
| `c.feedback.patch(id, app=None, ...)` | `status`, `external_ref`, `note` |
| `c.proposals.list(...)` | `app`, `since`, `status`, `kind`, `limit`, `offset` |
| `c.proposals.get(id, app=None)` | |
| `c.proposals.patch(id, app=None, ...)` | `status`, `external_ref`, `note`, `issue_title`, `issue_body` |
| `c.proposals.create(proposal, app=None)` | A dict of proposal fields. It updates the proposal with the same `app` and `dedupe_key` if there is one. |

`github_issue_url(repo, title, body, proposal_id)` returns the prefilled new-issue link as a string.

Errors are all `ApiError`, which has the HTTP status in `.status`. The status is `None` when the API could not be reached. The subclasses:

| Error | Status |
|---|---|
| `ForbiddenError` | 403 |
| `NotFoundError` | 404: no such item, or a wrong or missing key (the API answers both the same) |
| `ValidationError` | 422 or 400 |

`Client(url, key)` raises `ApiError` when a key is given and `url` is neither `https` nor on this computer.

`Client(..., transport=)` takes an httpx transport, for tests.

## Tests

The unit tests are in `python/tests/client/` and need no server:

```bash
cd python && uv run --extra test pytest tests/client
```

The integration test `python/tests/integration/test_end_to_end.py` runs the command against a real telltale API. It only runs when `RUN_INTEGRATION_TESTS=true`. The script at the repo root sets that:

```bash
scripts/test-integration.sh cli
```
