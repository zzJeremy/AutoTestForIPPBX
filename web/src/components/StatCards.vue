<template>
  <n-grid :cols="cols" :x-gap="xGap" :y-gap="yGap">
    <n-gi v-for="card in cards" :key="card.label">
      <n-card>
        <n-statistic :label="card.label" :value="card.value" :suffix="card.suffix">
          <template v-if="card.prefixIcon" #prefix>
            <n-icon :color="card.prefixColor"><component :is="card.prefixIcon" /></n-icon>
          </template>
          <template v-if="card.mark" #suffix>
            <span :class="card.markClass">{{ card.mark }}</span>
          </template>
        </n-statistic>
      </n-card>
    </n-gi>
  </n-grid>
</template>

<script setup lang="ts">
import type { Component } from 'vue'
import { NGrid, NGi, NCard, NStatistic, NIcon } from 'naive-ui'

export interface StatCard {
  label: string
  value: string | number
  suffix?: string
  /** 状态角标（✓ / ✗ / !） */
  mark?: string
  markClass?: string
  prefixIcon?: Component
  prefixColor?: string
}

withDefaults(defineProps<{
  cards: StatCard[]
  cols?: number
  xGap?: number
  yGap?: number
}>(), {
  cols: 4,
  xGap: 16,
  yGap: 16,
})
</script>
