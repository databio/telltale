"""Runs the conformance suite against the real implementations in this repo.

    RUN_INTEGRATION_TESTS=true TELLTALE_TEST_PG_URL=postgresql://user:pw@host:port/db \
        TELLTALE_TEST_MYSQL_URL=mysql://root:pw@host:port/db uv run pytest tests/integration

- Python: the standalone API (`telltale serve`) on a SQLite file, on Postgres and on MySQL, and the package
  installed in an app (`intake_app.py`) for the intake tests, which the standalone API cannot run. The whole suite also runs
  against that app on two host layouts that answer a POST to an unknown path with 405: a catch-all route for a
  single-page app, and a site mounted at the root.
- Node: the Express package on MySQL, with the intake tests.
- A deliberately leaky copy of the Python API, to prove the suite catches a `text` key in a feedback answer.

The Postgres and MySQL runs each make their own database, named after the one in the URL with
`_conformance` added, and drop it afterwards. scripts/test-integration.sh at the repo root
starts both database servers and sets the variables.
"""

import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_INTEGRATION_TESTS") != "true",
    reason="Integration tests disabled. Set RUN_INTEGRATION_TESTS=true to run.",
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
REPO = ROOT.parent.parent
READ, ADMIN = "conformance-read-key-1234", "conformance-admin-key-123"
BACKGROUND = "GET /api/v1/settings/read-only"  # a fixture route, set as background on every server
# The suite makes dozens of refused calls in seconds, so the failed sign-in limit (20 a minute) is raised.
KEYS = {
    "TELLTALE_READ_KEY": READ,
    "TELLTALE_ADMIN_KEY": ADMIN,
    "TELLTALE_MAX_AUTH_FAILS_PER_MIN": "100000",
    "TELLTALE_BACKGROUND_ROUTES": BACKGROUND,
}
PYTHON = [
    "uv",
    "run",
    "--project",
    str(REPO / "python"),
    "--extra",
    "server",
    "--extra",
    "postgres",
    "--extra",
    "mysql",
]
TWO_APPS = ("--app", "conformance", "--app", "conformance-other")
NO_INTAKE = ("--ignore", "suite/test_intake.py")  # the standalone API has no intake endpoints
# How each --intake mode is set up on the test servers; writes are flushed often so the tests need not wait long.
INTAKE = {"closed": {}, "open": {"TELLTALE_OPEN_INTAKE": "true"}, "hook": {"TT_INTAKE": "hook"}}
FAST = {"TELLTALE_FLUSH_SECONDS": "1"}
# Small daily budgets on the intake servers, so the suite can send past them (suite/test_intake.py).
BUDGETS = {"TELLTALE_MAX_EVENTS_PER_DAY": "20", "TELLTALE_MAX_FEEDBACK_PER_DAY": "10"}
BUDGET_ARGS = ("--max-events-per-day", "20", "--max-feedback-per-day", "10")
FULL = ("--expect-console", "--other-app", "conformance-other")
PORT = object()  # stands for the server's port in a command


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listening(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


class Server:
    """Start a server process on a free port (also given to it as $PORT) and stop it on exit."""

    def __init__(self, cmd, cwd=None, env=None):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.cmd = [str(self.port) if part is PORT else str(part) for part in cmd]
        self.cwd = cwd
        self.env = {**os.environ, **KEYS, "PORT": str(self.port), **(env or {})}

    def __enter__(self):
        self.proc = subprocess.Popen(self.cmd, cwd=self.cwd, env=self.env)
        for _ in range(600):
            if listening(self.port):
                return self
            if self.proc.poll() is not None:
                break
            time.sleep(0.05)
        self.proc.kill()
        raise RuntimeError(f"server did not start: {' '.join(self.cmd)}")

    def __exit__(self, *exc):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def python_api(db, *args):
    return Server([*PYTHON, "telltale", "serve", "--db", db, "--port", PORT, *args])


def run_suite(base, seed_db, dialect, *args, tests=("suite",)):
    """Run the suite in its own pytest process and return the finished process."""
    cmd = [sys.executable, "-m", "pytest", *tests, "-p", "no:cacheprovider", "-rs"]
    cmd += ["--base", base, "--read-key", READ, "--admin-key", ADMIN]
    cmd += ["--seed-db", seed_db, "--dialect", dialect, "--background-route", BACKGROUND, *args]
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)


def assert_passed(r):
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    if os.environ.get(
        "TT_FLOOD_OK"
    ):  # scripts/test-integration.sh: the flood test must run, not skip
        assert "flood test:" not in r.stdout, r.stdout[-2000:]


@contextmanager
def own_database(variable, execute, force=""):
    """Make a fresh database for this file on the server an environment variable names.

    Its name is the URL's database name plus `_conformance`, so other packages' tests on the same
    server are left alone. `execute(server, statements)` runs SQL on that server.
    Yields the URL parts of the new database, and drops it at the end.
    """
    url = os.environ.get(variable)
    if not url:
        pytest.fail(f"RUN_INTEGRATION_TESTS=true but {variable} is not set")
    server = urlsplit(url)
    name = server.path.lstrip("/") + "_conformance"
    drop = f"DROP DATABASE IF EXISTS {name}{force}"
    execute(server, [drop, f"CREATE DATABASE {name}"])
    try:
        yield server._replace(path="/" + name)
    finally:
        execute(server, [drop])


def pg_execute(server, statements):
    import psycopg

    with psycopg.connect(server._replace(scheme="postgresql").geturl(), autocommit=True) as conn:
        for sql in statements:
            conn.execute(sql)


def mysql_execute(server, statements):
    import pymysql

    conn = pymysql.connect(
        host=server.hostname,
        port=server.port or 3306,
        user=unquote(server.username or ""),
        password=unquote(server.password or ""),
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            for sql in statements:
                cur.execute(sql)
    finally:
        conn.close()


@pytest.fixture
def sqlite_url(tmp_path):
    return f"sqlite:///{tmp_path / 'tt.db'}"


@pytest.fixture
def pg_url():
    with own_database("TELLTALE_TEST_PG_URL", pg_execute, force=" WITH (FORCE)") as db:
        yield db._replace(scheme="postgresql+psycopg").geturl()


@pytest.fixture
def mysql_url():
    with own_database("TELLTALE_TEST_MYSQL_URL", mysql_execute) as db:
        yield db.geturl()


def python_api_passes(db, dialect):
    with python_api(db, *TWO_APPS) as server:
        r = run_suite(server.base, db, dialect, *FULL, *NO_INTAKE)
    assert_passed(r)
    assert "SKIPPED" not in r.stdout, r.stdout[-2000:]


def test_python_api_passes_on_sqlite(sqlite_url):
    python_api_passes(sqlite_url, "sqlite")


def test_python_api_passes_on_postgres(pg_url):
    python_api_passes(pg_url, "postgres")


def test_python_api_passes_on_mysql(mysql_url):
    python_api_passes(mysql_url, "mysql")


def test_python_api_without_console(sqlite_url):
    """Only the tests that behave differently when the console is not bundled."""
    narrow = ("suite/test_console.py", "suite/test_read.py::test_meta")
    with python_api(sqlite_url, "--app", "conformance", "--no-console") as server:
        assert_passed(run_suite(server.base, sqlite_url, "sqlite", tests=narrow))


@pytest.mark.parametrize("mode", INTAKE)
def test_python_intake(sqlite_url, mode):
    uvicorn = [
        "python",
        "-m",
        "uvicorn",
        "intake_app:app",
        "--port",
        PORT,
        "--log-level",
        "warning",
    ]
    env = {"TT_DB": sqlite_url, **FAST, **BUDGETS, **INTAKE[mode]}
    with Server([*PYTHON, *uvicorn], cwd=HERE, env=env) as server:
        r = run_suite(
            f"{server.base}/api/v1/_telltale",
            sqlite_url,
            "sqlite",
            "--intake",
            mode,
            *BUDGET_ARGS,
            tests=("suite/test_intake.py",),
        )
    assert_passed(r)


@pytest.mark.parametrize("host", ["catchall", "static"])
def test_python_app_on_a_host_that_answers_405(sqlite_url, host):
    """The whole suite, so every check that a caller without access gets what an unknown path gets, with intake
    closed, against the package installed in an app whose own routes answer a POST to an unknown path with 405."""
    uvicorn = [
        "python",
        "-m",
        "uvicorn",
        "intake_app:app",
        "--port",
        PORT,
        "--log-level",
        "warning",
    ]
    env = {"TT_DB": sqlite_url, "TT_HOST": host, **FAST, **BUDGETS}
    with Server([*PYTHON, *uvicorn], cwd=HERE, env=env) as server:
        r = run_suite(
            f"{server.base}/api/v1/_telltale",
            sqlite_url,
            "sqlite",
            "--intake",
            "closed",
            *BUDGET_ARGS,
        )
    assert_passed(r)


def test_suite_catches_a_text_leak(sqlite_url):
    """Only the read tests: the leak check is one of them."""
    uvicorn = ["python", "-m", "uvicorn", "leaky_app:app", "--port", PORT, "--log-level", "warning"]
    with Server([*PYTHON, *uvicorn], cwd=HERE, env={"TT_DB": sqlite_url}) as server:
        r = run_suite(server.base, sqlite_url, "sqlite", tests=("suite/test_read.py",))
    assert r.returncode != 0
    assert "test_feedback_shape_never_leaks_text_or_contact" in r.stdout, r.stdout[-3000:]


def node_server(db, mode):
    if not shutil.which("node"):
        pytest.fail("RUN_INTEGRATION_TESTS=true but node is not installed")
    env = {"TELLTALE_DB_URL": db, "TELLTALE_APP": "conformance", **FAST, **BUDGETS, **INTAKE[mode]}
    return Server(["node", REPO / "node" / "test" / "serve.js"], cwd=REPO / "node", env=env)


def test_node_api_passes(mysql_url):
    with node_server(mysql_url, "closed") as server:
        r = run_suite(
            f"{server.base}/api/v1/_telltale",
            mysql_url,
            "mysql",
            "--expect-console",
            "--intake",
            "closed",
            *BUDGET_ARGS,
        )
    assert_passed(r)


@pytest.mark.parametrize("mode", ["open", "hook"])
def test_node_intake(mysql_url, mode):
    with node_server(mysql_url, mode) as server:
        r = run_suite(
            f"{server.base}/api/v1/_telltale",
            mysql_url,
            "mysql",
            "--intake",
            mode,
            *BUDGET_ARGS,
            tests=("suite/test_intake.py",),
        )
    assert_passed(r)
