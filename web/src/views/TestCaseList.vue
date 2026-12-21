<template>
  <div class="test-case-list">
    <n-page-header title="用例管理" subtitle="管理测试用例">
      <template #extra>
        <n-space>
          <n-button @click="downloadTemplate">
            <template #icon><n-icon><Download /></n-icon></template>
            下载模板
          </n-button>
          <n-button @click="openImportDialog">
            <template #icon><n-icon><CloudUpload /></n-icon></template>
            导入Excel
          </n-button>
          <n-button @click="handleExport">
            <template #icon><n-icon><CloudDownload /></n-icon></template>
            导出Excel
          </n-button>
          <n-button type="primary" @click="openCreateModal">
            <template #icon><n-icon><Add /></n-icon></template>
            新建用例
          </n-button>
        </n-space>
      </template>
    </n-page-header>

    <!-- 筛选栏 -->
    <n-card class="mt-3">
      <n-space wrap>
        <n-input
          v-model:value="filters.keyword"
          placeholder="搜索用例..."
          clearable
          style="width: 200px"
          @keyup.enter="loadCases"
        >
          <template #prefix><n-icon><Search /></n-icon></template>
        </n-input>
        <n-select
          v-model:value="filters.module"
          :options="dropdowns.module"
          placeholder="模块"
          clearable
          style="width: 130px"
        />
        <n-select
          v-model:value="filters.status"
          :options="dropdowns.status"
          placeholder="状态"
          clearable
          style="width: 120px"
        />
        <n-select
          v-model:value="filters.case_type"
          :options="dropdowns.case_type"
          placeholder="用例类型"
          clearable
          style="width: 120px"
        />
        <n-select
          v-model:value="filters.priority"
          :options="dropdowns.priority"
          placeholder="优先级"
          clearable
          style="width: 120px"
        />
        <n-select
          v-model:value="filters.device_model"
          :options="dropdowns.device_model"
          placeholder="设备型号"
          clearable
          style="width: 130px"
        />
        <n-select
          v-model:value="filters.protocol"
          :options="dropdowns.protocol"
          placeholder="协议"
          clearable
          style="width: 120px"
        />
        <n-select
          v-model:value="filters.scenario_id"
          :options="scenarioOptions"
          placeholder="场景模板"
          clearable
          filterable
          style="width: 180px"
        />
        <n-select
          v-model:value="filters.spec_review_status"
          :options="specReviewOptions"
          placeholder="场景评审"
          clearable
          style="width: 130px"
        />
        <n-button type="primary" @click="loadCases">查询</n-button>
        <n-button @click="resetFilters">重置</n-button>
      </n-space>
    </n-card>

    <!-- 执行设备：默认设备（未绑定设备的用例使用）；用例级绑定优先 -->
    <n-card class="mt-2 execution-device-card" size="small">
      <template #header>
        <n-space align="center" justify="space-between" style="width: 100%">
          <span>默认执行设备</span>
          <n-tag type="info" size="small">当前：{{ currentExecutionDeviceLabel }}</n-tag>
        </n-space>
      </template>
      <n-space vertical>
        <n-space align="center" wrap>
          <n-select
            v-model:value="selectedDeviceId"
            :options="executionDeviceOptions"
            :loading="devicesLoading"
            :disabled="devicesLoading && executionDevices.length === 0"
            filterable
            placeholder="选择被测设备"
            aria-label="默认执行设备"
            style="width: 420px"
          />
          <n-button size="small" :loading="devicesLoading" @click="loadExecutionDevices">
            刷新设备
          </n-button>
        </n-space>
        <n-alert v-if="deviceNotice" :type="deviceNoticeType" :title="deviceNotice" />
        <div class="device-hint">
          未绑定设备的用例使用此默认设备；用例上绑定了主叫/被叫设备（多设备对呼）的用例按绑定执行。
          仅提交设备 ID，凭据由服务端解析。
        </div>
        <n-space align="center" wrap>
          <n-button
            size="small"
            type="primary"
            ghost
            :loading="autoFilling"
            :disabled="executionDisabled || checkedRowKeys.length === 0"
            @click="handleAutoFillNumbers"
          >
            从设备填充号码（{{ checkedRowKeys.length }}）
          </n-button>
          <span class="device-hint">
            勾选用例后，从此设备读取可注册号码与出局字冠自动填入；换测另一台设备时重跑即可，无需手改用例。
          </span>
        </n-space>
      </n-space>
    </n-card>

    <!-- 表格 -->
    <n-card class="mt-2">
      <test-case-table
        v-if="showTable"
        :cases="cases"
        :loading="loading"
        :executing="executing"
        :execution-disabled="executionDisabled"
        :checked-row-keys="checkedRowKeys"
        :pagination="pagination"
        @check="handleCheck"
        @execute="executeSelected"
        @batch-status="handleBatchStatus"
        @edit="openEditModal"
        @flow="openFlowEditor"
        @delete="handleDelete"
      />
    </n-card>

    <!-- 新建/编辑用例对话框（表单字段与方案页用例编辑弹窗共用 CaseFormFields） -->
    <n-modal v-model:show="showForm" preset="card" :title="isEdit ? '编辑测试用例' : '新建测试用例'" style="width: 960px">
      <n-scrollbar style="max-height: 70vh">
        <case-form-fields
          :form="formData"
          :dropdowns="dropdowns"
          :device-options="executionDeviceOptions"
          :devices-loading="devicesLoading"
          @mark-precondition-edited="markPreconditionEdited"
          @regenerate-precondition="regeneratePrecondition"
          @sync-numbers="syncNumbersToSteps"
        />
      </n-scrollbar>
      <template #action>
        <n-space>
          <n-button @click="showForm = false">取消</n-button>
          <n-button type="primary" :loading="submitting" @click="handleSubmit">
            {{ isEdit ? '保存' : '创建' }}
          </n-button>
        </n-space>
      </template>
    </n-modal>

    <!-- 导入对话框 -->
    <n-modal v-model:show="showImport" preset="card" title="导入测试用例" style="width: 560px">
      <n-space vertical>
        <n-upload
          :max="1"
          accept=".json,.xlsx"
          :custom-request="handleImportUpload"
          @change="handleFileChange"
        >
          <n-button>选择文件（.json 或 .xlsx）</n-button>
        </n-upload>
        <n-space v-if="importResult" vertical>
          <n-alert
            :type="importResult.failed_count > 0 ? 'warning' : 'success'"
            :title="`导入完成: ${importResult.success_count} 成功, ${importResult.failed_count} 失败`"
          >
            <n-scrollbar style="max-height: 200px">
              <div v-for="err in importResult.errors" :key="err.row" style="font-size: 12px; color: #d03050">
                第 {{ err.row }} 行: {{ err.message }}
              </div>
            </n-scrollbar>
          </n-alert>
        </n-space>
      </n-space>
      <template #action>
        <n-space>
          <n-button @click="handleValidate">仅校验</n-button>
          <n-button @click="showImport = false; importResult = null">关闭</n-button>
        </n-space>
      </template>
    </n-modal>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import {
  NPageHeader, NCard, NSpace, NButton, NIcon,
  NInput, NSelect, NModal, NAlert, NUpload, NScrollbar,
  useMessage
} from 'naive-ui'
import { Add, Search, CloudUpload, CloudDownload, Download } from '@vicons/ionicons5'
import { useTestCaseList } from '@/composables/useTestCaseList'
import { useExecutionDevices } from '@/composables/useExecutionDevices'
import TestCaseTable from '@/views/TestCaseTable.vue'
import CaseFormFields from '@/components/CaseFormFields.vue'
import { testApi } from '@/api/execution'
import { caseApi, type ScenarioTemplate } from '@/api/case'
import {
  formatExecutionDeviceLabel,
  getDeviceListLoadErrorMessage,
} from '@/api/device'
import { errorText } from '@/utils/format'
import {
  buildExecutionRequest,
  getExecutionRunErrorMessage,
} from '@/types/execution'

const message = useMessage()
const router = useRouter()
const route = useRoute()

const {
  loading,
  submitting,
  executing,
  isEdit,
  checkedRowKeys,
  showForm,
  showImport,
  importResult,
  formData,
  dropdowns,
  filters,
  cases,
  pagination,
  loadDropdowns,
  loadCases,
  resetFilters,
  handleCheck,
  handleBatchStatus,
  downloadTemplate,
  handleExport,
  openCreateModal,
  openEditModal,
  openEditById,
  markPreconditionEdited,
  regeneratePrecondition,
  syncNumbersToSteps,
  handleSubmit,
  handleDelete,
  openImportDialog,
  handleFileChange,
  handleImportUpload,
  handleValidate,
} = useTestCaseList()

/** 列表行直达流程图编辑页（新页面 /cases/:id/flow） */
function openFlowEditor(row: { id: number }) {
  router.push(`/cases/${row.id}/flow`)
}

const showTable = ref(true)
const selectedDeviceId = ref<number | null>(null)
const deviceNotice = ref<string | null>(null)
const deviceNoticeType = ref<'error' | 'warning'>('warning')
const scenarioTemplates = ref<ScenarioTemplate[]>([])
const specReviewOptions = [
  { label: 'AI 草稿', value: 'ai_draft' },
  { label: '已确认', value: 'confirmed' },
  { label: '已审批', value: 'approved' },
  { label: '无效', value: 'invalid' },
  { label: '旧版', value: 'legacy' },
]
const scenarioOptions = computed(() => scenarioTemplates.value.map((item) => ({
  label: `${item.display_name} (${item.id})`,
  value: item.id,
})))

const loadScenarioTemplates = async () => {
  try {
    const resp = await caseApi.scenarioTemplates()
    if (resp.success) scenarioTemplates.value = resp.data
  } catch (error) {
    console.warn('Failed to load scenario templates:', error)
  }
}

const {
  devices: executionDevices,
  loading: devicesLoading,
  deviceOptions: executionDeviceOptions,
  load: loadDevices,
} = useExecutionDevices()
const currentExecutionDevice = computed(() => (
  executionDevices.value.find((device) => device.id === selectedDeviceId.value) || null
))
const executionDisabled = computed(() => devicesLoading.value || !selectedDeviceId.value)
const currentExecutionDeviceLabel = computed(() => {
  if (devicesLoading.value) return '加载中'
  if (currentExecutionDevice.value) return formatExecutionDeviceLabel(currentExecutionDevice.value)
  return executionDevices.value.length > 0 ? '未选择' : '未配置'
})

const loadExecutionDevices = async () => {
  deviceNotice.value = null
  try {
    await loadDevices()
    if (executionDevices.value.length === 0) {
      deviceNoticeType.value = 'warning'
      deviceNotice.value = '暂无可用设备，请先到设备管理添加被测设备；配置前无法执行用例。'
      selectedDeviceId.value = null
    } else if (
      selectedDeviceId.value === null ||
      !executionDevices.value.some((device) => device.id === selectedDeviceId.value)
    ) {
      // 唯一设备自动选中；多台设备时默认选第一台（可改选），保证未绑定用例有默认设备
      selectedDeviceId.value = executionDevices.value[0].id
    }
  } catch (error) {
    deviceNoticeType.value = 'error'
    deviceNotice.value = getDeviceListLoadErrorMessage(error)
    message.error(deviceNotice.value)
  }
}

const autoFilling = ref(false)

const handleAutoFillNumbers = async () => {
  if (checkedRowKeys.value.length === 0) {
    message.warning('请先勾选要填充的用例')
    return
  }
  const device = currentExecutionDevice.value
  if (!device) {
    message.warning('请先选择默认执行设备')
    return
  }
  autoFilling.value = true
  try {
    const resp = await caseApi.autoFillNumbers({
      case_ids: [...checkedRowKeys.value],
      device_id: device.id,
      overwrite: false,
    })
    if (resp.success) {
      const data = resp.data
      message.success(
        `已从「${device.name}」填充 ${data.filled.length} 条用例号码；跳过 ${data.skipped.length} 条`,
      )
      loadCases()
    } else {
      message.error(resp.message || '自动填充失败')
    }
  } catch (error) {
    message.error('自动填充失败: ' + errorText(error))
  } finally {
    autoFilling.value = false
  }
}

const executeSelected = async () => {
  if (checkedRowKeys.value.length === 0) {
    message.warning('请先勾选要执行的用例')
    return
  }
  if (executing.value) return
  const device = currentExecutionDevice.value
  if (!device) {
    message.warning('请先选择默认执行设备')
    return
  }

  executing.value = true
  try {
    const resp = await testApi.run(buildExecutionRequest(
      [...checkedRowKeys.value],
      device.id,
      {
        triggered_by: 'web',
        notes: `Web 触发 - ${new Date().toLocaleString()}`,
      },
    ))
    const batchId = resp.data?.batch_id
    if (resp.success && batchId) {
      message.success(`已提交执行，批次号：${batchId}`)
      checkedRowKeys.value = []
      router.push({
        name: 'execution',
        query: {
          batch_id: batchId,
          device_id: String(device.id),
          device_label: formatExecutionDeviceLabel(device),
        },
      })
      return
    }
    message.error('提交执行失败：请检查用例与设备配置，或稍后重试')
  } catch (error) {
    message.error(getExecutionRunErrorMessage(error))
  } finally {
    executing.value = false
  }
}

// 深链 /cases?edit=<id>：从用例详情/方案明细跳转过来时直接打开编辑弹窗
const openEditFromQuery = async () => {
  const raw = route.query.edit
  const editId = Array.isArray(raw) ? Number(raw[0]) : Number(raw)
  if (!Number.isInteger(editId) || editId <= 0) return
  await openEditById(editId)
  const nextQuery = { ...route.query }
  delete nextQuery.edit
  router.replace({ path: route.path, query: nextQuery })
}

onMounted(async () => {
  loadDropdowns()
  loadScenarioTemplates()
  loadCases()
  loadExecutionDevices()
  await openEditFromQuery()
})
</script>

<style scoped>
.mt-2 { margin-top: 8px; }
.mt-3 { margin-top: 12px; }
.device-hint { font-size: 12px; color: #888; }
</style>
