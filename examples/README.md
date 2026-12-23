# Examples

Starting points for connecting an app to telltale's client core (`js/telltale-core.js`). Copy the files you need
into your app and change them to fit: they are yours once copied. They are not vendored, and `scripts/vendor.sh`
does not copy them.

The core does the work that must be the same everywhere: scrubbing, batching, sending and feedback. These files do
the parts that differ by platform: catching errors, sending when the app is closing, and the feedback form.

| Folder | For |
|---|---|
| `web-react/` | A React web app: error hooks, an error boundary and a feedback dialog (pasting a screenshot needs `pasteImage.js` and `TELLTALE_IMAGES` on the server) |
| `react-native/` | A React Native app: error hooks and a feedback screen |
| `plain-web/` | Any web page without React (Astro, Svelte, plain HTML): error hooks and a feedback form |

Each app needs the core first:

```bash
scripts/vendor.sh js path/to/app/src/vendor/telltale
```

Import paths in these files assume that location (`./vendor/telltale/telltale-core.js` from `src/`).
