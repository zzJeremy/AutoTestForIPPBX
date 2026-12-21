/**
 * 系统设置 API 客户端
 * 与后端 /api/settings 对齐
 *
 * 特例（后端未使用通用 ApiEnvelope）：
 * - GET  /api/settings 返回扁平 key→value 原始字典
 * - PUT  /api/settings 返回 { success, updated }
 */

import { apiClient } from '@/api/core'

export const MASKED_SECRET = '********'

export const SECRET_SETTING_KEYS = [
  'databaseUrl',
  'redisUrl',
  'sipPassword',
  'ippbxPassword',
] as const

export interface SecretPresence {
  databaseUrl: boolean
  redisUrl: boolean
  sipPassword: boolean
  ippbxPassword: boolean
}

export interface SettingsMap {
  appName?: string
  debug?: boolean
  port?: number | null
  databaseUrl?: string | null
  redisUrl?: string | null
  sipRegistrar?: string
  extRangeStart?: number | null
  extRangeEnd?: number | null
  sipPassword?: string | null
  ippbxUrl?: string
  ippbxUser?: string
  ippbxPassword?: string | null
  has_secret?: SecretPresence
  [key: string]: unknown
}

export interface SettingsForm {
  appName: string
  debug: boolean
  port: number | null
  databaseUrl: string | null
  redisUrl: string | null
  sipRegistrar: string
  extRangeStart: number | null
  extRangeEnd: number | null
  sipPassword: string | null
  ippbxUrl: string
  ippbxUser: string
  ippbxPassword: string | null
}

export type SettingsKey = keyof SettingsForm

/** PUT /api/settings 的原始响应 */
export interface SettingsUpdateResponse {
  success: boolean
  updated: string[]
}

const SECRET_PLACEHOLDERS = new Set([
  MASKED_SECRET,
  '******',
  'redacted',
  '<redacted>',
  '[redacted]',
  '<hidden>',
  '[hidden]',
])

/** 新建表单不预填端口或凭据，等待 GET 返回运行时配置。 */
export function createSettingsForm(): SettingsForm {
  return {
    appName: 'IPPBX 自动化测试平台',
    debug: false,
    port: null,
    databaseUrl: null,
    redisUrl: null,
    sipRegistrar: '',
    extRangeStart: 633000,
    extRangeEnd: 634999,
    sipPassword: null,
    ippbxUrl: '',
    ippbxUser: '',
    ippbxPassword: null,
  }
}

function nullableString(value: unknown, fallback: string | null): string | null {
  if (value === null) return null
  return typeof value === 'string' ? value : fallback
}

function stringValue(value: unknown, fallback: string): string {
  return typeof value === 'string' ? value : fallback
}

function nullableNumber(value: unknown, fallback: number | null): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function portValue(value: unknown, fallback: number | null): number | null {
  return typeof value === 'number' && Number.isInteger(value)
    && value >= 1 && value <= 65535
    ? value
    : fallback
}

/** 将扁平 GET 响应合并为表单；None 保持未设置，掩码原样保留。 */
export function applySettingsResponse(
  current: SettingsForm,
  data: SettingsMap,
): SettingsForm {
  return {
    appName: stringValue(data.appName, current.appName),
    debug: typeof data.debug === 'boolean' ? data.debug : current.debug,
    port: portValue(data.port, current.port),
    databaseUrl: nullableString(data.databaseUrl, current.databaseUrl),
    redisUrl: nullableString(data.redisUrl, current.redisUrl),
    sipRegistrar: stringValue(data.sipRegistrar, current.sipRegistrar),
    extRangeStart: nullableNumber(data.extRangeStart, current.extRangeStart),
    extRangeEnd: nullableNumber(data.extRangeEnd, current.extRangeEnd),
    sipPassword: nullableString(data.sipPassword, current.sipPassword),
    ippbxUrl: stringValue(data.ippbxUrl, current.ippbxUrl),
    ippbxUser: stringValue(data.ippbxUser, current.ippbxUser),
    ippbxPassword: nullableString(data.ippbxPassword, current.ippbxPassword),
  }
}

/** 识别后端掩码和常见脱敏占位值。 */
export function isSecretPlaceholder(value: unknown): boolean {
  if (typeof value !== 'string') return false
  const normalized = value.trim().toLowerCase()
  return SECRET_PLACEHOLDERS.has(normalized)
    || (normalized.length >= 4 && /^\*+$/.test(normalized))
}

/** 未设置值及掩码不进入 PUT；真实新值和显式空字符串仍可提交。 */
export function omitSecretPlaceholders(data: SettingsMap): SettingsMap {
  const payload = { ...data }
  for (const key of SECRET_SETTING_KEYS) {
    if (payload[key] == null || isSecretPlaceholder(payload[key])) {
      delete payload[key]
    }
  }
  return payload
}

export function prepareSettingsUpdate(
  form: SettingsForm,
  keys: readonly SettingsKey[],
): SettingsMap {
  const payload: Record<string, unknown> = {}
  for (const key of keys) {
    payload[key] = form[key]
  }
  return omitSecretPlaceholders(payload)
}

export const settingsApi = {
  /** 特例：返回原始扁平字典，不套 data */
  get: () => apiClient.get<SettingsMap>('/settings'),
  /** 特例：返回 { success, updated }；在客户端边界再次过滤占位值。 */
  update: (data: SettingsMap) =>
    apiClient.put<SettingsUpdateResponse>('/settings', omitSecretPlaceholders(data)),
}
