import { beforeEach, describe, expect, it, vi } from 'vitest'

import { authApi, validateUserPassword } from '@/api/auth'
import { apiClient } from '@/api/core'

vi.mock('@/api/core', () => ({
  apiClient: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
}))

describe('user management API', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('validates password length and UTF-8 byte limit', () => {
    expect(validateUserPassword('123456789012345')).toContain('16')
    expect(validateUserPassword('1234567890123456')).toBeNull()
    expect(validateUserPassword('密'.repeat(25))).toContain('72')
  })

  it('uses the admin-only user endpoints', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ items: [], total: 0 })
    vi.mocked(apiClient.post).mockResolvedValue({ id: 3 })
    vi.mocked(apiClient.put).mockResolvedValue({ id: 3 })
    vi.mocked(apiClient.delete).mockResolvedValue(undefined)

    await authApi.listUsers()
    await authApi.createUser({ username: 'operator', password: '1234567890123456', role: 'operator' })
    await authApi.updateUser(3, { disabled: true })
    await authApi.deleteUser(3)

    expect(apiClient.get).toHaveBeenCalledWith('/auth/users')
    expect(apiClient.post).toHaveBeenCalledWith('/auth/users', {
      username: 'operator',
      password: '1234567890123456',
      role: 'operator',
    })
    expect(apiClient.put).toHaveBeenCalledWith('/auth/users/3', { disabled: true })
    expect(apiClient.delete).toHaveBeenCalledWith('/auth/users/3')
  })
})
