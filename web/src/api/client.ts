/**
 * API 客户端兼容入口
 *
 * 历史上的两套客户端已合并：底层请求位于 core.ts，各领域 API 位于
 * case.ts / execution.ts / report.ts / device.ts / settings.ts。
 * 保留本文件，避免既有视图的 import 路径失效。
 */

export { apiClient } from '@/api/core'
export type { ApiEnvelope, PaginatedData, PageParams } from '@/api/core'
export { caseApi } from '@/api/case'
export { testApi } from '@/api/execution'
export { deviceApi } from '@/api/device'
export { reportApi } from '@/api/report'
export { settingsApi } from '@/api/settings'
