<template>
  <div class="flow-list">
    <div class="list-toolbar">
      <n-space :size="8" align="center" wrap>
        <n-select
          v-model:value="addKey"
          :options="addOptions"
          size="small"
          :disabled="disabled"
          placeholder="选择要新增的动作/节点"
          style="width: 240px"
          filterable
        />
        <n-button size="small" type="primary" :disabled="!addKey || disabled" @click="handleAdd">
          新增行
        </n-button>
        <span class="hint">拖拽行排序或使用 ↑↓；也可点行间“插入步骤”，或从左侧面板拖入。</span>
      </n-space>
    </div>

    <div class="flow-rows">
      <FlowInsertSlot
        :index="0"
        :disabled="disabled"
        :active="activeInsertIndex === 0"
        @activate="emit('activate-insert', $event)"
        @insert="emit('insert-at', $event)"
      />

      <template v-for="(row, rowIndex) in rows" :key="row.key">
        <div
          class="flow-row"
          :class="{ 'flow-row--selected': row.id === selectedId }"
          @click="emit('select', row.id)"
        >
          <div class="row-index">{{ row.index }}</div>

          <div class="row-main">
            <div class="row-head">
              <n-tag size="small" :type="actionTagType(row)" :bordered="false">
                {{ row.type === 'action' ? row.actionLabel : NODE_TYPE_LABEL[row.type] ?? row.type }}
              </n-tag>
              <n-tag size="tiny" :bordered="false">{{ row.origin }}</n-tag>
            </div>

            <n-input
              :value="row.description"
              size="small"
              :disabled="disabled"
              placeholder="节点描述（必填）"
              @update:value="emit('patch-description', { id: row.id, value: $event })"
            />

            <n-input
              v-if="row.type === 'action'"
              :value="paramDraft[row.id] ?? row.paramsText"
              size="small"
              :disabled="disabled"
              placeholder="key=value, key2=value2"
              @update:value="updateParamDraft(row.id, $event)"
              @blur="commitParams(row)"
            />
            <div v-else class="row-params">{{ row.paramsText }}</div>
          </div>

          <n-space class="row-ops" :size="4" vertical>
            <n-button
              size="tiny"
              quaternary
              :disabled="disabled"
              title="上移"
              @click.stop="emit('move', { id: row.id, direction: -1 })"
            >
              ↑
            </n-button>
            <n-button
              size="tiny"
              quaternary
              :disabled="disabled"
              title="下移"
              @click.stop="emit('move', { id: row.id, direction: 1 })"
            >
              ↓
            </n-button>
            <n-button
              size="tiny"
              quaternary
              type="error"
              :disabled="disabled"
              title="删除"
              @click.stop="emit('remove', row.id)"
            >
              删
            </n-button>
          </n-space>
        </div>

        <FlowInsertSlot
          :index="rowIndex + 1"
          :disabled="disabled"
          :active="activeInsertIndex === rowIndex + 1"
          @activate="emit('activate-insert', $event)"
          @insert="emit('insert-at', $event)"
        />
      </template>
    </div>

    <div v-if="!rows.length" class="empty">还没有步骤，点上方“插入步骤”或使用“新增行”。</div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { NButton, NInput, NSelect, NSpace, NTag } from 'naive-ui'
import FlowInsertSlot from '@/components/flow/FlowInsertSlot.vue'
import type { FlowListRow } from '@/utils/flow'
import { PALETTE_GROUPS, NODE_TYPE_LABEL, parseParamsText } from '@/utils/flow'
import type { FlowNodeType, FlowParams } from '@/types/flow'

defineProps<{
  rows: FlowListRow[]
  disabled?: boolean
  selectedId?: string | null
  activeInsertIndex?: number | null
}>()

const emit = defineEmits<{
  (event: 'select', id: string): void
  (event: 'patch-description', payload: { id: string; value: string }): void
  (event: 'patch-params', payload: { id: string; params: FlowParams }): void
  (event: 'move', payload: { id: string; direction: -1 | 1 }): void
  (event: 'remove', id: string): void
  (event: 'add', payload: { action?: string; nodeType?: FlowNodeType }): void
  (event: 'activate-insert', index: number): void
  (event: 'insert-at', payload: { index: number; action?: string; nodeType?: FlowNodeType }): void
}>()

const addKey = ref<string | null>(null)
const paramDraft = ref<Record<string, string>>({})

const addOptions = PALETTE_GROUPS.map((group) => ({
  type: 'group' as const,
  key: `g:${group.group}`,
  label: group.group,
  children: group.items.map((item) => ({
    label: item.label,
    value: item.key,
    action: item.action,
    nodeType: item.nodeType,
  })),
}))

function actionTagType(row: FlowListRow) {
  if (row.type === 'assertion') return 'info' as const
  if (row.type === 'condition') return 'warning' as const
  if (row.type === 'unmapped') return 'error' as const
  if (row.type === 'note') return 'default' as const
  return 'success' as const
}

function updateParamDraft(id: string, value: string) {
  paramDraft.value = { ...paramDraft.value, [id]: value }
}

function commitParams(row: FlowListRow) {
  const text = paramDraft.value[row.id] ?? row.paramsText
  emit('patch-params', { id: row.id, params: parseParamsText(text) })
  delete paramDraft.value[row.id]
}

function handleAdd() {
  if (!addKey.value) return
  const key = addKey.value
  for (const group of PALETTE_GROUPS) {
    const item = group.items.find((entry) => entry.key === key)
    if (item) {
      emit('add', { action: item.action, nodeType: item.nodeType })
      return
    }
  }
}
</script>

<style scoped>
.flow-list {
  padding: 4px 0;
}
.list-toolbar {
  margin-bottom: 8px;
}
.hint {
  color: #999;
  font-size: 11px;
}
.flow-rows {
  max-height: 440px;
  overflow-y: auto;
  padding-right: 2px;
}
.flow-row {
  display: flex;
  align-items: stretch;
  gap: 8px;
  padding: 6px 8px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
  cursor: pointer;
}
.flow-row:hover {
  border-color: #b8d4ff;
}
.flow-row--selected {
  border-color: #2080f0;
  background: #f5f9ff;
}
.row-index {
  flex: 0 0 22px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #999;
  font-size: 12px;
}
.row-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.row-head {
  display: flex;
  align-items: center;
  gap: 6px;
}
.row-params {
  color: #999;
  font-size: 12px;
  line-height: 1.4;
}
.row-ops {
  flex: 0 0 28px;
  justify-content: center;
}
.empty {
  color: #999;
  font-size: 12px;
  padding: 8px 2px;
}
</style>
