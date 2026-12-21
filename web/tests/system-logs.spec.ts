import { test, expect } from '@playwright/test'

test.describe('系统日志页面', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/logs')
    await page.waitForLoadState('networkidle')
  })

  test('展示只读日志筛选与固定条数', async ({ page }) => {
    await expect(page.getByText('系统日志').nth(2)).toBeVisible()
    await expect(page.getByText(/最新 200 条/)).toBeVisible()
    await expect(page.locator('.n-select').first()).toContainText('全部级别')
    await expect(page.getByPlaceholder('搜索日志关键词...')).toBeVisible()
    await expect(page.getByRole('button', { name: '刷新' })).toBeVisible()
    await expect(page.getByRole('button', { name: '查询' })).toBeVisible()
    await expect(page.getByPlaceholder(/路径|文件/)).toHaveCount(0)
  })

  test('级别过滤使用后端枚举', async ({ page }) => {
    await page.locator('.n-select').first().click()
    for (const level of ['DEBUG', 'INFO', 'WARN', 'ERROR']) {
      await expect(page.locator('.n-base-select-option__content').filter({ hasText: level })).toBeVisible()
    }
    await page.locator('.n-base-select-option__content').filter({ hasText: 'ERROR' }).click()
    await page.getByRole('button', { name: '查询' }).click()
    await expect(page.locator('.n-select').first()).toContainText('ERROR')
  })

  test('无匹配日志时展示明确空态', async ({ page }) => {
    await page.getByPlaceholder('搜索日志关键词...').fill(`__frontend_qa_no_match_${Date.now()}`)
    await page.getByRole('button', { name: '查询' }).click()
    await expect(page.getByText('暂无匹配日志')).toBeVisible()
  })
})
