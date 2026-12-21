<template>
  <div
    class="flow-node"
    :class="[`flow-node--${node.type}`, { 'flow-node--selected': selected, 'flow-node--failed': status === 'failed' }]"
    :style="statusStyle"
    :title="description"
  >
    <Handle
      v-if="node.type !== 'start'"
      type="target"
      :position="Position.Left"
      :connectable="connectable"
    />

    <div class="node-head">
      <span class="node-type">{{ typeLabel }}</span>
      <span v-if="node.type === 'action'" class="node-action">{{ actionLabel }}</span>
      <span class="node-id">{{ node.id }}</span>
    </div>

    <div class="node-body">{{ description }}</div>

    <div class="node-foot">
      <span class="node-origin">{{ origin }}</span>
      <span v-if="status" class="node-status" :style="{ color: stepStatusColor(status) }">
        {{ stepStatusLabel(status) }}
      </span>
    </div>

    <template v-if="node.type === 'condition'">
      <Handle
        id="true"
        type="source"
        :position="Position.Right"
        :connectable="connectable"
        :style="{ top: '30%' }"
      />
      <Handle
        id="false"
        type="source"
        :position="Position.Right"
        :connectable="connectable"
        :style="{ top: '70%' }"
      />
      <span class="handle-tag handle-tag--true">是</span>
      <span class="handle-tag handle-tag--false">否</span>
    </template>
    <Handle
      v-else-if="node.type !== 'end'"
      type="source"
      :position="Position.Right"
      :connectable="connectable"
    />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import type { NodeProps } from '@vue-flow/core'
import type { FlowNode } from '@/types/flow'
import {
  ACTION_META,
  NODE_TYPE_LABEL,
  nodeDescription,
  originLabel,
  stepStatusColor,
  stepStatusLabel,
} from '@/utils/flow'

interface FlowNodeData {
  node: FlowNode
  status?: string
}

const props = defineProps<NodeProps<FlowNodeData>>()

const node = computed<FlowNode>(() => props.data?.node ?? { id: props.id, type: 'note' })
const status = computed(() => props.data?.status ?? '')
const description = computed(() => nodeDescription(node.value))
const typeLabel = computed(() => NODE_TYPE_LABEL[node.value.type] ?? node.value.type)
const actionLabel = computed(() => ACTION_META[node.value.action ?? '']?.label ?? node.value.action ?? '')
const origin = computed(() => originLabel(node.value))
const statusStyle = computed(() =>
  status.value ? { borderColor: stepStatusColor(status.value) } : {},
)
</script>

<style scoped>
.flow-node {
  position: relative;
  min-width: 140px;
  max-width: 170px;
  padding: 5px 7px;
  border: 1px solid #d9d9d9;
  border-left: 3px solid #909399;
  border-radius: 5px;
  background: #fff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
  font-size: 11px;
  line-height: 1.3;
  color: #333;
  text-align: left;
}
.flow-node--start { border-left-color: #18a058; }
.flow-node--end { border-left-color: #2080f0; }
.flow-node--action { border-left-color: #2080f0; }
.flow-node--condition { border-left-color: #f0a020; background: #fffdf5; }
.flow-node--assertion { border-left-color: #7c4dff; background: #faf7ff; }
.flow-node--loop { border-left-color: #13c2c2; }
.flow-node--unmapped { border-left-color: #d03050; background: #fff6f6; border-style: dashed; }
.flow-node--note { border-left-color: #c0c4cc; background: #fdfdf6; }
.flow-node--selected { box-shadow: 0 0 0 2px #2080f0; }
.flow-node--failed { background: #fff6f6; }

.node-head {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-bottom: 2px;
}
.node-type {
  padding: 0 3px;
  border-radius: 2px;
  background: #f0f2f5;
  font-size: 9px;
  color: #555;
}
.node-action { font-weight: 600; color: #2080f0; }
.node-id {
  margin-left: auto;
  color: #999;
  font-size: 9px;
  max-width: 58px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.node-body {
  line-height: 1.35;
  word-break: break-word;
  min-height: 15px;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.node-foot {
  display: flex;
  justify-content: space-between;
  margin-top: 2px;
  color: #999;
  font-size: 9px;
}
.handle-tag {
  position: absolute;
  right: -22px;
  font-size: 10px;
  color: #f0a020;
  transform: translateY(-50%);
}
.handle-tag--true { top: 30%; }
.handle-tag--false { top: 70%; }
</style>
