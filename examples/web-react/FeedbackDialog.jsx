// A feedback dialog on the browser's <dialog>. Swap in your own dialog, fields and toasts.
// <FeedbackDialog open={open} onClose={() => setOpen(false)} signedInAs={user?.name} />
import { useEffect, useRef, useState } from 'react'
import { sendFeedback } from './vendor/telltale/telltale-core.js'
import { imageFrom, shrink } from './pasteImage.js' // optional: pictures need TELLTALE_IMAGES on the server

const MAX = 4000 // the server's limit on a note

export function FeedbackDialog({ open, onClose, signedInAs }) {
  const ref = useRef(null)
  const [text, setText] = useState('')
  const [category, setCategory] = useState('')
  const [status, setStatus] = useState('idle') // idle | sending | sent | error
  const [error, setError] = useState('')
  const [image, setImage] = useState(null) // a data URL

  // A pasted or dropped picture is attached; pasted text goes into the box as usual.
  async function attach(e, data) {
    const file = imageFrom(data)
    if (!file) return
    e.preventDefault()
    try { setImage(await shrink(file)) } catch { setError('That picture could not be attached.'); setStatus('error') }
  }

  useEffect(() => {
    const d = ref.current
    if (open && !d.open) { setStatus('idle'); d.showModal() }
    if (!open && d.open) d.close()
  }, [open])

  async function submit(e) {
    e.preventDefault()
    if (!text.trim() || status === 'sending') return
    setStatus('sending')
    try {
      await sendFeedback({ text: text.trim(), category: category || undefined, image: image || undefined })
      setText(''); setCategory(''); setImage(null); setStatus('sent')
    } catch (err) {
      setError([401, 404, 405].includes(err.status) ? 'Sign in to send feedback.' : err.status === 429 ? 'Too many notes right now. Please try again later.' : err.status === 413 || err.status === 422 ? 'That picture could not be sent. Remove it and try again.' : 'That did not send. Please try again.')
      setStatus('error')
    }
  }

  return (
    <dialog ref={ref} onClose={onClose} aria-labelledby="feedback-title">
      <h2 id="feedback-title">{status === 'sent' ? 'Thanks, we read every note.' : 'Send feedback'}</h2>
      {status === 'sent' ? (
        <button type="button" onClick={onClose}>Close</button>
      ) : (
        <form onSubmit={submit}>
          <label>
            What went wrong, or what would help?
            <textarea rows={6} maxLength={MAX} required value={text} onChange={(e) => setText(e.target.value)}
                      onPaste={(e) => attach(e, e.clipboardData)} onDragOver={(e) => e.preventDefault()} onDrop={(e) => attach(e, e.dataTransfer)} />
          </label>
          {image ? (
            <p>
              <img src={image} alt="Attached picture" style={{ maxWidth: '100%', maxHeight: 160 }} />
              <button type="button" onClick={() => setImage(null)}>Remove picture</button>
            </p>
          ) : <p>You can paste or drop a screenshot into the box.</p>}
          <label>
            Type (optional)
            <select value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">-</option>
              <option value="bug">Bug</option>
              <option value="idea">Idea</option>
              <option value="question">Question</option>
              <option value="other">Other</option>
            </select>
          </label>
          {signedInAs && <p>Sending as {signedInAs}.</p>}
          {status === 'error' && <p role="alert">{error}</p>}
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" disabled={!text.trim() || status === 'sending'}>Send</button>
        </form>
      )}
    </dialog>
  )
}
