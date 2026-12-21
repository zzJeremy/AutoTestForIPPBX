/**
 * 执行监控实时刷新工具（与 Vue 解耦，便于单测）。
 *
 * 目标：
 * - WebSocket 高频事件合并为一次「状态 + 结果」刷新，避免每条事件都发 HTTP；
 * - 结果分页拉全量，避免默认 page_size=20 静默截断步骤明细；
 * - 进度签名未变化时不重复拉结果列表。
 */

import type { ExecutionStatusResponse } from '@/types/execution'

export interface Coalescer {
  /** 安排一次延迟执行；同一窗口内多次调用只执行一次 */
  schedule: () => void
  /** 取消尚未触发的执行 */
  cancel: () => void
}

/** 把高频刷新请求合并为 waitMs 窗口内最多一次，且执行中只排队一次。 */
export function createCoalescer(
  run: () => void | Promise<void>,
  waitMs = 400,
): Coalescer {
  let timer: ReturnType<typeof setTimeout> | null = null
  let running = false
  let pending = false

  const start = async () => {
    if (running) {
      pending = true
      return
    }
    running = true
    try {
      await run()
    } finally {
      running = false
      if (pending) {
        pending = false
        schedule()
      }
    }
  }

  const schedule = () => {
    if (running) {
      pending = true
      return
    }
    if (timer) return
    timer = setTimeout(() => {
      timer = null
      void start()
    }, waitMs)
  }

  const cancel = () => {
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    pending = false
  }

  return { schedule, cancel }
}

export interface PageSlice<T> {
  items: T[]
  total: number
}

/** 按页拉取全量结果；第一页之外并发请求，最多 maxPages 页防止异常 total 导致无限请求。 */
export async function collectAllPages<T>(
  fetchPage: (page: number, pageSize: number) => Promise<PageSlice<T>>,
  pageSize = 100,
  maxPages = 50,
): Promise<T[]> {
  const size = Math.max(1, pageSize)
  const first = await fetchPage(1, size)
  const all = [...(first?.items ?? [])]
  const total = Number(first?.total ?? all.length) || 0
  const totalPages = Math.min(maxPages, Math.max(1, Math.ceil(total / size)))
  if (totalPages > 1) {
    const rest = await Promise.all(
      Array.from({ length: totalPages - 1 }, (_, index) => fetchPage(index + 2, size)),
    )
    for (const slice of rest) {
      if (slice?.items?.length) all.push(...slice.items)
    }
  }
  return all
}

/** 把请求页码收敛到有效范围（数据/筛选变化导致总页数变小时回到最后一页）。 */
export function resolveResultPage(
  requestedPage: number,
  pageSize: number,
  total: number,
): number {
  const size = Math.max(1, Math.floor(Number(pageSize) || 1))
  const safeTotal = Math.max(0, Math.floor(Number(total) || 0))
  const maxPage = Math.max(1, Math.ceil(safeTotal / size))
  const page = Math.max(1, Math.floor(Number(requestedPage) || 1))
  return Math.min(page, maxPage)
}

/** 用于判断结果是否需要重新拉取的轻量签名（计数或状态变化才重拉）。 */
export function progressSignature(
  stats: Pick<ExecutionStatusResponse, 'status' | 'passed' | 'failed' | 'errors' | 'skipped' | 'total'>,
): string {
  return [
    stats.status || '',
    stats.passed ?? 0,
    stats.failed ?? 0,
    stats.errors ?? 0,
    stats.skipped ?? 0,
    stats.total ?? 0,
  ].join('|')
}
