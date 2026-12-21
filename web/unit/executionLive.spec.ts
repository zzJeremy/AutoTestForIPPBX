import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  collectAllPages,
  createCoalescer,
  progressSignature,
  resolveResultPage,
} from '@/utils/executionLive'
import { buildResultQueryParams } from '@/utils/executionResults'

describe('execution live refresh helpers', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('coalesces a burst of events into one refresh', async () => {
    const run = vi.fn().mockResolvedValue(undefined)
    const coalescer = createCoalescer(run, 400)

    for (let i = 0; i < 50; i += 1) coalescer.schedule()
    expect(run).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(399)
    expect(run).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(run).toHaveBeenCalledTimes(1)

    coalescer.schedule()
    await vi.advanceTimersByTimeAsync(400)
    expect(run).toHaveBeenCalledTimes(2)
  })

  it('queues at most one extra refresh when events arrive while running', async () => {
    let finish: (() => void) | null = null
    const run = vi.fn(() => new Promise<void>((resolve) => { finish = resolve }))
    const coalescer = createCoalescer(run, 400)

    coalescer.schedule()
    await vi.advanceTimersByTimeAsync(400)
    expect(run).toHaveBeenCalledTimes(1)

    // 正在执行时到达 10 条事件，只排队一次
    for (let i = 0; i < 10; i += 1) coalescer.schedule()
    finish?.()
    await Promise.resolve()
    await vi.advanceTimersByTimeAsync(400)
    expect(run).toHaveBeenCalledTimes(2)
    finish?.()
    await Promise.resolve()
  })

  it('cancel prevents a scheduled refresh', async () => {
    const run = vi.fn().mockResolvedValue(undefined)
    const coalescer = createCoalescer(run, 400)
    coalescer.schedule()
    coalescer.cancel()
    await vi.advanceTimersByTimeAsync(1000)
    expect(run).not.toHaveBeenCalled()
  })

  it('collects every results page instead of truncating at 20', async () => {
    const allItems = Array.from({ length: 250 }, (_, index) => ({ id: index + 1 }))
    const fetchPage = vi.fn(async (page: number, pageSize: number) => {
      const start = (page - 1) * pageSize
      return { items: allItems.slice(start, start + pageSize), total: allItems.length }
    })

    const items = await collectAllPages(fetchPage, 100)

    expect(items).toHaveLength(250)
    expect(fetchPage).toHaveBeenCalledTimes(3)
    expect(fetchPage).toHaveBeenNthCalledWith(1, 1, 100)
    expect(fetchPage).toHaveBeenNthCalledWith(2, 2, 100)
    expect(fetchPage).toHaveBeenNthCalledWith(3, 3, 100)
  })

  it('caps pathological totals with maxPages', async () => {
    const fetchPage = vi.fn(async () => ({ items: [{ id: 1 }], total: 999999 }))
    const items = await collectAllPages(fetchPage, 10, 3)
    expect(fetchPage).toHaveBeenCalledTimes(3)
    expect(items.length).toBeGreaterThan(0)
  })

  it('changes progress signature only when counts or status change', () => {
    const base = { status: 'running', passed: 1, failed: 0, errors: 0, skipped: 0, total: 10 }
    expect(progressSignature(base)).toBe(progressSignature({ ...base }))
    expect(progressSignature(base)).not.toBe(progressSignature({ ...base, passed: 2 }))
    expect(progressSignature(base)).not.toBe(progressSignature({ ...base, status: 'passed' }))
  })

  it('clamps requested result page to valid bounds', () => {
    expect(resolveResultPage(1, 20, 0)).toBe(1)
    expect(resolveResultPage(3, 20, 45)).toBe(3)
    expect(resolveResultPage(9, 20, 45)).toBe(3)
    expect(resolveResultPage(0, 20, 45)).toBe(1)
    expect(resolveResultPage(-2, 20, 45)).toBe(1)
  })
})

describe('result query param builder', () => {
  it('maps filters and pagination to server-side query params', () => {
    expect(
      buildResultQueryParams(
        {
          status: 'inconclusive',
          caseId: '  TC-CALL-001 ',
          caseName: '  呼叫 ',
          module: '基本呼叫',
        },
        2,
        50,
      ),
    ).toEqual({
      page: 2,
      page_size: 50,
      status: 'inconclusive',
      case_id: 'TC-CALL-001',
      keyword: '呼叫',
      module: '基本呼叫',
    })
  })

  it('omits empty filters and normalizes pagination numbers', () => {
    expect(
      buildResultQueryParams(
        { status: null, caseId: '   ', caseName: '', module: null },
        0,
        0,
      ),
    ).toEqual({ page: 1, page_size: 1 })
  })
})
