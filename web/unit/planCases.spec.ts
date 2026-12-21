import { describe, expect, it } from 'vitest'

import type { PlanCaseRow } from '@/types/plan'
import {
  type PickableCase,
  appendSelection,
  mergeCaseOptions,
  moveItem,
  pickableFromRow,
  pickableOptionLabel,
  selectionToCaseItems,
} from '@/utils/planCases'

function row(overrides: Partial<PlanCaseRow> = {}): PlanCaseRow {
  return {
    seq: 1,
    case_id: 'TC-CALL-001',
    case_name: 'IP 对 IP 基本呼叫',
    module: '基本呼叫',
    priority: 'P1',
    status: '已激活',
    test_case_id: 11,
    ...overrides,
  }
}

describe('方案用例包选择器辅助', () => {
  it('pickableFromRow 跳过已删除用例，保留展示字段', () => {
    expect(pickableFromRow(row())).toEqual({
      case_id: 'TC-CALL-001',
      case_name: 'IP 对 IP 基本呼叫',
      module: '基本呼叫',
      priority: 'P1',
      status: '已激活',
      test_case_id: 11,
    })
    expect(pickableFromRow(row({ case_id: null }))).toBeNull()
  })

  it('mergeCaseOptions 按 case_id 去重且旧值优先', () => {
    const current: PickableCase[] = [{ case_id: 'TC-A', case_name: '旧名称' }]
    const incoming: PickableCase[] = [
      { case_id: 'TC-A', case_name: '新名称' },
      { case_id: 'TC-B', case_name: 'B' },
      { case_id: 'TC-B', case_name: 'B2' },
    ]
    expect(mergeCaseOptions(current, incoming)).toEqual([
      { case_id: 'TC-A', case_name: '旧名称' },
      { case_id: 'TC-B', case_name: 'B' },
    ])
  })

  it('moveItem 调整顺序且越界时保持原样', () => {
    expect(moveItem(['a', 'b', 'c'], 0, 1)).toEqual(['b', 'a', 'c'])
    expect(moveItem(['a', 'b', 'c'], 2, -1)).toEqual(['a', 'c', 'b'])
    expect(moveItem(['a', 'b', 'c'], 0, -1)).toEqual(['a', 'b', 'c'])
    expect(moveItem(['a', 'b', 'c'], 2, 1)).toEqual(['a', 'b', 'c'])
    const original = ['a', 'b']
    const moved = moveItem(original, 0, 1)
    expect(moved).not.toBe(original)
  })

  it('appendSelection 追加去重且保留原有顺序', () => {
    expect(appendSelection(['TC-A', 'TC-B'], ['TC-B', 'TC-C', ' TC-D '])).toEqual([
      'TC-A', 'TC-B', 'TC-C', 'TC-D',
    ])
    expect(appendSelection([], ['TC-A', '', 'TC-A'])).toEqual(['TC-A'])
    expect(appendSelection(['TC-A'], [])).toEqual(['TC-A'])
  })

  it('selectionToCaseItems 去重、去空白并保持顺序', () => {
    expect(selectionToCaseItems(['TC-B', 'TC-A', 'TC-B', '  ', ' TC-C '])).toEqual([
      { case_id: 'TC-B' },
      { case_id: 'TC-A' },
      { case_id: 'TC-C' },
    ])
    expect(selectionToCaseItems([])).toEqual([])
  })

  it('pickableOptionLabel 组合名称与优先级/状态', () => {
    expect(pickableOptionLabel({
      case_id: 'TC-A', case_name: '名称', priority: 'P1', status: '已激活',
    })).toBe('TC-A 名称（P1/已激活）')
    expect(pickableOptionLabel({ case_id: 'TC-A' })).toBe('TC-A')
    expect(pickableOptionLabel({ case_id: 'TC-A', case_name: '名称' })).toBe('TC-A 名称')
  })
})
