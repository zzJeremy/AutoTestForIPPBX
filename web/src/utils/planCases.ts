/**
 * 方案静态用例包选择器的纯函数（下拉选项合并 / 顺序调整 / 保存载荷）
 *
 * 与组件解耦，便于 vitest 覆盖边界：重复项、缺失用例、顺序变化。
 */

import type { PlanCaseItem, PlanCaseRow } from '@/types/plan'

/** 选择器里的用例快照（下拉选项 + 已选明细共用） */
export interface PickableCase {
  case_id: string
  case_name?: string | null
  module?: string | null
  priority?: string | null
  status?: string | null
  test_case_id?: number | null
}

/** 方案明细行 → 选择器选项；用例已删除（无 case_id）返回 null */
export function pickableFromRow(row: PlanCaseRow): PickableCase | null {
  if (!row.case_id) return null
  return {
    case_id: row.case_id,
    case_name: row.case_name ?? null,
    module: row.module ?? null,
    priority: row.priority ?? null,
    status: row.status ?? null,
    test_case_id: row.test_case_id ?? null,
  }
}

/** 合并选项：按 case_id 去重，保留先出现的顺序（旧值优先，避免列表接口覆盖已展示信息） */
export function mergeCaseOptions(current: PickableCase[], incoming: PickableCase[]): PickableCase[] {
  const seen = new Set<string>()
  const merged: PickableCase[] = []
  for (const item of [...current, ...incoming]) {
    if (!item.case_id || seen.has(item.case_id)) continue
    seen.add(item.case_id)
    merged.push(item)
  }
  return merged
}

/** 移动数组元素（offset=-1 上移，1 下移）；越界返回原数组副本 */
export function moveItem<T>(items: T[], index: number, offset: number): T[] {
  const next = [...items]
  const target = index + offset
  if (index < 0 || index >= next.length || target < 0 || target >= next.length) return next
  const [item] = next.splice(index, 1)
  next.splice(target, 0, item)
  return next
}

/** 追加选中：去重、去空白，已存在的保持原位置（新用例默认追加到末尾） */
export function appendSelection(current: string[], picked: string[]): string[] {
  const seen = new Set(current)
  const next = [...current]
  for (const raw of picked) {
    const id = raw.trim()
    if (!id || seen.has(id)) continue
    seen.add(id)
    next.push(id)
  }
  return next
}

/** 已选顺序 → 保存载荷（后端按提交顺序重编 seq） */
export function selectionToCaseItems(selection: string[]): PlanCaseItem[] {
  const seen = new Set<string>()
  const items: PlanCaseItem[] = []
  for (const caseId of selection) {
    const id = caseId.trim()
    if (!id || seen.has(id)) continue
    seen.add(id)
    items.push({ case_id: id })
  }
  return items
}

/** 下拉选项文案：用例ID + 名称 + 优先级/状态，便于一眼识别 */
export function pickableOptionLabel(item: PickableCase): string {
  const extras = [item.priority, item.status].filter(Boolean).join('/')
  const suffix = extras ? `（${extras}）` : ''
  return item.case_name ? `${item.case_id} ${item.case_name}${suffix}` : `${item.case_id}${suffix}`
}
