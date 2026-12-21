<template>
  <div class="case-workbench">
    <n-page-header title="用例工作台" subtitle="flow-v1 单一事实源：补断言 → 机器检查 → 批量批准">
      <template #extra>
        <n-button :loading="loading" @click="load">
          <template #icon><n-icon><Refresh /></n-icon></template>
          刷新队列
        </n-button>
      </template>
    </n-page-header>

    <n-spin :show="loading">
      <n-grid :cols="4" :x-gap="12" :y-gap="12" class="mt-3">
        <n-grid-item v-for="card in summaryCards" :key="card.key">
          <n-card size="small" :class="['metric', `metric-${card.key}`]">
            <div class="metric-label">{{ card.label }}</div>
            <div class="metric-value">{{ card.value }}</div>
            <div class="metric-hint">{{ card.hint }}</div>
          </n-card>
        </n-grid-item>
      </n-grid>

      <n-card class="mt-3" title="批量操作">
        <n-space wrap align="center">
          <n-tag :bordered="false" type="info">已选 {{ checkedRowKeys.length }} 条</n-tag>
          <n-button
            :disabled="!hasSelection"
            :loading="busy === 'derive-dry'"
            @click="runDerive(false)"
          >
            补断言（预览）
          </n-button>
          <n-button
            type="primary"
            :disabled="!hasSelection"
            :loading="busy === 'derive-apply'"
            @click="confirmDerive"
          >
            补断言（落库）
          </n-button>
          <n-button
            :disabled="!hasSelection"
            :loading="busy === 'check'"
            @click="runCheck"
          >
            机器检查
          </n-button>
          <n-button
            type="success"
            :disabled="!hasSelection"
            :loading="busy === 'approve'"
            @click="confirmApprove"
          >
            批量批准
          </n-button>
          <n-text depth="3" class="text-sm">
            批准规则：0 阻断 + 至少 1 个断言；补断言只落草稿，不自动审批
          </n-text>
        </n-space>
      </n-card>

      <n-card class="mt-3">
        <n-space class="mb-2" align="center" wrap>
          <n-input
            v-model:value="keywordInput"
            placeholder="搜索当前桶：用例ID / 名称 / 验证方式 / 格式 / 说明"
            style="width: 360px"
            @keyup.enter="applySearch"
          />
          <n-button type="primary" :loading="loading" @click="applySearch">搜索</n-button>
          <n-button v-if="appliedKeyword" @click="resetSearch">清空筛选</n-button>
          <n-text depth="3" class="text-sm">
            仅筛选当前桶；卡片与页签计数保持全量
          </n-text>
        </n-space>
        <n-tabs v-model:value="activeTab" type="line" animated>
          <n-tab-pane
            v-for="bucket in bucketDefs"
            :key="bucket.key"
            :name="bucket.key"
            :tab="`${bucket.label}（${bucketCount(bucket.key)}）`"
          >
            <n-data-table
              :columns="columns"
              :data="bucketItems(bucket.key)"
              :row-key="rowKey"
              :checked-row-keys="checkedRowKeys"
              :pagination="false"
              :scroll-x="1100"
              size="small"
              @update:checked-row-keys="onChecked"
            />
          </n-tab-pane>
        </n-tabs>
        <div class="pager">
          <n-text depth="3" class="text-sm">
            {{ activeBucketLabel }}：命中 {{ pageMeta.filteredCount }} / 共 {{ pageMeta.count }} 条
            <template v-if="pageMeta.filteredCount > 0">
              · 第 {{ pageMeta.page }} / {{ pageMeta.totalPages || 1 }} 页
            </template>
          </n-text>
          <n-pagination
            v-if="pageMeta.filteredCount > PAGE_SIZE"
            :page="currentPage"
            :page-size="PAGE_SIZE"
            :item-count="pageMeta.filteredCount"
            :page-slot="7"
            @update:page="changePage"
          />
        </div>
      </n-card>
    </n-spin>

    <n-drawer v-model:show="resultVisible" :width="560" placement="right">
      <n-drawer-content title="批量操作结果" closable>
        <n-space vertical>
          <n-alert :type="resultType" :title="resultTitle" />
          <n-list v-if="resultLines.length" bordered>
            <n-list-item v-for="(line, index) in resultLines" :key="index">
              <n-space vertical size="small">
                <n-text strong>{{ line.title }}</n-text>
                <n-text :depth="line.error ? undefined : 3" :type="line.error ? 'error' : undefined">
                  {{ line.detail }}
                </n-text>
              </n-space>
            </n-list-item>
          </n-list>
          <n-empty v-else description="暂无结果" />
        </n-space>
      </n-drawer-content>
    </n-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, h, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NDataTable,
  NDrawer,
  NDrawerContent,
  NEmpty,
  NGrid,
  NGridItem,
  NIcon,
  NInput,
  NList,
  NListItem,
  NPageHeader,
  NPagination,
  NSpace,
  NSpin,
  NTabPane,
  NTabs,
  NTag,
  NText,
  useDialog,
  useMessage,
} from 'naive-ui'
import type { DataTableColumns, DataTableRowKey } from 'naive-ui'
import { Refresh } from '@vicons/ionicons5'
import { authoringApi, authoringBucketPageMeta } from '@/api/authoring'
import type {
  AuthoringBucket,
  AuthoringCheckResult,
  AuthoringItem,
  AuthoringSummaryData,
} from '@/api/authoring'
import { extractApiError } from '@/api/flow'

const router = useRouter()
const message = useMessage()
const dialog = useDialog()

const PAGE_SIZE = 20

const loading = ref(false)
const busy = ref('')
const summary = ref<AuthoringSummaryData | null>(null)
const activeTab = ref<AuthoringBucket>('needs_assertion')
const checkedRowKeys = ref<DataTableRowKey[]>([])
const keywordInput = ref('')
const appliedKeyword = ref('')
const currentPage = ref(1)

const resultVisible = ref(false)
const resultTitle = ref('')
const resultType = ref<'success' | 'warning' | 'error' | 'info'>('info')
const resultLines = ref<Array<{ title: string; detail: string; error?: boolean }>>([])

const bucketDefs: Array<{ key: AuthoringBucket; label: string; hint: string }> = [
  { key: 'needs_assertion', label: '待补断言', hint: 'flow-v1 无断言节点，不能激活' },
  { key: 'blocked', label: '有阻断', hint: 'C1–C12 存在 block，需人工处理' },
  { key: 'ready', label: '可批准', hint: '零阻断且有断言，待人工批准' },
  { key: 'needs_migration', label: '待迁移格式', hint: 'text / structured / case-spec，未转 flow' },
  { key: 'manual', label: '人工/不可自动化', hint: '已标注阻断原因，禁止自动迁移生成假流程' },
  { key: 'active', label: '已激活', hint: '当前可执行集合' },
  { key: 'deprecated', label: '已废弃', hint: '仅保留历史引用' },
]

const summaryCards = computed(() =>
  bucketDefs.map((bucket) => ({
    key: bucket.key,
    label: bucket.label,
    value: bucketCount(bucket.key),
    hint: bucket.hint,
  })),
)

const hasSelection = computed(() => checkedRowKeys.value.length > 0)

const activeBucketLabel = computed(
  () => bucketDefs.find((bucket) => bucket.key === activeTab.value)?.label ?? activeTab.value,
)

const pageMeta = computed(() =>
  authoringBucketPageMeta(summary.value, activeTab.value, PAGE_SIZE),
)

function bucketCount(key: AuthoringBucket): number {
  return summary.value?.counts?.[key] ?? 0
}

function bucketItems(key: AuthoringBucket): AuthoringItem[] {
  return summary.value?.buckets?.[key]?.items ?? []
}

function rowKey(row: AuthoringItem): number {
  return row.id
}

function onChecked(keys: DataTableRowKey[]) {
  checkedRowKeys.value = keys
}

function selectedIds(): number[] {
  return checkedRowKeys.value.map((key) => Number(key)).filter((id) => Number.isFinite(id))
}

function openFlow(row: AuthoringItem) {
  router.push(`/cases/${row.id}/flow`)
}

const formatType = (format: string) => {
  if (format === 'flow-v1') return 'success'
  if (format === 'case-spec-v2') return 'info'
  if (format === 'structured-v1') return 'warning'
  return 'default'
}

const columns: DataTableColumns<AuthoringItem> = [
  { type: 'selection', width: 44 },
  { title: '用例 ID', key: 'case_id', width: 150 },
  { title: '名称', key: 'case_name', minWidth: 200, ellipsis: { tooltip: true } },
  {
    title: '格式',
    key: 'format',
    width: 130,
    render: (row) => h(NTag, { size: 'small', bordered: false, type: formatType(row.format) }, { default: () => row.format }),
  },
  { title: '状态', key: 'status', width: 90 },
  { title: '评审', key: 'review_status', width: 100, render: (row) => row.review_status || '—' },
  {
    title: '断言',
    key: 'assertion_count',
    width: 80,
    render: (row) => h(NTag, { size: 'small', bordered: false, type: row.assertion_count ? 'success' : 'error' }, { default: () => String(row.assertion_count) }),
  },
  {
    title: '阻断/警告',
    key: 'block_count',
    width: 110,
    render: (row) =>
      h(NSpace, { size: 4 }, {
        default: () => [
          h(NTag, { size: 'small', bordered: false, type: row.block_count ? 'error' : 'default' }, { default: () => `阻断 ${row.block_count}` }),
          h(NTag, { size: 'small', bordered: false, type: row.warn_count ? 'warning' : 'default' }, { default: () => `警告 ${row.warn_count}` }),
        ],
      }),
  },
  { title: '验证方式', key: 'verify_method', minWidth: 160, ellipsis: { tooltip: true }, render: (row) => row.verify_method || '—' },
  { title: '说明', key: 'blocked_reason', minWidth: 220, ellipsis: { tooltip: true }, render: (row) => row.blocked_reason || '—' },
  {
    title: '操作',
    key: 'actions',
    width: 130,
    render: (row) =>
      h(NButton, { size: 'small', text: true, type: 'primary', onClick: () => openFlow(row) }, { default: () => '打开流程图' }),
  },
]

async function load() {
  loading.value = true
  try {
    const query = {
      bucket: activeTab.value,
      keyword: appliedKeyword.value,
      page: currentPage.value,
      pageSize: PAGE_SIZE,
      limitPerBucket: 50,
    }
    const response = await authoringApi.summaryPage(query)
    let data = response.data
    const meta = authoringBucketPageMeta(data, activeTab.value, PAGE_SIZE)
    if (currentPage.value > 1 && meta.totalPages > 0 && currentPage.value > meta.totalPages) {
      currentPage.value = meta.totalPages
      const retry = await authoringApi.summaryPage({ ...query, page: meta.totalPages })
      data = retry.data
    }
    summary.value = data
    const total = data.counts?.total ?? 0
    message.success(`队列已刷新（共 ${total} 条用例）`)
  } catch (error) {
    message.error(extractApiError(error, '加载用例工作台失败'))
  } finally {
    loading.value = false
  }
}

function applySearch() {
  appliedKeyword.value = keywordInput.value.trim()
  currentPage.value = 1
  checkedRowKeys.value = []
  load()
}

function resetSearch() {
  keywordInput.value = ''
  appliedKeyword.value = ''
  currentPage.value = 1
  checkedRowKeys.value = []
  load()
}

function changePage(page: number) {
  if (page === currentPage.value) return
  currentPage.value = page
  checkedRowKeys.value = []
  load()
}

function showResult(
  title: string,
  type: 'success' | 'warning' | 'error' | 'info',
  lines: Array<{ title: string; detail: string; error?: boolean }>,
) {
  resultTitle.value = title
  resultType.value = type
  resultLines.value = lines
  resultVisible.value = true
}

function checkLines(results: AuthoringCheckResult[]) {
  return results.map((item) => {
    const head = item.case_id || String(item.id)
    if (!item.ok) {
      return { title: head, detail: item.error || '检查失败', error: true }
    }
    const detail = item.approvable
      ? `可批准（断言 ${item.assertion_count}，警告 ${item.warn_count}）`
      : `不可批准：${item.reason || '存在阻断'}（阻断 ${item.block_count}，警告 ${item.warn_count}）`
    const blockDetail = (item.block || []).slice(0, 3).map((issue) => issue.message).join('；')
    return {
      title: head,
      detail: blockDetail ? `${detail}；${blockDetail}` : detail,
      error: !item.approvable,
    }
  })
}

async function runDerive(apply: boolean) {
  const ids = selectedIds()
  if (!ids.length) return
  busy.value = apply ? 'derive-apply' : 'derive-dry'
  try {
    const response = await authoringApi.deriveAssertions(ids, apply)
    const data = response.data
    const lines = data.results.map((item) => ({
      title: item.case_id || String(item.id),
      detail: item.ok
        ? `${apply ? '已落库' : '预览'}：新增断言 ${item.added_count ?? 0} 个${
            item.skipped?.length
              ? `；跳过：${item.skipped.map((skip) => `${skip.method}（${skip.reason}）`).join('；')}`
              : ''
          }`
        : item.error || '补断言失败',
      error: !item.ok,
    }))
    showResult(
      apply ? '补断言（已落库为草稿）' : '补断言（预览，未落库）',
      data.summary.failed ? 'warning' : 'success',
      lines,
    )
    message.success(`完成：成功 ${data.summary.ok} / 失败 ${data.summary.failed}，新增断言 ${data.summary.added}`)
    if (apply) {
      await load()
    }
  } catch (error) {
    message.error(extractApiError(error, '补断言失败'))
  } finally {
    busy.value = ''
  }
}

function confirmDerive() {
  const count = checkedRowKeys.value.length
  dialog.warning({
    title: '补断言并落库',
    content: `将为选中的 ${count} 条 flow 用例追加断言节点，结果进入草稿（评审中），不会自动批准。继续？`,
    positiveText: '落库',
    negativeText: '取消',
    onPositiveClick: () => runDerive(true),
  })
}

async function runCheck() {
  const ids = selectedIds()
  if (!ids.length) return
  busy.value = 'check'
  try {
    const response = await authoringApi.machineCheck(ids)
    const data = response.data
    showResult(
      '机器检查结果',
      data.summary.blocked ? 'warning' : 'success',
      checkLines(data.results),
    )
    message.success(`可批准 ${data.summary.approvable} 条 / 共 ${data.summary.total} 条`)
  } catch (error) {
    message.error(extractApiError(error, '机器检查失败'))
  } finally {
    busy.value = ''
  }
}

function confirmApprove() {
  const count = checkedRowKeys.value.length
  dialog.warning({
    title: '批量批准',
    content: `将批准选中的 ${count} 条用例。服务端只会批准「0 阻断 + 至少 1 个断言」的 flow 用例，其余会逐条返回原因。继续？`,
    positiveText: '批准',
    negativeText: '取消',
    onPositiveClick: () => runApprove(),
  })
}

async function runApprove() {
  const ids = selectedIds()
  if (!ids.length) return
  busy.value = 'approve'
  try {
    const response = await authoringApi.approve(ids)
    const data = response.data
    const lines = data.results.map((item) => ({
      title: item.case_id || String(item.id),
      detail: item.ok
        ? `已批准（${item.review_status || 'approved'} / ${item.case_status || '已激活'}）`
        : item.error || '未批准',
      error: !item.ok,
    }))
    showResult(
      '批量批准结果',
      data.summary.rejected ? 'warning' : 'success',
      lines,
    )
    message.success(`批准 ${data.summary.approved} 条 / 未通过 ${data.summary.rejected} 条`)
    await load()
  } catch (error) {
    message.error(extractApiError(error, '批量批准失败'))
  } finally {
    busy.value = ''
  }
}

watch(activeTab, () => {
  checkedRowKeys.value = []
  currentPage.value = 1
  load()
})

onMounted(load)
</script>

<style scoped>
.metric-label {
  color: #666;
  font-size: 13px;
}
.metric-value {
  font-size: 28px;
  font-weight: 600;
  margin: 4px 0;
}
.metric-hint {
  color: #999;
  font-size: 12px;
}
.metric-needs_assertion .metric-value {
  color: #f0a020;
}
.metric-blocked .metric-value {
  color: #d03050;
}
.metric-ready .metric-value {
  color: #18a058;
}
.text-sm {
  font-size: 12px;
}
.pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 12px;
}
</style>
