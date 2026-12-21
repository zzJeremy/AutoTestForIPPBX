/**
 * 用例工作台 API（/api/case/authoring/*）
 *
 * 设计：docs/design/case-authoring-v3.md
 * 响应统一为 {success,message,data} 信封。
 */

import { apiClient } from '@/api/core'
import type { ApiEnvelope } from '@/api/core'

export type AuthoringBucket =
  | 'needs_migration'
  | 'manual'
  | 'needs_assertion'
  | 'blocked'
  | 'ready'
  | 'active'
  | 'deprecated'

export interface AuthoringItem {
  id: number
  case_id: string
  case_name: string
  format: string
  status: string
  review_status: string | null
  assertion_count: number
  block_count: number
  warn_count: number
  verify_method: string | null
  approvable: boolean
  /** 人工/不可自动化原因（parameters.blocked_reason） */
  blocked_reason?: string
}

export interface AuthoringBucketData {
  count: number
  /** 关键词过滤后的命中数（仅请求 bucket 时由服务端分页计算） */
  filtered_count?: number
  page?: number
  page_size?: number
  total_pages?: number
  items: AuthoringItem[]
}

export interface AuthoringSummaryData {
  counts: Record<string, number>
  buckets: Record<AuthoringBucket, AuthoringBucketData>
  limit_per_bucket: number
  bucket?: AuthoringBucket | null
  keyword?: string
  page?: number
  page_size?: number
  filtered_count?: number | null
}

export interface AuthoringSummaryQuery {
  limitPerBucket?: number
  bucket?: AuthoringBucket
  keyword?: string
  page?: number
  pageSize?: number
}

/** 构造 GET /case/authoring/summary 查询参数（空关键词不发送）。 */
export function buildAuthoringSummaryParams(
  query: AuthoringSummaryQuery = {},
): Record<string, string | number> {
  const params: Record<string, string | number> = {
    limit_per_bucket: query.limitPerBucket ?? 50,
  }
  if (query.bucket) params.bucket = query.bucket
  const keyword = (query.keyword ?? '').trim()
  if (keyword) params.keyword = keyword
  if (query.page !== undefined) params.page = query.page
  if (query.pageSize !== undefined) params.page_size = query.pageSize
  return params
}

export interface AuthoringBucketPageMeta {
  count: number
  filteredCount: number
  page: number
  pageSize: number
  totalPages: number
}

/** 从 summary 响应提取指定桶的分页元数据（兼容无分页字段的旧响应）。 */
export function authoringBucketPageMeta(
  summary: AuthoringSummaryData | null | undefined,
  bucket: AuthoringBucket,
  fallbackPageSize = 20,
): AuthoringBucketPageMeta {
  const bucketData = summary?.buckets?.[bucket]
  const count = summary?.counts?.[bucket] ?? bucketData?.count ?? 0
  const filteredCount = bucketData?.filtered_count ?? bucketData?.count ?? count
  const pageSize = bucketData?.page_size ?? summary?.page_size ?? fallbackPageSize
  const page = bucketData?.page ?? (summary?.bucket === bucket ? summary?.page : undefined) ?? 1
  const totalPages =
    bucketData?.total_pages ??
    (filteredCount > 0 ? Math.ceil(filteredCount / Math.max(1, pageSize)) : 0)
  return { count, filteredCount, page, pageSize, totalPages }
}

export interface AuthoringSkippedMethod {
  method: string
  reason: string
}

export interface AuthoringDeriveResult {
  id: number
  case_id?: string | null
  ok: boolean
  applied?: boolean
  added?: string[]
  added_count?: number
  block_count?: number
  warn_count?: number
  skipped?: AuthoringSkippedMethod[]
  error?: string
}

export interface AuthoringDeriveData {
  applied: boolean
  results: AuthoringDeriveResult[]
  summary: {
    total: number
    ok: number
    failed: number
    added: number
  }
}

export interface AuthoringIssue {
  rule: string
  level: string
  message: string
  node_id?: string | null
  fix?: string | null
}

export interface AuthoringCheckResult {
  id: number
  case_id?: string | null
  ok: boolean
  format?: string
  assertion_count?: number
  block_count?: number
  warn_count?: number
  approvable?: boolean
  reason?: string
  block?: AuthoringIssue[]
  warn?: AuthoringIssue[]
  error?: string
}

export interface AuthoringCheckData {
  results: AuthoringCheckResult[]
  summary: {
    total: number
    approvable: number
    blocked: number
  }
}

export interface AuthoringApproveResult {
  id: number
  case_id?: string | null
  ok: boolean
  status?: string
  review_status?: string | null
  case_status?: string
  error?: string
  block?: AuthoringIssue[]
}

export interface AuthoringApproveData {
  results: AuthoringApproveResult[]
  summary: {
    total: number
    approved: number
    rejected: number
  }
}

export interface SingleDeriveAssertionsData {
  added: string[]
  added_count: number
  skipped: AuthoringSkippedMethod[]
  applied: boolean
  issues: {
    block: AuthoringIssue[]
    warn: AuthoringIssue[]
    suggest: AuthoringIssue[]
    total: number
    blocking: number
  }
  [key: string]: unknown
}

const AUTHORING_BASE = '/case/authoring'

export const authoringApi = {
  /** 作者队列：全量分桶计数 + 每桶限量条目 */
  summary: (limitPerBucket = 50) =>
    apiClient.get<ApiEnvelope<AuthoringSummaryData>>(
      `${AUTHORING_BASE}/summary`,
      { params: { limit_per_bucket: limitPerBucket } },
    ),
  /** 作者队列：对指定桶做关键词过滤 + 服务端分页 */
  summaryPage: (query: AuthoringSummaryQuery) =>
    apiClient.get<ApiEnvelope<AuthoringSummaryData>>(
      `${AUTHORING_BASE}/summary`,
      { params: buildAuthoringSummaryParams(query) },
    ),
  /** 批量补断言；apply=false 为干跑，不落库 */
  deriveAssertions: (caseIds: number[], apply = false) =>
    apiClient.post<ApiEnvelope<AuthoringDeriveData>>(
      `${AUTHORING_BASE}/derive-assertions`,
      { case_ids: caseIds, apply },
    ),
  /** 批量机器检查（0 阻断 + 至少有断言才可批准） */
  machineCheck: (caseIds: number[]) =>
    apiClient.post<ApiEnvelope<AuthoringCheckData>>(
      `${AUTHORING_BASE}/machine-check`,
      { case_ids: caseIds },
    ),
  /** 批量批准：服务端会拒绝有阻断或无断言的用例 */
  approve: (caseIds: number[]) =>
    apiClient.post<ApiEnvelope<AuthoringApproveData>>(
      `${AUTHORING_BASE}/approve`,
      { case_ids: caseIds },
    ),
  /** 单条用例补断言（默认落库为草稿） */
  deriveCaseAssertions: (caseId: number, apply = true) =>
    apiClient.post<ApiEnvelope<SingleDeriveAssertionsData>>(
      `/case/${caseId}/flow/derive-assertions`,
      { apply },
    ),
}
