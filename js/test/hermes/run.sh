#!/usr/bin/env bash
# Run the client core on Hermes, React Native's JavaScript engine.
# usage: js/test/hermes/run.sh                      (Hermes from npm, inside a throwaway Docker container)
#        HERMES=/path/to/hermes js/test/hermes/run.sh  (a hermes binary you already have)
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="$(mktemp -d)"; trap 'rm -rf "$out"' EXIT
(cd "$here/../.." && npx esbuild "$here/entry.js" --bundle --format=iife --log-level=warning --outfile="$out/bundle.js")
if [ -n "${HERMES:-}" ]; then
  "$HERMES" "$out/bundle.js"
else
  # hermes-engine-cli is the last command-line Hermes on npm; the container keeps its binary off the host
  docker run --rm -v "$out":/b:ro node:22-bookworm-slim sh -c \
    'cd /tmp && npm pack -q hermes-engine-cli@0.12.0 >/dev/null 2>&1 && tar xzf hermes-engine-cli-0.12.0.tgz && ./package/linux64-bin/hermes /b/bundle.js'
fi
