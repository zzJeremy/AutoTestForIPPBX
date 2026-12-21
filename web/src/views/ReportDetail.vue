<template>
  <div class="report-detail">
    <!-- 单次执行详情视图 -->
    <template v-if="executionId">
      <n-page-header title="执行报告" subtitle="查看单次执行详情" @back="clearExecutionId">
        <template #extra>
          <n-space>
            <n-button :loading="evidenceLoading" @click="openEvidence">判据证据</n-button>
            <n-select
              v-model:value="exportFormat"
              :options="exportFormatOptions"
              :disabled="exporting"
              style="width: 100px"
            />
            <n-button type="primary" :loading="exporting" :disabled="exporting" @click="handleExport">
              <template #icon><n-icon><Download /></n-icon></template>
              导出报告
            </n-button>
          </n-space>
        </template>
      </n-page-header>

      <n-modal
        v-model:show="evidenceVisible"
        preset="card"
        title="判据证据"
        style="width: 1100px"
      >
        <n-data-table
          :columns="evidenceColumns"
          :data="evidenceRows"
          :row-key="(row: ReportEvidence) => row.id"
          :loading="evidenceLoading"
          :pagination="{ pageSize: 20 }"
          :scroll-x="1400"
          size="small"
        />
      </n-modal>

      <!-- 执行摘要 -->
      <stat-cards :cards="detailCards" class="mt-3" />

      <stat-cards :cards="detailCardsSecondary" :cols="3" class="mt-3" />

      <!-- 步骤级结果表格 -->
      <n-card class="mt-3">
        <template #header>
          <n-space align="center" justify="space-between" style="width: 100%">
            <span>步骤级结果</span>
            <n-tag :bordered="false" size="small" type="info">
              共 {{ stepPagination.itemCount }} 条
            </n-tag>
          </n-space>
        </template>
        <!-- 筛选栏：状态 + 用例编号 + 用例名称 + 模块 -->
        <n-space wrap size="small" class="mb-2">
          <n-select
            v-model:value="stepStatusFilter"
            :options="stepStatusOptions"
            size="small"
            style="width: 130px"
            placeholder="状态"
            clearable
          />
          <n-input
            v-model:value="stepCaseIdFilter"
            size="small"
            placeholder="用例编号（精确）"
            style="width: 180px"
            clearable
            @keyup.enter="applyStepFilters"
          />
          <n-input
            v-model:value="stepCaseNameFilter"
            size="small"
            placeholder="用例名称（模糊）"
            style="width: 220px"
            clearable
            @keyup.enter="applyStepFilters"
          />
          <n-select
            v-model:value="stepModuleFilter"
            :options="moduleOptions"
            size="small"
            style="width: 160px"
            placeholder="模块"
            clearable
            filterable
          />
        </n-space>
        <n-data-table
          :columns="stepResultColumns"
          :data="stepResults"
          :row-key="(row: any) => row.id"
          :pagination="stepPagination"
          :remote="true"
          :loading="stepLoading"
          :scroll-x="1200"
          size="small"
        />
      </n-card>
    </template>

    <!-- 总览视图（无 execution_id 时） -->
    <template v-else>
      <n-page-header title="报告中心" subtitle="查看测试报告和历史趋势">
        <template #extra>
          <n-space>
            <n-select v-model:value="selectedDays" :options="dayOptions" style="width: 120px" />
            <n-button type="primary" :loading="exporting" :disabled="exporting" @click="handleExport">
              <template #icon><n-icon><Download /></n-icon></template>
              导出报告
            </n-button>
          </n-space>
        </template>
      </n-page-header>

      <stat-cards :cards="overviewCards" class="mt-3" />

      <n-grid :cols="2" :x-gap="16" class="mt-3">
        <!-- 通过率趋势图 -->
        <n-gi>
          <n-card title="通过率趋势">
            <v-chart :option="trendOption" style="height: 300px" autoresize />
          </n-card>
        </n-gi>

        <!-- 功能域统计 -->
        <n-gi>
          <n-card title="功能域统计">
            <v-chart :option="domainOption" style="height: 300px" autoresize />
          </n-card>
        </n-gi>
      </n-grid>

      <!-- 历史记录 -->
      <n-card title="执行历史" class="mt-3">
        <n-data-table :columns="historyColumns" :data="history" :pagination="{ pageSize: 10 }" :loading="historyLoading" />
      </n-card>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, reactive, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NPageHeader, NGrid, NGi, NCard, NDataTable, NModal,
  NSelect, NInput, NButton, NSpace, NIcon, NTag, useMessage
} from 'naive-ui'
import { Download } from '@vicons/ionicons5'
import VChart from 'vue-echarts'
import '@/utils/echarts'
import type { DataTableColumns } from 'naive-ui'
import { reportApi } from '@/api/client'
import StatCards from '@/components/StatCards.vue'
import { reportExportFilename, type ReportExportFormat, type ReportEvidence } from '@/api/report'
import { moduleOptions } from '@/constants/caseOptions'
import { buildDomainChartOption, overallPassRate, unwrapList } from '@/utils/reportView'
import type { DomainStatItem, HistoryItemLike } from '@/utils/reportView'
import {
  RESULT_FILTER_OPTIONS_WITH_INCONCLUSIVE,
  buildResultColumns,
  buildResultQueryParams,
} from '@/utils/executionResults'
import { resolveResultPage } from '@/utils/executionLive'
import { triggerBlobDownload } from '@/utils/format'
import { h } from 'vue'

const route = useRoute()
const router = useRouter()
const message = useMessage()

const selectedDays = ref(30)
const exportFormat = ref<ReportExportFormat>('pdf')
const exporting = ref(false)
const exportFormatOptions = [
  { label: 'PDF', value: 'pdf' },
  { label: 'CSV', value: 'csv' },
  { label: 'HTML', value: 'html' },
]
const dayOptions = [
  { label: '近 7 天', value: 7 },
  { label: '近 30 天', value: 30 },
  { label: '近 90 天', value: 90 },
]

// execution_id from route query
const executionId = computed(() => {
  const q = route.query.execution_id
  return q ? Number(q) : null
})

function clearExecutionId() {
  router.replace({ name: 'reports' })
}

// ========== 总览数据 ==========

const summary = ref<{ total: number | null; avgPassRate: number | null; totalCases: number | null; failedCases: number | null }>({
  total: null, avgPassRate: null, totalCases: null, failedCases: null,
})

const overviewCards = computed(() => [
  { label: '总执行次数', value: summary.value.total ?? '—' },
  {
    label: '平均通过率',
    value: summary.value.avgPassRate != null ? summary.value.avgPassRate.toFixed(1) : '—',
    suffix: '%',
  },
  { label: '总用例数', value: summary.value.totalCases ?? '—' },
  {
    label: '失败用例',
    value: summary.value.failedCases ?? '—',
    mark: '!',
    markClass: 'text-error',
  },
])
const trendData = ref<{ date: string; total: number; passed: number; failed: number; pass_rate: number }[]>([])
const domainData = ref<DomainStatItem[]>([])
const history = ref<any[]>([])
const historyLoading = ref(false)

async function loadHistory() {
  historyLoading.value = true
  try {
    const resp: any = await reportApi.history({ days: selectedDays.value })
    if (resp.success && resp.data?.items) {
      const items: HistoryItemLike[] = resp.data.items
      history.value = items
      summary.value = {
        total: resp.data.total || items.length,
        // 与后端口径一致：跳过的用例不计入分母
        avgPassRate: overallPassRate(items) ?? 0,
        totalCases: items.reduce((sum, item) => sum + (item.total_cases || 0), 0),
        failedCases: items.reduce((sum, item) => sum + (item.failed || 0), 0),
      }
    }
  } catch (e) {
    console.warn('Failed to load history:', e)
  } finally {
    historyLoading.value = false
  }
}

async function loadTrend() {
  try {
    const resp: any = await reportApi.trend({ days: selectedDays.value })
    if (resp.success && Array.isArray(resp.data)) {
      trendData.value = resp.data
    }
  } catch (e) {
    console.warn('Failed to load trend:', e)
  }
}

async function loadDomainStats() {
  try {
    // 修复：后端返回分页结构 { data: { items, total } }，旧代码只认数组，图表恒为空；
    // 且未传 days，与页面所选时间范围不一致
    domainData.value = unwrapList<DomainStatItem>(
      await reportApi.domainStats({ days: selectedDays.value, page_size: 100 })
    )
  } catch (e) {
    console.warn('Failed to load domain stats:', e)
  }
}

// 趋势图配置
const trendOption = computed(() => ({
  tooltip: { trigger: 'axis' },
  xAxis: {
    type: 'category',
    data: trendData.value.map(d => d.date),
  },
  yAxis: {
    type: 'value',
    min: 0,
    max: 100,
    axisLabel: { formatter: '{value}%' }
  },
  series: [
    {
      name: '通过率',
      type: 'line',
      data: trendData.value.map(d => d.pass_rate),
      smooth: true,
      areaStyle: { opacity: 0.3 },
    }
  ]
}))

// 功能域（模块）统计图：通过 / 失败 / 错误 / 跳过
const domainOption = computed(() => buildDomainChartOption(domainData.value))

// 历史记录列定义
interface HistoryRecord {
  id: number
  batch_id: string
  status: string
  total: number
  passed: number
  failed: number
  skipped?: number
  pass_rate: number
  created_at: string
  execution_id?: number
}

const historyColumns: DataTableColumns<HistoryRecord> = [
  { title: '批次号', key: 'batch_id', width: 180 },
  {
    title: '状态',
    key: 'status',
    width: 80,
    render: (row) => {
      const type = row.status === 'passed' ? 'success' : row.status === 'failed' ? 'error' : 'warning'
      return h(NTag, { size: 'small', type: type as any, bordered: false }, { default: () => row.status })
    }
  },
  { title: '总数', key: 'total_cases', width: 60 },
  { title: '通过', key: 'passed', width: 60 },
  { title: '失败', key: 'failed', width: 60 },
  { title: '跳过', key: 'skipped', width: 60, render: (row) => row.skipped ?? 0 },
  {
    title: '通过率',
    key: 'pass_rate',
    width: 80,
    render: (row) => `${(row.pass_rate || 0).toFixed(1)}%`
  },
  { title: '时间', key: 'start_time', width: 180 },
  {
    title: '操作',
    key: 'actions',
    width: 100,
    render: (row) => h(
      NButton,
      { size: 'small', type: 'primary', text: true, onClick: () => router.push({ name: 'reports', query: { execution_id: String(row.execution_id) } }) },
      { default: () => '查看详情' }
    ),
  },
]

// ========== 单次执行详情数据 ==========

const detailSummary = ref<any>({})
const detailCards = computed(() => [
  { label: '状态', value: detailSummary.value.status || '—' },
  { label: '总用例数', value: detailSummary.value.total_cases ?? '—' },
  {
    label: '通过',
    value: detailSummary.value.passed ?? '—',
    mark: '✓',
    markClass: 'text-success',
  },
  {
    label: '通过率',
    value: detailSummary.value.pass_rate != null ? detailSummary.value.pass_rate.toFixed(1) : '—',
    suffix: '%',
  },
])
const detailCardsSecondary = computed(() => [
  {
    label: '失败',
    value: detailSummary.value.failed ?? '—',
    mark: '!',
    markClass: 'text-error',
  },
  { label: '错误', value: detailSummary.value.errors ?? '—' },
  { label: '跳过', value: detailSummary.value.skipped ?? '—' },
])
const stepResults = ref<any[]>([])
const stepLoading = ref(false)
const stepStatusFilter = ref<string | null>(null)
const stepStatusOptions = RESULT_FILTER_OPTIONS_WITH_INCONCLUSIVE
const stepCaseIdFilter = ref<string | null>(null)
const stepCaseNameFilter = ref<string | null>(null)
const stepModuleFilter = ref<string | null>(null)

// 服务端分页 + 服务端过滤（不再一次性拉取全量结果）
const stepPagination = reactive({
  page: 1,
  pageSize: 20,
  itemCount: 0,
  showSizePicker: true,
  pageSizes: [10, 20, 50, 100],
  onChange: (page: number) => {
    stepPagination.page = page
    void loadStepResultsForCurrent()
  },
  onUpdatePageSize: (pageSize: number) => {
    stepPagination.pageSize = pageSize
    stepPagination.page = 1
    void loadStepResultsForCurrent()
  },
})

let stepFilterTimer: ReturnType<typeof setTimeout> | null = null
let stepRequestSeq = 0

function applyStepFilters() {
  if (stepFilterTimer) {
    clearTimeout(stepFilterTimer)
    stepFilterTimer = null
  }
  stepPagination.page = 1
  void loadStepResultsForCurrent()
}

function scheduleStepFilterReload() {
  if (stepFilterTimer) clearTimeout(stepFilterTimer)
  stepFilterTimer = setTimeout(() => {
    stepFilterTimer = null
    applyStepFilters()
  }, 300)
}

watch([stepStatusFilter, stepCaseIdFilter, stepCaseNameFilter, stepModuleFilter], () => {
  scheduleStepFilterReload()
})

const evidenceVisible = ref(false)
const evidenceLoading = ref(false)
const evidenceRows = ref<ReportEvidence[]>([])
const caseNameById = ref<Map<number, string>>(new Map())
const evidenceCaseNames = computed(() => caseNameById.value)

const evidenceColumns: DataTableColumns<ReportEvidence> = [
  {
    title: '用例',
    key: 'test_case_id',
    width: 220,
    ellipsis: { tooltip: true },
    render: (row) => evidenceCaseNames.value.get(row.test_case_id) || `#${row.test_case_id}`
  },
  { title: '判据 ID', key: 'assertion_id', width: 160, ellipsis: { tooltip: true } },
  { title: '类型', key: 'assertion_type', width: 120 },
  {
    title: '状态',
    key: 'status',
    width: 100,
    render: (row) => {
      const type = ['pass', 'passed'].includes(row.status)
        ? 'success'
        : ['fail', 'failed'].includes(row.status) ? 'error' : 'warning'
      return h(NTag, { size: 'small', type: type as any, bordered: false }, { default: () => row.status })
    }
  },
  { title: '来源', key: 'source', width: 120, render: (row) => row.source || '—' },
  { title: '步骤', key: 'step_index', width: 70, render: (row) => row.step_index != null ? `#${row.step_index}` : '—' },
  { title: '时间', key: 'created_at', width: 180 },
  {
    title: '证据载荷',
    key: 'payload',
    width: 420,
    render: (row) => h(
      'pre',
      {
        style: 'max-width:400px;max-height:180px;overflow:auto;white-space:pre-wrap;margin:0',
      },
      JSON.stringify(row.payload ?? {}, null, 2)
    )
  },
]

async function openEvidence() {
  if (!executionId.value) return
  evidenceVisible.value = true
  evidenceLoading.value = true
  try {
    const resp: any = await reportApi.evidence(executionId.value)
    evidenceRows.value = resp.success && Array.isArray(resp.data) ? resp.data : []
  } catch (e) {
    console.warn('Failed to load evidence:', e)
    message.error('判据证据加载失败')
  } finally {
    evidenceLoading.value = false
  }
}

const stepResultColumns = buildResultColumns({ errorWidth: 300 })

async function loadExecutionDetail(id: number) {
  try {
    // include_results=false：只取摘要与模块聚合，结果明细走 /report/results 分页接口
    const resp: any = await reportApi.detail(id, { include_results: false })
    if (resp.success && resp.data) {
      // API 返回 { summary, results, domain_stats, trend }，取 summary 作为详情摘要
      detailSummary.value = resp.data.summary || resp.data
    }
  } catch (e) {
    console.warn('Failed to load execution detail:', e)
  }
}

async function loadStepResultsForCurrent(force = false) {
  const id = executionId.value
  if (!id) return
  const page = stepPagination.page
  const pageSize = stepPagination.pageSize
  const seq = ++stepRequestSeq
  stepLoading.value = true
  try {
    const resp: any = await reportApi.results(
      id,
      buildResultQueryParams(
        {
          status: stepStatusFilter.value,
          caseId: stepCaseIdFilter.value,
          caseName: stepCaseNameFilter.value,
          module: stepModuleFilter.value,
        },
        page,
        pageSize,
      ),
    )
    if (seq !== stepRequestSeq) return
    if (!resp.success || !resp.data) {
      if (force) stepResults.value = []
      return
    }
    const items = resp.data.items || []
    stepResults.value = items
    stepPagination.itemCount = Number(resp.data.total) || 0
    // 当前页超出总页数时回到最后一页重拉
    if (items.length === 0 && stepPagination.itemCount > 0 && page > 1) {
      const target = resolveResultPage(page, pageSize, stepPagination.itemCount)
      if (target !== page) {
        stepPagination.page = target
        await loadStepResultsForCurrent(true)
        return
      }
    }
    if (items.length) {
      const next = new Map(caseNameById.value)
      for (const row of items) {
        if (row.test_case_id != null && row.case_name) {
          next.set(row.test_case_id, row.case_name)
        }
      }
      caseNameById.value = next
    }
  } catch (e) {
    console.warn('Failed to load step results:', e)
  } finally {
    if (seq === stepRequestSeq) stepLoading.value = false
  }
}

function loadStepResults() {
  stepPagination.page = 1
  stepPagination.itemCount = 0
  stepResults.value = []
  caseNameById.value = new Map()
  void loadStepResultsForCurrent(true)
}

// ========== 数据加载控制 ==========

function loadOverviewData() {
  loadTrend()
  loadDomainStats()
  loadHistory()
}

watch(selectedDays, () => {
  loadOverviewData()
})

watch(executionId, (id) => {
  if (id) {
    loadExecutionDetail(id)
    loadStepResults()
  }
}, { immediate: true })

onMounted(() => {
  if (!executionId.value) {
    loadOverviewData()
  }
})

onUnmounted(() => {
  if (stepFilterTimer) {
    clearTimeout(stepFilterTimer)
    stepFilterTimer = null
  }
})

const handleExport = async () => {
  if (!executionId.value) {
    message.warning('请先从执行历史进入具体报告后再导出')
    return
  }
  if (exporting.value) return

  exporting.value = true
  try {
    const id = executionId.value
    const format = exportFormat.value
    const blob = await reportApi.export(id, format)
    triggerBlobDownload(blob, reportExportFilename(id, format))
    message.success(`报告导出已开始（${format.toUpperCase()}）`)
  } catch (e) {
    console.error('Failed to export report:', e)
    message.error('导出报告失败：' + ((e as Error)?.message || '未知错误'))
  } finally {
    exporting.value = false
  }
}
</script>
