/**
 * 报告 / 首页视图的纯函数（M14）
 *
 * 只做数据整形，不依赖组件或网络，便于用 Vitest 单测（见 web/unit/reportView.spec.ts）。
 */

import { EXECUTION_STATUS_LABEL, EXECUTION_STATUS_TAG_TYPE } from '@/types/execution'

/** 后端 /report/domain-stats 的单项（domain 字段实为模块名） */
export interface DomainStatItem {
  domain: string
  total: number
  passed: number
  failed: number
  errors?: number
  skipped?: number
  inconclusive?: number
  pass_rate: number
}

/** 后端 /report/history 的单项（ReportSummary） */
export interface HistoryItemLike {
  execution_id?: number
  id?: number
  batch_id: string
  status: string
  total_cases?: number
  passed?: number
  failed?: number
  errors?: number
  skipped?: number
  pass_rate?: number
  start_time?: string | null
  end_time?: string | null
}

export type TagType = 'success' | 'warning' | 'error' | 'info' | 'default'

export interface RecentExecution {
  id: number
  batchId: string
  status: string
  statusLabel: string
  tagType: TagType
  passRate: number
  skipped: number
  time: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/**
 * 从各种响应形态中取出列表：
 * `T[]`、`{ data: T[] }`、`{ data: { items: T[] } }`、`{ items: T[] }`；其他返回 []。
 */
export function unwrapList<T>(resp: unknown): T[] {
  if (Array.isArray(resp)) return resp as T[]
  if (!isRecord(resp)) return []
  const data = resp.data
  if (Array.isArray(data)) return data as T[]
  if (isRecord(data) && Array.isArray(data.items)) return data.items as T[]
  if (Array.isArray(resp.items)) return resp.items as T[]
  return []
}

/** 取出分页总数：优先 `data.total` / `total`，否则用列表长度 */
export function unwrapTotal(resp: unknown): number {
  if (isRecord(resp)) {
    const data = resp.data
    if (isRecord(data) && typeof data.total === 'number') return data.total
    if (typeof resp.total === 'number') return resp.total
  }
  return unwrapList(resp).length
}

/**
 * 多个批次合计通过率（%，1 位小数）。分母为实际执行数（总数 - 跳过数），
 * 与后端 app/services/report_stats.pass_rate 口径一致。没有实际执行时返回 null。
 */
export function overallPassRate(items: HistoryItemLike[]): number | null {
  let passed = 0
  let executed = 0
  for (const item of items) {
    passed += item.passed ?? 0
    executed += Math.max((item.total_cases ?? 0) - (item.skipped ?? 0), 0)
  }
  if (executed <= 0) return null
  return Math.round((passed / executed) * 1000) / 10
}

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

/**
 * 相对时间：今天 `HH:mm`、昨天 `昨天 HH:mm`、今年 `MM-DD HH:mm`、更早 `YYYY-MM-DD HH:mm`。
 * 按本地时区显示；无效或为空返回 '—'。
 */
export function formatRelativeTime(value: string | null | undefined, now: Date = new Date()): string {
  if (!value) return '—'
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return '—'

  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const startOfYesterday = startOfToday - 24 * 60 * 60 * 1000
  const t = d.getTime()

  if (t >= startOfToday && t < startOfToday + 24 * 60 * 60 * 1000) return hm
  if (t >= startOfYesterday && t < startOfToday) return `昨天 ${hm}`
  const md = `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
  if (d.getFullYear() === now.getFullYear()) return `${md} ${hm}`
  return `${d.getFullYear()}-${md} ${hm}`
}

function timeOf(item: HistoryItemLike): number {
  const v = item.start_time ?? item.end_time
  const t = v ? new Date(v).getTime() : NaN
  return Number.isNaN(t) ? -Infinity : t
}

/** 历史批次 → 首页「最近执行」列表项（按开始时间倒序，取前 limit 条） */
export function toRecentExecutions(
  items: HistoryItemLike[],
  now: Date = new Date(),
  limit = 5,
): RecentExecution[] {
  return [...items]
    .sort((a, b) => timeOf(b) - timeOf(a))
    .slice(0, limit)
    .map((item, index) => ({
      id: item.execution_id ?? item.id ?? index,
      batchId: item.batch_id,
      status: item.status,
      statusLabel: EXECUTION_STATUS_LABEL[item.status] ?? item.status,
      tagType: (EXECUTION_STATUS_TAG_TYPE[item.status] ?? 'default') as TagType,
      passRate: item.pass_rate ?? 0,
      skipped: item.skipped ?? 0,
      time: formatRelativeTime(item.start_time ?? item.end_time, now),
    }))
}

const SERIES = [
  { key: 'passed', name: '通过', color: '#18a058' },
  { key: 'failed', name: '失败', color: '#d03050' },
  { key: 'errors', name: '错误', color: '#f0a020' },
  { key: 'skipped', name: '跳过', color: '#909399' },
  { key: 'inconclusive', name: '证据不足', color: '#e6a23c' },
] as const

/**
 * 功能域（模块）统计堆叠柱状图的 ECharts 配置。
 * horizontal=true 时模块名在纵轴（首页），否则在横轴（报告页）。
 */
export function buildDomainChartOption(stats: DomainStatItem[], options: { horizontal?: boolean } = {}) {
  const categoryAxis = { type: 'category' as const, data: stats.map((s) => s.domain) }
  const valueAxis = { type: 'value' as const, minInterval: 1 }
  const horizontal = options.horizontal ?? false

  return {
    tooltip: { trigger: 'axis' as const },
    legend: { data: SERIES.map((s) => s.name), bottom: 0 },
    grid: horizontal
      ? { top: 10, right: 20, bottom: 40, left: 80 }
      : { top: 20, right: 20, bottom: 50, left: 50 },
    xAxis: horizontal ? valueAxis : categoryAxis,
    yAxis: horizontal ? categoryAxis : valueAxis,
    series: SERIES.map((s) => ({
      name: s.name,
      type: 'bar' as const,
      stack: 'total',
      itemStyle: { color: s.color },
      data: stats.map((d) => d[s.key] ?? 0),
    })),
  }
}
