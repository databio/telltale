---
description: Let people attach one screenshot to a feedback note, and see it in the console. Optional and off by default.
---

# How to take screenshots with feedback

A note can carry one picture, such as a screenshot: a PNG, JPEG or WebP of at most 2 MB. Admins see it in the console. The reviewer never gets it, and a GitHub issue only links to it. This is optional and off by default, in both the Python and the Node package.

1. Turn it on in the backend:

    ```bash
    TELLTALE_IMAGES=true
    ```

    In Node you can pass `images: true` to `createTelltale` instead. Call `tt.install(app)` before your own JSON body parser, as usual: a parser that runs first refuses a picture over its own limit (100 KB for `express.json()`).

    telltale stores pictures in their own table, `feedback_image` (`telltale_feedback_image` outside Postgres), which it creates the first time it needs it. Each app's pictures may take up to 500 MB (`TELLTALE_IMAGES_MAX_MB`, Node `imagesMaxMb`). Past that, saving a new picture deletes the oldest ones. Their notes stay, and the console no longer shows a picture for them.

2. Let people paste or pick a picture in your feedback form, and send it as a data URL with the note:

    ```js
    import { sendFeedback } from './vendor/telltale/telltale-core.js'

    const asDataUrl = (file) => new Promise((resolve, reject) => {
      const r = new FileReader()
      r.onload = () => resolve(r.result)
      r.onerror = () => reject(r.error)
      r.readAsDataURL(file)
    })

    // file: from <input type="file" accept="image/png,image/jpeg,image/webp">, or a paste event:
    // [...event.clipboardData.files].find((f) => f.type.startsWith('image/'))
    const image = file ? await asDataUrl(file) : undefined
    await sendFeedback({ text, category, image })
    ```

    In React Native, image pickers give base64 directly; pass it as `image`. A picture over 2 MB is refused with 413, and anything that is not a PNG, JPEG or WebP with 422. In both cases the note is not kept, so tell the person and let them try again. Check the size in the form first if you like (`file.size <= 2 * 1024 * 1024`).

3. See it in the console. Open a feedback note: the picture shows under the message. Only an admin signed in to the app itself (or through a trusted issuer) sees it; a console used with a key says a picture is attached. The standalone console loads the add-on by itself. A console inside your app needs one more import next to `console.js`:

    ```js
    import './vendor/telltale/console/images.js'
    ```

    When you open a GitHub issue from a suggested fix, the issue text gets a link to each cited note's picture. Only your app's admins can open the link.

## Privacy

Pictures are not scrubbed, so a screenshot can show anything that was on the screen. telltale does the simple things: the feature is off until you turn it on, only signed-in callers may send feedback (unless you opened intake), only admins who are people see pictures, the reviewer and the command line never get them, and GitHub issues link to them instead of showing them. Tell your users in the form that the picture goes to your team.

## Turning it off or removing it

Set `TELLTALE_IMAGES=false` (or leave it out). Pictures already stored stay in their table; drop it with `DROP TABLE telltale_feedback_image` (Postgres: `DROP TABLE telltale.feedback_image`).

To remove the code, delete `python/telltale/images.py`, `node/telltale/images.js`, `console/images.js`, their tests and this page, and the lines marked `images.py`, `images.js` or `SPEC 11` in the rest of the package (`SPEC.md` section 11 lists what the feature touches).
