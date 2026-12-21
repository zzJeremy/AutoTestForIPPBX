import { beforeEach, describe, expect, expectTypeOf, it, vi } from 'vitest'

import { testApi } from '@/api/execution'
import {
  deviceApi,
  getDeviceListLoadErrorMessage,
  listExecutionDevices,
  toExecutionDeviceOptions,
} from '@/api/device'
import type { ApiEnvelope, PaginatedData } from '@/api/core'
import type { Device } from '@/api/device'
import {
  buildExecutionRequest,
  getExecutionDeviceDisplayLabel,
  getExecutionRunErrorMessage,
  type ExecutionRequest,
} from '@/types/execution'

const { coreGet, corePost } = vi.hoisted(() => ({
  coreGet: vi.fn(),
  corePost: vi.fn(),
}))

vi.mock('@/api/core', () => ({
  apiClient: { get: coreGet, post: corePost },
}))

const SECRET = 'never-send-this-password'

function devicePage(items: Device[], total = items.length, page = 1) {
  const data: PaginatedData<Device> = { items, total, page, page_size: 100 }
  const response: ApiEnvelope<PaginatedData<Device>> = {
    success: true,
    message: 'ok',
    data,
  }
  return response
}

function device(id: number): Device {
  return {
    id,
    name: `实验室设备 ${id}`,
    device_type: 'ippbx',
    ip_address: `192.0.2.${10 + id}`,
    port: 5060,
    status: 'online',
  }
}

describe('execution device request contract', () => {
  beforeEach(() => {
    coreGet.mockReset()
    corePost.mockReset()
  })

  it('requires device_id and does not expose device_config', () => {
    expectTypeOf<keyof ExecutionRequest>().toEqualTypeOf<
      'test_case_ids' | 'device_id' | 'triggered_by' | 'notes'
    >()
    expectTypeOf<ExecutionRequest['device_id']>().toEqualTypeOf<number>()
  })

  it('submits only the selected device ID through /test/run', async () => {
    corePost.mockResolvedValue({
      success: true,
      message: 'submitted',
      data: { batch_id: 'EXEC-1', execution_id: 1 },
    })
    const unsafeInput = {
      test_case_ids: [11, 12],
      device_id: 7,
      triggered_by: 'web',
      notes: 'batch',
      device_config: { web_password: SECRET },
      web_password: SECRET,
      sip_password: SECRET,
    } as unknown as ExecutionRequest

    await testApi.run(unsafeInput)

    expect(corePost).toHaveBeenCalledWith('/test/run', {
      test_case_ids: [11, 12],
      device_id: 7,
      triggered_by: 'web',
      notes: 'batch',
    })
    expect(JSON.stringify(corePost.mock.calls)).not.toContain(SECRET)
  })

  it('rejects missing or invalid device IDs instead of falling back to global config', () => {
    for (const invalid of [undefined, null, 0, -1, 1.5, Number.NaN, Number.MAX_SAFE_INTEGER + 1]) {
      expect(() => buildExecutionRequest([1], invalid)).toThrow('未选择执行设备')
    }
  })

  it('changes only device_id when the current device changes', () => {
    const options = { triggered_by: 'web', notes: 'same batch' }
    expect(buildExecutionRequest([3, 4], 7, options)).toEqual({
      test_case_ids: [3, 4],
      device_id: 7,
      ...options,
    })
    expect(buildExecutionRequest([3, 4], 8, options)).toEqual({
      test_case_ids: [3, 4],
      device_id: 8,
      ...options,
    })
  })

  it('reports actionable run failures without echoing response bodies', () => {
    const error = {
      response: { status: 403, data: { detail: SECRET } },
      message: 'Request failed with status code 403',
    }
    expect(getExecutionRunErrorMessage(error)).toContain('无权执行')
    expect(getExecutionRunErrorMessage(error)).not.toContain(SECRET)
    expect(getExecutionRunErrorMessage({ response: { status: 404 } })).toContain('不存在')
    expect(getExecutionRunErrorMessage({ response: { status: 503 } })).toContain('暂不可用')
  })
})

describe('execution device list API', () => {
  beforeEach(() => {
    coreGet.mockReset()
    corePost.mockReset()
  })

  it('calls /device/list with the backend maximum page size', async () => {
    coreGet.mockResolvedValue(devicePage([device(1)]))

    await expect(deviceApi.list({ page: 1, page_size: 100 })).resolves.toEqual(
      devicePage([device(1)]),
    )
    expect(coreGet).toHaveBeenCalledWith('/device/list', {
      params: { page: 1, page_size: 100 },
    })
  })

  it('projects name/IP/type only and strips password-like fields', async () => {
    const unsafeDevice = {
      ...device(1),
      sip_password: SECRET,
      web_password: SECRET,
      web_user: 'admin',
      device_config: { password: SECRET },
      access_token: SECRET,
    } as Device
    coreGet.mockResolvedValue(devicePage([unsafeDevice]))

    const devices = await listExecutionDevices()
    const options = toExecutionDeviceOptions(devices)

    expect(devices).toEqual([{
      id: 1,
      name: '实验室设备 1',
      device_type: 'ippbx',
      ip_address: '198.51.100.67',
    }])
    expect(options).toEqual([{
      value: 1,
      label: '实验室设备 1（198.51.100.67 · ippbx）',
    }])
    expect(JSON.stringify({ devices, options })).not.toContain(SECRET)
    expect(JSON.stringify({ devices, options })).not.toContain('web_user')
    expect(JSON.stringify({ devices, options })).not.toContain('device_config')
  })

  it('loads every page and de-duplicates devices by ID', async () => {
    const firstPage = Array.from({ length: 100 }, (_, index) => device(index + 1))
    coreGet
      .mockResolvedValueOnce(devicePage(firstPage, 101, 1))
      .mockResolvedValueOnce(devicePage([device(1), device(101)], 101, 2))

    const devices = await listExecutionDevices()

    expect(coreGet).toHaveBeenCalledTimes(2)
    expect(coreGet).toHaveBeenNthCalledWith(1, '/device/list', {
      params: { page: 1, page_size: 100 },
    })
    expect(coreGet).toHaveBeenNthCalledWith(2, '/device/list', {
      params: { page: 2, page_size: 100 },
    })
    expect(devices).toHaveLength(101)
    expect(devices.at(-1)?.id).toBe(101)
  })

  it('fails clearly when a later page cannot be loaded', async () => {
    coreGet
      .mockResolvedValueOnce(devicePage([device(1)], 2, 1))
      .mockRejectedValueOnce(new Error('network down'))

    await expect(listExecutionDevices()).rejects.toThrow('network down')
  })

  it('maps empty, forbidden and server failures to explicit device-management guidance', async () => {
    coreGet.mockResolvedValue(devicePage([], 0))
    await expect(listExecutionDevices()).resolves.toEqual([])

    const forbidden = {
      response: { status: 403, data: { detail: SECRET } },
      message: 'Request failed with status code 403',
    }
    expect(getDeviceListLoadErrorMessage(forbidden)).toContain('无权限（403）')
    expect(getDeviceListLoadErrorMessage(forbidden)).toContain('设备管理')
    expect(getDeviceListLoadErrorMessage(forbidden)).not.toContain('全局配置')
    expect(getDeviceListLoadErrorMessage(forbidden)).not.toContain(SECRET)
    expect(getDeviceListLoadErrorMessage({ response: { status: 500 } })).toContain('服务暂不可用')
    expect(getDeviceListLoadErrorMessage(new Error('network down'))).toContain('network down')
  })
})

describe('execution monitor device label', () => {
  it('accepts only a valid device ID with a bounded display label', () => {
    expect(getExecutionDeviceDisplayLabel({
      device_id: '7',
      device_label: '  实验室设备（198.51.100.67 · ippbx）  ',
    })).toBe('实验室设备（198.51.100.67 · ippbx）')
    expect(getExecutionDeviceDisplayLabel({ device_id: '7', device_label: 'x'.repeat(400) }))
      .toHaveLength(300)
  })

  it('does not display a label for global configuration or malformed queries', () => {
    expect(getExecutionDeviceDisplayLabel({ device_label: '设备' })).toBeNull()
    expect(getExecutionDeviceDisplayLabel({ device_id: '0', device_label: '设备' })).toBeNull()
    expect(getExecutionDeviceDisplayLabel({ device_id: '7', device_label: ['设备'] })).toBeNull()
    expect(getExecutionDeviceDisplayLabel({ device_id: '7', device_label: '   ' })).toBeNull()
  })
})
