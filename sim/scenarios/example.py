"""Example scenario, to copy and change. sim/tests/test_sim.py runs it against a fake app with the routes below.

Assumed routes (adjust to your app): GET /api/v1/hello, GET /api/v1/items/{id},
GET /api/v1/search?q=, GET /api/v1/boom (500), POST /api/v1/feedback,
POST /api/v1/_telltale/client, and an MCP endpoint at /mcp with tools `search` and `send_feedback`.
App integrators copy this file into their own repo, swap in real routes, and run it with
`python sim/run.py --scenario PATH`.
"""

from collections.abc import Iterator

from lib import (
    Actor,
    ClientBeacon,
    Context,
    Feedback,
    McpCall,
    Request,
    Step,
    browser_human,
    claude_code,
    mcp_client,
    own_client,
    python_requests,
)

API_PREFIX = "/api/v1"
MCP_PATH = "/mcp"
ORIGIN = "http://localhost:3000"  # an origin the sample app allows


def actors(ctx: Context) -> dict[str, Actor]:
    """Return who sends traffic, by name."""
    return {
        a.name: a
        for a in (
            browser_human(ORIGIN, release="dev"),
            own_client("myapp-cli/1.0.0"),
            python_requests("script"),
            claude_code("claude-code"),
            mcp_client("claude-code", "2.1.0", name="mcp-agent"),
        )
    }


def rounds(ctx: Context) -> Iterator[Step]:
    """Yield the steps of one round."""
    r = ctx.rng
    p = ctx.api_prefix
    # human: healthy traffic, a missing item (404), an empty search (dead end), one broken page
    yield Request("human", method="GET", path=f"{p}/hello", expect={200})
    yield Request("human", method="GET", path=f"{p}/items/{r.randint(1, 5)}", expect={200, 404})
    yield Request("human", method="GET", path=f"{p}/items/does-not-exist", expect={404})
    yield Request(
        "human", method="GET", path=f"{p}/search", params={"q": "zzzz-no-such-thing"}, expect={200}
    )
    yield ClientBeacon(
        "human",
        events=[{"code": "render_crash", "message": "boom in <Chart/>", "route": "/items/{id}"}],
        expect={200, 201, 202, 204},
    )
    if ctx.round % 2 == 0:
        yield Feedback(
            "human",
            text="The search page shows nothing for my query and gives no hint why.",
            category="bug",
            page="/search",
            expect={201, 429},
        )
    # own CLI: fine
    yield Request("own-client", method="GET", path=f"{p}/items/1", expect={200, 404})
    # generic script (maybe an agent): guesses endpoints, sends bad parameters repeatedly
    yield Request("script", method="GET", path=f"{p}/v2/items", expect={404})
    yield Request("script", method="GET", path=f"{p}/api/search", expect={404})
    for _ in range(3):
        yield Request(
            "script", method="GET", path=f"{p}/search", params={"query": "x"}, expect={200, 422}
        )
    # claude-code UA: same kind of trouble, plus a server error
    yield Request("claude-code", method="GET", path=f"{p}/boom", expect={500})
    yield Request(
        "claude-code", method="POST", path=f"{p}/search", json={"nope": 1}, expect={404, 405, 422}
    )
    yield Feedback(
        "claude-code",
        text="Your API had no obvious search endpoint; I tried v2/items and api/search first.",
        category="idea",
        expect={201, 429},
    )
    # MCP agent: working call, failing call, and tool feedback
    yield McpCall("mcp-agent", tool="search", arguments={"q": "hello"})
    yield McpCall("mcp-agent", tool="search", arguments={"q": ""})
    yield McpCall("mcp-agent", tool="no_such_tool", arguments={})
    yield McpCall(
        "mcp-agent",
        tool="send_feedback",
        arguments={"text": "search tool returned nothing for an empty query and did not say why"},
    )
