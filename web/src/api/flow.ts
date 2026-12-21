/**
 * flow-v1 API 客户端（/api/case/{id}/flow）
 *
 * 契约见 docs/design/flowchart-steps-design.md §7.3。
 * 响应统一为 {success,message,data} 信封；409 表示 base_digest 冲突，
 * 冲突详情在 error.response.data.detail 或 message 里。
 */

import { apiClient } from '@/api/core'
import type { ApiEnvelope } from '@/api/core'
import type {
  FlowApplyRulesData,
  FlowDeriveData,
  FlowGetData,
  FlowIR,
  FlowPreviewData,
  FlowRenderData,
  FlowResultsData,
  FlowRevertData,
  FlowReviewData,
  FlowSaveData,
  FlowSyncData,
  FlowValidateData,
} from '@/types/flow'

export interface FlowPutPayload {
  flow: FlowIR
  base_digest?: string
}

export interface FlowTextPayload {
  text: string
  base_digest?: string
}

export type FlowReviewAction = 'submit' | 'approve' | 'reject'

export interface FlowReviewPayload {
  action: FlowReviewAction
  note?: string
  by?: string
}

const base = (id: number | string) => `/case/${id}/flow`

export const flowApi = {
  /** 读取 flow + 渲染文本 + 一致性问题；用例无 flow 时返回 start→end 骨架 */
  get: (id: number | string) => apiClient.get<ApiEnvelope<FlowGetData>>(base(id)),
  /** 保存（校验 + 编译 + 重渲染 test_steps） */
  save: (id: number | string, payload: FlowPutPayload) =>
    apiClient.put<ApiEnvelope<FlowSaveData>>(base(id), payload),
  /** case-spec-v2 → 可编辑 flow-v1（继承断言/证据，进入评审中） */
  derive: (id: number | string) =>
    apiClient.post<ApiEnvelope<FlowDeriveData>>(`${base(id)}/derive`, {}),
  validate: (id: number | string, flow: FlowIR) =>
    apiClient.post<ApiEnvelope<FlowValidateData>>(`${base(id)}/validate`, { flow }),
  /** 预览干跑：不触设备 */
  preview: (id: number | string, flow: FlowIR) =>
    apiClient.post<ApiEnvelope<FlowPreviewData>>(`${base(id)}/preview`, { flow }),
  /** 文本增量同步（不落库） */
  syncText: (id: number | string, payload: FlowTextPayload) =>
    apiClient.post<ApiEnvelope<FlowSyncData>>(`${base(id)}/sync-text`, payload),
  /** 应用文本同步并落库；errors 非空表示被拒绝 */
  applySync: (id: number | string, payload: FlowTextPayload) =>
    apiClient.post<ApiEnvelope<FlowSyncData>>(`${base(id)}/apply-sync`, payload),
  /** 回滚到保存点（默认上一个） */
  revert: (id: number | string, index?: number) =>
    apiClient.post<ApiEnvelope<FlowRevertData>>(
      `${base(id)}/revert`,
      index === undefined ? {} : { index },
    ),
  review: (id: number | string, payload: FlowReviewPayload) =>
    apiClient.post<ApiEnvelope<FlowReviewData>>(`${base(id)}/review`, payload),
  render: (id: number | string, flow: FlowIR) =>
    apiClient.post<ApiEnvelope<FlowRenderData>>(`${base(id)}/render`, { flow }),
  applyRules: (
    id: number | string,
    flow: FlowIR,
    suggestion?: Record<string, unknown> | null,
  ) =>
    apiClient.post<ApiEnvelope<FlowApplyRulesData>>(`${base(id)}/apply-rules`, {
      flow,
      ...(suggestion ? { suggestion } : {}),
    }),
  /** 按验证方式批量补断言节点（落库仍为草稿，不自动批准） */
  deriveAssertions: (id: number | string, apply = true) =>
    apiClient.post<ApiEnvelope<FlowGetData & { added_count?: number; applied?: boolean }>>(
      `${base(id)}/derive-assertions`,
      { apply },
    ),
  /** 最近一次执行按节点回放（可能为空） */
  results: (id: number | string) =>
    apiClient.get<ApiEnvelope<FlowResultsData>>(`${base(id)}/results`),
}

/** 从 axios 错误中提取后端信息（409 detail / message 优先） */
export function extractApiError(error: unknown, fallback = '请求失败'): string {
  const err = error as {
    message?: string
    response?: { status?: number; data?: { detail?: unknown; message?: unknown } }
  }
  const data = err?.response?.data
  const detail = data?.detail
  const message = data?.message
  const text = (value: unknown): string => {
    if (typeof value === 'string') return value
    if (Array.isArray(value)) {
      return value
        .map((item) => {
          if (typeof item === 'string') return item
          if (item && typeof item === 'object' && 'message' in item) {
            return String((item as { message?: unknown }).message ?? '')
          }
          return ''
        })
        .filter(Boolean)
        .join('；')
    }
    if (value && typeof value === 'object') return JSON.stringify(value)
    return ''
  }
  const picked = text(detail) || text(message)
  if (picked) return picked
  return err?.message || fallback
}

/** 是否为 409（base_digest 乐观锁冲突） */
export function isDigestConflict(error: unknown): boolean {
  const err = error as { response?: { status?: number } }
  return err?.response?.status === 409
}
