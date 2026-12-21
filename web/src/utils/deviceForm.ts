/** 设备表单模型与后端载荷映射（设备管理页共用）。 */

import type { Device, DeviceCreate } from '@/api/device'

export interface DeviceForm {
  id: number
  name: string
  device_type: string
  ip_address: string
  port: number
  sip_user: string
  sip_extension: string
  web_url: string
  ssh_user: string
  ssh_port: number
  ssh_password: string
  db_user: string
  db_port: number
  db_password: string
  location: string
  description: string
}

export function emptyDeviceForm(): DeviceForm {
  return {
    id: 0,
    name: '',
    device_type: 'ippbx',
    ip_address: '',
    port: 5060,
    sip_user: '',
    sip_extension: '',
    web_url: '',
    ssh_user: '',
    ssh_port: 22,
    ssh_password: '',
    db_user: '',
    db_port: 3306,
    db_password: '',
    location: '',
    description: '',
  }
}

export function deviceToForm(device: Device): DeviceForm {
  return {
    id: device.id,
    name: device.name || '',
    device_type: device.device_type || 'ippbx',
    ip_address: device.ip_address || '',
    port: device.port ?? 5060,
    sip_user: device.sip_user || '',
    sip_extension: device.sip_extension || '',
    web_url: device.web_url || '',
    ssh_user: device.ssh_user || '',
    ssh_port: device.ssh_port ?? 22,
    ssh_password: '',
    db_user: device.db_user || '',
    db_port: device.db_port ?? 3306,
    db_password: '',
    location: device.location || '',
    description: device.description || '',
  }
}

function optionalText(value: string): string | undefined {
  const trimmed = value.trim()
  return trimmed ? trimmed : undefined
}

export function deviceFormToPayload(form: DeviceForm): DeviceCreate {
  const payload: DeviceCreate = {
    name: form.name.trim(),
    device_type: form.device_type,
    ip_address: form.ip_address.trim(),
    port: form.port,
    sip_user: optionalText(form.sip_user),
    sip_extension: optionalText(form.sip_extension),
    web_url: optionalText(form.web_url),
    ssh_user: optionalText(form.ssh_user),
    ssh_port: form.ssh_port,
    db_user: optionalText(form.db_user),
    db_port: form.db_port,
    location: optionalText(form.location),
    description: optionalText(form.description),
  }
  // 密码仅在填写时提交（服务端加密存储）；留空 = 保留原密码
  if (form.ssh_password.trim()) payload.ssh_password = form.ssh_password.trim()
  if (form.db_password.trim()) payload.db_password = form.db_password.trim()
  return payload
}
