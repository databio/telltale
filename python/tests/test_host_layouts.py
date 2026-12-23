"""A refused call is handed back to the host (SPEC 6.1, 7): whatever the host's layout, a caller without access gets
exactly what the same request to a made-up path gets, 404 or 405, headers and body included."""

import json

import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from helpers import ADMIN_KEY, AK, EPOCH, add_routes

from telltale import Config, Telltale

API = "/api/v1/_telltale"
UNKNOWN = "/api/v1/no-such-thing"
SHELL = "<!doctype html><title>app</title><div id=root></div>"
JSON = {"content-type": "application/json"}
# every telltale route, with a body for the writes
REFUSED = [
    ("POST", "/api/v1/feedback", {"text": "hi"}),
    ("GET", "/api/v1/feedback", None),
    ("PATCH", "/api/v1/feedback", {"text": "hi"}),
    ("POST", f"{API}/client", {"events": [{"code": "x"}]}),
    ("GET", f"{API}/client", None),
    ("GET", f"{API}/whoami", None),
    ("HEAD", f"{API}/whoami", None),
    ("GET", f"{API}/meta", None),
    ("GET", f"{API}/groups", None),
    ("GET", f"{API}/groups/" + "a" * 16, None),
    ("POST", f"{API}/groups", {"note": "x"}),
    ("PATCH", f"{API}/groups/" + "a" * 16, {"note": "x"}),
    ("GET", f"{API}/feedback/fb1", None),
    ("PATCH", f"{API}/feedback/fb1", {"note": "x"}),
    ("GET", f"{API}/feedback/fb1/image", None),
    ("POST", f"{API}/proposals", {"dedupe_key": "k", "title": "t", "kind": "bug"}),
    ("PATCH", f"{API}/proposals/p1", {"note": "x"}),
    ("GET", f"{API}/admin/", None),
]


@pytest.fixture
def host(lite, tmp_path):
    """make(layout, **config) -> (tt, client): a FastAPI app with telltale installed at /api/v1, intake closed, and
    the X-User header naming a signed-in user. After telltale, the host adds what its layout needs:

    - "plain": nothing, so an unknown path is FastAPI's 404.
    - "catchall": a GET/HEAD catch-all route that serves the single-page app, so a POST to an
      unknown path is 405.
    - "static": the built site mounted at the root, so a POST to an unknown path is 405 too.
    - "echo": a catch-all route for every method that answers with the method and the body it was sent.
    """
    made = []

    def make(layout, **kw):
        cfg = {
            "db_url": lite,
            "flush_seconds": 3600,
            "secret": "s3",
            "admin_key": ADMIN_KEY,
            "images": True,
            **kw,
        }
        tt = Telltale(Config.from_env("hostapp", "/api/v1", **cfg))
        tt.actor_hook = lambda request: request.headers.get("x-user") or None
        app = FastAPI()
        add_routes(app, tt)
        tt.install(app)
        if layout == "catchall":

            @app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
            def spa(full_path: str):
                return HTMLResponse(SHELL)

        elif layout == "static":
            (tmp_path / "index.html").write_text(SHELL)
            app.mount("/", StaticFiles(directory=tmp_path, html=True), name="ui")
        elif layout == "echo":

            @app.api_route("/{full_path:path}", methods=["GET", "HEAD", "POST", "PATCH", "PUT"])
            async def echo(full_path: str, request: Request):
                body = (await request.body()).decode()
                return JSONResponse({"method": request.method, "body": body})

        made.append(tt)
        return tt, app, TestClient(app, raise_server_exceptions=False)

    yield make
    for tt in made:
        tt.shutdown()


def same_as_unknown(c, r):
    """`r` is what the host answers for the same request (method, headers, body) to a path it does not have."""
    req = r.request
    probe = c.request(
        req.method, UNKNOWN, content=req.content, headers=req.headers, follow_redirects=False
    )
    got = (r.status_code, dict(r.headers), r.content)
    assert got == (probe.status_code, dict(probe.headers), probe.content), (
        f"{req.method} {req.url.path}"
    )
    return r


def call(c, method, path, body=None, **headers):
    content = None if body is None else json.dumps(body)
    return c.request(
        method, path, content=content, headers={**JSON, **headers}, follow_redirects=False
    )


@pytest.mark.parametrize("layout", ["plain", "catchall", "static"])
def test_a_refused_call_gets_what_a_made_up_path_gets(host, layout):
    tt, app, c = host(layout, max_auth_fails_per_min=1000)
    for method, path, body in REFUSED:
        same_as_unknown(c, call(c, method, path, body))
    expect = {"plain": 404, "catchall": 405, "static": 405}[layout]
    assert call(c, "POST", "/api/v1/feedback", {"text": "hi"}).status_code == expect
    # the callers let in still get in
    assert call(c, "GET", f"{API}/whoami", **AK).json() == {"access": "admin", "via": "key"}
    assert (
        call(c, "POST", "/api/v1/feedback", {"text": "real"}, **{"x-user": "a"}).status_code == 201
    )


@pytest.mark.parametrize("layout", ["catchall", "static"])
def test_past_the_lockout_even_a_right_key_gets_what_a_made_up_path_gets(host, layout):
    tt, app, c = host(layout)  # 20 refused calls a minute
    for _ in range(20):
        same_as_unknown(c, call(c, "GET", f"{API}/meta"))
    same_as_unknown(c, call(c, "GET", f"{API}/meta", **AK))
    same_as_unknown(c, call(c, "PATCH", f"{API}/groups/" + "a" * 16, {"note": "x"}, **AK))
    same_as_unknown(c, call(c, "POST", "/api/v1/feedback", {"text": "hi"}, **{"x-user": "a"}))
    same_as_unknown(c, call(c, "POST", f"{API}/client", {"events": []}, **{"x-user": "a"}))


def test_the_host_gets_the_body_of_a_refused_call(host):
    tt, app, c = host("echo", max_auth_fails_per_min=1000)
    # over the intake's 32 KB, which the gate must not answer for
    big = json.dumps({"text": "a" * 40_000})
    for method, path, body in [
        ("POST", "/api/v1/feedback", json.dumps({"text": "hi"})),
        ("POST", "/api/v1/feedback", big),
        ("POST", f"{API}/client", json.dumps({"events": [{"code": "x"}]})),
        ("POST", f"{API}/proposals", json.dumps({"dedupe_key": "k"})),
        ("PATCH", f"{API}/groups/" + "a" * 16, json.dumps({"note": "x"})),
        ("PATCH", f"{API}/feedback/fb1", json.dumps({"reply": "y"})),
    ]:
        r = c.request(method, path, content=body, headers=JSON)
        assert r.json() == {"method": method, "body": body}, f"{method} {path}"


def test_a_host_handler_for_every_exception_does_not_see_the_refusal(host):
    tt, app, c = host("catchall", max_auth_fails_per_min=1000)

    @app.exception_handler(Exception)
    async def oops(request, exc):
        return JSONResponse({"detail": "the host's 500"}, status_code=500)

    for method, path, body in REFUSED:
        assert same_as_unknown(c, call(c, method, path, body)).status_code != 500


@pytest.mark.parametrize("layout", ["plain", "catchall"])
def test_a_refused_call_is_recorded_as_the_host_answered_it(host, layout):
    """Once, under the route a made-up path gets, never under telltale's route."""
    tt, app, c = host(layout)
    call(c, "POST", "/api/v1/feedback", {"text": "hi"})
    call(c, "POST", f"{API}/client", {"events": []})
    call(c, "POST", UNKNOWN, {"text": "hi"})
    tt.flush()
    route, status = {"plain": ("<unmatched>", 404), "catchall": ("/{full_path:path}", 405)}[layout]
    t = tt.store.t["rollup"]
    with tt.store.engine.connect() as conn:
        rows = conn.execute(sa.select(t.c.method, t.c.route, t.c.status_class, t.c["count"])).all()
    assert [tuple(r) for r in rows] == [("POST", route, "4xx", 3)]
    gs = tt.store.groups.list(EPOCH, limit=50)
    assert [(g["code"], g["route"], g["count"]) for g in gs] == [(f"http_{status}", route, 3)]


def test_a_refused_call_on_an_app_mounted_under_a_prefix(lite):
    """telltale installed on an app that another app mounts at /inner: the refused call goes back through the
    inner app's router as it first arrived there, so it still gets what a made-up path gets."""
    tt = Telltale(
        Config.from_env("hostapp", "/api/v1", db_url=lite, flush_seconds=3600, admin_key=ADMIN_KEY)
    )
    inner = FastAPI()
    tt.install(inner)

    @inner.api_route("/{full_path:path}", methods=["GET", "HEAD"])
    def spa(full_path: str):
        return HTMLResponse(SHELL)

    outer = FastAPI()
    outer.mount("/inner", inner)
    c = TestClient(outer, raise_server_exceptions=False)
    try:
        for method, path in [("POST", "/api/v1/feedback"), ("GET", f"{API}/meta")]:
            body = {"text": "hi"} if method == "POST" else None
            r = call(c, method, "/inner" + path, body)
            probe = call(c, method, "/inner/api/v1/no-such-thing", body)
            assert (r.status_code, dict(r.headers), r.content) == (
                probe.status_code,
                dict(probe.headers),
                probe.content,
            ), f"{method} {path}"
        assert call(c, "POST", "/inner/api/v1/feedback", {"text": "x"}).status_code == 405
        assert call(c, "GET", f"/inner{API}/whoami", **AK).json()["access"] == "admin"
    finally:
        tt.shutdown()
