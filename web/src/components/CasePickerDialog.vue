<template>
  <n-modal
    v-model:show="visible"
    preset="card"
    title="添加用例到用例包"
    style="width: 1000px"
    :mask-closable="false"
  >
    <n-space vertical size="medium">
      <n-space align="center" wrap>
        <n-input
          v-model:value="keyword"
          placeholder="搜索用例ID / 名称 / 子功能"
          clearable
          style="width: 280px"
          @keyup.enter="applyFilters"
        >
          <template #prefix><n-icon><Search /></n-icon></template>
        </n-input>
        <n-select
          v-model:value="module"
          :options="moduleSelectOptions"
          placeholder="模块"
          clearable
          filterable
          style="width: 150px"
        />
        <n-select
          v-model:value="status"
          :options="statusSelectOptions"
          placeholder="状态"
          clearable
          style="width: 130px"
        />
        <n-button type="primary" :loading="loading" @click="applyFilters">搜索</n-button>
        <n-button @click="resetFilters">重置</n-button>
        <span class="result-hint">共 {{ total }} 条；已在用例包内的用例不可重复勾选</span>
      </n-space>

      <n-data-table
        remote
        size="small"
        :columns="columns"
        :data="rows"
        :loading="loading"
        :pagination="pagination"
        :row-key="(row: PickableCase) => row.case_id"
        :checked-row-keys="checkedKeys"
        :max-height="380"
        @update:checked-row-keys="handleCheck"
      />
    </n-space>

    <template #action>
      <n-space align="center" justify="space-between" style="width: 100%">
        <span class="result-hint">本次勾选 {{ checkedKeys.length }} 条（确认后加入用例包，仍需在上一窗口“确认保存”才落库）</span>
        <n-space>
          <n-button @click="close">取消</n-button>
          <n-button type="primary" :disabled="checkedKeys.length === 0" :loading="loading" @click="handleConfirm">
            添加选中（{{ checkedKeys.length }}）
          </n-button>
        </n-space>
      </n-space>
    </template>
  </n-modal>
</template>

<script setup lang="ts">
import { computed, h, reactive, ref, watch } from 'vue'
import {
  NModal, NSpace, NInput, NSelect, NButton, NDataTable, NIcon, NTag,
  useMessage,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { Search } from '@vicons/ionicons5'
import { caseApi } from '@/api/case'
import { moduleOptions } from '@/constants/caseOptions'
import { getPlanErrorMessage } from '@/types/plan'
import {
  caseIdTextColumn,
  caseModuleColumn,
  caseNameColumn,
  priorityTagColumn,
  statusTagColumn,
} from '@/utils/caseColumns'
import type { PickableCase } from '@/utils/planCases'

const props = defineProps<{
  show: boolean
  /** 用例包内已选用例 ID，用于禁用重复勾选 */
  existingIds: string[]
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'confirm', picked: PickableCase[]): void
}>()

const message = useMessage()

const visible = computed({
  get: () => props.show,
  set: (value: boolean) => emit('update:show', value),
})

const keyword = ref('')
const module = ref<string | null>(null)
const status = ref<string | null>(null)
const rows = ref<PickableCase[]>([])
const total = ref(0)
const loading = ref(false)
const checkedKeys = ref<string[]>([])
/** 已加载过的用例快照，跨页勾选后仍能取到完整信息 */
const rowCache = new Map<string, PickableCase>()

const moduleSelectOptions = moduleOptions
const statusSelectOptions = [
  { label: '草稿', value: '草稿' },
  { label: '评审中', value: '评审中' },
  { label: '已激活', value: '已激活' },
  { label: '已废弃', value: '已废弃' },
]

const existingSet = computed(() => new Set(props.existingIds))

const pagination = reactive({
  page: 1,
  pageSize: 20,
  itemCount: 0,
  showSizeChanger: true,
  pageSizes: [10, 20, 50, 100],
  onChange: (page: number) => {
    pagination.page = page
    loadCases()
  },
  onUpdatePageSize: (pageSize: number) => {
    pagination.pageSize = pageSize
    pagination.page = 1
    loadCases()
  },
})

const columns: DataTableColumns<PickableCase> = [
  {
    type: 'selection',
    disabled: (row) => existingSet.value.has(row.case_id),
  },
  caseIdTextColumn('用例ID', 140),
  caseNameColumn('用例名称', 200),
  caseModuleColumn('模块', 100),
  priorityTagColumn('优先级', 80),
  statusTagColumn('状态', 88),
  {
    title: '包内',
    key: 'in_package',
    width: 84,
    render: (row) => (existingSet.value.has(row.case_id)
      ? h(NTag, { size: 'small', type: 'info', bordered: false }, { default: () => '已加入' })
      : '—'),
  },
]

const loadCases = async () => {
  loading.value = true
  try {
    const resp = await caseApi.list({
      page: pagination.page,
      page_size: pagination.pageSize,
      keyword: keyword.value.trim() || undefined,
      module: module.value || undefined,
      status: status.value || undefined,
      include_deprecated: true,
    })
    if (resp.success) {
      rows.value = resp.data.items.map((item) => ({
        case_id: item.case_id,
        case_name: item.case_name,
        module: item.module,
        priority: item.priority,
        status: item.status,
        test_case_id: item.id,
      }))
      total.value = resp.data.total
      pagination.itemCount = resp.data.total
      for (const item of rows.value) rowCache.set(item.case_id, item)
    } else {
      message.error(resp.message || '加载用例列表失败')
    }
  } catch (error) {
    message.error(getPlanErrorMessage(error, '加载用例列表失败'))
  } finally {
    loading.value = false
  }
}

const applyFilters = () => {
  pagination.page = 1
  checkedKeys.value = []
  loadCases()
}

const resetFilters = () => {
  keyword.value = ''
  module.value = null
  status.value = null
  applyFilters()
}

const handleCheck = (keys: Array<string | number>) => {
  checkedKeys.value = keys.map((key) => String(key))
}

const close = () => {
  visible.value = false
}

const handleConfirm = () => {
  const picked = checkedKeys.value
    .map((caseId) => rowCache.get(caseId))
    .filter((item): item is PickableCase => Boolean(item))
  if (picked.length === 0) {
    message.warning('请先勾选要添加的用例')
    return
  }
  emit('confirm', picked)
  close()
}

const initialize = () => {
  keyword.value = ''
  module.value = null
  status.value = null
  checkedKeys.value = []
  rowCache.clear()
  pagination.page = 1
  pagination.itemCount = 0
  rows.value = []
  total.value = 0
  loadCases()
}

watch(
  () => props.show,
  (value) => {
    if (value) initialize()
  },
  { immediate: true },
)
</script>

<style scoped>
.result-hint { font-size: 12px; color: #888; }
.mono { font-family: monospace; }
</style>
