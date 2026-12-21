<template>
  <div class="signaling-trace">
    <n-page-header title="信令监控" subtitle="SIP/SS7 信令跟踪与 PCAP 下载">
      <template #extra>
        <n-space>
          <n-input
            v-model:value="pcapFilename"
            placeholder="signaling_trace.pcap"
            style="width: 220px"
            :disabled="downloading"
          />
          <n-button type="primary" :loading="downloading" :disabled="downloading" @click="downloadPcap">
            <template #icon><n-icon><Download /></n-icon></template>
            下载 PCAP
          </n-button>
        </n-space>
      </template>
    </n-page-header>

    <n-grid :cols="2" :x-gap="16" class="mt-3">
      <!-- SIP 信令 -->
      <n-gi>
        <n-card title="SIP 信令">
          <n-data-table
            :columns="sipColumns"
            :data="sipTraces"
            :row-props="getRowProps"
            :max-height="400"
            :bordered="false"
            size="small"
          >
            <template #empty>
              <n-empty description="暂无 SIP 信令数据" />
            </template>
          </n-data-table>
        </n-card>
      </n-gi>

      <!-- SS7 信令 -->
      <n-gi>
        <n-card title="SS7/ISUP 信令">
          <n-empty description="暂无 SS7 信令数据" />
        </n-card>
      </n-gi>
    </n-grid>

    <!-- 详情面板 -->
    <n-card v-if="selectedTrace" title="消息详情" class="mt-3">
      <n-descriptions :column="2" label-placement="left" bordered>
        <n-descriptions-item label="协议">{{ selectedTrace.protocol }}</n-descriptions-item>
        <n-descriptions-item label="方向">
          <n-tag :type="selectedTrace.direction === 'outgoing' ? 'info' : 'success'" size="small">
            {{ selectedTrace.direction === 'outgoing' ? '发送' : '接收' }}
          </n-tag>
        </n-descriptions-item>
        <n-descriptions-item label="源地址">{{ selectedTrace.sourceIp }}:{{ selectedTrace.sourcePort }}</n-descriptions-item>
        <n-descriptions-item label="目的地址">{{ selectedTrace.destIp }}:{{ selectedTrace.destPort }}</n-descriptions-item>
        <n-descriptions-item label="方法/状态">
          <n-tag :type="getStatusType(selectedTrace.statusCode)" size="small">
            {{ selectedTrace.method }} {{ selectedTrace.statusCode }}
          </n-tag>
        </n-descriptions-item>
        <n-descriptions-item label="时间">{{ selectedTrace.timestamp }}</n-descriptions-item>
        <n-descriptions-item label="原始消息" :span="2">
          <n-code :code="selectedTrace.rawMessage" language="text" />
        </n-descriptions-item>
      </n-descriptions>
    </n-card>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import {
  NPageHeader, NGrid, NGi, NCard, NDataTable, NEmpty,
  NButton, NSpace, NIcon, NInput, NTag, NDescriptions, NDescriptionsItem, NCode, useMessage
} from 'naive-ui'
import { Download } from '@vicons/ionicons5'
import type { DataTableColumns } from 'naive-ui'
import { apiClient } from '@/api/core'
import { triggerBlobDownload } from '@/utils/format'

const message = useMessage()

interface SipTrace {
  id: number
  protocol: string
  direction: 'incoming' | 'outgoing'
  sourceIp: string
  sourcePort: number
  destIp: string
  destPort: number
  method: string
  statusCode: number | null
  rawMessage: string
  timestamp: string
}

const selectedTrace = ref<SipTrace | null>(null)
const pcapFilename = ref('signaling_trace.pcap')
const downloading = ref(false)

const sipColumns: DataTableColumns<SipTrace> = [
  { title: '时间', key: 'timestamp', width: 80, render: (row) => row.timestamp.split('T')[1]?.split('.')[0] || '' },
  {
    title: '方向',
    key: 'direction',
    width: 60,
    render: (row) => row.direction === 'outgoing' ? '→' : '←'
  },
  { title: '方法', key: 'method', width: 80 },
  {
    title: '状态',
    key: 'statusCode',
    width: 60,
    render: (row) => row.statusCode || '-'
  },
  { title: '源', key: 'sourceIp', width: 120 },
  { title: '目的', key: 'destIp', width: 120 },
]

const sipTraces = ref<SipTrace[]>([])

const getRowProps = (row: SipTrace) => ({
  style: 'cursor: pointer;',
  onClick: () => {
    selectedTrace.value = row
  },
})

const getStatusType = (code: number | null) => {
  if (!code) return 'default'
  if (code < 200) return 'info'
  if (code < 300) return 'success'
  if (code < 400) return 'warning'
  return 'error'
}

const downloadPcap = async () => {
  const filename = pcapFilename.value.trim()
  if (!/^[^/\\]+\.pcap$/i.test(filename)) {
    message.warning('请输入有效的 PCAP 文件名（仅文件名，并以 .pcap 结尾）')
    return
  }
  if (downloading.value) return

  downloading.value = true
  try {
    const blob = await apiClient.get<Blob>(
      `/signaling/pcap/${encodeURIComponent(filename)}`,
      { responseType: 'blob' },
    )
    triggerBlobDownload(blob, filename)
    message.success('PCAP 数据已导出')
  } catch (error: any) {
    console.error('Failed to download PCAP:', error)
    message.error('下载 PCAP 失败: ' + (error.message || '未知错误'))
  } finally {
    downloading.value = false
  }
}
</script>
