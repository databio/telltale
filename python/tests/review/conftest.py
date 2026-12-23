import pytest
from fakeapi import FakeApi

from telltale.review.config import AppFacts, ReviewConfig, Source


@pytest.fixture
def api():
    with FakeApi() as a:
        yield a


@pytest.fixture
def meta():
    return AppFacts(
        app="myapp",
        repo="example-org/myapp",
        repo_private=False,
        private_data=False,
        public_hosts=["myapp.example.org"],
    )


@pytest.fixture
def cfg(tmp_path, api, monkeypatch, meta):
    monkeypatch.setenv("FAKE_READ_KEY", "secret")
    monkeypatch.setenv("FAKE_ADMIN_KEY", "adminsecret")
    c = ReviewConfig(
        sources=[
            Source(
                app="myapp",
                base_url=api.url + "/api/v1/_telltale",
                read_key_env="FAKE_READ_KEY",
                admin_key_env="FAKE_ADMIN_KEY",
            )
        ],
        state_dir=tmp_path / "state",
    )
    c.apps["myapp"] = meta
    return c
