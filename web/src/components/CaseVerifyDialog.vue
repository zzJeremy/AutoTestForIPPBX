<template>
  <n-modal
    v-model:show="visible"
    preset="card"
    title="校验执行用例"
    style="width: 780px"
    :mask-closable="false"
  >
    <n-space vertical size="medium">
      <n-descriptions :column="3" label-placement="left" bordered size="small">
        <n-descriptions-item label="用例ID">
          <span class="mono">{{ row?.case_id || '—' }}</span>
        </n-descriptions-item>
        <n-descriptions-item label="用例名称">{{ row?.case_name || '—' }}</n-descriptions-item>
        <n-descriptions-item label="用例状态">
          <n-tag :type="caseStatusTagType" size="small" bordered>{{ row?.status || '—' }}</n-tag>
        </n-descriptions-item>
        <n-descriptions-item label="所属模块">{{ row?.module || '—' }}</n-descriptions-item>
        <n-descriptions-item label="优先级">{{ row?.priority || '—' }}</n-descriptions-item>
        <n-descriptions-item label="所属方案">
          <span class="mono">{{ planId }}</span>
        </n-descriptions-item>
      </n-descriptions>

      <n-alert v-if="inactiveWarning" type="warning" :show-icon="false">
        该用例当前状态为「{{ row?.status }}」，仅「已激活」用例会实际执行；直接校验会记为 SKIPPED。
        如需真实执行，请先在「查看/编辑」中把状态改为已激活（case-spec 用例需先审批）后重试。
      </n-alert>

      <n-form label-placement="left" label-width="90" :disabled="phase === 'running'">
        <n-form-item label="执行设备">
          <n-select
            v-model:value="deviceId"
            :options="deviceOptions"
            :loading="devicesLoading"
            filterable
            clearable
            placeholder="选择被测设备"
            style="width: 100%"
          />
        </n-form-item>
      </n-form>
      <div class="hint">
        仅提交这一条用例；用例自带的主叫/被叫设备绑定优先，未绑定时使用这里的设备。
        真实设备执行会产生呼叫/配置校验等实际动作，请确认设备空闲。
      </div>

      <!-- 执行进度 / 结果 -->
      <template v-if="phase !== 'idle'">
        <n-divider title-placement="left" style="margin: 0">
          {{ phase === 'done' ? '校验结果' : '执行进度' }}
        </n-divider>

        <n-space align="center" justify="space-between">
          <n-space align="center">
            <n-tag :type="statusTagType" size="small">{{ statusLabel }}</n-tag>
            <span class="mono">批次 {{ batchId }}</span>
            <span v-if="elapsedText" class="hint">{{ elapsedText }}</span>
          </n-space>
          <span v-if="counts.total" class="hint">
            共 {{ counts.total }} 条：通过 {{ counts.passed }} / 失败 {{ counts.failed }} / 错误 {{ counts.errors }} / 跳过 {{ counts.skipped }}
          </span>
        </n-space>
        <n-progress
          type="line"
          :percentage="Math.min(100, Math.max(0, counts.progress))"
          :processing="phase === 'running'"
          :status="progressStatus"
        />

        <n-alert v-if="phase === 'done' && result" :type="resultAlertType" :title="`用例${resultStatusLabel}`">
          <n-space vertical size="small">
            <span>步骤：{{ result.step_name || '—' }}</span>
            <span v-if="result.duration != null">耗时：{{ result.duration }} 秒</span>
            <span v-if="result.error_message">原因：{{ result.error_message }}</span>
            <span v-if="result.actual_result">实际结果：{{ result.actual_result }}</span>
            <span v-if="result.status === 'skipped'">
              提示：跳过通常是用例未激活、号码不可自愈或设备资源被占用，修正后重新校验即可。
            </span>
          </n-space>
        </n-alert>
        <n-alert v-if="pollError" type="error" :show-icon="false">{{ pollError }}</n-alert>
      </template>
    </n-space>

    <template #action>
      <n-space align="center" justify="space-between" style="width: 100%">
        <span class="hint">校验执行复用正式执行管线，结果可在执行监控/报告中复查。</span>
        <n-space>
          <template v-if="phase === 'running'">
            <n-button :loading="stopping" @click="handleStop">停止校验</n-button>
            <n-button @click="handleClose">关闭窗口</n-button>
          </template>
          <template v-else-if="phase === 'done' || phase === 'error'">
            <n-button @click="goExecution">查看执行详情</n-button>
            <n-button :loading="running" @click="startVerify">重新校验</n-button>
            <n-button type="primary" @click="handleClose">关闭</n-button>
          </template>
          <template v-else>
            <n-button @click="handleClose">取消</n-button>
            <n-button
              type="primary"
              :disabled="!row?.test_case_id || !deviceId"
              :loading="running"
              @click="startVerify"
            >
              开始校验
            </n-button>
          </template>
        </n-space>
      </n-space>
    </template>
  </n-modal>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  NModal, NSpace, NDescriptions, NDescriptionsItem, NTag, NAlert, NForm, NFormItem,
  NSelect, NButton, NDivider, NProgress, useMessage, useDialog,
} from 'naive-ui'
import type { TagProps } from 'naive-ui'
import { testApi } from '@/api/execution'
import { getExecutionRunErrorMessage } from '@/types/execution'
import type {
  ExecutionStatusResponse,
  TestResultItem,
  TestResultQueryParams,
} from '@/types/execution'
import type { PlanCaseRow } from '@/types/plan'
import {
  type TagType,
  buildSingleCaseVerifyNotes,
  getExecutionStatusLabel,
  getExecutionStatusTagType,
  getResultStatusLabel,
  getResultStatusTagType,
  isTerminalExecutionStatus,
  pickCaseResult,
  VERIFY_CLOSE_RUNNING_HINT,
} from '@/utils/executionVerify'
import { statusColorMap } from '@/constants/caseOptions'
import { useExecutionDevices } from '@/composables/useExecutionDevices'

const props = defineProps<{
  show: boolean
  row: PlanCaseRow | null
  planId: string
  planDeviceId?: number | null
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
}>()

const message = useMessage()
const dialog = useDialog()
const router = useRouter()

const visible = computed({
  get: () => props.show,
  set: (value: boolean) => emit('update:show', value),
})

const phase = ref<'idle' | 'running' | 'done' | 'error'>('idle')
const {
  devices,
  loading: devicesLoading,
  deviceOptions,
  loadWithMessage: loadDevices,
} = useExecutionDevices()
const deviceId = ref<number | null>(null)
const running = ref(false)
const stopping = ref(false)
const batchId = ref('')
const executionId = ref<number | null>(null)
const status = ref<string>('')
const result = ref<TestResultItem | null>(null)
const pollError = ref('')
const startedAt = ref<number | null>(null)
const nowTick = ref(Date.now())

const counts = reactive({
  progress: 0,
  total: 0,
  passed: 0,
  failed: 0,
  errors: 0,
  skipped: 0,
})

let pollTimer: ReturnType<typeof setInterval> | null = null
let tickTimer: ReturnType<typeof setInterval> | null = null
let pollFailures = 0

const MAX_WAIT_MS = 20 * 60 * 1000
const POLL_INTERVAL_MS = 2000

const caseStatusTagType = computed<TagProps['type']>(() =>
  (statusColorMap[props.row?.status || ''] || 'default') as TagProps['type'])

const inactiveWarning = computed(() => Boolean(props.row?.status) && props.row?.status !== '已激活')

const skippedOnly = computed(() =>
  phase.value === 'done' && result.value?.status === 'skipped')
const statusLabel = computed(() =>
  skippedOnly.value ? '未执行（跳过）' : getExecutionStatusLabel(status.value))
const statusTagType = computed<TagProps['type']>(() =>
  (skippedOnly.value ? 'warning' : getExecutionStatusTagType(status.value)) as TagProps['type'])

const resultStatusLabel = computed(() => getResultStatusLabel(result.value?.status))
const resultAlertType = computed<'success' | 'warning' | 'error' | 'info'>(() => {
  const type = getResultStatusTagType(result.value?.status) as TagType
  if (type === 'success') return 'success'
  if (type === 'error') return 'error'
  if (type === 'warning') return 'warning'
  return 'info'
})

const progressStatus = computed<'default' | 'success' | 'error' | 'warning'>(() => {
  if (phase.value === 'running') return 'default'
  if (skippedOnly.value) return 'warning'
  if (status.value === 'passed') return 'success'
  if (status.value === 'failed' || status.value === 'error') return 'error'
  if (status.value === 'cancelled' || status.value === 'timeout') return 'warning'
  return 'default'
})

const elapsedText = computed(() => {
  if (!startedAt.value) return ''
  const seconds = Math.max(0, Math.round((nowTick.value - startedAt.value) / 1000))
  return `已耗时 ${seconds}s`
})

const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  if (tickTimer) {
    clearInterval(tickTimer)
    tickTimer = null
  }
}

const applyStatus = (data: ExecutionStatusResponse) => {
  status.value = String(data.status || '')
  counts.progress = Number(data.progress) || 0
  counts.total = Number(data.total) || 0
  counts.passed = Number(data.passed) || 0
  counts.failed = Number(data.failed) || 0
  counts.errors = Number(data.errors) || 0
  counts.skipped = Number(data.skipped) || 0
}

const loadResult = async () => {
  const execId = executionId.value
  if (execId === null) return
  try {
    const testCaseId = props.row?.test_case_id
    const params: TestResultQueryParams = { page: 1, page_size: 100 }
    if (typeof testCaseId === 'number' && testCaseId > 0) {
      params.test_case_id = testCaseId
    }
    // 只取当前用例的结果（单次请求，不拉全量批次结果）
    const resp = await testApi.results(execId, params)
    const items = resp.success && resp.data?.items ? resp.data.items : []
    result.value = pickCaseResult(items, testCaseId)
  } catch (error) {
    console.warn('Failed to load verify result:', error)
  }
}

const finish = async () => {
  stopPolling()
  phase.value = 'done'
  counts.progress = 100
  await loadResult()
}

const pollOnce = async () => {
  if (!batchId.value) return
  try {
    const resp = await testApi.status(batchId.value)
    pollFailures = 0
    pollError.value = ''
    if (resp && typeof resp === 'object' && 'status' in resp) {
      applyStatus(resp)
      if (isTerminalExecutionStatus(String(resp.status))) {
        await finish()
        return
      }
    }
    if (startedAt.value && Date.now() - startedAt.value > MAX_WAIT_MS) {
      stopPolling()
      phase.value = 'error'
      pollError.value = '等待执行结果超时（20 分钟），请到执行监控查看批次状态。'
    }
  } catch (error) {
    pollFailures += 1
    if (pollFailures >= 3) {
      pollError.value = `状态查询连续失败：${(error as Error)?.message || '网络异常'}`
    }
  }
}

const startPolling = () => {
  stopPolling()
  startedAt.value = Date.now()
  nowTick.value = Date.now()
  tickTimer = setInterval(() => {
    nowTick.value = Date.now()
  }, 1000)
  pollTimer = setInterval(pollOnce, POLL_INTERVAL_MS)
  pollOnce()
}

const startVerify = async () => {
  const row = props.row
  if (!row?.test_case_id) {
    message.warning('该用例在用例库中已不存在，无法校验执行')
    return
  }
  if (!deviceId.value) {
    message.warning('请先选择执行设备')
    return
  }
  running.value = true
  result.value = null
  pollError.value = ''
  stopPolling()
  try {
    const resp = await testApi.run({
      test_case_ids: [row.test_case_id],
      device_id: deviceId.value,
      triggered_by: 'web',
      notes: buildSingleCaseVerifyNotes(props.planId, row.case_id || String(row.test_case_id)),
    })
    if (!resp.success || !resp.data?.batch_id) {
      message.error(resp.message || '提交校验执行失败')
      return
    }
    batchId.value = resp.data.batch_id
    executionId.value = resp.data.execution_id ?? null
    status.value = resp.data.status || 'pending'
    counts.progress = 0
    counts.total = 1
    counts.passed = 0
    counts.failed = 0
    counts.errors = 0
    counts.skipped = 0
    phase.value = 'running'
    message.success(`已提交校验执行，批次：${batchId.value}`)
    startPolling()
  } catch (error) {
    message.error(getExecutionRunErrorMessage(error))
  } finally {
    running.value = false
  }
}

const handleStop = () => {
  if (!batchId.value) return
  dialog.warning({
    title: '停止校验执行',
    content: '确定停止当前校验批次？已执行部分会保留结果。',
    positiveText: '停止',
    negativeText: '继续执行',
    onPositiveClick: async () => {
      stopping.value = true
      try {
        const resp = await testApi.stop(batchId.value)
        if (resp.success) {
          message.success('已请求停止，等待执行器收尾')
        } else {
          message.error(resp.message || '停止失败')
        }
      } catch (error) {
        message.error(`停止失败：${(error as Error)?.message || '未知错误'}`)
      } finally {
        stopping.value = false
      }
    },
  })
}

const goExecution = () => {
  if (!batchId.value) return
  closeImmediately()
  router.push({ name: 'execution', query: { batch_id: batchId.value } })
}

const closeImmediately = () => {
  stopPolling()
  visible.value = false
}

const handleClose = () => {
  if (phase.value === 'running' && batchId.value) {
    dialog.warning({
      title: '关闭校验窗口',
      content: VERIFY_CLOSE_RUNNING_HINT,
      positiveText: '关闭',
      negativeText: '留在此页',
      onPositiveClick: closeImmediately,
    })
    return
  }
  closeImmediately()
}

const initialize = () => {
  phase.value = 'idle'
  batchId.value = ''
  executionId.value = null
  status.value = ''
  result.value = null
  pollError.value = ''
  startedAt.value = null
  pollFailures = 0
  counts.progress = 0
  counts.total = 0
  counts.passed = 0
  counts.failed = 0
  counts.errors = 0
  counts.skipped = 0
  stopPolling()
  deviceId.value = props.planDeviceId ?? null
  loadDevices()
}

watch(
  () => props.show,
  (value) => {
    if (value) initialize()
  },
  { immediate: true },
)

watch(devices, (list) => {
  if (deviceId.value && !list.some((item) => item.id === deviceId.value)) {
    deviceId.value = null
  }
  if (!deviceId.value && list.length === 1) {
    deviceId.value = list[0].id
  }
})

onBeforeUnmount(() => {
  stopPolling()
})
</script>

<style scoped>
.hint { font-size: 12px; color: #888; line-height: 1.6; }
.mono { font-family: monospace; }
</style>
