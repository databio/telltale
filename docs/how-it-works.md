---
description: How telltale records requests, groups repeats, labels clients, protects private data, and checks the reviewer's drafts.
---

# How it works

telltale is middleware in your app's backend. On the way out of each request it notes what happened, puts a record in an in-memory buffer, and a background task writes the buffer to the database every few seconds. The database is never on the path of a response, so a slow or missing database cannot slow your app. If the buffer fills up, telltale drops records and counts how many it dropped; `GET /health` reports that count. In our tests it added under half a millisecond per request.

## What gets recorded

Every response of 400 or above becomes an *event*, and so does every unhandled exception. A request whose answer takes longer than `TELLTALE_SLOW_MS` to start becomes a slow event; the clock stops when the status and headers go out, so a stream is not slow for being long. The client core adds the errors the app reports from the page or phone: JavaScript errors, render crashes and failed fetch calls.

telltale sees requests coming in, not the calls your app makes to other services. Wrap those calls with `tt.upstream(...)`: a failed one becomes an `upstream_error`, and a slow request's event says how much of its time went to other services and which call was slowest.

Much of what reaches a public site is scanners and crawlers asking for `robots.txt`, `wp-login.php` or `.env`. A 4xx like that, from a signed-out caller on a path no real route matches, is counted, but writes no event and is not an error.

Some failures look like success to the server. A search that finds nothing returns 200, but whoever sent it got nothing. telltale calls this a *dead end*. It cannot spot one by itself, so your code reports it with `tt.dead_end(...)` where it happens. Agents send queries a form would never produce, so dead ends are often where they get stuck.

Alongside events, telltale counts every request per minute by route pattern, surface and client type. These *rollups* give each error count a baseline: twelve errors on an endpoint that handled forty requests is a different problem than twelve out of forty thousand.

## Grouping

Events that share a kind, status code, route pattern, exception type and top stack frame get the same *fingerprint*. All events with one fingerprint form a *group*, so a thousand copies of one bug show up as one line with a count. A request that failed before any route ran, for example in a sign-in check, is filed under the route it was headed for, marked "failed before reaching this route's code". A request to a path that matches no route at all is filed under `<unmatched>`, keeping only its first path segment, so an agent guessing at `/api/v2/...` many times makes one group. telltale keeps at most 60 events per fingerprint per minute, caps how many it stores each day, and counts the rest (see [Volume caps](reference/api.md#volume-caps)).

When someone marks a group resolved and a new event arrives for it, the group goes back to `new` and is flagged as a regression.

## Client types

Each request gets one client type. The rules run in order, and the first match wins:

1. The app's own `classify_hook`, if it has one.
2. An `X-Telltale-Client` or `X-Client-Name` header. The client core sends one: `web` from your own web app, which is recorded as `browser`, or your app's own name from a phone app, which is recorded as an own client.
3. A User-Agent starting with a prefix from `TELLTALE_OWN_CLIENTS`: `own_client`.
4. A request on the MCP path, named from the MCP handshake: `agent`.
5. A known AI user agent, such as `Claude-User`, `claude-code`, `ChatGPT-User` or `cursor`: `agent`.
6. A known crawler, such as `Googlebot` or `GPTBot`: `crawler`.
7. A generic HTTP library, such as `python-requests` or `curl`: `script`.
8. A browser User-Agent: `browser`.
9. Anything else: `unknown`, with the name and version its User-Agent starts with, such as `okhttp/4.9.1`.

Rule 7 catches many agents. An agent that calls your API through an ordinary HTTP library looks like any other script from its headers. Your app often knows better, from the API key it issued, and that is why the hook runs first. See [How to label your agents](how-to/label-agents.md).

Rule 9 keeps only the first word of the User-Agent, and only when it looks like the name of a program. A word that holds an address, an email or a key is not stored, and neither is the rest of the User-Agent.

## What telltale never stores

telltale stores route patterns such as `/projects/{id}`, never the real path. It never stores request or response bodies, query values, `Authorization` or `Cookie` headers, or any header that looks like a token. For a failed validation it keeps the names of the fields that failed, never their values.

Caller addresses and user ids are hashed with a key that changes every day. You can count how many people hit a bug today, but you cannot follow one person from one day to the next.

Any text telltale keeps, such as an error message or a feedback note, is scrubbed first. Emails, tokens, JWTs, IP addresses, phone numbers, file paths and long ids become placeholders like `[email]` and `[id]`. The scrubber knows common key prefixes such as `ghp_` and `sk-`, but it cannot know the shape of keys your own app makes up; add those with `TELLTALE_EXTRA_SCRUB_PATTERNS`. A feedback note is stored only in its scrubbed form. An app that sets `TELLTALE_PRIVATE_DATA=true` keeps no error or dead-end messages at all.

When a signed-in person sends feedback, the app's `sender_hook` can attach their name and email so an admin can write back. That contact is shown only to admins signed in as people. Anything that reads the API with a key, including the reviewer and the `telltale` command, gets the note without the sender.

Feedback is the one place a hash does not change from day to day. A signed-in sender's note also keeps a sender key, so the app can show that person the notes they sent and any reply (see [How to show senders their own notes](how-to/sender-notes.md)). The note already names its sender in its contact, so the key adds nothing about who sent it, and no API answer returns it.

## The reviewer's check

The reviewer drafts GitHub issues from telltale's data, and a draft for a public repo could leak something the scrubber missed. Every draft goes through a check before it reaches the queue.

For a public repo, a fixed set of rules flags a draft that could leak something, such as an internal host, a stack trace, or words copied from feedback; the [reviewer reference](reference/reviewer.md#the-gate) lists them all. If no rule fires, a second model call must still answer that the draft is safe. For a private repo, only the scrub-level rules run.

Rules cannot catch user text that has been reworded, so the reviewer's prompt tells the model never to paraphrase what users wrote. The check only sets a flag. Every draft still lands in the queue, and the console shows the reasons before anyone files it.

The reviewer never talks to GitHub. It runs `claude -p` with no tools, in an empty temporary folder that is deleted after each call.

## Why the data stays in each app

telltale could have been one shared service that every app sends its records to. That would be one more thing to run, and private data from some apps would leave those apps. So each app keeps telltale's tables in its own database: a `telltale` schema on Postgres, or `telltale_*` tables on MySQL and SQLite.

## Why you copy it in

telltale is copied into each app's repo with `scripts/vendor.sh`. There is no package to publish or pin, and the code that records your traffic sits in your own repo where you can read it. `VENDORED_FROM` records a hash of what was copied. The copy is never edited by hand; changes go into telltale itself and are copied again.
