import { test, expect } from '@playwright/test'

test.describe('系统设置页面', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/settings')
    await page.waitForLoadState('networkidle')
  })

  test('页面加载正常', async ({ page }) => {
    await expect(page.getByText('系统设置').nth(2)).toBeVisible()
    await expect(page.getByText('基本设置')).toBeVisible()
    await expect(page.getByText('数据库设置')).toBeVisible()
    await expect(page.getByText('SIP 配置')).toBeVisible()
    await expect(page.getByText('IPPBX 设备')).toBeVisible()
    await expect(page.getByText('用户管理')).toBeVisible()
  })

  test('基本设置保存按钮', async ({ page }) => {
    // 找到基本设置区域的保存按钮
    const basicSaveButton = page.locator('.n-card').filter({ hasText: '基本设置' }).locator('button:has-text("保存")')
    await basicSaveButton.click()

    // 验证成功消息
    await expect(page.getByText('基本设置已保存')).toBeVisible()
  })

  test('数据库设置保存按钮', async ({ page }) => {
    // 找到数据库设置区域的保存按钮
    const dbSaveButton = page.locator('.n-card').filter({ hasText: '数据库设置' }).locator('button:has-text("保存")')
    await dbSaveButton.click()

    // 验证成功消息
    await expect(page.getByText('数据库设置已保存')).toBeVisible()
  })

  test('SIP 配置保存按钮', async ({ page }) => {
    // 找到 SIP 配置区域的保存按钮
    const sipSaveButton = page.locator('.n-card').filter({ hasText: 'SIP 配置' }).locator('button:has-text("保存")')
    await sipSaveButton.click()

    // 验证成功消息
    await expect(page.getByText('SIP 配置已保存')).toBeVisible()
  })

  test('设备设置保存按钮', async ({ page }) => {
    // 找到设备设置区域的保存按钮
    const deviceSaveButton = page.locator('.n-card').filter({ hasText: 'IPPBX 设备' }).locator('button:has-text("保存")')
    await deviceSaveButton.click()

    // 验证成功消息
    await expect(page.getByText('设备设置已保存')).toBeVisible()
  })

  test('用户管理不再展示硬编码示例数据', async ({ page }) => {
    await expect(page.getByText('用户管理（示例数据，暂未接入后端）')).toHaveCount(0)
    await expect(page.getByRole('cell', { name: 'tester' })).toHaveCount(0)
  })

  test('表单输入正常工作', async ({ page }) => {
    // 测试应用名称输入
    const appNameInput = page.getByPlaceholder('IPPBX 自动化测试平台')
    await appNameInput.fill('测试应用名称')
    await expect(appNameInput).toHaveValue('测试应用名称')
  })

  test('开关控件正常工作', async ({ page }) => {
    // 验证开关控件存在
    const debugSwitch = page.getByText('调试模式')
    await expect(debugSwitch).toBeVisible()
  })
})