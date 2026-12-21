/**
 * 用例编辑表单的共享状态（用例列表内联弹窗与方案页 CaseFormModal 共用）。
 *
 * 纯前端状态与号码/前置条件联动，提交载荷仍由各自页面控制，
 * 避免两处表单逻辑漂移。
 */

import { reactive, ref, watch } from 'vue'
import type { TestCase, TestCaseCreate } from '@/types/case'
import {
  type CaseFormModel,
  buildCasePrecondition,
  caseFormToPayload,
  caseToForm,
  defaultCaseForm,
  isPreconditionManuallyEdited,
  replacePhoneNumber,
} from '@/utils/caseForm'

export function useCaseFormModel() {
  const form = reactive<CaseFormModel>(defaultCaseForm())
  const preconditionManuallyEdited = ref(false)
  const lastCallerNumber = ref('')
  const lastCalleeNumber = ref('')

  watch(
    [() => form.caller_number, () => form.callee_number],
    ([callerNumber, calleeNumber]) => {
      if (!preconditionManuallyEdited.value) {
        form.precondition = buildCasePrecondition(callerNumber, calleeNumber)
      }
    },
  )

  function markPreconditionEdited() {
    preconditionManuallyEdited.value = true
  }

  function syncNumbersToSteps() {
    const callerNumber = form.caller_number.trim()
    const calleeNumber = form.callee_number.trim()
    if (lastCallerNumber.value && callerNumber && lastCallerNumber.value !== callerNumber) {
      form.test_steps = replacePhoneNumber(form.test_steps, lastCallerNumber.value, callerNumber)
    }
    if (lastCalleeNumber.value && calleeNumber && lastCalleeNumber.value !== calleeNumber) {
      form.test_steps = replacePhoneNumber(form.test_steps, lastCalleeNumber.value, calleeNumber)
    }
    if (callerNumber) lastCallerNumber.value = callerNumber
    if (calleeNumber) lastCalleeNumber.value = calleeNumber
  }

  function regeneratePrecondition() {
    syncNumbersToSteps()
    preconditionManuallyEdited.value = false
    form.precondition = buildCasePrecondition(form.caller_number, form.callee_number)
  }

  /** 用后端用例填充表单（编辑） */
  function loadFromRow(row: TestCase) {
    Object.assign(form, caseToForm(row))
    lastCallerNumber.value = form.caller_number.trim()
    lastCalleeNumber.value = form.callee_number.trim()
    preconditionManuallyEdited.value = isPreconditionManuallyEdited(form)
  }

  /** 重置为新建默认值 */
  function reset() {
    Object.assign(form, defaultCaseForm())
    preconditionManuallyEdited.value = false
    lastCallerNumber.value = ''
    lastCalleeNumber.value = ''
  }

  /** 保存前同步号码并补齐前置条件，返回提交载荷 */
  function finalizePayload(): TestCaseCreate {
    syncNumbersToSteps()
    if (!preconditionManuallyEdited.value || !form.precondition.trim()) {
      form.precondition = buildCasePrecondition(form.caller_number, form.callee_number)
    }
    return caseFormToPayload(form)
  }

  return {
    form,
    preconditionManuallyEdited,
    markPreconditionEdited,
    syncNumbersToSteps,
    regeneratePrecondition,
    loadFromRow,
    reset,
    finalizePayload,
  }
}
