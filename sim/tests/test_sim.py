"""Tests for the sim framework against a throwaway stdlib app."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

SIM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM))
import lib  # noqa: E402
import run as simrun  # noqa: E402


class App:
    def __init__(self):
        self.seen = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, obj=None, ctype="application/json", raw=None):
                b = raw if raw is not None else json.dumps(obj if obj is not None else {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def handle_any(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n) or b"null") if n else None
                u = urlparse(self.path)
                outer.seen.append(
                    {
                        "m": self.command,
                        "p": u.path,
                        "q": parse_qs(u.query),
                        "body": body,
                        "h": {k.lower(): v for k, v in self.headers.items()},
                    }
                )
                p = u.path
                if p == "/api/v1/hello":
                    return self.send(200, {"ok": 1})
                if p.startswith("/api/v1/items/"):
                    return (
                        self.send(200, {"id": 1})
                        if p[-1].isdigit()
                        else self.send(404, {"detail": "nope"})
                    )
                if p == "/api/v1/search" and self.command == "GET":
                    return self.send(
                        422
                        if "q" not in parse_qs(u.query) and "query" in parse_qs(u.query)
                        else 200,
                        {},
                    )
                if p == "/api/v1/boom":
                    return self.send(500, {"detail": "err"})
                if p in ("/api/v1/feedback",):
                    return self.send(201, {"id": "x"})
                if p == "/api/v1/_telltale/client":
                    return self.send(202, {})
                if p == "/mcp":
                    method = (body or {}).get("method")
                    if method == "initialize":
                        return self.send(200, {"jsonrpc": "2.0", "id": body["id"], "result": {}})
                    if method == "notifications/initialized":
                        return self.send(202, {})
                    return self.send(
                        200,
                        raw=b"event: message\ndata: "
                        + json.dumps(
                            {"jsonrpc": "2.0", "id": body["id"], "result": {"content": []}}
                        ).encode()
                        + b"\n\n",
                        ctype="text/event-stream",
                    )
                self.send(404, {"detail": "unmatched"})

            do_GET = do_POST = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        # a short poll, so close() returns at once
        serve = self.server.serve_forever
        threading.Thread(target=serve, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def app():
    a = App()
    yield a
    a.close()


def test_example_scenario_runs_clean(app):
    results = simrun.run("example", app.url, rounds=2, seed=1)
    s = lib.summarize(results)
    assert s["failed_expectations"] == 0, [r.error for r in results if not r.ok]
    assert s["total"] == len(results) > 30
    assert set(s["by_actor"]) == {"human", "own-client", "script", "claude-code", "mcp-agent"}
    assert s["by_status"]["500"] == 2 and "404" in s["by_status"]


@pytest.fixture(scope="module")
def seen():
    """What the app received from one round of the example scenario, run once for the tests below."""
    a = App()
    simrun.run("example", a.url, rounds=1, seed=1)
    a.close()
    return a.seen


def by_ua(seen, needle):
    return [x for x in seen if needle in x["h"].get("user-agent", "")]


def test_actor_headers(seen):
    human = [x for x in seen if "mozilla" in x["h"].get("user-agent", "").lower()]
    assert human and all(
        x["h"]["x-telltale-client"] == "web/dev" and x["h"]["origin"] == "http://localhost:3000"
        for x in human
    )
    assert by_ua(seen, "myapp-cli/")[0]["p"].startswith("/api/v1/items")
    assert by_ua(seen, "python-requests/")
    assert by_ua(seen, "claude-code/")


def test_mcp_handshake_and_calls(seen):
    mcp = [x for x in seen if x["p"] == "/mcp"]
    methods = [x["body"].get("method") for x in mcp]
    assert methods[0] == "initialize" and methods.count("initialize") == 1  # once per actor
    assert mcp[0]["body"]["params"]["clientInfo"] == {"name": "claude-code", "version": "2.1.0"}
    calls = [x["body"]["params"]["name"] for x in mcp if x["body"].get("method") == "tools/call"]
    assert calls == ["search", "search", "no_such_tool", "send_feedback"]


def test_feedback_and_beacon_shapes(seen):
    fb = [x for x in seen if x["p"] == "/api/v1/feedback"]
    assert fb and all("text" in x["body"] for x in fb)
    beacon = [x for x in seen if x["p"] == "/api/v1/_telltale/client"][0]["body"]
    assert beacon["events"][0]["code"] == "render_crash" and beacon["session"] and beacon["release"]


def test_expectation_failure_reported(app):
    ctx = lib.Context(base=app.url)
    r = lib.Runner(ctx, {"a": lib.python_requests("a")})
    res = r.run_step(lib.Request("a", path="/api/v1/hello", expect={404}))
    assert not res.ok and "expected [404]" in res.error


def test_unreachable_server():
    ctx = lib.Context(base="http://127.0.0.1:1", timeout=1)
    r = lib.Runner(ctx, {"a": lib.python_requests("a")})
    res = r.run_step(lib.Request("a", path="/x"))
    assert res.status is None and not res.ok


def test_cli_exit_codes(app, capsys, tmp_path):
    assert simrun.main(["example", "--base", app.url, "--rounds", "1"]) == 0
    assert '"failed_expectations": 0' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        simrun.main(["nonesuch", "--base", app.url])
    elsewhere = tmp_path / "myapp_scenario.py"  # a scenario file kept outside sim/
    elsewhere.write_text((SIM / "scenarios" / "example.py").read_text())
    assert simrun.main(["--scenario", str(elsewhere), "--base", app.url, "--rounds", "1"]) == 0
    with pytest.raises(SystemExit):
        simrun.main(["--base", app.url])
