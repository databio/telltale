"""Optional feedback images (telltale/images.py) on Postgres and MySQL: a picture comes back byte for byte."""

import os
from types import SimpleNamespace

import pytest

from telltale import images
from telltale.stores.sql import SqlStore

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_INTEGRATION_TESTS") != "true",
    reason="Integration tests disabled. Set RUN_INTEGRATION_TESTS=true to run.",
)


def test_picture_round_trip(db_url):
    st = SqlStore(db_url, "a")
    blob = b"\x89PNG\r\n\x1a\n" + os.urandom(
        images.MAX_BYTES - 8
    )  # a full 2 MB: more than a MySQL BLOB
    try:
        images._write(
            st,
            SimpleNamespace(app="a", images_max_mb=500),
            "fb1",
            (blob, "image/png"),
        )
        row = images._read(st, "fb1", "a", True)
        assert row is not None and bytes(row.data) == blob and row.mime == "image/png"
        assert images._read(st, "fb1", "b", True) is None  # another app's note
    finally:
        st.engine.dispose()  # the conftest drops the tables
