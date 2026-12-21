import { beforeEach, describe, expect, it, vi } from 'vitest'

import { scenarioMatrixApi } from '@/api/scenarioMatrix'
import type { ApiEnvelope } from '@/api/core'

const { coreGet, corePost } = vi.hoisted(() => ({
  coreGet: vi.fn(),
  corePost: vi.fn(),
}))

vi.mock('@/api/core', () => ({
  apiClient: { get: coreGet, post: corePost },
}))

describe('scenario matrix API client', () => {
  beforeEach(() => {
    coreGet.mockReset()
    corePost.mockReset()
  })

  it('loads the catalog from /scenario/matrix', async () => {
    const response: ApiEnvelope<unknown> = { success: true, message: 'ok', data: {} }
    coreGet.mockResolvedValue(response)
    await expect(scenarioMatrixApi.catalog()).resolves.toEqual(response)
    expect(coreGet).toHaveBeenCalledWith('/scenario/matrix')
  })

  it('posts one case to /scenario/map', async () => {
    const testCase = { case_id: 'TC-001', test_steps: '主叫拨打被叫' }
    corePost.mockResolvedValue({ success: true, message: 'ok', data: {} })
    await scenarioMatrixApi.mapCase(testCase)
    expect(corePost).toHaveBeenCalledWith('/scenario/map', { case: testCase })
  })

  it('posts a case library to /scenario/coverage', async () => {
    const cases = [{ case_id: 'TC-001' }, { case_id: 'TC-002' }]
    corePost.mockResolvedValue({ success: true, message: 'ok', data: {} })
    await scenarioMatrixApi.coverage(cases, true)
    expect(corePost).toHaveBeenCalledWith('/scenario/coverage', {
      cases,
      include_mappings: true,
    })
  })
})
