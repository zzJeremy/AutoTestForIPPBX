/**
 * 测试用例 API 客户端
 * 与后端 /api/case 对齐
 *
 * 后端响应统一为 ApiEnvelope，分页列表 data 为
 * { items, total, page, page_size }。
 */

import { apiClient } from '@/api/core'
import type { ApiEnvelope, PageParams, PaginatedData } from '@/api/core'
import type {
  TestCase,
  TestCaseCreate,
  CaseSpec,
  CaseSpecCoverage,
  DropdownGroup,
  ImportResult,
  ValidateError,
} from '@/types/case'

/** /case/validate 返回的 data 结构（不是 ImportResult） */
export interface CaseValidateData {
  valid_count: number
  invalid_count: number
  errors: ValidateError[]
}

/** /case/domains 与 /case/priorities 返回字符串数组 */
export type CaseOptionValue = string

export interface ScenarioSlot {
  name: string
  kind: 'actor' | 'peer' | 'duration' | 'literal' | 'enum' | 'int' | 'bool'
  required?: boolean
  default?: unknown
  values?: string[]
  unit?: string
}

export interface ScenarioTemplate {
  id: string
  version: number
  category: string
  display_name: string
  applicability: Record<string, unknown>
  slots: ScenarioSlot[]
}

export interface CasePlan {
  case_id: string
  case_kind: 'functional' | 'capacity' | 'manual'
  scenario_id: string
  scenario_version?: number
  slots: Record<string, unknown>
  coverage: Array<{ sentence: string; covered_by: string }>
  uncovered?: string[]
  confidence: number
  needs_review?: boolean
  assertions?: Array<Record<string, unknown>>
}

export interface CaseSpecData {
  /** GET /case/{id}/spec 不返回 valid/errors，预览/应用接口才返回。 */
  valid?: boolean
  errors?: string[]
  spec: CaseSpec
  verify_method: string
  template?: ScenarioTemplate | null
  scenario_id?: string
  scenario_version?: number
  spec_review_status?: string
  status?: string
}

export interface CaseExportParams extends PageParams {
  scenario_id?: string
  spec_review_status?: string
  include_spec?: boolean
  format?: 'excel' | 'json'
}

export interface CaseCoverageRow {
  key: string
  sentence: string
  status: 'covered' | 'uncovered'
  covered_by: string
}

/**
 * 将 spec.coverage/uncovered 映射回原句，供详情页逐句标注。
 * 匹配语义与后端 case_plan_service._check_coverage 保持一致（含子串匹配）。
 */
export function buildCaseCoverageRows(spec: CaseSpec, sourceText = ''): CaseCoverageRow[] {
  const sentences = (sourceText || spec.source_text || '')
    .split(/[。；;\n]/)
    .map((sentence) => sentence.trim())
    .filter(Boolean)
  const coverage = (spec.coverage || []).filter(
    (item): item is CaseSpecCoverage => Boolean(item?.sentence?.trim()),
  )
  const uncovered = new Set((spec.uncovered || []).map((sentence) => sentence.trim()).filter(Boolean))
  const matches = (sentence: string, covered: string) => (
    sentence === covered || sentence.includes(covered) || covered.includes(sentence)
  )
  const keys = sentences.length
    ? sentences
    : [...coverage.map((item) => item.sentence.trim()), ...uncovered]

  return keys.map((sentence, index) => {
    const coveredBy = [...new Set(
      coverage
        .filter((item) => matches(sentence, item.sentence.trim()))
        .map((item) => item.covered_by.trim())
        .filter(Boolean),
    )]
    return {
      key: `${index}:${sentence}`,
      sentence,
      status: coveredBy.length ? 'covered' : 'uncovered',
      covered_by: coveredBy.join('、') || '未覆盖',
    }
  })
}

export interface CaseSpecPayload {
  slots: Record<string, unknown>
  scenario_id?: string
  scenario_version?: number
  assertions?: Array<Record<string, unknown>>
}

export const caseApi = {
  list: (params?: PageParams) =>
    apiClient.get<ApiEnvelope<PaginatedData<TestCase>>>('/case/list', { params }),
  detail: (id: number) => apiClient.get<ApiEnvelope<TestCase>>(`/case/detail/${id}`),
  scenarioTemplates: () =>
    apiClient.get<ApiEnvelope<ScenarioTemplate[]>>('/case/plan/templates'),
  previewPlan: (id: number, plan: CasePlan) =>
    apiClient.post<ApiEnvelope<CaseSpecData>>(`/case/${id}/plan`, { plan }),
  applyPlan: (id: number, plan: CasePlan) =>
    apiClient.post<ApiEnvelope<CaseSpecData>>(`/case/${id}/plan/apply`, { plan }),
  approvePlan: (id: number, note?: string) =>
    apiClient.post<ApiEnvelope<CaseSpecData>>(`/case/${id}/plan/approve`, { note }),
  spec: (id: number) => apiClient.get<ApiEnvelope<CaseSpecData>>(`/case/${id}/spec`),
  previewSpec: (id: number, payload: CaseSpecPayload) =>
    apiClient.post<ApiEnvelope<CaseSpecData>>(`/case/${id}/spec/preview`, payload),
  /**
   * 场景槽位改动直接编译落库（保留 coverage 审计链，进入评审中，需审批后激活）。
   * 与 previewSpec 的区别：会写库；与 applyPlan 的区别：无需重新提交 coverage。
   */
  applySpec: (id: number, payload: CaseSpecPayload) =>
    apiClient.post<ApiEnvelope<CaseSpecData>>(`/case/${id}/spec/apply`, payload),
  create: (data: TestCaseCreate) =>
    apiClient.post<ApiEnvelope<{ case_id: string; id: number }>>('/case/create', data),
  update: (id: number, data: Partial<TestCaseCreate>) =>
    apiClient.put<ApiEnvelope<null>>(`/case/update/${id}`, data),
  delete: (id: number) => apiClient.delete<ApiEnvelope<null>>(`/case/delete/${id}`),
  batchStatus: (ids: number[], status: string) =>
    apiClient.post<ApiEnvelope<{ updated: number }>>(
      `/case/batch-status?status=${encodeURIComponent(status)}`,
      ids
    ),
  /** 按目标设备自动填充用例主叫/被叫号码与出局字冠（换设备免手改） */
  autoFillNumbers: (payload: {
    case_ids: number[]
    device_id: number
    overwrite?: boolean
    fill_prefix?: boolean
    length?: number
  }) =>
    apiClient.post<
      ApiEnvelope<{
        filled: Array<{ case_id: number; case_id_str?: string; caller_number: string | null; callee_number: string | null; prefix: string }>
        skipped: Array<{ case_id: number; reason: string }>
        device_id: number
      }>
    >('/case/auto-fill-numbers', payload),
  dropdowns: () =>
    apiClient.get<ApiEnvelope<{ groups: DropdownGroup[] }>>('/case/dropdowns'),
  template: () => apiClient.get<Blob>('/case/template', { responseType: 'blob' }),
  import: (file: File, dryRun: number = 0) => {
    const formData = new FormData()
    formData.append('file', file)
    return apiClient.post<ApiEnvelope<ImportResult>>(
      `/case/import?dry_run=${dryRun}`,
      formData
    )
  },
  exportExcel: (params?: CaseExportParams) =>
    apiClient.get<Blob>('/case/export', { params, responseType: 'blob' }),
  exportJson: (params?: Omit<CaseExportParams, 'format'>) =>
    apiClient.get<Blob>('/case/export', {
      params: { ...params, format: 'json' },
      responseType: 'blob',
    }),
  validate: (file: File) => {
    const formData = new FormData()
    formData.append('file', file)
    return apiClient.post<ApiEnvelope<CaseValidateData>>('/case/validate', formData)
  },
  domains: () => apiClient.get<ApiEnvelope<CaseOptionValue[]>>('/case/domains'),
  priorities: () => apiClient.get<ApiEnvelope<CaseOptionValue[]>>('/case/priorities'),
}
