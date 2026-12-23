"""GET /queue: what needs a human."""

from ids import *


def queue(api, **params):
    r = api.get("/queue", **params)
    assert r.status_code == 200
    return r


def keys(rows):
    return {(x["type"], x["id"]) for x in rows}


def test_queue_shape(api, check):
    r = queue(api)
    check.response(r, "/queue")
    for item in r.json():
        assert item["app"] == api.app and item["title"]


def test_queue_contents(api):
    k = keys(queue(api).json())
    assert {
        ("proposal", P_NEW),
        ("proposal", P_ACCEPTED),
        ("group", G_SERVER),
        ("group", G_404),
        ("feedback", F_NEW),
        ("feedback", F_TRIAGED),
    } <= k
    # no default window: old open items are still queued
    assert {("proposal", P_OLD), ("group", G_OLD), ("feedback", F_OLD)} <= k
    # not open: proposal issued/dismissed/duplicate, group resolved/ignored, feedback resolved
    for gone in [
        ("proposal", P_ISSUED),
        ("proposal", P_DISMISSED),
        ("proposal", P_DUPLICATE),
        ("group", G_RESOLVED),
        ("group", G_IGNORED),
        ("feedback", F_RESOLVED),
    ]:
        assert gone not in k, gone


def test_queue_explicit_open_equals_default(api):
    assert queue(api).json() == queue(api, status="open").json()


def test_queue_newest_first(api):
    ts = [x["ts"] for x in queue(api).json()]
    assert ts == sorted(ts, reverse=True)


def test_queue_item_fields(api):
    by = {(x["type"], x["id"]): x for x in queue(api).json()}
    p = by[("proposal", P_NEW)]
    assert p["status"] == "new" and p["severity"] == "high" and p["title"] == "Seed new proposal"
    g = by[("group", G_SERVER)]
    assert g["status"] == "new" and g["count"] >= 3
    assert by[("feedback", F_TRIAGED)]["status"] == "triaged"


def test_queue_limit_and_offset(api):
    full = queue(api).json()
    assert len(full) >= 6
    assert queue(api, limit=2).json() == full[:2]
    assert queue(api, limit=2, offset=2).json() == full[2:4]


def test_queue_since_applies_when_passed(api):
    k = keys(queue(api, since=iso(7)).json())
    assert (
        ("proposal", P_OLD) not in k and ("group", G_OLD) not in k and ("feedback", F_OLD) not in k
    )
    assert ("group", G_SERVER) in k


def test_queue_other_status_filters_every_type(api):
    rows = queue(api, status="resolved").json()
    assert {("group", G_RESOLVED), ("feedback", F_RESOLVED)} <= keys(rows)
    assert all(x["status"] == "resolved" for x in rows)
    rows = queue(api, status="dismissed").json()
    assert ("proposal", P_DISMISSED) in keys(rows) and all(x["status"] == "dismissed" for x in rows)
    assert queue(api, status="no-such-status").json() == []
