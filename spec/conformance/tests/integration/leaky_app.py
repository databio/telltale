"""The real standalone API with one deliberate fault: feedback answers carry a `text` key.

Used only by test_selftest.py to prove the suite notices a leak.
Run: TT_DB=sqlite:///path TELLTALE_READ_KEY=... TELLTALE_ADMIN_KEY=... uvicorn leaky_app:app
"""

import json
import os

from starlette.responses import Response
from telltale.api import AppMeta, create_app

app = create_app(
    os.environ["TT_DB"],
    read_key=os.environ["TELLTALE_READ_KEY"],
    admin_key=os.environ["TELLTALE_ADMIN_KEY"],
    apps=[AppMeta("conformance")],
    console=False,
    max_auth_fails_per_min=100000,
)


@app.middleware("http")
async def leak(request, call_next):
    res = await call_next(request)
    if not request.url.path.startswith("/feedback") or res.status_code != 200:
        return res
    body = json.loads(b"".join([chunk async for chunk in res.body_iterator]))
    for row in body if isinstance(body, list) else [body]:
        row["text"] = "what the user typed"
    return Response(json.dumps(body), status_code=200, media_type="application/json")
