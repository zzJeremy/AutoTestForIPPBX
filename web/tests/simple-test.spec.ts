import { test, expect } from '@playwright/test'

test.describe('前端功能简单测试', () => {
  test('首页加载正常', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')
    
    // 验证页面标题
    await expect(page).toHaveTitle(/IPPBX/)
  })

  test('导航菜单显示正常', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')
    
    // 验证导航菜单项
    await expect(page.locator('text=用例管理')).toBeVisible()
    await expect(page.locator('text=设备管理')).toBeVisible()
    await expect(page.locator('text=系统设置')).toBeVisible()
    await expect(page.locator('text=信令监控')).toBeVisible()
  })

  test('点击用例管理导航', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')
    
    // 点击用例管理菜单项
    await page.getByRole('menu').getByText('用例管理').click()
    
    // 验证页面跳转
    await expect(page).toHaveURL(/.*cases/)
    await expect(page.getByText('用例管理').nth(2)).toBeVisible()
  })

  test('点击设备管理导航', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')
    
    // 点击设备管理菜单项
    await page.getByRole('menu').getByText('设备管理').click()
    
    // 验证页面跳转
    await expect(page).toHaveURL(/.*devices/)
    await expect(page.getByText('设备管理').nth(2)).toBeVisible()
  })

  test('点击系统设置导航', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')
    
    // 点击系统设置菜单项
    await page.getByRole('menu').getByText('系统设置').click()
    
    // 验证页面跳转
    await expect(page).toHaveURL(/.*settings/)
    await expect(page.getByText('系统设置').nth(2)).toBeVisible()
  })

  test('点击信令监控导航', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')
    
    // 点击信令监控菜单项
    await page.getByRole('menu').getByText('信令监控').click()
    
    // 验证页面跳转
    await expect(page).toHaveURL(/.*signaling/)
    await expect(page.getByText('信令监控').nth(2)).toBeVisible()
  })

  test('页面响应时间正常', async ({ page }) => {
    const startTime = Date.now()
    
    await page.goto('/')
    await page.waitForLoadState('networkidle')
    
    const endTime = Date.now()
    const loadTime = endTime - startTime
    
    // 验证页面加载时间在 5 秒内
    expect(loadTime).toBeLessThan(5000)
  })

  test('无 JavaScript 错误', async ({ page }) => {
    const errors: string[] = []
    
    page.on('pageerror', (error) => {
      errors.push(error.message)
    })
    
    await page.goto('/')
    await page.waitForLoadState('networkidle')
    
    // 过滤掉 ECharts 相关的错误
    const filteredErrors = errors.filter(error => 
      !error.includes('Renderer') && 
      !error.includes('echarts')
    )
    
    // 验证没有 JavaScript 错误
    expect(filteredErrors).toHaveLength(0)
  })

  test('API 请求正常', async ({ page }) => {
    const apiRequests: string[] = []
    
    page.on('request', (request) => {
      if (request.url().includes('/api/')) {
        apiRequests.push(request.url())
      }
    })
    
    await page.goto('/cases')
    await page.waitForLoadState('networkidle')
    
    // 验证有 API 请求
    expect(apiRequests.length).toBeGreaterThan(0)
    
    // 验证 API 请求 URL 格式正确
    apiRequests.forEach(url => {
      expect(url).toMatch(/\/api\//)
    })
  })

  test('页面元素可交互', async ({ page }) => {
    await page.goto('/cases')
    await page.waitForLoadState('networkidle')
    
    // 等待页面加载完成
    await page.waitForSelector('text=用例管理')
    
    // 验证按钮可点击
    const newCaseButton = page.locator('button:has-text("新建用例")')
    await expect(newCaseButton).toBeVisible()
    await expect(newCaseButton).toBeEnabled()
    
    // 验证输入框可编辑
    const searchInput = page.locator('input[placeholder="搜索用例..."]')
    await expect(searchInput).toBeVisible()
    await expect(searchInput).toBeEditable()
    
    // 验证下拉框可选择
    const domainSelect = page.locator('.n-select').first()
    await expect(domainSelect).toBeVisible()
  })
})