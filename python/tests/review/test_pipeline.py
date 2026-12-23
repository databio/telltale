import json
from pathlib import Path

import pytest
from fakeapi import FB_ID, FP_500, FP_AGENT, FP_OLD, make_fake_claude

from telltale.review import analyze as an
from telltale.review import collect as col
from telltale.review.cli import main
from telltale.review.config import load_config
from telltale.review.llm import LLMError, call_claude_cli, extract_json
from telltale.review.publish import dedupe_key, proposal_body, publish
from telltale.review.state import State

GOOD_ISSUE = {
    "title": "Search route returns 422 for script and agent clients",
    "body": "What happens: about a third of search requests get a 422.\nWhere: POST /api/v1/projects/{namespace}/{project}/search\nSuggested fix: describe the q parameter in OpenAPI.",
}


def good_reply(**over):
    p = {
        "app": "myapp",
        "title": "Make search 422s self-explanatory",
        "kind": "agent_experience",
        "severity": "high",
        "evidence": {"fingerprints": [FP_AGENT], "feedback_ids": []},
        "summary": "31% of search calls fail with 422.",
        "suggested_fix": "Describe q in OpenAPI.",
        "security_sensitive": False,
        "public_issue": GOOD_ISSUE,
    }
    p.update(over)
    return json.dumps({"proposals": [p]})


# ---------------- collect ----------------
def test_collect_digest(cfg, api):
    state = State(cfg.state_dir)
    d = col.collect(cfg, state)
    app = d["apps"][0]
    fps = [g["fingerprint"] for g in app["groups"]]
    assert fps == [
        FP_AGENT,
        FP_OLD,
        FP_500,
    ]  # resolved skipped; issued group included (count grew from 0)
    assert len(app["groups"][0]["samples"]) == 5  # trimmed to 5 and expanded from detail
    assert app["groups"][0]["samples"][0]["id"] == "e0"
    blob = json.dumps(d)
    assert "RAW SHOULD NOT LEAK" not in blob and "jane@example.org" not in blob
    assert "Jane Roe" not in blob  # a maintainer's reply never reaches the reviewer
    assert "/home/alice" not in blob  # defensive re-scrub of the sample message
    assert app["feedback"][0]["id"] == FB_ID and "contact" not in app["feedback"][0]
    assert api.calls[0][0].endswith("/meta")
    assert (
        app["repo"] == "example-org/myapp"
        and app["repo_private"] is False
        and app["private_data"] is False
    )
    assert app["existing_proposals"] == [{"title": "Old open proposal", "status": "new"}]
    assert any(c[1].get("since") for c in api.calls)  # since derived from lookback


def test_collect_scrubs_entity_id_and_client(cfg, api):
    from fakeapi import ev

    api.data["details"][FP_AGENT]["samples"] = [
        ev(
            0,
            entity_id="bob@example.org",
            client={"type": "script", "name": "tool for amy@example.org", "version": "1"},
        )
    ]
    api.data["feedback"][0].update(
        entity_id="carl@example.org", client={"type": "browser", "name": "10.1.2.3"}
    )
    blob = json.dumps(col.collect(cfg, State(cfg.state_dir)))
    for leak in ("bob@example.org", "amy@example.org", "carl@example.org", "10.1.2.3"):
        assert leak not in blob


def test_collect_without_a_key_reports_404_and_assumes_strictest(cfg, api):
    cfg.sources[0].read_key_env = "NOPE"
    d = col.collect(cfg, State(cfg.state_dir))
    assert d["errors"] and "404" in d["errors"][0]
    assert (
        d["apps"][0]["repo_private"] is False and d["apps"][0]["private_data"] is True
    )  # unknown = strictest


def test_collect_grew_group_included(cfg, api):
    state = State(cfg.state_dir)
    state.advance("myapp", "2026-11-19T00:00:00Z", {FP_OLD: 50})
    d = col.collect(cfg, state)
    assert FP_OLD not in [g["fingerprint"] for g in d["apps"][0]["groups"]]
    state.advance("myapp", "2026-11-19T00:00:00Z", {FP_OLD: 10})
    d = col.collect(cfg, state)
    assert FP_OLD in [g["fingerprint"] for g in d["apps"][0]["groups"]]
    assert any(c[1].get("since") == "2026-11-19T00:00:00Z" for c in api.calls)


def test_collect_bounds(cfg, api):
    from fakeapi import group

    api.data["groups"] = [group(f"{i:016x}", window_count=i + 1, count=i + 1) for i in range(80)]
    api.data["feedback"] = [
        {"id": f"f{i}", "text_scrubbed": "x", "status": "new"} for i in range(90)
    ]
    cfg.detail_groups = 3
    d = col.collect(cfg, State(cfg.state_dir))
    a = d["apps"][0]
    assert len(a["groups"]) == 30 and len(a["feedback"]) <= 50
    assert a["groups"][0]["window_count"] == 80
    assert sum(1 for g in a["groups"] if g["samples"]) <= 3
    detail_calls = [c for c in api.calls if "/groups/" in c[0]]
    assert len(detail_calls) == 3


def test_config_file_flags_reach_the_gate_and_missing_ones_are_strict(tmp_path):
    f = tmp_path / "reviewer.toml"
    f.write_text(
        'lookback_days = 3\nstate_dir = "~/x"\n[[sources]]\napp = "a"\nbase_url = "http://a"\n'
        '[apps.a]\nrepo = "o/a"\nrepo_private = true\nprivate_data = false\n[apps.b]\nrepo = "o/b"\n'
    )
    cfg = load_config(f)
    assert (
        cfg.lookback_days == 3
        and cfg.state_dir.is_absolute()
        and cfg.sources[0].base_url == "http://a"
    )
    a, b, c = (cfg.app(n).resolved() for n in "abc")
    assert (a.repo_private, a.private_data) == (True, False)
    assert (b.repo_private, b.private_data) == (c.repo_private, c.private_data) == (False, True)


def test_collect_meta_private_repo_and_override(cfg, api):
    api.data["meta"]["apps"][0].update(repo_private=True, private_data=True)
    cfg.apps["myapp"].repo_private = cfg.apps["myapp"].private_data = None
    a = col.collect(cfg, State(cfg.state_dir))["apps"][0]
    assert a["repo_private"] is True and a["private_data"] is True
    cfg.apps["myapp"].repo_private = False  # reviewer.toml wins over /meta
    assert col.collect(cfg, State(cfg.state_dir))["apps"][0]["repo_private"] is False


# ---------------- analyze ----------------
def test_extract_json_variants():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": [1]} done') == {"a": [1]}
    with pytest.raises(ValueError):
        extract_json("nope")


def digest(cfg):
    return col.collect(cfg, State(cfg.state_dir))


def test_analyze_ok(cfg):
    d = digest(cfg)
    out = an.analyze(d, cfg, llm=lambda p, c: good_reply())
    assert out[0]["app"] == "myapp" and out[0]["issue_title"] and out[0]["issue_drafted"]


def test_analyze_drops_hallucinated_evidence(cfg):
    d = digest(cfg)
    reply = good_reply(evidence={"fingerprints": ["ffffffffffffffff"], "feedback_ids": []})
    assert an.analyze(d, cfg, llm=lambda p, c: reply) == []


def test_analyze_retries_once(cfg):
    d = digest(cfg)
    replies = iter(["not json", good_reply()])
    seen = []

    def llm(p, c):
        seen.append(p)
        return next(replies)

    out = an.analyze(d, cfg, llm=llm)
    assert out and len(seen) == 2 and "rejected" in seen[1]


def test_analyze_fails_after_two(cfg):
    with pytest.raises(LLMError):
        an.analyze(digest(cfg), cfg, llm=lambda p, c: good_reply(kind="wrong"))


def test_analyze_empty_digest_no_llm(cfg, api):
    api.data["groups"], api.data["feedback"] = [], []
    d = digest(cfg)
    assert an.analyze(d, cfg, llm=lambda p, c: 1 / 0) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"app": "ghost"},
        {"severity": "urgent"},
        {"security_sensitive": "no"},
        {"public_issue": {"title": 3}},
        {"title": ""},
    ],
)
def test_validate_rejects(cfg, bad):
    d = digest(cfg)
    with pytest.raises(an.SchemaError):
        an.validate_proposals(json.loads(good_reply(**bad)), d)


# ---------------- claude CLI ----------------
def test_call_claude_cli_flags(cfg, tmp_path):
    log = tmp_path / "log"
    cfg.claude_bin = str(make_fake_claude(tmp_path / "claude", "hello", log=log))
    cfg.model = "haiku"
    assert call_claude_cli("PROMPT TEXT", cfg) == "hello"
    text = log.read_text()
    assert "-p --output-format json --model haiku --tools" in text and "PROMPT TEXT" in text


def test_claude_runs_in_a_private_folder_and_run_folders_are_private(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    shared = (
        tmp_path / "telltale-reviewer"
    )  # the old fixed folder, as another user could have made it
    shared.mkdir()
    seen = tmp_path / "seen"
    claude = tmp_path / "claude"
    claude.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\nsys.stdin.read()\n"
        f"open({str(seen)!r}, 'w').write(os.getcwd() + ' ' + oct(os.stat('.').st_mode & 0o777))\n"
        "print(json.dumps({'is_error': False, 'result': 'ok'}))\n"
    )
    claude.chmod(0o755)
    cfg.claude_bin = str(claude)
    assert call_claude_cli("x", cfg) == "ok"
    cwd, mode = seen.read_text().split(" ")
    assert Path(cwd) != shared and mode == "0o700" and not Path(cwd).exists()
    run = State(cfg.state_dir).new_run()
    assert [oct(p.stat().st_mode & 0o777) for p in (cfg.state_dir, run)] == ["0o700", "0o700"]


def test_call_claude_cli_error(cfg, tmp_path):
    cfg.claude_bin = str(make_fake_claude(tmp_path / "claude", "boom", is_error=True))
    with pytest.raises(LLMError):
        call_claude_cli("x", cfg)


def test_analyze_fallback_issue_text(cfg):
    out = an.analyze(digest(cfg), cfg, llm=lambda p, c: good_reply(public_issue=None))
    assert out[0]["issue_drafted"] is False and out[0]["issue_title"] == out[0]["title"]


# ---------------- publish ----------------
def tagged(safe=True, **kw):
    p = an.validate_proposals(
        json.loads(good_reply(**kw)),
        {
            "apps": [
                {
                    "app": "myapp",
                    "groups": [{"fingerprint": FP_AGENT}, {"fingerprint": FP_500}],
                    "feedback": [{"id": FB_ID}],
                }
            ]
        },
    )[0]
    p["public_safe"], p["gate_reasons"] = safe, [] if safe else ["security_sensitive"]
    return p


def test_dedupe_key_is_stable_and_order_free():
    a = {"app": "myapp", "evidence": {"fingerprints": ["b", "a"], "feedback_ids": ["z", "y"]}}
    b = {"app": "myapp", "evidence": {"fingerprints": ["a", "b"], "feedback_ids": ["y", "z"]}}
    import hashlib

    assert dedupe_key(a) == dedupe_key(b) == hashlib.sha1(b"myapp\na\nb\ny\nz").hexdigest()
    assert dedupe_key(a) != dedupe_key({**a, "app": "otherapp"})


def test_proposal_body_fields():
    body = proposal_body(tagged(False), "run1")
    assert set(body) == {
        "app",
        "source",
        "dedupe_key",
        "title",
        "kind",
        "severity",
        "summary",
        "suggested_fix",
        "evidence",
        "issue_title",
        "issue_body",
        "public_safe",
        "gate_reasons",
        "run_id",
    }
    assert (
        body["source"] == "reviewer"
        and body["public_safe"] is False
        and body["gate_reasons"] == ["security_sensitive"]
    )
    assert body["run_id"] == "run1" and len(body["issue_body"]) <= 8000


def test_dry_run_writes_files_and_sends_nothing(cfg, api):
    run = State(cfg.state_dir).new_run()
    res = publish(
        [tagged(), tagged(False, evidence={"fingerprints": [FP_500], "feedback_ids": []})], cfg, run
    )
    assert not res["post"] and len(res["files"]) == 2 and api.posts == []
    body = json.loads(Path(res["files"][0]).read_text())
    assert body["dedupe_key"] and body["issue_title"].startswith("Search route")


def test_post_sends_to_api_with_admin_key_and_dedupes(cfg, api):
    run = State(cfg.state_dir).new_run()
    res = publish([tagged()], cfg, run, post=True)
    assert not res["errors"] and len(res["posted"]) == 1
    path, body = api.posts[0]
    assert (
        path == "/api/v1/_telltale/proposals"
        and body["app"] == "myapp"
        and body["run_id"] == run.name
    )
    publish(
        [tagged()], cfg, State(cfg.state_dir).new_run(), post=True
    )  # same evidence -> same item
    assert len(api.stored) == 1 and next(iter(api.stored.values()))["seen_count"] == 2


def test_post_unsafe_still_queued(cfg, api):
    publish([tagged(False)], cfg, State(cfg.state_dir).new_run(), post=True)
    assert next(iter(api.stored.values()))["public_safe"] is False


def test_post_errors_recorded(cfg, api, monkeypatch):
    monkeypatch.setenv("FAKE_ADMIN_KEY", "")
    res = publish([tagged()], cfg, State(cfg.state_dir).new_run(), post=True)
    assert res["errors"] and "admin key" in res["errors"][0] and not res["posted"]
    monkeypatch.setenv("FAKE_ADMIN_KEY", "secret")  # a read key on a write is refused
    res = publish([tagged()], cfg, State(cfg.state_dir).new_run(), post=True)
    assert res["errors"] and "403" in res["errors"][0] and api.stored == {}


# ---------------- CLI end to end (fake claude, fake api) ----------------
def write_cfg(cfg, api, tmp_path, claude):
    p = tmp_path / "reviewer.toml"
    p.write_text(f'''
claude_bin = "{claude}"
state_dir = "{cfg.state_dir}"
[[sources]]
app = "myapp"
base_url = "{api.url}/api/v1/_telltale"
read_key_env = "FAKE_READ_KEY"
admin_key_env = "FAKE_ADMIN_KEY"
''')
    return p


def fake_claude_both(tmp_path):
    # one script answers both the analyze prompt and the gate prompt
    script = tmp_path / "claude"
    script.write_text(
        "#!/usr/bin/env python3\nimport sys, json\np = sys.stdin.read()\n"
        'gate = "strict safety reviewer" in p\n'
        f'r = {{"safe": True, "reasons": []}} if gate else json.loads({good_reply()!r})\n'
        'print(json.dumps({"type": "result", "is_error": False, "result": json.dumps(r)}))\n'
    )
    script.chmod(0o755)
    return script


def test_cli_run_default_is_dry(cfg, api, tmp_path, capsys):
    conf = write_cfg(cfg, api, tmp_path, fake_claude_both(tmp_path))
    assert main(["--config", str(conf), "run", "--json"]) == 0
    out = capsys.readouterr().out
    summary = json.loads(out.strip().splitlines()[-1])
    assert "dry-run" in out and summary["consoles"] == [api.url + "/api/v1/_telltale/admin/"]
    assert (summary["ok"], summary["posted"], summary["proposals"], summary["queued"]) == (
        True,
        False,
        1,
        0,
    )
    run = State(cfg.state_dir).run_dir("latest")
    props = json.loads((run / "proposals.json").read_text())
    assert props[0]["public_safe"] is True and props[0]["gate_reasons"] == []
    assert len(list((run / "post").iterdir())) == 1 and (run / "digest.json").is_file()
    assert State(cfg.state_dir).app("myapp") == {}  # dry run never moves the cursor
    assert api.posts == []


def test_cli_run_post(cfg, api, tmp_path, capsys):
    conf = write_cfg(cfg, api, tmp_path, fake_claude_both(tmp_path))
    assert main(["--config", str(conf), "run", "--post"]) == 0
    assert "posted: 1 proposal(s), 1 queued" in capsys.readouterr().out
    assert len(api.stored) == 1 and State(cfg.state_dir).app("myapp")["last_run"]


def test_cli_step_by_step(cfg, api, tmp_path, capsys):
    script = make_fake_claude(tmp_path / "claude", good_reply())
    conf = write_cfg(cfg, api, tmp_path, script)
    assert main(["--config", str(conf), "collect"]) == 0
    assert main(["--config", str(conf), "analyze"]) == 0
    # the fake replies with proposals, not {"safe":..}, so the LLM stage marks it not safe (still queued)
    assert main(["--config", str(conf), "gate"]) == 0
    assert "not safe" in capsys.readouterr().out
    assert main(["--config", str(conf), "publish"]) == 0
    assert main(["--config", str(conf), "publish", "--post"]) == 0
    assert len(api.stored) == 1
