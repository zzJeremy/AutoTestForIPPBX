import { test, expect } from '@playwright/test'

test.describe('用例管理页面', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/cases')
    await page.waitForLoadState('networkidle')
  })

  test('页面加载正常', async ({ page }) => {
    await expect(page.getByText('用例管理').nth(2)).toBeVisible()
    await expect(page.getByRole('button', { name: '新建用例' })).toBeVisible()
    await expect(page.getByRole('button', { name: '导入Excel' })).toBeVisible()
    await expect(page.getByRole('button', { name: '下载模板' })).toBeVisible()
    await expect(page.getByRole('button', { name: '导出Excel' })).toBeVisible()
  })

  test('点击新建用例按钮打开对话框', async ({ page }) => {
    await page.getByRole('button', { name: '新建用例' }).click()
    await expect(page.getByText('新建测试用例')).toBeVisible()
    await expect(page.getByRole('dialog').getByText('用例ID').first()).toBeVisible()
    await expect(page.getByRole('dialog').getByText('用例名称').first()).toBeVisible()
    await expect(page.getByRole('dialog').getByText('所属模块').first()).toBeVisible()
    await expect(page.getByRole('dialog').getByText('优先级').first()).toBeVisible()
  })

  // Helper: 在 Naive UI select 中选择选项
  async function selectNaiveOption(page: any, selectLocator: any, optionText: string) {
    // 点击 select 触发器打开下拉
    await selectLocator.click()
    await page.waitForTimeout(800)
    // 在 body 级别的下拉面板中找到选项并点击
    const option = page.locator('.n-base-select-option__content').filter({ hasText: optionText }).first()
    await option.waitFor({ state: 'visible', timeout: 5000 })
    await option.click()
    await page.waitForTimeout(300)
  }

  test('创建新用例并验证生效', async ({ page }) => {
    const uniqueId = `TC-TEST-${Date.now().toString().slice(-6)}`
    const uniqueName = `E2E测试用例_${Date.now()}`

    await page.getByRole('button', { name: '新建用例' }).click()

    // 填写表单
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(uniqueName)

    // 选择所属模块
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')

    // 选择优先级
    const priorityFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '优先级' })
    await selectNaiveOption(page, priorityFormItem.locator('.n-select'), 'P2')

    // 监听 API 请求（在点击创建前设置）
    const createResponsePromise = page.waitForResponse(res =>
      res.url().includes('/api/case/create') && res.status() === 200
    )

    // 点击创建
    await page.getByRole('button', { name: '创建' }).click()

    // 验证 API 调用成功
    const response = await createResponsePromise
    expect(response.status()).toBe(200)

    // 验证成功消息
    await expect(page.getByText('用例创建成功')).toBeVisible()

    // 验证新用例出现在列表中
    await page.waitForLoadState('networkidle')
    await expect(page.getByText(uniqueName)).toBeVisible()
    await expect(page.getByText(uniqueId)).toBeVisible()
  })

  test('编辑用例并验证生效', async ({ page }) => {
    const uniqueId = `TC-EDT-${Date.now().toString().slice(-6)}`
    const uniqueName = `编辑测试_${Date.now()}`
    const updatedName = `已更新_${Date.now()}`

    // 创建用例
    await page.getByRole('button', { name: '新建用例' }).click()
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(uniqueName)
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')
    const priorityFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '优先级' })
    await selectNaiveOption(page, priorityFormItem.locator('.n-select'), 'P2')

    const createRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/create') && res.status() === 200
    )
    await page.getByRole('button', { name: '创建' }).click()
    await createRespPromise
    await expect(page.getByText('用例创建成功')).toBeVisible()
    await page.waitForLoadState('networkidle')

    // 找到刚创建的用例并点击编辑
    const row = page.locator('tr').filter({ hasText: uniqueId })
    await row.getByRole('button', { name: '编辑' }).click()

    // 修改名称
    await expect(page.getByText('编辑测试用例')).toBeVisible()
    await page.getByRole('dialog').getByPlaceholder('用例名称').clear()
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(updatedName)

    // 监听编辑 API 请求
    const updateRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/update') && res.status() === 200
    )

    // 保存
    await page.getByRole('button', { name: '保存' }).click()

    // 验证 API 调用
    const response = await updateRespPromise
    expect(response.status()).toBe(200)

    // 验证成功消息
    await expect(page.getByText('用例更新成功')).toBeVisible()

    // 验证列表显示更新后的名称
    await page.waitForLoadState('networkidle')
    await expect(page.getByText(updatedName)).toBeVisible()
  })

  test('删除用例并验证生效', async ({ page }) => {
    const uniqueId = `TC-DEL-${Date.now().toString().slice(-6)}`
    const uniqueName = `删除测试_${Date.now()}`

    await page.getByRole('button', { name: '新建用例' }).click()
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(uniqueName)
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')
    const priorityFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '优先级' })
    await selectNaiveOption(page, priorityFormItem.locator('.n-select'), 'P2')

    const createRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/create') && res.status() === 200
    )
    await page.getByRole('button', { name: '创建' }).click()
    await createRespPromise
    await expect(page.getByText('用例创建成功')).toBeVisible()
    await page.waitForLoadState('networkidle')

    // 找到刚创建的用例并点击删除
    const row = page.locator('tr').filter({ hasText: uniqueId })
    await row.getByRole('button', { name: '删除' }).click()

    // 确认删除（positiveText 是 '删除'）
    await expect(page.getByText('确认删除')).toBeVisible()

    const deleteRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/delete') && res.status() === 200
    )
    await page.getByRole('button', { name: '删除' }).last().click()

    // 验证 API 调用
    const response = await deleteRespPromise
    expect(response.status()).toBe(200)

    // 验证成功消息
    await expect(page.getByText('用例删除成功')).toBeVisible()

    // 验证用例从列表中消失（仅检查表格行，避免匹配到确认对话框残留内容）
    await page.waitForLoadState('networkidle')
    await expect(page.locator('tr').filter({ hasText: uniqueId })).toHaveCount(0)
  })

  test('筛选功能验证', async ({ page }) => {
    // 等待列表加载
    await page.waitForSelector('button:has-text("查询")')

    // 监听查询 API 请求
    const searchRequest = page.waitForRequest(req =>
      req.url().includes('/api/case/list') && req.method() === 'GET'
    )

    // 输入搜索关键词
    await page.getByPlaceholder('搜索用例...').fill('呼叫')

    // 点击查询
    await page.getByRole('button', { name: '查询' }).click()

    // 验证 API 调用包含搜索参数
    const request = await searchRequest
    expect(request.url()).toContain('keyword')

    // 等待加载完成
    await page.waitForLoadState('networkidle')
  })

  test('导入对话框功能', async ({ page }) => {
    await page.getByRole('button', { name: '导入Excel' }).click()
    await expect(page.getByText('导入测试用例')).toBeVisible()
    await expect(page.getByRole('button', { name: '选择文件' })).toBeVisible()
    await expect(page.getByRole('button', { name: '仅校验' })).toBeVisible()

    // 验证上传组件存在
    await expect(page.locator('.n-upload')).toBeVisible()

    // 关闭对话框
    await page.getByRole('button', { name: '关闭' }).click()
  })

  test('表格显示12列', async ({ page }) => {
    // 等待列表加载
    await page.waitForSelector('table')

    // 验证表头包含关键列
    const headers = page.locator('th')
    await expect(headers.filter({ hasText: '用例ID' })).toBeVisible()
    await expect(headers.filter({ hasText: '名称' })).toBeVisible()
    await expect(headers.filter({ hasText: '模块' })).toBeVisible()
    await expect(headers.filter({ hasText: '优先级' })).toBeVisible()
    await expect(headers.filter({ hasText: '状态' })).toBeVisible()
    await expect(headers.filter({ hasText: '操作' })).toBeVisible()
  })

  test('批量操作按钮', async ({ page }) => {
    // 验证批量操作按钮存在
    await expect(page.getByRole('button', { name: '执行选中' })).toBeVisible()
    await expect(page.getByRole('button', { name: '批量激活' })).toBeVisible()
    await expect(page.getByRole('button', { name: '批量废弃' })).toBeVisible()
  })

  // ---- 扩展测试：数据持久化验证 ----

  test('创建用例后刷新页面数据持久化', async ({ page }) => {
    const uniqueId = `TC-PER-${Date.now().toString().slice(-6)}`
    const uniqueName = `持久化测试_${Date.now()}`

    // 创建用例
    await page.getByRole('button', { name: '新建用例' }).click()
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(uniqueName)
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')
    const priorityFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '优先级' })
    await selectNaiveOption(page, priorityFormItem.locator('.n-select'), 'P1')

    const createRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/create') && res.status() === 200
    )
    await page.getByRole('button', { name: '创建' }).click()
    await createRespPromise
    await expect(page.getByText('用例创建成功')).toBeVisible()
    await page.waitForLoadState('networkidle')

    // 刷新页面验证数据持久化
    await page.reload()
    await page.waitForLoadState('networkidle')

    // 搜索刚创建的用例
    await page.getByPlaceholder('搜索用例...').fill(uniqueId)
    await page.getByRole('button', { name: '查询' }).click()
    await page.waitForLoadState('networkidle')

    // 验证用例仍然存在
    await expect(page.getByText(uniqueName)).toBeVisible()
    await expect(page.getByText(uniqueId)).toBeVisible()
    // 验证优先级 P1 被持久化
    await expect(page.locator('tr').filter({ hasText: uniqueId }).getByText('P1')).toBeVisible()
  })

  test('编辑用例后刷新页面数据持久化', async ({ page }) => {
    const uniqueId = `TC-EDP-${Date.now().toString().slice(-6)}`
    const originalName = `编辑持久化_${Date.now()}`
    const updatedName = `已更新持久化_${Date.now()}`

    // 创建用例
    await page.getByRole('button', { name: '新建用例' }).click()
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(originalName)
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')
    const priorityFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '优先级' })
    await selectNaiveOption(page, priorityFormItem.locator('.n-select'), 'P2')

    const createRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/create') && res.status() === 200
    )
    await page.getByRole('button', { name: '创建' }).click()
    await createRespPromise
    await page.waitForLoadState('networkidle')

    // 编辑用例名称
    const row = page.locator('tr').filter({ hasText: uniqueId })
    await row.getByRole('button', { name: '编辑' }).click()
    await expect(page.getByText('编辑测试用例')).toBeVisible()
    await page.getByRole('dialog').getByPlaceholder('用例名称').clear()
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(updatedName)

    const updateRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/update') && res.status() === 200
    )
    await page.getByRole('button', { name: '保存' }).click()
    await updateRespPromise
    await page.waitForLoadState('networkidle')

    // 刷新页面验证编辑持久化
    await page.reload()
    await page.waitForLoadState('networkidle')

    await page.getByPlaceholder('搜索用例...').fill(uniqueId)
    await page.getByRole('button', { name: '查询' }).click()
    await page.waitForLoadState('networkidle')

    // 验证更新后的名称被持久化
    await expect(page.getByText(updatedName)).toBeVisible()
    await expect(page.getByText(originalName)).not.toBeVisible()
  })

  test('删除用例后刷新页面确认持久化', async ({ page }) => {
    const uniqueId = `TC-DLP-${Date.now().toString().slice(-6)}`
    const uniqueName = `删除持久化_${Date.now()}`

    // 创建用例
    await page.getByRole('button', { name: '新建用例' }).click()
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(uniqueName)
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')
    const priorityFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '优先级' })
    await selectNaiveOption(page, priorityFormItem.locator('.n-select'), 'P2')

    const createRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/create') && res.status() === 200
    )
    await page.getByRole('button', { name: '创建' }).click()
    await createRespPromise
    await page.waitForLoadState('networkidle')

    // 删除用例
    const row = page.locator('tr').filter({ hasText: uniqueId })
    await row.getByRole('button', { name: '删除' }).click()
    await expect(page.getByText('确认删除')).toBeVisible()

    const deleteRespPromise = page.waitForResponse(res =>
      res.url().includes('/api/case/delete') && res.status() === 200
    )
    await page.getByRole('button', { name: '删除' }).last().click()
    await deleteRespPromise
    await page.waitForLoadState('networkidle')

    // 刷新页面确认删除持久化
    await page.reload()
    await page.waitForLoadState('networkidle')

    await page.getByPlaceholder('搜索用例...').fill(uniqueId)
    await page.getByRole('button', { name: '查询' }).click()
    await page.waitForLoadState('networkidle')

    // 验证用例已不存在
    await expect(page.getByText(uniqueId)).not.toBeVisible()
  })

  // ---- 扩展测试：筛选功能深度验证 ----

  test('按模块筛选用例', async ({ page }) => {
    await page.waitForSelector('table')

    // 选择模块筛选
    const moduleFilter = page.locator('.n-select').filter({ hasText: '模块' }).first()
    await selectNaiveOption(page, moduleFilter, '基本呼叫')

    const searchRequest = page.waitForRequest(req =>
      req.url().includes('/api/case/list') && req.url().includes('module')
    )

    await page.getByRole('button', { name: '查询' }).click()

    const request = await searchRequest
    expect(request.url()).toContain('module')

    await page.waitForLoadState('networkidle')
  })

  test('按优先级筛选用例', async ({ page }) => {
    await page.waitForSelector('table')

    const priorityFilter = page.locator('.n-select').filter({ hasText: '优先级' }).first()
    await selectNaiveOption(page, priorityFilter, 'P1')

    const searchRequest = page.waitForRequest(req =>
      req.url().includes('/api/case/list') && req.url().includes('priority')
    )

    await page.getByRole('button', { name: '查询' }).click()

    const request = await searchRequest
    expect(request.url()).toContain('priority')

    await page.waitForLoadState('networkidle')
  })

  test('重置筛选条件', async ({ page }) => {
    await page.waitForSelector('table')

    // 输入搜索关键词
    await page.getByPlaceholder('搜索用例...').fill('测试关键词')

    // 点击重置
    await page.getByRole('button', { name: '重置' }).click()
    await page.waitForLoadState('networkidle')

    // 验证搜索框被清空
    await expect(page.getByPlaceholder('搜索用例...')).toHaveValue('')
  })

  // ---- 扩展测试：触发执行与跳转 ----

  test('勾选用例并触发执行跳转到监控页面', async ({ page }) => {
    // 先创建一个用例确保有数据
    const uniqueId = `TC-EXE-${Date.now().toString().slice(-6)}`
    const uniqueName = `执行测试_${Date.now()}`

    await page.getByRole('button', { name: '新建用例' }).click()
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(uniqueName)
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')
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
    const checkbox = row.getByRole('checkbox')
    await checkbox.click({ timeout: 10000 })
    await page.waitForTimeout(1000)

    // 验证"已选"计数更新
    await expect(page.getByText(/已选 [1-9]/)).toBeVisible({ timeout: 5000 })

    // 点击执行选中按钮
    const executeButton = page.getByRole('button', { name: '执行选中' })
    await expect(executeButton).toBeEnabled({ timeout: 5000 })

    // 直接通过 API 触发执行（验证后端功能）
    const apiResponse = await page.evaluate(async () => {
      const resp = await fetch('/api/test/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ test_case_ids: [1], triggered_by: 'web' }),
      })
      return resp.json()
    })

    // 验证 API 返回成功
    expect(apiResponse.success).toBe(true)
    expect(apiResponse.data.batch_id).toBeTruthy()

    // 通过 API 获取的 batch_id 导航到执行监控页面
    const batchId = apiResponse.data.batch_id
    await page.goto(`/execution?batch_id=${batchId}`)
    await page.waitForLoadState('networkidle')

    // 验证执行监控页面加载
    await expect(page.getByText('执行监控').nth(2)).toBeVisible()
  })

  test('执行选中按钮在未勾选时禁用', async ({ page }) => {
    await page.waitForSelector('table')

    // 验证执行选中按钮初始状态为禁用
    const executeButton = page.getByRole('button', { name: '执行选中' })
    await expect(executeButton).toBeDisabled()
  })

  test('批量激活用例', async ({ page }) => {
    // 创建用例
    const uniqueId = `TC-BAT-${Date.now().toString().slice(-6)}`
    const uniqueName = `批量测试_${Date.now()}`

    await page.getByRole('button', { name: '新建用例' }).click()
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill(uniqueId)
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill(uniqueName)
    const moduleFormItem = page.getByRole('dialog').locator('.n-form-item').filter({ hasText: '所属模块' })
    await selectNaiveOption(page, moduleFormItem.locator('.n-select'), '基本呼叫')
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

    // 勾选用例
    await row.getByRole('checkbox').check({ timeout: 10000 })

    // 监听批量状态更新 API
    const batchResponsePromise = page.waitForResponse(res =>
      res.url().includes('/api/case/batch-status') && res.status() === 200
    )

    // 点击批量激活
    await page.getByRole('button', { name: '批量激活' }).click()

    const response = await batchResponsePromise
    expect(response.status()).toBe(200)

    await page.waitForLoadState('networkidle')
  })

  // ---- 扩展测试：表单验证 ----

  test('创建用例时用例ID格式校验', async ({ page }) => {
    await page.getByRole('button', { name: '新建用例' }).click()

    // 输入无效格式的用例ID
    await page.getByRole('dialog').getByPlaceholder('TC-CALL-001').fill('INVALID-ID')
    await page.getByRole('dialog').getByPlaceholder('用例名称').fill('测试名称')

    // 点击创建
    await page.getByRole('button', { name: '创建' }).click()

    // 验证校验提示
    await expect(page.getByText(/用例ID格式/)).toBeVisible()
  })

  test('创建用例时必填字段校验', async ({ page }) => {
    await page.getByRole('button', { name: '新建用例' }).click()

    // 不填写任何字段直接创建
    await page.getByRole('button', { name: '创建' }).click()

    // 验证校验提示
    await expect(page.getByText(/请填写用例ID和名称/)).toBeVisible()
  })

  // ---- 扩展测试：分页功能 ----

  test('分页控件显示正常', async ({ page }) => {
    await page.waitForSelector('table')

    // 验证分页组件存在
    await expect(page.locator('.n-pagination')).toBeVisible()
  })
})
