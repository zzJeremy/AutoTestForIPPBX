<template>
  <div class="test-case-table">
    <n-card class="mt-2">
      <template #header>
        <n-space align="center" justify="space-between" style="width: 100%">
          <span>用例列表</span>
          <n-space>
            <n-tag :bordered="false" type="info" size="small">已选 {{ checkedRowKeys.length }}</n-tag>
            <n-button
              type="success"
              :disabled="checkedRowKeys.length === 0 || executionDisabled"
              :loading="executing"
              @click="$emit('execute')"
            >
              <template #icon><n-icon><Play /></n-icon></template>
              执行选中
            </n-button>
            <n-button
              :disabled="checkedRowKeys.length === 0"
              @click="$emit('batch-status', '已激活')"
            >
              批量激活
            </n-button>
            <n-button
              :disabled="checkedRowKeys.length === 0"
              @click="$emit('batch-status', '已废弃')"
            >
              批量废弃
            </n-button>
          </n-space>
        </n-space>
      </template>
      <n-data-table
        :columns="columns"
        :data="cases"
        :pagination="pagination"
        :remote="true"
        :row-key="(row: TestCase) => row.id"
        :loading="loading"
        :checked-row-keys="checkedRowKeys"
        @update:checked-row-keys="onCheck"
      />
    </n-card>
  </div>
</template>

<script setup lang="ts">
import { h, computed } from 'vue'
import { NCard, NDataTable, NSpace, NButton, NIcon, NTag } from 'naive-ui'
import { Play } from '@vicons/ionicons5'
import type { DataTableColumns, TagProps } from 'naive-ui'
import type { TestCase } from '@/types/case'
import { priorityTagColumn, statusTagColumn } from '@/utils/caseColumns'

defineProps<{
  cases: TestCase[]
  loading: boolean
  executing: boolean
  executionDisabled?: boolean
  checkedRowKeys: number[]
  pagination: {
    page: number
    pageSize: number
    itemCount: number
    showSizeChanger?: boolean
    pageSizes?: number[]
    onChange?: (page: number) => void
    onUpdatePageSize?: (pageSize: number) => void
  }
}>()

const emit = defineEmits<{
  (e: 'check', keys: Array<string | number>): void
  (e: 'execute'): void
  (e: 'batch-status', status: string): void
  (e: 'edit', row: TestCase): void
  (e: 'flow', row: TestCase): void
  (e: 'delete', row: TestCase): void
}>()

function onCheck(keys: Array<string | number>) {
  emit('check', keys)
}

const columns = computed<DataTableColumns<TestCase>>(() => [
  { type: 'selection' },
  { title: '用例ID', key: 'case_id', width: 130, ellipsis: { tooltip: true } },
  { title: '名称', key: 'case_name', width: 180, ellipsis: { tooltip: true } },
  { title: '模块', key: 'module', width: 100 },
  { title: '子功能', key: 'sub_function', width: 120, ellipsis: { tooltip: true } },
  priorityTagColumn('优先级', 70),
  { title: '用例类型', key: 'case_type', width: 100 },
  { title: '设备型号', key: 'device_model', width: 100 },
  { title: '协议', key: 'protocol', width: 120, ellipsis: { tooltip: true } },
  {
    title: '场景',
    key: 'scenario_id',
    width: 140,
    ellipsis: { tooltip: true },
    render: (row) => row.scenario_id || '—'
  },
  {
    title: '场景评审',
    key: 'spec_review_status',
    width: 100,
    render: (row) => {
      if (!row.spec_review_status) return '—'
      const type = row.spec_review_status === 'approved'
        ? 'success'
        : row.spec_review_status === 'invalid' ? 'error' : 'warning'
      return h(NTag, { size: 'small', type: type as TagProps['type'], bordered: false }, {
        default: () => row.spec_review_status
      })
    }
  },
  {
    title: '步骤格式',
    key: 'steps_format',
    width: 110,
    render: (row) => {
      const format = row.steps_format || 'text'
      const map: Record<string, { label: string; type: TagProps['type'] }> = {
        'flow-v1': { label: '流程图', type: 'success' },
        'case-spec-v2': { label: '场景(只读)', type: 'info' },
        'structured-v1': { label: '结构化', type: 'warning' },
        text: { label: '文本', type: 'default' },
        empty: { label: '空', type: 'default' },
      }
      const item = map[format] ?? { label: format, type: 'default' as TagProps['type'] }
      return h(NTag, { size: 'small', type: item.type, bordered: false }, { default: () => item.label })
    }
  },
  statusTagColumn('状态', 80),
  { title: '设计者', key: 'designer', width: 100, ellipsis: { tooltip: true } },
  { title: '更新日期', key: 'update_date', width: 100 },
  {
    title: '操作',
    key: 'actions',
    width: 230,
    fixed: 'right',
    render: (row) => {
      return h(NSpace, { size: 'small' }, {
        default: () => [
          h(
            NButton,
            {
              size: 'small',
              type: row.steps_format === 'case-spec-v2' ? 'default' : 'primary',
              onClick: () => emit('flow', row)
            },
            { default: () => (row.steps_format === 'case-spec-v2' ? '流程图(只读)' : '流程图') }
          ),
          h(NButton, { size: 'small', onClick: () => emit('edit', row) }, { default: () => '编辑' }),
          h(NButton, { size: 'small', type: 'error', onClick: () => emit('delete', row) }, { default: () => '删除' })
        ]
      })
    }
  },
])
</script>

<style scoped>
.mt-2 { margin-top: 8px; }
</style>