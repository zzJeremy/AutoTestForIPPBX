import { test, expect } from '@playwright/test'

test.describe('信令监控页面', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/signaling')
    await page.waitForLoadState('networkidle')
  })

  test('页面加载正常且不展示伪造信令', async ({ page }) => {
    await expect(page.getByText('信令监控').nth(2)).toBeVisible()
    await expect(page.getByText('暂无 SIP 信令数据')).toBeVisible()
    await expect(page.getByText('暂无 SS7 信令数据')).toBeVisible()
    await expect(page.getByText('INVITE')).toHaveCount(0)
  })

  test('PCAP 下载入口使用明确文件名输入', async ({ page }) => {
    const filenameInput = page.getByPlaceholder('signaling_trace.pcap')
    await expect(filenameInput).toHaveValue('signaling_trace.pcap')
    await expect(page.getByRole('button', { name: '下载 PCAP' })).toBeVisible()
    await expect(page.getByRole('button', { name: '下载 PCAP' })).toBeEnabled()
    await expect(page.getByRole('button', { name: '导出 PCAP' })).toHaveCount(0)
  })

  test('拒绝空 PCAP 文件名', async ({ page }) => {
    await page.getByPlaceholder('signaling_trace.pcap').fill('')
    await page.getByRole('button', { name: '下载 PCAP' }).click()
    await expect(page.getByText(/请输入有效的 PCAP 文件名/)).toBeVisible()
  })

  test('拒绝包含路径分隔符的 PCAP 文件名', async ({ page }) => {
    await page.getByPlaceholder('signaling_trace.pcap').fill('../capture.pcap')
    await page.getByRole('button', { name: '下载 PCAP' }).click()
    await expect(page.getByText(/请输入有效的 PCAP 文件名/)).toBeVisible()
  })

  test('拒绝非 PCAP 扩展名', async ({ page }) => {
    await page.getByPlaceholder('signaling_trace.pcap').fill('capture.json')
    await page.getByRole('button', { name: '下载 PCAP' }).click()
    await expect(page.getByText(/请输入有效的 PCAP 文件名/)).toBeVisible()
  })
})
