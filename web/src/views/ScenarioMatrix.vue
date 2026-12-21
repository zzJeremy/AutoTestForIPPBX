<template>
  <div class="scenario-matrix">
    <n-page-header title="场景矩阵" subtitle="呼叫路径 × 呼叫流程 × 观察点 + 信令 + 路由">
      <template #extra>
        <n-button :loading="loading" @click="loadCatalog">刷新矩阵</n-button>
      </template>
    </n-page-header>

    <n-spin :show="loading">
      <n-empty v-if="!catalog" description="暂无场景矩阵" class="mt-4" />

      <template v-else>
        <n-grid :cols="4" :x-gap="12" :y-gap="12" class="mt-3">
          <n-grid-item v-for="item in summaryCards" :key="item.label">
            <n-card size="small">
              <div class="metric-label">{{ item.label }}</div>
              <div class="metric-value">{{ item.value }}</div>
            </n-card>
          </n-grid-item>
        </n-grid>

        <n-card class="mt-3" title="固定场景目录">
          <n-tabs v-model:value="activeTab" type="line" animated>
            <n-tab-pane name="paths" tab="呼叫路径">
              <n-data-table
                :columns="pathColumns"
                :data="catalog.matrix.call_paths"
                :row-key="(row: CallPath) => row.id"
                :pagination="{ pageSize: 10 }"
                size="small"
              />
            </n-tab-pane>
            <n-tab-pane name="flows" tab="呼叫流程">
              <n-data-table
                :columns="flowColumns"
                :data="catalog.matrix.call_flows"
                :row-key="(row: CallFlow) => row.id"
                :pagination="{ pageSize: 10 }"
                size="small"
              />
            </n-tab-pane>
            <n-tab-pane name="observations" tab="观察点">
              <n-data-table
                :columns="observationColumns"
                :data="observationRows"
                :row-key="(row: ObservationRow) => row.id"
                :pagination="{ pageSize: 10 }"
                size="small"
              />
            </n-tab-pane>
            <n-tab-pane name="signaling" tab="信令场景">
              <n-data-table
                :columns="signalingColumns"
                :data="catalog.matrix.signaling_scenarios"
                :row-key="(row: SignalingScenario) => row.id"
                :pagination="{ pageSize: 10 }"
                size="small"
              />
            </n-tab-pane>
            <n-tab-pane name="routing" tab="路由场景">
              <n-data-table
                :columns="routingColumns"
                :data="catalog.matrix.routing_scenarios"
                :row-key="(row: RoutingScenario) => row.id"
                :pagination="{ pageSize: 10 }"
                size="small"
              />
            </n-tab-pane>
          </n-tabs>
        </n-card>

        <n-grid :cols="2" :x-gap="12" :y-gap="12" class="mt-3">
          <n-grid-item>
            <n-card title="用例覆盖分析">
              <n-space vertical>
                <n-text depth="3">上传用例 JSON（数组或包含 cases 数组），统计矩阵单元格与信令/路由缺口。</n-text>
                <input ref="fileInput" type="file" accept="application/json,.json" hidden @change="handleCoverageFile" />
                <n-button type="primary" :loading="coverageLoading" @click="fileInput?.click()">选择用例库并分析</n-button>
              </n-space>

              <n-alert v-if="coverageError" type="error" class="mt-3" :title="coverageError" />

              <template v-if="coverage">
                <n-descriptions :column="2" bordered size="small" class="mt-3">
                  <n-descriptions-item label="用例">{{ coverage.summary.cases }}</n-descriptions-item>
                  <n-descriptions-item label="已映射">{{ coverage.summary.mapped_cases }}</n-descriptions-item>
                  <n-descriptions-item label="呼叫单元格">
                    {{ coverage.summary.call_cells_covered }}/{{ coverage.summary.call_cells_expected }}
                    （{{ (coverage.summary.call_coverage * 100).toFixed(1) }}%）
                  </n-descriptions-item>
                  <n-descriptions-item label="信令场景">
                    {{ coverage.summary.signaling_covered }}/{{ coverage.summary.signaling_expected }}
                  </n-descriptions-item>
                  <n-descriptions-item label="路由场景">
                    {{ coverage.summary.routing_covered }}/{{ coverage.summary.routing_expected }}
                  </n-descriptions-item>
                  <n-descriptions-item label="需拆分">{{ coverage.summary.bundled_cases }}</n-descriptions-item>
                </n-descriptions>
                <n-collapse class="mt-3">
                  <n-collapse-item title="缺失信令场景" name="signaling">
                    <n-space v-if="coverage.missing_signaling.length">
                      <n-tag v-for="id in coverage.missing_signaling" :key="id" type="warning" bordered>{{ id }}</n-tag>
                    </n-space>
                    <n-text v-else depth="3">无</n-text>
                  </n-collapse-item>
                  <n-collapse-item title="缺失路由场景" name="routing">
                    <n-space v-if="coverage.missing_routing.length">
                      <n-tag v-for="id in coverage.missing_routing" :key="id" type="warning" bordered>{{ id }}</n-tag>
                    </n-space>
                    <n-text v-else depth="3">无</n-text>
                  </n-collapse-item>
                  <n-collapse-item title="缺失呼叫单元格" name="cells">
                    <n-space>
                      <n-tag
                        v-for="cell in coverage.missing_call_cells"
                        :key="`${cell.path_id}|${cell.flow_id}`"
                        size="small"
                        bordered
                      >
                        {{ cell.path_id }} × {{ cell.flow_id }}
                      </n-tag>
                    </n-space>
                  </n-collapse-item>
                </n-collapse>
              </template>
            </n-card>
          </n-grid-item>

          <n-grid-item>
            <n-card title="单条用例映射">
              <n-input
                v-model:value="sampleText"
                type="textarea"
                :rows="12"
                placeholder="粘贴用例 JSON"
              />
              <n-button type="primary" class="mt-3" :loading="mappingLoading" @click="runMapping">开始映射</n-button>
              <n-alert v-if="mappingError" type="error" class="mt-3" :title="mappingError" />

              <n-descriptions v-if="mapping" :column="1" bordered size="small" class="mt-3">
                <n-descriptions-item label="场景族">{{ mapping.family }}</n-descriptions-item>
                <n-descriptions-item label="呼叫路径">
                  <n-space><n-tag v-for="id in mapping.paths" :key="id" bordered>{{ id }}</n-tag></n-space>
                </n-descriptions-item>
                <n-descriptions-item label="呼叫流程">
                  <n-space><n-tag v-for="id in mapping.flows" :key="id" type="info" bordered>{{ id }}</n-tag></n-space>
                </n-descriptions-item>
                <n-descriptions-item label="信令场景">
                  <n-space><n-tag v-for="id in mapping.signaling" :key="id" type="warning" bordered>{{ id }}</n-tag></n-space>
                </n-descriptions-item>
                <n-descriptions-item label="路由场景">
                  <n-space><n-tag v-for="id in mapping.routing" :key="id" type="success" bordered>{{ id }}</n-tag></n-space>
                </n-descriptions-item>
                <n-descriptions-item label="标记">
                  <n-space>
                    <n-tag :type="mapping.needs_review ? 'warning' : 'success'" bordered>
                      {{ mapping.needs_review ? '需人工复核' : '映射明确' }}
                    </n-tag>
                    <n-tag :type="mapping.needs_split ? 'warning' : 'default'" bordered>
                      {{ mapping.needs_split ? '需拆分' : '单场景' }}
                    </n-tag>
                  </n-space>
                </n-descriptions-item>
                <n-descriptions-item v-if="mapping.reasons.length" label="原因">
                  <ul class="reason-list">
                    <li v-for="reason in mapping.reasons" :key="reason">{{ reason }}</li>
                  </ul>
                </n-descriptions-item>
              </n-descriptions>
            </n-card>
          </n-grid-item>
        </n-grid>
      </template>
    </n-spin>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  NPageHeader, NButton, NSpin, NEmpty, NGrid, NGridItem, NCard, NTabs, NTabPane,
  NDataTable, NSpace, NTag, NInput, NAlert, NDescriptions, NDescriptionsItem,
  NCollapse, NCollapseItem, NText, useMessage,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { scenarioMatrixApi } from '@/api/scenarioMatrix'
import type {
  CallFlow, CallPath, CoverageReport, CaseMatrixMapping,
  MatrixCatalogData, ObservationRow, RoutingScenario, SignalingScenario,
} from '@/api/scenarioMatrix'
import { apiErrorMessage } from '@/utils/format'

const message = useMessage()
const loading = ref(false)
const coverageLoading = ref(false)
const mappingLoading = ref(false)
const catalog = ref<MatrixCatalogData | null>(null)
const coverage = ref<CoverageReport | null>(null)
const mapping = ref<CaseMatrixMapping | null>(null)
const coverageError = ref('')
const mappingError = ref('')
const activeTab = ref('paths')
const fileInput = ref<HTMLInputElement | null>(null)
const sampleText = ref(JSON.stringify({
  case_id: 'TC-DEMO-001',
  case_name: 'IP用户正常呼叫',
  module: '基本呼叫',
  caller_interface: 'IP用户(SIP)',
  callee_interface: 'IP用户(SIP)',
  trunk_direction: '本局',
  protocol: 'SIP',
  test_steps: '1. 主叫拨打被叫；2. 被叫正常接听；3. 分别主叫挂机、被叫挂机。',
  expected_result: '正常通话并释放。',
  verify_points: '振铃、显号、RTP、CDR。',
}, null, 2))

const summaryCards = computed(() => {
  const summary = catalog.value?.summary
  if (!summary) return []
  return [
    { label: '呼叫路径', value: summary.call_paths },
    { label: '呼叫流程', value: summary.call_flows },
    { label: '呼叫单元格', value: summary.call_cells },
    { label: '信令场景', value: summary.signaling_scenarios },
    { label: '路由场景', value: summary.routing_scenarios },
    { label: '观察点', value: summary.observations },
    { label: '端点类型', value: summary.endpoint_types },
    { label: '矩阵版本', value: `v${summary.version}` },
  ]
})

const observationRows = computed<ObservationRow[]>(() => {
  const data = catalog.value?.matrix.observations || {}
  return Object.entries(data).map(([id, item]) => ({ id, ...item }))
})

function endpointLabel(id: string): string {
  return catalog.value?.matrix.endpoint_types[id]?.label || id
}

function observationLabel(id: string): string {
  return catalog.value?.matrix.observations[id]?.label || id
}

const pathColumns: DataTableColumns<CallPath> = [
  { title: '路径 ID', key: 'id', width: 250 },
  { title: '主叫', key: 'caller', render: (row) => endpointLabel(row.caller) },
  { title: '被叫', key: 'callee', render: (row) => endpointLabel(row.callee) },
  { title: '方向', key: 'direction' },
  { title: '协议', key: 'protocols', render: (row) => row.protocols.join(' / ') },
  {
    title: '必需观察点',
    key: 'required_observations',
    render: (row) => row.required_observations.map(observationLabel).join('、'),
  },
]

const flowColumns: DataTableColumns<CallFlow> = [
  { title: '流程 ID', key: 'id', width: 250 },
  { title: '结果', key: 'outcome' },
  { title: '判定', key: 'expected' },
  {
    title: '观察点',
    key: 'required_observations',
    render: (row) => row.required_observations.map(observationLabel).join('、'),
  },
]

const observationColumns: DataTableColumns<ObservationRow> = [
  { title: '观察点', key: 'label', width: 140 },
  { title: 'ID', key: 'id', width: 180 },
  { title: '判定内容', key: 'description' },
  { title: '证据', key: 'evidence', render: (row) => row.evidence.join('、') },
]

const signalingColumns: DataTableColumns<SignalingScenario> = [
  { title: '场景 ID', key: 'id', width: 260 },
  { title: '方向', key: 'direction' },
  { title: '协议', key: 'protocols', render: (row) => row.protocols.join(' / ') },
  {
    title: '判据',
    key: 'expected',
    render: (row) => row.expected || (row.expected_messages || []).join(' → '),
  },
]

const routingColumns: DataTableColumns<RoutingScenario> = [
  { title: '场景 ID', key: 'id', width: 260 },
  { title: '操作', key: 'operation' },
  { title: '判据', key: 'expected' },
]

function errorText(error: unknown, fallback: string): string {
  return apiErrorMessage(error, fallback, { detailFirst: true })
}

async function loadCatalog() {
  loading.value = true
  try {
    const response = await scenarioMatrixApi.catalog()
    catalog.value = response.data
  } catch (error) {
    message.error(errorText(error, '加载场景矩阵失败'))
  } finally {
    loading.value = false
  }
}

function extractCases(data: unknown): Record<string, unknown>[] {
  const value = data && typeof data === 'object' && 'cases' in data
    ? (data as { cases: unknown }).cases
    : data
  if (!Array.isArray(value) || value.length === 0) {
    throw new Error('JSON 必须是用例数组或包含非空 cases 数组的对象')
  }
  return value as Record<string, unknown>[]
}

async function handleCoverageFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  coverageError.value = ''
  coverageLoading.value = true
  try {
    const cases = extractCases(JSON.parse(await file.text()))
    const response = await scenarioMatrixApi.coverage(cases)
    coverage.value = response.data
  } catch (error) {
    coverageError.value = errorText(error, '覆盖分析失败')
  } finally {
    coverageLoading.value = false
  }
}

async function runMapping() {
  mappingError.value = ''
  mappingLoading.value = true
  try {
    const testCase = JSON.parse(sampleText.value) as Record<string, unknown>
    const response = await scenarioMatrixApi.mapCase(testCase)
    mapping.value = response.data
  } catch (error) {
    mappingError.value = errorText(error, '映射失败')
  } finally {
    mappingLoading.value = false
  }
}

onMounted(loadCatalog)
</script>

<style scoped>
.metric-label {
  color: #8a8a8a;
  font-size: 13px;
}
.metric-value {
  margin-top: 6px;
  font-size: 24px;
  font-weight: 650;
}
.reason-list {
  margin: 0;
  padding-left: 18px;
}
</style>
