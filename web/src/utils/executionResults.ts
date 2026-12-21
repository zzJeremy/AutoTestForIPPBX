/**
 * 执行结果表格的共享列定义与筛选（执行监控页与报告详情页共用）。
 * 只做纯映射，渲染结果与原各页内联定义一致。
 */

import { h } from 'vue'
import { NTag } from 'naive-ui'
import type { DataTableColumns, TagProps } from 'naive-ui'
import type { TestResultItem, TestResultQueryParams } from '@/types/execution'
import {
  canRetryExecutionResult,
  RESULT_STATUS_LABEL,
  RESULT_STATUS_TAG_TYPE,
} from '@/types/execution'

export const RESULT_FILTER_OPTIONS = [
  { label: '通过', value: 'passed' },
  { label: '失败', value: 'failed' },
  { label: '错误', value: 'error' },
  { label: '超时', value: 'timeout' },
  { label: '跳过', value: 'skipped' },
]

export const RESULT_FILTER_OPTIONS_WITH_INCONCLUSIVE = [
  ...RESULT_FILTER_OPTIONS,
  { label: '证据不足', value: 'inconclusive' },
]

export interface ResultFilterState {
  status: string | null
  caseId: string | null
  caseName: string | null
  module: string | null
}

/** 把结果筛选状态映射为服务端分页/过滤查询参数（空值不下发）。 */
export function buildResultQueryParams(
  filters: ResultFilterState,
  page: number,
  pageSize: number,
): TestResultQueryParams {
  const params: TestResultQueryParams = {
    page: Math.max(1, Math.floor(Number(page) || 1)),
    page_size: Math.max(1, Math.floor(Number(pageSize) || 1)),
  }
  if (filters.status) params.status = filters.status
  const caseId = filters.caseId?.trim()
  if (caseId) params.case_id = caseId
  const keyword = filters.caseName?.trim()
  if (keyword) params.keyword = keyword
  if (filters.module) params.module = filters.module
  return params
}

interface ResultRowLike {
  status?: string | null
  case_id?: string | null
  test_case_id?: number | null
  case_name?: string | null
  module?: string | null
}

/** 状态 + 用例编号（精确）+ 用例名称（模糊）+ 模块 */
export function filterResultItems<T extends ResultRowLike>(
  items: T[],
  filters: ResultFilterState,
): T[] {
  let list = items
  if (filters.status) list = list.filter((row) => row.status === filters.status)
  const caseId = filters.caseId?.trim()
  if (caseId) {
    list = list.filter((row) => (row.case_id || `#${row.test_case_id}`) === caseId)
  }
  const caseName = filters.caseName?.trim().toLowerCase()
  if (caseName) {
    list = list.filter((row) => (row.case_name || '').toLowerCase().includes(caseName))
  }
  if (filters.module) list = list.filter((row) => row.module === filters.module)
  return list
}

export interface ResultColumnOptions {
  /** 错误/跳过原因列宽（执行监控 280，报告详情 300） */
  errorWidth?: number
  /** 传入后追加「操作」列（执行监控的单用例重试） */
  retry?: (row: TestResultItem) => ReturnType<typeof h> | null
}

export function buildResultColumns(options: ResultColumnOptions = {}): DataTableColumns<TestResultItem> {
  const columns: DataTableColumns<TestResultItem> = [
    {
      title: '用例编号',
      key: 'case_id',
      width: 150,
      fixed: 'left',
      ellipsis: { tooltip: true },
      render: (row) => row.case_id || `#${row.test_case_id}`,
    },
    {
      title: '用例名称',
      key: 'case_name',
      width: 200,
      ellipsis: { tooltip: true },
      render: (row) => row.case_name || '—',
    },
    {
      title: '模块',
      key: 'module',
      width: 100,
      ellipsis: { tooltip: true },
      render: (row) => row.module || '—',
    },
    {
      title: '步骤',
      key: 'step_index',
      width: 60,
      render: (row) => (row.step_index != null ? `#${row.step_index}` : '—'),
    },
    {
      title: '步骤名称',
      key: 'step_name',
      width: 200,
      ellipsis: { tooltip: true },
      render: (row) => row.step_name || '—',
    },
    {
      title: '状态',
      key: 'status',
      width: 80,
      render: (row) => {
        const tagType = (RESULT_STATUS_TAG_TYPE[row.status] || 'default') as TagProps['type']
        const label = RESULT_STATUS_LABEL[row.status] || row.status
        return h(NTag, { size: 'small', type: tagType, bordered: false }, { default: () => label })
      },
    },
    {
      title: '耗时',
      key: 'duration',
      width: 80,
      render: (row) => (row.duration != null ? `${Number(row.duration).toFixed(2)}s` : '—'),
    },
    {
      title: '错误/跳过原因',
      key: 'error_message',
      width: options.errorWidth ?? 280,
      ellipsis: { tooltip: true },
      render: (row) => row.error_message || '—',
    },
  ]

  if (options.retry) {
    const retry = options.retry
    columns.push({
      title: '操作',
      key: 'actions',
      width: 110,
      render: (row) => (canRetryExecutionResult(row) ? retry(row) : null),
    })
  }

  return columns
}
