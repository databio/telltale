"""Stand-ins for the reviewer tests: a tiny fake telltale API (reads, GET /meta, GET /queue, POST /proposals
upsert; records POSTs) and a fake `claude` command."""

import json
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

FP_AGENT = "a1b2c3d4e5f60718"
FP_500 = "0f0e0d0c0b0a0908"
FP_OLD = "1111222233334444"
FP_RES = "9999888877776666"
FB_ID = "11111111-2222-3333-4444-555555555555"
USER_TEXT = (
    "I could not find my project after the upload finished and the page just kept spinning forever"
)


def ev(i, **kw):
    e = {
        "id": f"e{i}",
        "app": "myapp",
        "env": "prod",
        "ts": "2026-11-20T10:00:00Z",
        "kind": "request_error",
        "code": "http_422",
        "surface": "api",
        "method": "POST",
        "route": "/api/v1/projects/{namespace}/{project}/search",
        "status": 422,
        "duration_ms": 12,
        "client": {"type": "script", "name": "python-requests", "version": "2.31"},
        "actor": "abcdef123456",
        "authenticated": False,
        "message": "Validation failed",
        "detail": {"field_names": ["q"]},
        "entity_type": "project",
        "entity_id": "acme/secret-cohort",
        "release": "1.2.3",
        "fingerprint": FP_AGENT,
        "request_id": "req-777",
        "session": "sess-xyz",
    }
    e.update(kw)
    return e


def group(fp, **kw):
    g = {
        "fingerprint": fp,
        "app": "myapp",
        "kind": "request_error",
        "code": "http_422",
        "method": "POST",
        "route": "/api/v1/projects/{namespace}/{project}/search",
        "first_seen": "2026-11-01T00:00:00Z",
        "last_seen": "2026-11-20T10:00:00Z",
        "count": 140,
        "window_count": 140,
        "error_rate": 0.31,
        "client_types": {"script": 120, "agent": 20},
        "surfaces": {"api": 140},
        "samples": [f"e{i}" for i in range(7)],
        "status": "new",
        "external_ref": None,
        "note": None,
    }
    g.update(kw)
    return g


def default_data():
    return {
        "meta": {
            "api_version": "1",
            "schema_version": 3,
            "telltale_version": "x",
            "console": True,
            "apps": [
                {
                    "app": "myapp",
                    "repo": "example-org/myapp",
                    "repo_private": False,
                    "private_data": False,
                    "env": "prod",
                }
            ],
        },
        "queue": [
            {
                "type": "proposal",
                "id": "p1",
                "app": "myapp",
                "title": "Old open proposal",
                "status": "new",
                "ts": "x",
            },
            {
                "type": "group",
                "id": FP_AGENT,
                "app": "myapp",
                "title": "g",
                "status": "new",
                "ts": "x",
            },
        ],
        "summary": {
            "app": "myapp",
            "since": "x",
            "until": "y",
            "requests": 4500,
            "errors_by_kind": {"request_error": 200, "server_error": 3},
            "by_client_type": {
                "browser": {"requests": 3000, "errors": 20},
                "script": {"requests": 900, "errors": 150},
            },
            "top_groups": [],
            "feedback": {"new": 1, "total": 4},
            "dropped_records": 0,
        },
        "groups": [
            group(FP_AGENT),
            group(
                FP_500,
                kind="server_error",
                code="exception:KeyError",
                method="GET",
                route="/api/v1/items/{id}",
                count=3,
                window_count=3,
                error_rate=0.001,
                client_types={"browser": 3},
            ),
            group(FP_OLD, status="issued", count=50, window_count=50),
            group(FP_RES, status="resolved", count=5, window_count=5),
        ],
        "details": {
            FP_AGENT: {**group(FP_AGENT), "samples": [ev(i) for i in range(5)]},
            FP_500: {
                **group(FP_500),
                "samples": [
                    ev(
                        10,
                        kind="server_error",
                        status=500,
                        fingerprint=FP_500,
                        message="KeyError at /home/alice/app/myapp/routes.py line 12 for jane@example.org",
                    )
                ],
            },
            FP_OLD: {**group(FP_OLD), "samples": []},
        },
        "feedback": [
            {
                "id": FB_ID,
                "app": "myapp",
                "env": "prod",
                "ts": "2026-11-20T09:00:00Z",
                "text_scrubbed": USER_TEXT,
                "category": "bug",
                "surface": "ui",
                "page": "/{namespace}",
                "client": {"type": "browser"},
                "actor": "abcdef123456",
                "authenticated": True,
                "last_error": FP_500,
                "status": "new",
                "text": "RAW SHOULD NOT LEAK",
                "contact": "jane@example.org",
                "reply": "Thanks Jane Roe, fixed now",
            },
        ],
    }


class FakeApi:
    def __init__(self, data=None, key="secret", admin_key="adminsecret"):
        self.data = data or default_data()
        self.key, self.admin_key = key, admin_key
        self.calls = []
        self.posts = []
        self.stored = {}  # dedupe_key -> proposal
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _auth(self, admin=False):
                got = self.headers.get("Authorization")
                if got not in (f"Bearer {outer.key}", f"Bearer {outer.admin_key}"):
                    self._send(
                        404, {"detail": "Not Found"}
                    )  # as the real API: no access looks like no path
                    return False
                if admin and got != f"Bearer {outer.admin_key}":
                    self._send(403, {"detail": "admin key needed"})
                    return False
                return True

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                outer.calls.append((u.path, {k: v[0] for k, v in q.items()}))
                if not self._auth():
                    return
                d = outer.data
                if u.path.endswith("/meta"):
                    return self._send(200, d["meta"])
                if u.path.endswith("/queue"):
                    return self._send(200, d["queue"])
                if u.path.endswith("/summary"):
                    return self._send(200, d["summary"])
                if u.path.endswith("/groups"):
                    gs = d["groups"]
                    if "status" in q:
                        gs = [g for g in gs if g["status"] == q["status"][0]]
                    return self._send(200, gs)
                if "/groups/" in u.path:
                    fp = u.path.rsplit("/", 1)[1]
                    if fp in d["details"]:
                        return self._send(200, d["details"][fp])
                    return self._send(404, {})
                if u.path.endswith("/feedback"):
                    fb = d["feedback"]
                    if "status" in q:
                        fb = [f for f in fb if f["status"] == q["status"][0]]
                    return self._send(200, fb)
                self._send(404, {})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n))
                outer.posts.append((urlparse(self.path).path, body))
                if not self._auth(admin=True):
                    return
                if not urlparse(self.path).path.endswith("/proposals"):
                    return self._send(404, {"detail": "no"})
                old = outer.stored.get(body["dedupe_key"])
                if old:
                    old["seen_count"] += 1
                    return self._send(200, old)
                outer.stored[body["dedupe_key"]] = prop = {
                    **body,
                    "id": f"id{len(outer.stored)}",
                    "status": "new",
                    "seen_count": 1,
                }
                self._send(201, prop)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        # a short poll, so shutdown() at the end of each test returns at once
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


def make_fake_claude(path: Path, reply: str, is_error=False, log: Path | None = None):
    """A stand-in `claude` that prints a JSON envelope with `reply` as the result."""
    envelope = json.dumps({"type": "result", "is_error": is_error, "result": reply})
    script = "#!/usr/bin/env python3\nimport sys\n"
    if log:
        script += f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n---\\n' + sys.stdin.read() + '\\n===\\n')\n"
    else:
        script += "sys.stdin.read()\n"
    script += f"print({envelope!r})\n"
    path.write_text(script)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path
