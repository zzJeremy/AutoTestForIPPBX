/**
 * reportView 纯函数单元测试（M14）
 * 运行：cd web && npm run test:unit
 */
import { describe, expect, it } from 'vitest'

import {
  buildDomainChartOption,
  formatRelativeTime,
  overallPassRate,
  toRecentExecutions,
  unwrapList,
  unwrapTotal,
} from '../src/utils/reportView'
import type { DomainStatItem, HistoryItemLike } from '../src/utils/reportView'

// 用本地时间构造，结果与运行机器的时区无关
const NOW = new Date(2026, 10, 23, 14, 0) // 2026-11-23 14:00
const at = (y: number, mo: number, d: number, h: number, mi: number) =>
  new Date(y, mo - 1, d, h, mi).toISOString()

describe('unwrapList', () => {
  it('accepts a bare array', () => {
    expect(unwrapList([1, 2])).toEqual([1, 2])
  })

  it('accepts { data: [] }', () => {
    expect(unwrapList({ success: true, data: [1] })).toEqual([1])
  })

  it('accepts paginated { data: { items } } (regression: report page domain chart was always empty)', () => {
    expect(unwrapList({ success: true, data: { items: ['a'], total: 1 } })).toEqual(['a'])
  })

  it('accepts { items }', () => {
    expect(unwrapList({ items: [3] })).toEqual([3])
  })

  it.each([null, undefined, 'x', 42, {}, { data: null }, { data: { items: 'no' } }])(
    'returns [] for %j',
    (value) => {
      expect(unwrapList(value)).toEqual([])
    },
  )
})

describe('unwrapTotal', () => {
  it('prefers data.total', () => {
    expect(unwrapTotal({ data: { items: [1], total: 250 } })).toBe(250)
  })

  it('reads top-level total', () => {
    expect(unwrapTotal({ items: [], total: 7 })).toBe(7)
  })

  it('falls back to list length', () => {
    expect(unwrapTotal({ data: [1, 2, 3] })).toBe(3)
    expect(unwrapTotal(null)).toBe(0)
  })
})

describe('overallPassRate', () => {
  it('excludes skipped cases from the denominator', () => {
    const items: HistoryItemLike[] = [
      { batch_id: 'A', status: 'passed', total_cases: 10, passed: 6, skipped: 2 },
      { batch_id: 'B', status: 'failed', total_cases: 4, passed: 1, skipped: 0 },
    ]
    // (6 + 1) / ((10 - 2) + 4) = 58.33… → 58.3
    expect(overallPassRate(items)).toBe(58.3)
  })

  it('returns null when nothing was actually executed', () => {
    expect(overallPassRate([])).toBeNull()
    expect(
      overallPassRate([{ batch_id: 'A', status: 'failed', total_cases: 3, passed: 0, skipped: 3 }]),
    ).toBeNull()
  })

  it('ignores negative executed counts from inconsistent data', () => {
    expect(
      overallPassRate([
        { batch_id: 'A', status: 'failed', total_cases: 1, passed: 0, skipped: 5 },
        { batch_id: 'B', status: 'passed', total_cases: 2, passed: 2, skipped: 0 },
      ]),
    ).toBe(100)
  })
})

describe('formatRelativeTime', () => {
  it('shows HH:mm for today', () => {
    expect(formatRelativeTime(at(2026, 11, 23, 9, 5), NOW)).toBe('09:05')
  })

  it('shows 昨天 for yesterday', () => {
    expect(formatRelativeTime(at(2026, 11, 22, 23, 59), NOW)).toBe('昨天 23:59')
    expect(formatRelativeTime(at(2026, 11, 22, 0, 0), NOW)).toBe('昨天 00:00')
  })

  it('shows MM-DD HH:mm within the same year', () => {
    expect(formatRelativeTime(at(2026, 11, 21, 8, 30), NOW)).toBe('11-21 08:30')
  })

  it('shows full date for other years', () => {
    expect(formatRelativeTime(at(2025, 12, 31, 18, 0), NOW)).toBe('2025-12-31 18:00')
  })

  it.each([null, undefined, '', 'not-a-date'])('returns — for %j', (value) => {
    expect(formatRelativeTime(value, NOW)).toBe('—')
  })
})

describe('toRecentExecutions', () => {
  const items: HistoryItemLike[] = [
    { execution_id: 1, batch_id: 'OLD', status: 'passed', pass_rate: 100, start_time: at(2026, 11, 20, 10, 0) },
    { execution_id: 2, batch_id: 'NEW', status: 'failed', pass_rate: 50, skipped: 3, start_time: at(2026, 11, 23, 13, 30) },
    { execution_id: 3, batch_id: 'MID', status: 'running', start_time: at(2026, 11, 22, 16, 20) },
    { execution_id: 4, batch_id: 'NOTIME', status: 'pending', start_time: null },
  ]

  it('sorts newest first and maps fields', () => {
    const recent = toRecentExecutions(items, NOW)

    expect(recent.map((r) => r.batchId)).toEqual(['NEW', 'MID', 'OLD', 'NOTIME'])
    expect(recent[0]).toEqual({
      id: 2,
      batchId: 'NEW',
      status: 'failed',
      statusLabel: '失败',
      tagType: 'error',
      passRate: 50,
      skipped: 3,
      time: '13:30',
    })
    expect(recent[1]).toMatchObject({ statusLabel: '运行中', tagType: 'info', passRate: 0, skipped: 0, time: '昨天 16:20' })
    expect(recent[3].time).toBe('—')
  })

  it('respects the limit', () => {
    expect(toRecentExecutions(items, NOW, 2)).toHaveLength(2)
  })

  it('does not mutate the input', () => {
    const copy = items.map((i) => i.batch_id)
    toRecentExecutions(items, NOW)
    expect(items.map((i) => i.batch_id)).toEqual(copy)
  })

  it('keeps unknown statuses readable', () => {
    const [r] = toRecentExecutions([{ id: 9, batch_id: 'X', status: 'weird' }], NOW)
    expect(r).toMatchObject({ id: 9, statusLabel: 'weird', tagType: 'default' })
  })
})

describe('buildDomainChartOption', () => {
  const stats: DomainStatItem[] = [
    { domain: '基本呼叫', total: 6, passed: 3, failed: 1, errors: 1, skipped: 1, pass_rate: 60 },
    { domain: '告警验证', total: 2, passed: 2, failed: 0, pass_rate: 100 }, // 旧接口无 errors/skipped
  ]

  it('builds five stacked series including errors, skipped and inconclusive', () => {
    const opt = buildDomainChartOption(stats)

    expect(opt.series.map((s) => s.name)).toEqual(['通过', '失败', '错误', '跳过', '证据不足'])
    expect(opt.series.every((s) => s.stack === 'total')).toBe(true)
    expect(opt.series.map((s) => s.data)).toEqual([
      [3, 2],
      [1, 0],
      [1, 0],
      [1, 0],
      [0, 0],
    ])
  })

  it('puts categories on x by default and on y when horizontal', () => {
    expect(buildDomainChartOption(stats).xAxis).toMatchObject({ type: 'category', data: ['基本呼叫', '告警验证'] })
    const horizontal = buildDomainChartOption(stats, { horizontal: true })
    expect(horizontal.yAxis).toMatchObject({ type: 'category', data: ['基本呼叫', '告警验证'] })
    expect(horizontal.xAxis).toMatchObject({ type: 'value' })
  })

  it('handles empty data', () => {
    const opt = buildDomainChartOption([])
    expect(opt.series.every((s) => s.data.length === 0)).toBe(true)
  })
})
