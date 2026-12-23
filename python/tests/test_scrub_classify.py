import json
import pathlib

import pytest

from telltale import actor_hash, classify, scrub, scrub_detail
from telltale.classify import mcp_client, surface

SPEC = pathlib.Path(__file__).resolve().parents[2] / "spec"
SCRUB = json.loads((SPEC / "scrub_cases.json").read_text())
UA = json.loads((SPEC / "ua_cases.json").read_text())


@pytest.mark.parametrize("case", SCRUB, ids=range(len(SCRUB)))
def test_scrub_fixture(case):
    assert scrub(case["input"]) == case["expected"]


@pytest.mark.parametrize("case", UA, ids=range(len(UA)))
def test_ua_fixture(case):
    c = mcp_client(case.get("mcp_client_info")) or classify(
        case["headers"],
        own_clients=case.get("own_clients", ()),
        allowed_origins=["https://app.example.org"],
    )
    got = {
        "type": c.type,
        "name": c.name,
        "version": c.version,
        "surface": surface(c, case["path"], "/mcp"),
    }
    assert got == case["expected"]


def test_scrub_extra_and_limit():
    assert scrub("participant P-00123 saw it", extra=[r"P-\d+"]) == "participant [id] saw it"
    assert scrub("a" * 10 + " x@y.org", limit=12) == "aaaaaaaaaa ["
    assert scrub(None) is None


def test_scrub_detail_allowlist_and_caps():
    d = scrub_detail(
        {
            "query_len": 3,
            "secret": "x",
            "field_names": ["a@b.org", "ok"],
            "top_frame": "x" * 500,
            "prefix": "api",
        },
        allow={"query_len", "field_names", "top_frame", "prefix"},
    )
    assert (
        "secret" not in d and d["field_names"] == ["[email]", "ok"] and len(d["top_frame"]) == 200
    )
    big = scrub_detail(
        {"field_names": ["y" * 200] * 20, "prefix": "p"}, allow={"field_names", "prefix"}
    )
    assert len(json.dumps(big)) <= 2048


def test_actor_hash_rotates_daily_and_is_stable():
    a = actor_hash("s", "1.2.3.4", "2026-11-21")
    assert a == actor_hash("s", "1.2.3.4", "2026-11-21") and len(a) == 12
    assert a != actor_hash("s", "1.2.3.4", "2026-11-22") and a != actor_hash(
        "s", "1.2.3.5", "2026-11-21"
    )


def test_custom_own_clients():
    assert classify({"User-Agent": "labtool/1.0"}, own_clients=("labtool/",)).type == "own_client"


def test_client_names_and_versions_from_headers_must_be_plain_tokens():
    c = classify({"X-Telltale-Client": "web/2.0", "User-Agent": "curl/8.4.0"})
    assert (c.type, c.name, c.version) == ("browser", "web", "2.0")
    c = classify(
        {"X-Telltale-Client": "me@example.org/1.0", "User-Agent": "curl/8.4.0"}
    )  # ignored: the UA decides
    assert (c.type, c.name, c.version) == ("script", "curl", "8.4.0")
    c = classify({"X-Telltale-Client": "labtool/1.0 <b@x.org>"})
    assert (c.name, c.version) == ("labtool", None)
    assert classify({"X-Telltale-Client": "x" * 65 + "/1"}).type == "unknown"
    assert mcp_client({"name": "a@b.org"}) is None


def test_scrub_cuts_its_input_before_any_pattern_runs():
    assert len(scrub("x" * 50_000)) == 4096
    assert scrub("z" * 100 + "@example.com") == "z" * 36 + "[email]"
    assert scrub("x" * 300 + " me@example.org", limit=100) == "x" * 100  # the email is past the cut


def test_scrub_detail_is_flat_and_bounded():
    d = {
        "prefix": "q" * 5000,
        "query_len": 3,
        "param_names": ["a"] * 50 + [{"x": 1}],
        "field_names": {"nested": 1},
        "tool": None,
        "other": "dropped",
    }
    out = scrub_detail(d, {"prefix", "query_len", "param_names", "field_names", "tool"})
    assert len(out["prefix"]) <= 200 and out["query_len"] == 3 and out["tool"] is None
    assert out["param_names"] == ["a"] * 20 and "field_names" not in out and "other" not in out
    many = {f"k{i}": i for i in range(40)}
    assert scrub_detail(many, {f"k{i}" for i in range(40)}) == {f"k{i}": i for i in range(20)}


def test_mask_values_hides_echoed_user_values():
    from telltale.scrub import mask_values

    assert mask_values("Project 'demo/secret_private' not found") == "Project [value] not found"
    assert mask_values("No project demo/secret_private:v1 here") == "No project [value] here"
    assert mask_values('Unknown alias "my-custom"') == "Unknown alias [value]"
    assert mask_values("validation failed") == "validation failed"
    assert mask_values(None) is None
