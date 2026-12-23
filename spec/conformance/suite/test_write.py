"""PATCH and POST: validation, upsert rules and the issued cascade."""

import re
import uuid

import pytest

from ids import *

URL = "https://github.com/example/repo/issues/42"


def new_proposal(**kw):
    body = {
        "dedupe_key": "w-" + uuid.uuid4().hex[:12],
        "title": "A title",
        "kind": "bug",
        "severity": "medium",
        "summary": "s",
        "suggested_fix": "f",
        "source": "reviewer",
        "issue_title": "it",
        "issue_body": "ib",
        "public_safe": True,
        "gate_reasons": [],
        "evidence": {"fingerprints": [], "feedback_ids": []},
        "run_id": "run-1",
    }
    body.update(kw)
    return body


# ---------------------------------------------------------------- group and feedback patches
def test_patch_group(api, check):
    r = api.patch(
        f"/groups/{G_PATCH}", {"status": "proposed", "external_ref": "ref-1", "note": "looking"}
    )
    assert r.status_code == 200
    check.response(r, "/groups/{fingerprint}", "patch")
    g = api.get(f"/groups/{G_PATCH}").json()
    assert (g["status"], g["external_ref"], g["note"]) == ("proposed", "ref-1", "looking")


def test_patch_group_partial_keeps_other_fields(api):
    api.patch(
        f"/groups/{G_PATCH}", {"status": "proposed", "external_ref": "ref-1", "note": "looking"}
    )
    api.patch(f"/groups/{G_PATCH}", {"note": "second note"})
    g = api.get(f"/groups/{G_PATCH}").json()
    assert g["note"] == "second note" and g["status"] == "proposed" and g["external_ref"] == "ref-1"


@pytest.mark.parametrize(
    "body",
    [
        {"status": None},
        {"status": "bogus"},
        {"status": "dismissed"},
        {"note": "x" * 1001},
        {"external_ref": "x" * 501},
    ],
)
def test_patch_group_validation(api, body):
    assert api.patch(f"/groups/{G_PATCH}", body).status_code in (400, 422)


def test_patch_group_limits_are_inclusive(api):
    assert (
        api.patch(f"/groups/{G_PATCH}", {"note": "n" * 1000, "external_ref": "r" * 500}).status_code
        == 200
    )


def test_patch_group_unknown_is_404(api):
    assert api.patch("/groups/ffffffffffffffff", {"note": "x"}).status_code == 404


def test_patch_feedback(api, check):
    r = api.patch(f"/feedback/{F_PATCH}", {"status": "triaged", "note": "seen"})
    assert r.status_code == 200
    check.response(r, "/feedback/{id}", "patch")
    assert not {"text", "contact", "sender_key"} & set(r.json())
    f = api.get(f"/feedback/{F_PATCH}").json()
    assert (f["status"], f["note"]) == ("triaged", "seen")


def test_patch_feedback_reply_round_trips_and_sets_updated(api, check):
    """A reply is stored apart from the internal note, and every PATCH stamps `updated` (SPEC 7)."""
    before = iso(1 / 1440)  # a minute ago: allows for a server clock a little behind
    r = api.patch(f"/feedback/{F_PATCH}", {"reply": "Fixed in 2.1, thanks!", "note": "internal"})
    assert r.status_code == 200
    check.response(r, "/feedback/{id}", "patch")
    f = r.json()
    assert (f["reply"], f["note"]) == ("Fixed in 2.1, thanks!", "internal")
    assert f["updated"] and f["updated"] >= before
    assert "sender_key" not in f and SENDER_KEY not in r.text
    got = api.get(f"/feedback/{F_PATCH}").json()
    assert (got["reply"], got["updated"]) == ("Fixed in 2.1, thanks!", f["updated"])
    assert api.patch(f"/feedback/{F_PATCH}", {"reply": "r" * 1000}).status_code == 200
    assert api.patch(f"/feedback/{F_PATCH}", {"reply": None}).json()["reply"] is None
    untouched = api.get(f"/feedback/{F_TRIAGED}").json()
    assert untouched.get("reply") is None and untouched.get("updated") is None


@pytest.mark.parametrize(
    "body",
    [
        {"status": None},
        {"status": "bogus"},
        {"status": "ignored"},
        {"note": "x" * 1001},
        {"reply": "x" * 1001},
    ],
)
def test_patch_feedback_validation(api, body):
    assert api.patch(f"/feedback/{F_PATCH}", body).status_code in (400, 422)


def test_patch_feedback_unknown_is_404(api):
    assert api.patch("/feedback/does-not-exist", {"note": "x"}).status_code == 404


# ---------------------------------------------------------------- proposal POST (upsert)
def test_post_creates_201(api, check):
    r = api.post("/proposals", new_proposal())
    assert r.status_code == 201
    check.response(r, "/proposals", "post")
    p = r.json()
    assert re.fullmatch(r"[0-9a-f-]{36}", p["id"])
    assert p["status"] == "new" and p["seen_count"] == 1 and p["source"] == "reviewer"
    assert p["app"] == api.app and p["created"] and p["updated"]
    assert api.get(f"/proposals/{p['id']}").json()["title"] == "A title"


def test_post_defaults(api):
    p = api.post(
        "/proposals",
        {"dedupe_key": "w-min-" + uuid.uuid4().hex[:8], "title": "Only title", "kind": "idea"},
    ).json()
    assert p["source"] == "human" and p["severity"] == "medium" and p["issue_title"] == "Only title"
    assert (
        p["public_safe"] is False
        and p["gate_reasons"] == []
        and p["evidence"] == {"fingerprints": [], "feedback_ids": []}
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"title": "x" * 201},
        {"summary": "x" * 4001},
        {"suggested_fix": "x" * 4001},
        {"issue_body": "x" * 8001},
        {"issue_title": "x" * 201},
        {"dedupe_key": "x" * 101},
        {"title": 5},
        {"public_safe": "maybe"},
        {"evidence": "nope"},
    ],
)
def test_post_wrong_type_or_too_long_is_422(api, patch):
    assert api.post("/proposals", new_proposal(**patch)).status_code == 422


@pytest.mark.parametrize("patch", [{"kind": "bogus"}, {"severity": "urgent"}, {"source": "robot"}])
def test_post_bad_enum_is_400(api, patch):
    assert api.post("/proposals", new_proposal(**patch)).status_code == 400


def test_post_missing_required_field(api):
    for field in ("dedupe_key", "title", "kind"):
        body = new_proposal()
        del body[field]
        assert api.post("/proposals", body).status_code == 422, field


def test_post_limits_are_inclusive(api):
    r = api.post(
        "/proposals",
        new_proposal(
            dedupe_key="k" * 100,
            title="t" * 200,
            summary="s" * 4000,
            suggested_fix="f" * 4000,
            issue_title="i" * 200,
            issue_body="b" * 8000,
        ),
    )
    assert r.status_code == 201


def test_upsert_new_proposal_refreshes_and_counts(api):
    first = api.post(
        "/proposals", new_proposal(dedupe_key="w-refresh", title="v1", run_id="r1")
    ).json()
    r = api.post(
        "/proposals",
        new_proposal(
            dedupe_key="w-refresh", title="v2", summary="s2", severity="high", run_id="r2"
        ),
    )
    assert r.status_code == 200
    p = r.json()
    assert p["id"] == first["id"] and p["status"] == "new"
    assert (p["title"], p["summary"], p["severity"], p["run_id"], p["seen_count"]) == (
        "v2",
        "s2",
        "high",
        "r2",
        2,
    )
    assert (
        api.post("/proposals", new_proposal(dedupe_key="w-refresh", title="v3")).json()[
            "seen_count"
        ]
        == 3
    )


def test_upsert_refreshes_only_what_was_sent(api):
    """A repeat POST changes the fields it carries; a person's note and the fields it leaves out stay."""
    key = "w-partial-" + uuid.uuid4().hex[:8]
    first = api.post(
        "/proposals",
        new_proposal(
            dedupe_key=key, summary="first summary", issue_body="first body", severity="high"
        ),
    ).json()
    api.patch(f"/proposals/{first['id']}", {"note": "a person wrote this"})
    r = api.post("/proposals", {"dedupe_key": key, "title": "second title", "kind": "bug"})
    assert r.status_code == 200
    p = r.json()
    assert p["title"] == "second title" and p["seen_count"] == 2
    assert (p["summary"], p["issue_body"], p["note"], p["source"]) == (
        "first summary",
        "first body",
        "a person wrote this",
        "reviewer",
    )
    assert (p["severity"], p["issue_title"]) == ("high", "it")


def test_upsert_accepted_refreshes_but_stays_accepted(api):
    before = api.get(f"/proposals/{P_ACCEPTED}").json()["seen_count"]
    r = api.post(
        "/proposals",
        new_proposal(dedupe_key="seed-accepted", title="Refreshed title", run_id="run-9"),
    )
    assert r.status_code == 200
    p = r.json()
    assert p["id"] == P_ACCEPTED and p["status"] == "accepted"
    assert (
        p["title"] == "Refreshed title" and p["seen_count"] == before + 1 and p["run_id"] == "run-9"
    )


@pytest.mark.parametrize(
    "key,pid,status",
    [("seed-issued", P_ISSUED, "issued"), ("seed-dismissed", P_DISMISSED, "dismissed")],
)
def test_upsert_closed_proposal_only_counts(api, key, pid, status):
    before = api.get(f"/proposals/{pid}").json()
    r = api.post(
        "/proposals",
        new_proposal(
            dedupe_key=key, title="SHOULD NOT APPLY", summary="NO", severity="high", run_id="run-77"
        ),
    )
    assert r.status_code == 200
    p = r.json()
    assert p["id"] == pid and p["status"] == status
    assert p["seen_count"] == before["seen_count"] + 1 and p["run_id"] == "run-77"
    for field in (
        "title",
        "summary",
        "severity",
        "kind",
        "issue_title",
        "issue_body",
        "external_ref",
        "evidence",
    ):
        assert p[field] == before[field], field


def test_upsert_is_per_app(api, cfg):
    """The same dedupe key in the other app is a separate proposal."""
    if not cfg["other_app"]:
        pytest.skip("--other-app not given")
    key = "w-per-app"
    api.post("/proposals", new_proposal(dedupe_key=key))
    r = api.request(
        "POST",
        "/proposals",
        key="admin",
        json=new_proposal(dedupe_key=key),
        params={"app": cfg["other_app"]},
    )
    assert r.status_code == 201


# ---------------------------------------------------------------- proposal PATCH
def test_patch_proposal(api, check):
    p = api.post("/proposals", new_proposal()).json()
    r = api.patch(
        f"/proposals/{p['id']}",
        {"status": "accepted", "note": "ok", "issue_title": "New title", "issue_body": "New body"},
    )
    assert r.status_code == 200
    check.response(r, "/proposals/{id}", "patch")
    got = api.get(f"/proposals/{p['id']}").json()
    assert (got["status"], got["note"], got["issue_title"], got["issue_body"]) == (
        "accepted",
        "ok",
        "New title",
        "New body",
    )
    assert got["updated"] >= p["updated"]


@pytest.mark.parametrize(
    "body",
    [
        {"status": None},
        {"status": "resolved"},
        {"note": "x" * 1001},
        {"external_ref": "x" * 501},
        {"issue_title": "x" * 201},
        {"issue_body": "x" * 8001},
    ],
)
def test_patch_proposal_validation(api, body):
    p = api.post("/proposals", new_proposal()).json()
    assert api.patch(f"/proposals/{p['id']}", body).status_code in (400, 422)


def test_patch_proposal_unknown_is_404(api):
    assert api.patch("/proposals/does-not-exist", {"note": "x"}).status_code == 404


def test_issued_cascades_to_evidence(api):
    p = api.post(
        "/proposals",
        new_proposal(evidence={"fingerprints": [G_CASCADE], "feedback_ids": [F_CASCADE]}),
    ).json()
    other_group = api.get(f"/groups/{G_RESOLVED}").json()
    r = api.patch(f"/proposals/{p['id']}", {"status": "issued", "external_ref": URL})
    assert (
        r.status_code == 200 and r.json()["status"] == "issued" and r.json()["external_ref"] == URL
    )
    g = api.get(f"/groups/{G_CASCADE}").json()
    f = api.get(f"/feedback/{F_CASCADE}").json()
    assert (g["status"], g["external_ref"]) == ("issued", URL)
    assert (f["status"], f["external_ref"]) == ("issued", URL)
    detail = api.get(f"/proposals/{p['id']}").json()
    assert [x["status"] for x in detail["groups"]] == ["issued"] and [
        x["status"] for x in detail["feedback"]
    ] == ["issued"]
    # unrelated records are untouched
    assert api.get(f"/groups/{G_RESOLVED}").json() == other_group
    # issued evidence leaves the queue
    keys = {(x["type"], x["id"]) for x in api.get("/queue").json()}
    assert ("group", G_CASCADE) not in keys and ("feedback", F_CASCADE) not in keys


def test_status_issued_without_ref_does_not_cascade(api):
    p = api.post(
        "/proposals", new_proposal(evidence={"fingerprints": [G_RESOLVED], "feedback_ids": []})
    ).json()
    api.patch(f"/proposals/{p['id']}", {"status": "issued"})
    assert api.get(f"/groups/{G_RESOLVED}").json()["status"] == "resolved"


def test_dismissing_a_proposal_does_not_cascade(api):
    p = api.post(
        "/proposals", new_proposal(evidence={"fingerprints": [G_PATCH], "feedback_ids": [F_PATCH]})
    ).json()
    before = (
        api.get(f"/groups/{G_PATCH}").json()["status"],
        api.get(f"/feedback/{F_PATCH}").json()["status"],
    )
    api.patch(f"/proposals/{p['id']}", {"status": "dismissed"})
    assert (
        api.get(f"/groups/{G_PATCH}").json()["status"],
        api.get(f"/feedback/{F_PATCH}").json()["status"],
    ) == before


# ---------------------------------------------------------------- writes must be JSON
@pytest.mark.parametrize("method,path", [("POST", "/proposals"), ("PATCH", f"/groups/{G_PATCH}")])
def test_write_that_is_not_json_is_415(api, method, path):
    """A form or plain-text body cannot write, so another site cannot post one without a preflight."""
    before = api.get(f"/groups/{G_PATCH}").json()
    r = api.http.request(
        method,
        path,
        params={"app": api.app},
        content='{"note": "x", "dedupe_key": "w-ct", "title": "t", "kind": "bug"}',
        headers={**api.headers("admin"), "Content-Type": "text/plain"},
    )
    assert r.status_code == 415
    assert api.get(f"/groups/{G_PATCH}").json() == before
