#!/usr/bin/env bash
# Copy a telltale package into a host app, byte for byte, and record where it came from.
# usage: vendor.sh python|js|node <dest>
# python and node also get the whole admin console at <dest>/telltale/console/, where the API serves it at {base}/admin/.
# python leaves out the command, the API client and the reviewer (cli.py, client.py, review/): an app needs none of them.
# js gets the client core (telltale-core.js, telltale-client.js and their types) at <dest>/, and the admin console
# (console.js and the modules it imports, console.css, images.js, TelltaleConsole.jsx and its types) at <dest>/console/.
# console/telltale-client.js is a symlink to js/telltale-client.js; the copies are real files (rsync -L).
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mode="${1:-}"; dest="${2:-}"
[ -n "$mode" ] && [ -n "$dest" ] || { echo "usage: $0 python|js|node <dest>" >&2; exit 2; }
case "$mode" in
  python) src="$root/python/telltale"; out="$dest/telltale" ;;
  js)     src="$root/js";              out="$dest" ;;
  node)   src="$root/node/telltale";   out="$dest/telltale" ;;
  *) echo "unknown mode: $mode" >&2; exit 2 ;;
esac
[ -d "$src" ] || { echo "missing source: $src" >&2; exit 1; }
mkdir -p "$out"
# '/console' keeps --delete away from <dest>/console, which the console copy below fills
EXCL=(--exclude '__pycache__' --exclude 'node_modules' --exclude 'VENDORED_FROM' --exclude 'test' --exclude 'tests'
      --exclude '/console' --exclude 'README.md' --exclude 'package.json' --exclude 'package-lock.json' --exclude 'vitest.config.js'
      --exclude '/cli.py' --exclude '/client.py' --exclude '/review')
rsync -a --delete "${EXCL[@]}" "$src"/ "$out"/
[ -f "$root/console/console.js" ] && [ -f "$root/console/console.css" ] || { echo "missing console/console.js or console.css" >&2; exit 1; }
mkdir -p "$out/console"
if [ "$mode" = js ]; then
  rsync -aL --delete --include 'console.js' --include 'ui.js' --include 'inbox.js' --include 'stats.js' --include 'panels.js' \
    --include 'console.css' --include 'telltale-client.js' \
    --include 'TelltaleConsole.jsx' --include 'TelltaleConsole.d.ts' --include 'images.js' --exclude '*' "$root/console"/ "$out/console"/
else
  rsync -aL --delete --exclude 'dev' --exclude 'test' --exclude 'node_modules' --exclude 'README.md' --exclude '__pycache__' \
    --exclude 'package.json' --exclude 'package-lock.json' --exclude 'vitest.config.js' "$root/console"/ "$out/console"/
fi
# the hash covers every vendored file (package and console), so a changed console is a changed vendor
hash="$(cd "$out" && find . -type f ! -path '*/__pycache__/*' ! -name VENDORED_FROM \
  -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)"
printf 'source: telltale/%s\nmode: %s\nsha256: %s\n' "${src#"$root"/}" "$mode" "$hash" > "$out/VENDORED_FROM"
echo "vendored $mode -> $out (sha256 ${hash:0:12})"
