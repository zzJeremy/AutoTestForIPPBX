<template>
  <div class="test-plan-detail">
    <n-page-header @back="router.push('/plans')">
      <template #title>
        <n-space align="center">
          <span class="mono">{{ plan.plan_id }}</span>
          <n-tag :type="statusTagType" size="small" bordered>{{ plan.status }}</n-tag>
        </n-space>
      </template>
      <template #subtitle>{{ plan.name }}</template>
      <template #extra>
        <n-space>
          <n-button @click="openEditCases">
            <template #icon><n-icon><ListOutline /></n-icon></template>
            编辑用例包
          </n-button>
          <n-button type="primary" @click="openRun">
            <template #icon><n-icon><Play /></n-icon></template>
            执行
          </n-button>
        </n-space>
      </template>
    </n-page-header>

    <!-- 执行提交结果（含跳转执行监控链接） -->
    <n-alert v-if="runResult" type="success" title="方案已提交执行" class="mt-3" closable @close="runResult = null">
      <n-space align="center">
        <span>批次号：<span class="mono">{{ runResult.batch_id }}</span>（共 {{ runResult.total_cases }} 条用例）</span>
        <n-button size="small" type="primary" @click="goExecution">前往执行监控</n-button>
      </n-space>
    </n-alert>

    <n-spin :show="loading">
      <n-grid :cols="2" :x-gap="16" :y-gap="16" class="mt-4">
        <!-- 方案信息 -->
        <n-gi :span="2">
          <n-card title="方案信息" size="small">
            <n-descriptions :column="3" label-placement="left" bordered size="small">
              <n-descriptions-item label="方案编号">
                <span class="mono">{{ plan.plan_id || '—' }}</span>
              </n-descriptions-item>
              <n-descriptions-item label="名称">{{ plan.name || '—' }}</n-descriptions-item>
              <n-descriptions-item label="状态">
                <n-tag :type="statusTagType" size="small">{{ plan.status || '—' }}</n-tag>
              </n-descriptions-item>
              <n-descriptions-item label="测试目标">{{ plan.objective || '—' }}</n-descriptions-item>
              <n-descriptions-item label="执行设备">{{ plan.device_id ?? '未绑定（执行时选择）' }}</n-descriptions-item>
              <n-descriptions-item label="静态用例数">{{ plan.static_case_count ?? 0 }}</n-descriptions-item>
              <n-descriptions-item label="设计者">{{ plan.designer || '—' }}</n-descriptions-item>
              <n-descriptions-item label="创建时间">{{ formatDateTime(plan.created_at) }}</n-descriptions-item>
              <n-descriptions-item label="更新时间">{{ formatDateTime(plan.updated_at) }}</n-descriptions-item>
              <n-descriptions-item label="备注" :span="3">{{ plan.remark || '—' }}</n-descriptions-item>
            </n-descriptions>
            <n-descriptions :column="1" label-placement="left" bordered size="small" class="mt-2">
              <n-descriptions-item label="动态筛选">
                <n-space size="small" vertical v-if="dynamicFilterText">
                  <n-space size="small" v-if="filterModules.length">
                    <n-tag v-for="m in filterModules" :key="m" size="small" bordered>模块: {{ m }}</n-tag>
                  </n-space>
                  <n-space size="small" v-if="filterPriorities.length">
                    <n-tag v-for="p in filterPriorities" :key="p" size="small" type="info" bordered>优先级: {{ p }}</n-tag>
                  </n-space>
                  <span v-if="dynamicFilter?.keyword">关键字: {{ dynamicFilter.keyword }}</span>
                  <span v-if="filterStatusesText">用例状态: {{ filterStatusesText }}</span>
                </n-space>
                <span v-else>无（仅静态用例包）</span>
              </n-descriptions-item>
            </n-descriptions>
          </n-card>
        </n-gi>

        <!-- 分布摘要 -->
        <n-gi>
          <n-card title="分布摘要" size="small">
            <n-descriptions :column="1" label-placement="left" bordered size="small">
              <n-descriptions-item label="静态用例">{{ summary.static_count ?? 0 }}</n-descriptions-item>
              <n-descriptions-item label="模块分布">
                <n-space size="small" v-if="moduleEntries.length">
                  <n-tag v-for="entry in moduleEntries" :key="entry.key" size="small" bordered>
                    {{ entry.key }} × {{ entry.count }}
                  </n-tag>
                </n-space>
                <span v-else>—</span>
              </n-descriptions-item>
              <n-descriptions-item label="优先级分布">
                <n-space size="small" v-if="priorityEntries.length">
                  <n-tag v-for="entry in priorityEntries" :key="entry.key" size="small" :type="entry.tagType" bordered>
                    {{ entry.key }} × {{ entry.count }}
                  </n-tag>
                </n-space>
                <span v-else>—</span>
              </n-descriptions-item>
            </n-descriptions>
            <n-alert v-if="warnings.length" type="warning" title="告警" class="mt-2">
              <ul class="warn-list">
                <li v-for="(w, idx) in warnings" :key="idx">{{ w }}</li>
              </ul>
            </n-alert>
          </n-card>
        </n-gi>

        <!-- 静态用例明细 -->
        <n-gi>
          <n-card title="静态用例明细" size="small">
            <template #header-extra>
              <n-space align="center" size="small">
                <span class="card-extra">共 {{ planCases.length }} 条 · 点击用例行可查看/编辑用例配置</span>
                <n-button size="tiny" type="primary" ghost @click="openEditCases">编辑用例包</n-button>
              </n-space>
            </template>
            <n-data-table
              size="small"
              :columns="caseColumns"
              :data="planCases"
              :pagination="casePagination"
              :row-key="(row: PlanCaseRow) => row.seq"
              :row-props="caseRowProps"
            />
          </n-card>
        </n-gi>
      </n-grid>
    </n-spin>

    <!-- 编辑用例包：下拉选择 + 勾选即选中 + 确认保存 -->
    <plan-case-picker
      v-model:show="showEditCases"
      :plan-id="planId"
      :cases="planCases"
      @saved="handleCasesSaved"
    />

    <!-- 用例编辑弹窗：点击静态用例明细行打开，可检查配置并直接修改 -->
    <case-form-modal
      v-model:show="showCaseEditor"
      :case-id="editingCaseId"
      mode="edit"
      @saved="handleCaseSaved"
    />

    <!-- 单用例校验执行：编辑后单独跑这一条，查看实际执行结果 -->
    <case-verify-dialog
      v-model:show="showVerify"
      :row="verifyingRow"
      :plan-id="planId"
      :plan-device-id="plan.device_id ?? null"
    />

    <!-- 执行对话框 -->
    <plan-run-dialog
      v-model:show="showRun"
      :plan-id="planId"
      :plan-name="plan.name"
      :bound-device-id="plan.device_id ?? null"
      :device-options="deviceOptions"
      :devices-loading="devicesLoading"
      :device-placeholder="plan.device_id ? `使用方案绑定设备（ID ${plan.device_id}）` : '请选择执行设备'"
      hint="覆盖选择设备仅对本次执行生效，不修改方案绑定；解析结果为空时后端将拒绝执行。"
      @submitted="handleRunSubmitted"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, h } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import {
  NPageHeader, NCard, NGrid, NGi, NSpace, NButton, NIcon,
  NDescriptions, NDescriptionsItem, NTag, NSpin, NDataTable, NAlert,
  useMessage
} from 'naive-ui'
import type { DataTableColumns, TagProps } from 'naive-ui'
import { Play, ListOutline, CreateOutline } from '@vicons/ionicons5'
import { planApi } from '@/api/plan'
import type { TestPlan, PlanCaseRow, PlanRunData } from '@/types/plan'
import { getPlanErrorMessage, PLAN_STATUS_TAG_TYPE } from '@/types/plan'
import { priorityColorMap } from '@/constants/caseOptions'
import {
  caseModuleColumn,
  caseNameColumn,
  priorityTagColumn,
  statusTagColumn,
} from '@/utils/caseColumns'
import PlanCasePicker from '@/components/PlanCasePicker.vue'
import CaseFormModal from '@/components/CaseFormModal.vue'
import CaseVerifyDialog from '@/components/CaseVerifyDialog.vue'
import PlanRunDialog from '@/components/PlanRunDialog.vue'
import { useExecutionDevices } from '@/composables/useExecutionDevices'
import { formatDateTime } from '@/utils/format'

const message = useMessage()
const router = useRouter()
const route = useRoute()

const planId = computed(() => String(route.params.planId || ''))

// ==================== 方案详情 ====================
const loading = ref(false)
const detail = ref<{ plan: TestPlan; cases: PlanCaseRow[]; summary: { static_count: number; by_module: Record<string, number>; by_priority: Record<string, number>; warnings: string[] } } | null>(null)

const plan = computed<TestPlan>(() => detail.value?.plan ?? {
  id: 0,
  plan_id: planId.value,
  name: '',
  objective: null,
  dynamic_filter: null,
  device_id: null,
  execution_config: null,
  status: '',
  designer: null,
  remark: null,
  static_case_count: 0,
  created_at: '',
  updated_at: '',
})
const planCases = computed<PlanCaseRow[]>(() => detail.value?.cases ?? [])
const summary = computed(() => detail.value?.summary ?? { static_count: 0, by_module: {}, by_priority: {}, warnings: [] })
const warnings = computed(() => summary.value.warnings || [])
const statusTagType = computed<TagProps['type']>(() => (PLAN_STATUS_TAG_TYPE[plan.value.status] || 'default') as TagProps['type'])

const dynamicFilter = computed(() => plan.value.dynamic_filter || null)
const filterModules = computed(() => dynamicFilter.value?.modules ?? [])
const filterPriorities = computed(() => dynamicFilter.value?.priorities ?? [])
const filterStatusesText = computed(() => (dynamicFilter.value?.statuses ?? []).join('、'))
const dynamicFilterText = computed(() =>
  filterModules.value.length > 0 || filterPriorities.value.length > 0
    || Boolean(dynamicFilter.value?.keyword) || filterStatusesText.value.length > 0
)

interface DistributionEntry { key: string; count: number; tagType?: TagProps['type'] }
const moduleEntries = computed<DistributionEntry[]>(() =>
  Object.entries(summary.value.by_module || {})
    .map(([key, count]) => ({ key, count }))
    .sort((a, b) => b.count - a.count)
)
const priorityEntries = computed<DistributionEntry[]>(() =>
  Object.entries(summary.value.by_priority || {})
    .map(([key, count]) => ({ key, count, tagType: (priorityColorMap[key] || 'default') as TagProps['type'] }))
    .sort((a, b) => a.key.localeCompare(b.key))
)

const loadDetail = async () => {
  if (!planId.value) return
  loading.value = true
  try {
    const resp = await planApi.detail(planId.value)
    if (resp.success) {
      detail.value = resp.data
    } else {
      message.error(resp.message || '加载方案详情失败')
    }
  } catch (error) {
    console.error('Failed to load plan detail:', error)
    message.error(getPlanErrorMessage(error, '加载方案详情失败'))
  } finally {
    loading.value = false
  }
}

// ==================== 静态用例明细表 ====================
const caseColumns: DataTableColumns<PlanCaseRow> = [
  { title: 'seq', key: 'seq', width: 60, render: (row) => row.seq },
  {
    title: '用例ID',
    key: 'case_id',
    width: 140,
    ellipsis: { tooltip: true },
    render: (row) => {
      const caseId = row.case_id
      if (!caseId) {
        return h('span', { class: 'mono muted' }, `#${row.test_case_id ?? '—'}（已删除）`)
      }
      return h(NButton, {
        text: true,
        type: 'primary',
        onClick: (event: MouseEvent) => {
          event.stopPropagation()
          openCaseEditor(row)
        },
      }, { default: () => h('span', { class: 'mono' }, caseId) })
    },
  },
  caseNameColumn('用例名称', 180),
  caseModuleColumn('模块', 110),
  priorityTagColumn('优先级', 80),
  statusTagColumn('状态', 90),
  {
    title: '备注',
    key: 'note',
    minWidth: 120,
    ellipsis: { tooltip: true },
    render: (row) => row.note || '—',
  },
  {
    title: '操作',
    key: 'actions',
    width: 204,
    fixed: 'right',
    render: (row) => h(NSpace, { size: 'small', wrap: false }, {
      default: () => [
        h(NButton, {
          size: 'tiny',
          type: 'primary',
          ghost: true,
          disabled: !row.test_case_id,
          onClick: (event: MouseEvent) => {
            event.stopPropagation()
            openCaseEditor(row)
          },
        }, {
          icon: () => h(NIcon, null, { default: () => h(CreateOutline) }),
          default: () => '查看/编辑',
        }),
        h(NButton, {
          size: 'tiny',
          type: 'success',
          ghost: true,
          disabled: !row.test_case_id,
          onClick: (event: MouseEvent) => {
            event.stopPropagation()
            openCaseVerify(row)
          },
        }, {
          icon: () => h(NIcon, null, { default: () => h(Play) }),
          default: () => '校验执行',
        }),
      ],
    }),
  },
]

/** 行点击即打开用例编辑弹窗（下拉/分页不在此列） */
const caseRowProps = (row: PlanCaseRow) => ({
  style: row.test_case_id ? 'cursor: pointer;' : '',
  onClick: () => openCaseEditor(row),
})

const casePagination = computed(() => ({
  pageSize: 20,
  showSizeChanger: true,
  pageSizes: [10, 20, 50, 100],
}))

// ==================== 编辑用例包 ====================
const showEditCases = ref(false)

const openEditCases = () => {
  showEditCases.value = true
}

const handleCasesSaved = () => {
  loadDetail()
}

// ==================== 用例编辑（静态明细跳转） ====================
const showCaseEditor = ref(false)
const editingCaseId = ref<number | null>(null)

const openCaseEditor = (row: PlanCaseRow) => {
  if (!row.test_case_id) {
    message.warning('该用例在用例库中已不存在（用例已删除），无法编辑；可在“编辑用例包”中移除')
    return
  }
  editingCaseId.value = row.test_case_id
  showCaseEditor.value = true
}

const handleCaseSaved = () => {
  // 用例内容/名称改动后刷新方案明细与分布摘要
  loadDetail()
}

// ==================== 单用例校验执行 ====================
const showVerify = ref(false)
const verifyingRow = ref<PlanCaseRow | null>(null)

const openCaseVerify = (row: PlanCaseRow) => {
  if (!row.test_case_id) {
    message.warning('该用例在用例库中已不存在（用例已删除），无法校验执行')
    return
  }
  verifyingRow.value = row
  showVerify.value = true
}

// ==================== 执行 ====================
const {
  loading: devicesLoading,
  deviceOptions,
  loadWithMessage: loadDevicesWithMessage,
} = useExecutionDevices()

const showRun = ref(false)
const runResult = ref<PlanRunData | null>(null)

const openRun = () => {
  showRun.value = true
}

const handleRunSubmitted = (data: PlanRunData) => {
  runResult.value = data
}

const goExecution = () => {
  if (!runResult.value) return
  router.push({
    name: 'execution',
    query: { batch_id: runResult.value.batch_id },
  })
}

// ==================== 工具函数 ====================

onMounted(async () => {
  await loadDetail()
  loadDevicesWithMessage()
})
</script>

<style scoped>
.mt-2 { margin-top: 8px; }
.mt-3 { margin-top: 12px; }
.mt-4 { margin-top: 16px; }
.form-hint { font-size: 12px; color: #888; }
.mono { font-family: monospace; }
.card-extra { font-size: 12px; color: #888; font-weight: normal; }
.warn-list {
  margin: 0;
  padding-left: 18px;
  line-height: 1.8;
}
</style>
