import { test, expect, type Page } from '@playwright/test'

const baseDevice = {
  id: 1,
  name: '实验室 IPPBX',
  device_type: 'ippbx',
  ip_address: '198.51.100.6',
  port: 5060,
  status: 'online',
  sip_user: '489999',
  sip_extension: '489999',
  web_url: 'http://198.51.100.6',
  web_user: 'admin',
  has_secret: true,
  description: '6U 被测设备',
  location: '实验室',
  created_at: '2026-11-26T00:00:00Z',
  updated_at: '2026-11-26T00:00:00Z',
}

function envelope<T>(data: T, message = 'ok') {
  return { success: true, message, data }
}

async function mockDeviceApi(page: Page, initial = [baseDevice]) {
  const state = { devices: [...initial] }
  await page.route('**/api/device/list*', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(envelope({
      items: state.devices,
      total: state.devices.length,
      page: 1,
      page_size: 100,
    })),
  }))
  await page.route('**/api/device/detail/*', (route) => {
    const id = Number(route.request().url().split('/').pop())
    const device = state.devices.find((item) => item.id === id)
    return route.fulfill({
      status: device ? 200 : 404,
      contentType: 'application/json',
      body: JSON.stringify(device ? envelope(device) : { detail: 'Device not found' }),
    })
  })
  await page.route('**/api/device/create', (route) => {
    const payload = route.request().postDataJSON()
    const created = { ...baseDevice, ...payload, id: Math.max(0, ...state.devices.map((item) => item.id)) + 1 }
    state.devices.push(created)
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(envelope({ id: created.id, name: created.name, has_secret: false }, 'Device created')),
    })
  })
  await page.route('**/api/device/update/*', (route) => {
    const id = Number(route.request().url().split('/').pop())
    const payload = route.request().postDataJSON()
    state.devices = state.devices.map((item) => item.id === id ? { ...item, ...payload } : item)
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(envelope(null, 'Device updated')),
    })
  })
  await page.route('**/api/device/delete/*', (route) => {
    const id = Number(route.request().url().split('/').pop())
    state.devices = state.devices.filter((item) => item.id !== id)
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(envelope(null, 'Device deleted')),
    })
  })
  await page.route('**/api/device/health-check', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(envelope(state.devices.map((device) => ({
      device_id: device.id,
      name: device.name,
      ip_address: device.ip_address,
      sip_status: 'ok',
      web_status: 'ok',
      ping_status: 'reachable',
      sip_code: 200,
      web_code: 200,
    })))),
  }))
  return state
}

test.describe('设备管理页面（多设备架构）', () => {
  test('已有设备时仍可添加第二台设备（对呼对测）', async ({ page }) => {
    await mockDeviceApi(page)
    await page.goto('/devices')

    await expect(page.getByText('198.51.100.6')).toBeVisible()
    await expect(page.getByRole('button', { name: '添加设备' })).toBeVisible()
    await expect(page.getByRole('button', { name: '编辑' })).toBeVisible()
  })

  test('添加设备成功后列表展示（可配置多台）', async ({ page }) => {
    await mockDeviceApi(page, [])
    await page.goto('/devices')
    await expect(page.getByText('尚未配置被测设备')).toBeVisible()
    await page.getByRole('button', { name: '添加设备' }).click()
    await page.getByRole('dialog').getByPlaceholder('IPPBX 主设备').fill('6U 被测设备')
    await page.getByRole('dialog').getByPlaceholder('198.51.100.1').fill('198.51.100.6')
    await page.getByRole('button', { name: '添加', exact: true }).click()

    await expect(page.getByText('设备添加成功')).toBeVisible()
    await expect(page.getByText('6U 被测设备')).toBeVisible()
  })

  test('编辑现有设备后列表同步更新', async ({ page }) => {
    await mockDeviceApi(page)
    await page.goto('/devices')
    await page.getByRole('button', { name: '编辑' }).click()
    await expect(page.getByText('编辑设备')).toBeVisible()
    await page.getByRole('dialog').getByPlaceholder('IPPBX 主设备').fill('6U 新名称')
    await page.getByRole('button', { name: '保存' }).click()

    await expect(page.getByText('设备更新成功')).toBeVisible()
    await expect(page.getByText('6U 新名称')).toBeVisible()
  })

  test('删除设备后可继续添加', async ({ page }) => {
    await mockDeviceApi(page)
    await page.goto('/devices')
    await page.getByRole('button', { name: '删除' }).click()
    await expect(page.getByText('确认删除')).toBeVisible()
    await page.getByRole('button', { name: '删除', exact: true }).last().click()

    await expect(page.getByText('设备删除成功')).toBeVisible()
    await expect(page.getByText('尚未配置被测设备')).toBeVisible()
    await expect(page.getByRole('button', { name: '添加设备' })).toBeVisible()
  })

  test('健康检查覆盖当前设备', async ({ page }) => {
    await mockDeviceApi(page)
    await page.goto('/devices')
    await page.getByRole('button', { name: '健康检查' }).click()
    await expect(page.getByText('健康检查完成，共检查 1 台设备')).toBeVisible()
  })

  test('设备状态标签显示正确', async ({ page }) => {
    await mockDeviceApi(page)
    await page.goto('/devices')
    await expect(page.locator('.n-tag').filter({ hasText: '在线' })).toBeVisible()
  })
})
