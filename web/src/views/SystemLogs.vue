<template>
  <div class="system-logs">
    <n-page-header title="系统日志" subtitle="只读查看应用日志，不提供任意文件路径">
      <template #extra>
        <n-space align="center">
          <n-tag :bordered="false" type="info">最新 {{ LOG_LIMIT }} 条</n-tag>
          <n-button :loading="loading" @click="loadLogs">
            <template #icon><n-icon><Refresh /></n-icon></template>
            刷新
          </n-button>
        </n-space>
      </template>
    </n-page-header>

    <n-card class="mt-3">
      <n-space wrap align="center" class="mb-3">
        <n-select
          v-model:value="level"
          :options="levelOptions"
          clearable
          placeholder="全部级别"
          style="width: 140px"
        />
        <n-input
          v-model:value="keyword"
          clearable
          placeholder="搜索日志关键词..."
          style="width: 320px"
          @keyup.enter="loadLogs"
        />
        <n-button type="primary" :loading="loading" @click="loadLogs">查询</n-button>
      </n-space>

      <n-spin :show="loading">
        <n-log :rows="22" :log="logText" />
      </n-spin>
      <n-empty v-if="!loading && lines.length === 0" description="暂无匹配日志" class="mt-3" />
      <div v-if="!loading && lines.length > 0" class="text-secondary text-sm mt-2">
        当前显示 {{ lines.length }} 条，匹配总计 {{ total }} 条
      </div>
    </n-card>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import {
  NPageHeader, NCard, NSpace, NSelect, NInput, NButton, NIcon, NTag, NLog, NSpin, NEmpty, useMessage,
} from 'naive-ui'
import { Refresh } from '@vicons/ionicons5'
import { LOG_LEVELS, logApi, type LogLevel } from '@/api/log'

const LOG_LIMIT = 200
const message = useMessage()
const level = ref<LogLevel | null>(null)
const keyword = ref('')
const lines = ref<string[]>([])
const total = ref(0)
const loading = ref(false)

const levelOptions = LOG_LEVELS.map(value => ({ label: value, value }))
const logText = computed(() => lines.value.join('\n'))

async function loadLogs() {
  if (loading.value) return
  loading.value = true
  try {
    const response = await logApi.list({
      level: level.value || undefined,
      keyword: keyword.value,
      limit: LOG_LIMIT,
    })
    lines.value = response.lines
    total.value = response.total
  } catch (error: any) {
    lines.value = []
    total.value = 0
    message.error('加载系统日志失败: ' + (error?.response?.data?.message || error.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

onMounted(loadLogs)
</script>
