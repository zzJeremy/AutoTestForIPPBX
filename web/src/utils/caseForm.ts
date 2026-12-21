/**
 * 用例编辑表单的共享模型与纯函数
 *
 * 用例列表页（内联弹窗）与测试方案页（用例编辑弹窗）共用同一套字段/映射/校验，
 * 避免两处表单漂移。这里只放无副作用的纯函数，便于 vitest 直接覆盖。
 */

import type { TestCase, TestCaseCreate } from '@/types/case'

/** 用例编辑表单模型（TestCase 的可编辑子集，verify_method 用数组承载多选） */
export interface CaseFormModel {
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
  caller_device_id: number | null
  callee_device_id: number | null
  precondition: string
  test_steps: string
  expected_result: string
  verify_points: string
  verify_method: string[]
  timeout_sec: number
  retry_count: number
  is_concurrent: string
  need_capture: string
  status: string
  designer: string
  create_date: string
  update_date: string
  remark: string
}

/** 新建用例的默认表单值 */
export function defaultCaseForm(): CaseFormModel {
  return {
    id: 0,
    case_id: '',
    case_name: '',
    module: '基本呼叫',
    sub_function: '',
    priority: 'P2',
    case_type: '功能测试',
    req_product_id: '',
    req_test_id: '',
    device_model: '全系列',
    board_type: 'CSU',
    caller_interface: '无',
    callee_interface: '无',
    trunk_direction: '无',
    protocol: 'SIP',
    access_mode: 'SIP终端注册',
    dtmf_mode: '不适用',
    caller_number: '',
    callee_number: '',
    caller_device_id: null,
    callee_device_id: null,
    precondition: '',
    test_steps: '',
    expected_result: '',
    verify_points: '',
    verify_method: [],
    timeout_sec: 60,
    retry_count: 1,
    is_concurrent: '否',
    need_capture: '否',
    status: '草稿',
    designer: '',
    create_date: '',
    update_date: '',
    remark: '',
  }
}

/** 用例 ID 格式：TC-模块缩写-序号（如 TC-CALL-001）；与后端 case_service 校验保持一致 */
export const CASE_ID_PATTERN = /^TC-[A-Z]+-\d{3,}$/

/** 由主被叫号码生成标准前置条件文本 */
export function buildCasePrecondition(callerNumber: string, calleeNumber: string): string {
  const caller = callerNumber.trim()
  const callee = calleeNumber.trim()
  const conditions: string[] = []
  if (caller) conditions.push(`主叫号码 ${caller} 已配置启用并注册正常`)
  if (callee) conditions.push(`被叫号码 ${callee} 已配置启用且可达`)
  if (conditions.length === 0) return ''
  conditions.push('设备运行正常，CDR/告警表可查')
  return conditions.map((condition, index) => `${index + 1}.${condition}`).join('；')
}

/**
 * 在文本中按"独立号码"替换旧号码（前后不能是数字），
 * 避免 4899 误替换 489981 这类前缀命中。
 */
export function replacePhoneNumber(text: string, oldNumber: string, newNumber: string): string {
  if (!text || !oldNumber || !newNumber || oldNumber === newNumber) return text
  const escaped = oldNumber.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const pattern = new RegExp(`(^|[^0-9])${escaped}(?=[^0-9]|$)`, 'g')
  return text.replace(pattern, `$1${newNumber}`)
}

/** 后端用例 → 表单模型 */
export function caseToForm(row: TestCase): CaseFormModel {
  const form = defaultCaseForm()
  form.id = row.id
  form.case_id = row.case_id || ''
  form.case_name = row.case_name || ''
  form.module = row.module || ''
  form.sub_function = row.sub_function || ''
  form.priority = row.priority || 'P2'
  form.case_type = row.case_type || ''
  form.req_product_id = row.req_product_id || ''
  form.req_test_id = row.req_test_id || ''
  form.device_model = row.device_model || ''
  form.board_type = row.board_type || ''
  form.caller_interface = row.caller_interface || ''
  form.callee_interface = row.callee_interface || ''
  form.trunk_direction = row.trunk_direction || ''
  form.protocol = row.protocol || ''
  form.access_mode = row.access_mode || ''
  form.dtmf_mode = row.dtmf_mode || ''
  form.caller_number = row.caller_number || ''
  form.callee_number = row.callee_number || ''
  form.caller_device_id = row.caller_device_id ?? null
  form.callee_device_id = row.callee_device_id ?? null
  form.precondition = row.precondition || ''
  form.test_steps = row.test_steps || ''
  form.expected_result = row.expected_result || ''
  form.verify_points = row.verify_points || ''
  form.verify_method = row.verify_method
    ? String(row.verify_method).split(',').map((s) => s.trim()).filter(Boolean)
    : []
  form.timeout_sec = row.timeout_sec || 60
  form.retry_count = row.retry_count ?? 1
  form.is_concurrent = row.is_concurrent || '否'
  form.need_capture = row.need_capture || '否'
  form.status = row.status || '草稿'
  form.designer = row.designer || ''
  form.create_date = row.create_date || ''
  form.update_date = row.update_date || ''
  form.remark = row.remark || ''
  return form
}

/** 当前前置条件是否被人工改过（与自动生成文本不一致） */
export function isPreconditionManuallyEdited(form: CaseFormModel): boolean {
  const generated = buildCasePrecondition(form.caller_number, form.callee_number)
  return Boolean(form.precondition && form.precondition !== generated)
}

/** 表单模型 → 创建/更新接口载荷（id 不提交；verify_method 回写为逗号串） */
export function caseFormToPayload(form: CaseFormModel): TestCaseCreate {
  const { id, ...rest } = form
  void id
  return {
    ...rest,
    verify_method: form.verify_method.join(','),
  } as TestCaseCreate
}

/** 保存前的前端校验；返回 null 表示通过 */
export function validateCaseForm(form: CaseFormModel): string | null {
  if (!form.case_id.trim() || !form.case_name.trim()) {
    return '请填写用例ID和名称'
  }
  if (!CASE_ID_PATTERN.test(form.case_id.trim())) {
    return '用例ID格式应为 TC-模块缩写-序号，如 TC-CALL-001'
  }
  return null
}
