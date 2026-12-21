<template>
  <div class="test-case-detail">
    <n-page-header @back="router.push('/cases')">
      <template #title>
        <n-space align="center">
          <span>{{ testCase.case_id }}</span>
          <n-tag :type="priorityColor" size="small" bordered>{{ testCase.priority }}</n-tag>
          <n-tag :type="statusColor" size="small" bordered>{{ testCase.status }}</n-tag>
        </n-space>
      </template>
      <template #subtitle>{{ testCase.case_name }}</template>
      <template #extra>
        <n-space>
          <n-button @click="handleEdit">
            <template #icon><n-icon><Create /></n-icon></template>
            编辑
          </n-button>
          <n-button @click="handleOpenFlow">
            <template #icon><n-icon><GitNetwork /></n-icon></template>
            流程图编辑
          </n-button>
          <n-button type="primary" @click="handleExecute">
            <template #icon><n-icon><Play /></n-icon></template>
            执行
          </n-button>
        </n-space>
      </template>
    </n-page-header>

    <n-spin :show="loading">
      <n-grid :cols="2" :x-gap="16" :y-gap="16" class="mt-4">
        <!-- 基本信息 -->
        <n-gi>
          <n-card title="基本信息" size="small">
            <n-descriptions :column="2" label-placement="left" bordered size="small">
              <n-descriptions-item label="用例ID">{{ testCase.case_id }}</n-descriptions-item>
              <n-descriptions-item label="用例名称">{{ testCase.case_name }}</n-descriptions-item>
              <n-descriptions-item label="所属模块">{{ testCase.module }}</n-descriptions-item>
              <n-descriptions-item label="子功能">{{ testCase.sub_function }}</n-descriptions-item>
              <n-descriptions-item label="优先级">
                <n-tag :type="priorityColor" size="small">{{ testCase.priority }}</n-tag>
              </n-descriptions-item>
              <n-descriptions-item label="用例类型">{{ testCase.case_type }}</n-descriptions-item>
              <n-descriptions-item label="状态">
                <n-tag :type="statusColor" size="small">{{ testCase.status }}</n-tag>
              </n-descriptions-item>
              <n-descriptions-item label="设计者">{{ testCase.designer || '-' }}</n-descriptions-item>
            </n-descriptions>
          </n-card>
        </n-gi>

        <!-- 需求追溯 -->
        <n-gi>
          <n-card title="需求追溯" size="small">
            <n-descriptions :column="1" label-placement="left" bordered size="small">
              <n-descriptions-item label="产品需求ID">{{ testCase.req_product_id || '-' }}</n-descriptions-item>
              <n-descriptions-item label="测试需求ID">{{ testCase.req_test_id || '-' }}</n-descriptions-item>
            </n-descriptions>
          </n-card>
        </n-gi>

        <!-- 分类标签 -->
        <n-gi>
          <n-card title="分类标签" size="small">
            <n-descriptions :column="2" label-placement="left" bordered size="small">
              <n-descriptions-item label="设备型号">{{ testCase.device_model }}</n-descriptions-item>
              <n-descriptions-item label="被测单板">{{ testCase.board_type || '-' }}</n-descriptions-item>
              <n-descriptions-item label="协议">{{ testCase.protocol }}</n-descriptions-item>
            </n-descriptions>
          </n-card>
        </n-gi>

        <!-- 接口协议 -->
        <n-gi>
          <n-card title="接口协议" size="small">
            <n-descriptions :column="2" label-placement="left" bordered size="small">
              <n-descriptions-item label="主叫接口">{{ testCase.caller_interface }}</n-descriptions-item>
              <n-descriptions-item label="被叫接口">{{ testCase.callee_interface }}</n-descriptions-item>
              <n-descriptions-item label="中继方向">{{ testCase.trunk_direction || '-' }}</n-descriptions-item>
              <n-descriptions-item label="接入方式">{{ testCase.access_mode }}</n-descriptions-item>
              <n-descriptions-item label="DTMF模式">{{ testCase.dtmf_mode || '-' }}</n-descriptions-item>
            </n-descriptions>
          </n-card>
        </n-gi>

        <!-- 号码配置 -->
        <n-gi>
          <n-card title="号码配置" size="small">
            <n-descriptions :column="2" label-placement="left" bordered size="small">
              <n-descriptions-item label="主叫号码">{{ testCase.caller_number || '-' }}</n-descriptions-item>
              <n-descriptions-item label="被叫号码">{{ testCase.callee_number || '-' }}</n-descriptions-item>
            </n-descriptions>
          </n-card>
        </n-gi>

        <!-- 执行配置 -->
        <n-gi>
          <n-card title="执行配置" size="small">
            <n-descriptions :column="2" label-placement="left" bordered size="small">
              <n-descriptions-item label="超时(秒)">{{ testCase.timeout_sec }}</n-descriptions-item>
              <n-descriptions-item label="重试次数">{{ testCase.retry_count }}</n-descriptions-item>
              <n-descriptions-item label="是否并发">{{ testCase.is_concurrent }}</n-descriptions-item>
              <n-descriptions-item label="关联抓包">{{ testCase.need_capture }}</n-descriptions-item>
            </n-descriptions>
          </n-card>
        </n-gi>

        <!-- 测试流程（全宽） -->
        <n-gi :span="2">
          <n-card title="测试流程" size="small">
            <n-tabs type="line">
              <n-tab-pane name="precondition" tab="前置条件">
                <pre class="flow-text">{{ testCase.precondition || '无' }}</pre>
              </n-tab-pane>
              <n-tab-pane name="steps" tab="测试步骤">
                <pre class="flow-text">{{ testCase.test_steps || '无' }}</pre>
              </n-tab-pane>
              <n-tab-pane name="expected" tab="预期结果">
                <pre class="flow-text">{{ testCase.expected_result || '无' }}</pre>
              </n-tab-pane>
              <n-tab-pane name="verify" tab="验证点">
                <pre class="flow-text">{{ testCase.verify_points || '无' }}</pre>
              </n-tab-pane>
            </n-tabs>
            <n-descriptions :column="1" label-placement="left" bordered size="small" class="mt-2">
              <n-descriptions-item label="验证方式">{{ testCase.verify_method || '-' }}</n-descriptions-item>
            </n-descriptions>
            <!-- 步骤预检提示（advisory，只读；由 /case/validate 步骤预检模式返回） -->
            <n-alert
              v-if="stepWarnings.length"
              type="warning"
              title="步骤预检提示（保存前发现的问题，不阻断执行）"
              class="mt-2"
            >
              <ul class="warn-list">
                <li v-for="(w, idx) in stepWarnings" :key="idx">
                  步骤{{ w.index ?? '-' }}：{{ w.message }}
                </li>
              </ul>
            </n-alert>
          </n-card>
        </n-gi>

        <!-- 场景化编排 -->
        <n-gi :span="2">
          <n-card title="场景化编排" size="small">
            <n-space vertical>
              <n-alert v-if="specData" type="info" :bordered="false">
                场景：<strong>{{ specData.spec.scenario_id }}</strong> v{{ specData.spec.scenario_version }}
                ｜ 评审：<strong>{{ specData.spec_review_status || specData.spec.review_status || 'ai_draft' }}</strong>
                ｜ 验证方式：{{ specData.verify_method }}
              </n-alert>

              <div v-if="coverageSpec" class="coverage-summary">
                <n-space :size="8" wrap>
                  <n-tag size="small">coverage：{{ coverageSummary.covered }}/{{ coverageSummary.total }}</n-tag>
                  <n-tag size="small" :type="coverageSummary.uncovered ? 'warning' : 'success'">
                    uncovered：{{ coverageSummary.uncovered }}
                  </n-tag>
                  <n-tag size="small" :type="coverageSpec.needs_review ? 'warning' : 'success'">
                    needs_review：{{ coverageSpec.needs_review ? '是' : '否' }}
                  </n-tag>
                  <n-tag size="small">confidence：{{ formatConfidence(coverageSpec.confidence) }}</n-tag>
                </n-space>
                <n-data-table
                  v-if="coverageRows.length"
                  class="mt-2"
                  :columns="coverageColumns"
                  :data="coverageRows"
                  :row-key="(row) => row.key"
                  :pagination="false"
                  size="small"
                />
              </div>

              <n-space v-if="specData">
                <n-button size="small" @click="startReplan">重新编排</n-button>
                <n-button size="small" :loading="specLoading" @click="repreviewSpec">重新预览</n-button>
                <n-button
                  size="small"
                  type="primary"
                  :loading="approving"
                  :disabled="specData.spec_review_status === 'approved'"
                  @click="approveSpec"
                >
                  评审通过并激活
                </n-button>
                <n-button size="small" type="warning" :loading="deriving" @click="deriveFlow">
                  派生为可编辑流程图
                </n-button>
              </n-space>

              <n-collapse v-if="specData">
                <n-collapse-item title="槽位" name="slots">
                  <pre class="flow-text">{{ formatJson(specData.spec.slots) }}</pre>
                </n-collapse-item>
                <n-collapse-item title="断言" name="assertions">
                  <n-data-table
                    :columns="assertionColumns"
                    :data="specData.spec.assertions"
                    :pagination="false"
                    size="small"
                  />
                </n-collapse-item>
                <n-collapse-item title="编译步骤（只读快照）" name="steps">
                  <pre class="flow-text">{{ formatJson(specData.spec.compiled.steps) }}</pre>
                </n-collapse-item>
              </n-collapse>

              <n-form v-else label-placement="top">
                <n-form-item label="场景模板">
                  <n-select
                    v-model:value="selectedScenarioId"
                    :options="scenarioOptions"
                    placeholder="选择场景模板"
                    filterable
                  />
                </n-form-item>
                <n-grid :cols="2" :x-gap="16">
                  <n-form-item-gi
                    v-for="slot in selectedTemplate?.slots || []"
                    :key="slot.name"
                    :label="slot.name + (slot.required ? ' *' : '')"
                  >
                    <n-input
                      v-if="isObjectSlot(slot.kind)"
                      v-model:value="slotJson[slot.name]"
                      type="textarea"
                      :placeholder="slotPlaceholder(slot)"
                      :autosize="{ minRows: 2, maxRows: 5 }"
                    />
                    <n-select
                      v-else-if="slot.kind === 'enum'"
                      v-model:value="slotValues[slot.name] as string"
                      :options="(slot.values || []).map(value => ({ label: value, value }))"
                    />
                    <n-switch v-else-if="slot.kind === 'bool'" v-model:value="slotValues[slot.name] as boolean" />
                    <n-input-number
                      v-else-if="slot.kind === 'int' || slot.kind === 'duration'"
                      v-model:value="slotValues[slot.name] as number"
                      :min="0"
                      style="width: 100%"
                    />
                    <n-input v-else v-model:value="slotValues[slot.name]" />
                  </n-form-item-gi>
                </n-grid>
              </n-form>

              <n-space v-if="!specData">
                <n-button size="small" :loading="planLoading" :disabled="!selectedScenarioId" @click="previewPlan">
                  预览 Plan
                </n-button>
                <n-button size="small" type="primary" :loading="planLoading" :disabled="!selectedScenarioId" @click="applyPlan">
                  应用 Plan（进入评审）
                </n-button>
              </n-space>

              <n-alert v-if="planErrors.length" type="error" :bordered="false" title="场景校验失败">
                <ul class="warn-list">
                  <li v-for="(error, index) in planErrors" :key="index">{{ error }}</li>
                </ul>
              </n-alert>
              <pre v-if="planPreview" class="flow-text">{{ formatJson(planPreview.spec.compiled.steps) }}</pre>
            </n-space>
          </n-card>
        </n-gi>

        <!-- 元数据 -->
        <n-gi :span="2">
          <n-card title="元数据" size="small">
            <n-descriptions :column="3" label-placement="left" bordered size="small">
              <n-descriptions-item label="创建日期">{{ testCase.create_date || '-' }}</n-descriptions-item>
              <n-descriptions-item label="最后修改">{{ testCase.update_date || '-' }}</n-descriptions-item>
              <n-descriptions-item label="备注">{{ testCase.remark || '-' }}</n-descriptions-item>
            </n-descriptions>
          </n-card>
        </n-gi>
      </n-grid>
    </n-spin>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, watch, reactive, h } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import {
  NPageHeader, NCard, NGrid, NGi, NSpace, NButton, NIcon,
  NDescriptions, NDescriptionsItem, NTag, NSpin, NTabs, NTabPane, NAlert,
  NForm, NFormItem, NFormItemGi, NSwitch, NInputNumber, NCollapse, NCollapseItem,
  NDataTable, useMessage, useDialog
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { Create, GitNetwork, Play } from '@vicons/ionicons5'
import { caseApi } from '@/api/client'
import { flowApi, extractApiError } from '@/api/flow'
import { buildCaseCoverageRows } from '@/api/case'
import type { CaseCoverageRow, CasePlan, CaseSpecData, ScenarioSlot, ScenarioTemplate } from '@/api/case'
import { apiClient } from '@/api/core'
import { formatConfidence } from '@/utils/flow'
import type { TestCase } from '@/types/case'
import { statusColorMap, priorityColorMap } from '@/constants/caseOptions'

interface StepWarning {
  index: number | null
  code: string
  severity: string
  message: string
}

const router = useRouter()
const route = useRoute()
const loading = ref(false)

const testCase = ref<TestCase>({
  id: 0,
  case_id: '',
  case_name: '',
  module: '',
  sub_function: '',
  priority: 'P2',
  case_type: '',
  req_product_id: '',
  req_test_id: '',
  device_model: '',
  board_type: '',
  caller_interface: '',
  callee_interface: '',
  trunk_direction: '',
  protocol: '',
  access_mode: '',
  dtmf_mode: '',
  caller_number: '',
  callee_number: '',
  precondition: '',
  test_steps: '',
  expected_result: '',
  verify_points: '',
  verify_method: '',
  timeout_sec: 60,
  retry_count: 1,
  is_concurrent: '否',
  need_capture: '否',
  status: '草稿',
  designer: '',
  create_date: '',
  update_date: '',
  remark: '',
  created_at: '',
  updated_at: '',
})

const message = useMessage()
const dialog = useDialog()
const scenarioTemplates = ref<ScenarioTemplate[]>([])
const selectedScenarioId = ref('')
const slotValues = reactive<Record<string, unknown>>({})
const slotJson = reactive<Record<string, string>>({})
const specData = ref<CaseSpecData | null>(null)
const planPreview = ref<CaseSpecData | null>(null)
const planErrors = ref<string[]>([])
const planLoading = ref(false)
const specLoading = ref(false)
const approving = ref(false)
const deriving = ref(false)

const selectedTemplate = computed(() => (
  scenarioTemplates.value.find((item) => item.id === selectedScenarioId.value) || null
))
const scenarioOptions = computed(() => scenarioTemplates.value.map((item) => ({
  label: `${item.display_name} (${item.id})`,
  value: item.id,
})))
const assertionColumns: DataTableColumns<Record<string, unknown>> = [
  { title: 'ID', key: 'id', width: 160 },
  { title: '类型', key: 'type', width: 120 },
  {
    title: '判据',
    key: 'require',
    render: (row) => JSON.stringify(row.require ?? row.require_sequence ?? {})
  },
]
const coverageColumns: DataTableColumns<CaseCoverageRow> = [
  { title: '原句', key: 'sentence' },
  {
    title: '覆盖状态',
    key: 'status',
    width: 120,
    render: (row) => h(
      NTag,
      { type: row.status === 'covered' ? 'success' : 'warning', size: 'small', bordered: false },
      { default: () => row.status === 'covered' ? '已覆盖' : '未覆盖' },
    ),
  },
  { title: '覆盖依据', key: 'covered_by' },
]

const coverageSpec = computed(() => specData.value?.spec || planPreview.value?.spec || null)
const coverageRows = computed(() => (
  coverageSpec.value
    ? buildCaseCoverageRows(coverageSpec.value, testCase.value.test_steps || '')
    : []
))
const coverageSummary = computed(() => {
  const covered = coverageRows.value.filter((row) => row.status === 'covered').length
  const total = coverageRows.value.length
  return { covered, uncovered: total - covered, total }
})

function formatJson(value: unknown): string {
  return JSON.stringify(value ?? {}, null, 2)
}

function isObjectSlot(kind: ScenarioSlot['kind']): boolean {
  return kind === 'actor' || kind === 'peer'
}

function slotPlaceholder(slot: ScenarioSlot): string {
  return slot.kind === 'actor'
    ? '{"number":"633001","account":"633001"}'
    : '{"ip":"198.51.100.6","port":5060}'
}

function initSlots(template: ScenarioTemplate, existing: Record<string, unknown> = {}) {
  Object.keys(slotValues).forEach((key) => delete slotValues[key])
  Object.keys(slotJson).forEach((key) => delete slotJson[key])
  for (const slot of template.slots) {
    const current = existing[slot.name]
    if (isObjectSlot(slot.kind)) {
      const fallback = slot.kind === 'actor'
        ? {
            number: slot.name.includes('callee') ? testCase.value.callee_number : testCase.value.caller_number,
            account: slot.name.includes('callee') ? testCase.value.callee_number : testCase.value.caller_number,
          }
        : { ip: '', port: 5060 }
      slotJson[slot.name] = JSON.stringify(current ?? fallback, null, 2)
      continue
    }
    if (current !== undefined) {
      slotValues[slot.name] = current
    } else if (slot.default !== undefined) {
      slotValues[slot.name] = slot.default
    } else if (slot.kind === 'enum') {
      slotValues[slot.name] = slot.values?.[0] ?? ''
    } else if (slot.kind === 'bool') {
      slotValues[slot.name] = false
    } else if (slot.kind === 'int' || slot.kind === 'duration') {
      slotValues[slot.name] = 0
    } else {
      slotValues[slot.name] = ''
    }
  }
}

function collectSlots(): Record<string, unknown> {
  const slots: Record<string, unknown> = {}
  planErrors.value = []
  for (const slot of selectedTemplate.value?.slots || []) {
    if (isObjectSlot(slot.kind)) {
      try {
        slots[slot.name] = JSON.parse(slotJson[slot.name] || '{}')
      } catch (error) {
        planErrors.value.push(`${slot.name} 不是合法 JSON: ${(error as Error).message}`)
      }
    } else {
      slots[slot.name] = slotValues[slot.name]
    }
  }
  return slots
}

function buildPlan(): CasePlan {
  const sentences = (testCase.value.test_steps || '')
    .split(/[。；;\n]/)
    .map((sentence) => sentence.trim())
    .filter(Boolean)
  return {
    case_id: testCase.value.case_id,
    case_kind: 'functional',
    scenario_id: selectedScenarioId.value,
    scenario_version: selectedTemplate.value?.version,
    slots: collectSlots(),
    coverage: sentences.map((sentence) => ({ sentence, covered_by: 'manual:待确认' })),
    uncovered: [],
    confidence: 0.6,
    needs_review: true,
  }
}

async function runPlan(apply: boolean) {
  if (!selectedScenarioId.value) return
  planLoading.value = true
  planErrors.value = []
  try {
    const plan = buildPlan()
    const resp = apply
      ? await caseApi.applyPlan(testCase.value.id, plan)
      : await caseApi.previewPlan(testCase.value.id, plan)
    if (!resp.success) {
      planErrors.value = resp.data?.errors || [resp.message]
      return
    }
    if (!apply) {
      planPreview.value = resp.data
      return
    }
    specData.value = resp.data
    planPreview.value = resp.data
    Object.assign(testCase.value, {
      scenario_id: resp.data.spec.scenario_id,
      scenario_version: resp.data.spec.scenario_version,
      spec_review_status: 'ai_draft',
      status: '评审中',
      verify_method: resp.data.verify_method,
    })
    message.success('场景 Plan 已应用，等待人工评审')
  } catch (error) {
    planErrors.value = [(error as Error).message]
  } finally {
    planLoading.value = false
  }
}

const previewPlan = () => runPlan(false)
const applyPlan = () => runPlan(true)

async function loadSpec() {
  specLoading.value = true
  try {
    const resp = await caseApi.spec(testCase.value.id)
    if (resp.success) specData.value = resp.data
  } catch (error) {
    // 非 case-spec 用例返回 404，是正常状态。
    if ((error as any)?.response?.status !== 404) console.warn('Failed to load case spec:', error)
  } finally {
    specLoading.value = false
  }
}

async function loadScenarioTemplates() {
  try {
    const resp = await caseApi.scenarioTemplates()
    if (resp.success) scenarioTemplates.value = resp.data
  } catch (error) {
    console.warn('Failed to load scenario templates:', error)
  }
}

async function repreviewSpec() {
  if (!specData.value) return
  specLoading.value = true
  planErrors.value = []
  try {
    const resp = await caseApi.previewSpec(testCase.value.id, {
      slots: specData.value.spec.slots,
      scenario_id: specData.value.spec.scenario_id,
      scenario_version: specData.value.spec.scenario_version,
      assertions: specData.value.spec.assertions,
    })
    if (resp.success) planPreview.value = resp.data
    else planErrors.value = resp.data?.errors || [resp.message]
  } catch (error) {
    planErrors.value = [(error as Error).message]
  } finally {
    specLoading.value = false
  }
}

function startReplan() {
  if (!specData.value) return
  const template = scenarioTemplates.value.find(
    (item) => item.id === specData.value?.spec.scenario_id && item.version === specData.value?.spec.scenario_version
  )
  selectedScenarioId.value = specData.value.spec.scenario_id
  if (template) initSlots(template, specData.value.spec.slots)
  specData.value = null
  planPreview.value = null
  planErrors.value = []
}

async function approveSpec() {
  if (!specData.value) return
  approving.value = true
  try {
    const resp = await caseApi.approvePlan(testCase.value.id, '前端人工评审通过')
    if (resp.success) {
      specData.value = resp.data
      testCase.value.spec_review_status = 'approved'
      testCase.value.status = '已激活'
      testCase.value.verify_method = resp.data.verify_method
      message.success('场景实例已审批并激活')
    } else {
      message.error(resp.message || '审批失败')
    }
  } catch (error) {
    message.error('审批失败: ' + (error as Error).message)
  } finally {
    approving.value = false
  }
}

function deriveFlow() {
  if (!specData.value) return
  const spec = specData.value.spec
  const assertionCount = spec.assertions?.length ?? 0
  dialog.warning({
    title: '派生为可编辑流程图',
    content:
      `将场景 ${spec.scenario_id} v${spec.scenario_version} 派生为 flow-v1：` +
      `继承 ${assertionCount} 条断言，用例回到评审中；派生后场景参数面板不再生效。是否继续？`,
    positiveText: '派生并打开流程图',
    negativeText: '取消',
    onPositiveClick: async () => {
      deriving.value = true
      try {
        const resp = await flowApi.derive(testCase.value.id)
        if (!resp.success) {
          message.error(resp.message || '派生失败')
          return
        }
        message.success(resp.message || '已派生为 flow-v1 草稿')
        specData.value = null
        await router.push(`/cases/${testCase.value.id}/flow`)
      } catch (error) {
        message.error(extractApiError(error, '派生失败'))
      } finally {
        deriving.value = false
      }
    },
  })
}

watch(selectedScenarioId, (scenarioId) => {
  const template = scenarioTemplates.value.find((item) => item.id === scenarioId)
  if (template) initSlots(template)
})

const priorityColor = computed(() => priorityColorMap[testCase.value.priority] || 'default' as any)
const statusColor = computed(() => statusColorMap[testCase.value.status] || 'default' as any)

// 步骤预检（advisory）：详情加载后调用 /case/validate 步骤预检模式，只读展示 warn 级提示
const stepWarnings = ref<StepWarning[]>([])

const loadStepWarnings = async () => {
  if (!(testCase.value.test_steps || '').trim()) return
  try {
    const resp: any = await apiClient.post('/case/validate', {
      test_steps: testCase.value.test_steps || '',
      caller_number: testCase.value.caller_number || null,
      callee_number: testCase.value.callee_number || null,
    })
    if (resp?.success && resp.data?.mode === 'step_preview') {
      stepWarnings.value = resp.data.warnings || []
    }
  } catch (e) {
    // 预检失败不影响详情页展示
    console.error('Failed to load step preview:', e)
  }
}

const loadTestCase = async () => {
  const id = Number(route.params.id)
  if (!id) return

  loading.value = true
  try {
    const resp: any = await caseApi.detail(id)
    if (resp.success && resp.data) {
      Object.assign(testCase.value, resp.data)
    }
  } catch (e: any) {
    console.error('Failed to load test case:', e)
  } finally {
    loading.value = false
  }
}

const handleEdit = () => {
  router.push({ path: '/cases', query: { edit: testCase.value.id } })
}

const handleOpenFlow = () => {
  if (!testCase.value.id) return
  router.push(`/cases/${testCase.value.id}/flow`)
}

const handleExecute = () => {
  // TODO: Execute single test case
  console.log('Execute:', testCase.value.case_id)
}

onMounted(async () => {
  await loadTestCase()
  await Promise.all([loadScenarioTemplates(), loadSpec(), loadStepWarnings()])
})
</script>

<style scoped>
.mt-2 { margin-top: 8px; }
.mt-4 { margin-top: 16px; }
.warn-list {
  margin: 0;
  padding-left: 18px;
  line-height: 1.8;
}
.flow-text {
  white-space: pre-wrap;
  word-break: break-word;
  font-family: monospace;
  font-size: 13px;
  line-height: 1.6;
  margin: 0;
  padding: 8px;
  background: #f8f8f8;
  border-radius: 4px;
}
</style>
