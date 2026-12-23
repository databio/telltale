"""GET /usage: buckets, time zones, background traffic and the split (SPEC 7), and /summary's request totals."""

from datetime import datetime, timedelta, timezone

import pytest

from ids import iso

HOUR = timedelta(hours=1)
TZ_PROBE = "GET /api/v1/tz-probe"  # 7 requests at 03:30 UTC on the date two days ago
MCP_TRANSPORT = 40  # fixture requests on surface mcp that are not tool calls (POST /mcp)


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def total(u, key=None):
    """Requests over every bucket, or one key's."""
    return sum(
        b["by"].get(key, {}).get("requests", 0) if key else b["requests"] for b in u["buckets"]
    )


def test_usage_shape_and_defaults(api, check):
    r = api.get("/usage")
    assert r.status_code == 200
    check.response(r, "/usage")
    u = r.json()
    assert (u["bucket"], u["by"], u["tz"], u["background"]) == ("day", "surface", "UTC", "exclude")
    assert u["app"] == api.app
    assert (
        timedelta(days=30) <= parse(u["until"]) - parse(u["since"]) <= timedelta(days=30, hours=2)
    )
    assert u["keys"] == ["api", "ui", "mcp"], "ordered by requests, most first"
    for b in u["buckets"]:
        assert sum(v["requests"] for v in b["by"].values()) == b["requests"]
        assert (b["avg_ms"] is None) == (b["requests"] == 0) and (b["max_ms"] is None) == (
            b["requests"] == 0
        )


def test_every_hour_bucket_is_listed(api):
    since = iso(2)
    u = api.get("/usage", since=since).json()
    assert u["bucket"] == "hour", "a window of 7 days or less is cut into hours"
    starts = [parse(b["start"]) for b in u["buckets"]]
    assert starts[0] == parse(u["since"]) == parse(since).replace(minute=0, second=0)
    assert starts[-1] + HOUR == parse(u["until"]) > datetime.now(timezone.utc), (
        "the hour in progress is included"
    )
    assert all(b - a == HOUR for a, b in zip(starts, starts[1:]))
    assert any(b["requests"] == 0 for b in u["buckets"]), "empty hours are listed too"


def test_day_buckets_follow_the_time_zone(api):
    day = (
        datetime.now(timezone.utc) - timedelta(days=2)
    ).date()  # the probe ran at 03:30 UTC that day
    window = {
        "since": f"{day - timedelta(days=1)}T00:00:00Z",
        "until": f"{day + timedelta(days=1)}T00:00:00Z",
    }
    ny = api.get("/usage", **window, bucket="day", by="route", tz="America/New_York").json()
    assert [b["start"] for b in ny["buckets"]] == [str(day - timedelta(days=d)) for d in (2, 1, 0)]
    probe = {b["start"]: b["by"].get(TZ_PROBE, {}).get("requests", 0) for b in ny["buckets"]}
    assert probe == {
        str(day - timedelta(days=2)): 0,
        str(day - timedelta(days=1)): 7,
        str(day): 0,
    }, "03:30 UTC is the evening before in New York"
    utc = api.get("/usage", **window, bucket="day", by="route").json()
    assert [b["start"] for b in utc["buckets"]] == [str(day - timedelta(days=1)), str(day)]
    assert utc["buckets"][1]["by"][TZ_PROBE]["requests"] == 7
    assert total(ny) == total(utc), (
        "the time zone moves requests between days, never adds or drops them"
    )


def test_background_traffic_is_left_out_by_default(api, cfg):
    since = iso(0.5)
    out = api.get("/usage", since=since).json()
    everything = api.get("/usage", since=since, background="include").json()
    assert everything["background"] == "include"
    assert total(out, "mcp") == 2, "on the mcp surface only tool calls count"
    assert total(everything, "mcp") == 2 + MCP_TRANSPORT
    route = cfg["background_route"]
    if not route:
        assert total(everything) - total(out) >= MCP_TRANSPORT
        pytest.skip("--background-route not given: only the MCP rule was checked")
    routes_in = api.get("/usage", since=since, by="route", background="include").json()
    routes_out = api.get("/usage", since=since, by="route").json()
    assert route in routes_in["keys"], f"the fixtures have no requests on {route}"
    assert route not in routes_out["keys"]
    assert total(everything) - total(out) == MCP_TRANSPORT + total(routes_in, route)


def test_usage_with_background_adds_up_to_the_summary(api):
    for days in (60, 2):
        since = iso(days)
        s = api.get("/summary", since=since).json()
        u = api.get("/usage", since=since, background="include").json()
        assert total(u) == s["requests"]


def test_route_split_keeps_the_busiest_8(api):
    since = iso(0.5)
    u = api.get("/usage", since=since, by="route").json()
    assert len(u["keys"]) == 9 and u["keys"][-1] == "other"
    assert u["keys"][:2] == ["GET /api/v1/things/{id}", "GET /api/v1/r0"]
    assert total(u, "other") > 0
    assert total(u) == total(api.get("/usage", since=since).json()), "folding changes no total"
    for b in u["buckets"]:
        assert sum(v["requests"] for v in b["by"].values()) == b["requests"]


def test_client_type_split(api):
    since = iso(0.5)
    u = api.get("/usage", since=since, by="client_type").json()
    assert set(u["keys"]) <= {"script", "browser", "agent"} and u["keys"][0] == "script"
    assert total(u) == total(api.get("/usage", since=since).json())


@pytest.mark.parametrize(
    "params",
    [
        {"bucket": "hour", "since": iso(40)},
        {"bucket": "week"},
        {"by": "user"},
        {"tz": "Mars/Olympus_Mons"},
        {"background": "some"},
        {"since": iso(1), "until": iso(2)},
        {"since": "not-a-date"},
    ],
)
def test_usage_bad_params_are_400(api, params):
    assert api.get("/usage", **params).status_code == 400


def test_summary_says_where_its_error_counts_start(api, check):
    for days in (7, 400):
        r = api.get("/summary", since=iso(days))
        check.response(r, "/summary")
        s = r.json()
        assert parse(s["since"]) <= parse(s["events_since"]) <= parse(s["until"])
