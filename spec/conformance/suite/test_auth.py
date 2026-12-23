"""Keys: a caller without valid credentials gets what a path the server does not have gets (SPEC 7), a read key on
a write -> 403, admin key may read."""

import pytest

from ids import *

GETS = [
    "/meta",
    "/health",
    "/summary",
    "/queue",
    "/groups",
    f"/groups/{G_SERVER}",
    "/feedback",
    f"/feedback/{F_NEW}",
    "/proposals",
    f"/proposals/{P_NEW}",
]
WRITES = [
    ("PATCH", f"/groups/{G_PATCH}", {"note": "x"}),
    ("PATCH", f"/feedback/{F_PATCH}", {"note": "x"}),
    ("PATCH", f"/proposals/{P_NEW}", {"note": "x"}),
    (
        "POST",
        "/proposals",
        {"dedupe_key": "auth-test", "title": "t", "kind": "bug", "severity": "low"},
    ),
]


@pytest.mark.parametrize("path", GETS)
def test_no_key_looks_like_an_unknown_path(api, looks_unknown, path):
    looks_unknown(api.get(path, key="none"))


@pytest.mark.parametrize("path", GETS)
def test_wrong_key_looks_like_an_unknown_path(api, looks_unknown, path):
    looks_unknown(api.get(path, key="x" * 32))


def test_truncated_key_looks_like_an_unknown_path(api, cfg, looks_unknown):
    """A key must match exactly; a short prefix of the real key is refused."""
    looks_unknown(api.get("/meta", key=cfg["read_key"][:15]))
    looks_unknown(api.get("/meta", key=cfg["admin_key"][:15]))


def test_basic_scheme_looks_like_an_unknown_path(api, cfg, looks_unknown):
    r = api.http.get(
        "/meta", headers={"Authorization": f"Basic {cfg['read_key']}"}, params={"app": api.app}
    )
    looks_unknown(r)


@pytest.mark.parametrize(
    "method,path",
    [("DELETE", "/meta"), ("PUT", f"/groups/{G_SERVER}"), ("POST", "/whoami"), ("HEAD", "/whoami")],
)
def test_a_method_no_route_takes_looks_like_an_unknown_path(api, looks_unknown, method, path):
    """Even with a key: a 405 would say the path is real."""
    looks_unknown(api.request(method, path, key="admin"))


@pytest.mark.parametrize("path", GETS)
def test_read_and_admin_keys_may_read(api, path):
    assert api.get(path, key="read").status_code == 200
    assert api.get(path, key="admin").status_code == 200


@pytest.mark.parametrize("path", ["/meta/", f"/groups/{G_SERVER}/"])
def test_a_trailing_slash_without_key_looks_like_an_unknown_path(api, looks_unknown, path):
    """No slash redirect either: it would say the path is real."""
    looks_unknown(api.get(path, key="none"))


@pytest.mark.parametrize("method,path,body", WRITES)
def test_write_without_key_looks_like_an_unknown_path(api, looks_unknown, method, path, body):
    looks_unknown(api.request(method, path, key="none", json=body))


@pytest.mark.parametrize("method,path,body", WRITES)
def test_write_with_wrong_key_looks_like_an_unknown_path(api, looks_unknown, method, path, body):
    looks_unknown(api.request(method, path, key="y" * 32, json=body))


@pytest.mark.parametrize("method,path,body", WRITES)
def test_read_key_on_write_is_403(api, check, method, path, body):
    before = api.get(path).json()
    r = api.request(method, path, key="read", json=body)
    assert r.status_code == 403
    check.component(r.json(), "Error")
    assert api.get(path).json() == before, "a refused write changed something"


def test_whoami_with_keys(api, check):
    r = api.get("/whoami", key="admin", app=False)
    assert r.status_code == 200
    check.component(r.json(), "Whoami")
    assert r.json() == {"access": "admin", "via": "key"}
    r = api.get("/whoami", key="read", app=False)
    assert r.json() == {"access": "read", "via": "key"}


def test_whoami_without_credentials_looks_like_an_unknown_path(api, looks_unknown):
    looks_unknown(api.get("/whoami", key="none", app=False))
    looks_unknown(api.get("/whoami", key="z" * 32, app=False))


# ---------------------------------------------------------------- one app's records are not reachable through another
def other(record_id):
    """The same fixture record in --other-app (seed.py stores it with a leading `e`)."""
    return "e" + record_id[1:]


@pytest.mark.parametrize(
    "path",
    [f"/groups/{other(G_SERVER)}", f"/feedback/{other(F_NEW)}", f"/proposals/{other(P_NEW)}"],
)
def test_other_apps_record_is_404(api, cfg, path):
    if not cfg["other_app"]:
        pytest.skip("--other-app not given")
    assert api.get(path, app=cfg["other_app"]).status_code == 200
    assert api.get(path).status_code == 404
    assert api.patch(path, {"note": "from the wrong app"}).status_code == 404
    assert api.get(path, app=cfg["other_app"]).json()["note"] is None
