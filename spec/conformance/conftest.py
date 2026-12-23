"""Options, the HTTP client and the one-time database seeding for the conformance suite."""

import os
import secrets
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent / "suite"))
import seed  # noqa: E402
from schemas import Checker  # noqa: E402


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add the suite's options. Each one can also come from a TT_* environment variable."""
    g = parser.getgroup("telltale conformance")
    env = os.environ.get
    g.addoption(
        "--base", default=env("TT_BASE"), help="API base URL, e.g. http://localhost:8000/_telltale"
    )
    g.addoption("--read-key", default=env("TT_READ_KEY"), help="the server's read key (16+ chars)")
    g.addoption(
        "--admin-key", default=env("TT_ADMIN_KEY"), help="the server's admin key (16+ chars)"
    )
    g.addoption(
        "--seed-db",
        default=env("TT_SEED_DB"),
        help="database URL the server reads (postgresql://, mysql://, sqlite:///path)",
    )
    g.addoption("--dialect", default=env("TT_DIALECT"), choices=["postgres", "mysql", "sqlite"])
    g.addoption(
        "--app",
        default=env("TT_APP", "conformance"),
        help="app slug the fixtures are seeded under (the server must serve it)",
    )
    g.addoption(
        "--other-app",
        default=env("TT_OTHER_APP"),
        help="optional second app slug; enables the 'app is ambiguous' test",
    )
    g.addoption(
        "--expect-console", action="store_true", help="the server bundles the console at /admin/"
    )
    g.addoption(
        "--no-ddl", action="store_true", help="do not apply the reference DDL before seeding"
    )
    g.addoption(
        "--intake",
        default=env("TT_INTAKE"),
        choices=["closed", "open", "hook"],
        help="turn on the intake tests (suite/test_intake.py) and say how the server's intake is set up",
    )
    g.addoption(
        "--intake-base",
        default=env("TT_INTAKE_BASE"),
        help="the app's API prefix, where /feedback is (default: --base without /_telltale)",
    )
    g.addoption(
        "--max-events-per-day",
        type=int,
        default=env("TT_MAX_EVENTS_PER_DAY"),
        help="the server's daily budget of stored events of one kind (below 50); turns on its intake test",
    )
    g.addoption(
        "--max-feedback-per-day",
        type=int,
        default=env("TT_MAX_FEEDBACK_PER_DAY"),
        help="the server's daily budget of feedback notes (below 50); turns on its intake test",
    )
    g.addoption(
        "--background-route",
        default=env("TT_BACKGROUND_ROUTE"),
        help="one of the server's TELLTALE_BACKGROUND_ROUTES, as 'METHOD route'; turns on the /usage test that it "
        "is left out (the fixtures count GET /api/v1/settings/read-only)",
    )
    g.addoption(
        "--flood-ok",
        action="store_true",
        default=os.environ.get("TT_FLOOD_OK", "").lower() in ("1", "true", "yes"),
        help="the server is a throwaway one: turn on the intake test that floods it as a signed-out caller "
        "(never set this against a live app)",
    )
    g.addoption(
        "--spec-dir",
        default=str(Path(__file__).resolve().parent.parent),
        help="folder holding openapi.yaml",
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Run the intake tests last: they add records through the app, and the other tests expect only the fixtures."""
    items.sort(key=lambda item: item.path.name == "test_intake.py")


@pytest.fixture(scope="session")
def cfg(request: pytest.FixtureRequest) -> dict[str, Any]:
    """The options as a dict. Stops the run when a required one is missing."""
    o = request.config.getoption
    missing = [n for n in ("base", "read_key", "admin_key", "seed_db", "dialect") if not o(n)]
    if missing:
        pytest.exit(
            "missing options: " + ", ".join("--" + m.replace("_", "-") for m in missing),
            returncode=4,
        )
    for n in ("read_key", "admin_key"):
        assert len(o(n)) >= 16, f"--{n.replace('_', '-')} must be at least 16 characters"
    assert o("read_key") != o("admin_key"), "read and admin keys must differ"
    return {
        n: o(n)
        for n in (
            "base",
            "read_key",
            "admin_key",
            "seed_db",
            "dialect",
            "app",
            "other_app",
            "expect_console",
            "no_ddl",
            "spec_dir",
            "intake",
            "intake_base",
            "max_events_per_day",
            "max_feedback_per_day",
            "flood_ok",
            "background_route",
        )
    }


@pytest.fixture(scope="session")
def seeded(cfg: dict[str, Any]) -> dict[str, Any]:
    """The fixture records, written to the database once per run."""
    return seed.seed(
        cfg["seed_db"], cfg["dialect"], cfg["app"], cfg["other_app"], ddl=not cfg["no_ddl"]
    )


class Api:
    """Thin HTTP helper. `key` is "read", "admin", "none", or a literal key string."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.app = cfg["app"]
        self.http = httpx.Client(
            base_url=cfg["base"].rstrip("/"), timeout=30, follow_redirects=False
        )

    def headers(self, key: str) -> dict[str, str]:
        """Return the Authorization header for a key name or a literal key ("none": no header)."""
        k = {"read": self.cfg["read_key"], "admin": self.cfg["admin_key"], "none": None}.get(
            key, key
        )
        return {"Authorization": f"Bearer {k}"} if k else {}

    def request(
        self,
        method: str,
        path: str,
        key: str = "read",
        params: dict[str, Any] | None = None,
        json: Any = None,
        app: bool = True,
    ) -> httpx.Response:
        """Send a request. The seeded app is added as `app` unless `app` is False or already set.

        Args:
            method: HTTP method.
            path: Path under the API base.
            key: "read", "admin", "none", or a literal key.
            params: Query parameters. `{"app": False}` sends no app parameter.
            json: JSON body.
            app: Add the seeded app's name as the `app` parameter.

        Returns:
            The response.
        """
        params = dict(params or {})
        if params.get("app") is False:  # explicitly send no app parameter
            params.pop("app")
            app = False
        if app and "app" not in params:
            params["app"] = self.app
        return self.http.request(method, path, headers=self.headers(key), params=params, json=json)

    def get(self, path: str, key: str = "read", **params: Any) -> httpx.Response:
        """GET with the read key by default; keyword arguments are query parameters."""
        return self.request("GET", path, key, params)

    def patch(self, path: str, body: Any, key: str = "admin", **params: Any) -> httpx.Response:
        """PATCH a JSON body with the admin key by default."""
        return self.request("PATCH", path, key, params, body)

    def post(self, path: str, body: Any, key: str = "admin", **params: Any) -> httpx.Response:
        """POST a JSON body with the admin key by default."""
        return self.request("POST", path, key, params, body)


@pytest.fixture(scope="session")
def api(cfg: dict[str, Any], seeded: dict[str, Any]) -> Api:
    """The HTTP helper, after the database is seeded."""
    return Api(cfg)


@pytest.fixture(scope="session")
def check(cfg: dict[str, Any]) -> Checker:
    """The schema checker for openapi.yaml."""
    return Checker(Path(cfg["spec_dir"]))


@pytest.fixture(scope="session")
def looks_unknown(cfg: dict[str, Any]) -> Callable[[httpx.Response], None]:
    """check(r): `r` is what the server answers for the same request to a path it does not have (SPEC 7).

    The same request (method, headers, body) goes to a made-up path under the API base. Both answers must have the
    same status, content type, `Allow` header (a 405 names the methods the host takes) and body, with each request's
    own path masked (some servers name it in their 404 page), and `r` must carry no header that asks for a key or
    names telltale. So a caller without access learns nothing.
    The made-up path is under the API base because an app does not record calls there; test_intake.py checks that it
    gets the same answer as a made-up path outside it.
    """
    unknown = "/no-such-thing-" + secrets.token_hex(4)  # under the API base
    http = httpx.Client(base_url=cfg["base"].rstrip("/"), timeout=30, follow_redirects=False)

    def check(r: httpx.Response) -> None:
        req = r.request
        probe = http.request(req.method, unknown, headers=req.headers, content=req.content)
        what = f"{req.method} {req.url.path}"
        mine = r.text.replace(req.url.path, "<path>")
        theirs = probe.text.replace(probe.request.url.path, "<path>")
        assert (r.status_code, r.headers.get("content-type"), r.headers.get("allow"), mine) == (
            probe.status_code,
            probe.headers.get("content-type"),
            probe.headers.get("allow"),
            theirs,
        ), what
        assert "www-authenticate" not in r.headers, what
        assert not any("telltale" in f"{k}: {v}".lower() for k, v in r.headers.items()), what

    return check
