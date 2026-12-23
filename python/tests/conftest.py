import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import ADMIN_KEY, READ_KEY, add_routes

from telltale import Config, Telltale
from telltale.stores.sql import SqlStore


@pytest.fixture
def lite(tmp_path):
    """A fresh SQLite database: the default for tests of behavior that does not depend on the database."""
    return f"sqlite:///{tmp_path}/t.db"


@pytest.fixture
def db_url(lite):
    """The database the store tests run on: SQLite here; tests/integration/ swaps in Postgres and MySQL."""
    return lite


@pytest.fixture
def store(db_url):
    """App `a`'s store on `db_url`."""
    st = SqlStore(db_url, "a")
    yield st
    st.engine.dispose()


@pytest.fixture
def small_app(lite):
    """make(**config) -> (tt, client): a FastAPI app with telltale installed at /api/v1, on SQLite, with a few
    routes. `user_header=True` adds a login: the X-User header names the signed-in user. Intake is open
    (open_intake=True) unless a test says otherwise, since most tests are about what happens after the
    caller is let in. Shut down on teardown."""
    made = []

    def make(user_header=False, hooks=None, **kw):
        cfg = {
            "db_url": lite,
            "flush_seconds": 3600,
            "secret": "s3",
            "env": "test",
            "release": "1.0",
            "allowed_origins": ("https://app.example.org",),
            "open_intake": True,
            **kw,
        }
        tt = Telltale(Config.from_env("testapp", "/api/v1", **cfg))
        app = FastAPI()
        for name, fn in (hooks or {}).items():
            setattr(tt, name, fn)
        if user_header:
            tt.actor_hook = lambda r: r.scope.get("uid")

            @app.middleware("http")
            async def login(request, call_next):
                # runs after telltale's middleware, like a real app's auth
                request.scope["uid"] = request.headers.get("x-user")
                return await call_next(request)

        add_routes(app, tt)
        tt.install(app)
        client = TestClient(app, raise_server_exceptions=False)
        made.append(tt)
        return tt, client

    yield make
    for tt in made:
        tt.shutdown()


@pytest.fixture
def ctx(small_app):
    """(tt, client) with both keys set."""
    return small_app(read_key=READ_KEY, admin_key=ADMIN_KEY)
