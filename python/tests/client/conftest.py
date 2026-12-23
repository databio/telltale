import httpx
import pytest
from faketransport import Fake

from telltale import cli
from telltale import client as client_mod


@pytest.fixture
def fake(monkeypatch, tmp_path):
    f = Fake()
    real = client_mod.Client

    def factory(url, key=None, timeout=10):
        return real(url, key, timeout, transport=httpx.MockTransport(f))

    monkeypatch.setattr(cli, "Client", factory)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("TT_KEY", "k" * 20)
    monkeypatch.delenv("TELLTALE_REMOTE", raising=False)
    return f


@pytest.fixture
def run(fake, capsys):
    def go(*argv):
        code = cli.main(["--url", "https://x", "--key-env", "TT_KEY", *argv])
        out = capsys.readouterr()
        return code, out.out, out.err

    return go
