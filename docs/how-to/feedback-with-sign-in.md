---
description: Put a feedback dialog in your account menu and store the name and email of whoever sent each note.
---

# How to add feedback to an app with sign-in

In an app where people sign in, the feedback dialog belongs in the account menu, and each note should be stored with the name and email of its sender so you can write back.

1. Tell the backend who is signed in and who sent a note. The `actor_hook` returns the user's id, and the `sender_hook` returns `"Name <email>"`:

    ```python
    def actor(request):
        uid = request.state.get("user_id")  # set by your auth code
        return f"user:{uid}" if uid else None


    def sender(request):
        user = current_user(request)  # your app's own sign-in
        return f"{user.name} <{user.email}>" if user else None


    tt.actor_hook = actor
    tt.sender_hook = sender
    ```

    The sender replaces anything typed in the dialog's contact box.

2. Send feedback with your app's sign-in. Give the client core the fetch function your app uses for authenticated calls:

    ```js
    import { configure } from './vendor/telltale/telltale-core.js'

    configure({ authFetch: myAuthedFetch })
    ```

3. Open your feedback dialog from the account menu. Start from `examples/web-react/FeedbackDialog.jsx` and build it with your app's own dialog and fields:

    ```jsx
    const [open, setOpen] = useState(false)

    <MenuItem onClick={() => setOpen(true)}>Send feedback</MenuItem>
    <FeedbackDialog open={open} onClose={() => setOpen(false)} signedInAs={user?.name} />
    ```

    `signedInAs` shows "Sending as ..." in the dialog. It is only a label: the server attaches the real sender with the `sender_hook`.

4. Keep signed-out visitors from leaving a contact. Leave the contact field out of your dialog, and on the server set:

    ```bash
    export TELLTALE_ANON_CONTACT=false
    ```

5. Check it. Sign in, send a note, and open it in the console as an admin. It shows your name and email. Key holders, such as the reviewer, see the note without the sender.
