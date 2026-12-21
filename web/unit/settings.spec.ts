import { describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/api/core'
import {
  MASKED_SECRET,
  applySettingsResponse,
  createSettingsForm,
  omitSecretPlaceholders,
  prepareSettingsUpdate,
  settingsApi,
} from '@/api/settings'

vi.mock('@/api/core', () => ({
  apiClient: {
    get: vi.fn(),
    put: vi.fn(),
  },
}))

describe('settings form secret handling', () => {
  it('starts without a hardcoded port or credentials', () => {
    const form = createSettingsForm()

    expect(form.port).toBeNull()
    expect(form.databaseUrl).toBeNull()
    expect(form.sipPassword).toBeNull()
    expect(form.ippbxPassword).toBeNull()
  })

  it('loads masked secrets, unset values and the runtime port', () => {
    const form = applySettingsResponse(createSettingsForm(), {
      appName: 'Saved platform',
      debug: true,
      port: 18003,
      databaseUrl: MASKED_SECRET,
      redisUrl: 'redis://cache.invalid:6379/0',
      sipRegistrar: 'sip.invalid:5060',
      extRangeStart: 710000,
      extRangeEnd: 719999,
      sipPassword: MASKED_SECRET,
      ippbxUrl: 'https://device.invalid',
      ippbxUser: 'tester',
      ippbxPassword: null,
      has_secret: {
        databaseUrl: true,
        redisUrl: false,
        sipPassword: true,
        ippbxPassword: false,
      },
    })

    expect(form.port).toBe(18003)
    expect(form.appName).toBe('Saved platform')
    expect(form.databaseUrl).toBe(MASKED_SECRET)
    expect(form.sipPassword).toBe(MASKED_SECRET)
    expect(form.ippbxPassword).toBeNull()
    expect(form.redisUrl).toBe('redis://cache.invalid:6379/0')
  })

  it('omits unchanged masks and unset secrets while keeping ordinary fields', () => {
    const form = applySettingsResponse(createSettingsForm(), {
      appName: 'Saved platform',
      port: 18003,
      databaseUrl: MASKED_SECRET,
      redisUrl: MASKED_SECRET,
      sipPassword: MASKED_SECRET,
      ippbxPassword: null,
    })

    expect(prepareSettingsUpdate(form, [
      'appName', 'port', 'databaseUrl', 'redisUrl', 'sipPassword', 'ippbxPassword',
    ])).toEqual({ appName: 'Saved platform', port: 18003 })
  })

  it('keeps a newly entered secret, including an explicit empty value', () => {
    const form = applySettingsResponse(createSettingsForm(), {
      databaseUrl: MASKED_SECRET,
      sipPassword: MASKED_SECRET,
      ippbxPassword: null,
    })
    form.databaseUrl = 'postgresql://test-user:ExampleUrlsecret014@db.invalid/test_db'
    form.sipPassword = ''
    form.ippbxPassword = 'replacement-test-secret'

    expect(prepareSettingsUpdate(form, [
      'databaseUrl', 'sipPassword', 'ippbxPassword',
    ])).toEqual({
      databaseUrl: 'postgresql://test-user:ExampleUrlsecret014@db.invalid/test_db',
      sipPassword: '',
      ippbxPassword: 'replacement-test-secret',
    })
  })

  it('defensively strips placeholders at the API client boundary', async () => {
    const payload = omitSecretPlaceholders({
      appName: 'Saved platform',
      databaseUrl: MASKED_SECRET,
      sipPassword: 'REDACTED',
      ippbxPassword: null,
    })
    expect(payload).toEqual({ appName: 'Saved platform' })

    await settingsApi.update({
      appName: 'Saved platform',
      databaseUrl: MASKED_SECRET,
      sipPassword: 'replacement-test-secret',
    })

    expect(apiClient.put).toHaveBeenCalledWith('/settings', {
      appName: 'Saved platform',
      sipPassword: 'replacement-test-secret',
    })
  })
})
