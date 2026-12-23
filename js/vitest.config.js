import { defineConfig } from 'vitest/config'
// The core needs no browser, so the tests run in Node.
export default defineConfig({ test: { environment: 'node', include: ['test/**/*.test.js'] } })
