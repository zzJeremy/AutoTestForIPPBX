import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': resolve(__dirname, 'src'),
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (
            id.includes('/node_modules/echarts/') ||
            id.includes('/node_modules/zrender/') ||
            id.includes('/node_modules/vue-echarts/') ||
            id.includes('/node_modules/vue-demi/')
          ) {
            return 'vendor-echarts'
          }
          if (id.includes('/node_modules/@vue-flow/')) {
            return 'vendor-vue-flow'
          }
          if (
            id.includes('/node_modules/naive-ui/') ||
            id.includes('/node_modules/css-render/') ||
            id.includes('/node_modules/@css-render/') ||
            id.includes('/node_modules/vueuc/') ||
            id.includes('/node_modules/seemly/') ||
            id.includes('/node_modules/vooks/') ||
            id.includes('/node_modules/evtd/') ||
            id.includes('/node_modules/treemate/') ||
            id.includes('/node_modules/vdirs/') ||
            id.includes('/node_modules/async-validator/') ||
            id.includes('/node_modules/date-fns/') ||
            id.includes('/node_modules/date-fns-tz/') ||
            id.includes('/node_modules/highlight.js/') ||
            id.includes('/node_modules/lodash/') ||
            id.includes('/node_modules/lodash-es/')
          ) {
            return 'vendor-naive-ui'
          }
          if (id.includes('/node_modules/@vicons/')) {
            return 'vendor-icons'
          }
          if (
            id.includes('/node_modules/vue/') ||
            id.includes('/node_modules/@vue/') ||
            id.includes('/node_modules/vue-router/')
          ) {
            return 'vendor-vue'
          }
          if (id.includes('/node_modules/axios/')) {
            return 'vendor-http'
          }
          return undefined
        },
      },
    },
  },
  server: {
    proxy: {
      '/api': 'http://localhost:8003',
      '/ws': {
        target: 'ws://localhost:8003',
        ws: true,
      },
    },
  },
})
