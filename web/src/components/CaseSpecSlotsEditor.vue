<template>
  <div class="case-spec-editor">
    <n-divider title-placement="left">场景参数（case-spec-v2 · 决定实际执行）</n-divider>
    <n-alert type="warning" :show-icon="false">
      该用例由场景模板 <span class="mono">{{ spec.scenario_id }}</span> 驱动：实际执行使用下面的场景参数与编译步骤。
      <b>只改上方“测试步骤”文本时，保存会按文本自动同步可识别的参数（如通话时长）；显式改过下面参数则以这里为准。</b>
      保存后会重新编译并进入评审，勾选“保存后立即审批并激活”可立即生效。
    </n-alert>

    <n-alert v-if="durationMismatch" type="warning" :show-icon="false" style="margin-top: 8px">
      测试步骤写的是「通话 {{ textDuration }} 秒」，当前场景参数 talk_duration={{ talkDuration }}（实际执行 {{ talkDuration }} 秒）。
      <b>保存时会自动同步为 {{ textDuration }} 秒</b>；也可立即同步。
      <n-button size="tiny" type="primary" ghost style="margin-left: 8px" @click="syncDurationFromText">
        立即同步为 {{ textDuration }} 秒
      </n-button>
    </n-alert>

    <n-form label-placement="left" label-width="110" style="margin-top: 12px">
      <n-grid :cols="3" :x-gap="16">
        <n-form-item-gi v-for="meta in slotMetas" :key="meta.name" :label="slotLabel(meta)">
          <template v-if="isPlainObject(getSlot(meta.name))">
            <n-space vertical style="width: 100%">
              <n-input
                v-for="key in subKeys(meta.name)"
                :key="key"
                :value="getSub(meta.name, key)"
                :placeholder="key"
                @update:value="(value: string) => setSub(meta.name, key, value)"
              >
                <template #prefix><span class="sub-label">{{ key }}</span></template>
              </n-input>
            </n-space>
          </template>
          <n-input-number
            v-else-if="typeof getSlot(meta.name) === 'number'"
            :value="Number(getSlot(meta.name))"
            :min="0"
            style="width: 100%"
            @update:value="(value: number | null) => setSlot(meta.name, value ?? 0)"
          >
            <template v-if="meta.unit" #suffix>{{ meta.unit }}</template>
          </n-input-number>
          <n-switch
            v-else-if="typeof getSlot(meta.name) === 'boolean'"
            :value="Boolean(getSlot(meta.name))"
            @update:value="(value: boolean) => setSlot(meta.name, value)"
          />
          <n-select
            v-else-if="meta.values && meta.values.length"
            :value="String(getSlot(meta.name) ?? '')"
            :options="meta.values.map((value: string) => ({ label: value, value }))"
            @update:value="(value: string) => setSlot(meta.name, value)"
          />
          <n-input
            v-else
            :value="String(getSlot(meta.name) ?? '')"
            @update:value="(value: string) => setSlot(meta.name, value)"
          />
        </n-form-item-gi>
      </n-grid>
    </n-form>

    <n-checkbox :checked="activateAfterSave" style="margin-top: 8px" @update:checked="emit('update:activateAfterSave', $event)">
      保存后立即审批并激活（场景参数改动重新编译后生效）
    </n-checkbox>

    <n-collapse v-if="compiledDescriptions.length" style="margin-top: 8px">
      <n-collapse-item
        name="steps"
        :title="`当前编译步骤（${compiledDescriptions.length}）——保存后按新参数重新编译`"
      >
        <ol class="compiled-steps">
          <li v-for="(description, index) in compiledDescriptions" :key="index">{{ description }}</li>
        </ol>
      </n-collapse-item>
    </n-collapse>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { NDivider, NAlert, NForm, NFormItemGi, NGrid, NInput, NInputNumber, NSwitch, NSelect, NButton, NCollapse, NCollapseItem, NSpace, NCheckbox } from 'naive-ui'
import type { CaseSpec } from '@/types/case'
import type { ScenarioTemplate } from '@/api/case'

const props = defineProps<{
  spec: CaseSpec
  template?: ScenarioTemplate | null
  /** 草稿槽位（与父组件共享的响应式对象，修改即写回） */
  slots: Record<string, unknown>
  testSteps: string
  activateAfterSave: boolean
}>()

const emit = defineEmits<{
  (e: 'update:activateAfterSave', value: boolean): void
}>()

const SLOT_LABELS: Record<string, string> = {
  caller: '主叫',
  callee: '被叫',
  peer: '对端',
  talk_duration: '通话时长',
  ring_duration: '振铃时长',
  call_duration: '通话时长',
  digits: '号码串',
}

const slotMetas = computed(() => {
  const fromTemplate = props.template?.slots || []
  if (fromTemplate.length) return fromTemplate
  return Object.keys(props.slots).map((name) => ({
    name,
    kind: typeof props.slots[name] === 'number' ? 'int' : 'literal',
    required: false,
    unit: undefined,
    values: undefined,
  }))
})

const compiledDescriptions = computed(() =>
  (props.spec.compiled?.steps || [])
    .map((step) => String(step.description ?? step.name ?? ''))
    .filter(Boolean),
)

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  Boolean(value) && typeof value === 'object' && !Array.isArray(value)

const getSlot = (name: string): unknown => props.slots[name]

const setSlot = (name: string, value: unknown) => {
  props.slots[name] = value
}

const subKeys = (name: string): string[] => {
  const value = props.slots[name]
  return isPlainObject(value) ? Object.keys(value) : []
}

const getSub = (name: string, key: string): string => {
  const value = props.slots[name]
  if (!isPlainObject(value)) return ''
  return String(value[key] ?? '')
}

const setSub = (name: string, key: string, value: string) => {
  const current = props.slots[name]
  if (!isPlainObject(current)) return
  current[key] = value
}

const slotLabel = (meta: { name: string; unit?: string }) => {
  const label = SLOT_LABELS[meta.name] || meta.name
  return meta.unit ? `${label}（${meta.unit}）` : label
}

const textDuration = computed(() => {
  const match = props.testSteps.match(/通话[^0-9]{0,8}(\d{1,4})\s*秒/)
  return match ? Number(match[1]) : null
})

const talkDuration = computed(() => {
  const value = props.slots.talk_duration
  return typeof value === 'number' ? value : Number(value)
})

const durationMismatch = computed(() =>
  Number.isFinite(talkDuration.value)
  && textDuration.value !== null
  && talkDuration.value !== textDuration.value,
)

const syncDurationFromText = () => {
  if (textDuration.value !== null) props.slots.talk_duration = textDuration.value
}
</script>

<style scoped>
.mono { font-family: monospace; }
.sub-label { font-size: 12px; color: #888; }
.compiled-steps {
  margin: 0;
  padding-left: 20px;
  line-height: 1.8;
  font-size: 13px;
}
</style>
