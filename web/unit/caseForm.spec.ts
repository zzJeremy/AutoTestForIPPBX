import { describe, expect, it } from 'vitest'

import type { TestCase } from '@/types/case'
import {
  buildCasePrecondition,
  caseFormToPayload,
  caseToForm,
  defaultCaseForm,
  isPreconditionManuallyEdited,
  replacePhoneNumber,
  validateCaseForm,
} from '@/utils/caseForm'

function makeCase(overrides: Partial<TestCase> = {}): TestCase {
  return {
    id: 42,
    case_id: 'TC-CALL-001',
    case_name: 'IP 对 IP 基本呼叫',
    module: '基本呼叫',
    sub_function: 'IPIP',
    priority: 'P1',
    case_type: '功能测试',
    req_product_id: 'CL202012-RD-085',
    req_test_id: 'F501',
    device_model: '全系列',
    board_type: 'CSU',
    caller_interface: 'IP用户(SIP)',
    callee_interface: 'IP用户(SIP)',
    trunk_direction: '本局',
    protocol: 'SIP',
    access_mode: 'SIP终端注册',
    dtmf_mode: 'RFC2833',
    caller_number: '489997',
    callee_number: '489998',
    caller_device_id: 1,
    callee_device_id: null,
    precondition: '1.主叫号码 489997 已配置启用并注册正常',
    test_steps: '1.主叫 489997 拨打 489998；',
    expected_result: '1.双方通话正常；',
    verify_points: 'SIP信令正常',
    verify_method: 'SIP信令,CDR话单',
    timeout_sec: 90,
    retry_count: 2,
    is_concurrent: '否',
    need_capture: '是',
    status: '已激活',
    designer: '张三',
    create_date: '2026-11-01',
    update_date: '2026-11-20',
    remark: '备注',
    created_at: '2026-11-01T00:00:00',
    updated_at: '2026-11-20T00:00:00',
    ...overrides,
  }
}

describe('caseForm 映射', () => {
  it('defaultCaseForm 提供与后端对齐的默认值', () => {
    const form = defaultCaseForm()
    expect(form.module).toBe('基本呼叫')
    expect(form.priority).toBe('P2')
    expect(form.verify_method).toEqual([])
    expect(form.caller_device_id).toBeNull()
    expect(validateCaseForm(form)).toBe('请填写用例ID和名称')
  })

  it('caseToForm 保留字段并把 verify_method 拆成数组', () => {
    const form = caseToForm(makeCase())
    expect(form.id).toBe(42)
    expect(form.case_id).toBe('TC-CALL-001')
    expect(form.verify_method).toEqual(['SIP信令', 'CDR话单'])
    expect(form.caller_device_id).toBe(1)
    expect(form.callee_device_id).toBeNull()
    expect(form.timeout_sec).toBe(90)
    expect(form.status).toBe('已激活')
  })

  it('caseToForm 对空 verify_method 与缺失数值做兜底', () => {
    const form = caseToForm(makeCase({ verify_method: '', timeout_sec: 0, retry_count: 0 }))
    expect(form.verify_method).toEqual([])
    expect(form.timeout_sec).toBe(60)
    expect(form.retry_count).toBe(0)
  })

  it('caseFormToPayload 不提交 id，并把 verify_method 回写为逗号串', () => {
    const form = defaultCaseForm()
    form.id = 7
    form.case_id = 'TC-CALL-009'
    form.case_name = '测试'
    form.verify_method = ['SIP信令', 'RTP媒体']
    const payload = caseFormToPayload(form) as Record<string, unknown>
    expect(payload.id).toBeUndefined()
    expect(payload.verify_method).toBe('SIP信令,RTP媒体')
    expect(payload.case_id).toBe('TC-CALL-009')
    // 载荷里的数组字段不应残留（后端按字符串存储）
    expect(Array.isArray(payload.verify_method)).toBe(false)
  })

  it('validateCaseForm 校验必填与用例ID格式', () => {
    const form = defaultCaseForm()
    form.case_id = 'TC-CALL-001'
    form.case_name = '用例'
    expect(validateCaseForm(form)).toBeNull()
    form.case_id = 'CALL-1'
    expect(validateCaseForm(form)).toBe('用例ID格式应为 TC-模块缩写-序号，如 TC-CALL-001')
    form.case_id = 'tc-call-001'
    expect(validateCaseForm(form)).toBe('用例ID格式应为 TC-模块缩写-序号，如 TC-CALL-001')
    form.case_id = 'TC-CALL-001'
    form.case_name = '   '
    expect(validateCaseForm(form)).toBe('请填写用例ID和名称')
  })
})

describe('号码与前置条件辅助', () => {
  it('buildCasePrecondition 按主被叫生成条件，缺号时省略对应行', () => {
    expect(buildCasePrecondition('489997', '489998')).toBe(
      '1.主叫号码 489997 已配置启用并注册正常；2.被叫号码 489998 已配置启用且可达；3.设备运行正常，CDR/告警表可查',
    )
    expect(buildCasePrecondition('489997', '')).toBe(
      '1.主叫号码 489997 已配置启用并注册正常；2.设备运行正常，CDR/告警表可查',
    )
    expect(buildCasePrecondition('', '')).toBe('')
  })

  it('replacePhoneNumber 只替换独立号码，避免前缀误伤', () => {
    expect(replacePhoneNumber('主叫 489997 拨打 489998', '489997', '486016')).toBe('主叫 486016 拨打 489998')
    expect(replacePhoneNumber('号码 1489997 不变', '489997', '486016')).toBe('号码 1489997 不变')
    expect(replacePhoneNumber('4899970 不变', '489997', '486016')).toBe('4899970 不变')
    expect(replacePhoneNumber('', '489997', '486016')).toBe('')
    expect(replacePhoneNumber('489997', '489997', '489997')).toBe('489997')
  })

  it('isPreconditionManuallyEdited 区分自动生成与人工修改', () => {
    const form = defaultCaseForm()
    form.caller_number = '489997'
    form.callee_number = '489998'
    form.precondition = buildCasePrecondition(form.caller_number, form.callee_number)
    expect(isPreconditionManuallyEdited(form)).toBe(false)
    form.precondition = `${form.precondition}；额外条件`
    expect(isPreconditionManuallyEdited(form)).toBe(true)
    form.precondition = ''
    expect(isPreconditionManuallyEdited(form)).toBe(false)
  })
})
