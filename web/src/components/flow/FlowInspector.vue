<template>
  <div class="flow-inspector">
    <div class="inspector-title">属性</div>

    <n-alert v-if="readonly" type="warning" :bordered="false" class="readonly-tip">
      该用例来自场景模板（case-spec-v2）：节点只读，改槽位请用用例详情页的场景参数面板。
    </n-alert>

    <div v-if="!node" class="inspector-empty">在画布或列表中选择一个节点</div>

    <template v-else>
      <n-space :size="6" align="center" class="inspector-head">
        <n-tag size="small" type="info">{{ typeLabel }}</n-tag>
        <n-tag size="small" :bordered="false">{{ node.id }}</n-tag>
        <n-tag size="small" :type="originType">{{ originText }}</n-tag>
        <n-tag v-if="confidenceText" size="small" :bordered="false">{{ confidenceText }}</n-tag>
      </n-space>

      <div class="field">
        <div class="label">
          描述
          <span v-if="needsDescription" class="required">*</span>
        </div>
        <n-input
          :value="node.description ?? ''"
          type="textarea"
          :autosize="{ minRows: 2, maxRows: 4 }"
          :disabled="readonly"
          placeholder="可执行节点必须有描述（会渲染进测试步骤文本）"
          @update:value="(value: string) => patch({ description: value })"
        />
        <div v-if="needsDescription && !String(node.description ?? '').trim()" class="warn">
          缺少描述会在保存时被阻断
        </div>
      </div>

      <template v-if="node.type === 'action'">
        <div class="field">
          <div class="label">动作</div>
          <n-select
            :value="node.action ?? null"
            :options="actionOptions"
            size="small"
            filterable
            :disabled="readonly"
            @update:value="(value: string) => emit('change-action', node!.id, value)"
          />
          <div v-if="actionHint" class="hint">{{ actionHint }}</div>
        </div>

        <div class="field">
          <div class="label">
            参数
            <span v-if="requiredList.length" class="required">必填：{{ requiredList.join(', ') }}</span>
          </div>
          <div v-for="key in paramKeys" :key="key" class="param-row">
            <n-input :value="key" size="small" disabled class="param-key" />
            <n-input
              v-model:value="paramDraft[key]"
              size="small"
              :disabled="readonly"
              :placeholder="paramPlaceholder(key)"
              @blur="commitParam(key)"
              @keydown.enter="commitParam(key)"
            />
            <n-button
              v-if="!readonly"
              size="tiny"
              quaternary
              type="error"
              @click="emit('remove-param', node!.id, key)"
            >
              删
            </n-button>
          </div>
          <div v-if="!readonly" class="param-row">
            <n-input v-model:value="newKey" size="small" placeholder="参数名" class="param-key" />
            <n-input v-model:value="newValue" size="small" placeholder="参数值" @keydown.enter="addParam" />
            <n-button size="tiny" :disabled="!newKey.trim()" @click="addParam">加</n-button>
          </div>
        </div>
      </template>

      <template v-if="node.type === 'condition'">
        <div class="field">
          <div class="label">条件表达式</div>
          <n-input
            :value="node.expr ?? ''"
            size="small"
            :disabled="readonly"
            placeholder="caller == 633001"
            @update:value="(value: string) => patch({ expr: value })"
          />
          <div class="hint">静态分支：真/假两条出边；表达式支持 ${var} 引用。</div>
        </div>
        <div class="field">
          <div class="label">作用域</div>
          <n-select
            :value="node.scope ?? 'static'"
            :options="CONDITION_SCOPE_OPTIONS"
            size="small"
            :disabled="readonly"
            @update:value="(value: string) => patch({ scope: value })"
          />
        </div>
      </template>

      <template v-if="node.type === 'assertion'">
        <div class="field">
          <div class="label">断言类型</div>
          <n-select
            :value="node.assertion?.type ?? 'cdr'"
            :options="ASSERTION_TYPE_OPTIONS"
            size="small"
            :disabled="readonly"
            @update:value="(value: string) => patchAssertion({ type: value })"
          />
        </div>
        <div class="field">
          <div class="label">是否必需</div>
          <n-switch
            :value="node.assertion?.required !== false"
            :disabled="readonly"
            @update:value="(value: boolean) => patchAssertion({ required: value })"
          />
        </div>
        <div class="field">
          <div class="label">期望值 JSON</div>
          <n-input
            v-model:value="expectedDraft"
            type="textarea"
            :autosize="{ minRows: 3, maxRows: 8 }"
            :disabled="readonly"
            placeholder='{"min_duration": 25}'
          />
          <n-space :size="6" class="mt-4">
            <n-button v-if="!readonly" size="tiny" @click="applyExpected">应用</n-button>
            <span v-if="expectedError" class="warn">{{ expectedError }}</span>
          </n-space>
        </div>
      </template>

      <template v-if="node.type === 'loop'">
        <div class="field">
          <div class="label">最大迭代次数</div>
          <n-input-number
            :value="node.max_iterations ?? 3"
            :min="1"
            :max="100"
            size="small"
            :disabled="readonly"
            style="width: 100%"
            @update:value="(value: number | null) => patch({ max_iterations: value ?? 1 })"
          />
        </div>
        <div class="field">
          <div class="label">循环体节点（逗号分隔 id）</div>
          <n-input
            :value="(node.body ?? []).join(', ')"
            size="small"
            :disabled="readonly"
            @update:value="(value: string) => patch({ body: splitIds(value) })"
          />
        </div>
      </template>

      <template v-if="node.type === 'note' || node.type === 'unmapped'">
        <div class="field">
          <div class="label">{{ node.type === 'note' ? '便签内容' : '无法识别的原句' }}</div>
          <n-input
            :value="node.text ?? ''"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            :disabled="readonly"
            @update:value="(value: string) => patch({ text: value })"
          />
        </div>
        <div v-if="node.type === 'unmapped'" class="field">
          <div class="label">改写建议</div>
          <n-input
            :value="node.suggestion ?? ''"
            size="small"
            :disabled="readonly"
            @update:value="(value: string) => patch({ suggestion: value })"
          />
        </div>
      </template>

      <div v-if="nodeIssues.length" class="field">
        <div class="label">该节点问题</div>
        <ul class="issue-list">
          <li v-for="(issue, index) in nodeIssues" :key="`${issue.rule}-${index}`">
            <n-tag size="tiny" :type="issueTagType(issue.level)">{{ issue.rule }}</n-tag>
            <span>{{ issue.message }}</span>
          </li>
        </ul>
      </div>

      <div v-if="stepResult" class="field step-result">
        <div class="label">最近执行</div>
        <n-space :size="6" align="center">
          <n-tag size="small" :type="stepTagType(stepResult.status)">{{ stepStatusLabel(stepResult.status) }}</n-tag>
          <span class="hint">{{ stepResult.duration ?? '-' }}s</span>
        </n-space>
        <div v-if="stepResult.description" class="hint">{{ stepResult.description }}</div>
        <n-alert v-if="stepResult.error_message" type="error" :bordered="false" class="mt-4">
          {{ stepResult.error_message }}
        </n-alert>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NAlert,
  NButton,
  NInput,
  NInputNumber,
  NSelect,
  NSpace,
  NSwitch,
  NTag,
} from 'naive-ui'
import type { FlowAssertion, FlowIssue, FlowIssueLevel, FlowNode, FlowResultStep } from '@/types/flow'
import {
  ACTION_META,
  ASSERTION_TYPE_OPTIONS,
  CONDITION_SCOPE_OPTIONS,
  NODE_TYPE_LABEL,
  formatConfidence,
  originLabel,
  requiredParams,
  stepStatusLabel,
} from '@/utils/flow'

const props = defineProps<{
  node: FlowNode | null
  nodeIssues: FlowIssue[]
  stepResult?: FlowResultStep | null
  /** case-spec-v2 只读派生图：字段只读展示 */
  readonly?: boolean
}>()

const emit = defineEmits<{
  (event: 'patch', id: string, patch: Partial<FlowNode>): void
  (event: 'patch-param', id: string, key: string, value: string): void
  (event: 'remove-param', id: string, key: string): void
  (event: 'change-action', id: string, action: string): void
  (event: 'patch-assertion', id: string, patch: Partial<FlowAssertion>): void
}>()

const actionOptions = Object.values(ACTION_META).map((meta) => ({
  label: `${meta.label}（${meta.action}）`,
  value: meta.action,
}))

function patch(value: Partial<FlowNode>) {
  if (node.value) emit('patch', node.value.id, value)
}

function patchAssertion(value: Partial<FlowAssertion>) {
  if (node.value) emit('patch-assertion', node.value.id, value)
}

const paramDraft = ref<Record<string, string>>({})
const newKey = ref('')
const newValue = ref('')
const expectedDraft = ref('{}')
const expectedError = ref('')

const node = computed(() => props.node)
const typeLabel = computed(() => (node.value ? NODE_TYPE_LABEL[node.value.type] ?? node.value.type : ''))
const originText = computed(() => originLabel(node.value))
const originType = computed(() => {
  const origin = node.value?.source?.origin
  if (origin === 'nl') return 'info' as const
  if (origin === 'auto') return 'warning' as const
  if (origin === 'manual') return 'success' as const
  return 'default' as const
})
const confidenceText = computed(() => {
  const confidence = node.value?.source?.confidence
  return typeof confidence === 'number' ? `置信度 ${formatConfidence(confidence)}` : ''
})
const needsDescription = computed(() =>
  Boolean(node.value && ['action', 'condition', 'assertion', 'loop'].includes(node.value.type)),
)
const actionHint = computed(() => (node.value?.action ? ACTION_META[node.value.action]?.hint ?? '' : ''))
const requiredList = computed(() => requiredParams(node.value?.action))
const paramKeys = computed(() => Object.keys(node.value?.params ?? {}))
const nodeIssues = computed(() => props.nodeIssues)
const stepResult = computed(() => props.stepResult ?? null)

function paramPlaceholder(key: string): string {
  const spec = ACTION_META[node.value?.action ?? '']?.params.find((item) => item.key === key)
  return spec?.placeholder ?? (spec ? spec.label : '参数值')
}

function syncDrafts() {
  const params = node.value?.params ?? {}
  const draft: Record<string, string> = {}
  for (const [key, value] of Object.entries(params)) {
    draft[key] = value === null || value === undefined ? '' : String(value)
  }
  paramDraft.value = draft
  newKey.value = ''
  newValue.value = ''
  const expected = node.value?.assertion?.expected
  expectedDraft.value = expected === undefined ? '{}' : JSON.stringify(expected, null, 2)
  expectedError.value = ''
}

watch(
  () => [node.value?.id, JSON.stringify(node.value?.params ?? {}), JSON.stringify(node.value?.assertion ?? {})],
  syncDrafts,
  { immediate: true },
)

function commitParam(key: string) {
  if (!node.value) return
  emit('patch-param', node.value.id, key, paramDraft.value[key] ?? '')
}

function addParam() {
  if (!node.value || !newKey.value.trim()) return
  emit('patch-param', node.value.id, newKey.value.trim(), newValue.value)
  newKey.value = ''
  newValue.value = ''
}

function applyExpected() {
  if (!node.value) return
  try {
    const parsed: unknown = expectedDraft.value.trim() ? JSON.parse(expectedDraft.value) : {}
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      expectedError.value = '期望值必须是 JSON 对象'
      return
    }
    expectedError.value = ''
    emit('patch-assertion', node.value.id, { expected: parsed as FlowAssertion['expected'] })
  } catch (error) {
    expectedError.value = `JSON 解析失败：${(error as Error).message}`
  }
}

function splitIds(value: string): string[] {
  return value
    .split(/[,;\s]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function issueTagType(level: FlowIssueLevel) {
  if (level === 'block') return 'error' as const
  if (level === 'warn') return 'warning' as const
  return 'info' as const
}

function stepTagType(status: string) {
  if (status === 'passed') return 'success' as const
  if (status === 'failed') return 'error' as const
  if (status === 'skipped') return 'warning' as const
  return 'default' as const
}
</script>

<style scoped>
.flow-inspector {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 8px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
  overflow-y: auto;
  font-size: 12px;
}
.inspector-title {
  font-weight: 600;
  font-size: 13px;
  margin-bottom: 6px;
}
.inspector-empty {
  color: #999;
  padding: 12px 0;
}
.inspector-head {
  margin-bottom: 8px;
}
.readonly-tip {
  margin-bottom: 8px;
  font-size: 11px;
}
.field {
  margin-bottom: 10px;
}
.label {
  margin-bottom: 4px;
  color: #555;
  display: flex;
  gap: 6px;
  align-items: center;
}
.required { color: #d03050; font-size: 11px; }
.hint { color: #999; font-size: 11px; line-height: 1.5; margin-top: 2px; }
.warn { color: #d03050; font-size: 11px; margin-top: 2px; }
.param-row {
  display: flex;
  gap: 4px;
  align-items: center;
  margin-bottom: 4px;
}
.param-key { width: 110px; flex: none; }
.issue-list {
  margin: 0;
  padding-left: 0;
  list-style: none;
  line-height: 1.7;
}
.issue-list li {
  display: flex;
  gap: 4px;
  align-items: flex-start;
}
.mt-4 { margin-top: 4px; }
.step-result { border-top: 1px dashed #eee; padding-top: 8px; }
</style>
