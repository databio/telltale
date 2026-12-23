"""Synthetic-traffic framework for telltale. stdlib only.

A scenario file (sim/scenarios/example.py, or a file in an app's own repo) defines:

    def actors(ctx) -> dict[str, Actor]          # who sends traffic
    def rounds(ctx) -> Iterable[Step]            # one round of steps (called N times)

Steps are plain objects (Request, Feedback, ClientBeacon, McpCall). Each has an
`actor` (name in the dict) and optional `expect` (set of acceptable statuses).
The runner executes them, checks expectations, and prints a summary.
"""

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

BROWSER_UA: str = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


# ---------------------------------------------------------------- actors
@dataclass
class Actor:
    """A sender of traffic: a name and the headers that identify it."""

    name: str
    headers: dict = field(default_factory=dict)
    mcp_client: dict | None = None  # {"name":..., "version":...} for MCP actors

    def hdrs(self, extra: dict | None = None) -> dict:
        """Return this actor's headers, with `extra` laid over them."""
        h = dict(self.headers)
        if extra:
            h.update(extra)
        return h


def browser_human(origin: str, release: str = "dev", name: str = "human") -> Actor:
    """Make a person in the app's own web UI: Mozilla UA, Origin and X-Telltale-Client: web/<release>."""
    return Actor(
        name,
        {
            "User-Agent": BROWSER_UA,
            "Origin": origin,
            "Referer": origin + "/",
            "X-Telltale-Client": f"web/{release}",
        },
    )


def own_client(ua: str = "myapp-cli/1.0.0", name: str = "own-client") -> Actor:
    """Make the app's own command line client, known by its User-Agent."""
    return Actor(name, {"User-Agent": ua})


def python_requests(name: str = "script") -> Actor:
    """Make a generic script that uses python-requests."""
    return Actor(name, {"User-Agent": "python-requests/2.31.0"})


def claude_code(name: str = "claude-code") -> Actor:
    """Make an agent that calls the HTTP API with a claude-code User-Agent."""
    return Actor(name, {"User-Agent": "claude-code/2.1.0"})


def mcp_client(
    client_name: str = "claude-code", version: str = "2.1.0", name: str | None = None
) -> Actor:
    """Make an agent that talks to the app's MCP endpoint."""
    return Actor(
        name or f"mcp:{client_name}",
        {"User-Agent": f"{client_name}-mcp/{version}"},
        mcp_client={"name": client_name, "version": version},
    )


# ---------------------------------------------------------------- steps
@dataclass
class Step:
    """One thing an actor does. `expect` is the set of acceptable statuses."""

    actor: str
    expect: set[int] | None = None  # acceptable statuses; None = anything


@dataclass
class Request(Step):
    """A plain HTTP request."""

    method: str = "GET"
    path: str = "/"
    params: dict | None = None
    json: object = None
    headers: dict | None = None


@dataclass
class Feedback(Step):
    """A feedback post to the app's feedback route."""

    text: str = ""
    category: str | None = None
    page: str | None = None
    path: str = "/feedback"  # relative to ctx.api_prefix


@dataclass
class ClientBeacon(Step):
    """A batch of browser events sent to the client beacon route."""

    events: list = field(default_factory=list)
    path: str = "/_telltale/client"  # relative to ctx.api_prefix
    release: str = "dev"


@dataclass
class McpCall(Step):
    """One MCP tool call (the session is opened on the actor's first call)."""

    tool: str = ""
    arguments: dict = field(default_factory=dict)


@dataclass
class Context:
    """Where the app is and the state a scenario may use: the random source and the round number."""

    base: str
    api_prefix: str = ""
    mcp_path: str = "/mcp"
    rng: random.Random = field(default_factory=lambda: random.Random(0))
    round: int = 0
    timeout: float = 15.0


@dataclass
class Result:
    """What came back for one step, and whether it met the step's expectation."""

    step: Step
    actor: str
    status: int | None
    ok: bool
    error: str = ""
    desc: str = ""
    ms: int = 0


# ---------------------------------------------------------------- http
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def http(
    method: str, url: str, headers: dict, body: bytes | None = None, timeout: float = 15.0
) -> tuple[int | None, dict, str]:
    """Send one request without following redirects. An HTTP error status is not raised.

    Returns:
        The status, the response headers and the body text. On a connection error the status is
        None and the text is the error.
    """
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        return None, {}, str(e)


def _json_body(obj: Any) -> bytes:
    return json.dumps(obj).encode()


class Runner:
    """Carries out steps for a set of actors against one app."""

    def __init__(self, ctx: Context, actors: dict[str, Actor]) -> None:
        self.ctx, self.actors = ctx, actors
        self._mcp_init: set[str] = set()
        self._rpc_id = 0

    def _url(self, path: str, params: dict | None = None) -> str:
        u = self.ctx.base.rstrip("/") + path
        if params:
            u += "?" + urllib.parse.urlencode(params)
        return u

    def _check(
        self, step: Step, status: int | None, actor: str, desc: str, err: str = "", ms: int = 0
    ) -> Result:
        if status is None:
            return Result(step, actor, None, False, err or "connection error", desc, ms)
        ok = step.expect is None or status in step.expect
        return Result(
            step,
            actor,
            status,
            ok,
            "" if ok else f"expected {sorted(step.expect)}, got {status}",
            desc,
            ms,
        )

    def run_step(self, step: Step) -> Result:
        """Carry out one step and check its status against the step's expectation."""
        actor = self.actors[step.actor]
        t0 = time.time()
        timeout = self.ctx.timeout
        if isinstance(step, Request):
            h = actor.hdrs(step.headers)
            body = None
            if step.json is not None:
                body = _json_body(step.json)
                h.setdefault("Content-Type", "application/json")
            st, _, txt = http(step.method, self._url(step.path, step.params), h, body, timeout)
            desc = f"{step.method} {step.path}"
        elif isinstance(step, Feedback):
            payload = {"text": step.text}
            if step.category:
                payload["category"] = step.category
            if step.page:
                payload["page"] = step.page
            h = actor.hdrs({"Content-Type": "application/json"})
            path = self.ctx.api_prefix + step.path
            st, _, txt = http("POST", self._url(path), h, _json_body(payload), timeout)
            desc = f"POST {path}"
        elif isinstance(step, ClientBeacon):
            h = actor.hdrs({"Content-Type": "application/json"})
            path = self.ctx.api_prefix + step.path
            payload = {
                "events": step.events,
                "session": f"sim-{actor.name}",
                "release": step.release,
            }
            st, _, txt = http("POST", self._url(path), h, _json_body(payload), timeout)
            desc = f"POST {path} ({len(step.events)} events)"
        elif isinstance(step, McpCall):
            st, txt, desc = self._mcp(actor, step)
        else:
            raise TypeError(f"unknown step {step!r}")
        ms = int((time.time() - t0) * 1000)
        return self._check(step, st, step.actor, desc, txt if st is None else "", ms)

    def _mcp(self, actor: Actor, step: McpCall) -> tuple[int | None, str, str]:
        info = actor.mcp_client or {"name": actor.name, "version": "0"}
        h = actor.hdrs(
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        )
        url = self._url(self.ctx.mcp_path)
        timeout = self.ctx.timeout
        if actor.name not in self._mcp_init:
            self._rpc_id += 1
            init = {
                "jsonrpc": "2.0",
                "id": self._rpc_id,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": info},
            }
            st, rh, txt = http("POST", url, h, _json_body(init), timeout)
            if st is None or st >= 400:
                return st, txt, "mcp initialize"
            sid = rh.get("mcp-session-id") or rh.get("Mcp-Session-Id")
            if sid:
                actor.headers["Mcp-Session-Id"] = sid
                h["Mcp-Session-Id"] = sid
            http(
                "POST",
                url,
                h,
                _json_body({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                timeout,
            )
            self._mcp_init.add(actor.name)
        self._rpc_id += 1
        call = {
            "jsonrpc": "2.0",
            "id": self._rpc_id,
            "method": "tools/call",
            "params": {"name": step.tool, "arguments": step.arguments},
        }
        # A JSON-RPC error or tool error still comes back as HTTP 200; report it as 200 (what the server said).
        st, _, txt = http("POST", url, h, _json_body(call), timeout)
        return st, txt, f"mcp tools/call {step.tool}"


def summarize(results: list[Result]) -> dict:
    """Count the results: total, failed expectations, per actor and per status."""
    out = {
        "total": len(results),
        "failed_expectations": sum(1 for r in results if not r.ok),
        "by_actor": {},
        "by_status": {},
    }
    for r in results:
        a = out["by_actor"].setdefault(r.actor, {"requests": 0, "failed": 0})
        a["requests"] += 1
        a["failed"] += 0 if r.ok else 1
        k = str(r.status)
        out["by_status"][k] = out["by_status"].get(k, 0) + 1
    return out
