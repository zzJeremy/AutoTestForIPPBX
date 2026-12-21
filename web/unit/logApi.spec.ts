import { describe, expect, it } from 'vitest'

import { LOG_LEVELS, buildLogQuery } from '@/api/log'

describe('buildLogQuery', () => {
  it('omits empty filters and uses the backend default limit', () => {
    expect(buildLogQuery()).toEqual({ limit: 100 })
    expect(buildLogQuery({ keyword: '   ' })).toEqual({ limit: 100 })
  })

  it('keeps level and trimmed keyword', () => {
    expect(buildLogQuery({ level: 'ERROR', keyword: '  timeout  ' })).toEqual({
      level: 'ERROR',
      keyword: 'timeout',
      limit: 100,
    })
  })

  it('clamps limit to the backend range', () => {
    expect(buildLogQuery({ limit: 0 }).limit).toBe(1)
    expect(buildLogQuery({ limit: 5000 }).limit).toBe(1000)
    expect(buildLogQuery({ limit: 200.9 }).limit).toBe(200)
  })

  it('exposes only backend-supported levels', () => {
    expect(LOG_LEVELS).toEqual(['DEBUG', 'INFO', 'WARN', 'ERROR'])
  })
})
