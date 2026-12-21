<template>
  <div class="flow-text-view">
    <div class="text-toolbar">
      <n-space :size="8" align="center">
        <n-button size="small" type="primary" :disabled="busy" :loading="busy" @click="emit('sync')">
          同步
        </n-button>
        <n-button size="small" :disabled="busy || !canApply" @click="emit('apply')">
          应用同步（落库）
        </n-button>
        <n-button size="small" :disabled="busy" @click="emit('rollback')">整体回滚</n-button>
        <span class="hint">测试步骤文本由服务端渲染；修改后先「同步」看变更摘要，再「应用同步」落库。</span>
      </n-space>
    </div>

    <n-input
      :value="text"
      type="textarea"
      :autosize="{ minRows: 12, maxRows: 20 }"
      placeholder="每行一句：注册489999 / 呼叫633001 / 发送DTMF 123 / 等待5秒 / 话单显示通话不少于25秒"
      :disabled="busy"
      @update:value="(value: string) => emit('update:text', value)"
    />

    <n-alert v-if="errors.length" type="error" title="同步被拒绝，文本已保留" class="mt-8">
      <ul class="error-list">
        <li v-for="(error, index) in errors" :key="index">{{ error }}</li>
      </ul>
    </n-alert>

    <div v-if="hasResult" class="summary">
      <n-space :size="8" align="center">
        <n-tag size="small" type="success" :bordered="false">新增 {{ summary.added }}</n-tag>
        <n-tag size="small" type="info" :bordered="false">修改 {{ summary.modified }}</n-tag>
        <n-tag size="small" type="error" :bordered="false">删除 {{ summary.removed }}</n-tag>
        <span class="hint">逐条撤销只在本地生效；需要落库请再点「应用同步」。</span>
      </n-space>

      <n-data-table
        v-if="items.length"
        class="mt-8"
        :columns="columns"
        :data="items"
        :row-key="(row: FlowSyncItem) => row.node_id + row.kind"
        :pagination="false"
        size="small"
        :max-height="220"
      />
      <div v-else class="hint mt-8">文本与当前图一致，没有变更。</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, h } from 'vue'
import { NAlert, NButton, NDataTable, NInput, NSpace, NTag } from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import type { FlowSyncItem, FlowSyncSummary } from '@/types/flow'
import { formatConfidence, syncItemLabel, syncItemText } from '@/utils/flow'

const props = defineProps<{
  text: string
  busy: boolean
  items: FlowSyncItem[]
  summary: FlowSyncSummary
  errors: string[]
  hasResult: boolean
}>()

const emit = defineEmits<{
  (event: 'update:text', value: string): void
  (event: 'sync'): void
  (event: 'apply'): void
  (event: 'undo-item', item: FlowSyncItem): void
  (event: 'rollback'): void
}>()

const canApply = computed(() => props.items.length > 0 && props.errors.length === 0)

function kindType(item: FlowSyncItem) {
  if (item.kind === 'added') return 'success' as const
  if (item.kind === 'modified') return 'info' as const
  return 'error' as const
}

const columns = computed<DataTableColumns<FlowSyncItem>>(() => [
  {
    title: '变更',
    key: 'kind',
    width: 100,
    render: (row) =>
      h(NTag, { size: 'small', type: kindType(row), bordered: false }, { default: () => syncItemLabel(row) }),
  },
  { title: '节点', key: 'node_id', width: 140 },
  {
    title: '内容',
    key: 'description',
    render: (row) => syncItemText(row),
  },
  {
    title: '置信度',
    key: 'confidence',
    width: 90,
    render: (row) => formatConfidence(row.confidence),
  },
  {
    title: '操作',
    key: 'ops',
    width: 80,
    render: (row) =>
      h(
        NButton,
        { size: 'tiny', quaternary: true, onClick: () => emit('undo-item', row) },
        { default: () => '撤销' },
      ),
  },
])
</script>

<style scoped>
.flow-text-view {
  padding: 4px 0;
}
.text-toolbar {
  margin-bottom: 8px;
}
.hint {
  color: #999;
  font-size: 11px;
}
.mt-8 {
  margin-top: 8px;
}
.summary {
  margin-top: 8px;
}
.error-list {
  margin: 0;
  padding-left: 18px;
  line-height: 1.7;
}
</style>
