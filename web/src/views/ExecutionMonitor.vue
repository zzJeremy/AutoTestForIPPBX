<template>
  <div class="execution-monitor">
    <!-- 任务列表视图 -->
    <template v-if="view === 'list'">
      <n-page-header title="执行监控" subtitle="测试任务列表">
        <template #extra>
          <n-space>
            <n-button @click="loadExecutions">
              <template #icon><n-icon><Refresh /></n-icon></template>
              刷新
            </n-button>
          </n-space>
        </template>
      </n-page-header>

      <!-- 筛选栏 -->
      <n-card class="mt-3">
        <n-space wrap>
          <n-input
            v-model:value="filters.keyword"
            placeholder="搜索批次号..."
            clearable
            style="width: 280px"
            @keyup.enter="handleSearch"
          >
            <template #prefix><n-icon><Search /></n-icon></template>
          </n-input>
          <n-select
            v-model:value="filters.status"
            :options="statusOptions"
            placeholder="状态"
            clearable
            style="width: 140px"
          />
          <n-button type="primary" @click="handleSearch">查询</n-button>
          <n-button @click="resetFilters">重置</n-button>
        </n-space>
      </n-card>

      <!-- 任务表格 -->
      <n-card class="mt-2">
        <template #header>
          <n-space align="center" justify="space-between" style="width: 100%">
            <span>任务列表</span>
            <n-tag :bordered="false" type="info" size="small">共 {{ pagination.itemCount }} 条</n-tag>
          </n-space>
        </template>
        <n-data-table
          :columns="columns"
          :data="executions"
          :pagination="pagination"
          :row-key="(row: Execution) => row.id"
          :loading="loading"
        />
      </n-card>
    </template>

    <!-- 任务详情视图 -->
    <template v-else>
      <n-page-header :title="`执行监控 — ${currentBatch}`" subtitle="实时监控测试执行" @back="backToList">
        <template #extra>
          <n-space align="center">
            <n-tag :type="batchTagType" size="small">{{ currentBatch }}</n-tag>
            <n-tag :type="statusTagType" size="small">{{ statusLabel }}</n-tag>
            <n-tag v-if="executionDeviceLabel" type="info" size="small" class="device-tag" :title="`执行设备：${executionDeviceLabel}`">
              执行设备：{{ executionDeviceLabel }}
            </n-tag>
            <n-button size="small" @click="refreshStatus">刷新</n-button>
            <n-button size="small" quaternary @click="backToList">返回列表</n-button>
          </n-space>
        </template>
      </n-page-header>

      <stat-cards :cards="summaryCards" :cols="5" class="mt-3" />

      <!-- 进度条 -->
      <n-card class="mt-3">
        <div class="flex items-center gap-2 mb-2">
          <span class="font-bold">执行进度</span>
          <n-tag type="info" size="small">{{ progress.toFixed(1) }}%</n-tag>
          <n-spin v-if="isRunning" size="small" />
        </div>
        <n-progress :percentage="progress" :status="progressStatus" />
        <div class="text-secondary text-sm mt-1">
          当前: {{ currentCase || '—' }} | 剩余: {{ remaining }} 个
        </div>
      </n-card>

      <n-grid :cols="1" :x-gap="16" class="mt-3">
        <!-- 步骤明细（表格形式，便于多用例横向对比） -->
        <n-gi>
          <n-card>
            <template #header>
              <n-space align="center" justify="space-between" style="width: 100%">
                <span>步骤明细</span>
                <n-tag :bordered="false" size="small" type="info">
                  共 {{ resultPagination.itemCount }} 条
                </n-tag>
              </n-space>
            </template>
            <!-- 筛选栏：状态 + 用例编号 + 用例名称 + 模块 -->
            <n-space wrap size="small" class="mb-2">
              <n-select
                v-model:value="resultFilter"
                :options="resultFilterOptions"
                size="small"
                style="width: 130px"
                placeholder="状态"
                clearable
              />
              <n-input
                v-model:value="caseIdFilter"
                size="small"
                placeholder="用例编号（精确）"
                style="width: 180px"
                clearable
                @keyup.enter="applyResultFilters"
              />
              <n-input
                v-model:value="caseNameFilter"
                size="small"
                placeholder="用例名称（模糊）"
                style="width: 220px"
                clearable
                @keyup.enter="applyResultFilters"
              />
              <n-select
                v-model:value="moduleFilter"
                :options="moduleOptions"
                size="small"
                style="width: 160px"
                placeholder="模块"
                clearable
                filterable
              />
            </n-space>
            <n-data-table
              :columns="resultColumns"
              :data="results"
              :row-key="(row: TestResultItem) => row.id"
              :pagination="resultPagination"
              :remote="true"
              :loading="resultLoading"
              :scroll-x="1100"
              size="small"
              :empty="() => h(NEmpty, { description: '暂无结果' })"
            />
          </n-card>
        </n-gi>

        <!-- 实时日志 -->
        <n-gi>
          <n-card title="实时日志（WebSocket）">
            <template #header-extra>
              <n-tag :type="wsConnected ? 'success' : 'default'" size="small">
                {{ wsConnected ? '已连接' : '未连接' }}
              </n-tag>
            </template>
            <n-log :rows="12" :log="logs" />
          </n-card>
        </n-gi>
      </n-grid>

      <n-card class="mt-3">
        <n-space>
          <n-button v-if="stats.status === 'running'" :loading="controlling" :disabled="controlling" @click="handleControl('pause')">暂停</n-button>
          <n-button v-else-if="stats.status === 'paused'" :loading="controlling" :disabled="controlling" @click="handleControl('resume')">继续</n-button>
          <n-button :disabled="!isRunning" @click="handleStop">停止执行</n-button>
          <n-button
            type="warning"
            :loading="retryingFailed"
            :disabled="isRunning || retryableFailedCount === 0"
            @click="handleRetryFailed"
          >
            重试失败项（{{ retryableFailedCount }}）
          </n-button>
          <n-button :disabled="isRunning" @click="handleRetry">重新执行</n-button>
          <n-button :disabled="isRunning" @click="handleViewReport">查看报告</n-button>
        </n-space>
      </n-card>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted, h, reactive } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NPageHeader, NGrid, NGi, NCard, NProgress,
  NTag, NSpace, NLog, NSpin, NButton, NEmpty,
  NDataTable, NInput, NSelect, NIcon, useMessage, useDialog
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { Refresh, Search } from '@vicons/ionicons5'
import { testApi } from '@/api/client'
import StatCards from '@/components/StatCards.vue'
import {
  type Execution,
  type ExecutionStatusResponse,
  type ExecutionListParams,
  type TestResultItem,
  type RetryResponseData,
  type ExecutionControlAction,
  canRetryExecutionResult,
  getExecutionControlErrorMessage,
  getExecutionControlSuccessMessage,
  getExecutionDeviceDisplayLabel,
  EXECUTION_STATUS_OPTIONS,
  EXECUTION_STATUS_TAG_TYPE,
  EXECUTION_STATUS_LABEL,
} from '@/types/execution'
import { moduleOptions } from '@/constants/caseOptions'
import { buildExecutionWsUrl, getToken, isWsAuthCloseCode, redirectToLogin } from '@/utils/auth'
import { usePagedList } from '@/composables/usePagedList'
import {
  RESULT_FILTER_OPTIONS_WITH_INCONCLUSIVE,
  buildResultColumns,
  buildResultQueryParams,
} from '@/utils/executionResults'
import {
  createCoalescer,
  progressSignature,
  resolveResultPage,
} from '@/utils/executionLive'
import { formatDateTime, formatDurationSeconds } from '@/utils/format'

const route = useRoute()
const router = useRouter()
const message = useMessage()
const dialog = useDialog()

// ==================== 视图切换状态 ====================
const view = ref<'list' | 'detail'>('list')
const currentBatch = ref<string>('')
const executionId = ref<number | null>(null)

// ==================== 列表视图状态 ====================
const loading = ref(false)
const executions = ref<Execution[]>([])
const filters = reactive({
  keyword: '',
  status: null as string | null,
})
const statusOptions = EXECUTION_STATUS_OPTIONS.filter(o => o.value !== '').map(o => ({ label: o.label, value: o.value }))

const pagination = usePagedList(() => {
  void loadExecutions()
})

// ==================== 详情视图状态 ====================
const stats = ref<ExecutionStatusResponse>({
  batch_id: '',
  status: 'unknown',
  progress: 0,
  current_case: null,
  passed: 0,
  failed: 0,
  errors: 0,
  skipped: 0,
  total: 0,
})
const results = ref<TestResultItem[]>([])
const resultLoading = ref(false)
const logs = ref('')
const wsConnected = ref(false)
const retrying = ref(false)
const retryingFailed = ref(false)
const retryingResultId = ref<number | null>(null)
const controlling = ref(false)

let ws: WebSocket | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null
let lastResultsSignature = ''
let lastResultsLoadedAt = 0
let resultsLoaded = false
let lastStatusPollAt = 0

const RESULT_REFRESH_INTERVAL_MS = 5000
const WS_POLL_INTERVAL_MS = 5000

// WebSocket 高频事件合并为一次刷新，避免每条事件都触发 status+results 两次 HTTP
const liveRefresh = createCoalescer(async () => {
  await refreshStatus()
  await loadResults()
}, 400)

// ==================== 计算属性 ====================
const isRunning = computed(() => {
  const s = stats.value.status
  return s === 'pending' || s === 'running'
})

const progress = computed(() => Number(stats.value.progress) || 0)

const remaining = computed(() => {
  const completed = stats.value.passed + stats.value.failed + stats.value.errors + stats.value.skipped
  return Math.max(0, stats.value.total - completed)
})

// 失败/错误/超时用例数（后端 only_failed 只重试这些终态）
const retryableFailedCount = computed(() => (stats.value.failed || 0) + (stats.value.errors || 0))

const currentCase = computed(() => stats.value.current_case || '')

const progressStatus = computed<'success' | 'warning' | 'error' | 'info'>(() => {
  if (stats.value.status === 'passed') return 'success'
  if (stats.value.status === 'failed' || stats.value.status === 'error') return 'error'
  if (stats.value.failed > 0 || stats.value.errors > 0) return 'warning'
  return 'info'
})

const batchTagType = computed(() => (currentBatch.value ? 'info' : 'default'))
const statusTagType = computed<'success' | 'warning' | 'error' | 'info' | 'default'>(() => {
  return EXECUTION_STATUS_TAG_TYPE[stats.value.status] || 'default'
})
const statusLabel = computed(() => EXECUTION_STATUS_LABEL[stats.value.status] || stats.value.status)
const executionDeviceLabel = computed(() => getExecutionDeviceDisplayLabel(route.query))

const summaryCards = computed(() => [
  { label: '总用例', value: stats.value.total },
  { label: '通过', value: stats.value.passed, mark: '✓', markClass: 'text-success' },
  { label: '失败', value: stats.value.failed, mark: '✗', markClass: 'text-error' },
  { label: '错误', value: stats.value.errors || 0, mark: '!', markClass: 'text-warning' },
  // 跳过：未激活用例、SipManager 不可用等，原因见下方结果表
  { label: '跳过', value: stats.value.skipped || 0 },
])

// ==================== 表格列定义 ====================
const retryingRowId = ref<number | null>(null)

const columns: DataTableColumns<Execution> = [
  {
    title: '批次号',
    key: 'batch_id',
    width: 220,
    ellipsis: { tooltip: true },
    render: (row) => h('span', { class: 'mono' }, row.batch_id)
  },
  {
    title: '状态',
    key: 'status',
    width: 90,
    render: (row) => {
      const tagType = EXECUTION_STATUS_TAG_TYPE[row.status] || 'default'
      const label = EXECUTION_STATUS_LABEL[row.status] || row.status
      return h(NTag, { size: 'small', type: tagType, bordered: false }, { default: () => label })
    }
  },
  {
    title: '触发方式',
    key: 'trigger_type',
    width: 90,
    render: (row) => row.trigger_type || '—'
  },
  {
    title: '触发人',
    key: 'triggered_by',
    width: 90,
    render: (row) => row.triggered_by || '—'
  },
  {
    title: '用例数',
    key: 'total_cases',
    width: 70,
    render: (row) => row.total_cases ?? 0
  },
  {
    title: '通过',
    key: 'passed_count',
    width: 70,
    render: (row) => h('span', { class: 'text-success' }, String(row.passed_count ?? 0))
  },
  {
    title: '失败',
    key: 'failed_count',
    width: 70,
    render: (row) => h('span', { class: 'text-error' }, String(row.failed_count ?? 0))
  },
  {
    title: '错误',
    key: 'error_count',
    width: 70,
    render: (row) => h('span', { class: 'text-warning' }, String(row.error_count ?? 0))
  },
  {
    title: '跳过',
    key: 'skipped_count',
    width: 70,
    render: (row) => h('span', { class: 'text-secondary' }, String(row.skipped_count ?? 0))
  },
  {
    title: '开始时间',
    key: 'start_time',
    width: 160,
    render: (row) => formatDateTime(row.start_time)
  },
  {
    title: '耗时',
    key: 'duration',
    width: 90,
    render: (row) => formatDurationSeconds(row.duration)
  },
  {
    title: '操作',
    key: 'actions',
    width: 250,
    fixed: 'right',
    render: (row) => {
      return h(NSpace, { size: 'small' }, {
        default: () => [
          h(NButton, {
            size: 'small',
            type: 'info',
            onClick: () => openDetail(row)
          }, { default: () => '任务详情' }),
          h(NButton, {
            size: 'small',
            type: 'warning',
            loading: retryingRowId.value === row.id,
            disabled: row.status === 'running' || row.status === 'pending',
            onClick: () => handleRetryRow(row)
          }, { default: () => '重新执行' }),
          h(NButton, {
            size: 'small',
            type: 'error',
            disabled: row.status === 'running' || row.status === 'pending',
            onClick: () => handleDeleteRow(row)
          }, { default: () => '删除' })
        ]
      })
    }
  },
]

// ==================== 步骤明细表格列定义 ====================
const resultFilter = ref<string | null>(null)
const resultFilterOptions = RESULT_FILTER_OPTIONS_WITH_INCONCLUSIVE
const caseIdFilter = ref<string | null>(null)
const caseNameFilter = ref<string | null>(null)
const moduleFilter = ref<string | null>(null)

// 服务端分页 + 服务端过滤（不再拉取全量结果）
const resultPagination = reactive({
  page: 1,
  pageSize: 20,
  itemCount: 0,
  showSizePicker: true,
  pageSizes: [10, 20, 50, 100],
  onChange: (page: number) => {
    resultPagination.page = page
    void loadResults(true)
  },
  onUpdatePageSize: (pageSize: number) => {
    resultPagination.pageSize = pageSize
    resultPagination.page = 1
    void loadResults(true)
  },
})

let resultFilterTimer: ReturnType<typeof setTimeout> | null = null
let resultsRequestSeq = 0

function applyResultFilters() {
  if (resultFilterTimer) {
    clearTimeout(resultFilterTimer)
    resultFilterTimer = null
  }
  resultPagination.page = 1
  void loadResults(true)
}

function scheduleResultFilterReload() {
  if (resultFilterTimer) clearTimeout(resultFilterTimer)
  resultFilterTimer = setTimeout(() => {
    resultFilterTimer = null
    applyResultFilters()
  }, 300)
}

watch([resultFilter, caseIdFilter, caseNameFilter, moduleFilter], () => {
  scheduleResultFilterReload()
})

const resultColumns: DataTableColumns<TestResultItem> = buildResultColumns({
  retry: (row) => h(NButton, {
    size: 'small',
    loading: retryingResultId.value === row.id,
    disabled: retryingResultId.value !== null,
    onClick: () => handleRetryResult(row),
  }, { default: () => '重试此用例' }),
})

// ==================== 列表相关方法 ====================
async function loadExecutions() {
  loading.value = true
  try {
    const params: ExecutionListParams = {
      page: pagination.page,
      page_size: pagination.pageSize,
    }
    if (filters.keyword) params.keyword = filters.keyword
    if (filters.status) params.status = filters.status

    const resp = await testApi.list(params)
    if (resp.success) {
      executions.value = resp.data.items
      pagination.itemCount = resp.data.total
    } else {
      message.error(resp.message || '加载任务列表失败')
    }
  } catch (e: any) {
    console.error('Failed to load executions:', e)
    message.error('加载任务列表失败: ' + (e.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

function handleSearch() {
  pagination.page = 1
  loadExecutions()
}

function resetFilters() {
  filters.keyword = ''
  filters.status = null
  pagination.page = 1
  loadExecutions()
}

function openDetail(row: Execution) {
  currentBatch.value = row.batch_id
  executionId.value = row.id
  view.value = 'detail'
  router.replace({ query: { batch_id: row.batch_id } })
  initDetail()
}

async function retryBatch(
  batchId: string,
  setLoading: (value: boolean) => void,
  after?: () => void,
) {
  setLoading(true)
  try {
    const resp: any = await testApi.retry(batchId)
    if (!resp.success) {
      message.error('重新执行失败')
      return
    }
    const data = resp.data as RetryResponseData
    message.success(`已提交重试，新批次号：${data.batch_id}`)
    stopPolling()
    closeWs()
    currentBatch.value = data.batch_id
    executionId.value = data.execution_id
    view.value = 'detail'
    router.replace({ query: { batch_id: data.batch_id } })
    initDetail()
    after?.()
  } catch (e: any) {
    message.error('重新执行失败: ' + (e.message || '未知错误'))
  } finally {
    setLoading(false)
  }
}

async function handleRetryRow(row: Execution) {
  dialog.warning({
    title: '确认重新执行',
    content: `确定要重新执行批次 "${row.batch_id}" 的 ${row.total_cases ?? 0} 个用例吗？将创建新批次。`,
    positiveText: '重新执行',
    negativeText: '取消',
    onPositiveClick: () => retryBatch(row.batch_id, (value) => { retryingRowId.value = value ? row.id : null }, loadExecutions),
  })
}

async function handleDeleteRow(row: Execution) {
  dialog.warning({
    title: '确认删除',
    content: `确定要删除批次 "${row.batch_id}" 吗？关联的执行结果将一并删除，且不可恢复。`,
    positiveText: '删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        const resp: any = await testApi.delete(row.batch_id)
        if (resp.success) {
          message.success(`批次 ${row.batch_id} 已删除`)
          loadExecutions()
        } else {
          message.error('删除失败')
        }
      } catch (e: any) {
        const detail = e?.response?.data?.detail || e.message || '未知错误'
        message.error('删除失败: ' + detail)
      }
    }
  })
}

// ==================== 详情视图相关方法 ====================
function initDetail() {
  // 重置详情视图状态
  stopPolling()
  closeWs()
  liveRefresh.cancel()
  stats.value = {
    batch_id: currentBatch.value,
    status: 'unknown',
    progress: 0,
    current_case: null,
    passed: 0,
    failed: 0,
    errors: 0,
    skipped: 0,
    total: 0,
  }
  results.value = []
  resultPagination.page = 1
  resultPagination.itemCount = 0
  logs.value = ''
  lastResultsSignature = ''
  lastResultsLoadedAt = 0
  resultsLoaded = false
  lastStatusPollAt = 0
  if (executionId.value === null) {
    resolveExecutionId()
  }
  refreshStatus().finally(() => loadResults(true))
  startPolling()
  connectWs()
}

function backToList() {
  view.value = 'list'
  stopPolling()
  closeWs()
  currentBatch.value = ''
  executionId.value = null
  router.replace({ query: {} })
  loadExecutions()
}

function appendLog(line: string) {
  const ts = new Date().toLocaleTimeString()
  logs.value = logs.value ? `${logs.value}\n[${ts}] ${line}` : `[${ts}] ${line}`
}

async function refreshStatus() {
  if (!currentBatch.value) return
  try {
    const resp = await testApi.status(currentBatch.value)
    if (resp && resp.batch_id) {
      lastStatusPollAt = Date.now()
      // 状态接口不带 current_case；保留 WebSocket 进度事件给出的当前用例
      stats.value = {
        ...resp,
        current_case: resp.current_case ?? stats.value.current_case,
      }
      if (executionId.value === null) {
        await resolveExecutionId()
      }
    }
  } catch (e) {
    appendLog(`状态查询失败: ${(e as any)?.message || e}`)
  }
}

async function loadResults(force = false) {
  const execId = executionId.value
  if (execId === null) return
  const signature = progressSignature(stats.value)
  const intervalElapsed = Date.now() - lastResultsLoadedAt >= RESULT_REFRESH_INTERVAL_MS
  // 进度签名未变且运行中尚未到刷新间隔时跳过，避免每条 WS 事件重复拉当前页
  if (
    !force
    && resultsLoaded
    && signature === lastResultsSignature
    && !(isRunning.value && intervalElapsed)
  ) {
    return
  }
  const page = resultPagination.page
  const pageSize = resultPagination.pageSize
  const seq = ++resultsRequestSeq
  resultLoading.value = true
  try {
    const resp = await testApi.results(
      execId,
      buildResultQueryParams(
        {
          status: resultFilter.value,
          caseId: caseIdFilter.value,
          caseName: caseNameFilter.value,
          module: moduleFilter.value,
        },
        page,
        pageSize,
      ),
    )
    if (seq !== resultsRequestSeq) return
    if (resp.success && resp.data) {
      results.value = resp.data.items || []
      resultPagination.itemCount = Number(resp.data.total) || 0
      // 当前页超出总页数时回到最后一页重拉
      if (results.value.length === 0 && resultPagination.itemCount > 0 && page > 1) {
        const target = resolveResultPage(page, pageSize, resultPagination.itemCount)
        if (target !== page) {
          resultPagination.page = target
          await loadResults(true)
          return
        }
      }
    }
    lastResultsSignature = signature
    lastResultsLoadedAt = Date.now()
    resultsLoaded = true
  } catch {
    // 静默保留上一次结果
  } finally {
    if (seq === resultsRequestSeq) resultLoading.value = false
  }
}

async function resolveExecutionId() {
  try {
    const resp = await testApi.list({ page: 1, page_size: 50, keyword: currentBatch.value })
    if (resp.success) {
      const items = resp.data?.items || []
      const match = items.find((it) => it.batch_id === currentBatch.value)
      if (match) {
        executionId.value = match.id
        await loadResults(true)
      }
    }
  } catch {
    // ignore
  }
}

function startPolling() {
  if (pollTimer) return
  pollTimer = setInterval(async () => {
    if (typeof document !== 'undefined' && document.hidden) return
    // WS 已连接时只做低频兜底轮询，实时性由合并后的 WS 事件刷新保证
    if (wsConnected.value && Date.now() - lastStatusPollAt < WS_POLL_INTERVAL_MS) return
    await refreshStatus()
    await loadResults()
    if (!isRunning.value) {
      appendLog(`批次结束：${stats.value.status}`)
      stopPolling()
    }
  }, 2000)
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  liveRefresh.cancel()
}

function connectWs() {
  if (!currentBatch.value) return
  if (ws && ws.readyState === WebSocket.OPEN) return

  const token = getToken()
  const url = buildExecutionWsUrl(currentBatch.value, token)
  if (!url) {
    appendLog('WebSocket 未连接：缺少登录令牌，请重新登录')
    redirectToLogin()
    return
  }

  ws = new WebSocket(url)
  ws.onopen = () => {
    wsConnected.value = true
    appendLog('WebSocket 已连接')
  }
  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data)
      handleWsMessage(msg)
    } catch {
      appendLog(event.data)
    }
  }
  ws.onclose = (event) => {
    wsConnected.value = false
    if (isWsAuthCloseCode(event.code)) {
      appendLog('WebSocket 认证失败：登录令牌无效或已过期，请重新登录')
      redirectToLogin()
    } else {
      appendLog('WebSocket 已断开')
    }
  }
  ws.onerror = () => {
    appendLog('WebSocket 错误')
  }
}

function closeWs() {
  if (ws) {
    ws.close()
    ws = null
  }
  wsConnected.value = false
}

function handleWsMessage(msg: any) {
  if (msg.type === 'connected') return
  if (msg.type === 'ping') return

  // 连接建立后服务端推送的当前执行快照（解决刷新/重连后无历史状态可见）
  if (msg.type === 'current_status') {
    if (msg.found === false) {
      appendLog(`未找到批次 ${currentBatch.value} 的执行记录`)
      return
    }
    // 直接用快照更新 stats，避免等待下一轮轮询
    stats.value = {
      batch_id: msg.batch_id || currentBatch.value,
      status: msg.status || 'unknown',
      progress: Number(msg.progress) || 0,
      current_case: stats.value.current_case,
      passed: msg.passed || 0,
      failed: msg.failed || 0,
      errors: msg.errors || 0,
      skipped: msg.skipped || 0,
      total: msg.total || 0,
    }
    lastStatusPollAt = Date.now()
    appendLog(`已同步当前状态：${msg.status} (${msg.passed || 0}/${msg.total || 0})`)
    loadResults(true)
    return
  }
  if (msg.type === 'current_status_error') {
    appendLog(`当前状态同步失败: ${msg.message || '未知错误'}`)
    return
  }

  if (msg.type === 'log' || msg.type === 'operation_log') {
    const level = msg.level || 'INFO'
    const detail = msg.message || msg.detail || msg.msg || ''
    const step = msg.step_name ? `[${msg.step_name}] ` : ''
    appendLog(`[${level}] ${step}${detail}`)
    liveRefresh.schedule()
    return
  }

  const status = msg.status || msg.type
  const caseName = msg.test_case_name || ''
  const stepName = msg.current_step_name || ''
  if (caseName || stepName) {
    const label = [caseName, stepName ? `· ${stepName}` : ''].filter(Boolean).join('')
    stats.value = { ...stats.value, current_case: label }
  }
  if (caseName) {
    appendLog(`${caseName} → ${status}`)
  } else if (status) {
    appendLog(`事件: ${status}`)
  }

  liveRefresh.schedule()
}

async function handleControl(action: ExecutionControlAction) {
  if (!currentBatch.value || controlling.value) return
  controlling.value = true
  try {
    const resp = action === 'pause'
      ? await testApi.pause(currentBatch.value)
      : await testApi.resume(currentBatch.value)
    if (resp.success) {
      message.success(getExecutionControlSuccessMessage(action, resp.data.changed))
      await refreshStatus()
    } else {
      message.error(resp.message || `${action === 'pause' ? '暂停' : '继续'}失败`)
    }
  } catch (e) {
    message.error(getExecutionControlErrorMessage(e, action))
  } finally {
    controlling.value = false
  }
}

async function handleRetryResult(row: TestResultItem) {
  if (!currentBatch.value || !canRetryExecutionResult(row) || retryingResultId.value !== null) return
  dialog.warning({
    title: '确认重试此用例',
    content: `确定只重试用例 "${row.case_id || `#${row.test_case_id}`}" 吗？将创建新批次。`,
    positiveText: '重试',
    negativeText: '取消',
    onPositiveClick: async () => {
      retryingResultId.value = row.id
      try {
        const resp = await testApi.retry(currentBatch.value, row.test_case_id)
        if (resp.success) {
          const data = resp.data
          message.success(`已提交单用例重试，新批次号：${data.batch_id}`)
          stopPolling()
          closeWs()
          currentBatch.value = data.batch_id
          executionId.value = data.execution_id
          router.replace({ query: { batch_id: data.batch_id } })
          initDetail()
        } else {
          message.error(resp.message || '单用例重试失败')
        }
      } catch (e: any) {
        message.error('单用例重试失败: ' + (e?.response?.data?.detail || e.message || '未知错误'))
      } finally {
        retryingResultId.value = null
      }
    }
  })
}

async function handleStop() {
  if (!currentBatch.value) return
  try {
    await testApi.stop(currentBatch.value)
    appendLog('已请求停止')
    await refreshStatus()
  } catch (e) {
    appendLog(`停止失败: ${(e as any)?.message || e}`)
  }
}

async function handleRetry() {
  if (!currentBatch.value || retrying.value) return
  dialog.warning({
    title: '确认重新执行',
    content: `确定要重新执行当前批次 "${currentBatch.value}" 吗？将创建新批次。`,
    positiveText: '重新执行',
    negativeText: '取消',
    onPositiveClick: () => retryBatch(currentBatch.value, (value) => { retrying.value = value }),
  })
}

async function handleRetryFailed() {
  if (!currentBatch.value || retryingFailed.value || retryableFailedCount.value === 0) return
  const batchId = currentBatch.value
  const count = retryableFailedCount.value
  dialog.warning({
    title: '重试失败用例',
    content: `确定只重试当前批次 "${batchId}" 中最新结果为失败/错误/超时的 ${count} 条用例吗？将创建新批次。`,
    positiveText: '重试失败项',
    negativeText: '取消',
    onPositiveClick: async () => {
      retryingFailed.value = true
      try {
        const resp = await testApi.retryFailed(batchId)
        if (resp.success) {
          const data = resp.data
          message.success(`已提交失败项重试（${data.total_cases ?? 0} 条），新批次号：${data.batch_id}`)
          stopPolling()
          closeWs()
          currentBatch.value = data.batch_id
          executionId.value = data.execution_id
          router.replace({ query: { batch_id: data.batch_id } })
          initDetail()
        } else {
          message.error(resp.message || '重试失败用例失败')
        }
      } catch (e: any) {
        message.error('重试失败用例失败: ' + (e?.response?.data?.detail || e.message || '未知错误'))
      } finally {
        retryingFailed.value = false
      }
    },
  })
}

function handleViewReport() {
  if (executionId.value !== null) {
    router.push({ name: 'reports', query: { execution_id: executionId.value } })
  }
}

// ==================== 工具函数 ====================

// ==================== 生命周期 ====================
onMounted(async () => {
  const qBatch = route.query.batch_id
  const qExec = route.query.execution_id
  if (qBatch && typeof qBatch === 'string') {
    currentBatch.value = qBatch
    view.value = 'detail'
    initDetail()
    return
  }
  if (qExec && typeof qExec === 'string') {
    const eid = Number(qExec)
    if (!Number.isNaN(eid)) {
      executionId.value = eid
      try {
        const resp: any = await testApi.detail(eid, { include_results: false })
        if (resp.success) {
          currentBatch.value = resp.data?.execution?.batch_id || ''
          if (currentBatch.value) {
            view.value = 'detail'
            initDetail()
            return
          }
        }
      } catch (e) {
        console.warn('Failed to resolve execution by id:', e)
      }
    }
  }
  // 默认列表视图
  await loadExecutions()
})

onUnmounted(() => {
  stopPolling()
  closeWs()
  if (resultFilterTimer) {
    clearTimeout(resultFilterTimer)
    resultFilterTimer = null
  }
})
</script>

<style scoped>
.mt-2 { margin-top: 8px; }
.mt-3 { margin-top: 12px; }
.mb-2 { margin-bottom: 8px; }
.text-success { color: #18a058; }
.text-error { color: #d03050; }
.text-warning { color: #f0a020; }
.mono { font-family: 'Cascadia Code', 'Consolas', monospace; }
.device-tag { max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
