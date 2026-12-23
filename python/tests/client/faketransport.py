"""A stand-in for the telltale API, for the client and command tests: canned rows and a handler for
httpx.MockTransport that records each call."""

import json

import httpx

PROPOSAL = {
    "id": "p1",
    "app": "myapp",
    "title": "Search returns nothing",
    "kind": "bug",
    "severity": "high",
    "status": "new",
    "seen_count": 2,
    "issue_title": "Empty search",
    "issue_body": "Details here",
    "public_safe": True,
    "gate_reasons": [],
    "groups": [],
    "feedback": [],
}
META = {
    "api_version": "3",
    "schema_version": 3,
    "telltale_version": "0.2",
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
}
GROUP = {
    "fingerprint": "abc123",
    "app": "myapp",
    "kind": "server_error",
    "code": "http_500",
    "route": "/x",
    "status": "new",
    "count": 4,
    "window_count": 3,
    "error_rate": 0.1,
}
FB = {
    "id": "f1",
    "app": "myapp",
    "ts": "2026-11-20T00:00:00Z",
    "category": "bug",
    "status": "new",
    "page": "/a",
    "text_scrubbed": "it broke",
}


class Fake:
    """Records requests and answers like the API."""

    def __init__(self):
        self.calls = []
        self.proposal = dict(PROPOSAL)
        self.fail = {}  # path -> status

    def __call__(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        self.calls.append(
            (
                request.method,
                path,
                dict(request.url.params),
                body,
                request.headers.get("authorization"),
            )
        )
        if path in self.fail:
            return httpx.Response(self.fail[path], json={"detail": "nope"})
        m = request.method
        if path == "/meta":
            return httpx.Response(200, json=META)
        if path == "/health":
            return httpx.Response(
                200, json={"ok": True, "store": "sql", "buffered": 0, "dropped": 0}
            )
        if path == "/summary":
            return httpx.Response(
                200,
                json={
                    "app": "myapp",
                    "requests": 10,
                    "errors_by_kind": {"server_error": 1},
                    "by_client_type": {"browser": {"requests": 10, "errors": 1}},
                    "top_groups": [GROUP],
                    "feedback": {"new": 1, "total": 2},
                    "proposals": {"new": 1, "total": 1},
                },
            )
        if path == "/queue":
            return httpx.Response(
                200,
                json=[
                    {
                        "type": "proposal",
                        "id": "p1",
                        "app": "myapp",
                        "title": "T",
                        "status": "new",
                        "severity": "high",
                        "ts": "2026-11-20T00:00:00Z",
                    }
                ],
            )
        if path == "/groups":
            return httpx.Response(200, json=[GROUP])
        if path.startswith("/groups/"):
            return httpx.Response(200, json={**GROUP, **(body or {})})
        if path == "/feedback":
            return httpx.Response(200, json=[FB])
        if path.startswith("/feedback/"):
            return httpx.Response(200, json={**FB, **(body or {})})
        if path == "/proposals" and m == "POST":
            return httpx.Response(201, json={**PROPOSAL, **body})
        if path == "/proposals":
            return httpx.Response(200, json=[PROPOSAL])
        if path.startswith("/proposals/"):
            return httpx.Response(200, json={**self.proposal, **(body or {})})
        return httpx.Response(404, json={"detail": "not found"})
