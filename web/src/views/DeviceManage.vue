<template>
  <div class="device-manage">
    <n-page-header title="设备管理" subtitle="管理被测设备（支持多台设备对呼对测)">
      <template #extra>
        <n-space>
          <n-button @click="handleHealthCheck" :loading="healthChecking">
            <template #icon><n-icon><Pulse /></n-icon></template>
            健康检查
          </n-button>
          <n-button type="primary" @click="openCreateModal">
            <template #icon><n-icon><Add /></n-icon></template>
            添加设备
          </n-button>
        </n-space>
      </template>
    </n-page-header>

    <n-alert
      v-if="!loading && devices.length === 0"
      class="mt-3"
      type="warning"
      title="尚未配置被测设备"
    >
      请先添加被测设备，配置完成前用例无法执行。多设备对呼对测：在用例上绑定主叫/被叫设备即可跨机执行。
    </n-alert>

    <n-grid :cols="3" :x-gap="16" :y-gap="16" class="mt-3">
      <n-gi v-for="device in devices" :key="device.id">
        <n-card :title="device.name">
          <template #header-extra>
            <n-tag :type="statusTagType(device.status)" size="small">
              {{ statusLabel(device.status) }}
            </n-tag>
          </template>
          <n-descriptions :column="1" label-placement="left">
            <n-descriptions-item label="类型">{{ deviceTypeLabel(device.device_type) }}</n-descriptions-item>
            <n-descriptions-item label="IP">{{ device.ip_address }}</n-descriptions-item>
            <n-descriptions-item label="端口">{{ device.port }}</n-descriptions-item>
            <n-descriptions-item label="SIP 账号">{{ device.sip_user || '—' }}</n-descriptions-item>
            <n-descriptions-item label="分机号">{{ device.sip_extension || '—' }}</n-descriptions-item>
            <n-descriptions-item label="Web 地址">{{ device.web_url || '—' }}</n-descriptions-item>
            <n-descriptions-item label="SSH">{{ device.ssh_user ? `${device.ssh_user}@${device.ip_address}:${device.ssh_port ?? 22}` : '—' }}</n-descriptions-item>
            <n-descriptions-item label="数据库">{{ device.db_user ? `${device.db_user}@${device.ip_address}:${device.db_port ?? 3306}` : '—' }}</n-descriptions-item>
            <n-descriptions-item label="位置">{{ device.location || '—' }}</n-descriptions-item>
            <n-descriptions-item label="描述">{{ device.description || '—' }}</n-descriptions-item>
          </n-descriptions>
          <template #action>
            <n-space justify="end">
              <n-button size="small" :loading="checkingId === device.id && checkingType === 'db'" @click="handleCheckDb(device)">查数据库</n-button>
              <n-button size="small" :loading="checkingId === device.id && checkingType === 'ssh'" @click="handleCheckSsh(device)">查 SSH</n-button>
              <n-button size="small" @click="openEditModal(device)">编辑</n-button>
              <n-button size="small" type="error" @click="handleDelete(device)">删除</n-button>
            </n-space>
          </template>
        </n-card>
      </n-gi>
    </n-grid>

    <!-- 新建设备对话框 -->
    <n-modal v-model:show="showCreate" preset="card" title="添加设备" style="width: 600px">
      <device-form-fields
        :form="formData"
        :device-type-options="deviceTypeOptions"
        password-placeholder="服务端加密存储，不回显"
      />
      <template #action>
        <n-space>
          <n-button @click="showCreate = false">取消</n-button>
          <n-button type="primary" :loading="submitting" @click="handleCreate">添加</n-button>
        </n-space>
      </template>
    </n-modal>

    <!-- 编辑设备对话框 -->
    <n-modal v-model:show="showEdit" preset="card" title="编辑设备" style="width: 600px">
      <device-form-fields
        :form="editData"
        :device-type-options="deviceTypeOptions"
        password-placeholder="留空保留原密码"
      />
      <template #action>
        <n-space>
          <n-button @click="showEdit = false">取消</n-button>
          <n-button type="primary" :loading="submitting" @click="handleUpdate">保存</n-button>
        </n-space>
      </template>
    </n-modal>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import {
  NPageHeader, NGrid, NGi, NCard, NTag, NDescriptions,
  NDescriptionsItem, NSpace, NButton, NIcon, NModal, NAlert,
  useMessage, useDialog
} from 'naive-ui'
import { Add, Pulse } from '@vicons/ionicons5'
import { deviceApi } from '@/api/client'
import type { Device } from '@/api/device'
import DeviceFormFields from '@/components/DeviceFormFields.vue'
import {
  type DeviceForm,
  deviceFormToPayload,
  deviceToForm,
  emptyDeviceForm,
} from '@/utils/deviceForm'
import { errorText } from '@/utils/format'

const message = useMessage()
const dialog = useDialog()
const healthChecking = ref(false)
const submitting = ref(false)
const loading = ref(false)
const showCreate = ref(false)
const showEdit = ref(false)
const checkingId = ref<number | null>(null)
const checkingType = ref<'db' | 'ssh' | null>(null)

const deviceTypeOptions = [
  { label: 'IPPBX', value: 'ippbx' },
  { label: '对端 PBX', value: 'peer_pbx' },
  { label: 'SIP 话机', value: 'phone' },
  { label: 'ITSP 对端', value: 'itsp' },
  { label: 'E1 网关', value: 'e1_gateway' },
]

const devices = ref<Device[]>([])

const formData = reactive<DeviceForm>(emptyDeviceForm())
const editData = reactive<DeviceForm>(emptyDeviceForm())

function deviceTypeLabel(value: string): string {
  return deviceTypeOptions.find((option) => option.value === value)?.label || value || '—'
}

function statusLabel(status: string): string {
  const labels: Record<string, string> = {
    online: '在线',
    offline: '离线',
    testing: '测试中',
    error: '异常',
  }
  return labels[status] || status || '未知'
}

function statusTagType(status: string): 'success' | 'warning' | 'error' | 'default' {
  if (status === 'online') return 'success'
  if (status === 'testing') return 'warning'
  if (status === 'error') return 'error'
  return 'default'
}

const loadDevices = async () => {
  loading.value = true
  try {
    const resp = await deviceApi.list({ page: 1, page_size: 100 })
    if (resp.success) {
      devices.value = resp.data.items
    } else {
      message.error(resp.message || '加载设备列表失败')
    }
  } catch (error) {
    console.error('Failed to load devices:', error)
    message.error('加载设备列表失败: ' + errorText(error))
  } finally {
    loading.value = false
  }
}

const openCreateModal = () => {
  Object.assign(formData, emptyDeviceForm())
  showCreate.value = true
}

function formatCheckResult(result: Record<string, unknown>): string {
  return Object.entries(result)
    .filter(([, value]) => value !== null && value !== undefined && value !== '')
    .map(([key, value]) => `${key}: ${typeof value === 'object' ? JSON.stringify(value) : value}`)
    .join('\n')
}

const runAccessCheck = async (
  device: Device,
  kind: 'db' | 'ssh',
) => {
  checkingId.value = device.id
  checkingType.value = kind
  try {
    const resp = kind === 'db' ? await deviceApi.checkDb(device.id) : await deviceApi.checkSsh(device.id)
    const detail = formatCheckResult(resp.data || {})
    const content = `${resp.message}${detail ? '\n\n' + detail : ''}`
    if (resp.success) {
      dialog.success({ title: `${kind === 'db' ? '数据库' : 'SSH'}检查通过（${device.name}）`, content, positiveText: '关闭' })
    } else {
      dialog.error({ title: `${kind === 'db' ? '数据库' : 'SSH'}检查失败（${device.name}）`, content, positiveText: '关闭' })
    }
  } catch (error) {
    message.error(`${kind === 'db' ? '数据库' : 'SSH'}检查失败: ` + errorText(error))
  } finally {
    checkingId.value = null
    checkingType.value = null
  }
}

const handleCheckDb = (device: Device) => runAccessCheck(device, 'db')
const handleCheckSsh = (device: Device) => runAccessCheck(device, 'ssh')

const openEditModal = async (device: Device) => {
  Object.assign(editData, deviceToForm(device))
  showEdit.value = true
  try {
    const resp = await deviceApi.detail(device.id)
    if (resp.success) {
      Object.assign(editData, deviceToForm(resp.data))
    }
  } catch (error) {
    console.warn('Failed to load device detail, using list data:', error)
  }
}

const handleCreate = async () => {
  if (!formData.name.trim() || !formData.ip_address.trim()) {
    message.warning('请填写设备名称和 IP 地址')
    return
  }

  submitting.value = true
  try {
    const resp = await deviceApi.create(deviceFormToPayload(formData))
    if (resp.success) {
      message.success('设备添加成功')
      showCreate.value = false
      loadDevices()
    } else {
      message.error(resp.message || '添加设备失败')
    }
  } catch (error) {
    console.error('Failed to create device:', error)
    message.error('添加设备失败: ' + errorText(error))
  } finally {
    submitting.value = false
  }
}

const handleUpdate = async () => {
  if (!editData.name.trim() || !editData.ip_address.trim()) {
    message.warning('请填写设备名称和 IP 地址')
    return
  }

  submitting.value = true
  try {
    const resp = await deviceApi.update(editData.id, deviceFormToPayload(editData))
    if (resp.success) {
      message.success('设备更新成功')
      showEdit.value = false
      loadDevices()
    } else {
      message.error(resp.message || '更新设备失败')
    }
  } catch (error) {
    console.error('Failed to update device:', error)
    message.error('更新设备失败: ' + errorText(error))
  } finally {
    submitting.value = false
  }
}

const handleDelete = async (device: Device) => {
  dialog.warning({
    title: '确认删除',
    content: `确定要删除设备 "${device.name}" 吗？`,
    positiveText: '删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        const resp = await deviceApi.delete(device.id)
        if (resp.success) {
          message.success('设备删除成功')
          loadDevices()
        } else {
          message.error(resp.message || '删除设备失败')
        }
      } catch (error) {
        console.error('Failed to delete device:', error)
        message.error('删除设备失败: ' + errorText(error))
      }
    }
  })
}

const handleHealthCheck = async () => {
  healthChecking.value = true
  try {
    const ids = devices.value.map(d => d.id)
    const resp = await deviceApi.healthCheck(ids)
    if (resp.success) {
      message.success(`健康检查完成，共检查 ${resp.data.length} 台设备`)
      loadDevices()
    } else {
      message.error(resp.message || '健康检查失败')
    }
  } catch (error) {
    console.error('Health check failed:', error)
    message.error('健康检查失败: ' + errorText(error))
  } finally {
    healthChecking.value = false
  }
}

onMounted(() => {
  loadDevices()
})
</script>
