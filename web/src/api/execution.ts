/**
 * 测试执行 API 客户端
 * 与后端 /api/test 对齐
 *
 * 除 /test/status/{batch_id} 返回原始 ExecutionStatusResponse 外，
 * 其余接口均使用 ApiEnvelope。分页列表 data 为
 * { items, total, page, page_size }；/test/results/{id} 的 data 也为分页对象。
 */

import { apiClient } from '@/api/core'
import type { ApiEnvelope, PaginatedData } from '@/api/core'
import type {
  Execution,
  ExecutionRequest,
  ExecutionStatusResponse,
  ExecutionListParams,
  TestResultItem,
  TestResultQueryParams,
  TestResultSummary,
  RetryResponseData,
  DeleteResponseData,
  ExecutionControlResult,
} from '@/types/execution'
import { buildExecutionRequest } from '@/types/execution'

/** /test/run 返回的 data 结构 */
export interface RunResponseData {
  batch_id: string
  execution_id: number
  total_cases?: number
  status?: string
}

export function retryExecutionUrl(
  batchId: string,
  testCaseId?: number,
  onlyFailed = false,
): string {
  const path = `/test/retry/${encodeURIComponent(batchId)}`
  if (testCaseId) return `${path}?test_case_id=${encodeURIComponent(String(testCaseId))}`
  return onlyFailed ? `${path}?only_failed=true` : path
}

export const testApi = {
  run: (data: ExecutionRequest) => {
    // 显式重建白名单字段，防止调用方意外把设备配置/凭据带入请求体。
    const request = buildExecutionRequest(data.test_case_ids, data.device_id, {
      triggered_by: data.triggered_by,
      notes: data.notes,
    })
    return apiClient.post<ApiEnvelope<RunResponseData>>('/test/run', request)
  },
  /** 特例：后端直接返回状态对象，不套信封 */
  status: (batchId: string) =>
    apiClient.get<ExecutionStatusResponse>(`/test/status/${batchId}`),
  list: (params?: ExecutionListParams) =>
    apiClient.get<ApiEnvelope<PaginatedData<Execution>>>('/test/list', { params }),
  detail: (id: number, params?: { include_results?: boolean }) =>
    apiClient.get<ApiEnvelope<{ execution: Execution; results: TestResultItem[] }>>(
      `/test/detail/${id}`,
      { params }
    ),
  /** 后端返回分页对象 { items, total, page, page_size }，支持服务端过滤 */
  results: (id: number, params?: TestResultQueryParams) =>
    apiClient.get<ApiEnvelope<PaginatedData<TestResultItem>>>(`/test/results/${id}`, { params }),
  /** 服务端聚合摘要（总数/状态计数/用例数/按模块统计） */
  resultsSummary: (id: number) =>
    apiClient.get<ApiEnvelope<TestResultSummary>>(`/test/results/${id}/summary`),
  stop: (batchId: string) =>
    apiClient.post<ApiEnvelope<null>>(`/test/stop/${batchId}`),
  pause: (batchId: string) =>
    apiClient.post<ApiEnvelope<ExecutionControlResult>>(
      `/test/pause/${encodeURIComponent(batchId)}`,
    ),
  resume: (batchId: string) =>
    apiClient.post<ApiEnvelope<ExecutionControlResult>>(
      `/test/resume/${encodeURIComponent(batchId)}`,
    ),
  retry: (batchId: string, testCaseId?: number) =>
    apiClient.post<ApiEnvelope<RetryResponseData>>(retryExecutionUrl(batchId, testCaseId)),
  retryFailed: (batchId: string) =>
    apiClient.post<ApiEnvelope<RetryResponseData>>(retryExecutionUrl(batchId, undefined, true)),
  delete: (batchId: string) =>
    apiClient.delete<ApiEnvelope<DeleteResponseData>>(`/test/delete/${batchId}`),
}
