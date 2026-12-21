/**
 * 测试方案类型定义
 * 与后端 /api/plan 对齐（用例包/回归方案）
 */

export type PlanStatus = '草稿' | '已激活' | '已废弃'

/** 动态筛选条件：与静态用例包合并解析 */
export interface PlanDynamicFilter {
  modules?: string[]
  priorities?: string[]
  case_types?: string[]
  keyword?: string
  statuses?: string[]
}

/** 静态用例包条目：case_id（TC-xxx）或 test_case_id（数字主键）二选一 */
export interface PlanCaseItem {
  case_id?: string
  test_case_id?: number
  note?: string
}

/** 方案执行配置（后端预留结构，前端只透传展示） */
export interface PlanExecutionConfig {
  device_id?: number | null
  [key: string]: unknown
}

/** 方案（列表项 / 详情中的 plan 对象） */
export interface TestPlan {
  id: number
  plan_id: string
  name: string
  objective?: string | null
  dynamic_filter?: PlanDynamicFilter | null
  device_id?: number | null
  execution_config?: PlanExecutionConfig | null
  status: PlanStatus | string
  designer?: string | null
  remark?: string | null
  static_case_count: number
  created_at: string
  updated_at: string
}

/** 详情页静态用例明细行（按 seq 排序） */
export interface PlanCaseRow {
  seq: number
  note?: string | null
  test_case_id?: number | null
  case_id?: string | null
  case_name?: string | null
  module?: string | null
  priority?: string | null
  status?: string | null
  caller_number?: string | null
  callee_number?: string | null
}

/** 详情页分布摘要 */
export interface PlanSummary {
  static_count: number
  by_module: Record<string, number>
  by_priority: Record<string, number>
  warnings: string[]
}

/** GET /plan/detail 返回 data */
export interface PlanDetailData {
  plan: TestPlan
  cases: PlanCaseRow[]
  summary: PlanSummary
}

/** POST /plan/create 请求体 */
export interface TestPlanCreate {
  name: string
  plan_id?: string
  objective?: string
  dynamic_filter?: PlanDynamicFilter
  device_id?: number | null
  designer?: string
  remark?: string
  case_items?: PlanCaseItem[]
}

/** GET /plan/list 查询参数 */
export interface PlanListParams {
  page?: number
  page_size?: number
  status?: string | null
  keyword?: string | null
}

/** POST /plan/preview 返回 data（干跑解析，不投递） */
export interface PlanPreview {
  plan_id: string
  total: number
  static_count: number
  dynamic_count: number
  by_module: Record<string, number>
  by_priority: Record<string, number>
  warnings: string[]
  case_ids: string[]
}

/** POST /plan/run 请求体 */
export interface PlanRunRequest {
  plan_id: string
  device_id?: number | null
  notes?: string
  triggered_by?: string
}

/** POST /plan/run 返回 data */
export interface PlanRunData {
  batch_id: string
  execution_id: number
  total_cases: number
  plan_id: string
}

/** 方案状态下拉选项 */
export const PLAN_STATUS_OPTIONS: Array<{ label: string; value: string }> = [
  { label: '草稿', value: '草稿' },
  { label: '已激活', value: '已激活' },
  { label: '已废弃', value: '已废弃' },
]

/** 方案状态 → Naive UI Tag 类型映射 */
export const PLAN_STATUS_TAG_TYPE: Record<
  string,
  'success' | 'warning' | 'error' | 'info' | 'default'
> = {
  草稿: 'default',
  已激活: 'success',
  已废弃: 'error',
}

/** 从错误对象中提取 HTTP 4xx 的 detail（后端校验失败走 detail 字段），供 message/dialog 直接展示 */
export function getPlanErrorMessage(error: unknown, fallback: string): string {
  const candidate = error as {
    response?: { data?: { detail?: unknown; message?: unknown } }
    message?: unknown
  } | null
  const detail = candidate?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  const message = candidate?.response?.data?.message
  if (typeof message === 'string' && message) return message
  const raw = candidate?.message
  return typeof raw === 'string' && raw ? `${fallback}：${raw}` : fallback
}
