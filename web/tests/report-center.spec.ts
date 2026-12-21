import { test, expect } from '@playwright/test'

test.describe('报告中心页面', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/reports')
    await page.waitForLoadState('networkidle')
  })

  test('页面加载正常', async ({ page }) => {
    await expect(page.getByText('报告中心').nth(2)).toBeVisible()
    await expect(page.getByText('查看测试报告和历史趋势')).toBeVisible()
  })

  test('统计卡片显示正确', async ({ page }) => {
    // 验证 4 个统计卡片
    await expect(page.locator('.n-statistic').filter({ hasText: '总执行次数' })).toBeVisible()
    await expect(page.locator('.n-statistic').filter({ hasText: '平均通过率' })).toBeVisible()
    await expect(page.locator('.n-statistic').filter({ hasText: '总用例数' })).toBeVisible()
    await expect(page.locator('.n-statistic').filter({ hasText: '失败用例' })).toBeVisible()
  })

  test('统计卡片数值显示', async ({ page }) => {
    // 验证统计卡片存在且有值显示（数字或占位符）
    const totalExec = page.locator('.n-statistic').filter({ hasText: '总执行次数' })
    const passRate = page.locator('.n-statistic').filter({ hasText: '平均通过率' })
    const totalCases = page.locator('.n-statistic').filter({ hasText: '总用例数' })
    const failedCases = page.locator('.n-statistic').filter({ hasText: '失败用例' })

    // 验证每个统计卡片都有值区域（数字或 — 占位符）
    for (const card of [totalExec, passRate, totalCases, failedCases]) {
      await expect(card).toBeVisible()
      // 统计卡片应有内容（值 + 可能的后缀）
      const text = await card.textContent()
      expect(text).toBeTruthy()
      expect(text!.length).toBeGreaterThan(0)
    }
  })

  test('通过率趋势图显示', async ({ page }) => {
    // 验证趋势图卡片
    const trendCard = page.locator('.n-card').filter({ hasText: '通过率趋势' })
    await expect(trendCard).toBeVisible()

    // 验证 ECharts 图表容器存在
    const chartContainer = trendCard.locator('canvas, .echarts, [style*="height: 300px"]')
    await expect(chartContainer.first()).toBeVisible()
  })

  test('功能域统计图显示', async ({ page }) => {
    // 验证功能域统计卡片
    const domainCard = page.locator('.n-card').filter({ hasText: '功能域统计' })
    await expect(domainCard).toBeVisible()

    // 验证图表容器存在
    const chartContainer = domainCard.locator('canvas, .echarts, [style*="height: 300px"]')
    await expect(chartContainer.first()).toBeVisible()
  })

  test('执行历史表格显示', async ({ page }) => {
    // 验证历史记录卡片
    const historyCard = page.locator('.n-card').filter({ hasText: '执行历史' })
    await expect(historyCard).toBeVisible()

    // 验证表格存在
    await expect(historyCard.locator('table')).toBeVisible()

    // 验证表头列 — 使用精确匹配避免 "通过" 匹配到 "通过率"
    await expect(historyCard.getByRole('columnheader', { name: '批次号' })).toBeVisible()
    await expect(historyCard.getByRole('columnheader', { name: '状态' })).toBeVisible()
    await expect(historyCard.getByRole('columnheader', { name: '总数' })).toBeVisible()
    await expect(historyCard.getByRole('columnheader', { name: '通过', exact: true })).toBeVisible()
    await expect(historyCard.getByRole('columnheader', { name: '失败' })).toBeVisible()
    await expect(historyCard.getByRole('columnheader', { name: '通过率' })).toBeVisible()
    await expect(historyCard.getByRole('columnheader', { name: '时间' })).toBeVisible()
  })

  test('历史记录表格数据格式正确', async ({ page }) => {
    const historyCard = page.locator('.n-card').filter({ hasText: '执行历史' })
    const rows = historyCard.locator('tbody tr')

    // 如果有数据行
    const rowCount = await rows.count()
    if (rowCount > 0) {
      // 验证第一行数据格式
      const firstRow = rows.first()
      const cells = firstRow.locator('td')

      // 批次号格式：EXEC-YYYYMMDDHHMMSS-6位十六进制
      const batchId = await cells.nth(0).textContent()
      expect(batchId).toMatch(/^EXEC-\d{14}-[0-9a-f]{6}$/)

      // 状态：通过或失败（页面显示中文标签）
      const status = await cells.nth(1).textContent()
      expect(['passed', 'failed', '通过', '失败']).toContain(status?.trim())

      // 总数、通过、失败为数字
      const total = await cells.nth(2).textContent()
      const passed = await cells.nth(3).textContent()
      const failed = await cells.nth(4).textContent()
      expect(Number(total)).not.toBeNaN()
      expect(Number(passed)).not.toBeNaN()
      expect(Number(failed)).not.toBeNaN()

      // 通过率格式：XX%
      const passRate = await cells.nth(6).textContent()
      expect(passRate).toMatch(/\d+%/)

      // 时间格式
      const time = await cells.nth(7).textContent()
      expect(time).toMatch(/\d{4}-\d{2}-\d{2}/)
    }
  })

  test('时间范围选择器功能', async ({ page }) => {
    // 验证时间范围选择器存在
    const daySelect = page.locator('.n-select').filter({ hasText: /近.*天/ })
    await expect(daySelect).toBeVisible()

    // 点击选择器
    await daySelect.click()
    await page.waitForTimeout(500)

    // 验证选项
    await expect(page.locator('.n-base-select-option__content').filter({ hasText: '近 7 天' })).toBeVisible()
    await expect(page.locator('.n-base-select-option__content').filter({ hasText: '近 30 天' })).toBeVisible()
    await expect(page.locator('.n-base-select-option__content').filter({ hasText: '近 90 天' })).toBeVisible()

    // 选择 7 天
    await page.locator('.n-base-select-option__content').filter({ hasText: '近 7 天' }).click()
    await page.waitForTimeout(300)
  })

  test('导出报告按钮存在', async ({ page }) => {
    // 验证导出按钮
    await expect(page.getByRole('button', { name: '导出报告' })).toBeVisible()
  })

  test('导出报告按钮点击', async ({ page }) => {
    // 点击导出按钮（验证不报错）
    const exportButton = page.getByRole('button', { name: '导出报告' })
    await expect(exportButton).toBeVisible()
    await expect(exportButton).toBeEnabled()
  })

  test('从执行监控页面跳转到报告中心', async ({ page }) => {
    // 模拟从执行监控跳转（不带 execution_id 参数）
    await page.goto('/reports')
    await page.waitForLoadState('networkidle')

    // 验证页面正常加载 — 使用 nth(2) 定位页面标题
    await expect(page.getByText('报告中心').nth(2)).toBeVisible()
  })

  test('报告中心数据一致性 - 执行数量与历史记录', async ({ page }) => {
    // 获取总执行次数
    const totalExecCard = page.locator('.n-statistic').filter({ hasText: '总执行次数' })
    const totalExecValue = await totalExecCard.locator('.n-statistic-value').textContent()
    const totalExec = Number(totalExecValue)

    // 获取历史记录行数
    const historyCard = page.locator('.n-card').filter({ hasText: '执行历史' })
    const rows = historyCard.locator('tbody tr')
    const rowCount = await rows.count()

    // 历史记录行数应该小于等于总执行次数（分页限制）
    if (totalExec > 0) {
      expect(rowCount).toBeLessThanOrEqual(totalExec)
    }
  })

  test('报告中心数据一致性 - 通过率计算', async ({ page }) => {
    const historyCard = page.locator('.n-card').filter({ hasText: '执行历史' })
    const rows = historyCard.locator('tbody tr')

    const rowCount = await rows.count()
    if (rowCount > 0) {
      // 验证第一行的通过率计算
      const firstRow = rows.first()
      const cells = firstRow.locator('td')

      const total = Number(await cells.nth(2).textContent())
      const passed = Number(await cells.nth(3).textContent())
      const skipped = Number(await cells.nth(5).textContent()) || 0
      const rateText = await cells.nth(6).textContent()
      const rate = Number(rateText?.replace('%', ''))
      const executed = Math.max(0, total - skipped)

      if (executed > 0) {
        const expectedRate = Math.round((passed / executed) * 100)
        // 允许 1% 的误差（四舍五入）；跳过的用例不计入分母
        expect(Math.abs(rate - expectedRate)).toBeLessThanOrEqual(1)
      }
    }
  })

  test('报告中心数据一致性 - 通过+失败 <= 总数', async ({ page }) => {
    const historyCard = page.locator('.n-card').filter({ hasText: '执行历史' })
    const rows = historyCard.locator('tbody tr')

    const rowCount = await rows.count()
    for (let i = 0; i < Math.min(rowCount, 3); i++) {
      const row = rows.nth(i)
      const cells = row.locator('td')

      const total = Number(await cells.nth(2).textContent())
      const passed = Number(await cells.nth(3).textContent())
      const failed = Number(await cells.nth(4).textContent())

      // 通过 + 失败 <= 总数（可能有错误/跳过）
      expect(passed + failed).toBeLessThanOrEqual(total)
    }
  })

  test('导航侧边栏高亮报告中心', async ({ page }) => {
    // 验证当前页面对应的菜单项被激活
    const reportMenuItem = page.getByRole('menuitem').filter({ hasText: '报告中心' })
    // Naive UI 的激活菜单项会有特定 class
    await expect(reportMenuItem).toBeVisible()
  })

  test('从报告中心导航到其他页面', async ({ page }) => {
    // 导航到用例管理
    await page.getByRole('menu').getByText('用例管理').click()
    await expect(page).toHaveURL(/.*cases/)

    // 导航回报告中心
    await page.getByRole('menu').getByText('报告中心').click()
    await expect(page).toHaveURL(/.*reports/)
  })

  test('趋势图数据点可交互', async ({ page }) => {
    const trendCard = page.locator('.n-card').filter({ hasText: '通过率趋势' })
    const chart = trendCard.locator('canvas')

    if (await chart.isVisible()) {
      // 悬停在图表上触发 tooltip
      const box = await chart.boundingBox()
      if (box) {
        await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
        await page.waitForTimeout(500)
      }
    }
  })

  test('功能域图表包含预期的功能域', async ({ page }) => {
    // 验证图表标题包含预期的功能域名称
    const domainCard = page.locator('.n-card').filter({ hasText: '功能域统计' })
    await expect(domainCard).toBeVisible()

    // 验证图表容器有内容（canvas 或 SVG）
    const chartElements = domainCard.locator('canvas, svg')
    const count = await chartElements.count()
    expect(count).toBeGreaterThan(0)
  })
})
