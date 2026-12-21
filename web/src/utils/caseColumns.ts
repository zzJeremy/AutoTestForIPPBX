/** 用例列表/选择器共用的表格列（标题、宽度可覆盖，渲染与各页原有内联定义一致）。 */

import { h } from 'vue'
import { NTag } from 'naive-ui'
import type { DataTableColumns, TagProps } from 'naive-ui'
import { priorityColorMap, statusColorMap } from '@/constants/caseOptions'

type AnyColumn = DataTableColumns<any>[number]

export function caseIdTextColumn(title = '用例ID', width = 140): AnyColumn {
  return {
    title,
    key: 'case_id',
    width,
    ellipsis: { tooltip: true },
    render: (row) => h('span', { class: 'mono' }, row.case_id),
  }
}

export function caseNameColumn(title = '用例名称', minWidth = 180): AnyColumn {
  return {
    title,
    key: 'case_name',
    minWidth,
    ellipsis: { tooltip: true },
    render: (row) => row.case_name || '—',
  }
}

export function caseModuleColumn(title = '模块', width = 100): AnyColumn {
  return {
    title,
    key: 'module',
    width,
    ellipsis: { tooltip: true },
    render: (row) => row.module || '—',
  }
}

export function priorityTagColumn(title = '优先级', width = 80): AnyColumn {
  return {
    title,
    key: 'priority',
    width,
    render: (row) => {
      const type = (priorityColorMap[row.priority || ''] || 'default') as TagProps['type']
      return h(NTag, { size: 'small', type, bordered: false }, { default: () => row.priority || '—' })
    },
  }
}

export function statusTagColumn(title = '状态', width = 80): AnyColumn {
  return {
    title,
    key: 'status',
    width,
    render: (row) => {
      const type = (statusColorMap[row.status || ''] || 'default') as TagProps['type']
      return h(NTag, { size: 'small', type, bordered: false }, { default: () => row.status || '—' })
    },
  }
}
