<template>
  <div
    class="flow-insert-slot"
    :class="{
      'flow-insert-slot--active': active,
      'flow-insert-slot--over': dragOver,
      'flow-insert-slot--disabled': disabled,
    }"
    @dragover.prevent="onDragOver"
    @dragleave="onDragLeave"
    @drop.prevent="onDrop"
  >
    <button
      type="button"
      class="slot-trigger"
      :disabled="disabled"
      :aria-label="active ? '已选插入点，点击左侧动作插入' : '在此处插入步骤'"
      @click="onActivate"
    >
      <span class="slot-plus">+</span>
      <span class="slot-text">{{
        active ? '已选插入点：点击左侧动作插入' : '插入步骤'
      }}</span>
    </button>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import type { FlowNodeType } from '@/types/flow'

const props = defineProps<{
  index: number
  disabled?: boolean
  active?: boolean
}>()

const emit = defineEmits<{
  (event: 'activate', index: number): void
  (event: 'insert', payload: { index: number; action?: string; nodeType?: FlowNodeType }): void
}>()

const dragOver = ref(false)

function onActivate() {
  if (props.disabled) return
  emit('activate', props.index)
}

function onDragOver(event: DragEvent) {
  if (props.disabled) return
  dragOver.value = true
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
}

function onDragLeave() {
  dragOver.value = false
}

function onDrop(event: DragEvent) {
  dragOver.value = false
  if (props.disabled) return
  const raw = event.dataTransfer?.getData('application/flow-node')
  if (!raw) return
  try {
    const payload = JSON.parse(raw) as { action?: string; nodeType?: FlowNodeType }
    emit('insert', { index: props.index, ...payload })
  } catch {
    // 非本面板的拖拽内容，忽略
  }
}
</script>

<style scoped>
.flow-insert-slot {
  position: relative;
  display: flex;
  align-items: center;
  min-height: 18px;
  margin: 1px 0;
  transition: min-height 0.12s ease;
}
.flow-insert-slot--over {
  min-height: 30px;
}
.slot-trigger {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  height: 100%;
  padding: 0 6px;
  border: 1px dashed #e5e7eb;
  border-radius: 4px;
  background: transparent;
  color: #b0b3b8;
  font-size: 11px;
  line-height: 1;
  cursor: pointer;
  opacity: 0.65;
  transition: opacity 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}
.flow-insert-slot:hover .slot-trigger,
.flow-insert-slot--over .slot-trigger,
.flow-insert-slot--active .slot-trigger,
.slot-trigger:focus-visible {
  opacity: 1;
}
.flow-insert-slot:hover .slot-trigger,
.flow-insert-slot--over .slot-trigger {
  border-color: #2080f0;
  color: #2080f0;
}
.flow-insert-slot--active .slot-trigger {
  border-color: #2080f0;
  background: #eef5ff;
  color: #2080f0;
}
.flow-insert-slot--over .slot-trigger {
  background: #eef5ff;
}
.flow-insert-slot--disabled .slot-trigger {
  cursor: not-allowed;
  opacity: 0;
}
.slot-plus {
  font-size: 13px;
  font-weight: 600;
}
.slot-text {
  white-space: nowrap;
}
</style>
