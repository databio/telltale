"""Upstream calls, the time-to-answer clock, mounted routes and probes."""

import asyncio
import json
import pathlib
import time

import pytest
import sqlalchemy as sa
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from telltale import Config, Telltale
from telltale.classify import PROBE_PATH
from telltale.upstream import BAD, template_of

SPEC = pathlib.Path(__file__).resolve().parents[2] / "spec"
PROBES = json.loads((SPEC / "probe_cases.json").read_text())
MOZ = "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0"


@pytest.fixture
def build(lite):
    """build(setup, **config) -> (tt, client): a bare FastAPI app with telltale, set up by `setup(app, tt)`.

    The X-User header signs a caller in.
    """
    made = []

    def make(setup, **kw):
        cfg = {"db_url": lite, "flush_seconds": 3600, "secret": "s", **kw}
        tt = Telltale(Config.from_env("testapp", "/api/v1", **cfg))
        tt.actor_hook = lambda r: r.headers.get("x-user")
        app = FastAPI()
        tt.install(app)
        setup(app, tt)
        made.append(tt)
        return tt, TestClient(app, raise_server_exceptions=False)

    yield make
    for tt in made:
        tt.shutdown()


def events(tt):
    tt.flush()
    with tt.store.engine.connect() as c:
        return [r._asdict() for r in c.execute(sa.select(tt.store.t["event"]))]


def rollups(tt):
    tt.flush()
    with tt.store.engine.connect() as c:
        return [r._asdict() for r in c.execute(sa.select(tt.store.t["rollup"]))]


def detail(e):
    d = e["detail"]
    return json.loads(d) if isinstance(d, str) else d


# ---- upstream calls ----
def test_upstream_values_that_could_hold_data_are_never_stored(build):
    for bad in (
        "/profiles/12345",
        "/profiles/3f2b9c1e-8d4a-4b6e-9f0a-1c2d3e4f5a6b",
        "/search?q=jane",
    ):
        assert template_of(bad) == BAD
    for bad in ("https://upstream.example.org/profiles", "/l/ab12c", "/profiles/jane.doe"):
        assert template_of(bad) == BAD
    for good in (
        "/api/v1/profiles/{rid}",
        "/api/v1/nih-awards/summaries",
        "/files/{rest:path}",
        "/.well-known/openid-configuration",
    ):
        assert template_of(good) == good
    tt, _ = build(lambda app, tt: None)
    tt.upstream_call("Jane.Doe@x.org", "GET", "/profiles/12345?token=abc", 5, status=503)
    rows = events(tt) + rollups(tt)
    text = json.dumps(rows, default=str)
    assert not [w for w in ("12345", "token", "Jane") if w in text]
    assert {r["route"] for r in rows} == {"<upstream> GET <upstream>"}


def _slow_page(app, tt):
    @app.get("/api/v1/page")
    def page():  # a sync route: the call runs in a worker thread, the totals still reach the request
        with tt.upstream("billing", "GET", "/invoices/{id}") as call:
            time.sleep(0.25)
            call.status = 200
        with tt.upstream("billing", "GET", "/fast"):
            pass
        return {"ok": True}


def test_a_slow_request_says_how_much_time_went_upstream(build):
    tt, c = build(_slow_page, slow_ms=200)
    assert c.get("/api/v1/page").status_code == 200
    (slow,) = events(tt)
    d = detail(slow)
    assert slow["kind"] == "slow_request" and d["upstream_calls"] == 2 and d["upstream_ms"] >= 250
    assert d["slowest_upstream"].startswith("billing GET /invoices/{id} (")
    assert {r["route"] for r in rollups(tt)} == {"/api/v1/page"}


def _failing_call(app, tt):
    @app.get("/api/v1/page")
    def page():
        try:
            with tt.upstream("billing", "POST", "/jobs"):
                raise TimeoutError("read timed out")
        except TimeoutError:
            return {"reraised": True}


def test_a_failed_upstream_call_is_one_event_and_is_reraised(build):
    tt, c = build(_failing_call)
    assert c.get("/api/v1/page").json() == {"reraised": True}
    (e,) = events(tt)
    assert (e["kind"], e["code"], e["method"], e["route"]) == (
        "upstream_error",
        "exception:TimeoutError",
        "CALL",
        "billing POST /jobs",
    )
    assert detail(e) == {"inbound": "GET /api/v1/page"}
    tt.upstream_call("billing", "GET", "/jobs/{id}", 12, status=502)
    tt.upstream_call("billing", "GET", "/jobs/{id}", 12, status=404)  # a 4xx is not its error
    outside = [x for x in events(tt) if x["code"] == "http_502"]
    assert len(outside) == 1 and not detail(outside[0])
    assert len(events(tt)) == 2


# ---- the clock stops when the answer starts ----
async def _lingering(scope, receive, send):
    """A sub-app that answers at once and stays alive afterwards."""
    await send({"type": "http.response.start", "status": 404, "headers": []})
    await send({"type": "http.response.body", "body": b"no"})
    await asyncio.sleep(0.3)


def _clock_routes(app, tt):
    @app.get("/api/v1/stream")
    async def stream():
        async def gen():
            yield b"a"
            await asyncio.sleep(0.3)
            yield b"b"

        return StreamingResponse(gen())

    @app.get("/api/v1/wait")
    async def wait():
        await asyncio.sleep(0.3)
        return {"ok": True}

    app.mount("/linger", _lingering)


def test_clock_is_time_to_answer(build):
    tt, c = build(_clock_routes, slow_ms=150)
    assert c.get("/api/v1/stream").text == "ab"
    assert c.get("/linger/x").status_code == 404
    assert not [e for e in events(tt) if e["kind"] == "slow_request"]
    c.get("/api/v1/wait")
    slow = [e for e in events(tt) if e["kind"] == "slow_request"]
    assert [e["route"] for e in slow] == ["/api/v1/wait"]
    ms = {r["route"]: r["max_ms"] for r in rollups(tt)}
    assert ms["/api/v1/stream"] < 150 and ms["/linger/*"] < 150 and ms["/api/v1/wait"] >= 300


# ---- routes of mounted sub-apps ----
async def _not_here(scope, receive, send):
    await send({"type": "http.response.start", "status": 404, "headers": []})
    await send({"type": "http.response.body", "body": b""})


async def _spa(scope, receive, send):
    await _not_here(scope, receive, send)


def _mounts(app, tt):
    async def plain(request):
        return PlainTextResponse("x")

    app.add_route("/x", plain, methods=["GET", "POST"])
    app.mount("/assets", _not_here)
    app.mount("/", _spa)


def test_mounted_routes_get_their_template(build):
    tt, c = build(_mounts)
    for path in ("/x", "/assets/app.js", "/somewhere/else"):
        c.get(path)
    assert {r["route"] for r in rollups(tt)} == {"/x", "/assets/*", "/*"}
    tt2, c2 = build(lambda app, tt: None)  # same database: one more row
    c2.get("/nothing/here")
    assert {r["route"] for r in rollups(tt2)} == {"/x", "/assets/*", "/*", "<unmatched>"}


# ---- probes ----
def test_probe_cases():
    for case in PROBES:
        assert bool(PROBE_PATH.search(case["path"])) is case["probe"], case["path"]


def test_probes_are_counted_not_recorded(build):
    tt, c = build(lambda app, tt: app.mount("/", _not_here))
    assert c.get("/robots.txt").status_code == 404  # the response path
    tt2, c2 = build(lambda app, tt: None)
    assert c2.get("/wp-login.php").status_code == 404  # the HTTPException path
    assert events(tt2) == []
    rows = rollups(tt2)
    assert {r["route"] for r in rows} == {"<probe>"} and sum(r["error_count"] for r in rows) == 0


def test_signed_in_callers_and_real_routes_are_never_probes(build):
    def files(app, tt):
        @app.get("/files/{name}")
        def get_file(name: str):
            raise HTTPException(404)

    tt, c = build(files)
    c.get("/robots.txt", headers={"X-User": "u1"})
    c.get("/files/robots.txt")
    by_route = {e["route"]: e for e in events(tt)}
    assert by_route["<unmatched>"]["kind"] == "request_error"
    assert by_route["/files/{name}"]["kind"] == "request_error"
    assert "prefix" not in (detail(by_route["/files/{name}"]) or {})
