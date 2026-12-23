"""A MySQL login that only reads and writes rows works once telltale's tables exist (SPEC 2).

MySQL refuses CREATE TABLE IF NOT EXISTS to such a login even when the table is there.
"""

import os

import pytest
import sqlalchemy as sa
from helpers import EPOCH, make_feedback

from telltale.stores.schema import sync_url
from telltale.stores.sql import SqlStore

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_INTEGRATION_TESTS") != "true",
    reason="Integration tests disabled. Set RUN_INTEGRATION_TESTS=true to run.",
)


def test_rows_only_login(db_url):
    if not db_url.startswith("mysql"):
        pytest.skip("MySQL only")
    SqlStore(db_url, app="a").init()  # the tables, made by a login that may
    root = sa.create_engine(sync_url(db_url))
    db = sa.engine.make_url(db_url).database
    with root.begin() as c:
        # as a copy of the schema alone would leave it
        c.execute(sa.text("DELETE FROM telltale_meta"))
        c.execute(sa.text("CREATE USER IF NOT EXISTS 'tt_rows_py'@'%' IDENTIFIED BY 'tt_rows'"))
        c.execute(sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON `{db}`.* TO 'tt_rows_py'@'%'"))
    try:
        url = sa.engine.make_url(db_url).set(username="tt_rows_py", password="tt_rows")
        st = SqlStore(url.render_as_string(hide_password=False), app="a")
        st.init()
        st.write_feedback([make_feedback(1)])
        assert len(st.feedback.list(EPOCH)) == 1
        st.engine.dispose()
    finally:
        with root.begin() as c:
            c.execute(sa.text("DROP USER IF EXISTS 'tt_rows_py'@'%'"))
        root.dispose()
