"""Runs the CLI against the real standalone API (`telltale serve`) on SQLite.

The database is filled with the conformance fixtures (../spec/conformance). Run with
`scripts/test-integration.sh cli` at the repo root.
"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_INTEGRATION_TESTS") != "true",
    reason="Integration tests disabled. Set RUN_INTEGRATION_TESTS=true to run.",
)

SUITE = Path(__file__).resolve().parents[3] / "spec" / "conformance" / "suite"
READ, ADMIN = "r" * 20, "a" * 20


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    import uvicorn

    from telltale.api import AppMeta, create_app

    sys.path.insert(0, str(SUITE))
    from seed import seed

    url = f"sqlite:///{tmp_path_factory.mktemp('db') / 'tt.db'}"
    fp = seed(url, "sqlite", "demo")["groups"][0]["fingerprint"]
    app = create_app(
        url,
        read_key=READ,
        admin_key=ADMIN,
        apps=[AppMeta("demo", "example-org/demo", repo_private=True, private_data=False)],
    )
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))  # a free port, held open so nothing else takes it
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    srv = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    t = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.02)
    yield fp, base
    srv.should_exit = True
    t.join(5)


def test_end_to_end(server):
    fp, base = server

    def cli(*argv, key=ADMIN):
        env = {**os.environ, "TT_KEY": key}
        p = subprocess.run(
            [
                sys.executable,
                "-m",
                "telltale.cli",
                "--url",
                base,
                "--key-env",
                "TT_KEY",
                *argv,
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        return p.returncode, p.stdout, p.stderr

    code, out, _ = cli("meta", "--json")
    assert code == 0 and json.loads(out)["api_version"] == "3"
    assert cli("groups")[1].count(fp) == 1
    events = json.loads(cli("events", "--json")[1])
    added_up = json.loads(cli("events", "--by", "client", "--json")[1])
    assert 0 < len(events) == sum(row["events"] for row in added_up)
    assert cli("feedback", "--json")[0] == 0
    assert cli("resolve", fp, key=READ)[0] == 1  # read key cannot write
    assert cli("resolve", fp)[0] == 0
    assert json.loads(cli("group", fp, "--json")[1])["status"] == "resolved"
    # a proposal made through the client, then driven through the CLI
    from telltale.client import Client

    c = Client(base, ADMIN)
    p = c.proposals.create(
        {
            "app": "demo",
            "dedupe_key": "k1",
            "source": "human",
            "title": "T",
            "kind": "bug",
            "severity": "low",
            "summary": "s",
            "suggested_fix": "f",
            "issue_title": "It",
            "issue_body": "Body",
            "evidence": {"fingerprints": [fp], "feedback_ids": []},
            "public_safe": True,
            "gate_reasons": [],
        }
    )
    assert cli("queue")[0] == 0
    code, out, _ = cli("issue", p["id"])
    assert code == 0 and "github.com/example-org/demo/issues/new" in out
    assert cli("link", p["id"], "https://github.com/example-org/demo/issues/7")[0] == 0
    assert c.proposals.get(p["id"])["status"] == "issued"
    assert cli("proposal", "nope-id")[0] == 1
