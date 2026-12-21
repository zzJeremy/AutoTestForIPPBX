import { test, expect } from '@playwright/test'

/**
 * flow-v1 编辑器：列表行间插入点 + 调色板搜索 + 两步点击插入。
 * 只做本地编辑与撤销，不保存，避免改动真实用例。
 */
test('flow editor: slot insert + palette search', async ({ page, request }) => {
  const token = process.env.IPPBX_E2E_TOKEN?.trim()
  expect(token, 'IPPBX_E2E_TOKEN is required').toBeTruthy()
  const listResp = await request.get('/api/case/list?page=1&page_size=100', {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(listResp.ok()).toBeTruthy()
  const body = await listResp.json()
  const items: Array<Record<string, unknown>> = body.data?.items ?? []
  const flowCases = items.filter((item) => item.steps_format === 'flow-v1')
  const target = flowCases.find((item) => item.status !== '已激活') ?? flowCases[0]
  expect(target, '需要至少一条 flow-v1 用例').toBeTruthy()

  await page.goto(`/cases/${target.id}/flow`)
  await expect(page.locator('.case-title')).toHaveText('流程图编辑')
  await expect(page.locator('.flow-node').first()).toBeVisible()

  await page.locator('.n-tabs-tab').filter({ hasText: '列表' }).click()
  const rows = page.locator('.flow-row')
  await expect(rows.first()).toBeVisible()
  const before = await rows.count()

  const slots = page.locator('.flow-insert-slot')
  await expect(slots).toHaveCount(before + 1)

  // 点行间插入点激活 → 点调色板动作插入到该位置
  const insertIndex = Math.min(1, before)
  await slots.nth(insertIndex).locator('button').click()
  await expect(slots.nth(insertIndex).locator('button')).toContainText('已选插入点')

  await page.getByPlaceholder('搜索动作/节点').fill('注册')
  const registerItem = page.locator('.palette-item').filter({ hasText: /^注册$/ })
  await expect(registerItem).toBeVisible()
  await registerItem.click()

  await expect(rows).toHaveCount(before + 1)
  await expect(rows.nth(insertIndex)).toContainText('注册')
  await page.screenshot({ path: '/tmp/opencode/flow-slot-insertion-click.png', fullPage: true })

  // 撤销插入
  await page.getByRole('button', { name: '撤销' }).click()
  await expect(rows).toHaveCount(before)

  // 拖放插入：调色板动作 → 行间插入点
  await page.getByPlaceholder('搜索动作/节点').fill('等待')
  const waitItem = page.locator('.palette-item').filter({ hasText: /^等待$/ })
  await expect(waitItem).toBeVisible()
  await waitItem.dragTo(slots.nth(insertIndex))
  await expect(rows).toHaveCount(before + 1)
  await expect(rows.nth(insertIndex)).toContainText('等待')
  await page.screenshot({ path: '/tmp/opencode/flow-slot-insertion-drag.png', fullPage: true })

  await page.getByRole('button', { name: '撤销' }).click()
  await expect(rows).toHaveCount(before)

  // 搜索无匹配
  await page.getByPlaceholder('搜索动作/节点').fill('zzz-no-such-action')
  await expect(page.getByText('没有匹配的动作')).toBeVisible()

  await page.screenshot({ path: '/tmp/opencode/flow-slot-insertion.png', fullPage: true })
})
