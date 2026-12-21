import { beforeEach, describe, expect, it, vi } from 'vitest'

import { extractApiError, flowApi, isDigestConflict } from '@/api/flow'
import type { FlowIR } from '@/types/flow'
import type { ApiEnvelope } from '@/api/core'

const { coreGet, corePost, corePut } = vi.hoisted(() => ({
  coreGet: vi.fn(),
  corePost: vi.fn(),
  corePut: vi.fn(),
}))

vi.mock('@/api/core', () => ({
  apiClient: { get: coreGet, post: corePost, put: corePut },
}))

const flow: FlowIR = {
  format: 'flow-v1',
  version: 2,
  nodes: [
    { id: 'start', type: 'start' },
    { id: 'end', type: 'end' },
  ],
  edges: [{ id: 'e1', source: 'start', target: 'end' }],
}

const envelope = <T>(data: T): ApiEnvelope<T> => ({ success: true, message: 'ok', data })

describe('flow API client', () => {
  beforeEach(() => {
    coreGet.mockReset()
    corePost.mockReset()
    corePut.mockReset()
  })

  it('loads the flow aggregate for a case', async () => {
    const payload = envelope({ flow, text: '1. 开始', issues: {}, stats: {} })
    coreGet.mockResolvedValue(payload)
    await expect(flowApi.get(12)).resolves.toBe(payload)
    expect(coreGet).toHaveBeenCalledWith('/case/12/flow')
  })

  it('saves with an optimistic-lock digest', async () => {
    corePut.mockResolvedValue(envelope({ flow, text: '', saved: true }))
    await flowApi.save(12, { flow, base_digest: 'sha256:abc' })
    expect(corePut).toHaveBeenCalledWith('/case/12/flow', { flow, base_digest: 'sha256:abc' })
  })

  it('derives a case-spec case into an editable flow', async () => {
    corePost.mockResolvedValue(envelope({ flow, text: '', derived: true }))
    await flowApi.derive(12)
    expect(corePost).toHaveBeenCalledWith('/case/12/flow/derive', {})
  })

  it('posts validate / preview / render / apply-rules with the flow body', async () => {
    corePost.mockResolvedValue(envelope({}))
    await flowApi.validate(3, flow)
    await flowApi.preview(3, flow)
    await flowApi.render(3, flow)
    await flowApi.applyRules(3, flow)
    await flowApi.applyRules(3, flow, { type: 'assertion' })
    await flowApi.deriveAssertions(3, true)
    expect(corePost.mock.calls.map((call) => call[0])).toEqual([
      '/case/3/flow/validate',
      '/case/3/flow/preview',
      '/case/3/flow/render',
      '/case/3/flow/apply-rules',
      '/case/3/flow/apply-rules',
      '/case/3/flow/derive-assertions',
    ])
    expect(corePost).toHaveBeenNthCalledWith(4, '/case/3/flow/apply-rules', { flow })
    expect(corePost).toHaveBeenNthCalledWith(5, '/case/3/flow/apply-rules', {
      flow,
      suggestion: { type: 'assertion' },
    })
    expect(corePost).toHaveBeenNthCalledWith(6, '/case/3/flow/derive-assertions', { apply: true })
  })

  it('posts NL text sync endpoints with text and optional digest', async () => {
    corePost.mockResolvedValue(envelope({}))
    await flowApi.syncText(5, { text: '1. 注册489999', base_digest: 'sha256:x' })
    await flowApi.applySync(5, { text: '1. 注册489999' })
    expect(corePost).toHaveBeenNthCalledWith(1, '/case/5/flow/sync-text', {
      text: '1. 注册489999',
      base_digest: 'sha256:x',
    })
    expect(corePost).toHaveBeenNthCalledWith(2, '/case/5/flow/apply-sync', {
      text: '1. 注册489999',
    })
  })

  it('reverts without index and reviews with an action payload', async () => {
    corePost.mockResolvedValue(envelope({}))
    await flowApi.revert(7)
    await flowApi.review(7, { action: 'approve', note: 'ok', by: 'tester' })
    expect(corePost).toHaveBeenNthCalledWith(1, '/case/7/flow/revert', {})
    expect(corePost).toHaveBeenNthCalledWith(2, '/case/7/flow/review', {
      action: 'approve',
      note: 'ok',
      by: 'tester',
    })
  })

  it('reads execution replay results', async () => {
    coreGet.mockResolvedValue(envelope({ execution_id: 9, steps: [] }))
    await flowApi.results('case-1')
    expect(coreGet).toHaveBeenCalledWith('/case/case-1/flow/results')
  })
})

describe('flow API error helpers', () => {
  it('extracts 409 digest conflicts from detail or message', () => {
    const detailError = {
      response: { status: 409, data: { detail: '内容已被其他会话修改' } },
    }
    expect(isDigestConflict(detailError)).toBe(true)
    expect(extractApiError(detailError)).toBe('内容已被其他会话修改')

    const messageError = { response: { status: 409, data: { message: '冲突：请刷新' } } }
    expect(extractApiError(messageError)).toBe('冲突：请刷新')
  })

  it('joins validation arrays and falls back to axios message', () => {
    expect(
      extractApiError({
        response: { status: 400, data: { detail: [{ message: '缺少断言' }, '请补充 required 断言'] } },
      }),
    ).toBe('缺少断言；请补充 required 断言')
    expect(extractApiError({ message: 'Network Error' }, '保存失败')).toBe('Network Error')
    expect(extractApiError(null, '保存失败')).toBe('保存失败')
    expect(isDigestConflict(null)).toBe(false)
  })
})
