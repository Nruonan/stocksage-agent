import { createRouter, createWebHistory } from 'vue-router'
import {
  loadDashboardView,
  loadStockAnalysisView,
  loadStockScreenerView,
  loadNewsCenterView,
  loadSimulationView,
  loadGeneralChatView,
  loadPreferenceSettingsView,
  loadAuthView,
  loaderForPath,
  prefetchRouteChunksIdle,
} from './route-loaders.js'
import { useAuthStore } from '@/store/useAuth'

const routes = [
  {
    path: '/',
    redirect: '/dashboard',
  },
  {
    path: '/login',
    name: 'Login',
    component: loadAuthView,
    meta: { title: '登录', public: true },
  },
  {
    path: '/register',
    name: 'Register',
    component: loadAuthView,
    meta: { title: '注册', public: true },
  },
  {
    path: '/dashboard',
    name: 'Dashboard',
    component: loadDashboardView,
    meta: { title: '仪表盘' },
  },
  {
    path: '/analysis/:code?',
    name: 'StockAnalysis',
    component: loadStockAnalysisView,
    meta: { title: '股票分析' },
  },
  {
    path: '/screener',
    name: 'StockScreener',
    component: loadStockScreenerView,
    meta: { title: '智能选股' },
  },
  {
    path: '/news',
    name: 'NewsCenter',
    component: loadNewsCenterView,
    meta: { title: '新闻舆情' },
  },
  {
    path: '/simulation',
    name: 'Simulation',
    component: loadSimulationView,
    meta: { title: '模拟交易' },
  },
  {
    path: '/chat',
    name: 'GeneralChat',
    component: loadGeneralChatView,
    meta: { title: '通用聊天' },
  },
  {
    path: '/preferences',
    name: 'PreferenceSettings',
    component: loadPreferenceSettingsView,
    meta: { title: '偏好设置' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (auth.token && !auth.initialized) {
    await auth.fetchMe()
  }

  if (to.meta.public) {
    if (auth.isAuthenticated && (to.path === '/login' || to.path === '/register')) {
      return to.query.redirect?.toString() || '/dashboard'
    }
    return true
  }

  if (!auth.isAuthenticated) {
    return {
      path: '/login',
      query: { redirect: to.fullPath },
    }
  }

  return true
})

router.isReady().then(() => {
  prefetchRouteChunksIdle(loaderForPath(router.currentRoute.value.path))
})

export default router
