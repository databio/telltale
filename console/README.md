# telltale console

This folder holds the telltale console, a web page for reading and acting on what telltale recorded. It lists the problems and feedback that came in and the fixes proposed for them, and it lets an admin open a GitHub issue from a proposed fix. It is plain JavaScript and CSS that the browser loads as written, with no build step, and it talks only to the telltale API. Apps mount it on their own admin pages. `telltale serve` serves it at `/admin/`, and an app that installs telltale serves it at `{api_prefix}/_telltale/admin/` only with `TELLTALE_CONSOLE=true`.

See the [console documentation](https://docs.databio.org/telltale/reference/console/) ([docs/reference/console.md](../docs/reference/console.md)) for complete details.

## Running the console

`dev/serve.sh` runs the real Python API from `python/` on a throwaway SQLite file and serves this folder at `/admin/`. It needs `uv`. The file is filled with the conformance fixtures for two apps, `demo` and `other`: problems, feedback, and proposals in every status. From the repo root, start it like this, then open http://127.0.0.1:18830/admin/:

```bash
console/dev/serve.sh
```

To use another port, pass it as the first argument: `console/dev/serve.sh 9000`. The script prints a read key and an admin key for local use; the server listens on 127.0.0.1 only. The API serves this folder as it is, so you can just edit a file and reload the page. Changes you make in the console last until you stop the script.

## Testing

The console's tests run in vitest with jsdom. They check `mountConsole` and the React wrapper `TelltaleConsole` against a fake API. From the repo root, run them like this:

```bash
cd console && npm ci && npm test
```
