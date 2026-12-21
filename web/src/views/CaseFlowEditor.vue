<template>
  <div class="case-flow-editor">
    <n-spin :show="loading">
      <div class="editor-header">
        <n-space :size="8" align="center" wrap>
          <n-button quaternary size="small" @click="goBack">← 返回用例</n-button>
          <span class="case-title">流程图编辑</span>
          <n-tag v-if="caseIdLabel" size="small" :bordered="false">{{ caseIdLabel }}</n-tag>
          <n-tag v-if="readOnly" type="warning" size="small" :bordered="false">只读（case-spec-v2）</n-tag>
          <n-tag size="small" :bordered="false">评审：{{ specReviewStatus || '—' }}</n-tag>
          <n-tag size="small" :bordered="false">用例状态：{{ caseStatus || '—' }}</n-tag>
          <n-tag v-if="stats" size="small" :bordered="false">
            节点 {{ stats.nodes }} / 动作 {{ stats.actions }} / 断言 {{ stats.assertions }} / 未识别 {{ stats.unmapped }}
          </n-tag>
        </n-space>

        <n-space :size="6" wrap class="toolbar">
          <n-button size="small" :disabled="!flow || validating" @click="handleValidate(false)">校验</n-button>
          <n-button size="small" :disabled="busy || !flow" @click="handlePreview">预览干跑</n-button>
          <n-button size="small" type="primary" :disabled="busy || !flow || readOnly" @click="handleSave">保存</n-button>
          <n-button size="small" :disabled="!flow" @click="handleAutoLayout">自动布局</n-button>
          <n-button size="small" :disabled="!canUndo || busy" @click="handleUndo">撤销</n-button>
          <n-button size="small" :disabled="!canRedo || busy" @click="handleRedo">重做</n-button>
          <n-button size="small" :disabled="busy || !flow || readOnly" @click="handleApplyRules">应用规则</n-button>
          <n-button size="small" :disabled="busy || !flow || readOnly" @click="handleDeriveAssertions">补断言</n-button>
          <n-button size="small" :disabled="busy || !flow || readOnly" @click="handleReview('submit')">提交评审</n-button>
          <n-tooltip :disabled="!approveDisabledReason">
            <template #trigger>
              <span class="approve-wrap">
                <n-button
                  size="small"
                  type="success"
                  :disabled="approveDisabled"
                  :loading="approving"
                  @click="handleReview('approve')"
                >
                  审批通过
                </n-button>
              </span>
            </template>
            {{ approveDisabledReason }}
          </n-tooltip>
          <n-button size="small" :disabled="busy || !flow || readOnly" @click="handleReview('reject')">驳回</n-button>
          <n-button size="small" :disabled="busy || !flow || readOnly" @click="handleRevert">回滚</n-button>
          <n-button size="small" :disabled="busy || !flow" @click="handleResults">最近执行</n-button>
        </n-space>
      </div>

      <n-alert
        v-if="!readOnly && flow && issues.blocking > 0"
        type="warning"
        :bordered="false"
        class="banner"
        title="存在阻断项，审批通过暂不可用"
      >
        <div class="readonly-banner">
          <span>
            共 {{ issues.blocking }} 个阻断项：{{ issues.block[0]?.message }}
            <template v-if="issues.blocking > 1">（另有 {{ issues.blocking - 1 }} 项，见下方问题面板）</template>
          </span>
          <n-space :size="6">
            <n-button
              v-if="hasAssertionSuggestion"
              size="small"
              type="warning"
              :disabled="busy"
              @click="handleApplyAssertionSuggestion"
            >
              按规则补断言
            </n-button>
            <n-button
              size="small"
              :disabled="busy || !flow"
              @click="handleDeriveAssertions"
            >
              按验证方式补断言
            </n-button>
          </n-space>
        </div>
      </n-alert>
      <n-alert
        v-if="readOnly"
        type="warning"
        :bordered="false"
        class="banner"
        title="只读派生图"
      >
        <div class="readonly-banner">
          <span>
            该用例来自场景模板（case-spec-v2）：图只读，改槽位请用用例详情页的场景参数面板；
            需要自由改结构请派生为 flow-v1（继承现有断言，派生后进入评审中）。
          </span>
          <n-button
            size="small"
            type="warning"
            :loading="deriving"
            :disabled="busy || !flow"
            @click="handleDerive"
          >
            派生为 flow-v1
          </n-button>
        </div>
      </n-alert>
      <n-alert
        v-else-if="flowCreated"
        type="info"
        :bordered="false"
        class="banner"
        title="尚未保存为流程图，保存后进入评审"
      >
        当前内容是导入预览（未落库）。确认无误后点「保存」生成 flow-v1 草稿；未保存的改动不会影响用例。
      </n-alert>
      <n-alert
        v-else-if="derivedFrom"
        type="info"
        :bordered="false"
        class="banner"
        title="已从场景模板派生"
      >
        来源：{{ derivedFrom.scenario_id }} v{{ derivedFrom.scenario_version }}；当前流程图是唯一事实源，
        修改后需重新评审通过才能激活。
      </n-alert>

      <div class="editor-main">
        <aside v-if="!readOnly && (tab === 'graph' || tab === 'list')" class="palette-col">
          <FlowPalette @add="handlePaletteAdd" />
        </aside>

        <section class="center-col">
          <n-tabs v-model:value="tab" type="line" animated>
            <n-tab-pane name="graph">
              <template #tab>
                <n-badge :value="issues.blocking" :max="99">
                  <span>图</span>
                </n-badge>
              </template>
              <div class="canvas-wrap">
                <FlowCanvas
                  v-if="flow"
                  :flow="flow"
                  :selected-id="selectedId"
                  :statuses="stepStatuses"
                  :readonly="readOnly"
                  @select="selectNode"
                  @connect="handleConnect"
                  @node-move="handleNodeMove"
                  @drop-node="handleDropNode"
                />
              </div>
              <div v-if="unmappedResults.length" class="unmapped-results">
                <span class="unmapped-title">未映射步骤（执行结果找不到对应节点）：</span>
                <n-tag
                  v-for="(item, index) in unmappedResults"
                  :key="`unmapped-${index}`"
                  size="small"
                  :type="item.status === 'failed' ? 'error' : 'default'"
                >
                  {{ item.step_name || '未命名步骤' }}
                </n-tag>
              </div>
            </n-tab-pane>

            <n-tab-pane name="list" tab="列表">
              <FlowListView
                :rows="rows"
                :selected-id="selectedId"
                :active-insert-index="activeInsertIndex"
                :disabled="busy || readOnly"
                @select="selectNode"
                @patch-description="handlePatchDescription"
                @patch-params="handlePatchParams"
                @move="handleMoveRow"
                @remove="confirmRemoveNode"
                @add="handleAddRow"
                @activate-insert="handleActivateInsert"
                @insert-at="handleInsertAt"
              />
            </n-tab-pane>

            <n-tab-pane name="text" tab="NL">
              <FlowTextView
                :text="nlText"
                :busy="busy || readOnly"
                :items="syncItems"
                :summary="syncSummary"
                :errors="syncErrors"
                :has-result="hasSyncResult"
                @update:text="nlText = $event"
                @sync="handleSyncText"
                @apply="handleApplySync"
                @undo-item="handleUndoSyncItem"
                @rollback="handleRollbackSync"
              />
            </n-tab-pane>
          </n-tabs>
        </section>

        <aside class="inspector-col">
          <FlowInspector
            :node="selectedNode"
            :node-issues="selectedIssues"
            :step-result="selectedStepResult"
            :readonly="readOnly"
            @patch="handlePatchNode"
            @patch-param="handlePatchParam"
            @remove-param="handleRemoveParam"
            @change-action="handleChangeAction"
            @patch-assertion="handlePatchAssertion"
          />
        </aside>
      </div>

      <FlowIssuesPanel
        :issues="issues"
        :rules="rules"
        :selected-id="selectedId"
        :readonly="readOnly || busy"
        class="issues"
        @select="selectNode"
        @apply-rule="handleApplyRuleSuggestion"
      />
    </n-spin>

    <n-modal
      v-model:show="previewVisible"
      preset="card"
      title="预览干跑（不触碰设备）"
      style="width: 680px"
    >
      <n-space vertical :size="8">
        <n-alert v-if="!previewData" type="info" :bordered="false">暂无预览结果</n-alert>
        <template v-else>
          <n-alert v-if="previewData.errors.length" type="error" :bordered="false" title="干跑失败">
            <ul class="error-list">
              <li v-for="(error, index) in previewData.errors" :key="index">{{ error }}</li>
            </ul>
          </n-alert>
          <div class="preview-steps">
            <div v-for="(step, index) in previewSteps" :key="index" class="preview-step">
              <span class="step-index">{{ index + 1 }}</span>
              <strong>{{ step.action }}</strong>
              <span>{{ step.description }}</span>
              <code class="step-params">{{ step.params }}</code>
            </div>
          </div>
          <n-alert v-if="previewWarnings.length" type="warning" :bordered="false" title="警告">
            <ul class="error-list">
              <li v-for="(warning, index) in previewWarnings" :key="index">{{ warning }}</li>
            </ul>
          </n-alert>
        </template>
      </n-space>
    </n-modal>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NAlert,
  NBadge,
  NButton,
  NModal,
  NSpace,
  NSpin,
  NTabPane,
  NTabs,
  NTag,
  NTooltip,
  useDialog,
  useMessage,
} from 'naive-ui'

import FlowCanvas from '@/components/flow/FlowCanvas.vue'
import FlowInspector from '@/components/flow/FlowInspector.vue'
import FlowIssuesPanel from '@/components/flow/FlowIssuesPanel.vue'
import FlowListView from '@/components/flow/FlowListView.vue'
import FlowPalette from '@/components/flow/FlowPalette.vue'
import FlowTextView from '@/components/flow/FlowTextView.vue'
import { extractApiError, flowApi, isDigestConflict } from '@/api/flow'
import type {
  FlowAssertion,
  FlowEdge,
  FlowGetData,
  FlowIR,
  FlowIssues,
  FlowNode,
  FlowNodeType,
  FlowParams,
  FlowPreviewData,
  FlowResultStep,
  FlowRuleSuggestion,
  FlowStats,
  FlowSyncData,
  FlowSyncItem,
  FlowSyncSummary,
} from '@/types/flow'
import type { FlowListRow, PaletteItem } from '@/utils/flow'
import {
  applyConnection,
  chainPosition,
  countNodes,
  renderFlowText,
  createNode,
  defaultDescription,
  defaultLayout,
  defaultParams,
  emptyIssues,
  insertNode,
  insertNodeAtRowIndex,
  issuesForNode,
  listRows,
  isLegacyVerticalLayout,
  nearestPredecessorId,
  normalizeParamValue,
  removeNode,
  reorderChainNode,
  undoSyncItem,
} from '@/utils/flow'

type TabName = 'graph' | 'list' | 'text'

interface FlowPayloadLike {
  flow: FlowIR
  text?: string
  issues?: FlowIssues
  stats?: FlowStats
  read_only?: boolean
  spec_review_status?: string
  status?: string
}

const route = useRoute()
const router = useRouter()
const message = useMessage()
const dialog = useDialog()

const caseId = computed(() => String(route.params.id ?? ''))
const caseIdLabel = ref('')
const loading = ref(false)
const busy = ref(false)
const validating = ref(false)
const approving = ref(false)
const deriving = ref(false)

const flow = shallowRef<FlowIR | null>(null)
const text = ref('')
const nlText = ref('')
const issues = ref<FlowIssues>(emptyIssues())
const rules = ref<FlowRuleSuggestion[]>([])
const stats = ref<FlowStats | null>(null)
const readOnly = ref(false)
const flowCreated = ref(false)
const specReviewStatus = ref('')
const caseStatus = ref('')
const tab = ref<TabName>('graph')
const selectedId = ref<string | null>(null)
/** 列表行间插入点的激活位置：null = 未选择（调色板点击追加到末尾） */
const activeInsertIndex = ref<number | null>(null)

/** 服务端当前 IR 摘要（base_digest 乐观锁；与本地预览解耦） */
const serverDigest = ref<string | undefined>(undefined)

const undoStack = ref<string[]>([])
const redoStack = ref<string[]>([])
const canUndo = computed(() => undoStack.value.length > 0)
const canRedo = computed(() => redoStack.value.length > 0)
let lastHistoryAt = 0

const syncItems = ref<FlowSyncItem[]>([])
const syncSummary = ref<FlowSyncSummary>({ added: 0, modified: 0, removed: 0 })
const syncErrors = ref<string[]>([])
const hasSyncResult = ref(false)
const syncBaseline = shallowRef<FlowIR | null>(null)
const syncBaselineText = ref('')

const stepStatuses = ref<Record<string, string>>({})
const stepResults = ref<FlowResultStep[]>([])

const previewVisible = ref(false)
const previewData = ref<FlowPreviewData | null>(null)

let validateTimer: ReturnType<typeof setTimeout> | null = null
let validateSeq = 0

const rows = computed<FlowListRow[]>(() => listRows(flow.value as FlowIR))
const derivedFrom = computed(() => flow.value?.derived_from ?? null)
const selectedNode = computed<FlowNode | null>(() => {
  const id = selectedId.value
  const current: FlowIR | null = flow.value
  if (!id || !current) return null
  const found = current.nodes.find((item) => item.id === id)
  return found ?? null
})
const selectedIssues = computed(() => issuesForNode(issues.value, selectedId.value))
const selectedStepResult = computed<FlowResultStep | null>(() => {
  const id = selectedId.value
  if (!id) return null
  const list = stepResults.value.filter((item) => item.node_id === id)
  return list.find((item) => item.status === 'failed') ?? list[list.length - 1] ?? null
})
const unmappedResults = computed(() => stepResults.value.filter((item) => !item.node_id))

const blockingMessages = computed(() =>
  issues.value.block.slice(0, 3).map((item) => item.message),
)

const approveDisabledReason = computed(() => {
  if (!flow.value) return '流程图尚未加载'
  if (readOnly.value) return '只读派生图不能审批，请先派生为 flow-v1'
  if (busy.value || approving.value) return '正在处理中'
  if (issues.value.blocking > 0) {
    return `存在 ${issues.value.blocking} 个阻断项，审批前需清零：${blockingMessages.value.join('；')}`
  }
  if (!['ai_draft', 'confirmed'].includes(specReviewStatus.value)) {
    return `当前评审状态为 ${specReviewStatus.value || '未提交'}，请先提交评审`
  }
  return ''
})

const approveDisabled = computed(() => Boolean(approveDisabledReason.value))

const hasAssertionSuggestion = computed(() =>
  rules.value.some((rule) => rule.rule === 'R-ASSERT-01' && rule.suggestion),
)

const previewSteps = computed(() =>
  (previewData.value?.steps ?? []).map((step) => ({
    action: String(step.action ?? step.name ?? ''),
    description: String(step.description ?? ''),
    params: Object.entries((step.params ?? {}) as Record<string, unknown>)
      .filter(([, value]) => value !== null && value !== undefined && value !== '')
      .map(([key, value]) => `${key}=${String(value)}`)
      .join(', '),
  })),
)
const previewWarnings = computed(() =>
  (previewData.value?.warnings ?? []).map((warning) =>
    typeof warning === 'string' ? warning : JSON.stringify(warning),
  ),
)

// ---------------------------------------------------------------------------
// 数据装载 / 序列化
// ---------------------------------------------------------------------------

function normalizeFlow(raw: FlowIR | null | undefined): FlowIR {
  const nodes = Array.isArray(raw?.nodes)
    ? (raw.nodes.filter((node) => node && typeof node.id === 'string') as FlowNode[])
    : []
  const edges = Array.isArray(raw?.edges)
    ? (raw.edges.filter((edge) => edge && edge.source && edge.target) as FlowEdge[])
    : []
  return {
    ...(raw ?? {}),
    format: 'flow-v1',
    version: Number(raw?.version ?? 2) || 2,
    nodes,
    edges,
  }
}

function digestOf(value: FlowIR | null | undefined): string | undefined {
  const compiled = value?.compiled as { ir_digest?: unknown } | undefined
  const digest = compiled?.ir_digest
  return typeof digest === 'string' && digest ? digest : undefined
}

function serializeFlow(value: FlowIR): string {
  const clone: Record<string, unknown> = { ...value }
  delete clone.compiled
  delete clone.history
  return JSON.stringify(clone)
}

function pushHistory(force = true) {
  if (!flow.value) return
  const now = Date.now()
  if (!force && now - lastHistoryAt < 700) return
  lastHistoryAt = now
  undoStack.value = [...undoStack.value.slice(-49), serializeFlow(flow.value)]
  redoStack.value = []
}

function ensurePositions(value: FlowIR): FlowIR {
  const missing = value.nodes.some(
    (node) => typeof node.position?.x !== 'number' || typeof node.position?.y !== 'number',
  )
  // 旧版纵向布局自动改为横向（position 只是视图状态，不参与 IR 摘要）
  if (isLegacyVerticalLayout(value)) return defaultLayout(value)
  return missing ? defaultLayout(value) : value
}

function resetSyncState() {
  syncItems.value = []
  syncSummary.value = { added: 0, modified: 0, removed: 0 }
  syncErrors.value = []
  hasSyncResult.value = false
  syncBaseline.value = null
  syncBaselineText.value = ''
}

function applyPayload(payload: FlowPayloadLike, options: { keepHistory?: boolean } = {}) {
  const next = ensurePositions(normalizeFlow(payload.flow))
  flow.value = next
  if (payload.text !== undefined) {
    text.value = payload.text
    nlText.value = payload.text
  }
  if (payload.issues) issues.value = payload.issues
  stats.value = payload.stats ?? countNodes(next)
  readOnly.value =
    payload.read_only !== undefined ? Boolean(payload.read_only) : Boolean(next.read_only)
  if (payload.spec_review_status !== undefined) specReviewStatus.value = payload.spec_review_status ?? ''
  if (payload.status !== undefined) caseStatus.value = payload.status ?? ''
  serverDigest.value = digestOf(next) ?? serverDigest.value
  if (!options.keepHistory) {
    undoStack.value = []
    redoStack.value = []
  }
  resetSyncState()
  activeInsertIndex.value = null
  if (selectedId.value && !next.nodes.some((node) => node.id === selectedId.value)) {
    selectedId.value = null
  }
}

async function loadFlow() {
  loading.value = true
  try {
    const resp = await flowApi.get(caseId.value)
    if (!resp.success) {
      message.error(resp.message || '加载流程图失败')
      return
    }
    const data: FlowGetData = resp.data
    loadPayload(data)
    flowCreated.value = Boolean(data.flow_created)
  } catch (error) {
    message.error(extractApiError(error, '加载流程图失败'))
  } finally {
    loading.value = false
  }
}

function loadPayload(data: FlowGetData) {
  serverDigest.value = digestOf(data.flow)
  applyPayload(data)
  caseIdLabel.value = data.case_id || ''
  if (data.read_only) readOnly.value = true
  if (!readOnly.value) scheduleValidate()
}

// ---------------------------------------------------------------------------
// 本地编辑（图/列表共用同一 IR）
// ---------------------------------------------------------------------------

function applyLocal(next: FlowIR, forceHistory = true) {
  pushHistory(forceHistory)
  flow.value = next
  // 图/列表编辑后 NL 视图即时同步（服务端保存时仍会重算覆盖，C3 不受影响）
  nlText.value = renderFlowText(next)
  stats.value = countNodes(next)
  scheduleValidate()
}

function patchNode(id: string, patch: Partial<FlowNode>, coalesce = false) {
  if (!flow.value || readOnly.value) return
  const nodes = flow.value.nodes.map((node) => (node.id === id ? { ...node, ...patch } : node))
  applyLocal({ ...flow.value, nodes }, !coalesce)
}

function selectNode(id: string | null) {
  selectedId.value = id
}

function handlePatchNode(id: string, patch: Partial<FlowNode>) {
  const coalesceKeys = ['description', 'text', 'expr', 'suggestion', 'body', 'max_iterations', 'scope']
  const keys = Object.keys(patch)
  patchNode(id, patch, keys.length === 1 && coalesceKeys.includes(keys[0]))
}

function handlePatchParam(id: string, key: string, rawValue: string) {
  if (!flow.value) return
  const node = flow.value.nodes.find((item) => item.id === id)
  if (!node) return
  const params: FlowParams = { ...(node.params ?? {}), [key]: normalizeParamValue(rawValue) }
  const patch: Partial<FlowNode> = { params }
  const previousDefault = defaultDescription(node.action ?? '', node.params ?? {})
  if (!node.description || node.description === previousDefault) {
    patch.description = defaultDescription(node.action ?? '', params)
  }
  patchNode(id, patch, true)
}

function handleRemoveParam(id: string, key: string) {
  if (!flow.value) return
  const node = flow.value.nodes.find((item) => item.id === id)
  if (!node) return
  const params: FlowParams = { ...(node.params ?? {}) }
  delete params[key]
  patchNode(id, { params })
}

function handleChangeAction(id: string, action: string) {
  const params = defaultParams(action)
  patchNode(id, { action, params, description: defaultDescription(action, params) })
}

function handlePatchAssertion(id: string, patch: Partial<FlowAssertion>) {
  if (!flow.value) return
  const node = flow.value.nodes.find((item) => item.id === id)
  if (!node) return
  const assertion: FlowAssertion = {
    type: 'cdr',
    required: true,
    ...(node.assertion ?? {}),
    ...patch,
  }
  patchNode(id, { assertion })
}

function handlePatchDescription(payload: { id: string; value: string }) {
  patchNode(payload.id, { description: payload.value }, true)
}

function handlePatchParams(payload: { id: string; params: FlowParams }) {
  patchNode(payload.id, { params: payload.params }, true)
}

function handleMoveRow(payload: { id: string; direction: -1 | 1 }) {
  if (!flow.value) return
  const currentRows = listRows(flow.value)
  const index = currentRows.findIndex((row) => row.id === payload.id)
  if (index < 0) return
  const target = index + payload.direction
  if (target < 0 || target >= currentRows.length) return
  applyLocal(reorderChainNode(flow.value, payload.id, target))
}

function insertAt(index: number, spec: { action?: string; nodeType?: FlowNodeType }) {
  if (!flow.value || readOnly.value) return
  const rows = listRows(flow.value)
  const clamped = Math.max(0, Math.min(rows.length, Math.trunc(index)))
  const node = createNode(flow.value, spec, chainPosition(clamped + 1))
  applyLocal(insertNodeAtRowIndex(flow.value, node, clamped))
  selectedId.value = node.id
  activeInsertIndex.value = null
}

function insertNewNode(spec: { action?: string; nodeType?: FlowNodeType }) {
  insertAt(listRows(flow.value).length, spec)
}

function handleAddRow(payload: { action?: string; nodeType?: FlowNodeType }) {
  insertNewNode(payload)
}

function handlePaletteAdd(item: PaletteItem) {
  const spec = { action: item.action, nodeType: item.nodeType }
  if (activeInsertIndex.value !== null) {
    insertAt(activeInsertIndex.value, spec)
    return
  }
  insertNewNode(spec)
}

function handleActivateInsert(index: number) {
  if (readOnly.value) return
  activeInsertIndex.value = activeInsertIndex.value === index ? null : index
}

function handleInsertAt(payload: { index: number; action?: string; nodeType?: FlowNodeType }) {
  insertAt(payload.index, payload)
}

watch(tab, () => {
  activeInsertIndex.value = null
})

function handleDropNode(payload: {
  position: { x: number; y: number }
  action?: string
  nodeType?: FlowNodeType
}) {
  if (!flow.value || readOnly.value) return
  const node = createNode(flow.value, { action: payload.action, nodeType: payload.nodeType }, payload.position)
  const after = nearestPredecessorId(flow.value, payload.position.x)
  applyLocal(insertNode(flow.value, node, after))
  selectedId.value = node.id
}

function handleConnect(payload: { source: string; target: string; sourceHandle: string | null }) {
  if (!flow.value || readOnly.value) return
  const result = applyConnection(flow.value, payload)
  if (result.error) {
    message.warning(result.error)
    return
  }
  applyLocal(result.flow)
}

function handleNodeMove(payload: { id: string; position: { x: number; y: number } }) {
  if (!flow.value) return
  // position 是视图状态，不进入撤销栈、不触发校验
  flow.value = {
    ...flow.value,
    nodes: flow.value.nodes.map((node) =>
      node.id === payload.id ? { ...node, position: payload.position } : node,
    ),
  }
}

function confirmRemoveNode(id: string) {
  if (!flow.value || readOnly.value) return
  const node = flow.value.nodes.find((item) => item.id === id)
  if (!node) return
  if (node.type === 'start' || node.type === 'end') {
    message.warning('开始/结束节点不能删除')
    return
  }
  const assertionTip =
    node.type === 'assertion'
      ? '注意：删除断言节点可能导致 C8 阻断、无法审批通过；可稍后点「补断言」按验证方式恢复。'
      : '连线会自动重连前驱→后继。'
  dialog.warning({
    title: '删除节点',
    content: `确认删除节点「${node.id}」？${assertionTip}`,
    positiveText: '删除',
    negativeText: '取消',
    onPositiveClick: () => {
      if (!flow.value) return
      applyLocal(removeNode(flow.value, id))
      if (selectedId.value === id) selectedId.value = null
    },
  })
}

function handleAutoLayout() {
  if (!flow.value) return
  pushHistory(true)
  flow.value = defaultLayout(flow.value)
}

function handleUndo() {
  const snapshot = undoStack.value[undoStack.value.length - 1]
  if (!snapshot || !flow.value) return
  undoStack.value = undoStack.value.slice(0, -1)
  redoStack.value = [...redoStack.value, serializeFlow(flow.value)]
  restoreSnapshot(snapshot)
}

function handleRedo() {
  const snapshot = redoStack.value[redoStack.value.length - 1]
  if (!snapshot || !flow.value) return
  redoStack.value = redoStack.value.slice(0, -1)
  undoStack.value = [...undoStack.value, serializeFlow(flow.value)]
  restoreSnapshot(snapshot)
}

function restoreSnapshot(snapshot: string) {
  try {
    const parsed = JSON.parse(snapshot) as FlowIR
    flow.value = normalizeFlow(parsed)
    stats.value = countNodes(flow.value)
    scheduleValidate()
  } catch (error) {
    message.error(`撤销失败：${(error as Error).message}`)
  }
}

function handleKeydown(event: KeyboardEvent) {
  if (event.key !== 'Delete' && event.key !== 'Backspace') return
  const target = event.target as HTMLElement | null
  if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return
  if (target?.isContentEditable) return
  if (!selectedId.value) return
  event.preventDefault()
  confirmRemoveNode(selectedId.value)
}

// ---------------------------------------------------------------------------
// 服务端操作
// ---------------------------------------------------------------------------

function scheduleValidate() {
  if (!flow.value || readOnly.value) return
  if (validateTimer) clearTimeout(validateTimer)
  validateTimer = setTimeout(() => {
    validateTimer = null
    void handleValidate(true)
  }, 800)
}

async function handleValidate(silent = false) {
  if (!flow.value) return
  const seq = (validateSeq += 1)
  validating.value = true
  try {
    const resp = await flowApi.validate(caseId.value, flow.value)
    if (seq !== validateSeq) return
    const data = resp.data
    if (data?.issues) {
      issues.value = data.issues
    } else if (!resp.success) {
      issues.value = {
        block: [{ rule: 'compile', level: 'block', message: resp.message || '流程编译失败' }],
        warn: [],
        suggest: [],
        total: 1,
        blocking: 1,
      }
    }
    if (data?.stats) stats.value = data.stats
    if (!silent) {
      message.success(resp.success ? '校验通过' : '校验发现问题，见下方问题面板')
    }
  } catch (error) {
    if (seq === validateSeq) message.error(extractApiError(error, '校验失败'))
  } finally {
    if (seq === validateSeq) validating.value = false
  }
}

async function handlePreview() {
  if (!flow.value) return
  busy.value = true
  try {
    const resp = await flowApi.preview(caseId.value, flow.value)
    previewData.value = resp.data ?? { steps: [], warnings: [], errors: [resp.message || '干跑失败'] }
    previewVisible.value = true
    if (!resp.success) message.warning(resp.message || '干跑失败')
  } catch (error) {
    message.error(extractApiError(error, '预览失败'))
  } finally {
    busy.value = false
  }
}

async function handleSave() {
  if (!flow.value || readOnly.value) return
  busy.value = true
  try {
    const resp = await flowApi.save(caseId.value, {
      flow: flow.value,
      ...(serverDigest.value ? { base_digest: serverDigest.value } : {}),
    })
    if (!resp.success) {
      message.error(resp.message || '保存失败')
      return
    }
    applyPayload(resp.data, { keepHistory: true })
    flowCreated.value = false
    message.success('流程图已保存（草稿，待评审激活）')
  } catch (error) {
    if (isDigestConflict(error)) {
      dialog.error({
        title: '保存冲突',
        content: `${extractApiError(error, '流程已被其他会话修改，请刷新后重试')}\n请刷新页面后重新编辑。`,
      })
    } else {
      message.error(extractApiError(error, '保存失败'))
    }
  } finally {
    busy.value = false
  }
}

function handleDerive() {
  if (!flow.value || !readOnly.value) return
  const assertionCount = stats.value?.assertions ?? 0
  dialog.warning({
    title: '从场景模板派生为 flow-v1',
    content:
      `派生后将脱离场景模板，生成可自由编辑的流程图草稿（继承 ${assertionCount} 条断言）。` +
      '用例会回到评审中，重新审批通过后才能激活。是否继续？',
    positiveText: '派生',
    negativeText: '取消',
    onPositiveClick: async () => {
      deriving.value = true
      try {
        const resp = await flowApi.derive(caseId.value)
        if (!resp.success) {
          message.error(resp.message || '派生失败')
          return
        }
        applyPayload(resp.data, { keepHistory: true })
        readOnly.value = false
        flowCreated.value = false
        message.success(resp.message || '已派生为 flow-v1 草稿')
      } catch (error) {
        message.error(extractApiError(error, '派生失败'))
      } finally {
        deriving.value = false
      }
    },
  })
}

async function applyRulesWithSuggestion(suggestion?: Record<string, unknown> | null) {
  if (!flow.value || readOnly.value) return
  busy.value = true
  try {
    const resp = await flowApi.applyRules(caseId.value, flow.value, suggestion ?? null)
    const data = resp.data
    if (!resp.success) {
      message.warning((data?.errors ?? [resp.message || '应用规则失败']).join('；'))
      return
    }
    const applied = data?.applied?.length ?? 0
    applyPayload(
      {
        flow: data.flow,
        text: data.text,
        issues: data.issues,
        read_only: data.read_only,
      },
      { keepHistory: true },
    )
    if (suggestion) {
      message.success('已应用规则建议（未落库，请保存后提交评审）')
    } else {
      message.success(applied ? `已应用 ${applied} 条自动规则（未落库）` : '规则已应用（未落库）')
    }
  } catch (error) {
    message.error(extractApiError(error, '应用规则失败'))
  } finally {
    busy.value = false
  }
}

async function handleApplyRules() {
  await applyRulesWithSuggestion(null)
}

async function handleApplyRuleSuggestion(rule: FlowRuleSuggestion) {
  if (!rule.suggestion || typeof rule.suggestion !== 'object') return
  await applyRulesWithSuggestion(rule.suggestion as Record<string, unknown>)
}

async function handleApplyAssertionSuggestion() {
  const rule = rules.value.find((item) => item.rule === 'R-ASSERT-01' && item.suggestion)
  if (!rule) return
  await handleApplyRuleSuggestion(rule)
}

async function handleDeriveAssertions() {
  if (!flow.value || readOnly.value) return
  busy.value = true
  try {
    const resp = await flowApi.deriveAssertions(caseId.value, true)
    if (!resp.success) {
      message.error(resp.message || '补断言失败')
      return
    }
    applyPayload(resp.data, { keepHistory: true })
    message.success(resp.message || '已根据验证方式补入断言（草稿）')
  } catch (error) {
    message.error(extractApiError(error, '补断言失败'))
  } finally {
    busy.value = false
  }
}

async function handleReview(action: 'submit' | 'approve' | 'reject') {
  if (!flow.value || readOnly.value) return
  approving.value = action === 'approve'
  busy.value = true
  try {
    const resp = await flowApi.review(caseId.value, {
      action,
      by: 'frontend',
      note: action === 'submit' ? '前端提交评审' : undefined,
    })
    if (!resp.success) {
      message.error(resp.message || '评审操作失败')
      return
    }
    applyPayload(
      {
        flow: resp.data.flow,
        spec_review_status: resp.data.spec_review_status,
        status: resp.data.status,
        read_only: resp.data.read_only,
      },
      { keepHistory: true },
    )
    if (action === 'submit' && issues.value.blocking > 0) {
      message.warning(`已提交评审，但仍有 ${issues.value.blocking} 个阻断项，审批通过前需先修复`)
    } else {
      message.success(resp.message || '评审状态已更新')
    }
    void handleValidate(true)
  } catch (error) {
    const detail = extractApiError(error, '评审操作失败')
    if (action === 'approve' && isDigestConflict(error)) {
      dialog.error({ title: '审批被阻断（存在阻断项）', content: detail })
      void handleValidate(true)
    } else {
      message.error(detail)
    }
  } finally {
    approving.value = false
    busy.value = false
  }
}

async function handleRevert() {
  if (!flow.value || readOnly.value) return
  busy.value = true
  try {
    const resp = await flowApi.revert(caseId.value)
    if (!resp.success) {
      message.warning(resp.message || '没有可回滚的保存点')
      return
    }
    applyPayload(resp.data)
    message.success('已回滚到保存点')
  } catch (error) {
    message.error(extractApiError(error, '回滚失败'))
  } finally {
    busy.value = false
  }
}

async function handleResults() {
  if (!flow.value) return
  busy.value = true
  try {
    const resp = await flowApi.results(caseId.value)
    const steps = resp.data?.steps ?? []
    stepResults.value = steps
    const statuses: Record<string, string> = {}
    // 回放时未执行/未映射的节点统一标灰，便于区分
    for (const node of flow.value.nodes) statuses[node.id] = 'not_run'
    for (const step of steps) {
      if (!step.node_id) continue
      const previous = statuses[step.node_id]
      if (previous === 'failed') continue
      statuses[step.node_id] = step.status
    }
    stepStatuses.value = statuses
    if (!steps.length) {
      message.info('该用例暂无执行记录')
    } else {
      const mapped = steps.filter((step) => step.node_id).length
      message.success(`已回放最近执行：${mapped}/${steps.length} 步映射到节点`)
    }
  } catch (error) {
    message.error(extractApiError(error, '读取执行结果失败'))
  } finally {
    busy.value = false
  }
}

// ---------------------------------------------------------------------------
// NL 同步
// ---------------------------------------------------------------------------

function adoptSyncedFlow(data: FlowSyncData): FlowIR {
  const next = ensurePositions(normalizeFlow(data.flow))
  flow.value = next
  text.value = data.text ?? text.value
  nlText.value = data.text ?? nlText.value
  stats.value = countNodes(next)
  return next
}

async function handleSyncText() {
  if (!flow.value || readOnly.value) return
  busy.value = true
  try {
    const resp = await flowApi.syncText(caseId.value, {
      text: nlText.value,
      ...(serverDigest.value ? { base_digest: serverDigest.value } : {}),
    })
    const data = resp.data
    if (!data) {
      message.error(resp.message || '同步失败')
      return
    }
    if (data.errors?.length) {
      syncErrors.value = data.errors
      syncItems.value = []
      syncSummary.value = { added: 0, modified: 0, removed: 0 }
      hasSyncResult.value = false
      message.error('同步被拒绝，请按提示修正文本')
      return
    }
    syncBaseline.value = flow.value
    syncBaselineText.value = text.value
    adoptSyncedFlow(data)
    syncItems.value = data.items ?? []
    syncSummary.value = data.summary ?? { added: 0, modified: 0, removed: 0 }
    syncErrors.value = []
    hasSyncResult.value = true
    scheduleValidate()
    message.success(
      `同步完成：新增 ${syncSummary.value.added} / 修改 ${syncSummary.value.modified} / 删除 ${syncSummary.value.removed}`,
    )
  } catch (error) {
    if (isDigestConflict(error)) {
      message.error('文本同步冲突：流程已被其他会话修改，请刷新后重试')
    } else {
      syncErrors.value = [extractApiError(error, '同步失败')]
    }
  } finally {
    busy.value = false
  }
}

async function handleApplySync() {
  if (!flow.value || readOnly.value) return
  busy.value = true
  try {
    const resp = await flowApi.applySync(caseId.value, {
      text: nlText.value,
      ...(serverDigest.value ? { base_digest: serverDigest.value } : {}),
    })
    const data = resp.data
    if (!data) {
      message.error(resp.message || '同步落库失败')
      return
    }
    if (data.errors?.length || !resp.success) {
      syncErrors.value = data.errors?.length ? data.errors : [resp.message || '同步被拒绝']
      message.error('同步被拒绝，文本已保留')
      return
    }
    const next = adoptSyncedFlow(data)
    serverDigest.value = digestOf(next) ?? serverDigest.value
    if (data.issues) issues.value = data.issues
    resetSyncState()
    flowCreated.value = false
    scheduleValidate()
    message.success('文本变更已同步到流程图并落库')
  } catch (error) {
    if (isDigestConflict(error)) {
      message.error('同步冲突：流程已被其他会话修改，请刷新后重试')
    } else {
      syncErrors.value = [extractApiError(error, '同步落库失败')]
    }
  } finally {
    busy.value = false
  }
}

function handleUndoSyncItem(item: FlowSyncItem) {
  if (!flow.value || !syncBaseline.value || readOnly.value) return
  pushHistory(true)
  const next = undoSyncItem(flow.value, item, syncBaseline.value)
  flow.value = next
  stats.value = countNodes(next)
  syncItems.value = syncItems.value.filter(
    (entry) => !(entry.kind === item.kind && entry.node_id === item.node_id),
  )
  syncSummary.value = {
    added: syncItems.value.filter((entry) => entry.kind === 'added').length,
    modified: syncItems.value.filter((entry) => entry.kind === 'modified').length,
    removed: syncItems.value.filter((entry) => entry.kind === 'removed').length,
  }
  scheduleValidate()
}

function handleRollbackSync() {
  if (!flow.value || !syncBaseline.value) {
    message.info('没有可回滚的同步')
    return
  }
  if (readOnly.value) return
  pushHistory(true)
  flow.value = syncBaseline.value
  nlText.value = syncBaselineText.value
  stats.value = countNodes(flow.value)
  resetSyncState()
  scheduleValidate()
  message.success('已回滚到同步前的流程图与文本')
}

// ---------------------------------------------------------------------------
// 生命周期
// ---------------------------------------------------------------------------

function goBack() {
  const id = caseId.value
  if (id) router.push(`/cases/${id}`)
  else router.push('/cases')
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  void loadFlow()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  if (validateTimer) clearTimeout(validateTimer)
})
</script>

<style scoped>
.case-flow-editor {
  padding: 4px 0 12px;
}
.editor-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.case-title {
  font-weight: 600;
  font-size: 15px;
}
.toolbar {
  justify-content: flex-end;
}
.approve-wrap {
  display: inline-flex;
}
.banner {
  margin-bottom: 8px;
}
.readonly-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.editor-main {
  display: flex;
  gap: 10px;
  align-items: stretch;
  min-height: 560px;
}
.palette-col {
  width: 190px;
  flex: none;
}
.center-col {
  flex: 1;
  min-width: 0;
}
.inspector-col {
  width: 320px;
  flex: none;
}
.canvas-wrap {
  height: 500px;
}
.unmapped-results {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  font-size: 12px;
  color: #666;
}
.unmapped-title {
  color: #999;
}
.issues {
  margin-top: 10px;
}
.error-list {
  margin: 0;
  padding-left: 18px;
  line-height: 1.7;
}
.preview-steps {
  max-height: 300px;
  overflow-y: auto;
  border: 1px solid #eee;
  border-radius: 4px;
  padding: 6px;
}
.preview-step {
  display: flex;
  gap: 8px;
  align-items: baseline;
  font-size: 12px;
  line-height: 1.8;
  border-bottom: 1px dashed #f0f0f0;
}
.preview-step:last-child {
  border-bottom: none;
}
.step-index {
  width: 20px;
  color: #999;
}
.step-params {
  color: #888;
  font-family: monospace;
  font-size: 11px;
}
@media (max-width: 1200px) {
  .inspector-col {
    width: 280px;
  }
  .palette-col {
    width: 160px;
  }
}
</style>
