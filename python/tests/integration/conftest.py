"""Integration fixtures: the store tests' database is a real Postgres or MySQL server.

scripts/test-integration.sh (repo root) starts the servers and sets RUN_INTEGRATION_TESTS=true,
TELLTALE_TEST_PG_URL and TELLTALE_TEST_MYSQL_URL.
"""

import os

import pytest
import sqlalchemy as sa

from telltale.stores.schema import sync_url

URL_VARS = {"postgres": "TELLTALE_TEST_PG_URL", "mysql": "TELLTALE_TEST_MYSQL_URL"}
MYSQL_TABLES = (
    "event",
    "rollup",
    "rollup_hour",
    "feedback",
    "grp",
    "proposal",
    "meta",
    "feedback_image",
)


def _drop_telltale_tables(url):
    """Remove telltale's own schema (Postgres) or tables (MySQL), so the database is as it was found."""
    eng = sa.create_engine(sync_url(url))
    with eng.begin() as c:
        if eng.dialect.name == "postgresql":
            c.execute(sa.text("DROP SCHEMA IF EXISTS telltale CASCADE"))
        else:
            for t in MYSQL_TABLES:
                c.execute(sa.text(f"DROP TABLE IF EXISTS telltale_{t}"))
    eng.dispose()


@pytest.fixture(params=list(URL_VARS))
def db_url(request):
    """Each server in turn, without telltale tables before the test and after it."""
    var = URL_VARS[request.param]
    url = os.environ.get(var)
    if not url:
        pytest.fail(f"{var} is not set: integration tests need the {request.param} test server")
    _drop_telltale_tables(url)
    yield url
    _drop_telltale_tables(url)
