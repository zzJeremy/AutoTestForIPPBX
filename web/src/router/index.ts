import { createRouter, createWebHistory } from 'vue-router'
import { getToken } from '@/utils/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('../views/Login.vue'),
      meta: { title: '登录', public: true },
    },
    {
      path: '/',
      component: () => import('../layouts/MainLayout.vue'),
      children: [
        {
          path: '',
          name: 'dashboard',
          component: () => import('../views/Dashboard.vue'),
          meta: { title: '仪表盘', icon: 'stats-chart' },
        },
        {
          path: '/cases',
          name: 'cases',
          component: () => import('../views/TestCaseList.vue'),
          meta: { title: '用例管理', icon: 'document-text' },
        },
        {
          path: '/workbench',
          name: 'workbench',
          component: () => import('../views/CaseWorkbench.vue'),
          meta: { title: '用例工作台', icon: 'checkbox' },
        },
        {
          path: '/cases/:id',
          name: 'case-detail',
          component: () => import('../views/TestCaseDetail.vue'),
          meta: { title: '用例详情', icon: 'document-text' },
        },
        {
          path: '/cases/:id/flow',
          name: 'case-flow-editor',
          component: () => import('../views/CaseFlowEditor.vue'),
          meta: { title: '流程图编辑', icon: 'git-network' },
        },
        {
          path: '/scenario-matrix',
          name: 'scenario-matrix',
          component: () => import('../views/ScenarioMatrix.vue'),
          meta: { title: '场景矩阵', icon: 'grid' },
        },
        {
          path: '/plans',
          name: 'plans',
          component: () => import('../views/TestPlanList.vue'),
          meta: { title: '测试方案', icon: 'file-tray-full' },
        },
        {
          path: '/plans/:planId',
          name: 'plan-detail',
          component: () => import('../views/TestPlanDetail.vue'),
          meta: { title: '方案详情', icon: 'file-tray-full' },
        },
        {
          path: '/execution',
          name: 'execution',
          component: () => import('../views/ExecutionMonitor.vue'),
          meta: { title: '执行监控', icon: 'play-circle' },
        },
        {
          path: '/reports',
          name: 'reports',
          component: () => import('../views/ReportDetail.vue'),
          meta: { title: '报告中心', icon: 'bar-chart' },
        },
        {
          path: '/devices',
          name: 'devices',
          component: () => import('../views/DeviceManage.vue'),
          meta: { title: '设备管理', icon: 'hardware-chip' },
        },
        {
          path: '/signaling',
          name: 'signaling',
          component: () => import('../views/SignalingTraceView.vue'),
          meta: { title: '信令监控', icon: 'pulse' },
        },
        {
          path: '/logs',
          name: 'logs',
          component: () => import('../views/SystemLogs.vue'),
          meta: { title: '系统日志', icon: 'document-text' },
        },
        {
          path: '/pbx-logs',
          name: 'pbx-logs',
          component: () => import('../views/UgLogSessions.vue'),
          meta: { title: 'PBX 设备日志', icon: 'layers' },
        },
        {
          path: '/pbx-log-switch',
          name: 'pbx-log-switch',
          component: () => import('../views/UgLogSwitch.vue'),
          meta: { title: 'PBX 日志开关', icon: 'toggle' },
        },
        {
          path: '/settings',
          name: 'settings',
          component: () => import('../views/SystemSettings.vue'),
          meta: { title: '系统设置', icon: 'settings' },
        },
      ],
    },
  ],
})

router.beforeEach((to) => {
  const authenticated = Boolean(getToken())

  if (to.meta.public) {
    if (to.name === 'login' && authenticated) {
      const redirect = to.query.redirect
      if (typeof redirect === 'string' && redirect.startsWith('/') && !redirect.startsWith('//')) {
        return redirect
      }
      return '/'
    }
    return true
  }

  if (!authenticated) {
    return {
      path: '/login',
      query: { redirect: to.fullPath },
    }
  }

  return true
})

export default router
