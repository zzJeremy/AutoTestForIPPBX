<template>
  <n-modal
    v-model:show="visible"
    preset="card"
    title="编辑用例包"
    style="width: 920px"
    :mask-closable="!saving"
  >
    <n-space vertical size="medium">
      <n-alert v-if="invalidRows.length" type="warning" :show-icon="false">
        有 {{ invalidRows.length }} 条静态用例在用例库中已不存在（{{ invalidIdsText }}），
        无法重新选中；保存后将自动从用例包移除。
      </n-alert>

      <n-space align="center" justify="space-between">
        <n-space align="center">
          <n-button type="primary" @click="showAddDialog = true">
            <template #icon><n-icon><Add /></n-icon></template>
            添加用例
          </n-button>
          <n-tag type="info" size="small">已选用例：{{ selectedIds.length }} 条</n-tag>
          <n-tag v-if="deprecatedSelectedCount" type="warning" size="small">
            其中已废弃 {{ deprecatedSelectedCount }} 条（执行时会被排除）
          </n-tag>
        </n-space>
        <n-button size="small" :disabled="selectedIds.length === 0" @click="clearSelection">清空</n-button>
      </n-space>

      <div class="form-hint">
        点「添加用例」按用例ID/名称/模块/状态搜索并勾选新增；下方按执行顺序排列，可上移/下移/移除。
      </div>

      <n-data-table
        v-if="selectedRows.length"
        size="small"
        :columns="columns"
        :data="selectedRows"
        :pagination="pagination"
        :row-key="(row: PickableCase) => row.case_id"
      />
      <n-empty v-else description="还没有选用例，请点「添加用例」搜索并勾选" />
    </n-space>

    <case-picker-dialog
      v-model:show="showAddDialog"
      :existing-ids="selectedIds"
      @confirm="handleAddCases"
    />

    <template #action>
      <n-space align="center" justify="space-between" style="width: 100%">
        <span class="form-hint">保存后按当前顺序重新编号 seq，方案执行顺序随之更新。</span>
        <n-space>
          <n-button :disabled="saving" @click="close">取消</n-button>
          <n-button type="primary" :loading="saving" @click="handleSave">确认保存</n-button>
        </n-space>
      </n-space>
    </template>
  </n-modal>
</template>

<script setup lang="ts">
import { computed, h, ref, watch } from 'vue'
import {
  NModal, NSpace, NTag, NButton, NDataTable, NAlert, NEmpty, NIcon,
  useMessage, useDialog,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { Add } from '@vicons/ionicons5'
import CasePickerDialog from '@/components/CasePickerDialog.vue'
import { planApi } from '@/api/plan'
import type { PlanCaseRow } from '@/types/plan'
import { getPlanErrorMessage } from '@/types/plan'
import {
  type PickableCase,
  appendSelection,
  mergeCaseOptions,
  moveItem,
  pickableFromRow,
  selectionToCaseItems,
} from '@/utils/planCases'
import {
  caseIdTextColumn,
  caseModuleColumn,
  caseNameColumn,
  priorityTagColumn,
  statusTagColumn,
} from '@/utils/caseColumns'

const props = defineProps<{
  show: boolean
  planId: string
  cases: PlanCaseRow[]
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'saved', count: number): void
}>()

const message = useMessage()
const dialog = useDialog()

const visible = computed({
  get: () => props.show,
  set: (value: boolean) => emit('update:show', value),
})

const selectedIds = ref<string[]>([])
/** 已见过的用例（已选明细的名称/模块来源） */
const knownCases = ref<PickableCase[]>([])
const invalidRows = ref<PlanCaseRow[]>([])
const showAddDialog = ref(false)
const saving = ref(false)

const caseMap = computed(() => {
  const map = new Map<string, PickableCase>()
  for (const item of knownCases.value) map.set(item.case_id, item)
  return map
})

const selectedRows = computed<PickableCase[]>(() =>
  selectedIds.value
    .map((caseId) => caseMap.value.get(caseId))
    .filter((item): item is PickableCase => Boolean(item)),
)

const invalidIdsText = computed(() =>
  invalidRows.value.map((row) => `#${row.test_case_id ?? '?'}`).join('、'),
)

const deprecatedSelectedCount = computed(() =>
  selectedRows.value.filter((item) => item.status === '已废弃').length,
)

const pagination = { pageSize: 20, showSizeChanger: false }

const columns: DataTableColumns<PickableCase> = [
  {
    title: '顺序',
    key: 'order',
    width: 64,
    render: (row) => selectedIds.value.indexOf(row.case_id) + 1,
  },
  caseIdTextColumn('用例ID', 140),
  caseNameColumn('用例名称', 180),
  caseModuleColumn('模块', 100),
  priorityTagColumn('优先级', 82),
  statusTagColumn('状态', 82),
  {
    title: '操作',
    key: 'actions',
    width: 168,
    render: (row) => {
      const index = selectedIds.value.indexOf(row.case_id)
      return h(NSpace, { size: 'small' }, {
        default: () => [
          h(NButton, {
            size: 'tiny',
            disabled: index <= 0,
            onClick: () => moveSelection(index, -1),
          }, { default: () => '上移' }),
          h(NButton, {
            size: 'tiny',
            disabled: index < 0 || index >= selectedIds.value.length - 1,
            onClick: () => moveSelection(index, 1),
          }, { default: () => '下移' }),
          h(NButton, {
            size: 'tiny',
            type: 'error',
            onClick: () => removeSelection(row.case_id),
          }, { default: () => '移除' }),
        ],
      })
    },
  },
]

const moveSelection = (index: number, offset: number) => {
  selectedIds.value = moveItem(selectedIds.value, index, offset)
}

const removeSelection = (caseId: string) => {
  selectedIds.value = selectedIds.value.filter((id) => id !== caseId)
}

const clearSelection = () => {
  selectedIds.value = []
}

const handleAddCases = (picked: PickableCase[]) => {
  knownCases.value = mergeCaseOptions(knownCases.value, picked)
  selectedIds.value = appendSelection(selectedIds.value, picked.map((item) => item.case_id))
}

const initialize = () => {
  const fromRows = props.cases
    .map(pickableFromRow)
    .filter((item): item is PickableCase => Boolean(item))
  invalidRows.value = props.cases.filter((row) => !row.case_id)
  knownCases.value = [...fromRows]
  selectedIds.value = fromRows.map((item) => item.case_id)
}

watch(
  () => props.show,
  (value) => {
    if (value) initialize()
  },
  { immediate: true },
)

const close = () => {
  visible.value = false
}

const doSave = async () => {
  saving.value = true
  try {
    const items = selectionToCaseItems(selectedIds.value)
    const resp = await planApi.updateCases(props.planId, items)
    if (resp.success) {
      const count = resp.data?.static_case_count ?? items.length
      message.success(`用例包已更新，共 ${count} 条`)
      emit('saved', count)
      close()
    } else {
      message.error(resp.message || '用例包更新失败')
    }
  } catch (error) {
    message.error(getPlanErrorMessage(error, '用例包更新失败'))
  } finally {
    saving.value = false
  }
}

const handleSave = () => {
  if (selectedIds.value.length === 0) {
    dialog.warning({
      title: '确认清空用例包',
      content: '当前未选用任何用例，保存后方案将不含静态用例（动态筛选仍可独立生效）。确定继续？',
      positiveText: '确认保存',
      negativeText: '返回选择',
      onPositiveClick: doSave,
    })
    return
  }
  doSave()
}
</script>

<style scoped>
.form-hint {
  margin-top: 6px;
  font-size: 12px;
  color: #888;
  line-height: 1.6;
}
.mono { font-family: monospace; }
</style>
