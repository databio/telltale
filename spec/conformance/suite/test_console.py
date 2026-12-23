"""The console is served at /admin/ without a key, only when the server serves it (off by default in an app)."""

import pytest


def test_console(api, cfg, looks_unknown):
    r = api.http.get("/admin/", follow_redirects=True)
    if cfg["expect_console"]:
        assert r.status_code == 200
        assert "text/html" in r.headers["content-type"]
        assert "<html" in r.text.lower()
        assert api.get("/meta", app=False).json()["console"] is True
    else:
        looks_unknown(r)
        looks_unknown(api.http.get("/admin"))
        assert api.get("/meta", app=False).json()["console"] is False


def test_admin_without_slash_redirects(api, cfg):
    if not cfg["expect_console"]:
        pytest.skip("--expect-console not given")
    r = api.http.get("/admin")
    assert r.status_code in (301, 302, 307, 308)
    assert r.headers["location"].split("?")[0].endswith("admin/")


def test_console_needs_no_key_but_api_still_does(api, cfg, looks_unknown):
    if not cfg["expect_console"]:
        pytest.skip("--expect-console not given")
    assert api.http.get("/admin/", follow_redirects=True).status_code == 200
    looks_unknown(api.get("/groups", key="none"))
    looks_unknown(api.http.get("/admin/no-such-file.js"))


def test_console_files_cannot_be_framed_by_other_sites(api, cfg):
    if not cfg["expect_console"]:
        pytest.skip("--expect-console not given")
    h = api.http.get("/admin/", follow_redirects=True).headers
    assert h["x-content-type-options"] == "nosniff"
    assert (
        "frame-ancestors 'self'" in h["content-security-policy"]
        and "default-src 'self'" in h["content-security-policy"]
    )
    assert h["referrer-policy"] == "no-referrer"
