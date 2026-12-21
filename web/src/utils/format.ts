/** 通用展示、错误文案与文件下载小工具（跨视图共用，行为与各视图原有实现一致）。 */

/** 本地日期时间（无效输入原样返回，空值显示 —） */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—'
  try {
    const date = new Date(value)
    if (Number.isNaN(date.getTime())) return value
    return date.toLocaleString('zh-CN', { hour12: false })
  } catch {
    return value
  }
}

/** 以「秒」为单位的耗时（>=60 显示分秒） */
export function formatDurationSeconds(value: number | null | undefined): string {
  if (value == null) return '—'
  if (value < 60) return `${value}秒`
  const minutes = Math.floor(value / 60)
  const seconds = value % 60
  return `${minutes}分${seconds}秒`
}

/** 从 Error 提取可展示文案（不回显响应体，避免凭据泄漏） */
export function errorText(error: unknown, fallback = '未知错误'): string {
  if (error instanceof Error && error.message) return error.message
  return fallback
}

/** 从 axios 风格错误提取后端 detail/message；默认 message 优先，detailFirst 时 detail 优先 */
export function apiErrorMessage(
  error: unknown,
  fallback: string,
  options: { detailFirst?: boolean } = {},
): string {
  const candidate = error as {
    response?: { data?: { detail?: unknown; message?: unknown } }
    message?: unknown
  } | null
  const data = candidate?.response?.data
  const detail = typeof data?.detail === 'string' ? data.detail : ''
  const message = typeof data?.message === 'string' ? data.message : ''
  const raw = typeof candidate?.message === 'string' ? candidate.message : ''
  const picked = options.detailFirst ? detail || message || raw : message || raw || detail
  return picked || fallback
}

/** 触发浏览器下载（临时挂载 a 标签，兼容各浏览器） */
export function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = window.URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  window.URL.revokeObjectURL(url)
}
