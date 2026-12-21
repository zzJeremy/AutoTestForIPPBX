/**
 * 执行设备列表（用例/方案/校验弹窗共用）
 * 只暴露展示所需的 name/IP/type，凭据由 api/device 在入口剥离。
 */

import { computed, ref } from 'vue'
import { useMessage } from 'naive-ui'
import {
  type ExecutionDeviceSummary,
  getDeviceListLoadErrorMessage,
  listExecutionDevices,
  toExecutionDeviceOptions,
} from '@/api/device'

export function useExecutionDevices() {
  const message = useMessage()
  const devices = ref<ExecutionDeviceSummary[]>([])
  const loading = ref(false)
  const deviceOptions = computed(() =>
    toExecutionDeviceOptions(devices.value).map((option) => ({
      label: option.label,
      value: option.value,
    })),
  )

  /** 重新加载；失败时清空并向上抛出，由调用方决定提示文案 */
  async function load() {
    if (loading.value) return
    loading.value = true
    try {
      devices.value = await listExecutionDevices()
    } catch (error) {
      devices.value = []
      throw error
    } finally {
      loading.value = false
    }
  }

  /** 重新加载并用统一的设备管理提示文案报告失败 */
  async function loadWithMessage() {
    try {
      await load()
    } catch (error) {
      message.error(getDeviceListLoadErrorMessage(error))
    }
  }

  /** 弹窗首次打开时按需加载（已加载过则跳过） */
  async function ensureLoaded() {
    if (loading.value || devices.value.length > 0) return
    await load()
  }

  return { devices, loading, deviceOptions, load, loadWithMessage, ensureLoaded }
}
