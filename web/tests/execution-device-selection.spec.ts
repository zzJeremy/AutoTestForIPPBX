import { expect, test, type Page } from '@playwright/test'

const SECRET = 'playwright-device-secret-do-not-render'
const DEVICE_LABEL = '实验室 IPPBX（198.51.100.8 · ippbx）'

function envelope<T>(data: T, message = 'ok') {
  return { success: true, message, data }
}

async function mockCasePage(page: Page) {
  await page.route('**/api/case/dropdowns', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(envelope({ groups: [] })),
  }))
  await page.route('**/api/case/list*', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(envelope({
      items: [{
        id: 11,
        case_id: 'TC-CALL-001',
        case_name: '设备选择安全用例',
        module: '基本呼叫',
        sub_function: '',
        priority: 'P1',
        case_type: '功能测试',
        device_model: '全系列',
        protocol: 'SIP',
        status: '已激活',
        designer: 'security',
        update_date: '2026-11-25',
      }],
      total: 1,
      page: 1,
      page_size: 20,
    })),
  }))
}

async function mockExecutionPage(page: Page) {
  await page.route('**/api/test/status/**', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      batch_id: 'EXEC-SAFE-1',
      status: 'passed',
      progress: 100,
      current_case: null,
      passed: 1,
      failed: 0,
      errors: 0,
      skipped: 0,
      total: 1,
    }),
  }))
  await page.route('**/api/test/list*', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(envelope({
      items: [{
        id: 1,
        batch_id: 'EXEC-SAFE-1',
        status: 'passed',
        trigger_type: 'manual',
        triggered_by: 'web',
        total_cases: 1,
        passed_count: 1,
        failed_count: 0,
        error_count: 0,
        skipped_count: 0,
        created_at: '2026-11-25T00:00:00Z',
      }],
      total: 1,
      page: 1,
      page_size: 50,
    })),
  }))
  await page.route('**/api/test/results/**', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(envelope({ items: [], total: 0, page: 1, page_size: 20 })),
  }))
  await page.routeWebSocket('**/ws/execution/**', (ws) => ws.close())
}

async function selectFirstCase(page: Page) {
  const row = page.locator('tr').filter({ hasText: 'TC-CALL-001' })
  await expect(row).toBeVisible()
  await row.getByRole('checkbox').click()
  await expect(page.getByRole('button', { name: '执行选中' })).toBeEnabled()
}

test.describe('执行设备选择安全边界', () => {
  test.beforeEach(async ({ page }) => {
    await mockCasePage(page)
    await mockExecutionPage(page)
  })

  test('只提交 device_id，不在页面、路由或存储中暴露密码', async ({ page }) => {
    const runBodies: Record<string, unknown>[] = []
    await page.route('**/api/device/list*', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(envelope({
        items: [{
          id: 7,
          name: '实验室 IPPBX',
          device_type: 'ippbx',
          ip_address: '198.51.100.8',
          port: 5060,
          status: 'online',
          sip_password: SECRET,
          web_password: SECRET,
          web_user: 'admin',
          device_config: { password: SECRET },
        }],
        total: 1,
        page: 1,
        page_size: 100,
      })),
    }))
    await page.route('**/api/test/run', async (route) => {
      runBodies.push(route.request().postDataJSON())
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(envelope({
          batch_id: 'EXEC-SAFE-1',
          execution_id: 1,
          total_cases: 1,
          status: 'pending',
        })),
      })
    })

    await page.goto('/cases')
    await expect(page.getByText(DEVICE_LABEL)).toBeVisible()
    await expect(page.locator('.execution-device-card .n-select')).toHaveCount(1)
    await expect(page.locator('body')).not.toContainText(SECRET)

    await selectFirstCase(page)
    await page.getByRole('button', { name: '执行选中' }).click()
    await expect(page).toHaveURL(/batch_id=EXEC-SAFE-1/)
    await expect(page).toHaveURL(/device_id=7/)
    await expect(page.getByText(`执行设备：${DEVICE_LABEL}`)).toBeVisible()

    expect(runBodies).toHaveLength(1)
    expect(runBodies[0]).toMatchObject({ test_case_ids: [11], device_id: 7 })
    for (const forbidden of ['device_config', 'sip_password', 'web_password', 'password']) {
      expect(runBodies[0]).not.toHaveProperty(forbidden)
    }
    expect(JSON.stringify(runBodies)).not.toContain(SECRET)
    expect(JSON.stringify(await page.evaluate(() => ({ ...localStorage })))).not.toContain(SECRET)
    expect(page.url()).not.toContain(SECRET)
    await expect(page.locator('body')).not.toContainText(SECRET)
  })

  test('多台设备时默认选中第一台并可正常执行', async ({ page }) => {
    const runBodies: Record<string, unknown>[] = []
    await page.route('**/api/device/list*', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(envelope({
        items: [
          { id: 7, name: '实验室 IPPBX', device_type: 'ippbx', ip_address: '198.51.100.8' },
          { id: 8, name: '另一台 IPPBX', device_type: 'ippbx', ip_address: '198.51.100.66' },
        ],
        total: 2,
        page: 1,
        page_size: 100,
      })),
    }))
    await page.route('**/api/test/run', async (route) => {
      runBodies.push(route.request().postDataJSON())
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(envelope({ batch_id: 'EXEC-SAFE-1', execution_id: 1 })) })
    })

    await page.goto('/cases')
    await expect(page.getByText('当前：实验室 IPPBX')).toBeVisible()
    const row = page.locator('tr').filter({ hasText: 'TC-CALL-001' })
    await row.getByRole('checkbox').click()
    await page.getByRole('button', { name: '执行选中' }).click()

    await expect(page).toHaveURL(/batch_id=EXEC-SAFE-1/)
    expect(runBodies).toHaveLength(1)
    expect(runBodies[0]).toMatchObject({ test_case_ids: [11], device_id: 7 })
  })

  test('设备列表为空时明确提示且禁止执行', async ({ page }) => {
    await page.route('**/api/device/list*', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(envelope({ items: [], total: 0, page: 1, page_size: 100 })),
    }))

    await page.goto('/cases')
    await expect(page.getByText(/暂无可用设备.*设备管理/)).toBeVisible()
    await expect(page.getByText('未配置', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '执行选中' })).toBeDisabled()
  })

  test('设备列表 403 时明确提示且不渲染后端错误体', async ({ page }) => {
    await page.route('**/api/device/list*', (route) => route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({ detail: SECRET }),
    }))

    await page.goto('/cases')
    await expect(page.getByText(/无权限（403）.*设备管理/).first()).toBeVisible()
    await expect(page.getByText('未配置', { exact: true })).toBeVisible()
    await expect(page.locator('body')).not.toContainText(SECRET)
  })

  test('设备列表加载失败时提供明确提示和重试入口', async ({ page }) => {
    await page.route('**/api/device/list*', (route) => route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({ detail: SECRET }),
    }))

    await page.goto('/cases')
    await expect(page.getByText(/服务暂不可用.*设备管理/).first()).toBeVisible()
    await expect(page.getByRole('button', { name: '刷新设备' })).toBeEnabled()
    await expect(page.locator('body')).not.toContainText(SECRET)
  })
})
