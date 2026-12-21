<template>
  <n-modal
    v-model:show="visible"
    preset="card"
    :title="title"
    style="width: 960px"
    :mask-closable="!submitting"
  >
    <n-spin :show="loading">
      <n-scrollbar style="max-height: 70vh">
        <case-form-fields
          :form="form"
          :dropdowns="dropdowns"
          :device-options="deviceOptions"
          :devices-loading="devicesLoading"
          @mark-precondition-edited="markPreconditionEdited"
          @regenerate-precondition="regeneratePrecondition"
          @sync-numbers="syncNumbersToSteps"
        />
        <case-spec-slots-editor
          v-if="specInfo"
          :spec="specInfo.spec"
          :template="specInfo.template ?? null"
          :slots="draftSlots"
          :test-steps="form.test_steps"
          :activate-after-save="activateAfterSave"
          @update:activate-after-save="activateAfterSave = $event"
        />
      </n-scrollbar>
    </n-spin>
    <template #action>
      <n-space align="center" justify="space-between" style="width: 100%">
        <span class="form-hint">
          {{ isEdit ? '保存后方案内该用例的展示信息同步刷新；用例内容改动立即生效。' : '创建后可在用例管理中继续维护。' }}
        </span>
        <n-space>
          <n-button :disabled="submitting" @click="close">取消</n-button>
          <n-button type="primary" :loading="submitting" :disabled="loading" @click="handleSubmit">
            {{ isEdit ? '保存' : '创建' }}
          </n-button>
        </n-space>
      </n-space>
    </template>
  </n-modal>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NModal, NSpin, NScrollbar, NSpace, NButton, useMessage,
} from 'naive-ui'
import CaseFormFields from '@/components/CaseFormFields.vue'
import CaseSpecSlotsEditor from '@/components/CaseSpecSlotsEditor.vue'
import { caseApi, type CaseSpecData } from '@/api/case'
import { reconcileSpecSlots } from '@/utils/caseSpec'
import { useCaseFormOptions } from '@/composables/useCaseFormOptions'
import { useCaseFormModel } from '@/composables/useCaseForm'
import { useExecutionDevices } from '@/composables/useExecutionDevices'
import type { TestCase } from '@/types/case'
import { validateCaseForm } from '@/utils/caseForm'

const props = withDefaults(defineProps<{
  show: boolean
  /** 要编辑的用例 DB id；为空表示新建 */
  caseId?: number | null
  mode?: 'create' | 'edit'
}>(), {
  caseId: null,
  mode: 'edit',
})

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'saved', payload: { id: number; case_id: string; created: boolean }): void
}>()

const message = useMessage()
const { dropdowns, loadDropdowns } = useCaseFormOptions()

const visible = computed({
  get: () => props.show,
  set: (value: boolean) => emit('update:show', value),
})

const isEdit = computed(() => props.mode !== 'create' && Boolean(props.caseId))
const title = computed(() => (isEdit.value ? `编辑测试用例${form.case_id ? `（${form.case_id}）` : ''}` : '新建测试用例'))

const {
  form,
  markPreconditionEdited,
  syncNumbersToSteps,
  regeneratePrecondition,
  loadFromRow,
  reset: resetFormModel,
  finalizePayload,
} = useCaseFormModel()
const loading = ref(false)
/** case-spec-v2 场景信息：非场景用例为 null（不显示场景参数区） */
const specInfo = ref<CaseSpecData | null>(null)
const draftSlots = ref<Record<string, unknown>>({})
const originalSlotsJson = ref('')
const originalTestSteps = ref('')
const originalCallerNumber = ref('')
const originalCalleeNumber = ref('')
const activateAfterSave = ref(true)
const submitting = ref(false)

const {
  deviceOptions,
  loading: devicesLoading,
  loadWithMessage: loadDevices,
} = useExecutionDevices()

let loadSeq = 0

const applyCase = (row: TestCase) => {
  loadFromRow(row)
  originalTestSteps.value = form.test_steps
  originalCallerNumber.value = form.caller_number
  originalCalleeNumber.value = form.callee_number
}

const applySpecInfo = (data: CaseSpecData | null) => {
  specInfo.value = data
  const slots = data?.spec?.slots || {}
  draftSlots.value = JSON.parse(JSON.stringify(slots)) as Record<string, unknown>
  originalSlotsJson.value = JSON.stringify(slots)
}

const resetForm = () => {
  resetFormModel()
  originalTestSteps.value = ''
  originalCallerNumber.value = ''
  originalCalleeNumber.value = ''
  applySpecInfo(null)
}

const loadCase = async (caseId: number) => {
  const seq = ++loadSeq
  loading.value = true
  try {
    const [resp, specResp] = await Promise.all([
      caseApi.detail(caseId),
      caseApi.spec(caseId).catch(() => null),
    ])
    if (seq !== loadSeq) return
    if (resp.success && resp.data) {
      applyCase(resp.data)
      // 非 case-spec 用例 spec 接口 404，按普通用例处理
      applySpecInfo(specResp?.success ? specResp.data : null)
    } else {
      message.error(resp.message || '加载用例详情失败')
    }
  } catch (error) {
    if (seq === loadSeq) {
      message.error(`加载用例详情失败：${(error as Error)?.message || '未知错误'}`)
    }
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

const initialize = async () => {
  loadDropdowns()
  loadDevices()
  if (props.caseId) {
    await loadCase(props.caseId)
  } else {
    loadSeq++
    loading.value = false
    resetForm()
  }
}

watch(
  () => props.show,
  (value) => {
    if (value) initialize()
  },
  { immediate: true },
)

const close = () => {
  visible.value = false
}

/** 场景用例：槽位或测试步骤变化时重新编译落库，按勾选决定是否审批激活 */
const applySpecIfNeeded = async (): Promise<{ ok: boolean; message: string }> => {
  const info = specInfo.value
  const caseId = props.caseId
  if (!info || !caseId) {
    return { ok: true, message: `用例 ${form.case_id} 已更新` }
  }
  // 文本改了但没手动点同步？保存时按优先级自动对账（显式改过的槽位优先）
  const reconciled = reconcileSpecSlots({
    slots: draftSlots.value,
    originalSlots: JSON.parse(originalSlotsJson.value || '{}') as Record<string, unknown>,
    testSteps: form.test_steps,
    originalTestSteps: originalTestSteps.value,
    callerNumber: form.caller_number,
    calleeNumber: form.callee_number,
    originalCallerNumber: originalCallerNumber.value,
    originalCalleeNumber: originalCalleeNumber.value,
  })
  draftSlots.value = reconciled.slots
  const slotsChanged = JSON.stringify(draftSlots.value) !== originalSlotsJson.value
  const textChanged = form.test_steps !== originalTestSteps.value
  if (!slotsChanged && !textChanged) {
    return { ok: true, message: `用例 ${form.case_id} 已更新（场景参数未变化）` }
  }
  const syncSuffix = reconciled.notes.length ? `（已自动同步：${reconciled.notes.join('、')}）` : ''
  let applied
  try {
    applied = await caseApi.applySpec(caseId, {
      slots: draftSlots.value,
      scenario_id: info.spec.scenario_id,
      scenario_version: info.spec.scenario_version,
      assertions: info.spec.assertions,
    })
  } catch (error) {
    return {
      ok: false,
      message: `场景参数应用失败：${(error as Error)?.message || '未知错误'}`,
    }
  }
  if (!applied.success) {
    const errors = ((applied.data as unknown as { errors?: string[] })?.errors || []).join('；')
    return { ok: false, message: `场景参数应用失败：${errors || applied.message || '编译失败'}` }
  }
  if (!activateAfterSave.value) {
    return {
      ok: true,
      message: `场景参数已重新编译${syncSuffix}，用例进入评审中；审批激活后才会实际执行`,
    }
  }
  try {
    const approved = await caseApi.approvePlan(caseId, '方案页修改场景参数后审批激活')
    if (!approved.success) {
      return {
        ok: false,
        message: `场景参数已保存，但审批失败：${approved.message || '请到用例详情页人工审批'}`,
      }
    }
  } catch (error) {
    return {
      ok: false,
      message: `场景参数已保存，但审批失败：${(error as Error)?.message || '请到用例详情页人工审批'}`,
    }
  }
  return { ok: true, message: `场景参数已重新编译并审批激活${syncSuffix}，校验执行将按新参数运行` }
}

const handleSubmit = async () => {
  const error = validateCaseForm(form)
  if (error) {
    message.warning(error)
    return
  }
  submitting.value = true
  try {
    const payload = finalizePayload()
    if (isEdit.value && props.caseId) {
      const resp = await caseApi.update(props.caseId, payload)
      if (!resp.success) {
        message.error(resp.message || '更新失败')
        return
      }
      const specChanged = await applySpecIfNeeded()
      if (!specChanged.ok) {
        // 普通字段已保存，仅场景参数应用失败：保留弹窗便于修正
        message.error(specChanged.message)
        emit('saved', { id: props.caseId, case_id: form.case_id, created: false })
        return
      }
      message.success(specChanged.message)
      emit('saved', { id: props.caseId, case_id: form.case_id, created: false })
      close()
      return
    }
    const resp = await caseApi.create(payload)
    if (!resp.success) {
      message.error(resp.message || '创建失败')
      return
    }
    message.success(`用例 ${resp.data?.case_id || form.case_id} 已创建`)
    emit('saved', {
      id: resp.data?.id ?? 0,
      case_id: resp.data?.case_id || form.case_id,
      created: true,
    })
    close()
  } catch (error) {
    message.error(`${isEdit.value ? '更新' : '创建'}失败：${(error as Error)?.message || '未知错误'}`)
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.form-hint { font-size: 12px; color: #888; }
</style>
