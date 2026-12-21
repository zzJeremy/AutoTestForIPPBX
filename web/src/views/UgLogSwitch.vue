<template>
  <div class="pbx-switch">
    <n-page-header title="PBX 日志开关" subtitle="按板位热更新 [Logger]；默认 dry-run，需 lease + confirm 才落盘">
      <template #extra>
        <n-space align="center">
          <n-input v-model:value="deviceId" placeholder="设备 ID" style="width: 120px" @keyup.enter="loadBoards" />
          <n-button type="primary" :loading="loading" @click="loadBoards">加载板位</n-button>
          <n-button :loading="loading" @click="loadBoards"><template #icon><n-icon><Refresh /></n-icon></template>刷新</n-button>
        </n-space>
      </template>
    </n-page-header>

    <n-alert type="warning" :show-icon="true" class="mt-3">
      写配置前必须持有设备 lease：`scripts/atip lease &lt;ip&gt; acquire --restore-plan ...`。
      修改 `[Logger]` 为热生效，无需重启守护进程；模块会自动备份并做 SHA256 校验。
    </n-alert>

    <n-card class="mt-3">
      <n-data-table
        size="small"
        :columns="columns"
        :data="boards"
        :loading="loading"
        :row-key="(row: UgLogBoard) => row.id"
        :max-height="520"
      />
      <n-empty v-if="!loading && boards.length === 0" description="暂无板位快照，先加载/探测设备" class="mt-3" />
    </n-card>

    <n-drawer v-model:show="drawerVisible" :width="drawerWidth" placement="right">
      <n-drawer-content :title="`日志开关 · ${current?.board_name || ''}`" closable>
        <n-form label-placement="left" label-width="100">
          <n-form-item label="档位">
            <n-select v-model:value="form.profile" :options="profileOptions" clearable placeholder="选择分级档位" />
          </n-form-item>
          <n-form-item label="disp">
            <n-select v-model:value="form.disp" :options="dispOptions" clearable placeholder="不改输出方式" />
          </n-form-item>
          <n-form-item label="addr">
            <n-input v-model:value="form.addr" placeholder="留空=自动（主控→测试平台，接口板→主控 relay）" />
          </n-form-item>
          <n-form-item label="port">
            <n-input-number v-model:value="form.port" :min="1024" :max="65535" placeholder="留空=自动" style="width: 100%" />
          </n-form-item>
          <n-form-item label="file">
            <n-input v-model:value="form.file" placeholder="disp=1 时填 /examplevendor/... 日志文件" />
          </n-form-item>
          <n-form-item label="dry-run">
            <n-switch v-model:value="form.dry_run" />
          </n-form-item>
          <n-form-item label="确认落盘">
            <n-switch v-model:value="form.confirm" :disabled="form.dry_run" />
          </n-form-item>
          <n-space justify="end">
            <n-button @click="drawerVisible = false">取消</n-button>
            <n-button type="primary" :loading="saving" @click="submit">执行</n-button>
          </n-space>
        </n-form>

        <n-card v-if="result" size="small" class="mt-3" title="执行结果">
          <n-space vertical>
            <n-tag :type="result.ok ? 'success' : 'error'" :bordered="false">
              {{ result.ok ? 'OK' : 'FAIL' }} · {{ result.dry_run ? 'dry-run' : '已落盘' }} · changed={{ result.changed }}
            </n-tag>
            <n-text depth="3">{{ result.host }}</n-text>
            <n-code :code="result.changes.join('\n') || '(无变更)'" language="text" word-wrap />
            <n-text v-if="result.backup_path" depth="3">备份：{{ result.backup_path }}</n-text>
          </n-space>
        </n-card>
      </n-drawer-content>
    </n-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, h, onMounted, reactive, ref } from 'vue'
import {
  NAlert, NButton, NCard, NCode, NDataTable, NDrawer, NDrawerContent, NEmpty, NForm,
  NFormItem, NIcon, NInput, NInputNumber, NPageHeader, NSelect, NSpace, NSwitch,
  NTag, NText, useMessage,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { Refresh } from '@vicons/ionicons5'
import { pbxLogApi, type LoggerUpdatePayload, type LoggerUpdateResult, type UgLogBoard } from '@/api/pbxLog'

const message = useMessage()
const loading = ref(false)
const saving = ref(false)
const deviceId = ref('1')
const boards = ref<UgLogBoard[]>([])
const drawerVisible = ref(false)
const current = ref<UgLogBoard | null>(null)
const result = ref<LoggerUpdateResult | null>(null)
const drawerWidth = computed(() => (window.innerWidth < 1100 ? '92%' : '620px'))

const form = reactive<{
  profile: LoggerUpdatePayload['profile'] | null
  disp: 0 | 1 | 2 | null
  addr: string
  port: number | null
  file: string
  dry_run: boolean
  confirm: boolean
}>({
  profile: 'signaling',
  disp: 2,
  addr: '',
  port: 5514,
  file: '',
  dry_run: true,
  confirm: false,
})

const profileOptions = ['off', 'minimal', 'signaling', 'user_line', 'media', 'normal', 'diag'].map(value => ({ label: value, value }))
const dispOptions = [
  { label: '0 关闭', value: 0 },
  { label: '1 文件', value: 1 },
  { label: '2 网络', value: 2 },
]

function enabledModules(row: UgLogBoard) {
  const modules = (row.logger_config?.modules || {}) as Record<string, number>
  return Object.entries(modules).filter(([, value]) => Number(value) === 1).map(([key]) => key)
}

const columns: DataTableColumns<UgLogBoard> = [
  { title: '板位', key: 'board_name', width: 110 },
  { title: '板型', key: 'board_type', width: 80 },
  { title: 'SSH', key: 'ssh_ip', width: 140, render: row => row.ssh_ip || row.board_ip },
  { title: 'disp', key: 'disp', width: 70, render: row => row.logger_config?.disp ?? '-' },
  {
    title: '已开模块', key: 'modules', minWidth: 240,
    render: row => enabledModules(row).join(', ') || '-',
  },
  {
    title: '问题', key: 'issues', minWidth: 260,
    render: row => (row.issues || []).join('; ') || '-',
  },
  {
    title: '操作', key: 'actions', width: 100,
    render: row => h(NButton, { size: 'small', type: 'primary', quaternary: true, onClick: () => open(row) }, { default: () => '配置' }),
  },
]

async function loadBoards() {
  const id = Number(deviceId.value)
  if (!Number.isFinite(id) || id <= 0) {
    message.warning('请输入有效设备 ID')
    return
  }
  loading.value = true
  try {
    const page = await pbxLogApi.boards({ device_id: id, page: 1, page_size: 200 })
    boards.value = page.items
  } catch (error: any) {
    message.error('加载板位失败: ' + (error?.response?.data?.detail || error.message))
  } finally {
    loading.value = false
  }
}

function open(row: UgLogBoard) {
  current.value = row
  result.value = null
  const cfg = row.logger_config || {}
  form.profile = null
  form.disp = (cfg.disp as 0 | 1 | 2 | undefined) ?? 2
  form.addr = cfg.addr && cfg.addr !== '0.0.0.0' ? String(cfg.addr) : ''
  form.port = null
  form.file = cfg.file && cfg.file !== '/dev/null' ? String(cfg.file) : ''
  form.dry_run = true
  form.confirm = false
  drawerVisible.value = true
}

async function submit() {
  if (!current.value) return
  saving.value = true
  result.value = null
  try {
    const payload: LoggerUpdatePayload = {
      dry_run: form.dry_run,
      confirm: form.confirm,
    }
    if (form.profile) payload.profile = form.profile
    if (form.disp !== null && form.disp !== undefined) payload.disp = form.disp
    if (form.addr?.trim()) payload.addr = form.addr.trim()
    if (form.port) payload.port = form.port
    if (form.file?.trim()) payload.file = form.file.trim()
    result.value = await pbxLogApi.updateLogger(current.value.id, payload)
    message.success(result.value.dry_run ? 'dry-run 完成' : '配置已写入并校验')
    if (!result.value.dry_run) await loadBoards()
  } catch (error: any) {
    message.error('执行失败: ' + (error?.response?.data?.detail || error.message))
  } finally {
    saving.value = false
  }
}

onMounted(loadBoards)
</script>

<style scoped>
.mt-3 { margin-top: 12px; }
</style>
