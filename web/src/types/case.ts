/**
 * 测试用例类型定义 — 对齐 33 字段模板 (32 + exception_scenarios)
 */

/** 异常场景项 (设计参考，不参与执行) */
export interface ExceptionScenario {
  scenario: string
  expected_result: string
  verify_points?: string
}

export interface CaseSpecCoverage {
  sentence: string
  covered_by: string
}

export interface CaseSpec {
  format: 'case-spec-v2'
  case_id?: string
  scenario_id: string
  scenario_version: number
  category: string
  slots: Record<string, unknown>
  assertions: Array<Record<string, unknown>>
  evidence: { required: string[]; optional?: string[] }
  compiled: {
    steps: Array<Record<string, unknown>>
    template_digest: string
    compiled_at: string
  }
  source_text?: string
  coverage?: CaseSpecCoverage[]
  uncovered?: string[]
  confidence?: number | null
  review_status?: string
  needs_review?: boolean
}

export interface TestCase {
  /** 步骤存储格式：flow-v1 / case-spec-v2 / structured-v1 / text / empty */
  steps_format?: string
  id: number
  case_id: string
  case_name: string
  module: string
  sub_function: string
  priority: string
  case_type: string
  req_product_id: string
  req_test_id: string
  device_model: string
  board_type: string
  caller_interface: string
  callee_interface: string
  trunk_direction: string
  protocol: string
  access_mode: string
  dtmf_mode: string
  caller_number: string
  callee_number: string
  /** 主叫侧被测设备 ID（devices.id）；空=默认执行设备 */
  caller_device_id?: number | null
  /** 被叫侧被测设备 ID；空或等于主叫设备=本机对呼 */
  callee_device_id?: number | null
  precondition: string
  test_steps: string
  expected_result: string
  verify_points: string
  verify_method: string
  scenario_id?: string | null
  scenario_version?: number | null
  spec_review_status?: string | null
  timeout_sec: number
  retry_count: number
  is_concurrent: string
  need_capture: string
  status: string
  designer: string
  create_date: string
  update_date: string
  remark: string
  exception_scenarios?: ExceptionScenario[] | null
  /** 结构化步骤 (structured-v1)；后端存入 steps 字段为 {"format":"structured-v1","steps":[...]}，见 docs/design/structured-steps-design.md */
  steps_structured?: Array<Record<string, unknown>>
  created_at: string
  updated_at: string
  // 兼容旧字段
  name?: string
  domain?: string
  description?: string
  preconditions?: string
  steps?: any
  tags?: any
  feature?: string
  timeout?: number
  parameters?: Record<string, any>
}

export interface TestCaseCreate {
  case_id: string
  case_name: string
  module: string
  sub_function?: string
  priority?: string
  case_type?: string
  req_product_id?: string
  req_test_id?: string
  device_model?: string
  board_type?: string
  caller_interface?: string
  callee_interface?: string
  trunk_direction?: string
  protocol?: string
  access_mode?: string
  dtmf_mode?: string
  caller_number?: string
  callee_number?: string
  caller_device_id?: number | null
  callee_device_id?: number | null
  precondition?: string
  test_steps?: string
  expected_result?: string
  verify_points?: string
  verify_method?: string
  timeout_sec?: number
  retry_count?: number
  is_concurrent?: string
  need_capture?: string
  status?: string
  designer?: string
  create_date?: string
  update_date?: string
  remark?: string
  exception_scenarios?: ExceptionScenario[] | null
  /** 结构化步骤 (structured-v1)；见 docs/design/structured-steps-design.md */
  steps_structured?: Array<Record<string, unknown>>
}

export interface DropdownOption {
  label: string
  value: string
  [key: string]: unknown
}

/** 下拉选项分组响应 (后端返回格式) */
export interface DropdownGroup {
  key: string
  label: string
  options: string[]
}

export interface DropdownGroups {
  module: DropdownOption[]
  priority: DropdownOption[]
  case_type: DropdownOption[]
  device_model: DropdownOption[]
  board_type: DropdownOption[]
  caller_interface: DropdownOption[]
  callee_interface: DropdownOption[]
  trunk_direction: DropdownOption[]
  protocol: DropdownOption[]
  access_mode: DropdownOption[]
  dtmf_mode: DropdownOption[]
  is_concurrent: DropdownOption[]
  need_capture: DropdownOption[]
  status: DropdownOption[]
  verify_method: DropdownOption[]
}

export interface ImportError {
  row: number
  message: string
}

export interface ImportResult {
  success_count: number
  failed_count: number
  errors: ImportError[]
}

export interface ValidateError {
  row?: number
  field?: string
  message: string
}
