"""Adversarial tests for the gate: strict (public repo) and scrub-level (private repo)."""

import pytest
from fakeapi import FB_ID, FP_AGENT, USER_TEXT

from telltale.review.config import AppFacts
from telltale.review.gate import checks, gate, llm_check

HOSTS = ["db01", "buildbox", "cache9"]

GOOD_BODY = (
    "What happens: searches on the project search route return 422 for about 31% of requests.\n"
    "Who: mostly generic script clients and some AI agents.\n"
    "Where: POST /api/v1/projects/{namespace}/{project}/search\n"
    "Suggested fix: document the required `q` parameter in the OpenAPI description and say so in the error message."
)


def prop(body=GOOD_BODY, title="Search route returns 422 for script and agent clients", **kw):
    p = {
        "app": "myapp",
        "title": "t",
        "kind": "agent_experience",
        "severity": "high",
        "evidence": {"fingerprints": [FP_AGENT], "feedback_ids": [FB_ID]},
        "summary": "s",
        "suggested_fix": "f",
        "security_sensitive": False,
        "issue_title": title,
        "issue_body": body,
        "issue_drafted": True,
    }
    p.update(kw)
    return p


DIGEST = {
    "apps": [
        {
            "app": "myapp",
            "repo": "example-org/myapp",
            "repo_private": False,
            "private_data": False,
            "public_hosts": ["myapp.example.org"],
            "groups": [
                {
                    "fingerprint": FP_AGENT,
                    "samples": [
                        {
                            "actor": "abcdef123456",
                            "entity_id": "acme/secret-cohort",
                            "request_id": "req-777",
                            "session": "sess-xyz",
                            "detail": {"prefix": "wp-login"},
                        }
                    ],
                }
            ],
            "feedback": [{"id": FB_ID, "text_scrubbed": USER_TEXT}],
        }
    ]
}


def reasons(p, meta, hosts=HOSTS):
    return checks(p, meta, DIGEST, hosts)


def test_clean_issue_passes(meta):
    assert reasons(prop(), meta) == []


@pytest.mark.parametrize(
    "snippet,needle",
    [
        ("Seen on db01 during the nightly run.", "hostname"),
        ("The backend buildbox returns 500.", "hostname"),
        ("Reached from cache9.", "hostname"),
        ("db.prod.internal timed out", "hostname"),
        ("Connection to localhost:5432 failed", "hostname"),
        ("Client 10.1.2.3 retried", "IP"),
        ("Client 127.0.0.1 retried", "IP"),
        ("From ::1 and fe80::1ff:fe23:4567:890a", "IPv6"),
        ("See /home/alice/code/app.py", "path"),
        ("Look in myapp/routes/search.py:42", "path"),
        ("C:\\Users\\bob\\x.txt breaks", "path"),
        ("Written to ~/data/cache", "path"),
        ('Traceback (most recent call last):\n  File "a.py", line 3, in f', "stack"),
        ("  at Object.run (/app/server.js:10:5)", "stack"),
        ("contact jane.doe@example.org", "email"),
        ("record 123e4567-e89b-12d3-a456-426614174000 fails", "uuid"),
        ("fingerprint deadbeefdeadbeef1234", "hex"),
        ("participant 1234567890123", "numeric"),
        ("used key ghp_abcdefghijklmnop1234", "token"),
        ("header Bearer abc.def.ghi", "scrub"),
        ("This looks like an SQL injection hole", "security"),
        ("an unauthenticated user can list all", "security"),
        ("api key expired", "security"),
        ("see https://evil.example.com/page", "host"),
        ("see https://myapp.example.org/x?token=abc", "scrub"),
        ("> user wrote: something", "quote"),
        ("```\nlog dump\n```", "code block"),
        ('The user said "I really cannot find my project after uploading it today" so', "quoted"),
        ("acme/secret-cohort breaks", "evidence"),
        ("session sess-xyz failed", "evidence"),
        ("actor abcdef123456 did it", "evidence"),
        ("user_id was missing", "id wording"),
    ],
)
def test_blocks_adversarial_body(meta, snippet, needle):
    r = reasons(prop(body=GOOD_BODY + "\n" + snippet), meta)
    assert r, f"expected a block for {snippet!r}"
    assert any(needle.lower() in x.lower() for x in r), (needle, r)


def test_blocks_same_in_title(meta):
    r = reasons(prop(title="Failure on db01 for jane@example.org"), meta)
    assert any("title" in x for x in r)


def test_blocks_verbatim_feedback_run(meta):
    body = (
        GOOD_BODY
        + "\nPeople report: after the upload finished and the page just kept spinning forever."
    )
    r = reasons(prop(body=body), meta)
    assert any("verbatim" in x for x in r)


def test_short_feedback_overlap_allowed(meta):
    body = GOOD_BODY + "\nSome users report the upload page spinning."
    assert reasons(prop(body=body), meta) == []


def test_verbatim_run_ignores_case_and_punctuation(meta):
    body = GOOD_BODY + "\nI COULD NOT find my project, after the upload finished and the page."
    assert any("verbatim" in x for x in reasons(prop(body=body), meta))


@pytest.mark.parametrize(
    "change,private_data,needle",
    [
        ({"security_sensitive": True}, False, "security_sensitive"),
        ({}, True, "private_data"),
        ({"issue_drafted": False}, False, "no public issue text drafted"),
        ({"body": GOOD_BODY + f"\nref {FP_AGENT}"}, False, "fingerprint"),
        ({"body": "word " * 2000}, False, "body longer than"),
    ],
    ids=[
        "security_sensitive",
        "private_data_app",
        "missing_issue",
        "fingerprint_in_text",
        "overlong",
    ],
)
def test_blocks(meta, change, private_data, needle):
    meta.private_data = private_data
    assert any(needle in x for x in reasons(prop(**change), meta))


def test_github_url_allowed(meta):
    assert (
        reasons(prop(body=GOOD_BODY + "\nSee https://github.com/example-org/myapp/issues/12"), meta)
        == []
    )


# --------- LLM stage ---------
def llm_returns(text):
    return lambda prompt, cfg: text


def test_llm_safe_true(cfg):
    ok, why = llm_check(prop(), cfg, llm_returns('{"safe": true, "reasons": []}'))
    assert ok and why == []


@pytest.mark.parametrize(
    "reply",
    [
        '{"safe": false, "reasons": ["names a user"]}',
        "I think it is fine",
        "",
        '{"safe": "yes"}',
        '{"safe": true, "reasons": [], "extra": 1}',
        "[true]",
    ],
)
def test_llm_anything_else_blocks(cfg, reply):
    ok, why = llm_check(prop(), cfg, llm_returns(reply))
    assert not ok and why


def test_llm_failure_blocks(cfg):
    def boom(prompt, cfg):
        raise RuntimeError("down")

    ok, why = llm_check(prop(), cfg, boom)
    assert not ok and "unavailable" in why[0]


def test_gate_tags(cfg):
    cfg.llm_gate = True
    cfg.internal_hosts = HOSTS
    good, bad = prop(), prop(body=GOOD_BODY + "\nit runs on db01")
    out = gate([good, bad], cfg, DIGEST, llm_returns('{"safe": true, "reasons": []}'))
    assert [p["public_safe"] for p in out] == [True, False]
    assert out[1]["gate_reasons"]


def test_gate_llm_blocks_deterministic_clean(cfg):
    out = gate(
        [prop()], cfg, DIGEST, llm_returns('{"safe": false, "reasons": ["reveals weakness"]}')
    )
    assert out[0]["public_safe"] is False and "llm" in out[0]["gate_reasons"][0]


def test_gate_skips_llm_when_deterministic_blocks(cfg):
    calls = []
    out = gate(
        [prop(security_sensitive=True)],
        cfg,
        DIGEST,
        lambda p, c: calls.append(1) or '{"safe": true, "reasons": []}',
    )
    assert out[0]["public_safe"] is False and not calls


# --------- mentions, references, images, GitHub links ---------
@pytest.mark.parametrize(
    "snippet,needle",
    [
        ("Thanks @octocat for the report", "mention"),
        ("Same as #123", "issue reference"),
        ("![x](https://myapp.example.org/a.png)", "image"),
        ("See https://github.com/evil/other-repo/issues/1", "outside the app repo"),
        ("See https://github.com/example-org/myapp-evil/issues/1", "outside the app repo"),
        ("See https://github.com/", "outside the app repo"),
    ],
)
def test_blocks_mentions_refs_and_other_repos(meta, snippet, needle):
    r = reasons(prop(body=GOOD_BODY + "\n" + snippet), meta)
    assert any(needle in x for x in r), r


def test_own_repo_link_allowed(meta):
    assert (
        reasons(prop(body=GOOD_BODY + "\nSee https://github.com/example-org/myapp/issues"), meta)
        == []
    )


def test_configured_key_prefixes_are_blocked(meta):
    body = GOOD_BODY + "\nThe caller sent myk_abc123def."
    assert reasons(prop(body=body), meta) == []
    assert any("token or key" in x for x in checks(prop(body=body), meta, DIGEST, HOSTS, ["myk_"]))


def test_internal_hosts_come_from_config(meta):
    body = GOOD_BODY + "\nRuns on zebra and also on db01."
    assert any("hostname" in x for x in reasons(prop(body=body), meta, ["zebra"]))
    # default list not applied when config replaces it
    assert not any(
        "hostname" in x for x in reasons(prop(body=GOOD_BODY + "\nRuns on db01."), meta, ["zebra"])
    )


# --------- private repo: scrub-level checks only ---------
@pytest.fixture
def pmeta():
    return AppFacts(
        app="privapp", repo="example-org/privapp", repo_private=True, private_data=False
    )


@pytest.fixture
def pdmeta():
    return AppFacts(app="privapp", repo="example-org/privapp", repo_private=True, private_data=True)


def test_private_clean_passes(pmeta):
    assert reasons(prop(), pmeta) == []


def test_private_allows_security_wording_and_urls(pmeta):
    body = (
        GOOD_BODY
        + "\nThis is an unauthenticated token endpoint, see https://example.com/doc and ```code```"
    )
    assert reasons(prop(body=body, security_sensitive=True), pmeta) == []


@pytest.mark.parametrize(
    "snippet,needle",
    [
        ("Seen on db01", "hostname"),
        ("mail jane.doe@example.org", "email"),
        ("Client 10.1.2.3", "IP"),
        ("See /home/alice/x.py", "path"),
        ("record 123e4567-e89b-12d3-a456-426614174000", "uuid"),
        ("key ghp_abcdefghijklmnop1234", "token"),
        ("actor abcdef123456", "evidence"),
        (f"ref {FP_AGENT}", "fingerprint"),
    ],
)
def test_private_blocks_scrub_items(pmeta, snippet, needle):
    r = reasons(prop(body=GOOD_BODY + "\n" + snippet), pmeta)
    assert any(needle.lower() in x.lower() for x in r), r


def test_private_data_blocks_user_text(pdmeta, pmeta):
    quoted = GOOD_BODY + "\nA user wrote: the page just kept spinning forever."
    assert any("verbatim" in x for x in reasons(prop(body=quoted), pdmeta))
    assert reasons(prop(body=quoted), pmeta) == []  # private data off: only scrub checks
    assert any("quote" in x for x in reasons(prop(body=GOOD_BODY + "\n> they said hi"), pdmeta))
    assert any(
        "quoted" in x
        for x in reasons(prop(body=GOOD_BODY + '\nThey said "this is a short quote"'), pdmeta)
    )


def test_gate_dispatches_on_visibility_and_never_drops(cfg):
    digest = {
        "apps": [
            {
                "app": "myapp",
                "repo": "example-org/myapp",
                "repo_private": False,
                "private_data": False,
                "groups": [],
                "feedback": [],
            },
            {
                "app": "privapp",
                "repo": "x/y",
                "repo_private": True,
                "private_data": False,
                "groups": [],
                "feedback": [],
            },
        ]
    }
    calls = []
    llm = lambda p, c: calls.append(1) or '{"safe": true, "reasons": []}'  # noqa: E731
    pub, priv = (
        prop(),
        prop(security_sensitive=True, body=GOOD_BODY + "\nan unauthenticated token endpoint"),
    )
    priv["app"] = "privapp"
    out = gate([pub, priv], cfg, digest, llm)
    assert len(out) == 2
    assert out[0]["public_safe"] is True and out[1]["public_safe"] is True
    assert len(calls) == 1  # LLM check only for the public repo
    leaky = gate([dict(priv, issue_body="jane@example.org")], cfg, digest, llm)[0]
    assert leaky["public_safe"] is False and leaky["gate_reasons"]


def test_gate_unknown_app_is_strict(cfg):
    out = gate(
        [dict(prop(), app="ghost")], cfg, {"apps": []}, lambda p, c: '{"safe": true, "reasons": []}'
    )
    assert out[0]["public_safe"] is False
