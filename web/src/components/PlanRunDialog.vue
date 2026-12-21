<template>
  <n-modal v-model:show="visible" preset="card" title="执行测试方案" style="width: 560px">
    <n-form label-placement="left" label-width="100">
      <n-form-item label="方案">
        <span class="mono">{{ planId }}（{{ planName }}）</span>
      </n-form-item>
      <n-form-item label="执行设备">
        <n-select
          v-model:value="deviceId"
          :options="deviceOptions"
          :loading="devicesLoading"
          clearable
          filterable
          :placeholder="devicePlaceholder"
          style="width: 100%"
        />
      </n-form-item>
      <n-form-item label="备注">
        <n-input v-model:value="notes" type="textarea" :rows="2" placeholder="执行备注（可选）" />
      </n-form-item>
    </n-form>
    <div class="form-hint">
      {{ hint }}
    </div>
    <template #action>
      <n-space>
        <n-button @click="visible = false">取消</n-button>
        <n-button type="primary" :loading="running" @click="submit">执行</n-button>
      </n-space>
    </template>
  </n-modal>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NModal, NForm, NFormItem, NInput, NSelect, NButton, NSpace, useMessage } from 'naive-ui'
import { planApi } from '@/api/plan'
import { getPlanErrorMessage, type PlanRunData } from '@/types/plan'

const props = withDefaults(defineProps<{
  show: boolean
  planId: string
  planName: string
  boundDeviceId?: number | null
  deviceOptions: Array<{ label: string; value: number }>
  devicesLoading?: boolean
  devicePlaceholder?: string
  hint?: string
}>(), {
  boundDeviceId: null,
  devicesLoading: false,
  devicePlaceholder: '使用方案绑定的设备',
  hint: '不选择设备时使用方案绑定的设备；方案解析结果为空时后端将拒绝执行。',
})

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'submitted', data: PlanRunData): void
}>()

const message = useMessage()
const visible = computed({
  get: () => props.show,
  set: (value: boolean) => emit('update:show', value),
})

const deviceId = ref<number | null>(null)
const notes = ref('')
const running = ref(false)

watch(
  () => props.show,
  (value) => {
    if (!value) return
    deviceId.value = props.boundDeviceId ?? null
    notes.value = ''
  },
)

async function submit() {
  running.value = true
  try {
    const resp = await planApi.run({
      plan_id: props.planId,
      device_id: deviceId.value ?? undefined,
      notes: notes.value.trim() || undefined,
      triggered_by: 'web',
    })
    const batchId = resp.data?.batch_id
    if (resp.success && batchId) {
      message.success(`已提交执行，批次号：${batchId}`)
      visible.value = false
      emit('submitted', resp.data)
      return
    }
    message.error(resp.message || '提交执行失败：请检查方案与设备配置')
  } catch (error) {
    message.error(getPlanErrorMessage(error, '提交执行失败'))
  } finally {
    running.value = false
  }
}
</script>

<style scoped>
.form-hint {
  font-size: 12px;
  color: #888;
}
.mono {
  font-family: monospace;
}
</style>
