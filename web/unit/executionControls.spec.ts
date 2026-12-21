import { describe, expect, it } from 'vitest'

import { retryExecutionUrl } from '@/api/execution'
import {
  EXECUTION_STATUS_LABEL,
  EXECUTION_STATUS_OPTIONS,
  EXECUTION_STATUS_TAG_TYPE,
  canRetryExecutionResult,
  getExecutionControlErrorMessage,
  getExecutionControlSuccessMessage,
} from '@/types/execution'

describe('execution controls', () => {
  it('maps the paused status in filters, labels and tags', () => {
    expect(EXECUTION_STATUS_OPTIONS).toContainEqual({ label: '已暂停', value: 'paused' })
    expect(EXECUTION_STATUS_LABEL.paused).toBe('已暂停')
    expect(EXECUTION_STATUS_TAG_TYPE.paused).toBe('warning')
  })

  it('builds retry URLs for whole-batch, single-case and failed-only retries', () => {
    expect(retryExecutionUrl('EXEC-1')).toBe('/test/retry/EXEC-1')
    expect(retryExecutionUrl('EXEC-1', 42)).toBe('/test/retry/EXEC-1?test_case_id=42')
    expect(retryExecutionUrl('EXEC/1', 42)).toBe('/test/retry/EXEC%2F1?test_case_id=42')
    expect(retryExecutionUrl('EXEC-1', undefined, true)).toBe('/test/retry/EXEC-1?only_failed=true')
  })

  it('only allows retrying failed, error or timeout rows with a test-case primary key', () => {
    expect(canRetryExecutionResult({ status: 'failed', test_case_id: 1 })).toBe(true)
    expect(canRetryExecutionResult({ status: 'error', test_case_id: 1 })).toBe(true)
    expect(canRetryExecutionResult({ status: 'timeout', test_case_id: 1 })).toBe(true)
    expect(canRetryExecutionResult({ status: 'passed', test_case_id: 1 })).toBe(false)
    expect(canRetryExecutionResult({ status: 'skipped', test_case_id: 1 })).toBe(false)
    expect(canRetryExecutionResult({ status: 'failed', test_case_id: 0 })).toBe(false)
  })

  it('turns pause/resume HTTP failures into actionable messages', () => {
    expect(getExecutionControlErrorMessage({ response: { status: 404 } }, 'pause')).toContain('不存在')
    expect(getExecutionControlErrorMessage({ response: { status: 409 } }, 'resume')).toContain('状态')
    expect(getExecutionControlErrorMessage({ response: { status: 503 } }, 'resume')).toContain('暂不可用')
    expect(getExecutionControlErrorMessage(new Error('network down'), 'pause')).toContain('network down')
  })

  it('reports idempotent control requests without claiming a state change', () => {
    expect(getExecutionControlSuccessMessage('pause', true)).toContain('已请求暂停')
    expect(getExecutionControlSuccessMessage('pause', false)).toContain('无需重复')
    expect(getExecutionControlSuccessMessage('resume', true)).toContain('已请求继续')
    expect(getExecutionControlSuccessMessage('resume', false)).toContain('无需重复')
  })
})
