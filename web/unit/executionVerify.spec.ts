import { describe, expect, it } from 'vitest'

import type { TestResultItem } from '@/types/execution'
import {
  buildSingleCaseVerifyNotes,
  getExecutionStatusLabel,
  getExecutionStatusTagType,
  getResultStatusLabel,
  getResultStatusTagType,
  isTerminalExecutionStatus,
  pickCaseResult,
} from '@/utils/executionVerify'

function makeResult(overrides: Partial<TestResultItem> = {}): TestResultItem {
  return {
    id: 1,
    execution_id: 10,
    test_case_id: 11,
    status: 'passed',
    step_name: 'sip_call',
    duration: 3,
    error_message: null,
    created_at: '2026-12-01T00:00:00',
    ...overrides,
  }
}

describe('执行状态判定', () => {
  it('终态只包含 passed/failed/error/cancelled/timeout', () => {
    for (const status of ['passed', 'failed', 'error', 'cancelled', 'timeout']) {
      expect(isTerminalExecutionStatus(status)).toBe(true)
    }
    for (const status of ['pending', 'running', 'paused', 'unknown', '', null, undefined]) {
      expect(isTerminalExecutionStatus(status)).toBe(false)
    }
  })

  it('状态文案与 Tag 类型覆盖执行/结果两侧', () => {
    expect(getExecutionStatusLabel('pending')).toBe('排队中')
    expect(getExecutionStatusLabel('passed')).toBe('通过')
    expect(getExecutionStatusLabel('whatever')).toBe('whatever')
    expect(getExecutionStatusLabel(null)).toBe('未知')
    expect(getExecutionStatusTagType('passed')).toBe('success')
    expect(getExecutionStatusTagType('failed')).toBe('error')
    expect(getExecutionStatusTagType('cancelled')).toBe('warning')
    expect(getExecutionStatusTagType('unknown-x')).toBe('default')

    expect(getResultStatusLabel('skipped')).toBe('跳过')
    expect(getResultStatusLabel('failed')).toBe('失败')
    expect(getResultStatusTagType('passed')).toBe('success')
    expect(getResultStatusTagType('skipped')).toBe('warning')
    expect(getResultStatusTagType('timeout')).toBe('warning')
    expect(getResultStatusTagType('???')).toBe('default')
  })
})

describe('校验执行辅助', () => {
  it('buildSingleCaseVerifyNotes 带方案、用例与时间戳', () => {
    const text = buildSingleCaseVerifyNotes('TP-1', 'TC-CALL-001', new Date('2026-12-01T02:30:00Z'))
    expect(text).toContain('方案 TP-1')
    expect(text).toContain('TC-CALL-001')
    expect(text).toMatch(/（.+）$/)
  })

  it('pickCaseResult 优先匹配目标用例，其次回退首条', () => {
    const items = [
      makeResult({ id: 1, test_case_id: 11, status: 'skipped' }),
      makeResult({ id: 2, test_case_id: 22, status: 'passed' }),
    ]
    expect(pickCaseResult(items, 22)?.id).toBe(2)
    expect(pickCaseResult(items, 33)?.id).toBe(1)
    expect(pickCaseResult(items, null)?.id).toBe(1)
    expect(pickCaseResult([], 11)).toBeNull()
  })
})
