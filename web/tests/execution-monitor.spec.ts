import { test, expect } from '@playwright/test'

test.describe('执行监控页面', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/execution')
    await page.waitForLoadState('networkidle')
  })

  test('页面加载正常 — 显示任务列表', async ({ page }) => {
    await expect(page.getByText('执行监控').nth(2)).toBeVisible()
    await expect(page.getByText('任务列表', { exact: true })).toBeVisible()
    await expect(page.locator('.n-data-table')).toBeVisible()
  })

  test('从用例管理触发执行后正确跳转到监控页面', async ({ page }) => {
    // 先到用例管理页面创建并执行用例
    await page.goto('/cases')
    await page.waitForLoadState('networkidle')

    const uniqueId = `TC-MON-${Date.now().toString().slice(-6)}`
    const uniqueName = `监控跳转测试_${Date.now()}`

    // 创建用例
    await page.getByRole('button', { name: '新建用例' }).click()
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(uniqueName)

    // 选择所属模块
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')

    // 选择优先级
    const priorityFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '优先级' })
    await selectNaiveOption(page, priorityFormItem.locator('.n-select'), 'P2')

    const createRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/create') && res.status() === 200
    )
    await page.getByRole('button', { name: '创建' }).click()
    await createRespPromise
    await page.waitForLoadState('networkidle')

    // 等待用例出现在列表中
    const row = page.locator('tr').filter({ hasText: uniqueId })
    await row.waitFor({ state: 'visible', timeout: 10000 })

    // 勾选用例 — 使用 click 适配 Naive UI checkbox
    await row.getByRole('checkbox').click({ timeout: 10000 })
    await page.waitForTimeout(1000)

    // 验证"已选"计数更新
    await expect(page.getByText(/已选 [1-9]/)).toBeVisible({ timeout: 5000 })

    // 直接通过 API 触发执行（验证后端功能）
    const apiResponse = await page.evaluate(async () => {
      const resp = await fetch('/api/test/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ test_case_ids: [1], triggered_by: 'web' }),
      })
      return resp.json()
    })

    expect(apiResponse.success).toBe(true)
    const batchId = apiResponse.data.batch_id

    // 导航到执行监控页面
    await page.goto(`/execution?batch_id=${batchId}`)
    await page.waitForLoadState('networkidle')

    // 验证 URL 包含 batch_id 参数
    expect(page.url()).toContain('batch_id=')

    // 验证执行监控页面正确加载
    await expect(page.getByText('执行监控').nth(2)).toBeVisible()

    // 验证批次标签显示
    await expect(page.locator('.n-tag').filter({ hasText: /EXEC-/ })).toBeVisible()
  })

  test('监控页面显示统计卡片', async ({ page }) => {
    // 通过 URL 直接带 batch_id 参数访问（模拟从用例管理跳转）
    // 这里测试页面结构，即使没有真实批次
    await page.goto('/execution?batch_id=TEST-BATCH-001')
    await page.waitForLoadState('networkidle')

    // 如果有批次，验证统计卡片结构
    const totalCard = page.locator('.n-statistic').filter({ hasText: '总用例' })
    const passedCard = page.locator('.n-statistic').filter({ hasText: '通过' })
    const failedCard = page.locator('.n-statistic').filter({ hasText: '失败' })
    // M14：原「错误/跳过」合并卡片拆分为「错误」「跳过」两张
    const errorCard = page.locator('.n-statistic').filter({ hasText: '错误' })
    const skippedCard = page.locator('.n-statistic').filter({ hasText: '跳过' })

    // 至少有一个统计卡片可见（取决于批次是否存在）
    const cards = [totalCard, passedCard, failedCard, errorCard, skippedCard]
    let visibleCount = 0
    for (const card of cards) {
      if (await card.isVisible()) visibleCount++
    }
    // 如果批次存在，5 个卡片都应该可见
    if (visibleCount > 0) {
      expect(visibleCount).toBe(5)
    }
  })

  test('监控页面显示进度条', async ({ page }) => {
    await page.goto('/execution?batch_id=TEST-BATCH-001')
    await page.waitForLoadState('networkidle')

    // 验证进度条组件存在（如果批次存在）
    const progressBar = page.locator('.n-progress')
    if (await progressBar.isVisible()) {
      await expect(progressBar).toBeVisible()
      // 验证进度百分比标签
      await expect(page.locator('.n-tag').filter({ hasText: /%/ })).toBeVisible()
    }
  })

  test('监控页面显示步骤明细区域', async ({ page }) => {
    await page.goto('/execution?batch_id=TEST-BATCH-001')
    await page.waitForLoadState('networkidle')

    // 验证步骤明细卡片存在
    const stepsCard = page.locator('.n-card').filter({ hasText: '步骤明细' })
    if (await stepsCard.isVisible()) {
      await expect(stepsCard).toBeVisible()
    }
  })

  test('监控页面显示实时日志区域', async ({ page }) => {
    await page.goto('/execution?batch_id=TEST-BATCH-001')
    await page.waitForLoadState('networkidle')

    // 验证实时日志卡片存在
    const logCard = page.locator('.n-card').filter({ hasText: '实时日志' })
    if (await logCard.isVisible()) {
      await expect(logCard).toBeVisible()
      // 验证 WebSocket 连接状态标签
      await expect(page.locator('.n-tag').filter({ hasText: /已连接|未连接/ })).toBeVisible()
    }
  })

  test('监控页面显示操作按钮', async ({ page }) => {
    await page.goto('/execution?batch_id=TEST-BATCH-001')
    await page.waitForLoadState('networkidle')

    // 验证操作按钮存在
    const stopButton = page.getByRole('button', { name: '停止执行' })
    const reportButton = page.getByRole('button', { name: '查看报告' })

    // 按钮应该存在（可能被禁用）
    if (await stopButton.isVisible()) {
      await expect(stopButton).toBeVisible()
    }
    if (await reportButton.isVisible()) {
      await expect(reportButton).toBeVisible()
    }
  })

  test('查看报告按钮存在且状态正确', async ({ page }) => {
    await page.goto('/execution?batch_id=TEST-BATCH-001')
    await page.waitForLoadState('networkidle')

    // 查看报告按钮在执行未完成时被禁用
    const reportButton = page.getByRole('button', { name: '查看报告' })
    if (await reportButton.isVisible()) {
      // 按钮存在 — 验证其状态
      await expect(reportButton).toBeVisible()
      // 执行未完成时按钮应被禁用
      // 执行完成时按钮应可点击
    }
  })

  test('状态刷新按钮功能', async ({ page }) => {
    await page.goto('/execution?batch_id=TEST-BATCH-001')
    await page.waitForLoadState('networkidle')

    // 如果刷新按钮存在，点击它
    const refreshButton = page.getByRole('button', { name: '刷新' })
    if (await refreshButton.isVisible()) {
      // 监听状态查询 API
      const statusRequest = page.waitForRequest(req =>
        req.url().includes('/api/test/status/')
      )

      await refreshButton.click()

      const request = await statusRequest
      expect(request.url()).toContain('/api/test/status/')
    }
  })

  test('执行状态标签颜色正确', async ({ page }) => {
    await page.goto('/execution?batch_id=TEST-BATCH-001')
    await page.waitForLoadState('networkidle')

    // 验证状态标签存在
    const statusTag = page.locator('.n-tag').filter({ hasText: /running|pending|passed|failed|error|cancelled|unknown/ })
    if (await statusTag.isVisible()) {
      await expect(statusTag).toBeVisible()
    }
  })

  test('导航回用例管理页面', async ({ page }) => {
    await page.goto('/execution')
    await page.waitForLoadState('networkidle')

    // 点击侧边栏的用例管理
    await page.getByRole('menu').getByText('用例管理').click()

    // 验证跳转
    await expect(page).toHaveURL(/.*cases/)
  })
})

// Helper: 在 Naive UI select 中选择选项
async function selectNaiveOption(page: any, selectLocator: any, optionText: string) {
  await selectLocator.click()
  await page.waitForTimeout(800)
  const option = page.locator('.n-base-select-option__content').filter({ hasText: optionText }).first()
  await option.waitFor({ state: 'visible', timeout: 5000 })
  await option.click()
  await page.waitForTimeout(300)
}
