/**
 * Vitest 配置（前端单元测试，M14 引入）
 *
 * - 只收集 unit/ 下的 *.spec.ts，与 Playwright 的 tests/ 目录分开
 * - unit/ 不在 tsconfig.json 的 include 中，不参与 vue-tsc / 生产构建
 * - 首次使用需安装：npm i -D vitest@^2.1.9（会同时更新 package-lock.json）
 */
import { defineConfig } from 'vitest/config'
import { resolve } from 'path'

export default defineConfig({
  resolve: {
    alias: {
      '@': resolve(__dirname, 'src'),
    },
  },
  test: {
    include: ['unit/**/*.spec.ts'],
    environment: 'node',
  },
})
