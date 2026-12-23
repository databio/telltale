"""One problem followed through the whole system, as a user meets it: an app with telltale installed
records failures and a feedback note into Postgres, the API and the `telltale` command show them, the
reviewer turns them into a proposal, and a person links the proposal to a GitHub issue.

Run with scripts/test-integration.sh e2e (repo root), which starts Postgres and sets
RUN_INTEGRATION_TESTS=true and TELLTALE_TEST_PG_URL.
"""

import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa

from telltale.stores.schema import sync_url

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_INTEGRATION_TESTS") != "true",
    reason="Integration tests disabled. Set RUN_INTEGRATION_TESTS=true to run.",
)

READ, ADMIN = "read-key-for-the-system-test", "admin-key-for-the-system-test"
PREFIX = "/api/v1"
ISSUE_URL = "https://github.com/example-org/myapp/issues/7"
GATE_REASON = "names a person"  # what the stand-in model objects to in the draft issue

# A stand-in `claude`: the canned reply for the gate's prompt (it carries a draft issue), else the
# canned analysis.
FAKE_CLAUDE = """#!/usr/bin/env python3
import json, sys
gate = "---- DRAFT ISSUE ----" in sys.stdin.read()
print(json.dumps({"type": "result", "is_error": False, "result": %r if gate else %r}))
"""


def _drop_schema(url):
    eng = sa.create_engine(sync_url(url))
    with eng.begin() as c:
        c.execute(sa.text("DROP SCHEMA IF EXISTS telltale CASCADE"))
    eng.dispose()


def _build_app(db_url):
    from fastapi import FastAPI

    from telltale import Config, Telltale

    tt = Telltale(
        Config(
            app="myapp",
            api_prefix=PREFIX,
            db_url=db_url,
            read_key=READ,
            admin_key=ADMIN,
            repo="example-org/myapp",
            env="test",
            flush_seconds=3600,  # nothing is written until the test flushes
            open_intake=True,  # the app has no login; who may send is tested elsewhere
            console=True,  # off by default in an installed app
        )
    )
    app = FastAPI()

    @app.get(PREFIX + "/items/{item_id}")
    def get_item(item_id: str):
        if item_id == "boom":
            raise KeyError("secret-value-123")
        return {"id": item_id}

    @app.get(PREFIX + "/search")
    def search(q: str):
        tt.dead_end("search_empty", detail={"query_len": len(q), "result_count": 0})
        return {"results": []}

    tt.install(app)
    return tt, app


@pytest.fixture(scope="module")
def system(tmp_path_factory):
    """The app serving on a free port, storing into a clean `telltale` schema that is dropped afterwards.

    Gives `tt`, `base` (the server), `api` (the telltale API's base URL), `cli(*argv, key=ADMIN)` (the
    `telltale` command: exit code and output) and `review(reply, gate_reply)` (one `telltale review run
    --post` with a stand-in model: exit code and its JSON summary).
    """
    import uvicorn

    db_url = os.environ.get("TELLTALE_TEST_PG_URL")
    if not db_url:
        pytest.fail(
            "TELLTALE_TEST_PG_URL is not set: the whole-system test needs the test Postgres"
        )
    _drop_schema(db_url)
    tt, app = _build_app(db_url)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))  # a free port, held open so nothing else takes it
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    api = base + PREFIX + "/_telltale"
    srv = uvicorn.Server(uvicorn.Config(app, log_level="critical"))
    t = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    for _ in range(250):
        if srv.started:
            break
        time.sleep(0.02)
    work = tmp_path_factory.mktemp("reviewer")
    env = {**os.environ, "TT_READ": READ, "TT_ADMIN": ADMIN}

    def cli(*argv, key="TT_ADMIN"):
        cmd = [sys.executable, "-m", "telltale.cli", "--url", api, "--key-env", key, *argv]
        p = subprocess.run(cmd, capture_output=True, text=True, env=env)
        return p.returncode, p.stdout

    def review(reply, gate_reply):
        claude = work / "claude"
        claude.write_text(FAKE_CLAUDE % (json.dumps(gate_reply), json.dumps(reply)))
        claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
        config = work / "reviewer.toml"
        config.write_text(
            f'state_dir = "{work / "state"}"\nclaude_bin = "{claude}"\n'
            f'[[sources]]\napp = "myapp"\nbase_url = "{api}"\n'
            'read_key_env = "TT_READ"\nadmin_key_env = "TT_ADMIN"\n'
        )
        cmd = [sys.executable, "-m", "telltale.cli", "review", "--config", str(config)]
        p = subprocess.run(
            [*cmd, "run", "--post", "--json"], capture_output=True, text=True, env=env
        )
        return p.returncode, json.loads(p.stdout.splitlines()[-1])

    yield SimpleNamespace(tt=tt, base=base, api=api, cli=cli, review=review)
    srv.should_exit = True
    t.join(5)
    _drop_schema(db_url)


EMAIL, TOKEN, CONTACT = "jane@example.org", "ghp_abcdefghij1234567890", "Jane Roe"
SECRETS = (EMAIL, TOKEN, CONTACT, "secret-value-123")  # the last is in the app's exception
HTTPX = {"type": "script", "name": "python-httpx", "version": httpx.__version__}


# the four problems the traffic below causes: kind, code, method, route, count, surface, error rate
PROBLEMS = [
    ("server_error", "exception:KeyError", "GET", PREFIX + "/items/{item_id}", 3, "api", 0.75),
    ("client_error", "render_failed", None, "/items/:id", 2, "ui", None),
    ("dead_end", "search_empty", "GET", PREFIX + "/search", 1, "api", 1.0),
    ("request_error", "http_404", "GET", "<unmatched>", 1, "api", 1.0),
]


def without(record, *keys):
    return {k: v for k, v in record.items() if k not in keys}


def group(kind, code, method, route, count, surface, error_rate):
    """A group as /groups lists it, without its fingerprint, times and sample ids."""
    return {
        "app": "myapp",
        "kind": kind,
        "code": code,
        "method": method,
        "route": route,
        "count": count,
        "client_types": {"script": count},
        "surfaces": {surface: count},
        "status": "new",
        "external_ref": None,
        "note": None,
        "window_count": count,
        "error_rate": error_rate,
    }


def test_a_problem_from_the_app_to_a_linked_issue(system):
    app = system.base + PREFIX  # each call is its own connection: the server closes one after a 500
    with httpx.Client(base_url=system.api, headers={"Authorization": f"Bearer {READ}"}) as http:

        def read(path):
            r = http.get(path)
            assert r.status_code == 200, (path, r.text)
            return r.json()

        # ---- 1. traffic over real HTTP: 8 requests, 5 of them problems ----
        assert httpx.get(app + "/items/1").json() == {"id": "1"}
        assert httpx.get(app + "/nowhere").status_code == 404
        assert httpx.get(app + "/search", params={"q": "zzzz"}).json() == {"results": []}
        seen_in_browser = {
            "code": "render_failed",
            "message": "x is undefined",
            "route": "/items/:id",
        }
        r = httpx.post(app + "/_telltale/client", json={"events": [seen_in_browser] * 2})
        assert (r.status_code, r.json()) == (202, {"accepted": 2})
        assert [httpx.get(app + "/items/boom").status_code for _ in range(3)] == [500] * 3
        note = {
            "text": f"The item page crashed. Mail me at {EMAIL}, my key is {TOKEN}",
            "category": "bug",
            "contact": CONTACT,
        }
        r = httpx.post(app + "/feedback", json=note)
        assert r.status_code == 201
        feedback_id = r.json()["id"]
        # the app records a request after answering it, so one more round trip lets the last one land
        waiting = {"ok": True, "store": "sql", "dropped": 0, "suppressed": 0}
        assert without(read("/health"), "buffered") == waiting and read("/health")["buffered"] > 0
        system.tt.flush()
        assert read("/health") == {**waiting, "buffered": 0}

        # ---- 2. the API, with the read key: one group per problem, the note scrubbed ----
        groups = read("/groups")
        assert {
            g["kind"]: without(g, "fingerprint", "first_seen", "last_seen", "samples")
            for g in groups
        } == {row[0]: group(*row) for row in PROBLEMS}
        fingerprints = {g["kind"]: g["fingerprint"] for g in groups}
        fp = fingerprints["server_error"]
        (note_read,) = read("/feedback")
        assert without(note_read, "ts", "actor") == {
            "app": "myapp",
            "id": feedback_id,
            "text_scrubbed": "The item page crashed. Mail me at [email], my key is [token]",
            "surface": "api",
            "env": "test",
            "category": "bug",
            "page": None,
            "client": HTTPX,
            "authenticated": False,
            "last_error": fp,  # the note came right after the 500s, from the same caller
            "release": None,
            "entity_type": None,
            "entity_id": None,
            "status": "new",
            "external_ref": None,
            "note": None,
            "reply": None,
            "updated": None,
        }
        summary = read("/summary")
        assert without(summary, "since", "until", "events_since", "top_groups") == {
            "app": "myapp",
            "requests": 8,
            "errors_by_kind": {
                "server_error": 3,
                "client_error": 2,
                "dead_end": 1,
                "request_error": 1,
            },
            "by_client_type": {"script": {"requests": 8, "errors": 5}},
            "feedback": {"new": 1, "total": 1},
            "proposals": {"new": 0, "total": 0},
            "dropped_records": 0,
        }
        assert summary["top_groups"] == groups

        # ---- 3. the `telltale` command lists the same queue ----
        queue = read("/queue")
        assert {(i["type"], i["id"]) for i in queue} == {
            *(("group", f) for f in fingerprints.values()),
            ("feedback", feedback_id),
        }
        code, out = system.cli("queue", "--json", key="TT_READ")
        assert code == 0 and json.loads(out) == queue

        # ---- 4. the reviewer: collect, analyze, gate and publish, with a stand-in model ----
        fix = {
            "app": "myapp",
            "title": "Item lookup fails for some ids",
            "kind": "bug",
            "severity": "high",
            "evidence": {"fingerprints": [fp], "feedback_ids": [feedback_id]},
            "summary": "Item lookups answer 500.",
            "suggested_fix": "Handle the missing key.",
            "security_sensitive": False,
            "public_issue": {
                "title": "Item lookup answers 500",
                "body": "What happens: some item lookups fail.\nSuggested fix: handle the missing key.",
            },
        }
        code, run = system.review({"proposals": [fix]}, {"safe": False, "reasons": [GATE_REASON]})
        assert code == 0
        assert without(run, "run", "consoles") == {
            "ok": True,
            "posted": True,
            "proposals": 1,
            "public_safe": 0,
            "queued": 1,
            "errors": [],
        }
        (proposal,) = read("/proposals")
        # the draft passed every fixed check, so the only reason is the model's
        (reason,) = proposal["gate_reasons"]
        assert GATE_REASON in reason
        assert without(proposal, "id", "created", "updated", "dedupe_key", "gate_reasons") == {
            "app": "myapp",
            "source": "reviewer",
            "title": fix["title"],
            "kind": "bug",
            "severity": "high",
            "summary": fix["summary"],
            "suggested_fix": fix["suggested_fix"],
            "evidence": fix["evidence"],
            "issue_title": fix["public_issue"]["title"],
            "issue_body": fix["public_issue"]["body"],
            "public_safe": False,
            "status": "new",
            "external_ref": None,
            "note": None,
            "seen_count": 1,
            "run_id": Path(run["run"]).name,
        }
        assert ("proposal", proposal["id"]) in {(i["type"], i["id"]) for i in read("/queue")}

        # ---- 5. nothing the sender typed, and no contact, in anything the read key can see ----
        seen = [groups, note_read, summary, queue, out, proposal]
        seen += [read(f"/groups/{f}") for f in fingerprints.values()]
        seen += [read(f"/feedback/{feedback_id}"), read(f"/proposals/{proposal['id']}")]
        seen.append((Path(run["run"]) / "digest.json").read_text())  # what the model was shown
        blob = json.dumps(seen)
        assert [s for s in SECRETS if s in blob] == []
        assert '"contact"' not in blob and '"text"' not in blob

        # ---- 6. a person opens the issue and links it, through the command ----
        assert system.cli("link", proposal["id"], ISSUE_URL, key="TT_READ")[0] == 1  # read key
        assert system.cli("link", proposal["id"], ISSUE_URL)[0] == 0
        issued = {"status": "issued", "external_ref": ISSUE_URL}
        assert without(read(f"/proposals/{proposal['id']}"), "updated", "groups", "feedback") == {
            **without(proposal, "updated"),
            **issued,
        }
        assert read("/groups")[0] == {**groups[0], **issued}  # the 500 group, still the busiest
        assert read(f"/feedback/{feedback_id}") == {**note_read, **issued}
        code, out = system.cli("queue", "--json", key="TT_READ")
        assert code == 0
        assert {(i["type"], i["id"]) for i in json.loads(out)} == {
            ("group", f) for kind, f in fingerprints.items() if kind != "server_error"
        }

    # ---- 7. the console (turned on) needs no key; the API does ----
    console = httpx.get(system.api + "/admin/")
    assert console.status_code == 200 and console.headers["content-type"].startswith("text/html")
    assert httpx.get(system.api + "/queue").status_code == 404
