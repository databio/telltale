# telltale for Node

This package adds telltale to an Express app. It records server errors, failed requests, dead ends, slow requests and feedback into telltale's own tables in MySQL, and it serves the telltale API and console so you can read what was recorded. It needs Node 22 or newer, and its one dependency is `mysql2`. You copy it into an app with `scripts/vendor.sh node`.

See the [Node package documentation](https://docs.databio.org/telltale/reference/node/) ([docs/reference/node.md](../docs/reference/node.md)) for complete details.

## Testing

You can run the unit tests without a database. They use the shared test cases in `../spec/*.json`. From the repo root, run them like this:

```bash
cd node && npm ci && npm test
```

The integration tests in `test/integration/` run the store and the API on a real MySQL, and check the API's answers against `../spec/openapi.yaml` and `../spec/data-model.schema.json`. They run only when `RUN_INTEGRATION_TESTS=true` and `TELLTALE_TEST_MYSQL_URL` are set. The script at the repo root starts MySQL in Docker and sets these for you, so you can just run:

```bash
scripts/test-integration.sh node
```

The conformance suite in `spec/conformance/` checks the shared API contract against `test/serve.js`, an Express app with telltale installed at `/api/v1`. That app reads `TELLTALE_DB_URL`, `TELLTALE_APP`, `TELLTALE_READ_KEY`, `TELLTALE_ADMIN_KEY` and `PORT`.
