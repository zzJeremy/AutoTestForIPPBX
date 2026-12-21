import { apiClient } from '@/api/core'

export const LOG_LEVELS = ['DEBUG', 'INFO', 'WARN', 'ERROR'] as const
export type LogLevel = typeof LOG_LEVELS[number]

export interface LogQuery {
  level?: LogLevel
  keyword?: string
  limit?: number
}

export interface LogResponse {
  lines: string[]
  total: number
}

export function buildLogQuery(query: LogQuery = {}): Record<string, string | number> {
  const params: Record<string, string | number> = {}
  if (query.level) params.level = query.level
  const keyword = query.keyword?.trim()
  if (keyword) params.keyword = keyword
  const limit = Number.isFinite(query.limit) ? Math.trunc(query.limit as number) : 100
  params.limit = Math.min(1000, Math.max(1, limit))
  return params
}

export const logApi = {
  list: (query?: LogQuery) => apiClient.get<LogResponse>('/logs', { params: buildLogQuery(query) }),
}
