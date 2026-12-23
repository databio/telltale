"""The store tests (tests/store_cases.py) on Postgres and MySQL (the `db_url` fixture of this folder)."""

import os

import pytest
from store_cases import *  # noqa: F403

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_INTEGRATION_TESTS") != "true",
    reason="Integration tests disabled. Set RUN_INTEGRATION_TESTS=true to run.",
)
