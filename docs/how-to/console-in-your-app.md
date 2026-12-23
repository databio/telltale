---
description: Show the telltale console on an admin page of your own app, behind your app's sign-in.
---

# How to put the console inside your app

You can show the console on an admin page of your own app, where your admins are already signed in. This is the way to use the console in an app. The standalone console page at `{api_prefix}/_telltale/admin/` is off by default, because a public page titled "telltale console" tells anyone what your app runs. Leave it off (`TELLTALE_CONSOLE` unset); the embedded console needs only the API.

1. Let your admins into the telltale API with an `authorize` hook:

    ```python
    def authorize(request):
        user = current_user(request)
        return "admin" if user and user.is_admin else None


    tt.authorize = authorize
    ```

    With this hook set, the API is mounted even when no key is set.

2. Add the console to an admin page, with your app's authenticated fetch:

    ```jsx
    import { TelltaleConsole } from './vendor/telltale/console/TelltaleConsole.jsx'
    import './vendor/telltale/console/console.css'

    <TelltaleConsole apiBase="/api/_telltale" fetch={authedFetch} app="myapp" />
    ```

    Without React, call `mountConsole(element, { apiBase, fetch, app })` from `console/console.js`.

3. Match your app's look. The console takes all its styles from `--tt-*` CSS variables on `.tt-console`:

    ```css
    .tt-console {
      --tt-font-family: var(--app-font);
      --tt-accent: var(--app-primary);
    }
    ```

    [Console](../reference/console.md#tokens) lists every variable.

4. Check it. Signed in as an admin, the page shows the console with no key prompt. Signed in as anyone else, the console says "Not signed in", because the API answers them as it answers a path your app does not have (usually a plain 404). Signed out, `{api_prefix}/_telltale/admin/` also gets your app's answer for a path it does not have.
