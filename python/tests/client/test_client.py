from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from faketransport import Fake

from telltale.client import (
    ApiError,
    Client,
    ForbiddenError,
    NotFoundError,
    ValidationError,
    github_issue_url,
)


@pytest.fixture
def pair():
    f = Fake()
    return f, Client("https://x/", "k" * 20, transport=httpx.MockTransport(f))


def test_every_method(pair):
    f, c = pair
    c.meta()
    c.health()
    c.summary()
    c.queue()
    c.groups.list()
    c.events()
    c.groups.get("a")
    c.feedback.list()
    c.feedback.get("f")
    c.proposals.list()
    c.proposals.get("p")
    c.groups.patch("a", status="ignored")
    c.feedback.patch("f", note="n")
    c.proposals.patch("p", status="accepted")
    c.proposals.create({"app": "a", "dedupe_key": "d"})
    assert [(m, p) for m, p, *_ in f.calls] == [
        ("GET", "/meta"),
        ("GET", "/health"),
        ("GET", "/summary"),
        ("GET", "/queue"),
        ("GET", "/groups"),
        ("GET", "/events"),
        ("GET", "/groups/a"),
        ("GET", "/feedback"),
        ("GET", "/feedback/f"),
        ("GET", "/proposals"),
        ("GET", "/proposals/p"),
        ("PATCH", "/groups/a"),
        ("PATCH", "/feedback/f"),
        ("PATCH", "/proposals/p"),
        ("POST", "/proposals"),
    ]


def test_none_params_are_dropped(pair):
    f, c = pair
    c.groups.list(app="a", status=None)
    assert f.calls[-1][2] == {"app": "a"}


def test_prefix_base_url():
    seen = []
    c = Client(
        "https://x/api/_telltale",
        "k",
        transport=httpx.MockTransport(
            lambda r: seen.append(r.url.path) or httpx.Response(200, json={})
        ),
    )
    c.meta()
    assert seen == ["/api/_telltale/meta"]


@pytest.mark.parametrize(
    "status,exc",
    [
        (403, ForbiddenError),
        (404, NotFoundError),
        (422, ValidationError),
        (500, ApiError),
    ],
)
def test_errors(pair, status, exc):
    f, c = pair
    f.fail["/meta"] = status
    with pytest.raises(exc) as e:
        c.meta()
    assert e.value.status == status and "nope" in str(e.value)


def test_unreachable():
    def boom(request):
        raise httpx.ConnectError("down")

    with pytest.raises(ApiError) as e:
        Client("https://x", "k", transport=httpx.MockTransport(boom)).meta()
    assert e.value.status is None


def test_issue_url_basic():
    u = urlparse(github_issue_url("example-org/myapp", "A & B", "line1\nline2", "p-1"))
    q = parse_qs(u.query)
    assert (u.netloc, u.path) == ("github.com", "/example-org/myapp/issues/new")
    assert q["title"] == ["A & B"] and q["labels"] == ["telltale"]
    assert q["body"][0].startswith("line1\nline2") and q["body"][0].endswith(
        "<!-- telltale:id=p-1 -->"
    )


def test_issue_url_trims_long_body():
    url = github_issue_url("a/b", "t", "word " * 5000, "p-9")
    assert len(url) <= 8000
    body = parse_qs(urlparse(url).query)["body"][0]
    assert "trimmed" in body and body.endswith("<!-- telltale:id=p-9 -->")
    url = github_issue_url("a/b", "t", "é&=#" * 3000, "p-9")  # heavy escaping
    assert len(url) <= 8000
