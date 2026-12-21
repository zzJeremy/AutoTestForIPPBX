/**
 * 单用例"校验执行"的纯函数（状态判定/文案/结果挑选）
 *
 * 与弹窗组件解耦，便于 vitest 覆盖终态判定与结果展示口径。
 */

import type { TestResultItem } from '@/types/execution'
import { EXECUTION_STATUS_TAG_TYPE } from '@/types/execution'

export type TagType = 'success' | 'warning' | 'error' | 'info' | 'default'

/** 批次的终态：不再轮询 */
export const TERMINAL_EXECUTION_STATUSES = ['passed', 'failed', 'error', 'cancelled', 'timeout'] as const

export function isTerminalExecutionStatus(status: string | null | undefined): boolean {
  return Boolean(status) && (TERMINAL_EXECUTION_STATUSES as readonly string[]).includes(String(status))
}

/** 批次状态中文文案 */
export function getExecutionStatusLabel(status: string | null | undefined): string {
  const labels: Record<string, string> = {
    pending: '排队中',
    running: '执行中',
    paused: '已暂停',
    passed: '通过',
    failed: '失败',
    error: '错误',
    cancelled: '已取消',
    timeout: '超时',
    unknown: '未知',
  }
  return labels[String(status || 'unknown')] || String(status || '未知')
}

/** 批次状态 → Tag 类型 */
export function getExecutionStatusTagType(status: string | null | undefined): TagType {
  return (EXECUTION_STATUS_TAG_TYPE[String(status || '')] || 'default') as TagType
}

/** 单条结果状态中文文案 */
export function getResultStatusLabel(status: string | null | undefined): string {
  const labels: Record<string, string> = {
    passed: '通过',
    failed: '失败',
    error: '错误',
    skipped: '跳过',
    timeout: '超时',
  }
  return labels[String(status || '')] || String(status || '未知')
}

/** 单条结果状态 → Tag 类型 */
export function getResultStatusTagType(status: string | null | undefined): TagType {
  const map: Record<string, TagType> = {
    passed: 'success',
    failed: 'error',
    error: 'error',
    skipped: 'warning',
    timeout: 'warning',
  }
  return map[String(status || '')] || 'default'
}

/** 校验执行的执行备注（带方案/用例/时间，便于执行监控检索） */
export function buildSingleCaseVerifyNotes(planId: string, caseId: string, now: Date = new Date()): string {
  const stamp = now.toLocaleString('zh-CN', { hour12: false })
  return `方案 ${planId} 单例校验：${caseId}（${stamp}）`
}

/** 从结果分页里挑出目标用例的结果（结果较少时按 id 兜底） */
export function pickCaseResult(results: TestResultItem[], testCaseId: number | null | undefined): TestResultItem | null {
  if (!results.length) return null
  if (typeof testCaseId === 'number') {
    const matched = results.find((item) => item.test_case_id === testCaseId)
    if (matched) return matched
  }
  return results[0]
}

/** 执行中提示：关闭窗口不会中止后端执行 */
export const VERIFY_CLOSE_RUNNING_HINT = '执行仍在后台继续，可在执行监控中查看结果。'
