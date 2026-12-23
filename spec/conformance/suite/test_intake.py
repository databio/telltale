"""Who may send (SPEC 6.1): the feedback and client-events endpoints take writes only from callers the app lets in.

These tests run only with `--intake MODE`, against an API installed in an app (the standalone API has no intake
endpoints). They need a test login on the server: its actor hook treats the header `X-Conformance-User` as the id of
a signed-in user. MODE says how the server's intake is set up:

- `closed`: the default, no intake hook.
- `open`: `TELLTALE_OPEN_INTAKE=true`.
- `hook`: an intake hook that refuses `X-Conformance-Intake: deny`, raises on `X-Conformance-Intake: raise`, and
  otherwise lets in only signed-in callers.

Writes are checked through the read API with the admin key. The server buffers them, so the tests wait for a note
sent by a caller who is let in, and then check that nothing a refused caller sent is there.
"""

import secrets
import string
import time

import httpx
import pytest


def tag() -> str:
    """A fresh word that scrubbing leaves alone, to find this test's records."""
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(12))


@pytest.fixture(scope="session")
def intake(cfg):
    """An HTTP client at the app's API prefix (where /feedback is). Skips unless --intake is given."""
    if not cfg["intake"]:
        pytest.skip("needs --intake closed|open|hook (an API installed in an app)")
    base = cfg["intake_base"] or cfg["base"].rstrip("/").removesuffix("/_telltale")
    with httpx.Client(base_url=base.rstrip("/"), timeout=30) as http:
        yield http


def needs(cfg, *modes):
    if cfg["intake"] not in modes:
        pytest.skip(f"for --intake {' or '.join(modes)}")


def send(intake, kind, word, user=None, say=None, events=1, raw=None):
    """POST a note (kind "feedback") or a batch of browser errors ("client") carrying `word`."""
    headers = {}
    if user:
        headers["X-Conformance-User"] = user
    if say:
        headers["X-Conformance-Intake"] = say
    if raw is not None:
        return intake.post(
            "/feedback", content=raw, headers={**headers, "Content-Type": "application/json"}
        )
    if kind == "feedback":
        return intake.post("/feedback", json={"text": f"conformance {word}"}, headers=headers)
    body = {"events": [{"code": f"conf_{word}", "message": "conformance"}] * events}
    return intake.post("/_telltale/client", json=body, headers=headers)


@pytest.fixture(scope="session")
def refused(intake):
    """check(r): a refused intake call gets what the same request to a path the app does not have gets (SPEC 6.1):
    the same status, content type, `Allow` header and body. Whatever the app's layout (a catch-all route that
    answers a POST with 405, say), a refused caller cannot tell the route is there."""
    unknown = "/no-such-thing-" + tag()  # under the intake base

    def check(r):
        req = r.request
        probe = intake.request(req.method, unknown, headers=req.headers, content=req.content)
        mine = r.text.replace(req.url.path, "<path>")
        theirs = probe.text.replace(probe.request.url.path, "<path>")
        what = f"{req.method} {req.url.path}"
        assert (r.status_code, r.headers.get("content-type"), r.headers.get("allow"), mine) == (
            probe.status_code,
            probe.headers.get("content-type"),
            probe.headers.get("allow"),
            theirs,
        ), what
        assert not any("telltale" in f"{k}: {v}".lower() for k, v in r.headers.items()), what

    return check


def stored(api):
    """Every word in a stored note, and every browser error code, as the admin key reads them."""
    notes = api.get("/feedback", key="admin", limit=500)
    groups = api.get("/groups", key="admin", kind="client_error", limit=500)
    assert notes.status_code == 200 and groups.status_code == 200
    words = {w for n in notes.json() for w in n["text_scrubbed"].split()}
    return words | {g["code"].removeprefix("conf_") for g in groups.json()}


def settle(api, *words, timeout=30):
    """Wait until every word in `words` is stored (the server flushes its writes now and then)."""
    deadline = time.monotonic() + timeout
    while not set(words) <= (got := stored(api)):
        if time.monotonic() > deadline:
            pytest.fail(f"not stored within {timeout}s: {set(words) - got}")
        time.sleep(0.2)
    return got


def test_a_made_up_path_in_the_api_answers_as_one_outside_it(intake, refused):
    """The other suites compare a caller without access with a made-up path under the API base (conftest.py
    looks_unknown). That is a fair stand-in only if it gets the app's own answer, the same as outside the API."""
    for method in ("GET", "POST", "PATCH"):
        refused(intake.request(method, "/_telltale/no-such-thing-" + tag()))


def test_signed_out_callers_are_refused_and_nothing_is_stored(api, intake, cfg, refused):
    needs(cfg, "closed", "hook")
    away = tag()
    refused(send(intake, "feedback", away))
    refused(send(intake, "client", away))
    # refused before the body is read: a body that is not JSON gets the same answer as at an unknown path
    refused(send(intake, "feedback", away, raw=b"{not json"))
    mine = tag()
    assert send(intake, "feedback", mine, user="conf-alice").status_code == 201
    assert send(intake, "client", mine, user="conf-alice").status_code == 202
    assert away not in settle(api, mine)


def test_a_refused_call_uses_no_share_of_the_limits(api, intake, cfg, refused):
    """Past every per-sender limit (10 notes an hour, 60 browser errors a minute), so a refused call that used them
    would get 429."""
    needs(cfg, "closed", "hook")
    away = tag()
    for _ in range(12):
        refused(send(intake, "feedback", away))
    for _ in range(5):
        refused(send(intake, "client", away, events=50))
    mine = tag()
    assert send(intake, "feedback", mine, user="conf-bob").status_code == 201
    assert away not in settle(api, mine)


def test_the_hook_can_refuse_a_signed_in_caller(api, intake, cfg, refused):
    needs(cfg, "hook")
    away = tag()
    for kind in ("feedback", "client"):
        refused(send(intake, kind, away, user="conf-carol", say="deny"))
        # a hook that raises refuses
        refused(send(intake, kind, away, user="conf-carol", say="raise"))
    mine = tag()
    assert send(intake, "feedback", mine, user="conf-carol").status_code == 201
    assert away not in settle(api, mine)


def test_open_intake_lets_anyone_send(api, intake, cfg):
    needs(cfg, "open")
    anyone = tag()
    assert send(intake, "feedback", anyone).status_code == 201
    assert send(intake, "client", anyone).status_code == 202
    settle(api, anyone)


# ---- a signed-out flood (SPEC 3.1, 6): only against a throwaway server, before the budget tests use up its day ----
def flood(cfg):
    """Skip unless the server is a throwaway one with small budgets: this test sends many requests."""
    if not cfg["flood_ok"]:
        pytest.skip("flood test: needs --flood-ok (a throwaway server; never a live app)")
    for name in ("max_events_per_day", "max_feedback_per_day"):
        if cfg[name] is None or cfg[name] >= 50:
            pytest.skip(f"flood test: needs --{name.replace('_', '-')} below 50")


def misses(api, method):
    """How many request errors with this method are stored, as their groups count them."""
    r = api.get("/groups", key="admin", kind="request_error", limit=500)
    assert r.status_code == 200
    return sum(g["count"] for g in r.json() if g["method"] == method)


def test_a_signed_out_flood_leaves_room_for_signed_in_callers(api, intake, cfg):
    """Signed-out callers share a fifth of each daily budget and never draw on the rest. After they fill it, a
    signed-in caller's event and note are still stored, and so is a new browser error code it sends."""
    flood(cfg)
    share = max(1, cfg["max_events_per_day"] // 5)
    # 4xx events: the same request, so one fingerprint, and the first-of-the-day rule lets in only the first
    path = "/no-such-thing-" + tag()  # outside the API, so the app records it
    for _ in range(share + 5):
        intake.request("DELETE", path)
    flushed(api, intake, "conf-flood")
    before = misses(api, "DELETE")
    assert 1 <= before <= share
    intake.request("DELETE", path, headers={"X-Conformance-User": "conf-flood"})
    flushed(api, intake, "conf-flood")
    assert misses(api, "DELETE") == before + 1
    if cfg["intake"] == "open":  # only then may a signed-out caller send notes and browser errors
        got = [send(intake, "feedback", tag()).status_code for _ in range(4)]
        accepted = got.count(201)
        assert got == [201] * accepted + [429] * (4 - accepted) and accepted < 4
        word = tag()  # one signed-out caller brings in at most 5 new codes a day
        codes = [{"code": f"conf_{word}{i}", "message": "conformance"} for i in "abcdef"]
        assert intake.post("/_telltale/client", json={"events": codes}).status_code == 202
        flushed(api, intake, "conf-flood")
        assert sum(f"{word}{i}" in stored(api) for i in "abcdef") < 6
    mine = tag()
    assert send(intake, "feedback", mine, user="conf-flood").status_code == 201
    assert send(intake, "client", mine, user="conf-flood").status_code == 202
    settle(api, mine)


# ---- daily budgets (SPEC 3.1, 6): these run last, since they use up the server's day ----
def flushed(api, intake, user):
    """Send a note with a fresh word and wait until it is stored, so everything sent before it is written too."""
    word = tag()
    assert send(intake, "feedback", word, user=user).status_code == 201
    settle(api, word)


def stored_count(api, code):
    """How many browser errors with this code are stored, as their group counts them."""
    r = api.get("/groups", key="admin", kind="client_error", limit=500)
    assert r.status_code == 200
    return sum(g["count"] for g in r.json() if g["code"] == code)


def suppressed(api):
    r = api.get("/health")
    assert r.status_code == 200
    return r.json().get("suppressed", 0)


def test_stored_browser_errors_stop_at_the_daily_budget(api, intake, cfg):
    """Past the day's budget of stored events of one kind, a browser error is counted in `suppressed`, not stored."""
    budget = cfg["max_events_per_day"]
    if budget is None:
        pytest.skip("needs --max-events-per-day N (the server's TELLTALE_MAX_EVENTS_PER_DAY)")
    assert budget < 50, "--max-events-per-day must be below 50, so one batch passes it"
    word = tag()
    assert send(intake, "client", word, user="conf-dave", events=50).status_code == 202
    flushed(api, intake, "conf-dave")
    first, before = stored_count(api, f"conf_{word}"), suppressed(api)
    assert 1 <= first <= budget
    # another caller, so no per-caller limit is what stops it
    assert send(intake, "client", word, user="conf-erin", events=50).status_code == 202
    flushed(api, intake, "conf-erin")
    assert stored_count(api, f"conf_{word}") == first
    assert suppressed(api) >= before + 50


def test_feedback_stops_at_the_daily_budget(api, intake, cfg):
    """Past the day's budget of feedback notes every caller gets 429, and nothing more is stored."""
    budget = cfg["max_feedback_per_day"]
    if budget is None:
        pytest.skip("needs --max-feedback-per-day N (the server's TELLTALE_MAX_FEEDBACK_PER_DAY)")
    assert budget < 50, "--max-feedback-per-day must be below 50"
    word = tag()
    # one note from each of many signed-in callers, so no per-caller limit is what stops them
    users = [f"conf-many-{i}" for i in range(budget + 1)]
    got = [send(intake, "feedback", word, user=u).status_code for u in users]
    accepted = got.count(201)
    assert got == [201] * accepted + [429] * (len(got) - accepted)
    late = tag()
    assert send(intake, "feedback", late, user="conf-late").status_code == 429
    if accepted:
        settle(api, word)
    notes = api.get("/feedback", key="admin", limit=500).json()
    assert sum(word in n["text_scrubbed"].split() for n in notes) == accepted
    assert late not in stored(api)
