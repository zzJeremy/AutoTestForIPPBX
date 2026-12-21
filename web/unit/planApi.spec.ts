import { beforeEach, describe, expect, expectTypeOf, it, vi } from 'vitest'

import { planApi } from '@/api/plan'
import type { ApiEnvelope, PaginatedData } from '@/api/core'
import type { TestPlan, PlanCaseItem, PlanRunRequest } from '@/types/plan'
import { getPlanErrorMessage } from '@/types/plan'

const { coreGet, corePost, corePut, coreDelete } = vi.hoisted(() => ({
  coreGet: vi.fn(),
  corePost: vi.fn(),
  corePut: vi.fn(),
  coreDelete: vi.fn(),
}))

vi.mock('@/api/core', () => ({
  apiClient: {
    get: coreGet,
    post: corePost,
    put: corePut,
    delete: coreDelete,
  },
}))

describe('plan API client paths and payloads', () => {
  beforeEach(() => {
    coreGet.mockReset()
    corePost.mockReset()
    corePut.mockReset()
    coreDelete.mockReset()
  })

  it('list hits /plan/list with params and keeps the paginated envelope', async () => {
    const plan: TestPlan = {
      id: 1,
      plan_id: 'PLAN-001',
      name: '回归方案',
      objective: null,
      dynamic_filter: null,
      device_id: null,
      execution_config: null,
      status: '草稿',
      designer: null,
      remark: null,
      static_case_count: 3,
      created_at: '2026-11-27T10:00:00',
      updated_at: '2026-11-27T10:00:00',
    }
    const response: ApiEnvelope<PaginatedData<TestPlan>> = {
      success: true,
      message: 'ok',
      data: { items: [plan], total: 1, page: 1, page_size: 20 },
    }
    coreGet.mockResolvedValue(response)

    await expect(planApi.list({ page: 1, page_size: 20, status: '草稿', keyword: '回归' }))
      .resolves.toEqual(response)
    expect(coreGet).toHaveBeenCalledWith('/plan/list', {
      params: { page: 1, page_size: 20, status: '草稿', keyword: '回归' },
    })
    expectTypeOf(planApi.list()).toEqualTypeOf<Promise<ApiEnvelope<PaginatedData<TestPlan>>>>()
  })

  it('detail/updateCases/delete URL-encode plan_id and pass the case_items payload', async () => {
    coreGet.mockResolvedValue({ success: true, message: 'ok', data: {} })
    corePut.mockResolvedValue({ success: true, message: 'ok', data: { static_case_count: 2 } })
    coreDelete.mockResolvedValue({ success: true, message: 'ok', data: null })

    await planApi.detail('PLAN/A 1')
    expect(coreGet).toHaveBeenCalledWith('/plan/detail/PLAN%2FA%201')

    const items: PlanCaseItem[] = [{ case_id: 'TC-CALL-001' }, { case_id: 'TC-CALL-002', note: 'x' }]
    await planApi.updateCases('PLAN-001', items)
    expect(corePut).toHaveBeenCalledWith('/plan/cases/PLAN-001', { case_items: items })

    await planApi.delete('PLAN-001')
    expect(coreDelete).toHaveBeenCalledWith('/plan/delete/PLAN-001')
  })

  it('preview posts plan_id and run posts the request body as-is', async () => {
    corePost.mockResolvedValue({ success: true, message: 'ok', data: {} })

    await planApi.preview('PLAN-001')
    expect(corePost).toHaveBeenCalledWith('/plan/preview', { plan_id: 'PLAN-001' })

    const request: PlanRunRequest = { plan_id: 'PLAN-001', device_id: 1, triggered_by: 'web' }
    await planApi.run(request)
    expect(corePost).toHaveBeenCalledWith('/plan/run', request)
  })
})

describe('getPlanErrorMessage', () => {
  it('prefers the HTTP 4xx detail field', () => {
    const error = {
      response: { status: 400, data: { detail: '方案 PLAN-001 解析结果为空，无法执行' } },
    }
    expect(getPlanErrorMessage(error, '提交执行失败'))
      .toBe('方案 PLAN-001 解析结果为空，无法执行')
  })

  it('falls back to envelope message, then axios message, then the given fallback', () => {
    expect(getPlanErrorMessage({ response: { data: { message: '名称已存在' } } }, '创建失败'))
      .toBe('名称已存在')
    expect(getPlanErrorMessage({ message: 'Network Error' }, '加载失败')).toBe('加载失败：Network Error')
    expect(getPlanErrorMessage(null, '未知错误')).toBe('未知错误')
  })
})
