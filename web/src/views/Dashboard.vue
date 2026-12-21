<template>
  <div class="dashboard">
    <!-- 统计卡片 -->
    <stat-cards :cards="summaryCards" />

    <!-- 图表区 -->
    <n-grid :cols="2" :x-gap="16" class="mt-3">
      <n-gi>
        <n-card title="通过率趋势 (近30天)">
          <v-chart :option="trendOption" style="height: 280px" autoresize />
        </n-card>
      </n-gi>
      <n-gi>
        <n-card title="功能域统计 (近30天)">
          <v-chart v-if="domainStats.length" :option="domainOption" style="height: 280px" autoresize />
          <n-empty v-else description="暂无执行结果" style="height: 280px; justify-content: center" />
        </n-card>
      </n-gi>
    </n-grid>

    <!-- 快捷操作 + 最近执行 -->
    <n-grid :cols="2" :x-gap="16" class="mt-3">
      <n-gi>
        <n-card title="快捷操作">
          <n-space vertical>
            <n-button type="primary" block @click="$router.push('/execution')">
              <template #icon><n-icon><PlayCircle /></n-icon></template>
              快速执行测试
            </n-button>
            <n-button block @click="$router.push('/cases')">
              <template #icon><n-icon><DocumentText /></n-icon></template>
              管理测试用例
            </n-button>
            <n-button block @click="$router.push('/devices')">
              <template #icon><n-icon><HardwareChip /></n-icon></template>
              设备健康检查
            </n-button>
          </n-space>
        </n-card>
      </n-gi>
      <n-gi>
        <n-card title="最近执行">
          <n-list v-if="recentExecutions.length" hoverable>
            <n-list-item v-for="item in recentExecutions" :key="item.id">
              <n-thing>
                <template #header>
                  <n-space align="center">
                    <n-tag :type="item.tagType" size="small">{{ item.statusLabel }}</n-tag>
                    <span>{{ item.batchId }}</span>
                  </n-space>
                </template>
                <template #description>
                  <n-space>
                    <span>{{ item.time }}</span>
                    <span>通过率: {{ item.passRate }}%</span>
                    <span v-if="item.skipped > 0" class="text-secondary">跳过 {{ item.skipped }}</span>
                  </n-space>
                </template>
              </n-thing>
            </n-list-item>
          </n-list>
          <n-empty v-else description="暂无执行记录" />
        </n-card>
      </n-gi>
    </n-grid>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, onMounted } from 'vue'
import {
  NGrid, NGi, NCard, NIcon, NButton, NSpace,
  NList, NListItem, NThing, NTag, NEmpty
} from 'naive-ui'
import VChart from 'vue-echarts'
import '@/utils/echarts'
import {
  DocumentText, PlayCircle, TrendingUp, HardwareChip
} from '@vicons/ionicons5'
import { caseApi, deviceApi, reportApi } from '@/api/client'
import StatCards from '@/components/StatCards.vue'
import {
  buildDomainChartOption,
  overallPassRate,
  toRecentExecutions,
  unwrapList,
  unwrapTotal,
} from '@/utils/reportView'
import type { DomainStatItem, HistoryItemLike, RecentExecution } from '@/utils/reportView'

// FA04: 趋势图数据点（与后端 ReportTrendPoint 对齐）
interface TrendPoint {
  date: string
  total: number
  passed: number
  failed: number
  pass_rate: number
}

const trendData = ref<TrendPoint[]>([])
const domainStats = ref<DomainStatItem[]>([])
const recentExecutions = ref<RecentExecution[]>([])
const totalCases = ref<number | null>(null)
const recentDayExecutions = ref<number | null>(null)
const passRate = ref<number | null>(null)
const onlineDevices = ref<number | null>(null)

const summaryCards = computed(() => [
  {
    label: '总用例数',
    value: totalCases.value ?? '—',
    prefixIcon: DocumentText,
    prefixColor: '#2080f0',
  },
  {
    label: '24 小时内执行',
    value: recentDayExecutions.value ?? '—',
    prefixIcon: PlayCircle,
    prefixColor: '#18a058',
  },
  {
    label: '通过率 (近30天)',
    value: passRate.value ?? '—',
    suffix: passRate.value == null ? '' : '%',
    prefixIcon: TrendingUp,
    prefixColor: '#f0a020',
  },
  {
    label: '在线设备',
    value: onlineDevices.value ?? '—',
    prefixIcon: HardwareChip,
    prefixColor: '#d03050',
  },
])

/** 单个卡片加载失败只影响该卡片（显示 —），不影响其他卡片 */
async function load(label: string, fn: () => Promise<void>): Promise<void> {
  try {
    await fn()
  } catch (e) {
    console.error(`加载${label}失败`, e)
  }
}

onMounted(() => {
  void Promise.all([
    load('趋势数据', async () => {
      trendData.value = unwrapList<TrendPoint>(await reportApi.trend())
    }),
    load('功能域统计', async () => {
      domainStats.value = unwrapList<DomainStatItem>(
        await reportApi.domainStats({ days: 30, page_size: 100 })
      )
    }),
    load('最近执行', async () => {
      const items = unwrapList<HistoryItemLike>(await reportApi.history({ days: 30, page_size: 100 }))
      recentExecutions.value = toRecentExecutions(items)
      passRate.value = overallPassRate(items)
    }),
    load('24 小时内执行数', async () => {
      recentDayExecutions.value = unwrapTotal(await reportApi.history({ days: 1, page_size: 1 }))
    }),
    load('用例总数', async () => {
      totalCases.value = unwrapTotal(await caseApi.list({ page: 1, page_size: 1 }))
    }),
    load('在线设备数', async () => {
      onlineDevices.value = unwrapTotal(await deviceApi.list({ status: 'online', page: 1, page_size: 1 }))
    }),
  ])
})

// 趋势图（基于真实数据渲染，无数据时展示空轴）
const trendOption = computed(() => ({
  tooltip: { trigger: 'axis' },
  grid: { top: 10, right: 20, bottom: 30, left: 50 },
  xAxis: { type: 'category', data: trendData.value.map((p) => p.date) },
  yAxis: { type: 'value', min: 0, max: 100, axisLabel: { formatter: '{value}%' } },
  series: [{
    type: 'line',
    data: trendData.value.map((p) => p.pass_rate),
    smooth: true,
    areaStyle: { opacity: 0.2 },
    itemStyle: { color: '#2080f0' },
  }],
}))

// 功能域统计（按模块，含错误与跳过）
const domainOption = computed(() => buildDomainChartOption(domainStats.value, { horizontal: true }))
</script>
