"""Shared by the unit and the integration tests: sample rows, keys, and a small app's routes."""

from fastapi import HTTPException
from pydantic import BaseModel

from telltale import ClientInfo
from telltale.records import Event, Feedback

READ_KEY, ADMIN_KEY = "read-key-for-tests", "admin-key-for-tests-123"
RK, AK = {"Authorization": f"Bearer {READ_KEY}"}, {"Authorization": f"Bearer {ADMIN_KEY}"}
EPOCH = "2000-01-01T00:00:00Z"


def assert_looks_unknown(c, r, unknown="/api/v1/no-such-thing"):
    """`r` is what the app answers for the same request to a path it does not have: same status, type and body, and
    no header that asks for a key or names telltale. So a caller without access learns nothing about telltale from it.
    """
    probe = c.request(
        r.request.method, unknown, content=r.request.content, headers=r.request.headers
    )
    assert (r.status_code, r.headers.get("content-type"), r.content) == (
        probe.status_code,
        probe.headers.get("content-type"),
        probe.content,
    ), f"{r.request.method} {r.request.url.path}"
    assert r.status_code == 404
    assert "www-authenticate" not in r.headers
    assert not any("telltale" in f"{k}: {v}".lower() for k, v in r.headers.items())


def make_event(i=1, **kw):
    """An event row, as the store takes it."""
    kw = {
        "app": "a",
        "env": "t",
        "kind": "dead_end",
        "code": "x",
        "id": f"e{i}",
        "fingerprint": f"fp{i:014d}",
        "client": ClientInfo("script", "curl"),
        **kw,
    }
    return Event(**kw).to_row()


def make_feedback(i=1, **kw):
    """A feedback row, as the store takes it."""
    kw = {
        "app": "a",
        "env": "t",
        "id": f"fb{i}",
        "text_scrubbed": "hello there",
        "category": "bug",
        "contact": "me@x.org",
        **kw,
    }
    return Feedback(**kw).to_row()


class Item(BaseModel):
    name: str
    size: int


def add_routes(app, tt):
    @app.get("/api/v1/items/{item_id}")
    def get_item(item_id: str):
        if item_id == "missing":
            raise HTTPException(404, "Item not found")
        if item_id == "boom":
            raise KeyError("secret-value-123")
        if item_id == "empty":
            tt.dead_end(
                "search_empty",
                detail={"query_len": 4, "result_count": 0, "ignored_key": "x"},
                entity=("item", item_id),
            )
            return {"results": []}
        return {"id": item_id}

    @app.post("/api/v1/items")
    def make_item(item: Item):
        return item

    @app.get("/api/v1/custom")
    def custom():
        raise HTTPException(418, "teapot")

    return app


def samples(tt, **kw):
    """The newest stored event of every group."""
    tt.flush()
    return [
        tt.store.groups.get(g["fingerprint"])["samples"][0]
        for g in tt.store.groups.list(EPOCH, limit=500, **kw)
    ]
