<template>
  <div
    class="flow-canvas"
    :class="{ 'flow-canvas--drop': dropActive }"
    @dragover.prevent="dropActive = true"
    @dragleave="dropActive = false"
    @drop.prevent="onDrop"
  >
    <VueFlow
      :nodes="graphNodes"
      :edges="graphEdges"
      :node-types="nodeTypes"
      :nodes-draggable="!readonly"
      :nodes-connectable="!readonly"
      :edges-updatable="false"
      :delete-key-code="null"
      :fit-view-on-init="true"
      :min-zoom="0.15"
      :max-zoom="2.5"
      :default-edge-options="defaultEdgeOptions"
      @connect="onConnect"
      @node-click="onNodeClick"
      @node-drag-stop="onNodeDragStop"
      @pane-click="emit('select', null)"
    >
      <Background :gap="16" />
      <Controls />
    </VueFlow>
    <div v-if="dropActive" class="drop-hint">松开鼠标：插入到该位置的链中</div>
    <div v-if="!graphNodes.length" class="canvas-empty">暂无节点，从左侧面板拖入动作</div>
  </div>
</template>

<script setup lang="ts">
import { computed, markRaw, nextTick, ref, watch } from 'vue'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MarkerType, VueFlow, useVueFlow } from '@vue-flow/core'
import type { Connection, Edge, Node, NodeDragEvent, NodeMouseEvent } from '@vue-flow/core'
import '@vue-flow/core/dist/style.css'
import '@vue-flow/core/dist/theme-default.css'
import '@vue-flow/controls/dist/style.css'

import FlowNodeCard from '@/components/flow/FlowNodeCard.vue'
import type { FlowIR, FlowNode, FlowNodeType } from '@/types/flow'

interface FlowNodeData {
  node: FlowNode
  status?: string
}

const props = defineProps<{
  flow: FlowIR
  selectedId?: string | null
  statuses?: Record<string, string>
  readonly?: boolean
}>()

const emit = defineEmits<{
  (event: 'select', id: string | null): void
  (event: 'connect', payload: { source: string; target: string; sourceHandle: string | null }): void
  (event: 'node-move', payload: { id: string; position: { x: number; y: number } }): void
  (
    event: 'drop-node',
    payload: { position: { x: number; y: number }; action?: string; nodeType?: FlowNodeType },
  ): void
}>()

const nodeTypes = { flow: markRaw(FlowNodeCard) }
const defaultEdgeOptions = {
  type: 'straight',
  markerEnd: MarkerType.ArrowClosed,
  style: { strokeWidth: 2, stroke: '#909399' },
}

const { screenToFlowCoordinate, fitView } = useVueFlow()

const dropActive = ref(false)

const graphNodes = computed<Node<FlowNodeData>[]>(() =>
  props.flow.nodes.map((node) => ({
    id: node.id,
    type: 'flow',
    position: {
      x: Number(node.position?.x ?? 0),
      y: Number(node.position?.y ?? 0),
    },
    data: { node, status: props.statuses?.[node.id] },
    selected: props.selectedId === node.id,
    draggable: !props.readonly,
  })),
)

const graphEdges = computed<Edge[]>(() =>
  props.flow.edges.map((edge) => {
    const handle = edge.sourceHandle ?? undefined
    const label = handle === 'true' ? '是' : handle === 'false' ? '否' : undefined
    return {
      id: edge.id,
      source: edge.source,
      target: edge.target,
      sourceHandle: handle,
      label,
      style: { strokeWidth: 2, stroke: handle === 'false' ? '#f0a020' : '#909399' },
      labelStyle: { fill: handle === 'false' ? '#f0a020' : '#18a058', fontSize: '11px' },
    }
  }),
)

function onConnect(connection: Connection) {
  emit('connect', {
    source: connection.source,
    target: connection.target,
    sourceHandle: connection.sourceHandle ?? null,
  })
}

function onNodeClick(event: NodeMouseEvent) {
  emit('select', event.node.id)
}

function onNodeDragStop(event: NodeDragEvent) {
  emit('node-move', {
    id: event.node.id,
    position: {
      x: Math.round(event.node.position.x),
      y: Math.round(event.node.position.y),
    },
  })
}

function onDrop(event: DragEvent) {
  dropActive.value = false
  const raw = event.dataTransfer?.getData('application/flow-node')
  if (!raw) return
  let payload: { action?: string; nodeType?: FlowNodeType } = {}
  try {
    payload = JSON.parse(raw) as { action?: string; nodeType?: FlowNodeType }
  } catch {
    return
  }
  const position = screenToFlowCoordinate({ x: event.clientX, y: event.clientY })
  emit('drop-node', {
    position: { x: Math.round(position.x), y: Math.round(position.y) },
    action: payload.action,
    nodeType: payload.nodeType,
  })
}

/** 首次拿到节点后自适应视口；之后的结构变化不打断用户视角 */
let hadNodes = false
watch(
  () => props.flow.nodes.length,
  async (count) => {
    if (count > 0 && !hadNodes) {
      hadNodes = true
      await nextTick()
      fitView({ padding: 0.12, maxZoom: 1, minZoom: 0.75 })
    }
  },
  { immediate: true },
)
</script>

<style scoped>
.flow-canvas {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 520px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fafafa;
  overflow: hidden;
}
.flow-canvas--drop {
  border-color: #2080f0;
  box-shadow: inset 0 0 0 2px rgba(32, 128, 240, 0.2);
}
.drop-hint {
  position: absolute;
  top: 8px;
  left: 50%;
  transform: translateX(-50%);
  padding: 2px 10px;
  border-radius: 10px;
  background: #2080f0;
  color: #fff;
  font-size: 12px;
  pointer-events: none;
}
.canvas-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #999;
  font-size: 13px;
  pointer-events: none;
}
</style>
