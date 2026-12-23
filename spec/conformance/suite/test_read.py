"""Read endpoints: shapes, filters, windows and paging."""

import pytest

from ids import *


def fps(rows):
    return [r["fingerprint"] for r in rows]


def test_meta(api, check, cfg):
    r = api.get("/meta", app=False)
    assert r.status_code == 200
    check.response(r, "/meta")
    m = r.json()
    assert m["api_version"] == "3" and m["schema_version"] == 5
    assert cfg["app"] in [a["app"] for a in m["apps"]]
    mine = next(a for a in m["apps"] if a["app"] == cfg["app"])
    assert mine["oldest_hour"] and mine["oldest_hour"].endswith(":00:00Z"), "the seeded hour rows"
    assert m["console"] is bool(cfg["expect_console"])


def test_health(api, check):
    r = api.get("/health", app=False)
    assert r.status_code == 200
    check.response(r, "/health")


def test_summary(api, check):
    r = api.get("/summary")
    assert r.status_code == 200
    check.response(r, "/summary")
    s = r.json()
    assert s["requests"] >= 100
    assert s["errors_by_kind"].get("server_error", 0) >= 3
    assert s["feedback"]["total"] >= 4 and s["feedback"]["new"] >= 2
    assert s["proposals"]["new"] >= 1 and s["proposals"]["total"] >= 5
    assert len(s["top_groups"]) <= 10
    assert G_OLD not in fps(s["top_groups"])


def test_summary_since_narrows_window(api):
    wide = api.get("/summary", since=iso(60)).json()
    narrow = api.get("/summary", since=iso(0.001)).json()
    assert narrow["requests"] < wide["requests"] or wide["requests"] == 0
    assert wide["since"] < narrow["since"]


def test_groups_shape_and_default_window(api, check):
    r = api.get("/groups")
    assert r.status_code == 200
    check.response(r, "/groups")
    rows = r.json()
    assert {G_SERVER, G_404, G_RESOLVED, G_IGNORED} <= set(fps(rows))
    assert G_OLD not in fps(rows), "default window is the last 7 days"
    assert all(x["app"] == api.app for x in rows)


def test_groups_sorted_by_window_count(api):
    rows = api.get("/groups").json()
    counts = [x["window_count"] for x in rows]
    assert counts == sorted(counts, reverse=True)
    assert rows[0]["fingerprint"] == G_SERVER and rows[0]["window_count"] == 3


def test_groups_error_rate(api):
    by = {x["fingerprint"]: x for x in api.get("/groups").json()}
    assert by[G_SERVER]["error_rate"] == pytest.approx(0.03, abs=0.001)
    assert by[G_404]["error_rate"] is None  # no rollup for that route


def test_groups_since_includes_old(api):
    assert G_OLD in fps(api.get("/groups", since=iso(60)).json())


@pytest.mark.parametrize(
    "status,expected,absent",
    [
        ("resolved", G_RESOLVED, G_SERVER),
        ("ignored", G_IGNORED, G_SERVER),
        ("new", G_SERVER, G_RESOLVED),
    ],
)
def test_groups_status_filter(api, status, expected, absent):
    rows = api.get("/groups", status=status).json()
    assert expected in fps(rows) and absent not in fps(rows)
    assert all(x["status"] == status for x in rows)


def test_groups_kind_filter(api):
    rows = api.get("/groups", kind="dead_end").json()
    assert fps(rows) == [G_RESOLVED]


def test_groups_limit_and_offset(api):
    everything = fps(api.get("/groups").json())
    assert len(everything) >= 4
    assert fps(api.get("/groups", limit=1).json()) == everything[:1]
    assert fps(api.get("/groups", limit=2, offset=1).json()) == everything[1:3]
    assert api.get("/groups", offset=1000).json() == []


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 501},
        {"limit": "x"},
        {"offset": -1},
        {"since": "not-a-date"},
        {"status": "bogus"},
        {"kind": "bogus"},
    ],
)
def test_groups_bad_params_are_refused(api, params):
    assert api.get("/groups", **params).status_code in (400, 422)


def test_group_detail(api, check):
    r = api.get(f"/groups/{G_SERVER}")
    assert r.status_code == 200
    check.response(r, "/groups/{fingerprint}")
    g = r.json()
    assert g["count"] == 3 and g["status"] == "new"
    assert len(g["samples"]) == 3
    for ev in g["samples"]:
        check.model(ev, "event")
        assert ev["fingerprint"] == G_SERVER


def test_group_unknown_is_404(api, check):
    r = api.get("/groups/ffffffffffffffff")
    assert r.status_code == 404
    check.component(r.json(), "Error")


def test_feedback_shape_never_leaks_text_or_contact(api, check):
    r = api.get("/feedback")
    assert r.status_code == 200
    check.response(r, "/feedback")
    for row in r.json():
        assert "text" not in row and "contact" not in row and "sender_key" not in row
    body = r.text
    for s in [*CONTACTS, SENDER_KEY]:
        assert s not in body


def test_feedback_default_window(api):
    ids = [x["id"] for x in api.get("/feedback").json()]
    assert {F_NEW, F_TRIAGED, F_RESOLVED} <= set(ids)
    assert F_OLD not in ids
    assert F_OLD in [x["id"] for x in api.get("/feedback", since=iso(60)).json()]


def test_feedback_sorted_newest_first(api):
    rows = api.get("/feedback").json()
    assert [x["ts"] for x in rows] == sorted((x["ts"] for x in rows), reverse=True)


def test_feedback_status_filter_and_paging(api):
    rows = api.get("/feedback", status="triaged").json()
    assert [x["id"] for x in rows] == [F_TRIAGED]
    allrows = [x["id"] for x in api.get("/feedback").json()]
    assert [x["id"] for x in api.get("/feedback", limit=1, offset=1).json()] == allrows[1:2]
    assert api.get("/feedback", status="bogus").status_code in (400, 422)


def test_feedback_one(api, check):
    r = api.get(f"/feedback/{F_NEW}")
    assert r.status_code == 200
    check.response(r, "/feedback/{id}")
    assert r.json()["text_scrubbed"] == "scrubbed one"
    assert "text" not in r.json() and "contact" not in r.json() and "sender_key" not in r.json()
    for s in [*CONTACTS, SENDER_KEY]:
        assert s not in r.text


def test_feedback_unknown_is_404(api):
    assert api.get("/feedback/does-not-exist").status_code == 404


def test_proposals_list(api, check):
    r = api.get("/proposals")
    assert r.status_code == 200
    check.response(r, "/proposals")
    rows = r.json()
    ids = [x["id"] for x in rows]
    assert {P_NEW, P_ACCEPTED, P_ISSUED, P_DISMISSED, P_DUPLICATE} <= set(ids)
    assert P_OLD in ids, "/proposals has no default window"
    assert P_OLD not in [x["id"] for x in api.get("/proposals", since=iso(7)).json()]
    assert [x["updated"] for x in rows] == sorted((x["updated"] for x in rows), reverse=True)


def test_proposals_filters_and_paging(api):
    assert [x["id"] for x in api.get("/proposals", status="issued").json()][:1] == [P_ISSUED]
    assert all(x["status"] == "issued" for x in api.get("/proposals", status="issued").json())
    assert [x["id"] for x in api.get("/proposals", kind="ux").json()] == [P_ACCEPTED]
    assert api.get("/proposals", limit=1).json()[0]["id"] == P_NEW
    assert api.get("/proposals", limit=1, offset=1).json()[0]["id"] == P_ACCEPTED
    assert api.get("/proposals", limit=501).status_code in (400, 422)
    assert api.get("/proposals", status="bogus").status_code in (400, 422)
    assert api.get("/proposals", kind="bogus").status_code in (400, 422)


def test_proposal_detail_includes_evidence(api, check):
    r = api.get(f"/proposals/{P_NEW}")
    assert r.status_code == 200
    check.response(r, "/proposals/{id}")
    p = r.json()
    assert [g["fingerprint"] for g in p["groups"]] == [G_SERVER]
    assert [f["id"] for f in p["feedback"]] == [F_NEW]
    assert not {"text", "contact", "sender_key"} & set(p["feedback"][0])
    assert SENDER_KEY not in r.text
    assert p["evidence"] == {"fingerprints": [G_SERVER], "feedback_ids": [F_NEW]}
    assert p["public_safe"] is True and p["gate_reasons"] == []


def test_proposal_gate_reasons_roundtrip(api):
    p = api.get(f"/proposals/{P_ACCEPTED}").json()
    assert p["public_safe"] is False and p["gate_reasons"] == ["contains a hostname"]


def test_proposal_unknown_is_404(api):
    assert api.get("/proposals/does-not-exist").status_code == 404


def test_app_is_required_when_ambiguous(api, cfg):
    if not cfg["other_app"]:
        pytest.skip("--other-app not given")
    r = api.get("/groups", app=False)
    assert r.status_code == 400
    assert api.get("/groups", app=cfg["other_app"]).status_code == 200
