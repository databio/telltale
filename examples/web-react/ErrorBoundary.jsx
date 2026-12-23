// Reports a render crash to telltale and shows your fallback.
// <ErrorBoundary fallback={(error, reset) => <p>Something went wrong. <button onClick={reset}>Try again</button></p>}>
import { Component } from 'react'
import { report, errDetail } from './vendor/telltale/telltale-core.js'

export class ErrorBoundary extends Component {
  state = { error: null }

  static getDerivedStateFromError(error) { return { error } }

  componentDidCatch(error) {
    report('render_crash', { message: error?.message, detail: errDetail(error) })
  }

  render() {
    if (!this.state.error) return this.props.children
    return this.props.fallback(this.state.error, () => this.setState({ error: null }))
  }
}
