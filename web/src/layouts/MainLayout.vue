<template>
  <n-layout has-sider style="height: 100vh">
    <!-- 侧边栏 -->
    <n-layout-sider
      bordered
      :width="220"
      :native-scrollbar="false"
      :collapsed="collapsed"
      show-trigger
      @collapse="collapsed = true"
      @expand="collapsed = false"
    >
      <div class="logo">
        <n-icon size="28" color="#2080f0"><HardwareChip /></n-icon>
        <span v-if="!collapsed" class="logo-text">IPPBX 测试平台</span>
      </div>
      <n-menu
        :collapsed="collapsed"
        :collapsed-width="64"
        :collapsed-icon-size="22"
        :options="menuOptions"
        :value="activeKey"
        @update:value="handleMenuClick"
      />
    </n-layout-sider>

    <!-- 主内容区 -->
    <n-layout>
      <n-layout-header bordered style="height: 56px; padding: 0 20px; display: flex; align-items: center; justify-content: space-between;">
        <n-breadcrumb>
          <n-breadcrumb-item>
            <router-link to="/">首页</router-link>
          </n-breadcrumb-item>
          <n-breadcrumb-item v-if="currentRoute.meta?.title">
            {{ currentRoute.meta.title }}
          </n-breadcrumb-item>
        </n-breadcrumb>
        <n-space align="center">
          <n-badge :value="3" :max="99">
            <n-button quaternary circle>
              <template #icon><n-icon><Notifications /></n-icon></template>
            </n-button>
          </n-badge>
          <n-dropdown :options="userOptions" @select="handleUserSelect">
            <n-avatar round size="small" style="cursor: pointer">A</n-avatar>
          </n-dropdown>
        </n-space>
      </n-layout-header>
      <n-layout-content content-style="padding: 20px;" :native-scrollbar="false">
        <router-view />
      </n-layout-content>
    </n-layout>
  </n-layout>
</template>

<script setup lang="ts">
import { ref, computed, h } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import {
  NLayout, NLayoutSider, NLayoutHeader, NLayoutContent,
  NMenu, NBreadcrumb, NBreadcrumbItem, NButton, NIcon,
  NSpace, NBadge, NAvatar, NDropdown
} from 'naive-ui'
import type { MenuOption, DropdownOption } from 'naive-ui'
import {
  StatsChart, DocumentText, PlayCircle, BarChart,
  HardwareChip, Pulse, Settings, Notifications, LogOutOutline,
  FileTrayFull, Layers, Toggle, GridOutline, CheckmarkDoneOutline
} from '@vicons/ionicons5'
import { authApi } from '@/api/auth'
import { clearToken } from '@/utils/auth'

const router = useRouter()
const currentRoute = useRoute()
const collapsed = ref(false)

const activeKey = computed(() => currentRoute.name as string)

const renderIcon = (icon: any) => () => h(NIcon, null, { default: () => h(icon) })

const menuOptions: MenuOption[] = [
  { label: '仪表盘', key: 'dashboard', icon: renderIcon(StatsChart) },
  { label: '用例管理', key: 'cases', icon: renderIcon(DocumentText) },
  { label: '用例工作台', key: 'workbench', icon: renderIcon(CheckmarkDoneOutline) },
  { label: '场景矩阵', key: 'scenario-matrix', icon: renderIcon(GridOutline) },
  { label: '测试方案', key: 'plans', icon: renderIcon(FileTrayFull) },
  { label: '执行监控', key: 'execution', icon: renderIcon(PlayCircle) },
  { label: '报告中心', key: 'reports', icon: renderIcon(BarChart) },
  { label: '设备管理', key: 'devices', icon: renderIcon(HardwareChip) },
  { label: '信令监控', key: 'signaling', icon: renderIcon(Pulse) },
  { label: '系统日志', key: 'logs', icon: renderIcon(DocumentText) },
  { label: 'PBX 设备日志', key: 'pbx-logs', icon: renderIcon(Layers) },
  { label: 'PBX 日志开关', key: 'pbx-log-switch', icon: renderIcon(Toggle) },
  { label: '系统设置', key: 'settings', icon: renderIcon(Settings) },
]

const handleMenuClick = (key: string) => {
  router.push({ name: key })
}

const userOptions: DropdownOption[] = [
  { label: '退出登录', key: 'logout', icon: renderIcon(LogOutOutline) },
]

const handleUserSelect = (key: string) => {
  if (key === 'logout') {
    handleLogout()
  }
}

const handleLogout = async () => {
  try {
    await authApi.logout()
  } catch {
    // 后端未提供登出接口时忽略，仍需清理本地登录态
  }
  clearToken()
  await router.replace({ name: 'login' })
}
</script>

<style scoped>
.logo {
  height: 56px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  border-bottom: 1px solid #efeff5;
}
.logo-text {
  font-size: 16px;
  font-weight: 600;
  color: #333;
}
</style>
