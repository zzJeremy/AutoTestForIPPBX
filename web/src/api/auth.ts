/**
 * 认证 API 客户端
 * 与后端 /api/auth 对齐
 */

import { apiClient } from '@/api/core'

interface LoginRequest {
  username: string
  password: string
}

interface LoginResponse {
  access_token: string
  token_type: string
  expires_in: number
  role?: 'admin' | 'operator'
}

export type UserRole = 'admin' | 'operator'

export interface PlatformUser {
  id: number
  username: string
  role: UserRole
  disabled: boolean
  created_at: string
  updated_at: string
}

export interface UserCreate {
  username: string
  password: string
  role?: UserRole
  disabled?: boolean
}

export interface UserUpdate {
  username?: string
  password?: string | null
  role?: UserRole
  disabled?: boolean
}

export function validateUserPassword(password: string): string | null {
  if (password.length < 16) return '密码至少需要 16 个字符'
  if (new TextEncoder().encode(password).length > 72) return '密码不能超过 72 个 UTF-8 字节'
  return null
}

export const authApi = {
  login: (data: LoginRequest) => apiClient.post<LoginResponse>('/auth/login', data),
  logout: () => apiClient.post('/auth/logout'),
  listUsers: () => apiClient.get<{ items: PlatformUser[]; total: number }>('/auth/users'),
  createUser: (data: UserCreate) => apiClient.post<PlatformUser>('/auth/users', data),
  updateUser: (id: number, data: UserUpdate) => apiClient.put<PlatformUser>(`/auth/users/${id}`, data),
  deleteUser: (id: number) => apiClient.delete<void>(`/auth/users/${id}`),
}
