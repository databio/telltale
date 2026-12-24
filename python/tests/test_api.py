"""The API: who may call it, what an in-app mount serves, the console files, the standalone server's options.
Response shapes and the read/write rules are checked by spec/conformance against the standalone server."""

import argparse
import base64
import json
import secrets
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import ADMIN_KEY, AK, READ_KEY, RK, assert_looks_unknown, make_event, make_feedback

from telltale.api import AppMeta, create_app, create_router
from telltale.api import router as router_mod
from telltale.api.app import apps_from_args, proxy_address
from telltale.api.assertion import AssertionVerifier
from telltale.stores.sql import SqlStore

P = {"dedupe_key": "k1", "title": "Dead end", "kind": "bug", "severity": "high"}
API = "/api/v1/_telltale"


@pytest.fixture
def store(lite):
    """An app's own store (app `a`) in a database that also holds app `b`."""
    st = SqlStore(lite, "a")
    st.write_events(
        [make_event(1, fingerprint="a" * 16), make_event(2, app="b", fingerprint="b" * 16)]
    )
    st.write_feedback([make_feedback(1), make_feedback(2, app="b")])
    return st


def client(store, **kw):
    app = FastAPI()
    app.include_router(create_router(store, **kw))
    return TestClient(app)


# ---- keys ----
def test_key_rules(store):
    with pytest.raises(ValueError):
        create_router(store, read_key="short")
    with pytest.raises(ValueError):
        create_router(store)
    c = client(store, read_key=READ_KEY)  # read-only: writes are 403
    assert c.patch("/groups/" + "a" * 16, headers=RK, json={"note": "n"}).status_code == 403


def test_in_app_mount(small_app):
    tt, c = small_app(read_key=READ_KEY, admin_key=ADMIN_KEY, repo="o/r", repo_private=True)
    m = c.get(f"{API}/meta", headers=RK).json()
    assert m["apps"] == [
        {
            "app": "testapp",
            "repo": "o/r",
            "repo_private": True,
            "private_data": False,
            "env": "test",
            "oldest_hour": None,
        }
    ]
    assert c.post(f"{API}/proposals", headers=AK, json=P).status_code == 201
    assert [i["type"] for i in c.get(f"{API}/queue", headers=RK).json()] == ["proposal"]


@pytest.mark.parametrize(
    "keys,code",
    [
        ({"admin_key": ADMIN_KEY}, 200),
        ({"admin_key": "short"}, 404),
        ({"read_key": READ_KEY, "admin_key": "tiny"}, 404),
        ({}, 404),
    ],
)
def test_in_app_api_needs_a_long_enough_key(small_app, keys, code):
    tt, c = small_app(**keys)
    assert c.get(f"{API}/meta", headers=AK).status_code == code
    assert (
        c.post("/api/v1/feedback", json={"text": "hi"}).status_code == 201
    )  # intake works either way


def test_an_address_with_too_many_refused_calls_is_locked_out_and_the_key_is_never_logged(
    store, caplog
):
    c = client(
        store, read_key=READ_KEY, max_auth_fails_per_min=5, address=proxy_address(1)
    )  # behind one proxy

    def get(ip, key):
        return c.get(
            "/meta", headers={"Authorization": f"Bearer {key}", "X-Forwarded-For": ip}
        ).status_code

    with caplog.at_level("WARNING", logger="telltale"):
        codes = [get("10.0.0.1", f"wrong-key-number-{i}") for i in range(8)]
    assert codes == [404] * 8  # past the limit too: nothing marks the path as real
    assert (
        get("10.0.0.1", READ_KEY) == 404
    )  # locked out: a right guess is not told apart from a wrong one
    assert (
        get("10.0.0.2", READ_KEY) == 200
    )  # another caller behind the same proxy is not locked out
    logged = [r.getMessage() for r in caplog.records]
    assert len(logged) == 1 and "wrong-key" not in logged[0]


# ---- what a caller without access gets: the app's own answer for a path it does not have ----
NO_ACCESS = {
    "no credentials": {},
    "a wrong key": {"Authorization": "Bearer " + "x" * 32},
    "a prefix of the key": {"Authorization": f"Bearer {ADMIN_KEY[:15]}"},
    "the Basic scheme": {"Authorization": f"Basic {ADMIN_KEY}"},
    "a junk assertion": {"X-Telltale-Assertion": "not-a-token"},
}
EVERY_ROUTE = [
    ("GET", "/whoami"),
    ("GET", "/meta"),
    ("GET", "/health"),
    ("GET", "/summary"),
    ("GET", "/queue"),
    ("GET", "/groups"),
    ("GET", "/events"),
    ("GET", "/groups/" + "a" * 16),
    ("GET", "/feedback"),
    ("GET", "/feedback/fb1"),
    ("GET", "/feedback/fb1/image"),
    ("GET", "/proposals"),
    ("GET", "/proposals/p1"),
    ("PATCH", "/groups/" + "a" * 16),
    ("PATCH", "/feedback/fb1"),
    ("PATCH", "/proposals/p1"),
    ("POST", "/proposals"),
]


def test_callers_without_access_get_what_an_unknown_path_gets(small_app):
    tt, c = small_app(
        admin_key=ADMIN_KEY,
        images=True,
        max_auth_fails_per_min=1000,  # this test makes many refused calls; the lockout has its own test
        hooks={"authorize": lambda r: "admin" if r.headers.get("x-admin") == "yes" else None},
    )
    for why, headers in NO_ACCESS.items():
        for method, path in EVERY_ROUTE:
            body = P if method == "POST" else {"note": "x"} if method == "PATCH" else None
            assert_looks_unknown(c, c.request(method, API + path, headers=headers, json=body))
    # the key and the app's login still get in
    assert c.get(f"{API}/whoami", headers=AK).json() == {"access": "admin", "via": "key"}
    assert c.get(f"{API}/whoami", headers={"x-admin": "yes"}).json()["via"] == "app"


def test_a_method_no_route_takes_answers_like_an_unknown_path(small_app):
    tt, c = small_app(admin_key=ADMIN_KEY, console=True)
    for method, path in [
        ("DELETE", f"{API}/meta"),
        ("PUT", f"{API}/groups/" + "a" * 16),
        ("HEAD", f"{API}/whoami"),
        ("POST", f"{API}/admin/"),
        ("GET", f"{API}/client"),
        ("GET", "/api/v1/feedback"),
    ]:
        assert_looks_unknown(c, c.request(method, path, headers=AK))


def test_a_trailing_slash_answers_like_an_unknown_path(small_app):
    """Not the host's slash redirect, which would say a route is there."""
    tt, c = small_app(admin_key=ADMIN_KEY, open_intake=False)
    for method, path in [
        ("GET", f"{API}/meta/"),
        ("GET", f"{API}/groups/" + "a" * 16 + "/"),
        ("POST", "/api/v1/feedback/"),
        ("POST", f"{API}/client/"),
    ]:
        assert_looks_unknown(c, c.request(method, path, follow_redirects=False))
    assert c.get(f"{API}/meta", headers=AK).status_code == 200


def test_install_serves_no_console_unless_turned_on(small_app):
    if not (router_mod.CONSOLE_DIR / "index.html").is_file():
        pytest.skip("no console next to this package")
    tt, c = small_app(admin_key=ADMIN_KEY)
    for path in ("/admin/", "/admin", "/admin/console.js", "/admin/index.html"):
        assert_looks_unknown(c, c.get(API + path, follow_redirects=False))
    assert c.get(f"{API}/meta", headers=AK).json()["console"] is False
    tt, on = small_app(admin_key=ADMIN_KEY, console=True)
    assert on.get(f"{API}/admin/").status_code == 200
    assert on.get(f"{API}/meta", headers=AK).json()["console"] is True
    assert_looks_unknown(on, on.get(f"{API}/admin/nope.js"))


# ---- one app's API does not serve another app ----
def test_an_apps_own_api_serves_no_other_app(store):
    c = client(store, read_key=READ_KEY, admin_key=ADMIN_KEY)
    assert [g["fingerprint"] for g in c.get("/groups", headers=RK).json()] == ["a" * 16]
    assert c.get("/groups?app=a", headers=RK).status_code == 200
    for path in (
        "/groups",
        "/events",
        "/feedback",
        "/proposals",
        "/queue",
        "/summary",
        "/groups/" + "b" * 16,
        "/feedback/fb2",
    ):
        assert c.get(path + "?app=b", headers=RK).status_code == 404, path
    assert c.patch("/feedback/fb2?app=b", headers=AK, json={"note": "x"}).status_code == 404
    assert c.post("/proposals?app=b", headers=AK, json=P).status_code == 404
    assert c.get("/feedback/fb2", headers=RK).status_code == 404
    assert [a["app"] for a in c.get("/meta", headers=RK).json()["apps"]] == ["a"]


def test_events_are_listed_by_time_and_kind(small_app):
    tt, c = small_app(read_key=READ_KEY)
    tt.store.write_events(
        [
            make_event(i, app="testapp", ts=f"2026-12-24T15:{minute}:00Z", kind=kind)
            for i, (minute, kind) in enumerate(
                [("10", "slow_request"), ("20", "server_error"), ("30", "slow_request")]
            )
        ]
    )

    def ids(**params):
        r = c.get(f"{API}/events", headers=RK, params=params)
        return [e["id"] for e in r.json()] if r.status_code == 200 else r.status_code

    day = "2026-12-24"
    assert ids(since=day) == ["e2", "e1", "e0"]
    assert ids(since=day, limit=1, offset=1) == ["e1"]
    assert ids(since=day, kind="slow_request") == ["e2", "e0"]
    assert ids(since=f"{day}T15:20Z", until=f"{day}T15:30Z") == ["e2", "e1"]  # both ends count
    assert ids(since=f"{day}T10:21-05:00", until=f"{day}T10:31-05:00") == ["e2"]
    assert ids(since=day, until="2026-12-23") == 400
    assert ids(since=day, until="noon") == 422
    assert ids(since=day, kind="nope") == 400
    assert_looks_unknown(c, c.get(f"{API}/events"))


def test_feedback_patch_takes_a_reply_and_stamps_updated(store):
    """The API's PATCH stores a reply (up to 1000 characters) and sets `updated`; no answer has the sender key."""
    store.write_feedback([make_feedback(3, sender_key="k" * 16)])
    c = client(store, read_key=READ_KEY, admin_key=ADMIN_KEY)
    r = c.patch("/feedback/fb3", headers=AK, json={"reply": "Fixed in 2.1, thanks!"})
    assert (
        r.status_code == 200
        and r.json()["reply"] == "Fixed in 2.1, thanks!"
        and r.json()["updated"]
    )
    assert c.patch("/feedback/fb3", headers=AK, json={"reply": "x" * 1001}).status_code == 422
    answers = [
        r.json(),
        c.get("/feedback/fb3", headers=RK).json(),
        *c.get("/feedback", headers=RK).json(),
    ]
    assert all("sender_key" not in a for a in answers)
    assert "k" * 16 not in c.get("/feedback", headers=RK).text + c.get("/queue", headers=RK).text


def test_standalone_api_needs_app_when_the_database_holds_several(store):
    c = TestClient(create_app(str(store.engine.url), read_key=READ_KEY))
    assert c.get("/groups", headers=RK).status_code == 400
    assert [g["fingerprint"] for g in c.get("/groups?app=b", headers=RK).json()] == ["b" * 16]
    assert [a["app"] for a in c.get("/meta", headers=RK).json()["apps"]] == ["a", "b"]


def test_standalone_api_with_no_app_at_all_is_400(lite):
    assert (
        TestClient(create_app(lite, read_key=READ_KEY)).get("/groups", headers=RK).status_code
        == 400
    )


# ---- writes ----
def test_json_with_a_charset_is_a_json_write(store):
    c = client(store, admin_key=ADMIN_KEY)
    assert (
        c.post(
            "/proposals",
            content=json.dumps(P),
            headers={**AK, "Content-Type": "application/json; charset=utf-8"},
        ).status_code
        == 201
    )


def test_patch_unknown_enum_value_is_400_other_bad_values_422(store):
    c = client(store, admin_key=ADMIN_KEY)
    g = "/groups/" + "a" * 16
    assert c.patch(g, json={"status": "bogus"}, headers=AK).status_code == 400
    assert c.patch(g, json={"status": None}, headers=AK).status_code == 422
    assert c.patch(g, json={"note": "n" * 1001}, headers=AK).status_code == 422


def test_write_bodies_and_evidence_lists_are_limited(store):
    c = client(store, admin_key=ADMIN_KEY)

    def post(**more):
        return c.post("/proposals", json={**P, **more}, headers=AK).status_code

    assert post(summary="s" * 300_000) == 413
    assert post(evidence={"fingerprints": ["f"] * 201}) == 422
    assert post(evidence={"feedback_ids": ["i" * 201]}) == 422
    assert post(gate_reasons=["r"] * 51) == 422
    assert post(evidence={"fingerprints": ["f"] * 200}, gate_reasons=["r"] * 50) == 201
    big = c.post("/proposals", content=b"x" * 300_000, headers={"Content-Type": "application/json"})
    assert big.status_code == 404  # a caller without a key is refused before the body counts


def test_group_samples_never_come_from_another_app(store):
    grp = store.t["grp"]
    with store.conn() as conn:  # a group row that names another app's event
        conn.execute(
            grp.update()
            .where(grp.c.fingerprint == "a" * 16)
            .values(samples=json.dumps(["e1", "e2"]))
        )
    c = client(store, read_key=READ_KEY)
    assert [e["id"] for e in c.get("/groups/" + "a" * 16, headers=RK).json()["samples"]] == ["e1"]


# ---- the host app's own login (authorize hook) ----
def test_whoami_key_and_app(store):
    seen = []

    async def hook(request):
        seen.append(request.headers.get("authorization"))
        return {"Bearer app-admin-token": "admin", "Bearer app-read-token": "read"}.get(
            request.headers.get("authorization")
        )

    c = client(store, authorize=hook, read_key=READ_KEY, admin_key=ADMIN_KEY)
    assert c.get("/whoami", headers=AK).json() == {"access": "admin", "via": "key"}
    assert c.get("/whoami", headers=RK).json() == {"access": "read", "via": "key"}
    assert seen == []  # telltale keys never reach the hook
    # the app's own bearer is not a telltale key: it falls through to the hook
    assert c.get("/whoami", headers={"Authorization": "Bearer app-admin-token"}).json() == {
        "access": "admin",
        "via": "app",
    }
    assert c.get("/whoami", headers={"Authorization": "Bearer app-read-token"}).json() == {
        "access": "read",
        "via": "app",
    }
    assert c.get("/whoami", headers={"Authorization": "Bearer nope"}).status_code == 404
    assert c.get("/whoami").status_code == 404


def test_hook_read_is_403_on_writes_admin_writes(store):
    c = client(
        store, authorize=lambda r: {"r": "read", "a": "admin"}.get(r.headers.get("x-user"))
    )  # sync hook, cookie-like header
    assert c.get("/meta", headers={"x-user": "r"}).status_code == 200
    assert c.post("/proposals", json=P, headers={"x-user": "r"}).status_code == 403
    assert c.post("/proposals", json=P, headers={"x-user": "a"}).status_code == 201
    assert c.post("/proposals", json=P).status_code == 404
    assert c.get("/meta").status_code == 404


def test_login_based_writes_from_another_site_are_refused(store):
    c = client(
        store,
        authorize=lambda r: "admin" if r.headers.get("x-user") == "a" else None,
        admin_key=ADMIN_KEY,
    )
    g = "/groups/" + "a" * 16
    cross = {"Origin": "https://other.example"}
    assert c.patch(g, json={"note": "x"}, headers={"x-user": "a", **cross}).status_code == 403
    assert c.get(g, headers=AK).json()["note"] is None
    assert (
        c.patch(
            g, json={"note": "own"}, headers={"x-user": "a", "Origin": "http://testserver"}
        ).status_code
        == 200
    )
    assert c.patch(g, json={"note": "no origin"}, headers={"x-user": "a"}).status_code == 200
    assert (
        c.patch(g, json={"note": "key"}, headers={**AK, **cross}).status_code == 200
    )  # a key is not a browser login
    assert c.get(g, headers={"x-user": "a", **cross}).status_code == 200


def test_hook_exceptions_are_none_and_logged_once(store, caplog):
    def boom(request):
        raise RuntimeError("db down")

    c = client(store, authorize=boom, read_key=READ_KEY)
    with caplog.at_level("WARNING", logger="telltale"):
        assert c.get("/meta").status_code == 404
        assert c.get("/meta", headers={"Authorization": "Bearer other-token"}).status_code == 404
        assert c.get("/meta", headers=RK).status_code == 200  # the key still works
    assert len([r for r in caplog.records if "authorize hook" in r.getMessage()]) == 1


def test_authorize_hook_mounts_the_api_without_keys(small_app):
    tt, c = small_app(
        hooks={
            "authorize": lambda r: (
                "admin" if r.headers.get("authorization") == "Bearer app-token" else None
            )
        }
    )
    assert c.get(f"{API}/whoami").status_code == 404
    assert c.get(f"{API}/whoami", headers={"Authorization": "Bearer app-token"}).json() == {
        "access": "admin",
        "via": "app",
    }


# ---- the console files ----
def test_console_files(tmp_path, monkeypatch, lite):
    d = tmp_path / "console"
    (d / "dev").mkdir(parents=True)
    (d / "index.html").write_text("<h1>hi</h1>")
    (d / "boot.js").write_text("1")
    (d / "dev" / "serve.sh").write_text("no")
    (d / ".hidden").write_text("no")
    (tmp_path / "shared.js").write_text("export {}")
    (tmp_path / "secret.txt").write_text("no")
    (d / "telltale-client.js").symlink_to("../shared.js")  # as in a repo checkout
    monkeypatch.setattr(router_mod, "CONSOLE_DIR", d)
    c = TestClient(create_app(lite, read_key=READ_KEY, apps=[AppMeta("a")]))
    assert c.get("/admin/").text == "<h1>hi</h1>"
    assert c.get("/admin/boot.js").status_code == 200
    assert c.get("/admin/telltale-client.js").text == "export {}"
    assert c.get("/admin", follow_redirects=False).headers["location"] == "admin/"
    for path in (
        "..%2fsecret.txt",
        "../secret.txt",
        "%2e%2e/secret.txt",
        "dev/serve.sh",
        ".hidden",
        "nope.css",
        "dev",
    ):
        assert c.get("/admin/" + path).status_code == 404, path
    assert c.get("/meta", headers=RK).json()["console"] is True
    off = TestClient(create_app(lite, read_key=READ_KEY, console=False))
    assert off.get("/admin/").status_code == 404


def test_the_repo_console_is_served_whole():
    """The real console folder: every file the page loads answers 200, also the one that is a link in a checkout."""
    if not (router_mod.CONSOLE_DIR / "index.html").is_file():
        pytest.skip("no console next to this package")
    c = TestClient(create_app("sqlite://", read_key=READ_KEY))
    modules = ("console.js", "ui.js", "inbox.js", "stats.js", "panels.js", "images.js")
    for name in ("", "boot.js", "telltale-client.js", *modules):
        assert c.get("/admin/" + name).status_code == 200, name


# ---- the standalone server's options ----
def test_serve_args():
    a = argparse.Namespace(
        app=["myapp"], repo=["example-org/myapp"], repo_private=False, private_data=True, env="prod"
    )
    assert apps_from_args(a) == [AppMeta("myapp", "example-org/myapp", False, True, "prod")]


# ---- a trusted issuer's signed calls (X-Telltale-Assertion) ----
@pytest.fixture(scope="module")
def issuer_keys():
    from cryptography.hazmat.primitives.asymmetric import rsa

    return [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2)]


def _jwk(priv, kid):
    nums = priv.public_key().public_numbers()

    def b(n):
        return (
            base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big"))
            .rstrip(b"=")
            .decode()
        )

    return {"kty": "RSA", "kid": kid, "n": b(nums.n), "e": b(nums.e), "alg": "RS256"}


def _token(priv, kid, drop=(), **claims):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    def enc(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    now = int(time.time())
    body = {
        "iss": "https://issuer.test",
        "aud": "a",
        "sub": "ada",
        "use": "telltale",
        "jti": secrets.token_hex(8),
        "role": "admin",
        "iat": now,
        "exp": now + 60,
        **claims,
    }
    body = {k: v for k, v in body.items() if k not in drop}
    signing = f"{enc({'alg': 'RS256', 'kid': kid, 'typ': 'JWT'})}.{enc(body)}"
    sig = priv.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
    return signing + "." + base64.urlsafe_b64encode(sig).rstrip(b"=").decode()


def test_signed_assertion_is_admin_as_a_person(store, issuer_keys):
    priv, other = issuer_keys
    keyset, fetched = {"keys": [_jwk(priv, "k1")]}, []

    def fetch(url):
        fetched.append(url)
        return keyset

    c = client(
        store, issuer=AssertionVerifier("https://issuer.test/", "a", fetch=fetch, refetch_s=0)
    )

    def H(tok):
        return {"X-Telltale-Assertion": tok}

    now = int(time.time())
    assert c.get("/whoami", headers=H(_token(priv, "k1"))).json() == {
        "access": "admin",
        "via": "issuer",
    }
    assert fetched == ["https://issuer.test/.well-known/assertion-jwks.json"]
    assert c.get("/feedback/fb1", headers=H(_token(priv, "k1"))).json()["contact"] == "me@x.org"
    patched = c.patch("/feedback/fb1", json={"status": "triaged"}, headers=H(_token(priv, "k1")))
    assert patched.json()["contact"] == "me@x.org"
    bad = {
        "another app": _token(priv, "k1", aud="b"),
        "another issuer": _token(priv, "k1", iss="https://evil.test"),
        "expired": _token(priv, "k1", exp=now - 60, iat=now - 120),
        "not an admin": _token(priv, "k1", role="member"),
        "signed for another service": _token(priv, "k1", use="sierra"),
        "no use": _token(priv, "k1", drop=("use",)),
        "no jti": _token(priv, "k1", drop=("jti",)),
        "forged key": _token(other, "k1"),
        "bad signature": _token(priv, "k1")[:-4] + "AAAA",
        "not a token": "not-a-token",
        "no exp": _token(priv, "k1", drop=("exp",)),
        "no iat": _token(priv, "k1", drop=("iat",)),
        "lives too long": _token(priv, "k1", exp=now + 600),
        "times that are not numbers": _token(priv, "k1", iat=float("nan"), exp=float("nan")),
        "times as text": _token(priv, "k1", iat=str(now), exp=str(now + 60)),
        "from the future": _token(priv, "k1", iat=now + 300, exp=now + 360),
    }
    for why, tok in bad.items():
        assert c.get("/whoami", headers=H(tok)).status_code == 404, why
    assert c.get("/whoami").status_code == 404
    once = _token(priv, "k1")  # good for one call
    assert c.get("/feedback/fb1", headers=H(once)).json()["contact"] == "me@x.org"
    assert c.get("/whoami", headers=H(once)).status_code == 404
    # the issuer changed its key: an unknown kid refetches the key set
    keyset["keys"] = [_jwk(other, "k2")]
    assert c.get("/whoami", headers=H(_token(other, "k2"))).json()["via"] == "issuer"


def test_trusted_issuer_must_be_https(small_app):
    with pytest.raises(ValueError):
        AssertionVerifier("http://issuer.test", "a")
    AssertionVerifier("http://localhost:8000", "a")
    tt, c = small_app(
        trusted_issuer="http://issuer.test"
    )  # in an app: logged, and the API is not mounted
    assert c.get(f"{API}/whoami").status_code == 404
