import json

import pytest

from telltale import cli
from telltale.client import Client


@pytest.mark.parametrize(
    "argv,needle",
    [
        (["meta"], "myapp"),
        (["health"], "store: sql"),
        (["summary"], "server_error"),
        (["queue"], "proposal"),
        (["groups"], "abc123"),
        (["group", "abc123"], "fingerprint: abc123"),
        (["feedback"], "it broke"),
        (["proposals"], "Search returns nothing"),
        (["proposal", "p1"], "issue_title: Empty search"),
    ],
)
def test_reads_table_and_json(run, argv, needle):
    code, out, _ = run(*argv)
    assert code == 0 and needle in out
    code, out, _ = run(*argv, "--json")
    assert code == 0 and json.loads(out)


def test_query_params_and_auth(run, fake):
    run(
        "groups",
        "--app",
        "myapp",
        "--since",
        "2026-01-01",
        "--limit",
        "5",
        "--status",
        "new",
        "--kind",
        "server_error",
    )
    method, path, params, _, auth = fake.calls[-1]
    assert params == {
        "app": "myapp",
        "since": "2026-01-01",
        "limit": "5",
        "status": "new",
        "kind": "server_error",
    }
    assert auth == "Bearer " + "k" * 20


def test_queue_default_open(run, fake):
    run("queue")
    assert fake.calls[-1][2]["status"] == "open"


@pytest.mark.parametrize(
    "argv,path,body",
    [
        (["resolve", "abc"], "/groups/abc", {"status": "resolved"}),
        (["ignore", "abc"], "/groups/abc", {"status": "ignored"}),
        (["dismiss", "feedback", "f1"], "/feedback/f1", {"status": "dismissed"}),
        (["dismiss", "proposal", "p1"], "/proposals/p1", {"status": "dismissed"}),
        (["accept", "p1"], "/proposals/p1", {"status": "accepted"}),
        (
            ["link", "p1", "https://github.com/a/b/issues/1"],
            "/proposals/p1",
            {"status": "issued", "external_ref": "https://github.com/a/b/issues/1"},
        ),
    ],
)
def test_actions(run, fake, argv, path, body):
    code, out, _ = run(*argv)
    assert code == 0 and out.startswith("ok:")
    method, p, _, sent, _ = fake.calls[-1]
    assert (method, p, sent) == ("PATCH", path, body)


def test_issue_prints_url_and_never_creates(run, fake, monkeypatch):
    opened = []
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    code, out, _ = run("issue", "p1")
    assert code == 0 and out.startswith("https://github.com/example-org/myapp/issues/new?")
    assert "labels=telltale" in out and "telltale%3Aid%3Dp1" in out and not opened
    assert all(c[0] == "GET" for c in fake.calls)
    run("issue", "p1", "--open")
    assert len(opened) == 1


def test_issue_public_unsafe_needs_yes(run, fake):
    fake.proposal.update(public_safe=False, gate_reasons=["contains a path"])
    code, out, err = run("issue", "p1")
    assert code == 2 and "contains a path" in err and not out
    assert run("issue", "p1", "--yes")[0] == 0


def test_exit_codes(run, fake):
    fake.fail["/meta"] = 401
    assert run("meta")[0] == 1
    fake.fail["/groups/zz"] = 404
    code, _, err = run("group", "zz")
    assert code == 1 and "404" in err
    fake.fail["/groups/zz"] = 403
    assert run("resolve", "zz")[0] == 1


def test_usage_errors(fake, capsys, monkeypatch):
    assert cli.main(["meta"]) == 2  # no remote configured
    assert cli.main(["--url", "https://x", "--key-env", "NOPE_UNSET", "meta"]) == 2
    with pytest.raises(SystemExit) as e:
        cli.main(["dismiss", "banana", "1"])
    assert e.value.code == 2


def test_a_key_is_never_sent_over_plain_http(capsys, monkeypatch):
    monkeypatch.setenv("TT_KEY", "k" * 20)
    assert cli.main(["--url", "http://example.org/_telltale", "--key-env", "TT_KEY", "meta"]) == 1
    assert "must be https" in capsys.readouterr().err
    for local in ("http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000"):
        Client(local, "k" * 20).close()
    Client("http://example.org").close()  # no key, nothing to protect


def test_remotes(fake, capsys, tmp_path):
    assert cli.main(["remote", "add", "prod", "https://x", "TT_KEY"]) == 0
    assert (tmp_path / "telltale" / "config.toml").exists()
    assert cli.main(["remote", "list"]) == 0
    assert "prod" in capsys.readouterr().out
    assert cli.main(["meta"]) == 0  # single remote is used
    assert cli.main(["-r", "prod", "meta"]) == 0
    assert cli.main(["-r", "nope", "meta"]) == 2
    assert "key" not in (tmp_path / "telltale" / "config.toml").read_text().replace("key_env", "")
    assert cli.main(["remote", "remove", "prod"]) == 0
    assert cli.main(["remote", "remove", "prod"]) == 2
