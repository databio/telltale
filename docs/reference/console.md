---
description: What the telltale console shows, how to sign in and file an issue, and how to mount and style it inside your own app.
---

# Console

The console is a web page for reading and acting on what telltale recorded. It lists the problems and feedback that came in and the fixes proposed for them, and it lets an admin open a GitHub issue from a proposed fix.

It is plain JavaScript and CSS that the browser loads as written. It talks only to the [telltale API](api.md).

You can use it in two ways:

- **Inside your own app.** Mount the console on one of your own pages. It then uses your app's login and never asks for a key. [How to put the console inside your app](../how-to/console-in-your-app.md) walks through it, and [Mounting it in your app](#mounting-it-in-your-app) below lists the options. This is the usual way.
- **As its own page.** `telltale serve` serves the console at `/admin/`. An app with telltale installed serves it at `{api_prefix}/_telltale/admin/`, for example `https://myapp.example.org/api/_telltale/admin/`, only when you set `TELLTALE_CONSOLE=true` (Node option `console: true`). Open it and enter a read key or an admin key. `scripts/vendor.sh python` and `scripts/vendor.sh node` put the console files in place.

## What it shows

The console has two tabs.

**Inbox** is one list, filtered by a row of stages. Each stage shows a count.

| Stage | What is in it |
|---|---|
| To do | Open suggested fixes, then reported items that no open fix cites yet, then problems that are probably normal traffic (not counted in the stage's number) |
| Reported | Problems (grouped errors) and feedback |
| Suggested fixes | Proposals: each is a draft GitHub issue that cites the problems and feedback behind it |
| Filed | Fixes that a person has filed on GitHub |
| Closed | Items that were dismissed, resolved or ignored |

A suggested fix is written by the reviewer or by a person. A reported item that a fix cites shows inside that fix.

The Inbox reads every record, whatever its age, so nothing that needs a person drops out of view.

**Stats** shows usage, errors and recording health for a window of time: 24 hours, 7, 30 or 90 days, a year, or All (back to the oldest hourly count). The Window selector appears only on this tab.

**Requests over time** is a stacked bar chart at the top of Stats: one bar per hour for windows of 7 days or less, and one bar per day in your own time zone for longer ones. Each bar is split by surface (`api`, `ui`, `cli`, `mcp`), by client type, or by route (the 8 busiest, then `other`); the buttons above the chart switch between them. A surface or client type keeps its color whatever its rank. Hover over a bar, or focus the chart and use the arrow keys, to see that hour or day: requests for each part, errors, and the average and slowest time to answer. "Show as a table" lists the same numbers. On the standalone page the split and the background switch are kept in the address, as `#stats/route/all`.

By default the chart leaves out background traffic: MCP protocol requests (an AI tool connecting, listing tools and pinging; only tool calls count) and the polling routes the app names in `TELLTALE_BACKGROUND_ROUTES`. Check **Include background traffic** to count everything; then the bars add up to the Usage total below. See [Usage over time](api.md#usage-over-time).

The Usage total counts every request in the window, from the hourly counts. Errors come from events, which are kept only `TELLTALE_RETENTION_DAYS`; for a longer window the Errors card says how many days it covers.

A problem's row shows its error in plain words (for example "Server error (500)" or "Not signed in (401)"), its method and its route, lined up from row to row. "no route" means the request matched no route, so telltale kept only the first part of its path.

**Probably normal** holds problems that are usually expected traffic, each with a "Normal" badge and the reason in its panel: an AI tool's 401 on an MCP route before it signs in, and a `GET` that an MCP route answers with 405 (the tool asked for a live event stream). They stay new until an admin ignores them.

Each item opens a detail panel. Times show in your own time zone; hover over one for the exact UTC time. A problem's panel shows:

- what it is and where: the plain name with telltale's kind and code beside it, and the method and route. "(failed before reaching this route's code)" means the app answered before the route ran, for example in a sign-in check.
- how many times it happened, when first and last, and every client type and surface with its count, zeros included.
- notes on where telltale's knowledge stops: a 500 the app sent itself has no error type or code line (have the app pass the error on, or call `noteError`), and a request that matched no route keeps only the first part of its path. telltale never stores full URLs, query values or request bodies.
- recent examples, one row each: when, status, client (type, name and version), signed in or not, how long the answer took to start, and the caller. The caller is a nameless id for the account, or for the address when not signed in; it changes every day. A second line lists the build (the app's `release`), the request id, any message, and the other details recorded.

A feedback item's panel has a **Reply to the sender** box. The sender may read the reply, in apps that list their own notes for them (see [Show senders their own notes](../how-to/sender-notes.md)); the internal note is never shown to them. An app that does not list them hides the box with the `replies: false` option.

The panel ends with a history of the item's timestamps.

## Signing in on the standalone page

The page first calls `GET {api}/whoami` with the browser's cookies and no key. If your app uses same-origin cookies and its `authorize` hook accepts them, you are in straight away. The page asks for a key only when that call answers no access: 404, or whatever your app answers for a path it does not have, which is how the API answers a caller without access (or 401, from an auth layer of your app in front of it).

With an app login, the badge reads "admin login" or "read-only login", and there is no sign-out button.

With a key:

- The key is kept in memory only. It is never written to `sessionStorage`, `localStorage` or a cookie, so no other script on the origin can read it. Reloading the page asks for it again.
- The key is sent only to the API the page was served from. The key prompt names that host.
- A read key is view only. The change buttons are disabled, with an explanation.
- An admin key can keep or dismiss suggested fixes, resolve or ignore problems, mark feedback as read, reply to its sender, edit draft text, write suggested fixes, and mark them filed.

The page always talks to the API in the folder above it. Nothing in the address can change that, so a link cannot point the console at another server. To see another API's data, open that API's own `/admin/`.

## How the page is served

The API serves the console files at `{base}/admin/` without a key, when the console is on. `telltale serve` turns it on (`--no-console` turns it off). An app that installs telltale leaves it off unless you set `TELLTALE_CONSOLE=true` (Node option `console: true`). Off, `{base}/admin/` gets your app's own answer, like any path it does not have, so nothing there tells a visitor that the app runs telltale. Turned on, the page is public and its files show which telltale version you run, so prefer [the console inside your app](../how-to/console-in-your-app.md).

The API calls the console makes still need a key or a login. `/meta` reports `console: true` when the page is served.

The files are sent with headers that stop other sites from framing the page and stop it from running inline script or loading from other hosts:

```
Content-Security-Policy: default-src 'self'; frame-ancestors 'self'
X-Frame-Options: SAMEORIGIN
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
```

The page works under that policy: it has no inline scripts or styles and makes no requests to other hosts.

## Filing a GitHub issue

Filing is always done by a person.

1. Press "Open issue on GitHub". A new tab opens GitHub's new-issue form with the title, body and the label `telltale` filled in.
2. Read the draft and press Submit on GitHub.
3. Paste the issue URL back into the console and press "Mark as filed".

The body ends with `<!-- telltale:id=<id> -->`. A long body is trimmed to keep the link under about 8000 characters.

If the repo is public and the suggested fix is not marked safe, the console shows the reasons and asks you to tick a confirm box first.

## Mounting it in your app

`scripts/vendor.sh js <dest>` copies the console to `<dest>/console/`, with the [client core](client.md). Give the backend an `authorize` hook first (see [The app's own login](api.md#the-apps-own-login)), so your app's login means something to the telltale API.

### `TelltaleConsole`

In React, use the `TelltaleConsole` component:

```jsx
import { TelltaleConsole } from './vendor/telltale/console/TelltaleConsole.jsx'
import './vendor/telltale/console/console.css'

<TelltaleConsole apiBase="/api/_telltale" fetch={authedFetch} app="myapp" />
```

| Prop | Default | Meaning |
|---|---|---|
| `apiBase` | required | Where the telltale API lives, such as `/api/_telltale`. |
| `fetch` | none | Your app's authenticated fetch. With it, the console never asks for a key. |
| `app` | first app listed | App to show first. |
| `view` | `'inbox'` | Tab to show first: `inbox` or `stats`. |
| `stage` | `'todo'` | Inbox stage to show first: `todo`, `reported`, `suggested`, `filed` or `closed`. |
| `open` | none | `{type, id}` of an item to open on load. |
| `replies` | `true` | `false` hides the Reply to the sender box, for an app that does not show senders their own notes. |
| `className`, `style` | none | Styling for the wrapper. |

### `mountConsole`

Without React, call `mountConsole(element, options)` from `console/console.js`. It returns `{destroy(), reload()}`.

```js
import { mountConsole } from './vendor/telltale/console/console.js'
import './vendor/telltale/console/console.css'
import { authedFetch } from './myApp'   // your fetch that adds your token

const c = mountConsole(document.getElementById('telltale'), {
  apiBase: '/api/_telltale',   // where the telltale API is mounted
  fetch: authedFetch,          // (url, init) => Promise<Response>
  app: 'myapp',                // optional: the app to show first
})

// when the page goes away:
c.destroy()
```

It takes the same options as the React props, plus one:

| Option | What it does |
|---|---|
| `apiBase` | Where the telltale API is mounted. |
| `fetch` | Your app's authenticated fetch. With it the console never asks for a key, and no access from `/whoami` (404, 405, 401, or an answer that is not from telltale) shows "Not signed in". |
| `app` | The app to show first. |
| `view` | The tab to show first: `inbox` or `stats`. |
| `stage` | The Inbox stage to show first: `todo`, `reported`, `suggested`, `filed` or `closed`. |
| `open` | `{type, id}` opens that item's detail panel on load, over the Inbox. `type` is `proposal`, `group` or `feedback`. |
| `hash` | Keep the current view in the address as `#inbox/<stage>` or `#stats`. The standalone page turns this on. |
| `replies` | `false` hides the Reply to the sender box. Pass it when your app does not show senders their own notes, so an admin does not think a reply reached anyone. |

The console adds the class `tt-console` to `element`. Every class it creates starts with `tt-`, so rules from a CSS framework for names like `.badge`, `.card` or `.row` do not match it by accident.

If the console does not fit your app, you can show the data with your own components instead. [The JavaScript API client](api.md#the-javascript-api-client) is the same API with no UI.

## Styling

`console.css` holds every style, and the console does not load it for you. Import it in your bundler, or link it:

```js
import './vendor/telltale/console/console.css'
```

```html
<link rel="stylesheet" href=".../console/console.css">
```

Then set your design tokens on `.tt-console`. You need no overrides and no `!important`.

```css
/* app.css, loaded before or after console.css */
.tt-console {
  --tt-accent: rgb(var(--color-primary));
  --tt-fg: rgb(var(--color-text));
  --tt-border: rgb(var(--color-border));
  --tt-font-family: var(--font-family-base);
  --tt-radius: var(--radius-md);
}
```

This works because every selector in `console.css` is wrapped in `:where()`, which gives it zero specificity. Any rule of yours wins, whatever the load order. The tokens are declared in `:where(.tt-console)` too, so your `.tt-console { --tt-accent: ... }` always wins.

Font family, font size and text color come from your page. The layout is compact: rows are one line from 40rem wide and two lines below that.

### Tokens

All tokens are set on `.tt-console`. The defaults are in `console.css`.

| Group | Tokens |
|---|---|
| Color | `--tt-fg`, `--tt-muted`, `--tt-bg`, `--tt-surface`, `--tt-surface-raised`, `--tt-border`, `--tt-hover-bg`, `--tt-selected-bg`, `--tt-chip-bg`, `--tt-accent`, `--tt-accent-fg`, `--tt-focus`, `--tt-ok`, `--tt-warn`, `--tt-bad`, `--tt-shadow`, `--tt-toast-bg`, `--tt-toast-fg`, `--tt-logo-accent` |
| Chart | `--tt-series-1` to `--tt-series-8`, `--tt-series-other` |
| Type | `--tt-font-family`, `--tt-font-size`, `--tt-font-family-mono`, `--tt-font-size-sm`, `--tt-font-size-lg`, `--tt-line-height`, `--tt-weight-strong` |
| Space | `--tt-space-1` to `--tt-space-5` (2px, 4px, 8px, 12px, 16px) |
| Shape | `--tt-border-width`, `--tt-radius`, `--tt-radius-pill` |
| Layout | `--tt-main-width`, `--tt-panel-width`, `--tt-panel-top`, `--tt-kind-width`, `--tt-z-panel`, `--tt-z-toast` |
| Controls | `--tt-button-bg`, `--tt-button-fg`, `--tt-button-border`, `--tt-button-padding`, `--tt-input-bg`, `--tt-input-fg`, `--tt-input-border`, `--tt-input-padding` |

A few defaults are worth knowing:

- `--tt-fg` is `currentColor`, and `--tt-font-family` and `--tt-font-size` are `inherit`.
- `--tt-bg` and `--tt-surface` are transparent.
- `--tt-surface-raised` is `Canvas`. It is the background of the detail panel.
- `--tt-logo-accent` is the color of the pulse in the header logo.

The muted, border and chip colors are a `color-mix()` of the text color, so they follow a dark page with no setting. On a dark page, set `--tt-ok`, `--tt-warn` and `--tt-bad` yourself, because their defaults suit a light page.

The chart colors default to a palette checked for color-blind readers on a light page: blue, orange, aqua, yellow, magenta, green, violet and red. Their order matters, because bars next to each other in a stack must differ for every reader, so replace them as a set. On a dark page set the darker steps, as `standalone.css` does. `--tt-series-other` is the gray of `other` and `unknown`, a mix of the text color.

The detail panel is `position: fixed` on the right. If your page has a sticky header, raise `--tt-z-panel` above it, or set `--tt-panel-top` so the panel starts below it.

### Class names

The class names follow BEM. There is one block, `.tt-console`, with elements such as `tt-console__top`, `__tabs`, `__tab`, `__stages`, `__stage`, `__list`, `__row`, `__panel`, `__button`, `__input`, `__select`, `__textarea`, `__table` and `__toast`. Modifiers mark state, such as `__tab--current`, `__row--selected` and `__button--primary`. The full list is in `console.css`.

Badges are a second block, `.tt-badge`, with the modifiers `--high`, `--medium`, `--ok`, `--warn` and `--bad`.

Headings at levels 2, 3 and 4 are `__heading`, `__subheading` and `__minorheading`. They are `div role="heading"`, and form labels are plain `div`s. Your page's rules for bare `h1` to `h3` and `label` do not reach them.

## Files

The console lives in the repo's [console/](https://github.com/databio/telltale/tree/main/console) folder:

- `index.html` is the standalone page, and `boot.js` is the few lines that start it.
- `console.js` is the console itself: `mountConsole`, with sign-in and the page frame. It imports `inbox.js`, `stats.js` and `panels.js` (the Inbox, the Stats and the detail panels) and `ui.js`, which they share.
- `console.css` holds all the styles.
- `standalone.css` adds a page background and a dark theme, for the standalone page only.
- `TelltaleConsole.jsx` is the React wrapper, with its types in `TelltaleConsole.d.ts`.
- `telltale-client.js` is the API client the console is built on. In the repo it is a symlink to `js/telltale-client.js`.
- `favicon.svg` is the icon.

`scripts/vendor.sh python` and `scripts/vendor.sh node` copy the files a server needs to `telltale/console/`. `scripts/vendor.sh js` copies only `console.js` and the modules it imports, `console.css`, `images.js` and the React wrapper. The `dev/` and `test/` folders and `package.json` are for working on the console and are never copied.
