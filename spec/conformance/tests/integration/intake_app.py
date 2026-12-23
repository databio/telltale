"""The Python package installed in a FastAPI app, for the intake tests (suite/test_intake.py).

The standalone API has no intake endpoints, so test_selftest.py runs those tests against this app.
Run: TT_DB=sqlite:///path TELLTALE_READ_KEY=... TELLTALE_ADMIN_KEY=... uvicorn intake_app:app
The API is at /api/v1/_telltale. The header X-Conformance-User names the signed-in user.
TELLTALE_OPEN_INTAKE=true opens intake; TT_INTAKE=hook sets the suite's test intake hook.
TT_HOST says what the app adds after telltale, so the suite sees how a refused call is answered on each layout:
- unset: nothing, so an unknown path gets FastAPI's 404;
- `catchall`: a GET/HEAD catch-all route serving a single-page app, so a POST to an
  unknown path gets 405;
- `static`: the built site mounted at the root with StaticFiles(html=True), also 405 for a POST.
"""

import os
import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from telltale import Config, Telltale

SHELL = "<!doctype html><title>conformance</title><div id=root></div>"

tt = Telltale(Config.from_env("conformance", "/api/v1", db_url=os.environ["TT_DB"]))
tt.actor_hook = lambda request: request.headers.get("x-conformance-user") or None


def intake_hook(request, kind):
    """Refuses `X-Conformance-Intake: deny`, raises on `raise`, else lets in signed-in callers."""
    say = request.headers.get("x-conformance-intake")
    if say == "raise":
        raise RuntimeError("the conformance intake hook raised, as asked")
    return say != "deny" and bool(request.headers.get("x-conformance-user"))


if os.environ.get("TT_INTAKE") == "hook":
    tt.intake_hook = intake_hook

app = FastAPI()
tt.install(app)

if os.environ.get("TT_HOST") == "catchall":

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
    def spa(full_path: str):
        return HTMLResponse(SHELL)

elif os.environ.get("TT_HOST") == "static":
    site = Path(tempfile.mkdtemp(prefix="tt-site-"))
    (site / "index.html").write_text(SHELL)
    app.mount("/", StaticFiles(directory=site, html=True), name="ui")
