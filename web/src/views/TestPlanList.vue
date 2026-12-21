<template>
  <div class="test-plan-list">
    <n-page-header title="测试方案" subtitle="管理测试用例包与回归方案">
      <template #extra>
        <n-space>
          <n-button type="primary" @click="openCreateModal">
            <template #icon><n-icon><Add /></n-icon></template>
            新建方案
          </n-button>
        </n-space>
      </template>
    </n-page-header>

    <!-- 筛选栏 -->
    <n-card class="mt-3">
      <n-space wrap>
        <n-input
          v-model:value="filters.keyword"
          placeholder="搜索方案名称/编号..."
          clearable
          style="width: 220px"
          @keyup.enter="handleSearch"
        >
          <template #prefix><n-icon><Search /></n-icon></template>
        </n-input>
        <n-select
          v-model:value="filters.status"
          :options="PLAN_STATUS_OPTIONS"
          placeholder="状态"
          clearable
          style="width: 130px"
        />
        <n-button type="primary" @click="handleSearch">查询</n-button>
        <n-button @click="resetFilters">重置</n-button>
      </n-space>
    </n-card>

    <!-- 表格 -->
    <n-card class="mt-2">
      <n-data-table
        remote
        :columns="columns"
        :data="plans"
        :loading="loading"
        :pagination="pagination"
        :row-key="(row: TestPlan) => row.id"
      />
    </n-card>

    <!-- 新建方案对话框 -->
    <n-modal v-model:show="showCreate" preset="card" title="新建测试方案" style="width: 640px">
      <n-form :model="createForm" label-placement="left" label-width="100">
        <n-form-item label="方案名称" path="name">
          <n-input
            v-model:value="createForm.name"
            placeholder="如：基本呼叫回归-20261127"
            maxlength="200"
            show-count
          />
        </n-form-item>
        <n-form-item label="测试目标" path="objective">
          <n-input
            v-model:value="createForm.objective"
            type="textarea"
            :rows="2"
            placeholder="本方案要验证的目标（可选）"
          />
        </n-form-item>
        <n-form-item label="执行设备" path="device_id">
          <n-select
            v-model:value="createForm.device_id"
            :options="deviceOptions"
            :loading="devicesLoading"
            clearable
            filterable
            placeholder="绑定被测设备（可选，执行时可覆盖）"
            style="width: 100%"
          />
        </n-form-item>

        <n-divider title-placement="left">动态筛选（可选）</n-divider>
        <n-collapse v-model:expanded-names="filterExpanded">
          <n-collapse-item name="filter" title="静态用例包之外，按条件动态纳入用例">
            <n-grid :cols="2" :x-gap="16">
              <n-form-item-gi label="模块" path="modules">
                <n-select
                  v-model:value="createForm.modules"
                  :options="moduleOptions"
                  multiple
                  clearable
                  placeholder="按模块筛选"
                />
              </n-form-item-gi>
              <n-form-item-gi label="优先级" path="priorities">
                <n-select
                  v-model:value="createForm.priorities"
                  :options="priorityOptions"
                  multiple
                  clearable
                  placeholder="按优先级筛选"
                />
              </n-form-item-gi>
            </n-grid>
            <n-form-item label="关键字" path="keyword">
              <n-input v-model:value="createForm.keyword" placeholder="按用例名称/ID 关键字筛选" />
            </n-form-item>
          </n-collapse-item>
        </n-collapse>
        <div class="form-hint">
          动态筛选与静态用例包在执行/预览时合并解析；全部留空则方案仅包含静态用例包。
        </div>
      </n-form>
      <template #action>
        <n-space>
          <n-button @click="showCreate = false">取消</n-button>
          <n-button type="primary" :loading="submitting" @click="handleCreate">创建</n-button>
        </n-space>
      </template>
    </n-modal>

    <!-- 预览对话框（干跑解析，不投递执行） -->
    <n-modal v-model:show="showPreview" preset="card" title="方案解析预览" style="width: 680px">
      <n-spin :show="previewing">
        <template v-if="previewData">
          <n-descriptions :column="3" label-placement="left" bordered size="small">
            <n-descriptions-item label="用例总数">{{ previewData.total }}</n-descriptions-item>
            <n-descriptions-item label="静态用例">{{ previewData.static_count }}</n-descriptions-item>
            <n-descriptions-item label="动态筛选">{{ previewData.dynamic_count }}</n-descriptions-item>
          </n-descriptions>
          <n-descriptions :column="1" label-placement="left" bordered size="small" class="mt-2">
            <n-descriptions-item label="模块分布">
              <n-space size="small" v-if="Object.keys(previewData.by_module).length">
                <n-tag v-for="(count, mod) in previewData.by_module" :key="mod" size="small" bordered>
                  {{ mod }} × {{ count }}
                </n-tag>
              </n-space>
              <span v-else>—</span>
            </n-descriptions-item>
            <n-descriptions-item label="优先级分布">
              <n-space size="small" v-if="Object.keys(previewData.by_priority).length">
                <n-tag v-for="(count, pri) in previewData.by_priority" :key="pri" size="small" type="info" bordered>
                  {{ pri }} × {{ count }}
                </n-tag>
              </n-space>
              <span v-else>—</span>
            </n-descriptions-item>
            <n-descriptions-item label="前 50 用例">
              <span class="mono">{{ previewData.case_ids.join(', ') || '—' }}</span>
            </n-descriptions-item>
          </n-descriptions>
          <n-alert v-if="previewData.warnings.length" type="warning" title="解析告警" class="mt-2">
            <ul class="warn-list">
              <li v-for="(w, idx) in previewData.warnings" :key="idx">{{ w }}</li>
            </ul>
          </n-alert>
        </template>
        <n-empty v-else description="暂无预览数据" />
      </n-spin>
      <template #action>
        <n-space>
          <n-button @click="showPreview = false">关闭</n-button>
          <n-button type="primary" :loading="previewing" @click="runPreview">刷新预览</n-button>
        </n-space>
      </template>
    </n-modal>

    <!-- 执行对话框 -->
    <plan-run-dialog
      v-model:show="showRun"
      :plan-id="runTarget?.plan_id || ''"
      :plan-name="runTarget?.name || ''"
      :bound-device-id="runTarget?.device_id ?? null"
      :device-options="deviceOptions"
      :devices-loading="devicesLoading"
      @submitted="handleRunSubmitted"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, h } from 'vue'
import { useRouter } from 'vue-router'
import {
  NPageHeader, NCard, NSpace, NButton, NIcon, NInput, NSelect,
  NDataTable, NModal, NForm, NFormItem, NFormItemGi, NGrid, NDivider,
  NCollapse, NCollapseItem, NDescriptions, NDescriptionsItem, NTag,
  NAlert, NSpin, NEmpty, useMessage, useDialog
} from 'naive-ui'
import type { DataTableColumns, TagProps } from 'naive-ui'
import { Add, Search, TrashOutline } from '@vicons/ionicons5'
import { planApi } from '@/api/plan'
import type { TestPlan, PlanPreview, PlanRunData } from '@/types/plan'
import { getPlanErrorMessage, PLAN_STATUS_OPTIONS, PLAN_STATUS_TAG_TYPE } from '@/types/plan'
import { moduleOptions, priorityOptions } from '@/constants/caseOptions'
import { useExecutionDevices } from '@/composables/useExecutionDevices'
import { usePagedList } from '@/composables/usePagedList'
import { formatDateTime } from '@/utils/format'
import PlanRunDialog from '@/components/PlanRunDialog.vue'

const message = useMessage()
const dialog = useDialog()
const router = useRouter()

// ==================== 列表 ====================
const loading = ref(false)
const plans = ref<TestPlan[]>([])
const filters = reactive({ keyword: '', status: null as string | null })
const pagination = usePagedList(() => {
  void loadPlans()
})

const loadPlans = async () => {
  loading.value = true
  try {
    const resp = await planApi.list({
      page: pagination.page,
      page_size: pagination.pageSize,
      status: filters.status || undefined,
      keyword: filters.keyword.trim() || undefined,
    })
    if (resp.success) {
      plans.value = resp.data.items
      pagination.itemCount = resp.data.total
    } else {
      plans.value = []
      pagination.itemCount = 0
      message.error(resp.message || '加载方案列表失败')
    }
  } catch (error) {
    console.error('Failed to load plans:', error)
    message.error('加载方案列表失败: ' + getPlanErrorMessage(error, '未知错误'))
  } finally {
    loading.value = false
  }
}

const handleSearch = () => {
  pagination.page = 1
  loadPlans()
}

const resetFilters = () => {
  filters.keyword = ''
  filters.status = null
  handleSearch()
}

// ==================== 设备（新建/执行可选绑定） ====================
const {
  loading: devicesLoading,
  deviceOptions,
  loadWithMessage: loadDevicesWithMessage,
} = useExecutionDevices()

// ==================== 表格列 ====================
const goDetail = (row: TestPlan) => {
  router.push({ name: 'plan-detail', params: { planId: row.plan_id } })
}

const deletingPlanId = ref<string | null>(null)

const columns: DataTableColumns<TestPlan> = [
  {
    title: '方案编号',
    key: 'plan_id',
    width: 170,
    ellipsis: { tooltip: true },
    render: (row) => h('span', { class: 'mono' }, row.plan_id),
  },
  {
    title: '名称',
    key: 'name',
    minWidth: 180,
    ellipsis: { tooltip: true },
    render: (row) =>
      h(NButton, { text: true, type: 'primary', onClick: () => goDetail(row) }, { default: () => row.name }),
  },
  {
    title: '测试目标',
    key: 'objective',
    minWidth: 160,
    ellipsis: { tooltip: true },
    render: (row) => row.objective || '—',
  },
  {
    title: '状态',
    key: 'status',
    width: 90,
    render: (row) => {
      const type = (PLAN_STATUS_TAG_TYPE[row.status] || 'default') as TagProps['type']
      return h(NTag, { size: 'small', type, bordered: false }, { default: () => row.status })
    },
  },
  {
    title: '静态用例数',
    key: 'static_case_count',
    width: 100,
    render: (row) => row.static_case_count ?? 0,
  },
  {
    title: '设计者',
    key: 'designer',
    width: 100,
    ellipsis: { tooltip: true },
    render: (row) => row.designer || '—',
  },
  {
    title: '更新时间',
    key: 'updated_at',
    width: 170,
    render: (row) => formatDateTime(row.updated_at),
  },
  {
    title: '操作',
    key: 'actions',
    width: 230,
    fixed: 'right',
    render: (row) => {
      return h(NSpace, { size: 'small' }, {
        default: () => [
          h(NButton, { size: 'small', type: 'info', onClick: () => goDetail(row) }, { default: () => '详情' }),
          h(NButton, { size: 'small', onClick: () => openPreview(row) }, { default: () => '预览' }),
          h(NButton, { size: 'small', type: 'primary', onClick: () => openRun(row) }, { default: () => '执行' }),
          h(NButton, {
            size: 'small',
            type: 'error',
            loading: deletingPlanId.value === row.plan_id,
            onClick: () => handleDelete(row),
          }, {
            icon: () => h(NIcon, null, { default: () => h(TrashOutline) }),
            default: () => '删除',
          }),
        ],
      })
    },
  },
]

// ==================== 新建方案 ====================
const showCreate = ref(false)
const submitting = ref(false)
const filterExpanded = ref<string[]>([])
const createForm = reactive({
  name: '',
  objective: '',
  device_id: null as number | null,
  modules: [] as string[],
  priorities: [] as string[],
  keyword: '',
})

const hasDynamicFilter = computed(() =>
  createForm.modules.length > 0 || createForm.priorities.length > 0 || createForm.keyword.trim().length > 0
)

const openCreateModal = () => {
  createForm.name = ''
  createForm.objective = ''
  createForm.device_id = null
  createForm.modules = []
  createForm.priorities = []
  createForm.keyword = ''
  filterExpanded.value = []
  showCreate.value = true
}

const handleCreate = async () => {
  const name = createForm.name.trim()
  if (!name) {
    message.warning('请填写方案名称（1-200 字符）')
    return
  }
  submitting.value = true
  try {
    const resp = await planApi.create({
      name,
      objective: createForm.objective.trim() || undefined,
      device_id: createForm.device_id ?? undefined,
      dynamic_filter: hasDynamicFilter.value
        ? {
            modules: createForm.modules.length ? [...createForm.modules] : undefined,
            priorities: createForm.priorities.length ? [...createForm.priorities] : undefined,
            keyword: createForm.keyword.trim() || undefined,
          }
        : undefined,
    })
    if (resp.success) {
      message.success(`方案 ${resp.data?.plan_id || name} 已创建`)
      showCreate.value = false
      loadPlans()
    } else {
      message.error(resp.message || '创建方案失败')
    }
  } catch (error) {
    message.error(getPlanErrorMessage(error, '创建方案失败'))
  } finally {
    submitting.value = false
  }
}

// ==================== 预览 ====================
const showPreview = ref(false)
const previewing = ref(false)
const previewTarget = ref<TestPlan | null>(null)
const previewData = ref<PlanPreview | null>(null)

const openPreview = (row: TestPlan) => {
  previewTarget.value = row
  previewData.value = null
  showPreview.value = true
  runPreview()
}

const runPreview = async () => {
  const target = previewTarget.value
  if (!target) return
  previewing.value = true
  try {
    const resp = await planApi.preview(target.plan_id)
    if (resp.success) {
      previewData.value = resp.data
    } else {
      message.error(resp.message || '预览失败')
    }
  } catch (error) {
    message.error(getPlanErrorMessage(error, '预览失败'))
  } finally {
    previewing.value = false
  }
}

// ==================== 执行 ====================
const showRun = ref(false)
const runTarget = ref<TestPlan | null>(null)

const openRun = (row: TestPlan) => {
  runTarget.value = row
  showRun.value = true
}

const handleRunSubmitted = (data: PlanRunData) => {
  router.push({
    name: 'execution',
    query: { batch_id: data.batch_id },
  })
}

// ==================== 删除 ====================
const handleDelete = (row: TestPlan) => {
  dialog.warning({
    title: '确认删除',
    content: `确定要删除方案 "${row.name}" (${row.plan_id}) 吗？静态用例包关联将一并解除，不可恢复。`,
    positiveText: '删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      deletingPlanId.value = row.plan_id
      try {
        const resp = await planApi.delete(row.plan_id)
        if (resp.success) {
          message.success(`方案 ${row.plan_id} 已删除`)
          loadPlans()
        } else {
          message.error(resp.message || '删除方案失败')
        }
      } catch (error) {
        message.error(getPlanErrorMessage(error, '删除方案失败'))
      } finally {
        deletingPlanId.value = null
      }
    },
  })
}

// ==================== 工具函数 ====================

onMounted(() => {
  loadPlans()
  loadDevicesWithMessage()
})
</script>

<style scoped>
.mt-2 { margin-top: 8px; }
.mt-3 { margin-top: 12px; }
.form-hint { font-size: 12px; color: #888; }
.mono { font-family: monospace; }
.warn-list {
  margin: 0;
  padding-left: 18px;
  line-height: 1.8;
}
</style>
