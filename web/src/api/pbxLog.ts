import { apiClient } from '@/api/core'

export interface UgLogBoard {
  id: number
  device_id: number
  board_ip: string
  ssh_ip?: string | null
  board_name: string
  board_type?: string | null
  slot?: number | null
  conf_path?: string | null
  logger_config?: Record<string, any> | null
  source_mode?: string | null
  reachable: boolean
  last_seen_at?: string | null
  last_error?: string | null
  issues: string[]
  notes?: string | null
}

export interface UgLogFinding {
  id?: number
  session_id?: number
  rule_id: string
  severity: string
  verdict: string
  message: string
  call_key?: string | null
  board?: string | null
  event_seq_start?: number | null
  event_seq_end?: number | null
  details?: Record<string, any> | null
}

export interface UgLogSession {
  id: number
  session_key: string
  execution_id: number
  test_case_id: number
  result_id?: number | null
  device_id?: number | null
  case_code?: string | null
  status: string
  source_mode: string
  boards?: string[] | null
  board_map?: Record<string, any> | null
  match_keys?: string[] | null
  profile?: Record<string, any> | null
  started_at?: string | null
  ended_at?: string | null
  event_count: number
  finding_count: number
  truncated: boolean
  archive_path?: string | null
  archive_sha256?: string | null
  error?: string | null
  details?: Record<string, any> | null
}

export interface UgLogEvent {
  id: number
  seq: number
  ts?: string | null
  board?: string | null
  board_ip?: string | null
  board_type?: string | null
  module?: string | null
  level?: string | null
  protocol?: string | null
  message?: string | null
  direction?: string | null
  call_key?: string | null
  uuid?: string | null
  call_id?: string | null
  cr?: string | null
  e1?: string | null
  channel?: string | null
  cic?: string | null
  line_no?: string | null
  caller?: string | null
  callee?: string | null
  line: string
  parsed?: Record<string, any> | null
}

export interface UgLogSessionSummary {
  ok: boolean
  session_key?: string
  status?: string
  source_mode?: string
  started_at?: string | null
  ended_at?: string | null
  boards?: string[]
  event_count?: number
  finding_count?: number
  truncated?: boolean
  archive_path?: string | null
  archive_sha256?: string | null
  error?: string | null
  analysis?: Record<string, any>
  findings?: UgLogFinding[]
}

export interface UgLogHealth {
  module_enabled: boolean
  receiver: Record<string, any>
  es: Record<string, any>
}

export interface PageResult<T> {
  items: T[]
  total: number
}

export interface ScenarioRule {
  id: string
  name: string
  category: string
  boards: string[]
  modules: string[]
  regex: string
  description: string
}

export interface LoggerUpdatePayload {
  profile?: 'off' | 'minimal' | 'signaling' | 'user_line' | 'media' | 'normal' | 'diag'
  disp?: 0 | 1 | 2
  addr?: string
  port?: number
  file?: string
  modules?: Record<string, number>
  dry_run?: boolean
  confirm?: boolean
}

export interface LoggerUpdateResult {
  ok: boolean
  dry_run: boolean
  changed: boolean
  board: string
  host: string
  changes: string[]
  before: Record<string, any>
  after: Record<string, any>
  sha256_before?: string | null
  sha256_after?: string | null
  backup_path?: string | null
  lease?: Record<string, any>
}

export const pbxLogApi = {
  health: () => apiClient.get<UgLogHealth>('/pbx-log/health'),
  boards: (params: { device_id?: number; page?: number; page_size?: number } = {}) =>
    apiClient.get<PageResult<UgLogBoard>>('/pbx-log/boards', { params }),
  rules: () => apiClient.get<{ rules: ScenarioRule[] }>('/pbx-log/rules'),
  updateLogger: (boardId: number, payload: LoggerUpdatePayload) =>
    apiClient.post<LoggerUpdateResult>(`/pbx-log/boards/${boardId}/logger`, payload),
  sessions: (params: Record<string, unknown> = {}) =>
    apiClient.get<PageResult<UgLogSession>>('/pbx-log/sessions', { params }),
  session: (key: string) => apiClient.get<UgLogSessionSummary>(`/pbx-log/sessions/${key}`),
  events: (key: string, params: Record<string, unknown> = {}) =>
    apiClient.get<PageResult<UgLogEvent>>(`/pbx-log/sessions/${key}/events`, { params }),
  exportSession: (key: string) =>
    apiClient.get<Blob>(`/pbx-log/sessions/${key}/export`, { responseType: 'blob' }),
}
