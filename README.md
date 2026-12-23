# telltale

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="logo/telltale_lockup_ondark.svg">
  <img src="logo/telltale_lockup_onlight.svg" alt="telltale" height="56">
</picture>

telltale records what goes wrong when people and AI agents use a web app, and it collects their feedback. It runs inside the app's own backend (FastAPI or Express) and keeps errors, dead ends, slow requests and feedback notes in its own tables in the app's database. An optional reviewer reads the problems and the feedback together and drafts GitHub issues, which a person files from the console. You copy telltale into your app with [scripts/vendor.sh](scripts/vendor.sh) instead of installing it from PyPI or npm.

See the [telltale documentation](https://docs.databio.org/telltale/) for complete details. To add telltale to an app, start with the [getting-started tutorial](docs/getting-started.md).

## Trying the console with sample data

If you just want to see what telltale collects, you can run the console without an app. This script starts the telltale API on a throwaway SQLite file filled with sample problems, feedback and suggested fixes. It needs `uv`. Run it from the repo root like this:

```bash
console/dev/serve.sh
```

It prints the console's address and two keys. Open the address and enter the admin key to look around. Everything you change is gone when you stop the script.

## Components

- [python](python/): the FastAPI capture package, the SQL store and the telltale API, plus the `telltale` command, its Python API client and the reviewer.
- [node](node/): the Express capture package and its MySQL store.
- [js](js/): the client core, which reports errors and sends feedback from any JavaScript app, and a JavaScript API client.
- [console](console/): the admin console, a small web page the telltale API serves.
- [examples](examples/): client setups to copy into an app, for React web, React Native and pages without React.
- [spec](spec/): the API and data model, and a conformance suite that tests any implementation from the outside.
- [sim](sim/): a tool that sends made-up traffic to an app, so you can try out an integration.
- [docs](docs/): the documentation site's pages.

## Testing

You can run the unit tests without a database. Each package has its own tests, so run them from inside each package folder:

```bash
cd python && uv run --extra test pytest
cd sim && uv run --project ../python --extra test pytest tests
cd node && npm ci && npm test
cd js && npm ci && npm test
cd console && npm ci && npm test
```

The integration tests check the whole system against a real Postgres and a real MySQL. One script starts both databases in throwaway Docker containers, runs the tests, and removes the containers afterward. It needs `docker`, `uv` and `node`, and you have to run `npm ci` in `node/` and in `js/` once first. Run it from the repo root like this:

```bash
scripts/test-integration.sh
```

You can also run only some parts, by naming them. The parts are `python`, `node`, `cli`, `conformance`, `e2e` and `hermes`:

```bash
scripts/test-integration.sh python node
```

The `hermes` part runs the client core on Hermes, the JavaScript engine of React Native, in a Docker container.

## Development

To work on the console, run `console/dev/serve.sh` as above. It serves the files in `console/` as they are, so you can edit one and reload the page to see your change.

CI checks the Python code with ruff. The version is pinned in `python/pyproject.toml`, so run that one before you push:

```bash
cd python && uv run ruff check .. && uv run ruff format --check ..
```

## Releasing

All packages share one version number and are released together. The history is in [docs/changelog.md](docs/changelog.md). To make a release, set the version everywhere and refresh the lock files with one command:

```bash
scripts/bump-version.sh X.Y.Z
```

Add the release to the changelog and tag the commit `vX.Y.Z`.
