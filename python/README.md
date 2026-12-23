# telltale for Python

This package adds telltale to a FastAPI app. It records server errors, failed requests, dead ends, slow requests and feedback into telltale's own tables in Postgres, MySQL or SQLite, and it serves the telltale API and console so you can read what was recorded. The same package holds the `telltale` command, its Python API client, and the reviewer that drafts fixes from those records. You copy it into an app with `scripts/vendor.sh python`.

See the [Python package documentation](https://docs.databio.org/telltale/reference/python/) ([docs/reference/python.md](../docs/reference/python.md)) for complete details.

## Testing

You can run the unit tests without a database server, because they use SQLite. From the repo root, run them like this:

```bash
cd python && uv run --extra test pytest
```

This also runs the tests for the command and the reviewer, in `tests/client/` and `tests/review/`.

The integration tests in `tests/integration/` run the store on a real Postgres and a real MySQL, the command against a real API, and the whole system from app to linked issue. They run only when `RUN_INTEGRATION_TESTS=true`, `TELLTALE_TEST_PG_URL` and `TELLTALE_TEST_MYSQL_URL` are set. The script at the repo root starts both databases in Docker and sets these for you, so you can just run:

```bash
scripts/test-integration.sh python
```

The conformance suite in `spec/conformance/` checks the API's shapes and rules.
