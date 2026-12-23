---
description: Add telltale to a FastAPI app and its React frontend, then see your first error and feedback note in the console.
---

# Getting started

In this tutorial you add telltale to an app with a FastAPI backend and a React frontend. By the end you will have caused an error, sent a feedback note, and read both in the console.

You need a checkout of the [telltale repo](https://github.com/databio/telltale), Python 3.11 or newer, and [uv](https://docs.astral.sh/uv/). SQLite needs no database server, so this tutorial uses it.

If you have no app to try this on, make a small one. Create a folder `myapp`, and put this in `myapp/main.py`:

```python
from fastapi import FastAPI

app = FastAPI()


@app.get("/api/hello")
def hello():
    return {"message": "hello"}
```

It has no frontend, so you can do steps 1 to 6 with it. Step 7 needs a React app.

## 1. Copy the backend package

From the telltale checkout, copy the Python package into your app:

```bash
scripts/vendor.sh python path/to/myapp/vendor
```

This makes `path/to/myapp/vendor/telltale/`. Add telltale's dependencies to your app's environment. For the small app above, first run `uv venv` in the folder that holds `myapp/` to make one. `uvicorn` is the server that runs the app in step 3:

```bash
uv pip install "sqlalchemy>=2" "fastapi>=0.100" "pydantic>=2" uvicorn
```

## 2. Turn it on

In the file where you build your FastAPI app, add telltale after your routers:

```python
from fastapi import FastAPI
from .vendor.telltale import Config, Telltale

app = FastAPI()
# ... your routers ...

tt = Telltale(Config.from_env(app="myapp", api_prefix="/api"))
tt.install(app)
```

Set `api_prefix` to the path your own API lives under. If the app also serves a frontend at `/`, put these lines before that mount.

## 3. Give it a database and a key

```bash
export TELLTALE_DB_URL=sqlite:////tmp/telltale-try.db
export TELLTALE_ADMIN_KEY=try-it-out-admin-key
export TELLTALE_OPEN_INTAKE=true
export TELLTALE_CONSOLE=true
```

`TELLTALE_OPEN_INTAKE=true` lets you send feedback without signing in, which is handy for this try-out. Leave it off in a real app: by default only signed-in callers may send, and [Add feedback to an app with sign-in](how-to/feedback-with-sign-in.md) shows how to set that up.

`TELLTALE_CONSOLE=true` serves the console page that step 6 opens. It is off by default, because anyone can load that page and see that your app runs telltale. In a real app, [put the console inside your app](how-to/console-in-your-app.md) instead.

Start the app in the same terminal, so it gets these settings. For the small app, run this in the folder that holds `myapp/`:

```bash
uv run --no-project uvicorn myapp.main:app --port 8000
```

telltale makes its tables on the first start, so `/tmp/telltale-try.db` now exists. The next steps assume the app answers on port 8000, so leave it running and use a second terminal.

## 4. Cause an error

Request a path your app does not have:

```bash
curl -s http://localhost:8000/api/no-such-thing
```

You get your app's usual 404, and telltale records it.

## 5. Send a feedback note

```bash
curl -s -X POST http://localhost:8000/api/feedback \
  -H 'Content-Type: application/json' \
  -d '{"text": "Trying out telltale", "category": "other"}'
```

The answer has status 201, the new note's id, and a thank-you message.

## 6. Open the console

Open `http://localhost:8000/api/_telltale/admin/` and enter `try-it-out-admin-key`. The inbox lists two items: a problem titled `Not found (404) GET no route`, and your note. telltale writes to the database every few seconds, so reload if they are not there yet.

## 7. Add the client core

Next, let the page report its own errors and send feedback. From the telltale checkout:

```bash
scripts/vendor.sh js path/to/frontend/src/vendor/telltale
```

In `main.tsx`, start telltale before you render the app, and pass it the page's errors:

```jsx
import * as tt from './vendor/telltale/telltale-core.js'

tt.init({ endpoint: '/api' })
window.addEventListener('error', (e) => tt.report('js_error', { message: e.message, detail: tt.errDetail(e.error) }))
document.addEventListener('visibilitychange', () => document.visibilityState === 'hidden' && tt.flush())
```

For a feedback form, copy `examples/web-react/FeedbackDialog.jsx` into your app and show it from a button. It sends with `tt.sendFeedback`. Send a note with it, and the note shows up in the console under the first one. `examples/` also has setups for React Native and for pages without React.

## Next

- [Label your agents](how-to/label-agents.md), so agent traffic is not counted as scripts.
- [Add feedback to an app with sign-in](how-to/feedback-with-sign-in.md), so each note says who sent it.
- [Configuration](reference/configuration.md) has every setting, including Postgres and MySQL URLs.
