// Turn a pasted or dropped picture into a small data URL for sendFeedback({ image }).
// Screenshots from high-resolution screens are often 3-8 MB as PNG, over the server's 2 MB limit, so the picture is
// scaled to at most MAX_WIDTH pixels wide and saved as WebP (JPEG where the browser cannot make WebP).
const MAX_WIDTH = 1600
const LIMIT = 2 * 1024 * 1024

/** The first image file in a paste or drop event's data, or null. */
export function imageFrom(dataTransfer) {
  for (const f of (dataTransfer && dataTransfer.files) || []) if (f.type.startsWith('image/')) return f
  return null
}

/** A data URL of `file`, scaled down; rejects when it cannot be read or is still over 2 MB. */
export async function shrink(file) {
  const bitmap = await createImageBitmap(file)
  const scale = Math.min(1, MAX_WIDTH / bitmap.width)
  const canvas = document.createElement('canvas')
  canvas.width = Math.round(bitmap.width * scale)
  canvas.height = Math.round(bitmap.height * scale)
  canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height)
  bitmap.close()
  let url = canvas.toDataURL('image/webp', 0.85)
  if (!url.startsWith('data:image/webp')) url = canvas.toDataURL('image/jpeg', 0.85) // no WebP encoder: older Safari
  if ((url.length - url.indexOf(',') - 1) * 0.75 > LIMIT) throw new Error('picture too large')
  return url
}
