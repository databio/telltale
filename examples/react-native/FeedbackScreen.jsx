// A feedback screen for React Native. Swap in your own components and styles.
import { useState } from 'react'
import { Pressable, Text, TextInput, View } from 'react-native'
import { sendFeedback } from './vendor/telltale/telltale-core.js'

const MAX = 4000 // the server's limit on a note
const CATEGORIES = [['bug', 'Bug'], ['idea', 'Idea'], ['question', 'Question'], ['other', 'Other']]

export function FeedbackScreen({ onDone }) {
  const [text, setText] = useState('')
  const [category, setCategory] = useState('')
  const [status, setStatus] = useState('idle') // idle | sending | sent | error
  const [error, setError] = useState('')

  async function submit() {
    if (!text.trim() || status === 'sending') return
    setStatus('sending')
    try {
      await sendFeedback({ text: text.trim(), category: category || undefined })
      setStatus('sent')
    } catch (err) {
      setError(err.status === 0 ? 'No connection. Please try again.' : [401, 404, 405].includes(err.status) ? 'Sign in to send feedback.' : err.status === 429 ? 'Too many notes right now. Please try again later.' : 'That did not send. Please try again.')
      setStatus('error')
    }
  }

  if (status === 'sent') {
    return (
      <View style={{ padding: 16, gap: 12 }}>
        <Text>Thanks, we read every note.</Text>
        <Pressable accessibilityRole="button" onPress={onDone}><Text>Done</Text></Pressable>
      </View>
    )
  }
  return (
    <View style={{ padding: 16, gap: 12 }}>
      <Text>What went wrong, or what would help?</Text>
      <TextInput multiline maxLength={MAX} value={text} onChangeText={setText} style={{ minHeight: 120, borderWidth: 1, padding: 8 }} />
      <View style={{ flexDirection: 'row', gap: 8 }}>
        {CATEGORIES.map(([value, label]) => (
          <Pressable key={value} accessibilityRole="radio" accessibilityState={{ selected: category === value }}
            onPress={() => setCategory(category === value ? '' : value)}>
            <Text style={{ fontWeight: category === value ? 'bold' : 'normal' }}>{label}</Text>
          </Pressable>
        ))}
      </View>
      {status === 'error' && <Text accessibilityRole="alert">{error}</Text>}
      <Pressable accessibilityRole="button" disabled={!text.trim() || status === 'sending'} onPress={submit}>
        <Text>{status === 'sending' ? 'Sending...' : 'Send'}</Text>
      </Pressable>
    </View>
  )
}
