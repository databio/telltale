#!/usr/bin/env bash
# Run every integration test in the repo against one throwaway Postgres and one throwaway MySQL,
# then remove them.
#
#   scripts/test-integration.sh              # everything
#   scripts/test-integration.sh python node  # only these parts
#
# Parts: python, node, cli, conformance, e2e, hermes. Needs docker, uv, node and the network (run `npm ci` in node/ and js/ first).
# Safe to run several at once (scripts/services.sh picks its own ports and names).
set -euo pipefail
SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$SCRIPTS/.."

export TELLTALE_TEST_RUN_ID="$$"
trap '"$SCRIPTS/services.sh" stop' EXIT INT TERM
urls="$("$SCRIPTS/services.sh" start)"
export $urls
export RUN_INTEGRATION_TESTS=true

parts=("$@")
[ ${#parts[@]} -gt 0 ] || parts=(python node cli conformance e2e hermes)

run() {
    echo
    echo "=== $1 ==="
    shift
    (cd "$ROOT/$1" && shift && "$@")
}

for part in "${parts[@]}"; do
    case "$part" in
        python)      run "python: store on Postgres and MySQL" python uv run --extra test pytest tests/integration/test_store_servers.py tests/integration/test_images_servers.py tests/integration/test_rows_only_login.py ;;
        node)        run "node: store and API on MySQL" node npm run --silent test:integration ;;
        cli)         run "cli: the command against a real API" python uv run --extra test pytest tests/integration/test_end_to_end.py ;;
        # TT_FLOOD_OK: these servers are throwaway ones, so the suite may flood them (never set it against a live app)
        conformance) TT_FLOOD_OK=1 run "conformance: the API contract against both servers" spec/conformance uv run pytest tests/integration ;;
        e2e)         run "e2e: app to proposal, whole system" python uv run --extra test pytest tests/integration/test_whole_system.py ;;
        hermes)      run "hermes: the browser client on React Native's JavaScript engine" js npm run --silent test:hermes ;;
        *) echo "unknown part: $part (python, node, cli, conformance, e2e, hermes)" >&2; exit 2 ;;
    esac
done
echo
echo "integration tests passed"
