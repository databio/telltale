---
description: What changed in each telltale release.
---

# Changelog

This project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) and [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) format. All telltale packages (Python, Node, browser, command line, reviewer) share one version number and are released together.

## [0.2.0] - 2026-12-24

The API is still version 3 and the database schema version 5, so there is nothing to migrate.

### Added
- `GET /events` lists single stored events by time and kind (Python). The conformance suite does not test it
- `telltale events` prints them, or adds them up by client, address or route with `--by`, and says when events are missing because of a cap
- `TELLTALE_MAX_EVENTS_PER_CALLER_DAY` sets how many events one caller may store a day (Python). The default stays 500

### Changed
- A client that telltale does not know keeps the name and version its User-Agent starts with, such as `okhttp/4.9.1`. Its type is still `unknown`. A name that holds an address, an email or a key is not kept

## [0.1.0] - 2026-12-23

First public release. The API is version 3 and the database schema is version 5.

### Added
- Python package for FastAPI: capture, a store for Postgres, MySQL and SQLite, and the telltale API
- Node package for Express: capture, a MySQL store and the same API
- Client core for browsers and React Native, which reports errors and sends feedback, and a JavaScript API client. `examples/` has setups to copy
- The console, a web page for reading problems, feedback, suggested fixes and usage over time. It runs on its own or inside an app's own pages
- Feedback from signed-in people, from agents over the API, and from an MCP tool, with replies the sender can read (Python)
- Daily budgets and rate limits on everything a caller can make telltale store
- The `telltale` command and a Python API client
- The reviewer, which groups related problems and feedback and drafts GitHub issues for a person to file
- The spec, the data model, the OpenAPI file and a conformance suite for any implementation of the API
- `sim/`, a tool that sends made-up traffic to an app to try out an integration
- `scripts/vendor.sh`, which copies a package into an app and records a hash of what was copied
