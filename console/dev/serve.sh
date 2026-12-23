#!/usr/bin/env bash
# Console development: run the real telltale API (python/) on a throwaway SQLite file filled with the
# conformance fixtures, and serve this folder's console at /admin/. Edit a console file, reload the page.
# usage: console/dev/serve.sh [port]     (default 18830; needs uv)
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
port="${1:-18830}"
db="$(mktemp -d)/telltale-dev.sqlite"
trap 'rm -rf "$(dirname "$db")"' EXIT
# Local-only keys (the server binds to 127.0.0.1). Set your own in the environment if you like.
export TELLTALE_READ_KEY="${TELLTALE_READ_KEY:-dev-read-key-0123456789}"
export TELLTALE_ADMIN_KEY="${TELLTALE_ADMIN_KEY:-dev-admin-key-0123456789}"
cd "$root/python"
# seed.py creates the tables (spec/sql/sqlite.sql) and inserts spec/conformance/fixtures.json for two apps
uv run python -c 'import sys; sys.path.insert(0, sys.argv[1]); from seed import seed; seed(sys.argv[2], "sqlite", "demo", "other")' \
  "$root/spec/conformance/suite" "sqlite:///$db"
echo "console:   http://127.0.0.1:$port/admin/"
echo "read key:  $TELLTALE_READ_KEY"
echo "admin key: $TELLTALE_ADMIN_KEY"
uv run --extra server telltale serve --db "sqlite:///$db" --app demo --app other --repo example/demo --port "$port"
