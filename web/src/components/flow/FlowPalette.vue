<template>
  <div class="flow-palette">
    <div class="palette-title">节点面板</div>

    <n-input
      v-model:value="keyword"
      size="small"
      clearable
      placeholder="搜索动作/节点"
      class="palette-search"
    />

    <n-collapse v-model:expanded-names="expandedNames" arrow-placement="right">
      <n-collapse-item v-for="group in filteredGroups" :key="group.group" :name="group.group">
        <template #header>
          <span class="group-title">{{ group.group }}</span>
        </template>
        <div class="palette-items">
          <div
            v-for="item in group.items"
            :key="item.key"
            class="palette-item"
            :class="{ 'palette-item--node': item.kind === 'node' }"
            draggable="true"
            :title="`拖入画布/插入点，或点击插入：${item.label}`"
            @dragstart="onDragStart($event, item)"
            @click="emit('add', item)"
          >
            {{ item.label }}
          </div>
        </div>
      </n-collapse-item>
    </n-collapse>

    <div v-if="!filteredGroups.length" class="palette-empty">没有匹配的动作</div>

    <div class="palette-tip">
      先点行间“插入步骤”再点动作 = 插入到该位置；未选插入点时点击 = 追加到末尾。
      也可直接拖入画布或插入点。
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NCollapse, NCollapseItem, NInput } from 'naive-ui'
import { PALETTE_GROUPS, filterPaletteGroups } from '@/utils/flow'
import type { PaletteItem } from '@/utils/flow'

const emit = defineEmits<{ (event: 'add', item: PaletteItem): void }>()

const keyword = ref('')
const filteredGroups = computed(() => filterPaletteGroups(keyword.value))
const expandedNames = ref<string[]>(PALETTE_GROUPS.map((group) => group.group))

watch(filteredGroups, (groups) => {
  expandedNames.value = groups.map((group) => group.group)
})

function onDragStart(event: DragEvent, item: PaletteItem) {
  if (!event.dataTransfer) return
  event.dataTransfer.effectAllowed = 'move'
  event.dataTransfer.setData(
    'application/flow-node',
    JSON.stringify({ action: item.action, nodeType: item.nodeType }),
  )
}
</script>

<style scoped>
.flow-palette {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 8px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
  overflow-y: auto;
}
.palette-title {
  font-weight: 600;
  font-size: 13px;
  margin-bottom: 6px;
}
.palette-search {
  margin-bottom: 6px;
}
.group-title {
  font-size: 13px;
  font-weight: 500;
}
.palette-items {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.palette-item {
  padding: 3px 8px;
  border: 1px solid #d9d9d9;
  border-radius: 4px;
  background: #fafafa;
  font-size: 12px;
  cursor: grab;
  user-select: none;
}
.palette-item:hover {
  border-color: #2080f0;
  color: #2080f0;
}
.palette-item--node {
  background: #f5f0ff;
  border-color: #d3c4ff;
}
.palette-empty {
  margin-top: 8px;
  color: #999;
  font-size: 12px;
}
.palette-tip {
  margin-top: 8px;
  color: #999;
  font-size: 11px;
  line-height: 1.5;
}
</style>
