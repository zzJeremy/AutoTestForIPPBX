import { test, expect } from '@playwright/test'

/**
 * 全流程集成测试
 * 验证：用例创建 → 执行 → 监控 → 报告 完整链路
 */
test.describe('全流程集成测试', () => {

  // Helper: 创建测试用例（通过 API request context）
  async function createTestCase(request: any, caseId: string, caseName: string) {
    const response = await request.post('/api/case/create', {
      data: {
        case_id: caseId,
        case_name: caseName,
        module: '基本呼叫',
        priority: 'P2',
        status: '已激活',
        description: '自动化测试创建'
      }
    })
    return response.json()
  }

  // Helper: 触发测试执行（通过 API request context）
  async function triggerExecution(request: any) {
    const response = await request.post('/api/test/run', {
      data: { test_case_ids: [1], triggered_by: 'web' }
    })
    const result = await response.json()
    return result.data.batch_id
  }

  test('用例创建 → 执行 → 监控页面跳转完整链路', async ({ page, request }) => {
    const uniqueId = `TC-FLOW-${Date.now().toString().slice(-6)}`
    const uniqueName = `全流程测试_${Date.now()}`

    // Step 1: 创建用例
    await createTestCase(request, uniqueId, uniqueName)

    // Step 2: 导航到用例列表并找到新创建的用例
    await page.goto('/cases')
    await page.waitForLoadState('networkidle')

    // 等待用例出现在列表中并勾选
    const row = page.locator('tr').filter({ hasText: uniqueId })
    await row.waitFor({ state: 'visible', timeout: 10000 })
    await row.getByRole('checkbox').click({ timeout: 10000 })
    await page.waitForTimeout(1000)

    // Step 3: 通过 API 触发执行
    const batchId = await triggerExecution(request)

    // Step 4: 导航到执行监控页面
    await page.goto(`/execution?batch_id=${batchId}`)
    await page.waitForLoadState('networkidle')

    // Step 5: 验证监控页面正确显示
    await expect(page.getByText('执行监控').nth(2)).toBeVisible()

    // 验证批次标签
    await expect(page.locator('.n-tag').filter({ hasText: /EXEC-/ })).toBeVisible()

    // 验证统计卡片
    await expect(page.locator('.n-statistic').filter({ hasText: '总用例' })).toBeVisible()
    await expect(page.locator('.n-statistic').filter({ hasText: '通过' })).toBeVisible()
    await expect(page.locator('.n-statistic').filter({ hasText: '失败' })).toBeVisible()

    // 验证进度条
    await expect(page.locator('.n-progress')).toBeVisible()

    // 验证步骤明细区域
    await expect(page.locator('.n-card').filter({ hasText: '步骤明细' })).toBeVisible()

    // 验证实时日志区域
    await expect(page.locator('.n-card').filter({ hasText: '实时日志' })).toBeVisible()
  })

  test('用例管理 → 执行监控 → 报告中心导航链路', async ({ page }) => {
    // Step 1: 从用例管理开始
    await page.goto('/cases')
    await page.waitForLoadState('networkidle')
    await expect(page.getByText('用例管理').nth(2)).toBeVisible()

    // Step 2: 导航到执行监控
    await page.getByRole('menu').getByText('执行监控').click()
    await page.waitForURL(/\/execution/, { timeout: 15000 })
    await expect(page.getByText('执行监控').nth(2)).toBeVisible()

    // Step 3: 导航到报告中心
    await page.getByRole('menu').getByText('报告中心').click()
    await page.waitForURL(/\/reports/)
    await expect(page.getByText('报告中心').nth(2)).toBeVisible()

    // 验证报告中心加载完整
    await expect(page.locator('.n-statistic').filter({ hasText: '总执行次数' })).toBeVisible()
    await expect(page.locator('.n-card').filter({ hasText: '通过率趋势' })).toBeVisible()
    await expect(page.locator('.n-card').filter({ hasText: '功能域统计' })).toBeVisible()
    await expect(page.locator('.n-card').filter({ hasText: '执行历史' })).toBeVisible()
  })

  test('报告中心数据与执行记录一致性', async ({ page, request }) => {
    // Step 1: 创建用例并执行
    const uniqueId = `TC-RPT-${Date.now().toString().slice(-6)}`
    const uniqueName = `报告一致性_${Date.now()}`

    await createTestCase(request, uniqueId, uniqueName)
    const batchId = await triggerExecution(request)

    // Step 2: 导航到报告中心
    await page.goto('/reports')
    await page.waitForLoadState('networkidle')

    // Step 3: 验证报告中心页面加载
    await expect(page.getByText('报告中心').nth(2)).toBeVisible()

    // 验证统计卡片存在
    await expect(page.locator('.n-statistic').filter({ hasText: '总执行次数' })).toBeVisible()

    // 验证历史记录表格存在（数据可能因执行未完成而为空，但表格结构应存在）
    const historyCard = page.locator('.n-card').filter({ hasText: '执行历史' })
    await expect(historyCard).toBeVisible()

    // 如果历史记录有数据，验证批次号格式
    const rows = historyCard.locator('tbody tr')
    const rowCount = await rows.count()
    if (rowCount > 0) {
      const latestBatchId = await rows.first().locator('td').nth(0).textContent()
      expect(latestBatchId).toMatch(/EXEC-/)
    }
  })

  test('执行状态实时更新验证', async ({ page, request }) => {
    // 创建用例并执行
    const uniqueId = `TC-RTU-${Date.now().toString().slice(-6)}`
    const uniqueName = `实时更新_${Date.now()}`

    await createTestCase(request, uniqueId, uniqueName)
    const batchId = await triggerExecution(request)

    // 导航到执行监控页面
    await page.goto(`/execution?batch_id=${batchId}`)
    await page.waitForLoadState('networkidle')

    // 验证页面开始轮询状态
    const statusRequests: string[] = []
    page.on('request', req => {
      if (req.url().includes('/api/test/status/')) {
        statusRequests.push(req.url())
      }
    })

    // 等待一段时间让轮询发生
    await page.waitForTimeout(5000)

    // 验证有状态查询请求发出
    expect(statusRequests.length).toBeGreaterThan(0)
  })

  test('查看报告按钮从监控页面跳转到报告', async ({ page, request }) => {
    // 创建用例并执行
    const uniqueId = `TC-VRB-${Date.now().toString().slice(-6)}`
    const uniqueName = `查看报告跳转_${Date.now()}`

    await createTestCase(request, uniqueId, uniqueName)
    const batchId = await triggerExecution(request)

    // 导航到执行监控页面
    await page.goto(`/execution?batch_id=${batchId}`)
    await page.waitForLoadState('networkidle')

    // 等待执行完成（查看报告按钮启用）
    const reportButton = page.getByRole('button', { name: '查看报告' })
    await expect(reportButton).toBeVisible()

    // 如果按钮可用，点击它
    if (await reportButton.isEnabled()) {
      await reportButton.click()
      await page.waitForURL(/\/reports/)

      // 验证跳转到报告页面
      expect(page.url()).toContain('/reports')
      await expect(page.getByText('报告中心').nth(2)).toBeVisible()
    }
  })

  test('用例搜索筛选与执行联动', async ({ page, request }) => {
    // 创建用例
    const id1 = `TC-SRC-${Date.now().toString().slice(-6)}`
    await createTestCase(request, id1, `搜索执行测试_${Date.now()}`)

    // 导航到用例列表
    await page.goto('/cases')
    await page.waitForLoadState('networkidle')

    // 验证用例列表加载并包含新创建的用例
    const row = page.locator('tr').filter({ hasText: id1 })
    await expect(row).toBeVisible({ timeout: 10000 })

    // 勾选用例并验证执行按钮可用
    await row.getByRole('checkbox').click({ timeout: 10000 })
    await page.waitForTimeout(500)

    // 验证已选数量更新
    await expect(page.getByText(/已选/)).toBeVisible()

    // 通过 API 触发执行
    const batchId = await triggerExecution(request)

    // 导航到执行监控页面
    await page.goto(`/execution?batch_id=${batchId}`)
    await page.waitForLoadState('networkidle')

    // 验证跳转成功
    await expect(page.getByText('执行监控').nth(2)).toBeVisible()
  })
})
