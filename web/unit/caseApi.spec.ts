import { beforeEach, describe, expect, expectTypeOf, it, vi } from 'vitest'

import { buildCaseCoverageRows, caseApi } from '@/api/case'
import { caseApi as legacyCaseApi } from '@/api/client'
import type { ApiEnvelope } from '@/api/core'
import type { CaseSpec } from '@/types/case'

const { coreGet } = vi.hoisted(() => ({ coreGet: vi.fn() }))

vi.mock('@/api/core', () => ({
  apiClient: { get: coreGet },
}))

describe('case export APIs', () => {
  beforeEach(() => {
    coreGet.mockReset()
  })

  it('forwards opt-in case-spec columns for Excel export', async () => {
    const blob = new Blob(['xlsx'])
    coreGet.mockResolvedValue(blob)

    await expect(caseApi.exportExcel({ include_spec: true, scenario_id: 'call.ip_to_ip' })).resolves.toBe(blob)
    expect(coreGet).toHaveBeenCalledWith('/case/export', {
      params: { include_spec: true, scenario_id: 'call.ip_to_ip' },
      responseType: 'blob',
    })
  })

  it('requests JSON export without changing the blob response contract', async () => {
    const blob = new Blob(['[]'], { type: 'application/json' })
    coreGet.mockResolvedValue(blob)

    await expect(caseApi.exportJson({ include_spec: true })).resolves.toBe(blob)
    expect(coreGet).toHaveBeenCalledWith('/case/export', {
      params: { include_spec: true, format: 'json' },
      responseType: 'blob',
    })
  })
})

describe('case-spec coverage view model', () => {
  const spec: CaseSpec = {
    format: 'case-spec-v2',
    scenario_id: 'call.ip_to_ip',
    scenario_version: 1,
    category: 'functional',
    slots: {},
    assertions: [],
    evidence: { required: [] },
    compiled: { steps: [], template_digest: 'digest', compiled_at: '2026-11-30T00:00:00Z' },
    coverage: [{ sentence: '主叫摘机', covered_by: 'step:off_hook' }],
    uncovered: ['等待被叫应答'],
    confidence: 0.8,
    needs_review: true,
  }

  it('marks every original sentence as covered or uncovered with its evidence', () => {
    const rows = buildCaseCoverageRows(spec, '1. 主叫摘机；2. 等待被叫应答；3. 通话后挂机')
    expect(rows.map(({ sentence, status, covered_by }) => ({ sentence, status, covered_by }))).toEqual([
      { sentence: '1. 主叫摘机', status: 'covered', covered_by: 'step:off_hook' },
      { sentence: '2. 等待被叫应答', status: 'uncovered', covered_by: '未覆盖' },
      { sentence: '3. 通话后挂机', status: 'uncovered', covered_by: '未覆盖' },
    ])
    expect(new Set(rows.map((row) => row.key)).size).toBe(rows.length)
  })

  it('falls back to spec sentences when source text is unavailable', () => {
    const rows = buildCaseCoverageRows(spec)
    expect(rows.map((row) => row.sentence)).toEqual(['主叫摘机', '等待被叫应答'])
    expect(rows.map((row) => row.status)).toEqual(['covered', 'uncovered'])
  })
})

describe('case dropdown compatibility APIs', () => {
  beforeEach(() => {
    coreGet.mockReset()
  })

  it('keeps the backend { success, message, data: string[] } envelope for domains', async () => {
    const response: ApiEnvelope<string[]> = {
      success: true,
      message: 'ok',
      data: ['基本呼叫', '告警验证'],
    }
    coreGet.mockResolvedValue(response)

    await expect(caseApi.domains()).resolves.toEqual(response)
    expect(coreGet).toHaveBeenCalledWith('/case/domains')
    expectTypeOf(caseApi.domains()).toEqualTypeOf<Promise<ApiEnvelope<string[]>>>()
  })

  it('keeps the backend envelope for priorities in both API clients', async () => {
    const response: ApiEnvelope<string[]> = {
      success: true,
      message: 'ok',
      data: ['P1', 'P2', 'P3'],
    }
    coreGet.mockResolvedValue(response)

    await expect(caseApi.priorities()).resolves.toEqual(response)
    await expect(legacyCaseApi.priorities()).resolves.toEqual(response)
    expect(coreGet).toHaveBeenCalledTimes(2)
    expect(coreGet).toHaveBeenNthCalledWith(1, '/case/priorities')
    expect(coreGet).toHaveBeenNthCalledWith(2, '/case/priorities')
    expectTypeOf(caseApi.priorities()).toEqualTypeOf<Promise<ApiEnvelope<string[]>>>()
    expectTypeOf(legacyCaseApi.priorities()).toEqualTypeOf<Promise<ApiEnvelope<string[]>>>()
  })
})
