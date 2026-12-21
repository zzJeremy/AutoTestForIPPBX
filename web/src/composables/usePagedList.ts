/** 列表分页状态（remote 表格共用，保持原有 page/pageSize/pageSizes 行为）。 */

import { reactive } from 'vue'

export interface PagedListOptions {
  pageSize?: number
  pageSizes?: number[]
  showSizeChanger?: boolean
}

export function usePagedList(loader: () => void, options: PagedListOptions = {}) {
  const pagination = reactive({
    page: 1,
    pageSize: options.pageSize ?? 20,
    itemCount: 0,
    showSizeChanger: options.showSizeChanger ?? true,
    pageSizes: options.pageSizes ?? [10, 20, 50, 100],
    onChange: (page: number) => {
      pagination.page = page
      loader()
    },
    onUpdatePageSize: (pageSize: number) => {
      pagination.pageSize = pageSize
      pagination.page = 1
      loader()
    },
  })
  return pagination
}
