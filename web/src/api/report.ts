/**
 * 报告 API 客户端
 * 与后端 /api/report 对齐
 *
 * 除 /report/export/{id} 返回文件流外，其余接口均使用 ApiEnvelope。
 * 分页列表 data 为 { items, total, page, page_size }。
 */

import { apiClient } from '@/api/core'
import type { ApiEnvelope, PageParams, PaginatedData } from '@/api/core'
import type { TestResultItem, TestResultQueryParams, TestResultSummary } from '@/types/execution'

export const REPORT_EXPORT_FORMATS = ['pdf', 'csv', 'html'] as const
export type ReportExportFormat = typeof REPORT_EXPORT_FORMATS[number]

export function reportExportUrl(id: number, format: ReportExportFormat): string {
  return `/report/export/${encodeURIComponent(String(id))}?format=${encodeURIComponent(format)}`
}

export function reportExportFilename(id: number, format: ReportExportFormat): string {
  return `report_${id}.${format}`
}

/** 与后端 ReportSummary 对齐 */
interface ReportSummary {
  execution_id: number
  batch_id: string
  status: string
  total_cases: number
  passed: number
  failed: number
  errors: number
  skipped: number
  pass_rate: number
  duration?: number | null
  start_time?: string | null
  end_time?: string | null
}

/** 与后端 ReportDetail 对齐 */
interface ReportDetail {
  summary: ReportSummary
  results: TestResultItem[]
  domain_stats: ReportDomainStats[]
  trend: ReportTrendPoint[]
}

interface ReportTrendPoint {
  date: string
  total: number
  passed: number
  failed: number
  skipped?: number
  pass_rate: number
}

interface ReportDomainStats {
  domain: string
  total: number
  passed: number
  failed: number
  errors?: number
  skipped?: number
  pass_rate: number
}

/** 历史项（后端 ReportSummary，execution_id 为主键） */
interface ReportHistoryItem extends ReportSummary {
  [key: string]: unknown
}

export interface ReportEvidence {
  id: number
  result_id?: number | null
  execution_id: number
  test_case_id: number
  assertion_id: string
  assertion_type: string
  status: string
  source?: string | null
  payload?: Record<string, unknown> | null
  digest?: string | null
  step_index?: number | null
  created_at: string
}

export const reportApi = {
  detail: (id: number, params?: { include_results?: boolean }) =>
    apiClient.get<ApiEnvelope<ReportDetail>>(`/report/detail/${id}`, { params }),
  evidence: (id: number, params?: PageParams) =>
    apiClient.get<ApiEnvelope<ReportEvidence[]>>(`/report/evidence/${id}`, { params }),
  results: (id: number, params?: TestResultQueryParams) =>
    apiClient.get<ApiEnvelope<PaginatedData<TestResultItem>>>(
      `/report/results/${id}`,
      { params }
    ),
  /** 服务端聚合摘要（与 /test/results/{id}/summary 同结构） */
  resultsSummary: (id: number) =>
    apiClient.get<ApiEnvelope<TestResultSummary>>(`/report/results/${id}/summary`),
  trend: (params?: PageParams) =>
    apiClient.get<ApiEnvelope<ReportTrendPoint[]>>('/report/trend', { params }),
  domainStats: (params?: PageParams) =>
    apiClient.get<ApiEnvelope<PaginatedData<ReportDomainStats>>>(
      '/report/domain-stats',
      { params }
    ),
  history: (params?: PageParams) =>
    apiClient.get<ApiEnvelope<PaginatedData<ReportHistoryItem>>>('/report/history', {
      params,
    }),
  /** 特例：文件流，不套信封 */
  export: (id: number, format: ReportExportFormat) =>
    apiClient.post<Blob>(reportExportUrl(id, format), undefined, {
      responseType: 'blob',
    }),
}
