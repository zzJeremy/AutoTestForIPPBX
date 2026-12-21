/**
 * API 客户端核心
 * 封装 Axios 请求，所有领域 API 模块基于此
 */

import axios from 'axios'
import type { AxiosInstance, AxiosRequestConfig, AxiosResponse } from 'axios'
import { getToken, redirectToLogin } from '@/utils/auth'

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api'

/**
 * 后端通用响应信封。
 * 注意：/api/settings GET、/api/test/status/{batch_id}、/api/device/types
 * 以及文件下载接口是原始响应，不套此信封。
 */
export interface ApiEnvelope<T> {
  success: boolean
  message: string
  data: T
}

/** 通用分页 data 结构 */
export interface PaginatedData<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

/** 通用分页列表请求参数 */
export interface PageParams {
  page?: number
  page_size?: number
  keyword?: string
  [key: string]: unknown
}

class ApiClient {
  private client: AxiosInstance

  constructor() {
    this.client = axios.create({
      baseURL: API_BASE_URL,
      timeout: 30000,
      headers: {
        'Content-Type': 'application/json',
      },
    })

    // 请求拦截器：附加访问令牌
    this.client.interceptors.request.use(
      (config) => {
        const token = getToken()
        if (token) {
          config.headers.Authorization = `Bearer ${token}`
        }
        return config
      },
      (error) => {
        return Promise.reject(error)
      }
    )

    // 响应拦截器
    this.client.interceptors.response.use(
      (response) => response,
      (error) => {
        console.error('API Error:', error.response?.data || error.message)
        if (error.response?.status === 401) {
          redirectToLogin()
        }
        return Promise.reject(error)
      }
    )
  }

  async get<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
    const response: AxiosResponse<T> = await this.client.get(url, config)
    return response.data
  }

  async post<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
    const response: AxiosResponse<T> = await this.client.post(url, data, config)
    return response.data
  }

  async put<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
    const response: AxiosResponse<T> = await this.client.put(url, data, config)
    return response.data
  }

  async delete<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
    const response: AxiosResponse<T> = await this.client.delete(url, config)
    return response.data
  }
}

export const apiClient = new ApiClient()