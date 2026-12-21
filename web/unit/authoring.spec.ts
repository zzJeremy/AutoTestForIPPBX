import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  authoringApi,
  authoringBucketPageMeta,
  buildAuthoringSummaryParams,
} from '@/api/authoring'
import type { AuthoringSummaryData } from '@/api/authoring'

const { coreGet, corePost } = vi.hoisted(() => ({
  coreGet: vi.fn(),
  corePost: vi.fn(),
}))

vi.mock('@/api/core', () => ({
  apiClient: { get: coreGet, post: corePost },
}))

const envelope = <T>(data: T) => ({ success: true, message: 'ok', data })

describe('authoring API client', () => {
  beforeEach(() => {
    coreGet.mockReset()
    corePost.mockReset()
    coreGet.mockResolvedValue(envelope({ counts: {}, buckets: {}, limit_per_bucket: 50 }))
    corePost.mockResolvedValue(envelope({}))
  })

  it('loads the authoring queue with a per-bucket limit', async () => {
    await authoringApi.summary(20)
    expect(coreGet).toHaveBeenCalledWith('/case/authoring/summary', {
      params: { limit_per_bucket: 20 },
    })
  })

  it('builds filtered, paginated summary params and omits empty keywords', () => {
    expect(
      buildAuthoringSummaryParams({
        bucket: 'active',
        keyword: '  489999 ',
        page: 2,
        pageSize: 20,
      }),
    ).toEqual({
      limit_per_bucket: 50,
      bucket: 'active',
      keyword: '489999',
      page: 2,
      page_size: 20,
    })
    expect(buildAuthoringSummaryParams({})).toEqual({ limit_per_bucket: 50 })
    expect(buildAuthoringSummaryParams({ bucket: 'deprecated', keyword: '   ' })).toEqual({
      limit_per_bucket: 50,
      bucket: 'deprecated',
    })
  })

  it('loads a paginated bucket via summaryPage', async () => {
    await authoringApi.summaryPage({
      bucket: 'active',
      keyword: 'tc',
      page: 3,
      pageSize: 20,
      limitPerBucket: 50,
    })
    expect(coreGet).toHaveBeenCalledWith('/case/authoring/summary', {
      params: {
        limit_per_bucket: 50,
        bucket: 'active',
        keyword: 'tc',
        page: 3,
        page_size: 20,
      },
    })
  })

  it('derives bucket pagination metadata with fallbacks', () => {
    const summary = {
      counts: { active: 204 },
      buckets: {
        active: {
          count: 204,
          filtered_count: 7,
          page: 2,
          page_size: 20,
          total_pages: 1,
          items: [],
        },
      },
      limit_per_bucket: 50,
    } as unknown as AuthoringSummaryData

    expect(authoringBucketPageMeta(summary, 'active', 20)).toEqual({
      count: 204,
      filteredCount: 7,
      page: 2,
      pageSize: 20,
      totalPages: 1,
    })
    expect(authoringBucketPageMeta(null, 'active', 20)).toEqual({
      count: 0,
      filteredCount: 0,
      page: 1,
      pageSize: 20,
      totalPages: 0,
    })
  })

  it('posts derive-assertions with the dry-run flag', async () => {
    await authoringApi.deriveAssertions([1, 2], false)
    expect(corePost).toHaveBeenCalledWith('/case/authoring/derive-assertions', {
      case_ids: [1, 2],
      apply: false,
    })
  })

  it('posts machine-check and approve with case ids', async () => {
    await authoringApi.machineCheck([3, 4])
    await authoringApi.approve([3, 4])
    expect(corePost.mock.calls).toEqual([
      ['/case/authoring/machine-check', { case_ids: [3, 4] }],
      ['/case/authoring/approve', { case_ids: [3, 4] }],
    ])
  })

  it('posts a single-case derive to the flow endpoint', async () => {
    await authoringApi.deriveCaseAssertions(9, true)
    expect(corePost).toHaveBeenCalledWith('/case/9/flow/derive-assertions', { apply: true })
  })
})
