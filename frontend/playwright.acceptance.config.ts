import { defineConfig, devices } from '@playwright/test'

// Acceptance run against a server that acceptance/m2/server.py has already started on port 8765
// (isolated Milestone 2 database and uploads). No web server is started here.
export default defineConfig({
  testDir: './e2e-acceptance',
  fullyParallel: false,
  workers: 1,
  reporter: [['list'], ['json', { outputFile: '../docs/acceptance/m2-final/data/ui-results-latest.json' }]],
  timeout: 240_000,
  expect: { timeout: 15_000 },
  use: { actionTimeout: 15_000, baseURL: 'http://127.0.0.1:8765', trace: 'off', timezoneId: 'UTC' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
