---
description: Show signed-in people the feedback they sent, with its status and any reply, and reply to them from the console.
---

# How to show senders their own notes

People who send feedback usually never hear what came of it. telltale can list a signed-in sender's own notes, so your app can show them each note with its status and a reply from you. This is in the Python package only for now.

1. Tell telltale who is signed in. Set `actor_hook` as in [Add feedback to an app with sign-in](feedback-with-sign-in.md), so it returns an id such as `user:42` for a signed-in user.

    Each note from a signed-in sender then gets a sender key: a hash of the id `actor_hook` returned. Unlike the caller id on events, it is the same on every day. A note sent while signed out gets no key, so it is never listed.

2. Set `TELLTALE_SECRET` and keep it. The sender key is made from it. Without it the secret is random at each start, and notes sent before a restart no longer match.

3. Add a route that reads the notes of the signed-in user, and only theirs:

    ```python
    @app.get("/api/me/feedback")
    def my_feedback(user=Depends(current_user)):
        notes = tt.sender_notes(f"user:{user.id}", limit=50)
        if notes is None:
            raise HTTPException(503, "Feedback can't be shown right now.")
        return notes
    ```

    Pass exactly what `actor_hook` returns for that user. telltale trusts the id it is given, so your route must decide who is asking: take the id from your sign-in, never from the request.

    The notes come newest first. Each one has `id`, `ts`, `category`, `page`, `text_scrubbed`, `entity_type`, `entity_id`, `status`, `reply` and `updated`. None has the sender's contact, the caller id, your internal note, the GitHub link or the sender key. `text_scrubbed` is the note as telltale keeps it, with emails, phone numbers and other personal details removed, so say so where you show it.

    `sender_notes` reads the database directly; no telltale API route serves it. It returns `None` when telltale is off or the read failed, and it never raises. A new note shows up a few seconds after it is sent, once telltale writes its buffer (`TELLTALE_FLUSH_SECONDS`).

4. Reply to a note. In the console, open the feedback item, write in **Reply to the sender** and press **Save reply**. With the API, send `PATCH {api}/_telltale/feedback/{id}` with `{"reply": "..."}` and an admin key or login. A reply is up to 1000 characters; an empty one clears it. The internal note stays internal.

    Every change to a note sets its `updated` time, so your page can point out what changed since the person last looked.

5. Show the status in plain words. A note's status is one of `new`, `triaged`, `proposed`, `issued`, `resolved` or `dismissed`. For example:

    | Status | Shown as |
    |---|---|
    | `new` | Received |
    | `triaged`, `proposed`, `issued` | Being looked at |
    | `resolved` | Done |
    | `dismissed` | Closed |

    A note with a reply can say "Answered" until it is resolved or dismissed.

6. Check it. Sign in, send a note, wait a few seconds and open your page: the note is there. Reply to it in the console and reload: the reply is there too. Sign in as someone else: their page does not list it.
