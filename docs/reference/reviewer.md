---
description: The reviewer's commands, settings, checks and output.
---

# Reviewer

The reviewer reads each app's telltale data, asks Claude to propose fixes, checks the draft issue text for private details, and adds each proposal to that app's review queue. A person then reads the queue in the app's console, or with the `telltale` command, and decides what to do.

The reviewer never creates a GitHub issue. Turning a proposal into an issue is a button a person presses in the console.

It needs Python 3.11 or newer, `uv`, and the `claude` command line.

[How to run the reviewer](../how-to/run-the-reviewer.md) walks through setting it up. This page lists its commands and settings.

## Commands

A run has four steps: collect, analyze, gate, publish. `run` does all four.

```bash
telltale review run                 # all four steps, as a dry run
telltale review run --post          # the same, then POST /proposals to each app's API
telltale review run --post --json   # also print one JSON summary line at the end
telltale review collect [--since ISO]
telltale review analyze [--run-id ID]
telltale review gate [--run-id ID]
telltale review publish [--run-id ID] [--post]
```

The single steps work on the latest run unless you pass `--run-id`. Pass `--config` on every call. Without it the reviewer has no apps to read.

A dry run writes the request bodies to `out/<run-id>/post/*.json` and `proposals.json`. It sends nothing and does not move the cursor. `--post` sends each proposal with the app's admin key, then moves the cursor, so the next run starts where this one ended.

The `--json` line has these fields: `ok`, `posted`, `proposals`, `public_safe`, `queued`, `errors`, `run` and `consoles`.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | The run finished with no errors. |
| 1 | A step reported errors. |
| 2 | The run failed. |

## Config

`reviewer.toml` has top-level settings, one `[[sources]]` entry per app, and optional `[apps.<name>]` tables.

Top-level settings:

| Setting | Default | What it does |
|---|---|---|
| `model` | `sonnet` | The model the `claude` command uses. |
| `claude_bin` | `claude` | The `claude` command. |
| `api_model` | `claude-sonnet-4-5` | The model for the SDK fallback. |
| `state_dir` | `~/.local/state/telltale-review` | Where state and output go. |
| `lookback_days` | `7` | How far back the first run looks. |
| `top_groups` | `30` | Most groups read per app. |
| `detail_groups` | `10` | Groups whose detail is read. |
| `samples_per_group` | `5` | Sample events kept per group. |
| `max_feedback` | `50` | Most feedback notes read per app. |
| `llm_timeout` | `300` | Seconds to wait for one model call. |
| `llm_gate` | `true` | Run the model check in the gate. |
| `internal_hosts` | `[]` | Host names that must never appear in issue text for a public repo. |
| `key_prefixes` | `[]` | Your apps' own API key prefixes, such as `"myk_"`. They must never appear in issue text. |

Each `[[sources]]` entry:

| Setting | What it does |
|---|---|
| `app` | The app's telltale name. Required. |
| `base_url` | The app's telltale API. Required. |
| `read_key_env` | The variable that holds the read key. |
| `admin_key_env` | The variable that holds the admin key. |
| `console_url` | Where a person reviews the queue. Defaults to `{base_url}/admin/`, which an app serves only with `TELLTALE_CONSOLE=true`, so set it to the admin page that shows your console. |

Each `[apps.<name>]` table:

| Setting | What it does |
|---|---|
| `repo` | The GitHub repo as `owner/name`. |
| `repo_private` | Whether the repo is private. |
| `private_data` | Whether the app holds private data. |
| `public_hosts` | Hosts that may appear in a public issue. |
| `repo_map` | A short text saying where things live in the repo, for the analyzer. |

Repo visibility and private data normally come from each app's `GET /meta`. A value in `[apps.<name>]` wins over it. An app that says nothing is treated as the strictest case: a public repo with private data.

## What it reads

The reviewer talks to each app only through the API, using the `telltale.client` library. It reads `/meta`, `/summary`, `/queue`, `/groups`, one group's detail, and `/feedback`. It never reads raw feedback text, and it drops a maintainer's `reply` to the sender, which often greets them by name.

Open proposals from `/queue` are shown to the analyzer so it does not repeat them.

API keys are only sent to `https` URLs, or to localhost.

## What gets posted

Each proposal is sent with `POST /proposals`. It carries `title`, `kind`, `severity`, `summary`, `suggested_fix`, `evidence`, `issue_title`, `issue_body`, `public_safe`, `gate_reasons`, `run_id` and `dedupe_key`.

The `dedupe_key` is a sha1 of the app plus the sorted evidence fingerprints and feedback ids. The API treats a repeat of the same key as an update. The same evidence on the next run updates the same queue item and raises its `seen_count`, so the queue holds one item for it. Items a person already issued or dismissed are not reopened.

Every proposal is posted. The gate only sets a flag.

## The gate

The gate checks the draft issue text and sets `public_safe` and `gate_reasons`. Which checks run depends on whether the app's repo is public.

**Public repo.** The strict gate runs. First come fixed checks. A draft is flagged when:

- the app has `private_data`, or the proposal is `security_sensitive`
- the scrubber changes the text
- it names an internal host, an IP address or a file path
- it contains a stack trace, a uuid, a long hex string or a long number
- it uses security wording
- it has a URL outside github.com and `public_hosts`
- it has an @mention, a `#123` reference or an image
- it quotes feedback, or copies a run of 8 or more words from it
- it contains an id or a fingerprint from the evidence

If the fixed checks find nothing, a separate model check runs (`telltale/review/prompts/gate.md`). It must answer exactly `{"safe": true, "reasons": []}`. Anything else, including a failed call, means not safe.

**Private repo.** Only scrub-level checks run: emails, ids, tokens, IPs, paths, internal hosts, values copied from the evidence, and fingerprints. For an app with `private_data`, the gate also flags block quotes, quoted strings and any run of 4 or more words copied from feedback. Rules cannot detect paraphrased user text, so the analyzer prompt forbids it.

In the console, `public_safe: false` on a public repo asks for a confirmation before the GitHub page opens.

## The model

The reviewer calls `claude -p --output-format json --tools ""`. The model gets no tools and no session is saved. Each call runs in a new, empty, private temp folder that is removed afterwards.

The analyzer's output is checked against the proposal schema and retried once. Evidence ids that are not in the digest are dropped.

If `claude` fails and `ANTHROPIC_API_KEY` is set, the reviewer uses the `anthropic` SDK instead. Install it with the `review` extra: `uv sync --extra review` in `python/`.

## State and output

State and output live outside the repo, in `~/.local/state/telltale-review/`:

- `state.json` holds the cursors.
- `out/<run-id>/` holds each run's files: `digest.json`, `analysis.json`, `proposals.json`, `publish_result.json` and `post/`.

The state folder and each run folder are created with mode 0700, so only you can read them.

Text is scrubbed with the same rules the apps use: `telltale.scrub`.

## Tests

```bash
cd python && uv run --extra test pytest tests/review
```

The tests use a fake API server with the real `telltale.client`, and a fake `claude`. They need no network and no real model.
