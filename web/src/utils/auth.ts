/**
 * 前端认证工具
 * 负责访问令牌的本地存储与未认证跳转
 */

const TOKEN_KEY = 'ippbx_access_token'
const LOGIN_PATH = '/login'

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

/** 构造执行监控 WebSocket 地址；缺少批次或令牌时不建立连接。 */
export function buildExecutionWsUrl(
  batchId: string,
  token: string | null,
  location: Pick<Location, 'protocol' | 'host'> = window.location,
): string | null {
  const normalizedBatchId = batchId.trim()
  const normalizedToken = token?.trim()
  if (!normalizedBatchId || !normalizedToken) return null

  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
  const query = new URLSearchParams({ token: normalizedToken })
  return `${protocol}//${location.host}/ws/execution/${encodeURIComponent(normalizedBatchId)}?${query}`
}

/** WebSocket 认证失败（后端 1008，部分网关 403/4401）。 */
export function isWsAuthCloseCode(code: number): boolean {
  return code === 1008 || code === 403 || code === 4401
}

export function setToken(token: string): void {
  try {
    localStorage.setItem(TOKEN_KEY, token)
  } catch {
    // localStorage 不可用时忽略，保持页面可用
  }
}

export function clearToken(): void {
  try {
    localStorage.removeItem(TOKEN_KEY)
  } catch {
    // 忽略
  }
}

/**
 * 401 时清理登录态并跳转登录页。
 * 已在登录页时不再跳转，避免重定向循环。
 */
export function redirectToLogin(): void {
  clearToken()
  if (typeof window === 'undefined' || window.location.pathname === LOGIN_PATH) {
    return
  }
  const redirect = `${window.location.pathname}${window.location.search}${window.location.hash}`
  window.location.href = `${LOGIN_PATH}?redirect=${encodeURIComponent(redirect)}`
}
