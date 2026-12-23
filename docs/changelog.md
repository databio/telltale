---
description: What changed in each telltale release.
---

# Changelog

This project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) and [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) format. All telltale packages (Python, Node, browser, command line, reviewer) share one version number and are released together.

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
