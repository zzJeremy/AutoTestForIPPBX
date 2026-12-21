import { defineConfig, devices } from '@playwright/test'

const baseURL = process.env.IPPBX_E2E_BASE_URL || 'http://localhost:8888'
const e2eToken = process.env.IPPBX_E2E_TOKEN?.trim()
const listingOnly = process.argv.includes('--list')

if (!e2eToken && !listingOnly) {
  throw new Error(
    'IPPBX_E2E_TOKEN is required for Playwright runs. ' +
    'Generate a short-lived token via /api/auth/login and pass it through the environment; ' +
    'do not disable the frontend route guard or commit credentials.',
  )
}

const storageState = e2eToken
  ? {
      cookies: [],
      origins: [
        {
          origin: new URL(baseURL).origin,
          localStorage: [{ name: 'ippbx_access_token', value: e2eToken }],
        },
      ],
    }
  : undefined

export default defineConfig({
  testDir: './tests',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  workers: 1,
  reporter: 'list',
  timeout: 60000,
  use: {
    baseURL,
    storageState,
    trace: 'on-first-retry',
    actionTimeout: 15000,
    navigationTimeout: 30000,
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
})
