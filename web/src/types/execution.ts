/**
 * 执行监控相关类型定义
 * 与后端 app/api/schemas.py 对齐
 */

export type ExecutionStatus =
  | 'pending'
  | 'running'
  | 'paused'
  | 'passed'
  | 'failed'
  | 'error'
  | 'cancelled'
  | 'timeout'
  | 'unknown'

export type TriggerType = 'manual' | 'api' | 'scheduled' | 'mes'

/** /test/run 请求；提交默认执行设备 ID（用例级设备绑定在服务端按用例覆盖），前端不传递 device_config。 */
export interface ExecutionRequest {
  test_case_ids: number[]
  device_id: number
  triggered_by?: string
  notes?: string
}

export interface ExecutionRequestOptions {
  triggered_by?: string
  notes?: string
}

/** 只允许把有效设备 ID 放入执行请求；缺失或非法 ID 必须显式失败，不静默回退全局配置。 */
export function buildExecutionRequest(
  testCaseIds: readonly number[],
  deviceId: number | null | undefined,
  options: ExecutionRequestOptions = {},
): ExecutionRequest {
  if (typeof deviceId !== 'number' || !Number.isSafeInteger(deviceId) || deviceId <= 0) {
    throw new Error('未选择执行设备，请先到设备管理配置并选择被测设备')
  }
  const request: ExecutionRequest = { test_case_ids: [...testCaseIds], device_id: deviceId }
  if (options.triggered_by !== undefined) request.triggered_by = options.triggered_by
  if (options.notes !== undefined) request.notes = options.notes
  return request
}

/** 不在 UI 中回显后端错误体，避免异常响应携带配置或凭据。 */
export function getExecutionRunErrorMessage(error: unknown): string {
  const candidate = error as {
    response?: { status?: number }
    message?: unknown
  } | null
  const status = candidate?.response?.status
  if (status === 400) return '提交执行失败：请求无效，请检查用例与设备配置'
  if (status === 403) return '提交执行失败：无权执行测试，请联系管理员'
  if (status === 404) return '提交执行失败：用例或所选设备不存在，请刷新后重试'
  if (status === 409) return '提交执行失败：所选设备正被其他任务使用，请稍后重试'
  if (status === 503) return '提交执行失败：执行服务暂不可用，请稍后重试'
  const message = candidate?.message
  return typeof message === 'string' && message
    ? `提交执行失败：${message}`
    : '提交执行失败：网络异常，请稍后重试'
}

/** 从路由中读取安全的设备展示标签；仅用于展示，不参与执行请求。 */
export function getExecutionDeviceDisplayLabel(query: Record<string, unknown>): string | null {
  const deviceId = Number(query.device_id)
  const label = query.device_label
  if (!Number.isSafeInteger(deviceId) || deviceId <= 0 || typeof label !== 'string') return null
  const normalized = label.replace(/\s+/g, ' ').trim().slice(0, 300)
  return normalized || null
}

export type ResultStatus =
  | 'passed'
  | 'failed'
  | 'error'
  | 'skipped'
  | 'timeout'
  | 'inconclusive'

/** 执行记录（列表项 / 详情） */
export interface Execution {
  id: number
  batch_id: string
  status: ExecutionStatus | string
  trigger_type?: TriggerType | string | null
  triggered_by?: string | null
  start_time?: string | null
  end_time?: string | null
  duration?: number | null
  total_cases: number
  passed_count: number
  failed_count: number
  error_count: number
  skipped_count: number
  notes?: string | null
  created_at: string
}

/** 执行状态查询响应 */
export interface ExecutionStatusResponse {
  batch_id: string
  status: ExecutionStatus | string
  progress: number
  current_case?: string | null
  passed: number
  failed: number
  errors: number
  skipped: number
  total: number
}

/** 测试结果明细项 */
export interface TestResultItem {
  id: number
  execution_id: number
  test_case_id: number
  status: ResultStatus | string
  step_name: string | null
  duration: number | null
  error_message: string | null
  screenshot_path?: string | null
  step_index?: number | null
  actual_result?: string | null
  start_time?: string | null
  end_time?: string | null
  created_at: string
  /** 关联用例上下文（后端 join test_case 填充） */
  case_id?: string | null
  case_name?: string | null
  module?: string | null
}

/** 列表查询参数 */
export interface ExecutionListParams {
  page?: number
  page_size?: number
  status?: ExecutionStatus | string | null
  keyword?: string | null
}

/** 服务端结果分页/过滤查询参数（/test/results 与 /report/results 共用） */
export interface TestResultQueryParams {
  page?: number
  page_size?: number
  status?: string | null
  case_id?: string | null
  test_case_id?: number | null
  keyword?: string | null
  module?: string | null
  /** /report/results 兼容旧参数（等同 module） */
  domain?: string | null
}

/** 服务端结果聚合摘要（/test/results/{id}/summary 与 /report/results/{id}/summary） */
export interface TestResultStatusCounts {
  passed: number
  failed: number
  error: number
  skipped: number
  inconclusive: number
  timeout: number
}

export interface TestResultModuleCount extends TestResultStatusCounts {
  module: string
  total: number
}

export interface TestResultSummary {
  execution_id: number
  total: number
  status_counts: TestResultStatusCounts
  test_case_count: number
  module_counts: TestResultModuleCount[]
}

/** 重试响应 data 字段 */
export interface RetryResponseData {
  batch_id: string
  execution_id: number
  total_cases?: number
}

/** F011 暂停/继续响应 data 字段 */
export interface ExecutionControlResult {
  batch_id: string
  execution_id: number
  status: ExecutionStatus | string
  last_step_index: number
  changed: boolean
}

export type ExecutionControlAction = 'pause' | 'resume'

export function canRetryExecutionResult(
  result: Pick<TestResultItem, 'status' | 'test_case_id'>,
): boolean {
  return Number.isInteger(result.test_case_id)
    && result.test_case_id > 0
    && ['failed', 'error', 'timeout'].includes(result.status)
}

export function getExecutionControlSuccessMessage(
  action: ExecutionControlAction,
  changed: boolean,
): string {
  const label = action === 'pause' ? '暂停' : '继续'
  return changed ? `已请求${label}` : `当前状态无需重复${label}`
}

export function getExecutionControlErrorMessage(
  error: unknown,
  action: ExecutionControlAction,
): string {
  const label = action === 'pause' ? '暂停' : '继续'
  const candidate = error as {
    response?: { status?: number; data?: { detail?: unknown } }
    message?: unknown
  } | null
  const status = candidate?.response?.status
  if (status === 404) return `${label}失败：批次不存在或已删除`
  if (status === 409) return `${label}失败：当前状态不允许该操作，请刷新后重试`
  if (status === 503) return `${label}失败：执行服务暂不可用，请稍后重试`

  const detail = candidate?.response?.data?.detail
  const message = candidate?.message
  const fallback = typeof detail === 'string' && detail
    ? detail
    : typeof message === 'string' && message
      ? message
      : '未知错误'
  return `${label}失败：${fallback}`
}

/** 删除响应 data 字段 */
export interface DeleteResponseData {
  batch_id: string
  deleted_results: number
  deleted_execution: boolean
}

/** 状态筛选下拉选项 */
export const EXECUTION_STATUS_OPTIONS = [
  { label: '全部', value: '' },
  { label: '待执行', value: 'pending' },
  { label: '运行中', value: 'running' },
  { label: '已暂停', value: 'paused' },
  { label: '通过', value: 'passed' },
  { label: '失败', value: 'failed' },
  { label: '错误', value: 'error' },
  { label: '已取消', value: 'cancelled' },
  { label: '超时', value: 'timeout' },
] as const

/** 状态 → Naive UI Tag 类型映射 */
export const EXECUTION_STATUS_TAG_TYPE: Record<
  string,
  'success' | 'warning' | 'error' | 'info' | 'default'
> = {
  pending: 'info',
  running: 'info',
  paused: 'warning',
  passed: 'success',
  failed: 'error',
  error: 'error',
  cancelled: 'warning',
  timeout: 'warning',
  unknown: 'default',
}

/** 状态中文标签（由筛选选项派生，unknown 单独补） */
export const EXECUTION_STATUS_LABEL: Record<string, string> = {
  ...Object.fromEntries(
    EXECUTION_STATUS_OPTIONS
      .filter((option) => option.value)
      .map((option) => [option.value, option.label]),
  ),
  unknown: '未知',
}

/** 结果状态 → Naive UI Tag 类型 */
export const RESULT_STATUS_TAG_TYPE: Record<
  string,
  'success' | 'error' | 'warning' | 'default'
> = {
  passed: 'success',
  failed: 'error',
  error: 'error',
  timeout: 'warning',
  skipped: 'default',
  inconclusive: 'warning',
}

/** 结果状态 → 中文标签 */
export const RESULT_STATUS_LABEL: Record<string, string> = {
  inconclusive: '证据不足',
  passed: '通过',
  failed: '失败',
  error: '错误',
  timeout: '超时',
  skipped: '跳过',
}
