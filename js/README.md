# telltale client core

This folder holds the JavaScript side of telltale. `telltale-core.js` reports errors to your app's backend and sends feedback notes, on any JavaScript platform: browsers, React Native and workers. It has no dependencies, uses no `window`, `document` or storage, and has no UI. `telltale-client.js` is a client for the telltale API, for building your own admin views. You copy both into an app with `scripts/vendor.sh js`.

See the [client core documentation](https://docs.databio.org/telltale/reference/client/) ([docs/reference/client.md](../docs/reference/client.md)) and the [API client documentation](https://docs.databio.org/telltale/reference/api/#the-javascript-api-client) for complete details.

## Testing

The tests run in vitest, in Node, because the core needs no browser. They share `../spec/scrub_cases.json` with the Python and Node packages. From the repo root, run them like this:

```bash
cd js && npm ci && npm test
```

`test/no-browser.test.js` runs the core with no browser globals and no `URL`, as React Native would. The console's tests are in `console/`, not here.

The repo's integration tests also run the core on Hermes, React Native's JavaScript engine. To run only that, use the script below. It replays the shared scrub cases and sends one report and one note, all without a browser, Node or `URL`. By default it gets Hermes from npm inside a throwaway Docker container; set `HERMES` to use a hermes binary you already have:

```bash
test/hermes/run.sh
HERMES=/path/to/hermes test/hermes/run.sh
```
