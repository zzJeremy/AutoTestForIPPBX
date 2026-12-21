/**
 * 设备 API 客户端
 * 与后端 /api/device 对齐
 *
 * 字段以后端为准：device_type / ip_address / description / location /
 * sip_user / sip_extension / web_url。除 /device/types 返回原始字符串数组外，
 * 其余接口均使用 ApiEnvelope。
 */

import { apiClient } from '@/api/core'
import type { ApiEnvelope, PageParams, PaginatedData } from '@/api/core'

export interface Device {
  id: number
  name: string
  device_type: string
  ip_address: string
  port: number
  status: string
  sip_user?: string | null
  sip_extension?: string | null
  web_url?: string | null
  description?: string | null
  location?: string | null
  /** SSH 主控（检查配置生效）；密码只在创建/更新时提交，响应不回显 */
  ssh_user?: string | null
  ssh_port?: number | null
  /** 设备 MySQL（ippbx 库生效判据/号码字冠采集）；密码只在创建/更新时提交 */
  db_user?: string | null
  db_port?: number | null
  created_at?: string
  updated_at?: string
}

export interface DeviceCreate {
  name: string
  device_type: string
  ip_address: string
  port?: number
  sip_user?: string
  sip_password?: string
  sip_extension?: string
  web_url?: string
  web_user?: string
  web_password?: string
  ssh_user?: string
  ssh_port?: number
  ssh_password?: string
  db_user?: string
  db_port?: number
  db_password?: string
  description?: string
  location?: string
}

export interface DeviceListParams extends PageParams {
  device_type?: string
  status?: string
}

/** 执行设备选择只保留名称/IP/类型，绝不保存或展示凭据字段。 */
export interface ExecutionDeviceSummary {
  id: number
  name: string
  device_type: string
  ip_address: string
}

export interface ExecutionDeviceOption {
  label: string
  value: number
}

export function formatExecutionDeviceLabel(device: ExecutionDeviceSummary): string {
  const name = device.name.trim() || '未命名设备'
  const ip = device.ip_address.trim() || '未知 IP'
  const type = device.device_type.trim() || '未知类型'
  return `${name}（${ip} · ${type}）`
}

export function toExecutionDeviceOptions(
  devices: readonly ExecutionDeviceSummary[],
): ExecutionDeviceOption[] {
  return devices
    .filter((device) => Number.isSafeInteger(device.id) && device.id > 0)
    .map((device) => ({ value: device.id, label: formatExecutionDeviceLabel(device) }))
}

/** 不展示后端错误体，避免异常响应意外回显配置或密码。 */
export function getDeviceListLoadErrorMessage(error: unknown): string {
  const candidate = error as {
    response?: { status?: number }
    message?: unknown
  } | null
  const status = candidate?.response?.status
  if (status === 403) return '设备列表加载失败：无权限（403），请联系管理员；请先到设备管理添加被测设备'
  if (status === 401) return '设备列表加载失败：登录已失效，请重新登录；请先到设备管理添加被测设备'
  if (status === 400) return '设备列表加载失败：请求参数无效；请先到设备管理添加被测设备'
  if (status === 404) return '设备列表接口不存在（404）；请先到设备管理添加被测设备'
  if (typeof status === 'number' && status >= 500) return '设备列表加载失败：服务暂不可用；请稍后到设备管理重试'
  const message = candidate?.message
  return typeof message === 'string' && message
    ? `设备列表加载失败：${message}；请先到设备管理添加被测设备`
    : '设备列表加载失败：网络异常；请先到设备管理添加被测设备'
}

/** 与后端 DeviceHealthCheck 对齐 */
export interface DeviceHealthCheckResult {
  device_id: number
  name: string
  ip_address: string
  sip_status: string
  web_status: string
  response_time?: number | null
  ping_status?: string | null
  sip_code?: number | null
  web_code?: number | null
}

export const deviceApi = {
  list: (params?: DeviceListParams) =>
    apiClient.get<ApiEnvelope<PaginatedData<Device>>>('/device/list', { params }),
  detail: (id: number) => apiClient.get<ApiEnvelope<Device>>(`/device/detail/${id}`),
  create: (data: DeviceCreate) =>
    apiClient.post<ApiEnvelope<{ id: number; name: string }>>('/device/create', data),
  update: (id: number, data: Partial<DeviceCreate>) =>
    apiClient.put<ApiEnvelope<null>>(`/device/update/${id}`, data),
  delete: (id: number) => apiClient.delete<ApiEnvelope<null>>(`/device/delete/${id}`),
  healthCheck: (ids?: number[]) =>
    apiClient.post<ApiEnvelope<DeviceHealthCheckResult[]>>('/device/health-check', ids),
  /** 检查设备 ippbx 库连通性与关键表 */
  checkDb: (id: number) =>
    apiClient.post<ApiEnvelope<Record<string, unknown>>>(`/device/check/db/${id}`),
  /** SSH 到设备主控执行只读探活命令（可传 {command}） */
  checkSsh: (id: number, payload?: { command?: string }) =>
    apiClient.post<ApiEnvelope<Record<string, unknown>>>(`/device/check/ssh/${id}`, payload),
}

function projectExecutionDevice(
  device: Pick<Device, 'id' | 'name' | 'device_type' | 'ip_address'>,
): ExecutionDeviceSummary {
  return {
    id: device.id,
    name: String(device.name ?? ''),
    device_type: String(device.device_type ?? ''),
    ip_address: String(device.ip_address ?? ''),
  }
}

/** 分页加载完整设备列表，并在入口处剥离一切非展示字段。 */
export async function listExecutionDevices(): Promise<ExecutionDeviceSummary[]> {
  const pageSize = 100
  const byId = new Map<number, ExecutionDeviceSummary>()
  let expectedTotal: number | null = null
  let page = 1

  while (true) {
    const resp = await deviceApi.list({ page, page_size: pageSize })
    if (!resp?.success || !Array.isArray(resp.data?.items)) {
      throw new Error('设备列表接口返回异常')
    }
    if (expectedTotal === null) {
      const parsedTotal = Number(resp.data.total)
      expectedTotal = Number.isSafeInteger(parsedTotal) && parsedTotal >= 0
        ? parsedTotal
        : null
    }
    for (const item of resp.data.items) {
      const device = projectExecutionDevice(item)
      if (Number.isSafeInteger(device.id) && device.id > 0) {
        byId.set(device.id, device)
      }
    }
    if (resp.data.items.length === 0) break
    if (expectedTotal !== null && byId.size >= expectedTotal) break
    page += 1
    if (page > 1000) throw new Error('设备列表分页异常')
  }

  return [...byId.values()]
}
