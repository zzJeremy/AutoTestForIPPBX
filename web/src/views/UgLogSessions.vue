<template>
  <div class="pbx-logs">
    <n-page-header title="PBX 设备日志" subtitle="单板日志会话、流程判定与证据下载（只读）">
      <template #extra>
        <n-space align="center">
          <n-tag :type="health?.receiver?.ok ? 'success' : 'warning'" :bordered="false">
            接收端 {{ health?.receiver?.ok ? '在线' : '离线' }}
          </n-tag>
          <n-tag :type="health?.es?.ok ? 'success' : 'warning'" :bordered="false">
            ES {{ health?.es?.ok ? '可用' : '不可用' }}
          </n-tag>
          <n-button :loading="loading" @click="refreshAll">
            <template #icon><n-icon><Refresh /></n-icon></template>
            刷新
          </n-button>
        </n-space>
      </template>
    </n-page-header>

    <n-card class="mt-3">
      <n-space wrap align="center" class="mb-3">
        <n-input
          v-model:value="filters.execution_id"
          placeholder="执行 ID"
          style="width: 130px"
          clearable
          @keyup.enter="loadSessions"
        />
        <n-input
          v-model:value="filters.case_code"
          placeholder="用例编号 TC-..."
          style="width: 190px"
          clearable
          @keyup.enter="loadSessions"
        />
        <n-select
          v-model:value="filters.status"
          :options="statusOptions"
          placeholder="全部状态"
          clearable
          style="width: 150px"
        />
        <n-button type="primary" :loading="loading" @click="loadSessions">查询</n-button>
        <n-text depth="3" class="text-sm">共 {{ total }} 个会话</n-text>
      </n-space>

      <n-data-table
        remote
        :columns="columns"
        :data="sessions"
        :loading="loading"
        :pagination="pagination"
        :row-key="(row: UgLogSession) => row.session_key"
        @update:page="onPage"
      />
    </n-card>

    <n-drawer v-model:show="drawerVisible" :width="drawerWidth" placement="right">
      <n-drawer-content :title="`日志会话 ${current?.session_key || ''}`" closable>
        <n-spin :show="detailLoading">
          <template v-if="summary">
            <n-descriptions bordered size="small" :column="2">
              <n-descriptions-item label="状态">
                <n-tag :type="statusType(summary.status)" :bordered="false">{{ statusLabel(summary.status) }}</n-tag>
              </n-descriptions-item>
              <n-descriptions-item label="来源">{{ summary.source_mode }}</n-descriptions-item>
              <n-descriptions-item label="事件数">{{ summary.event_count }}</n-descriptions-item>
              <n-descriptions-item label="结论数">{{ summary.finding_count }}</n-descriptions-item>
              <n-descriptions-item label="开始">{{ formatTime(summary.started_at) }}</n-descriptions-item>
              <n-descriptions-item label="结束">{{ formatTime(summary.ended_at) }}</n-descriptions-item>
              <n-descriptions-item label="板位" :span="2">
                {{ (summary.boards || []).join(', ') || '-' }}
              </n-descriptions-item>
              <n-descriptions-item label="证据" :span="2">
                <n-space align="center">
                  <n-text code>{{ summary.archive_sha256 || '-' }}</n-text>
                  <n-button
                    size="tiny"
                    :disabled="!summary.archive_path"
                    @click="downloadEvidence"
                  >
                    下载 gzip
                  </n-button>
                </n-space>
              </n-descriptions-item>
              <n-descriptions-item v-if="summary.error" label="错误" :span="2">
                <n-text type="error">{{ summary.error }}</n-text>
              </n-descriptions-item>
            </n-descriptions>

            <n-alert v-if="summary.event_count === 0" type="warning" class="mt-3" :show-icon="false">
              未采集到日志事件，证据归档为空（并非数据丢失）。{{ summary.error ? `原因：${summary.error}` : '' }}
            </n-alert>
            <n-alert v-if="summary.analysis" type="default" class="mt-3" :show-icon="false">
              <n-space>
                <n-tag size="small" type="success" :bordered="false">OK {{ summary.analysis.ok || 0 }}</n-tag>
                <n-tag size="small" type="error" :bordered="false">FAIL {{ summary.analysis.fail || 0 }}</n-tag>
                <n-tag size="small" type="warning" :bordered="false">INCOMPLETE {{ summary.analysis.incomplete || 0 }}</n-tag>
                <n-tag size="small" type="info" :bordered="false">SUSPECT {{ summary.analysis.suspect || 0 }}</n-tag>
                <n-text depth="3">事件 {{ summary.analysis.events || 0 }} / 呼叫 {{ summary.analysis.calls || 0 }}</n-text>
              </n-space>
            </n-alert>

            <n-tabs type="line" animated class="mt-3">
              <n-tab-pane name="findings" :tab="`结论 (${summary.findings?.length || 0})`">
                <n-data-table
                  size="small"
                  :columns="findingColumns"
                  :data="summary.findings || []"
                  :row-key="(row: UgLogFinding) => row.id || row.rule_id + row.message"
                  :max-height="360"
                />
              </n-tab-pane>
              <n-tab-pane name="events" :tab="`日志 (${events.length})`">
                <n-space class="mb-2" wrap>
                  <n-input
                    v-model:value="eventFilter.keyword"
                    placeholder="关键字 / 号码 / UUID"
                    clearable
                    style="width: 240px"
                    @keyup.enter="loadEvents"
                  />
                  <n-input
                    v-model:value="eventFilter.call_key"
                    placeholder="call_key"
                    clearable
                    style="width: 190px"
                    @keyup.enter="loadEvents"
                  />
                  <n-input
                    v-model:value="eventFilter.call_id"
                    placeholder="call_id"
                    clearable
                    style="width: 130px"
                    @keyup.enter="loadEvents"
                  />
                  <n-input
                    v-model:value="eventFilter.uuid"
                    placeholder="UUID"
                    clearable
                    style="width: 150px"
                    @keyup.enter="loadEvents"
                  />
                  <n-input
                    v-model:value="eventFilter.line_no"
                    placeholder="Line / PcmTs"
                    clearable
                    style="width: 130px"
                    @keyup.enter="loadEvents"
                  />
                  <n-input
                    v-model:value="eventFilter.cic"
                    placeholder="CIC"
                    clearable
                    style="width: 100px"
                    @keyup.enter="loadEvents"
                  />
                  <n-select
                    v-model:value="selectedRule"
                    :options="ruleOptions"
                    placeholder="场景规则"
                    clearable
                    style="width: 210px"
                    @update:value="applyRule"
                  />
                  <n-input
                    v-model:value="eventFilter.regex"
                    placeholder="自定义正则"
                    clearable
                    style="width: 220px"
                    @keyup.enter="loadEvents"
                  />
                  <n-button size="small" @click="loadEvents">查询</n-button>
                </n-space>
                <n-data-table
                  size="small"
                  :columns="eventColumns"
                  :data="filteredEvents"
                  :row-key="(row: UgLogEvent) => row.id"
                  :max-height="420"
                />
              </n-tab-pane>
            </n-tabs>
          </template>
          <n-empty v-else description="暂无会话详情" />
        </n-spin>
      </n-drawer-content>
    </n-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, h, onMounted, reactive, ref } from 'vue'
import {
  NAlert, NButton, NCard, NDataTable, NDescriptions, NDescriptionsItem, NDrawer,
  NDrawerContent, NEmpty, NIcon, NInput, NPageHeader, NSelect, NSpace, NSpin,
  NTabPane, NTabs, NTag, NText, useMessage,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { Refresh } from '@vicons/ionicons5'
import {
  pbxLogApi,
  type UgLogEvent,
  type UgLogFinding,
  type ScenarioRule,
  type UgLogHealth,
  type UgLogSession,
  type UgLogSessionSummary,
} from '@/api/pbxLog'
import { triggerBlobDownload } from '@/utils/format'

const message = useMessage()
const loading = ref(false)
const detailLoading = ref(false)
const health = ref<UgLogHealth | null>(null)
const sessions = ref<UgLogSession[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const drawerVisible = ref(false)
const current = ref<UgLogSession | null>(null)
const summary = ref<UgLogSessionSummary | null>(null)
const events = ref<UgLogEvent[]>([])
const rules = ref<ScenarioRule[]>([])
const selectedRule = ref<string | null>(null)
const eventFilter = reactive({
  keyword: '', call_key: '', call_id: '', uuid: '', line_no: '', cic: '', regex: '',
})

const filters = reactive({ execution_id: '', case_code: '', status: null as string | null })
const statusOptions = [
  { label: '采集中', value: 'capturing' },
  { label: '已完成', value: 'finalized' },
  { label: '部分', value: 'partial' },
  { label: '阻塞', value: 'blocked' },
  { label: '失败', value: 'failed' },
]

const pagination = computed(() => ({
  page: page.value,
  pageSize,
  itemCount: total.value,
  showSizePicker: false,
}))

const drawerWidth = computed(() => (window.innerWidth < 1100 ? '92%' : '76%'))
const ruleOptions = computed(() => rules.value.map(rule => ({
  label: `${rule.name} (${rule.category})`, value: rule.id,
})))
const filteredEvents = computed(() => {
  const keyword = eventFilter.keyword.trim().toLowerCase()
  if (!keyword) return events.value
  return events.value.filter(item =>
    `${item.line} ${item.caller || ''} ${item.callee || ''} ${item.call_key || ''}`
      .toLowerCase()
      .includes(keyword),
  )
})

const STATUS_LABELS: Record<string, string> = Object.fromEntries(
  statusOptions.map((option) => [option.value, option.label]),
)

function statusLabel(status?: string | null) {
  return status ? (STATUS_LABELS[status] || status) : '-'
}

function statusType(status?: string | null) {
  if (status === 'finalized') return 'success'
  if (status === 'capturing') return 'info'
  if (status === 'failed' || status === 'blocked') return 'error'
  return 'warning'
}

function formatTime(value?: string | null) {
  if (!value) return '-'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

const columns: DataTableColumns<UgLogSession> = [
  { title: '会话', key: 'session_key', width: 190, ellipsis: { tooltip: true } },
  { title: '执行', key: 'execution_id', width: 80 },
  { title: '用例', key: 'case_code', width: 150, ellipsis: { tooltip: true } },
  {
    title: '状态', key: 'status', width: 100,
    render: row => h(NTag, { size: 'small', type: statusType(row.status), bordered: false }, { default: () => statusLabel(row.status) }),
  },
  {
    title: '事件/结论', key: 'event_count', width: 110,
    render: row => `${row.event_count} / ${row.finding_count}`,
  },
  {
    title: '板位', key: 'boards', width: 170, ellipsis: { tooltip: true },
    render: row => (row.boards || []).join(', ') || '-',
  },
  { title: '开始时间', key: 'started_at', width: 170, render: row => formatTime(row.started_at) },
  {
    title: '操作', key: 'actions', width: 110,
    render: row => h(NButton, { size: 'small', quaternary: true, onClick: () => openSession(row) }, { default: () => '查看' }),
  },
]

const findingColumns: DataTableColumns<UgLogFinding> = [
  {
    title: '结论', key: 'verdict', width: 110,
    render: row => h(NTag, {
      size: 'small',
      bordered: false,
      type: row.verdict === 'OK' ? 'success' : row.verdict === 'FAIL' ? 'error' : 'warning',
    }, { default: () => row.verdict }),
  },
  { title: '规则', key: 'rule_id', width: 210, ellipsis: { tooltip: true } },
  { title: '说明', key: 'message', minWidth: 220, ellipsis: { tooltip: true } },
  { title: 'call_key', key: 'call_key', width: 220, ellipsis: { tooltip: true } },
]

const eventColumns: DataTableColumns<UgLogEvent> = [
  { title: '#', key: 'seq', width: 60 },
  {
    title: '时间', key: 'ts', width: 170,
    render: row => formatTime(row.ts),
  },
  { title: '板位', key: 'board', width: 100 },
  { title: '协议', key: 'protocol', width: 80 },
  { title: '消息', key: 'message', width: 110 },
  { title: '原文', key: 'line', minWidth: 420, ellipsis: { tooltip: true } },
]

async function loadHealth() {
  try {
    const [healthResult, rulesResult] = await Promise.all([
      pbxLogApi.health(), pbxLogApi.rules(),
    ])
    health.value = healthResult
    rules.value = rulesResult.rules
  } catch {
    health.value = null
  }
}

function applyRule(ruleId: string | null) {
  const rule = rules.value.find(item => item.id === ruleId)
  eventFilter.regex = rule?.regex || ''
}

async function loadSessions() {
  if (loading.value) return
  loading.value = true
  try {
    const params: Record<string, unknown> = { page: page.value, page_size: pageSize }
    if (filters.execution_id.trim()) params.execution_id = Number(filters.execution_id.trim())
    if (filters.case_code.trim()) params.case_code = filters.case_code.trim()
    if (filters.status) params.status = filters.status
    const result = await pbxLogApi.sessions(params)
    sessions.value = result.items
    total.value = result.total
  } catch (error: any) {
    message.error('加载 PBX 日志会话失败: ' + (error?.response?.data?.detail || error.message))
  } finally {
    loading.value = false
  }
}

async function onPage(next: number) {
  page.value = next
  await loadSessions()
}

async function openSession(row: UgLogSession) {
  current.value = row
  drawerVisible.value = true
  summary.value = null
  events.value = []
  eventFilter.keyword = ''
  eventFilter.call_key = ''
  eventFilter.call_id = ''
  eventFilter.uuid = ''
  eventFilter.line_no = ''
  eventFilter.cic = ''
  eventFilter.regex = ''
  selectedRule.value = null
  detailLoading.value = true
  try {
    const [detail, eventPage] = await Promise.all([
      pbxLogApi.session(row.session_key),
      pbxLogApi.events(row.session_key, { page: 1, page_size: 1000 }),
    ])
    summary.value = detail
    events.value = eventPage.items
  } catch (error: any) {
    message.error('加载会话详情失败: ' + (error?.response?.data?.detail || error.message))
  } finally {
    detailLoading.value = false
  }
}

async function loadEvents() {
  if (!current.value) return
  detailLoading.value = true
  try {
    const params: Record<string, unknown> = { page: 1, page_size: 1000 }
    if (eventFilter.call_key.trim()) params.call_key = eventFilter.call_key.trim()
    if (eventFilter.call_id.trim()) params.call_id = eventFilter.call_id.trim()
    if (eventFilter.uuid.trim()) params.uuid = eventFilter.uuid.trim()
    if (eventFilter.line_no.trim()) params.line_no = eventFilter.line_no.trim()
    if (eventFilter.cic.trim()) params.cic = eventFilter.cic.trim()
    if (eventFilter.regex.trim()) params.regex = eventFilter.regex.trim()
    const result = await pbxLogApi.events(current.value.session_key, params)
    events.value = result.items
  } catch (error: any) {
    message.error('加载日志事件失败: ' + (error?.response?.data?.detail || error.message))
  } finally {
    detailLoading.value = false
  }
}

async function downloadEvidence() {
  if (!current.value) return
  try {
    const blob = await pbxLogApi.exportSession(current.value.session_key)
    triggerBlobDownload(blob, `pbx-log-${current.value.session_key}.jsonl.gz`)
  } catch (error: any) {
    message.error('下载证据失败: ' + (error?.response?.data?.detail || error.message))
  }
}

async function refreshAll() {
  await Promise.all([loadHealth(), loadSessions()])
}

onMounted(refreshAll)
</script>

<style scoped>
.pbx-logs {
  padding: 4px;
}
.mt-3 {
  margin-top: 12px;
}
.mb-2 {
  margin-bottom: 8px;
}
.mb-3 {
  margin-bottom: 12px;
}
.text-sm {
  font-size: 13px;
}
</style>
