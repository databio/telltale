#!/usr/bin/env bash
# Set telltale's one shared version number everywhere it is written, and refresh the lock files.
#
#   scripts/bump-version.sh 0.6.0
#
# Then add the release to docs/changelog.md, commit, and tag the commit vX.Y.Z. Needs uv, npm and GNU sed.
set -euo pipefail
new="${1:-}"
[[ "$new" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-a-z0-9.]*)$ ]] || { echo "usage: $0 X.Y.Z" >&2; exit 2; }
cd "$(dirname "${BASH_SOURCE[0]}")/.."

# set_version FILE SED-PATTERN-BEFORE-THE-NUMBER: change the first match, and fail when there is none
set_version() {
    grep -qE "$2\"?'?[0-9]" "$1" || { echo "no version found in $1" >&2; exit 1; }
    sed -i -E "0,/($2[\"'])[^\"']+/s//\\1$new/" "$1"
}
set_version python/pyproject.toml '^version = '
set_version spec/conformance/pyproject.toml '^version = '
set_version python/telltale/__init__.py '^__version__ = '
set_version node/telltale/readapi.js '^const TELLTALE_VERSION = '
for package in node js console; do
    set_version "$package/package.json" '^  "version": '
    (cd "$package" && npm install --package-lock-only --ignore-scripts --silent)
done
for project in python spec/conformance; do
    (cd "$project" && uv lock --quiet)
done
echo "version $new"
git --no-pager diff --stat
