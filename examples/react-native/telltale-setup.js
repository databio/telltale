// telltale setup for a React Native app. Import this once, first thing in index.js.
import { AppState } from 'react-native'
import * as tt from './vendor/telltale/telltale-core.js'
import { apiFetch } from './api' // your fetch that adds the sign-in; the server takes reports only from signed-in callers
import { version } from '../package.json'

tt.init({
  endpoint: 'https://api.example.org/api/v1', // a full URL: the app is not served from the API's origin
  release: version,
  client: 'myapp', // recorded as the app's own client, not as a browser
  authFetch: apiFetch,
})

// JavaScript errors, including fatal ones. Report, try to send, then let React Native handle it as before.
const previous = ErrorUtils.getGlobalHandler()
ErrorUtils.setGlobalHandler((error, isFatal) => {
  tt.report(isFatal ? 'crash' : 'js_error', { message: error?.message, detail: tt.errDetail(error) })
  tt.flush() // after a fatal error the app may close before this finishes
  previous(error, isFatal)
})

// Send what is queued when the app goes to the background.
AppState.addEventListener('change', (state) => { if (state !== 'active') tt.flush() })

// Optional: wrap the fetch your API calls use so network failures are reported.
// export const trackedFetch = tt.wrapFetch(apiFetch)

// Tell telltale the screen name when it changes, e.g. with React Navigation:
//   <NavigationContainer onStateChange={() => tt.setRoute(navigationRef.getCurrentRoute()?.name)}>
// Not caught here: native (Java or Objective-C) crashes, and errors while the phone is offline are not kept.
