/**
 * 测试方案 API 客户端
 * 与后端 /api/plan 对齐（用例包/回归方案）
 *
 * 后端响应统一为 ApiEnvelope，分页列表 data 为
 * { items, total, page, page_size }；校验失败走 HTTP 400 detail。
 */

import { apiClient } from '@/api/core'
import type { ApiEnvelope, PaginatedData } from '@/api/core'
import type {
  TestPlan,
  TestPlanCreate,
  PlanCaseItem,
  PlanDetailData,
  PlanListParams,
  PlanPreview,
  PlanRunRequest,
  PlanRunData,
} from '@/types/plan'

/** PUT /plan/cases/{plan_id} 返回 data */
export interface PlanCasesUpdateData {
  static_case_count: number
}

export const planApi = {
  list: (params?: PlanListParams) =>
    apiClient.get<ApiEnvelope<PaginatedData<TestPlan>>>('/plan/list', { params }),
  detail: (planId: string) =>
    apiClient.get<ApiEnvelope<PlanDetailData>>(`/plan/detail/${encodeURIComponent(planId)}`),
  create: (data: TestPlanCreate) =>
    apiClient.post<ApiEnvelope<TestPlan>>('/plan/create', data),
  /** 全量替换静态用例包，按提交顺序编 seq；重复 ID 后端拒绝（400） */
  updateCases: (planId: string, caseItems: PlanCaseItem[]) =>
    apiClient.put<ApiEnvelope<PlanCasesUpdateData>>(
      `/plan/cases/${encodeURIComponent(planId)}`,
      { case_items: caseItems }
    ),
  delete: (planId: string) =>
    apiClient.delete<ApiEnvelope<null>>(`/plan/delete/${encodeURIComponent(planId)}`),
  /** 干跑解析：静态用例包 + 动态筛选合并结果，不投递 */
  preview: (planId: string) =>
    apiClient.post<ApiEnvelope<PlanPreview>>('/plan/preview', { plan_id: planId }),
  run: (data: PlanRunRequest) =>
    apiClient.post<ApiEnvelope<PlanRunData>>('/plan/run', data),
}
