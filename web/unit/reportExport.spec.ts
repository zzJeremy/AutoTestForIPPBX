import { describe, expect, it } from 'vitest'

import {
  REPORT_EXPORT_FORMATS,
  reportExportFilename,
  reportExportUrl,
} from '@/api/report'

describe('report export helpers', () => {
  it.each(REPORT_EXPORT_FORMATS)('builds the authenticated API URL for %s', (format) => {
    expect(reportExportUrl(42, format)).toBe(`/report/export/42?format=${format}`)
  })

  it.each(REPORT_EXPORT_FORMATS)('uses the backend filename convention for %s', (format) => {
    expect(reportExportFilename(42, format)).toBe(`report_42.${format}`)
  })

  it('exposes the backend-supported formats in UI order', () => {
    expect(REPORT_EXPORT_FORMATS).toEqual(['pdf', 'csv', 'html'])
  })
})
