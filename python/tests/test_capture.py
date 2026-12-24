"""Capture: what the middleware, the event helpers, the intake routes and the MCP helpers record."""

import json
import sys
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import AK, EPOCH, READ_KEY, RK, add_routes, assert_looks_unknown, samples

from telltale import Config, Telltale
from telltale.context import current
from telltale.limits import FEEDBACK_SIGN_IN, Limits, RateLimiter
from telltale.mcp import handle_send_feedback
from telltale.scrub import actor_hash, sender_key
from telltale.stores.sql import RowError, SqlStore

MOZ = "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0"
API = "/api/v1/_telltale"


def groups(tt, **kw):
    tt.flush()
    return tt.store.groups.list(EPOCH, limit=500, **kw)


def stored_feedback(tt):
    """Feedback rows straight from the table, by scrubbed text (the API never returns contact to key holders)."""
    tt.flush()
    with tt.store.engine.connect() as conn:
        return {r.text_scrubbed: r for r in conn.execute(sa.select(tt.store.t["feedback"]))}


# ---- requests ----
def test_responses_unchanged_and_events_recorded(ctx):
    tt, c = ctx
    plain = TestClient(
        add_routes(FastAPI(), Telltale(Config.from_env("x", enabled=False))),
        raise_server_exceptions=False,
    )
    for method, url, kw in [
        ("get", "/api/v1/items/ok", {}),
        ("get", "/api/v1/items/missing", {}),
        ("get", "/api/v1/items/boom", {}),
        ("post", "/api/v1/items", {"json": {"name": "a"}}),
        ("get", "/api/v1/custom", {}),
        ("get", "/api/v1/nope/zzz?x=1", {}),
    ]:
        a, b = getattr(c, method)(url, **kw), getattr(plain, method)(url, **kw)
        assert (a.status_code, a.text) == (b.status_code, b.text), url
    by = {(g["kind"], g["code"]): g for g in groups(tt)}
    assert ("request_error", "http_404") in by and ("request_error", "http_422") in by
    assert ("server_error", "exception:KeyError") in by and ("request_error", "http_418") in by
    k = by[("server_error", "exception:KeyError")]
    assert k["route"] == "/api/v1/items/{item_id}" and k["method"] == "GET"
    ev = tt.store.groups.get(k["fingerprint"])["samples"][0]
    assert ev["detail"]["exception_type"] == "KeyError" and ":get_item" in ev["detail"]["top_frame"]
    assert "secret-value-123" not in str(ev)
    v = tt.store.groups.get(by[("request_error", "http_422")]["fingerprint"])["samples"][0]
    assert v["detail"]["field_names"] == ["size"]


def test_unmatched_route_and_prefix(ctx):
    tt, c = ctx
    c.get("/api/v1/nope/zzz?x=1")
    s = [e for e in samples(tt) if e["code"] == "http_404"][0]
    assert s["route"] == "<unmatched>" and s["detail"] == {"prefix": "api", "param_names": ["x"]}


def test_unusual_request_methods_are_stored_as_other(ctx):
    tt, c = ctx
    for method in ("FOO", "BAR" * 20):
        c.request(method, "/api/v1/nope")
    assert {g["method"] for g in groups(tt)} == {"OTHER"}
    assert tt.store.summary(EPOCH)["requests"] == 2


def test_dead_end_rollup_summary_and_entity_labels(ctx):
    tt, c = ctx
    assert c.get("/api/v1/items/empty").status_code == 200
    c.get("/api/v1/items/ok", headers={"User-Agent": "curl/8.4.0"})
    c.get("/api/v1/items/ok", headers={"User-Agent": MOZ, "Origin": "https://app.example.org"})
    g = groups(tt)[0]
    assert g["kind"] == "dead_end" and g["error_rate"] == pytest.approx(1 / 3, abs=1e-3)
    d = c.get(f"{API}/groups/{g['fingerprint']}", headers=RK).json()
    assert d["samples"][0]["detail"] == {"query_len": 4, "result_count": 0}
    assert d["samples"][0]["entity_type"] == "item" and d["samples"][0]["status"] is None
    assert "entities" not in d
    tt.entity_resolver = lambda t, i: f"{t}:{i}!"  # set after install: still used
    d = c.get(f"{API}/groups/{g['fingerprint']}", headers=RK).json()
    assert d["entities"] == [{"type": "item", "id": "empty", "label": "item:empty!"}]
    s = tt.store.summary(EPOCH)
    assert s["requests"] == 3 and s["errors_by_kind"] == {"dead_end": 1}
    assert s["by_client_type"]["browser"] == {"requests": 1, "errors": 0}
    assert s["by_client_type"]["script"]["requests"] == 1
    assert s["by_client_type"]["unknown"]["errors"] == 1  # the dead_end request counted as an error


def test_slow_requests_are_recorded(small_app):
    tt, c = small_app(slow_ms=0)  # every request is at least 0 ms
    c.get("/api/v1/items/ok")
    assert [(g["kind"], g["route"]) for g in groups(tt)] == [
        ("slow_request", "/api/v1/items/{item_id}")
    ]


def test_regression_flips_resolved_group(ctx):
    tt, c = ctx
    c.get("/api/v1/items/missing")
    fp = groups(tt)[0]["fingerprint"]
    tt.store.groups.update(fp, {"status": "resolved", "note": "fixed in 1.1"})
    c.get("/api/v1/items/missing")
    tt.flush()
    g = tt.store.groups.get(fp)
    assert g["status"] == "new" and g["note"] == "regressed: fixed in 1.1" and g["count"] == 2
    assert len(g["samples"]) == 2


def test_regression_note_fits_its_column(ctx):
    # a longer note fails the whole event write on MySQL (VARCHAR(1000)) and the events are dropped
    tt, c = ctx
    c.get("/api/v1/items/missing")
    fp = groups(tt)[0]["fingerprint"]
    tt.store.groups.update(fp, {"status": "resolved", "note": "n" * 1000})
    c.get("/api/v1/items/missing")
    tt.flush()
    g = tt.store.groups.get(fp)
    assert g["status"] == "new" and g["count"] == 2 and len(g["note"]) == 1000


def test_samples_capped_at_five(ctx):
    tt, c = ctx
    for _ in range(8):
        c.get("/api/v1/items/missing")
    g = tt.store.groups.get(groups(tt)[0]["fingerprint"])
    assert g["count"] == 8 and len(g["samples"]) == 5


def test_existing_handlers_are_delegated(lite):
    from fastapi.responses import JSONResponse
    from starlette.exceptions import HTTPException as SHE

    tt = Telltale(Config.from_env("a", "/api", db_url=lite, flush_seconds=3600))
    app = FastAPI()

    @app.exception_handler(SHE)
    async def mine(request, exc):
        return JSONResponse({"custom": exc.status_code}, status_code=exc.status_code)

    @app.get("/x")
    def x():
        raise SHE(409, "conflict")

    tt.install(app)
    try:
        assert TestClient(app).get("/x").json() == {"custom": 409}
        assert groups(tt)[0]["code"] == "http_409"
    finally:
        tt.shutdown()


def test_streaming_and_mounted_app_unchanged(lite):
    from fastapi.responses import StreamingResponse

    tt = Telltale(Config.from_env("a", "/api", db_url=lite, flush_seconds=3600))
    app, sub = FastAPI(), FastAPI()

    @app.get("/stream")
    def stream():
        return StreamingResponse((f"{i}\n" for i in range(3)), media_type="text/plain")

    @sub.get("/thing/{tid}")
    def thing(tid: str):
        raise RuntimeError("x")

    app.mount("/sub", sub)
    tt.install(app)
    try:
        c = TestClient(app, raise_server_exceptions=False)
        assert c.get("/stream").text == "0\n1\n2\n"
        assert c.get("/sub/thing/5").status_code == 500
        g = groups(tt)[0]
        assert g["code"] == "exception:RuntimeError" and g["route"] == "/sub/thing/{tid}"
    finally:
        tt.shutdown()


def test_errors_answered_before_routing_get_the_route_they_were_headed_for(lite):
    from fastapi import APIRouter
    from fastapi.responses import JSONResponse

    tt = Telltale(Config.from_env("a", "/api", db_url=lite, flush_seconds=3600))
    app, sub, api = FastAPI(), FastAPI(), APIRouter()

    @app.middleware("http")  # added before install, so it runs inside telltale's middleware
    async def sign_in(request, call_next):
        who = request.headers.get("x-user")
        if not who:
            return JSONResponse({"detail": "sign in"}, status_code=401)
        if who == "db-down":
            try:
                raise ConnectionError("db at 10.0.0.5 is down")
            except ConnectionError as exc:
                tt.note_error(exc)
                return JSONResponse({"detail": "oops"}, status_code=500)
        return await call_next(request)

    @api.post("/mcp")
    def mcp():
        return {}

    @api.get("/object/{table}")
    def obj(table: str):
        return {}

    @sub.get("/thing/{tid}")
    def thing(tid: str):
        return {}

    app.include_router(api, prefix="/api/v1")
    app.mount("/sub", sub)
    tt.install(app)
    try:
        c = TestClient(app, raise_server_exceptions=False)
        for method, url, who in [
            ("POST", "/api/v1/mcp", None),
            ("GET", "/api/v1/object/users", None),
            ("HEAD", "/api/v1/object/users", None),
            ("GET", "/sub/thing/5", None),
            ("POST", "/api/v1/mcp", "db-down"),
            ("GET", "/api/v1/mcp", None),  # the route takes only POST
        ]:
            c.request(method, url, headers={"x-user": who} if who else {})
        ev = {(e["method"], e["route"], e["code"]): e for e in samples(tt)}
        crash = ev.pop(("POST", "/api/v1/mcp", "exception:ConnectionError"))
        assert crash["detail"]["top_frame"].endswith(":sign_in") and "10.0.0.5" not in str(crash)
        assert crash["detail"]["exception_type"] == "ConnectionError"
        assert crash["detail"]["before_route"] is True
        assert {k: e["detail"] for k, e in ev.items()} == {
            ("POST", "/api/v1/mcp", "http_401"): {"before_route": True},
            ("GET", "/api/v1/object/{table}", "http_401"): {"before_route": True},
            ("HEAD", "/api/v1/object/{table}", "http_401"): {"before_route": True},
            ("GET", "/sub/thing/{tid}", "http_401"): {"before_route": True},
            ("GET", "<unmatched>", "http_401"): {"prefix": "api"},
        }
    finally:
        tt.shutdown()


def test_request_id_is_kept_as_sent_or_dropped(ctx):
    tt, c = ctx
    rid = "0123456789abcdef0123456789abcdef"
    for value in (rid, "a b/c"):
        c.get("/api/v1/items/missing", headers={"X-Request-ID": value})
    g = tt.store.groups.get(groups(tt)[0]["fingerprint"])
    assert {s["request_id"] for s in g["samples"]} == {rid, None}


def test_own_api_traffic_is_not_recorded(ctx):
    tt, c = ctx
    assert c.patch(f"{API}/groups/abc", json={"note": "x"}, headers=RK).status_code == 403
    assert c.get(f"{API}/summary").status_code == 404
    assert groups(tt) == [] and tt.store.summary(EPOCH)["requests"] == 0


def test_disabled_is_noop():
    tt = Telltale(Config.from_env("a", "/api", enabled=False))
    app = FastAPI()
    tt.install(app)
    assert tt.dead_end("x") is None and tt.event("dead_end", "x") is None
    assert TestClient(app).post("/api/feedback", json={"text": "hi"}).status_code == 404


def test_store_failure_never_reaches_the_app_and_drops_are_counted(lite):
    class Broken(SqlStore):
        def write_events(self, rows):
            raise RowError("these rows cannot be written")

    tt = Telltale(
        Config.from_env(
            "a", "/api", db_url=lite, flush_seconds=3600, read_key=RK["Authorization"][7:]
        ),
        store=Broken(lite, "a"),
    )
    app = FastAPI()
    tt.install(app)
    try:
        c = TestClient(app)
        assert c.get("/nothing").status_code == 404
        tt.flush()
        assert c.get("/api/_telltale/health", headers=RK).json()["dropped"] == 1
        assert c.get("/api/_telltale/summary", headers=RK).json()["dropped_records"] == 1
    finally:
        tt.shutdown()


def test_a_stuck_database_does_not_hold_up_a_request(lite):
    stuck, release = threading.Event(), threading.Event()

    class Stuck(SqlStore):
        def write_rollups(self, rows):
            stuck.set()
            release.wait(10)

    tt = Telltale(
        Config.from_env("a", "/api", db_url=lite, flush_seconds=3600), store=Stuck(lite, "a")
    )
    app = FastAPI()
    tt.install(app)
    try:
        c = TestClient(app)
        c.get("/nothing")
        threading.Thread(target=tt.flush, daemon=True).start()
        assert stuck.wait(10)
        t0 = time.monotonic()
        assert c.get("/nothing").status_code == 404
        assert time.monotonic() - t0 < 2
    finally:
        release.set()
        tt.shutdown()


# ---- who the actor is ----
def test_actor_hook_and_authenticated(small_app):
    tt, c = small_app(user_header=True)
    c.get("/api/v1/nope", headers={"x-user": "alice"})
    c.get("/api/v1/custom", headers={"Authorization": "Bearer anything", "Cookie": "a=b"})
    by = {e["authenticated"]: e for e in samples(tt)}
    assert by[True]["actor"] == actor_hash("s3", "user:alice")
    assert by[False]["actor"] == actor_hash(
        "s3", "testclient"
    )  # a header or cookie alone proves nothing


def test_hooks_see_the_request_headers(small_app):
    seen = []
    tt, c = small_app(
        hooks={
            "actor_hook": lambda r: seen.append(r.headers.get("x-user")) or r.headers.get("x-user"),
            "sender_hook": lambda r: "User " + r.headers["x-user"],
        }
    )
    c.post("/api/v1/feedback", json={"text": "hi"}, headers={"x-user": "bo"})
    assert seen == ["bo"] and stored_feedback(tt)["hi"].contact == "User bo"


def test_hooks_set_after_install_are_used(small_app):
    tt, c = small_app(read_key=READ_KEY)
    tt.actor_hook = lambda r: r.headers.get("x-user")
    tt.sender_hook = lambda r: "User " + r.headers["x-user"]
    tt.authorize = lambda r: "admin" if r.headers.get("x-user") == "bo" else None
    c.post("/api/v1/feedback", json={"text": "hi"}, headers={"x-user": "bo"})
    assert stored_feedback(tt)["hi"].contact == "User bo"
    assert c.get(f"{API}/whoami", headers={"x-user": "bo"}).json() == {
        "access": "admin",
        "via": "app",
    }


def _actor(tt, c, path, **headers):
    """The actor recorded for a request to `path` (each path here fails with its own status code)."""
    code = c.get(path, headers=headers).status_code
    return {e["code"]: e["actor"] for e in samples(tt)}[f"http_{code}"]


def test_client_address_ignores_forwarding_headers_by_default(small_app):
    tt, c = small_app()
    got = _actor(
        tt, c, "/api/v1/custom", **{"X-Forwarded-For": "1.1.1.1", "CF-Connecting-IP": "2.2.2.2"}
    )
    assert got == actor_hash("s3", "testclient")


def test_client_address_behind_trusted_proxies(small_app):
    tt, c = small_app(proxy_hops=2)
    spoofed = _actor(tt, c, "/api/v1/custom", **{"X-Forwarded-For": "6.6.6.6, 1.1.1.1, 3.3.3.3"})
    assert spoofed == actor_hash("s3", "1.1.1.1")  # entries the client prepended are ignored
    short = _actor(tt, c, "/api/v1/items/missing", **{"X-Forwarded-For": "3.3.3.3"})
    assert short == actor_hash("s3", "testclient")  # fewer entries than hops: the socket peer


def test_client_address_from_cloudflare_when_trusted(small_app):
    tt, c = small_app(trust_cf=True)
    assert _actor(tt, c, "/api/v1/custom", **{"CF-Connecting-IP": "2.2.2.2"}) == actor_hash(
        "s3", "2.2.2.2"
    )


# ---- events ----
def test_messages_policy(small_app):
    tt, _ = small_app()
    tt.event("request_error", "http_404", status=404, message="Item 'demo/x' not found")
    tt.event("server_error", "http_500", status=500, message="db password=hunter2 failed")
    tt.event("server_error", "exception:X", message="boom")
    tt.event("dead_end", "search_empty", message="nothing for q")
    tt.event("client_error", "c", message="x" * 400)
    m = {e["code"]: e["message"] for e in samples(tt)}
    assert (
        m["http_404"] == "Item [value] not found"
        and m["http_500"] is None
        and m["exception:X"] is None
    )
    assert m["search_empty"] == "nothing for q" and len(m["c"]) <= 200


def test_private_apps_store_no_app_messages(small_app):
    tt, _ = small_app(private_data=True)
    tt.event("request_error", "http_404", status=404, message="Item not found")
    tt.event("dead_end", "search_empty", message="nothing")
    tt.event("client_error", "c", message="hi")
    assert {e["code"]: e["message"] for e in samples(tt)} == {
        "http_404": None,
        "search_empty": None,
        "c": "hi",
    }


def test_bad_event_input_never_raises_and_is_stored(small_app):
    tt, _ = small_app()
    assert tt.event("client_error", "a", ts="garbage") is not None  # a bad ts falls back to now
    assert tt.event("client_error", "b", ts=12345) is not None
    assert (
        tt.event(
            "dead_end",
            "c",
            detail={"exception_type": 5},
            entity=("t" * 100, "i" * 500),
            method="M" * 40,
            route="/r" * 300,
        )
        is not None
    )
    by = {e["code"]: e for e in samples(tt)}
    assert set(by) == {"a", "b", "c"}
    c = by["c"]  # every string is cut to its column width
    assert (len(c["method"]), len(c["route"]), len(c["entity_type"]), len(c["entity_id"])) == (
        16,
        255,
        64,
        128,
    )


def test_per_fingerprint_volume_cap(small_app):
    tt, c = small_app(max_events_per_fp_min=5, read_key=RK["Authorization"][7:])
    for _ in range(20):
        tt.dead_end("same")
    assert groups(tt)[0]["count"] == 5
    assert c.get(f"{API}/health", headers=RK).json()["suppressed"] == 15


def test_stored_events_stop_at_the_daily_budget_per_kind(small_app):
    """Each kind has its own budget of stored rows a day; the first event of a fingerprint each day is still stored."""
    tt, c = small_app(user_header=True, max_events_per_day=5, read_key=READ_KEY)
    for _ in range(20):
        tt.dead_end("same")
    tt.dead_end("other")  # a new problem still shows up past the budget
    for _ in range(3):  # request_error has a budget of its own
        c.get("/api/v1/items/missing", headers={"X-User": "alice"})
    by = {(g["kind"], g["code"]): g["count"] for g in groups(tt)}
    assert by == {
        ("dead_end", "same"): 5,
        ("dead_end", "other"): 1,
        ("request_error", "http_404"): 3,
    }
    assert c.get(f"{API}/health", headers=RK).json()["suppressed"] == 15


def test_one_caller_stores_at_most_500_events_a_day(small_app):
    tt, c = small_app(proxy_hops=1, max_events_per_fp_min=10**6)
    # lift the per-minute limit to reach the daily one
    tt.limits.client_actor = RateLimiter(10**6, 60)

    def post(who):
        body = {"events": [{"code": "flood"}] * 50}
        return c.post(f"{API}/client", json=body, headers={"X-Forwarded-For": who}).status_code

    assert [post("10.0.0.1") for _ in range(12)] == [202] * 12
    count = lambda: {g["code"]: g["count"] for g in groups(tt)}  # noqa: E731
    assert count() == {"flood": 500}
    assert post("10.0.0.2") == 202  # another caller is not held back
    for _ in range(600):
        tt.dead_end("outside")  # outside a request there is no caller to count
    assert count() == {"flood": 550, "outside": 600}
    assert tt.limits.suppressed == 100
    tt, c = small_app(max_events_per_caller_day=2)  # TELLTALE_MAX_EVENTS_PER_CALLER_DAY
    stored = [tt.limits.allow_event("dead_end", "fp", "caller") for _ in range(3)]
    assert stored == [True, True, False]


def test_daily_budgets_start_over_each_day(monkeypatch):
    import telltale.limits

    now = ["2026-12-16T23:59:30.000Z"]
    monkeypatch.setattr(telltale.limits, "now_iso", lambda: now[0])
    limits = Limits(max_events_per_day=2, max_feedback_per_day=1)
    assert [limits.allow_event("dead_end", "fp", None) for _ in range(3)] == [True, True, False]
    one, two = (signed_in(n) for n in (1, 2))
    assert limits.allow_feedback(one) and not limits.allow_feedback(two)
    now[0] = "2026-12-17T00:00:01.000Z"
    assert limits.allow_event("dead_end", "fp", None) and limits.allow_feedback(two)


def signed_in(n):
    """A sender the app has signed in, as Limits sees one."""
    return SimpleNamespace(actor=f"user{n}", ip_hash=f"ip{n}", authenticated=True)


def signed_out(n):
    """A sender nobody signed in: its actor is its address."""
    return SimpleNamespace(actor=f"addr{n}", ip_hash=f"ip{n}", authenticated=False)


def test_signed_out_events_fill_only_their_own_share(small_app):
    """Signed-out callers together store a fifth of a kind's daily budget; signed-in repeats still get stored."""
    tt, c = small_app(user_header=True, proxy_hops=1, max_events_per_day=50, read_key=READ_KEY)
    for i in range(30):  # many addresses, so no per-caller limit is what stops them
        c.get("/api/v1/items/missing", headers={"X-Forwarded-For": f"10.0.0.{i}"})
    count = lambda: {g["code"]: g["count"] for g in groups(tt)}  # noqa: E731
    assert count() == {"http_404": 10}
    assert tt.limits.suppressed == 20
    # the same fingerprint, so the first-of-the-day rule is not what lets it in
    c.get("/api/v1/items/missing", headers={"X-User": "alice"})
    assert count() == {"http_404": 11}
    assert c.get(f"{API}/health", headers=RK).json()["suppressed"] == 20


def test_events_outside_a_request_use_the_main_budget(small_app):
    tt, c = small_app(proxy_hops=1, max_events_per_day=50)
    for i in range(30):
        c.get("/api/v1/items/missing", headers={"X-Forwarded-For": f"10.0.0.{i}"})
    for _ in range(60):
        tt.dead_end("background")  # a job, not a caller: not held to the signed-out share
    count = {g["code"]: g["count"] for g in groups(tt)}
    assert count == {"http_404": 10, "background": 50}


def test_signed_out_feedback_fills_only_its_own_share(small_app):
    """A fifth of max_feedback_per_day for every signed-out sender together; signed-in senders still get through."""
    tt, c = small_app(user_header=True, proxy_hops=1, max_feedback_per_day=10)

    def post(i, **headers):
        return c.post("/api/v1/feedback", json={"text": f"n{i}"}, headers=headers).status_code

    assert [post(i, **{"X-Forwarded-For": f"10.0.0.{i}"}) for i in range(4)] == [201, 201, 429, 429]
    assert post(9, **{"X-User": "alice", "X-Forwarded-For": "10.0.0.9"}) == 201
    assert sorted(stored_feedback(tt)) == ["n0", "n1", "n9"]
    limits = Limits(max_feedback_per_day=10)
    assert [limits.allow_feedback(signed_out(n)) for n in range(3)] == [True, True, False]
    assert all(limits.allow_feedback(signed_in(n)) for n in range(10))
    assert not limits.allow_feedback(signed_in(99))
    assert (
        Limits().fb_app_day.limit == 200
    )  # the default budget, of which signed-out senders get 40


def test_one_caller_introduces_at_most_5_new_codes_and_10_new_shapes_a_day():
    limits = Limits()
    got = [limits.client_code(f"c{i}", "alice", False) for i in range(7)]
    assert got == ["c0", "c1", "c2", "c3", "c4", "client_other", "client_other"]
    assert limits.client_code("b0", "bob", False) == "b0"  # another caller introduces its own
    assert limits.client_code("b0", "alice", False) == "b0"  # a code known today is kept for anyone
    assert limits.client_code("c2", "alice", True) == "c2"
    shape = lambda who, i: limits.client_shape(  # noqa: E731
        "crash", f"/p{i}", {"exception_type": "E", "top_frame": f"f{i}"}, who, False
    )
    routes = [shape("alice", i)[0] for i in range(12)]
    assert routes == [f"/p{i}" for i in range(10)] + ["<client>"] * 2
    assert shape("alice", 11) == ("<client>", {})  # without exception_type and top_frame
    assert shape("alice", 3) == ("/p3", {"exception_type": "E", "top_frame": "f3"})  # known today
    assert shape("bob", 20)[0] == "/p20"


def test_signed_out_callers_together_introduce_a_fifth_of_the_codes_and_shapes():
    limits = Limits()
    codes = [limits.client_code(f"a{n}_{i}", f"addr{n}", True) for n in range(6) for i in range(5)]
    assert (
        sum(c != "client_other" for c in codes) == 20
    )  # 6 callers x 5, but 20 for all signed-out callers
    assert limits.client_code("signed_in_new", "alice", False) == "signed_in_new"
    shapes = [
        limits.client_shape("crash", f"/a{n}/{i}", {}, f"addr{n}", True)[0]
        for n in range(6)
        for i in range(10)
    ]
    assert sum(r != "<client>" for r in shapes) == 40
    assert limits.client_shape("crash", "/mine", {}, "alice", False)[0] == "/mine"


def test_the_process_keeps_at_most_100_new_codes_and_200_shapes_a_day():
    limits = Limits()
    codes = [
        limits.client_code(f"u{n}_{i}", f"user{n}", False) for n in range(25) for i in range(5)
    ]
    assert sum(c != "client_other" for c in codes) == 100
    shapes = [
        limits.client_shape("crash", f"/u{n}/{i}", {}, f"user{n}", False)[0]
        for n in range(25)
        for i in range(10)
    ]
    assert sum(r != "<client>" for r in shapes) == 200


# ---- feedback ----
def test_feedback_flow_and_privacy(ctx):
    tt, c = ctx
    c.get("/api/v1/items/missing", headers={"X-Telltale-Session": "sess1"})
    r = c.post(
        "/api/v1/feedback",
        headers={"X-Telltale-Session": "sess1", "User-Agent": MOZ},
        json={
            "text": "it broke for me@x.org at /home/bob/file",
            "category": "bug",
            "contact": "me@x.org",
        },
    )
    assert r.status_code == 201 and r.json()["id"]
    row = list(stored_feedback(tt).values())[0]  # the contact is stored; the raw text is not
    assert row.contact == "me@x.org" and "text" not in row._mapping
    rows = c.get(f"{API}/feedback", headers=RK).json()
    assert len(rows) == 1 and rows[0]["text_scrubbed"] == "it broke for [email] at [path]"
    assert "text" not in rows[0] and "contact" not in rows[0] and rows[0]["last_error"]
    assert rows[0]["category"] == "bug" and rows[0]["status"] == "new"
    assert c.post("/api/v1/feedback", json={"text": ""}).status_code == 422
    assert c.post("/api/v1/feedback", json={"text": "x" * 4001}).status_code == 422


def test_feedback_entity_is_checked_and_scrubbed(ctx):
    tt, c = ctx
    for i, (etype, eid) in enumerate(
        [("project", "a@b.org"), ("a@b.org", "x"), ("p" * 65, "x"), ("project", "i" * 150)]
    ):
        assert (
            c.post(
                "/api/v1/feedback", json={"text": f"n{i}", "entity_type": etype, "entity_id": eid}
            ).status_code
            == 201
        )
    tt.flush()
    got = {
        f["text_scrubbed"]: (f["entity_type"], f["entity_id"])
        for f in c.get(f"{API}/feedback", headers=RK).json()
    }
    assert got == {
        "n0": ("project", "[email]"),
        "n1": (None, None),
        "n2": (None, None),
        "n3": ("project", "i" * 128),
    }


def test_sender_shown_only_to_admins_signed_in_through_the_app(small_app):
    """sender_hook names a signed-in user on their note; only an app-login admin sees it, never a key holder."""
    app_admin = {"Authorization": "Bearer app-token"}
    tt, c = small_app(
        user_header=True,
        read_key=RK["Authorization"][7:],
        admin_key=AK["Authorization"][7:],
        hooks={
            "sender_hook": lambda r: f"User {r.scope.get('uid')}",
            "authorize": lambda r: (
                "admin" if r.headers.get("authorization") == "Bearer app-token" else None
            ),
        },
    )
    c.post(
        "/api/v1/feedback",
        json={"text": "signed in", "contact": "spoof@x.org"},
        headers={"x-user": "alice"},
    )
    c.post("/api/v1/feedback", json={"text": "anonymous", "contact": "me@x.org"})
    tt.flush()

    def by(h):
        return {f["text_scrubbed"]: f for f in c.get(f"{API}/feedback", headers=h).json()}

    assert (
        by(app_admin)["signed in"]["contact"] == "User alice"
    )  # the hook beats what the browser typed
    assert by(app_admin)["anonymous"]["contact"] == "me@x.org"
    fid = by(app_admin)["signed in"]["id"]
    assert c.get(f"{API}/feedback/{fid}", headers=app_admin).json()["contact"] == "User alice"
    for h in (RK, AK):
        assert all("contact" not in f for f in by(h).values())
        assert "contact" not in c.get(f"{API}/feedback/{fid}", headers=h).json()
    assert (
        "contact"
        not in c.patch(f"{API}/feedback/{fid}", json={"status": "triaged"}, headers=AK).json()
    )


def test_anon_contact_off_drops_what_signed_out_senders_type(small_app):
    """TELLTALE_ANON_CONTACT=false keeps a signed-in user's typed contact and drops an anonymous one."""
    tt, c = small_app(user_header=True, anon_contact=False)
    c.post(
        "/api/v1/feedback",
        json={"text": "signed in", "contact": "alice@x.org"},
        headers={"x-user": "alice"},
    )
    c.post("/api/v1/feedback", json={"text": "anonymous", "contact": "someone-else@x.org"})
    assert {t: r.contact for t, r in stored_feedback(tt).items()} == {
        "signed in": "alice@x.org",
        "anonymous": None,
    }


def test_feedback_limits_per_sender_then_per_app(small_app):
    """10 notes an hour per sender, then the app's budget. A sender who is over their own limit uses none of the app's."""
    tt, c = small_app(proxy_hops=1)

    def post(who, i):
        return c.post(
            "/api/v1/feedback", json={"text": f"n{i}"}, headers={"X-Forwarded-For": who}
        ).status_code

    assert [post("10.0.0.1", i) for i in range(12)] == [201] * 10 + [429] * 2
    assert post("10.0.0.2", 0) == 201
    limits = Limits()
    allowed = [limits.allow_feedback(signed_in(1)) for _ in range(250)]
    assert allowed[:10] == [True] * 10 and not any(allowed[10:])
    for n in range(2, 21):  # 19 more senders, 10 notes each: 200 in all
        assert all(limits.allow_feedback(signed_in(n)) for _ in range(10))
    assert not limits.allow_feedback(signed_in(99))  # the app's 200 a day


def test_feedback_daily_caps_per_sender_and_per_app(small_app):
    """20 notes a day per sender, and max_feedback_per_day per app. Refused notes are not stored."""
    limits = Limits()
    limits.fb_actor = RateLimiter(10**6, 3600)  # lift the hourly limit to reach the daily one
    assert [limits.allow_feedback(signed_in(1)) for _ in range(25)] == [True] * 20 + [False] * 5
    tt, c = small_app(user_header=True, proxy_hops=1, max_feedback_per_day=3)
    codes = [
        c.post(
            "/api/v1/feedback",
            json={"text": f"n{i}"},
            headers={"X-Forwarded-For": f"10.0.0.{i}", "X-User": f"u{i}"},
        ).status_code
        for i in range(4)
    ]
    assert codes == [201, 201, 201, 429]
    assert sorted(stored_feedback(tt)) == ["n0", "n1", "n2"]


def test_mcp_feedback_and_tool_calls(ctx):
    tt, c = ctx
    out = handle_send_feedback(
        tt,
        {"text": "search returned nothing", "category": "idea", "context": "tool=search"},
        {"name": "Claude-Code", "version": "2.1"},
    )
    assert out["id"]
    tt.mcp(
        "search",
        ok=False,
        code="not_found",
        ms=12,
        client_info={"name": "claude-code", "version": "2.1"},
    )

    @tt.mcp_tool("lookup")
    def lookup(x):
        if x:
            raise ValueError("bad")
        return {"ok": 1}

    lookup(0)
    with pytest.raises(ValueError):
        lookup(1)
    tt.flush()
    f = c.get(f"{API}/feedback", headers=RK).json()[0]
    assert f["surface"] == "mcp" and f["client"] == {
        "type": "agent",
        "name": "claude-code",
        "version": "2.1",
    }
    gs = {(g["kind"], g["code"]): g for g in groups(tt)}
    assert ("dead_end", "not_found") in gs and ("server_error", "exception:ValueError") in gs
    assert (
        gs[("dead_end", "not_found")]["method"] == "TOOL"
        and gs[("dead_end", "not_found")]["route"] == "mcp:search"
    )
    assert tt.store.summary(EPOCH)["by_client_type"]["agent"]["requests"] == 3


def test_mcp_feedback_is_rate_limited(small_app):
    tt, _ = small_app()
    out = [handle_send_feedback(tt, {"text": f"n{i}"}) for i in range(12)]
    assert [bool(o.get("id")) for o in out] == [True] * 10 + [False] * 2 and "error" in out[-1]


# ---- a sender's own notes (SPEC 2, 3.1) ----
def test_sender_notes_follow_one_sender_across_days(lite, monkeypatch):
    """A signed-in sender's notes share one key on every day, though the daily actor changes, whether they
    came through the feedback route or the MCP tool. Nobody else's notes are listed, signed-out notes get no
    key, and the sender view holds nothing private."""
    tt = Telltale(Config.from_env("testapp", "/api/v1", db_url=lite, secret="s3", open_intake=True))
    tt.actor_hook = lambda r: r.scope.get("uid")
    app = FastAPI()

    @app.post("/api/v1/mcp-feedback")
    def mcp_feedback(body: dict):
        return handle_send_feedback(tt, body)

    @app.middleware("http")
    async def login(request, call_next):
        request.scope["uid"] = request.headers.get("x-user")
        return await call_next(request)

    tt.install(app)
    c = TestClient(app)

    def on(day):
        class Day(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2030, 1, day, 12, tzinfo=timezone.utc)

        monkeypatch.setattr(sys.modules["telltale.scrub"], "datetime", Day)

    def send(text, user=None):
        h = {"x-user": user} if user else {}
        assert c.post("/api/v1/feedback", json={"text": text}, headers=h).status_code == 201

    on(1)
    send("alice day one", "alice")
    send("bob day one", "bob")
    send("nobody day one")
    on(2)
    send("alice day two", "alice")
    assert c.post(
        "/api/v1/mcp-feedback", json={"text": "alice by agent"}, headers={"x-user": "alice"}
    ).json()["id"]
    rows = stored_feedback(tt)
    tt.shutdown()

    assert rows["alice day one"].actor != rows["alice day two"].actor  # the actor rotates daily
    alice = {t for t, r in rows.items() if r.sender_key == sender_key("s3", "alice")}
    assert alice == {"alice day one", "alice day two", "alice by agent"}
    assert rows["nobody day one"].sender_key is None
    mine = tt.sender_notes("alice")
    assert {n["text_scrubbed"] for n in mine} == alice
    assert [n["text_scrubbed"] for n in tt.sender_notes("bob")] == ["bob day one"]
    assert tt.sender_notes("carol") == []
    private = {"contact", "note", "actor", "external_ref", "sender_key", "client", "last_error"}
    assert all(private.isdisjoint(n) for n in mine)
    assert Telltale(Config(app="off", enabled=False)).sender_notes("alice") is None


# ---- who may send (SPEC 6.1) ----
def closed(small_app, **kw):
    """(tt, client) with intake closed, an X-User login and the read key."""
    return small_app(user_header=True, open_intake=False, read_key=READ_KEY, **kw)


def client_groups(tt):
    return {g["code"] for g in groups(tt, kind="client_error")}


def test_only_signed_in_callers_may_send_by_default(small_app):
    tt, c = closed(small_app)
    refused = [
        c.post("/api/v1/feedback", json={"text": "spam"}),
        c.post("/api/v1/feedback", content=b"not json at all"),  # refused before the body is read
        c.post(f"{API}/client", json={"events": [{"code": "fake_error"}] * 50}),
        c.post(f"{API}/client", json={"events": [{"code": "fake_error"}]}, headers={"x-user": ""}),
    ]
    for r in refused:  # a refused caller learns nothing: the answer of a path the app does not have
        assert_looks_unknown(c, r)
    assert stored_feedback(tt) == {} and client_groups(tt) == set()
    # a refused call uses no share of any limit
    lim = tt.limits
    assert not (lim.fb_actor.hits or lim.fb_ip.hits)
    assert not (lim.fb_actor_day.counts or lim.fb_app_day.counts or lim.fb_app_day_anon.counts)
    assert not (lim.client_actor.hits or lim.client_app.hits)
    assert not (lim.codes.per_caller.counts or lim.shapes.per_caller.counts)
    me = {"x-user": "alice"}
    assert c.post("/api/v1/feedback", json={"text": "real"}, headers=me).status_code == 201
    r = c.post(f"{API}/client", json={"events": [{"code": "real_error"}]}, headers=me)
    assert r.status_code == 202
    assert list(stored_feedback(tt)) == ["real"] and client_groups(tt) == {"real_error"}
    assert c.post("/api/v1/feedback", json={"text": ""}, headers=me).status_code == 422


def test_intake_hook_decides_who_may_send(small_app, caplog):
    seen = []

    def hook(request, kind):
        seen.append((kind, request.headers.get("x-paper")))
        if request.headers.get("x-paper") == "boom":
            raise RuntimeError("paper lookup failed")
        return request.headers.get("x-paper") == "p1"

    tt, c = closed(small_app, hooks={"intake_hook": hook})
    fb = lambda text, **h: c.post("/api/v1/feedback", json={"text": text}, headers=h).status_code  # noqa: E731
    assert fb("with the link", **{"x-paper": "p1"}) == 201  # signed out, but the app says yes
    assert fb("signed in, no link", **{"x-user": "alice"}) == 404  # the hook alone decides
    assert fb("bad link", **{"x-paper": "p2"}) == 404
    with caplog.at_level("WARNING", logger="telltale"):
        assert fb("hook fails", **{"x-paper": "boom"}) == 404
        assert fb("hook fails again", **{"x-paper": "boom"}) == 404
    assert [r.message for r in caplog.records].count(
        "telltale: intake_hook failed (RuntimeError: paper lookup failed); refusing"
    ) == 1
    r = c.post(f"{API}/client", json={"events": [{"code": "e1"}]}, headers={"x-paper": "p1"})
    assert r.status_code == 202
    assert ("client", "p1") in seen and seen[0] == ("feedback", "p1")
    assert list(stored_feedback(tt)) == ["with the link"] and client_groups(tt) == {"e1"}


def test_open_intake_lets_anyone_send_and_says_so(small_app, caplog, monkeypatch):
    with caplog.at_level("WARNING", logger="telltale"):
        tt, c = small_app(open_intake=True, hooks={"intake_hook": lambda r, k: False})
    assert any("TELLTALE_OPEN_INTAKE is on" in r.message for r in caplog.records)
    assert c.post("/api/v1/feedback", json={"text": "anyone"}).status_code == 201
    assert c.post(f"{API}/client", json={"events": [{"code": "x"}]}).status_code == 202
    assert Config.from_env("a").open_intake is False
    monkeypatch.setenv("TELLTALE_OPEN_INTAKE", "true")
    assert Config.from_env("a").open_intake is True


def test_refused_intake_calls_count_toward_the_address_lockout(small_app):
    tt, c = closed(small_app, max_auth_fails_per_min=3, proxy_hops=1)
    away = {"X-Forwarded-For": "10.0.0.1"}
    assert [
        c.post("/api/v1/feedback", json={"text": "x"}, headers=away).status_code for _ in range(3)
    ] == [404] * 3
    # the address is locked out: signed in or with the right key, it waits out the minute, and the answer
    # is still the plain 404, so the lockout does not mark the path as real
    locked = c.post("/api/v1/feedback", json={"text": "x"}, headers={**away, "x-user": "a"})
    assert_looks_unknown(c, locked)
    assert_looks_unknown(c, c.get(f"{API}/meta", headers={**away, **RK}))
    assert stored_feedback(tt) == {}
    assert (
        c.post("/api/v1/feedback", json={"text": "ok"}, headers={"x-user": "a"}).status_code == 201
    )


def test_mcp_send_feedback_is_checked_too(small_app):
    tt, c = closed(small_app)
    assert handle_send_feedback(tt, {"text": "no request"}) == {"error": FEEDBACK_SIGN_IN}

    @c.app.post("/api/v1/mcp")
    def mcp():
        return handle_send_feedback(tt, {"text": "from an agent"})

    assert c.post("/api/v1/mcp").json() == {"error": FEEDBACK_SIGN_IN}
    assert "id" in c.post("/api/v1/mcp", headers={"x-user": "agent-owner"}).json()
    assert list(stored_feedback(tt)) == ["from an agent"]


# ---- browser events ----
def test_client_events(ctx):
    tt, c = ctx
    body = {
        "events": [
            {
                "code": "render_crash",
                "message": "oops at 10.1.2.3",
                "route": "/p/{id}",
                "detail": {"prefix": "x", "evil": "y"},
            }
        ],
        "session": "abc",
        "release": "web-2",
    }
    r = c.post(f"{API}/client", json=body, headers={"X-Telltale-Client": "web/2.0"})
    assert r.status_code == 202
    g = groups(tt, kind="client_error")[0]
    assert (
        g["code"] == "render_crash"
        and g["route"] == "/p/{id}"
        and g["client_types"] == {"browser": 1}
    )
    s = tt.store.groups.get(g["fingerprint"])["samples"][0]
    assert (
        s["message"] == "oops at [ip]" and s["detail"] == {"prefix": "x"} and s["surface"] == "ui"
    )
    assert s["session"] == "abc" and s["release"] == "web-2" and s["client"]["version"] == "2.0"
    assert c.post(f"{API}/client", json={"events": [{"code": "a"}] * 51}).status_code == 422


def test_intake_refuses_bodies_that_are_not_json(ctx):
    # a text/plain or untyped POST needs no CORS preflight, so another site could send it with a user's cookies
    tt, c = ctx
    body = json.dumps({"events": [{"code": "boom"}], "text": "hi"})
    for path in (f"{API}/client", "/api/v1/feedback"):
        for headers in ({"content-type": "text/plain;charset=UTF-8"}, {}):
            assert c.post(path, content=body, headers=headers).status_code == 415
    assert (
        c.post(
            f"{API}/client", content="not json", headers={"content-type": "application/json"}
        ).status_code
        == 422
    )
    assert samples(tt, kind="client_error") == []
    assert stored_feedback(tt) == {}


def test_intake_rejects_oversize_bodies(ctx):
    tt, c = ctx
    big = json.dumps({"text": "a" * 1_000_000})
    assert (
        c.post(
            "/api/v1/feedback", content=big, headers={"content-type": "application/json"}
        ).status_code
        == 413
    )
    json_type = {"content-type": "application/json"}
    huge = json.dumps({"events": [{"code": "x", "detail": {"prefix": "a" * 1_000_000}}]})
    assert c.post(f"{API}/client", content=huge, headers=json_type).status_code == 413
    ok = {"events": [{"code": "x", "detail": {"prefix": "a" * 20_000}}]}
    assert c.post(f"{API}/client", content=json.dumps(ok), headers=json_type).status_code == 202


def test_a_refused_caller_with_a_big_body_gets_404_not_413(small_app):
    """The size cap must not answer before the gate: a 413 would tell a signed-out caller the route is real."""
    big = json.dumps({"text": "a" * 40_000})
    json_type = {"content-type": "application/json"}
    tt, c = closed(small_app)
    for path in ("/api/v1/feedback", f"{API}/client"):
        assert_looks_unknown(c, c.post(path, content=big, headers=json_type))
        signed_in = c.post(path, content=big, headers={**json_type, "x-user": "alice"})
        assert signed_in.status_code == 413
    tt, open_ = small_app(open_intake=True)
    assert open_.post("/api/v1/feedback", content=big, headers=json_type).status_code == 413
    assert stored_feedback(tt) == {}


def test_client_fields_are_constrained(ctx):
    tt, c = ctx
    body = {
        "session": "ok-session_1",
        "release": "bad release!",
        "events": [
            {
                "code": "Bad Code",
                "route": "/p/{id}",
                "message": "failed for 'demo/private' " + "m" * 400,
            },
            {"code": "ok_code", "route": "/p/alice@example.com/x y"},
            {"code": "lit_route", "route": "/items/browse"},
            {"code": "x" * 80},
        ],
    }
    assert c.post(f"{API}/client", json=body).status_code == 202
    by = {e["code"]: e for e in samples(tt, kind="client_error")}
    assert set(by) == {"client_other", "ok_code", "lit_route"}
    assert by["lit_route"]["route"] == "/items/browse"
    assert by["ok_code"]["route"] == "<client>" and by["ok_code"]["session"] == "ok-session_1"
    assert by["ok_code"]["release"] == "1.0"  # bad client release dropped, server release used


def test_client_timestamps_far_from_now_are_replaced(ctx):
    from telltale.records import ago_iso, norm_ts

    tt, c = ctx
    recent, old = ago_iso(hours=20), ago_iso(days=3)
    c.post(
        f"{API}/client",
        json={"events": [{"code": "recent", "ts": recent}, {"code": "old", "ts": old}]},
    )
    by = {e["code"]: e["ts"] for e in samples(tt)}
    assert by["recent"] == norm_ts(recent) and by["old"] > ago_iso(minutes=5)


def test_distinct_client_codes_capped():
    limits = Limits()
    got = {limits.client_code(f"code_{i}") for i in range(150)}
    assert len(got) == 101 and "client_other" in got
    assert limits.client_code("code_3") == "code_3"


def test_client_route_cannot_create_unlimited_groups(small_app):
    """Route, exception_type and top_frame are caller-supplied and make the fingerprint: 10 new combinations per
    caller and 200 in all a day."""
    tt, c = small_app(user_header=True, proxy_hops=1)
    for sender in range(25):  # 250 signed-in callers' events, every one a new combination
        events = [
            {
                "code": "crash",
                "route": f"/p{sender}",
                "detail": {"top_frame": f"f{i}", "exception_type": "E"},
            }
            for i in range(10 if sender else 12)  # the first caller tries 2 more than its 10
        ]
        headers = {"X-Forwarded-For": f"10.0.0.{sender}", "X-User": f"u{sender}"}
        assert c.post(f"{API}/client", json={"events": events}, headers=headers).status_code == 202
    gs = groups(tt)
    over = [g for g in gs if g["route"] == "<client>"]
    assert len(gs) == 201 and len(over) == 1
    assert tt.store.groups.get(over[0]["fingerprint"])["samples"][0]["detail"] == {}
    assert len([g for g in gs if g["route"] == "/p0"]) == 10


def test_client_events_are_limited_per_sender_by_event_count(small_app):
    tt, c = small_app(proxy_hops=1)

    def post(who, n):
        return c.post(
            f"{API}/client", json={"events": [{"code": "a"}] * n}, headers={"X-Forwarded-For": who}
        ).status_code

    assert [post("10.0.0.1", 50), post("10.0.0.1", 10)] == [202, 202]  # 60 events a minute
    assert post("10.0.0.1", 1) == 429 and post("10.0.0.2", 50) == 202


def test_client_calls_are_limited_per_app_after_the_per_sender_check():
    class Sender:
        actor = "one"

    limits = Limits()
    assert all(limits.allow_client(Sender, 0) for _ in range(2000)) and not limits.allow_client(
        Sender, 0
    )
    limits = Limits()
    assert not any(
        limits.allow_client(Sender, 61) for _ in range(3000)
    )  # refused senders use none of the app's calls
    assert limits.allow_client(current(), 1)  # outside a request


def test_rollup_keys_per_minute_are_capped():
    """Past max_rollup_keys_per_min keys in a minute, a request is counted in one row per status class."""
    from telltale.records import Rollup

    limits = Limits(max_rollup_keys_per_min=2)

    def roll(route, status=200, ts="2026-12-16T10:00:05.000Z"):
        r = Rollup.of(
            "a",
            method="GET",
            route=route,
            status=status,
            surface="ui",
            client_type="browser",
            ms=1,
            error=False,
            ts=ts,
        )
        return limits.rollup(r)

    assert [roll("/a").route, roll("/b").route, roll("/a").route] == ["/a", "/b", "/a"]
    over = roll("/c", status=404)
    assert (over.method, over.route, over.status_class, over.surface, over.client_type) == (
        "",
        "<overflow>",
        "4xx",
        "api",
        "unknown",
    )
    assert roll("/c", ts="2026-12-16T10:01:00.000Z").route == "/c"  # a new minute starts over


def test_rollup_totals_stay_exact_past_the_key_cap(small_app):
    tt, c = small_app(max_rollup_keys_per_min=2)
    paths = ["/api/v1/items/ok", "/api/v1/items/missing", "/api/v1/custom", "/api/v1/nope/x"]
    for ua in ("curl/8.4.0", MOZ):
        for p in paths:
            c.get(p, headers={"User-Agent": ua})
    tt.flush()
    with tt.store.engine.connect() as conn:
        rows = list(conn.execute(sa.select(tt.store.t["rollup"])))
    assert sum(r.count for r in rows) == 8
    over = [r for r in rows if r.route == "<overflow>"]
    assert over and len(rows) - len(over) <= 4  # 2 keys a minute, in at most 2 minutes


def test_rate_limiter_tracks_a_bounded_number_of_keys():
    rl = RateLimiter(1, 3600, max_keys=100)
    for i in range(1000):
        rl.allow(f"k{i}")
    assert len(rl.hits) <= 100
