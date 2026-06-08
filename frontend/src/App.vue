<template>
  <div id="app-container">
    <router-view v-if="isAuthRoute" />
    <el-container v-else class="main-container">
      <!-- 侧边栏导航 -->
      <el-aside width="176px" class="sidebar">
        <div class="sidebar-logo">
          <el-icon :size="26"><TrendCharts /></el-icon>
          <span class="sidebar-logo-text">分析助手</span>
        </div>
        <!-- 不用 el-menu collapse：其在部分环境下会把除第一项外的图标槽位挤没；改用 router-link 稳定渲染 -->
        <nav class="sidebar-nav" aria-label="主导航">
          <router-link
            v-for="nav in sidebarNav"
            :key="nav.index"
            :to="nav.index"
            class="sidebar-link"
            :class="{ 'is-active': activeMenu === nav.index }"
            :title="nav.title"
            @mouseenter="prefetchRouteByNavPath(nav.index)"
          >
            <el-icon class="sidebar-nav-icon" :size="20">
              <component :is="nav.icon" />
            </el-icon>
            <span class="sidebar-link-text">{{ nav.title }}</span>
          </router-link>
        </nav>
      </el-aside>

      <!-- 主内容区 -->
      <el-container>
        <el-header class="app-header">
          <div class="header-left">
            <h2 class="app-title">智能股票分析助手</h2>
          </div>
          <div class="header-right">
            <el-input
              v-model="searchText"
              placeholder="输入股票代码或名称..."
              class="header-search"
              clearable
            >
              <template #prefix>
                <el-icon><SearchIcon /></el-icon>
              </template>
            </el-input>
            <el-button type="primary" circle @click="handleSearch">
              <el-icon><SearchIcon /></el-icon>
            </el-button>
            <el-divider direction="vertical" />
            <span class="header-user">{{ auth.user?.username || '用户' }}</span>
            <el-button text @click="handleLogout">退出</el-button>
          </div>
        </el-header>

        <el-main class="app-main">
          <!-- KeepAlive：已访问过的页面保留实例，切换回来时无需重新挂载/拉脚本 -->
          <!-- :key 绑定路由名，避免 KeepAlive + 异步组件时切换页面视图不更新 -->
          <router-view v-slot="{ Component }">
            <KeepAlive :include="cachedViews">
              <component
                :is="Component"
                v-if="Component"
                :key="route.name ?? route.path"
              />
            </KeepAlive>
          </router-view>
        </el-main>
      </el-container>
    </el-container>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { prefetchRouteByNavPath } from '@/router/route-loaders.js'
import { useAuthStore } from '@/store/useAuth'
import { usePreferencesStore } from '@/store/usePreferences'
import {
  TrendCharts,
  Odometer,
  DataAnalysis,
  Search as SearchIcon,
  Notebook,
  Money,
  ChatLineRound,
  Setting,
} from '@element-plus/icons-vue'

/** 与各页面 <script> export default { name } 一致，供 KeepAlive 命中缓存 */
const cachedViews = [
  'Dashboard',
  'StockAnalysis',
  'StockScreener',
  'NewsCenter',
  'Simulation',
  'GeneralChat',
  'PreferenceSettings',
]

/** 侧栏项：icon 为组件对象，供 :is 渲染（避免标签名与原生 HTML 冲突） */
const sidebarNav = [
  { index: '/dashboard', title: '仪表盘', icon: Odometer },
  { index: '/analysis', title: '股票分析', icon: DataAnalysis },
  { index: '/screener', title: '智能选股', icon: SearchIcon },
  { index: '/news', title: '新闻舆情', icon: Notebook },
  { index: '/simulation', title: '模拟交易', icon: Money },
  { index: '/chat', title: '通用聊天', icon: ChatLineRound },
  { index: '/preferences', title: '偏好设置', icon: Setting },
]

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const preferencesStore = usePreferencesStore()
const searchText = ref('')
const isAuthRoute = computed(() => !!route.meta.public)

/** 子路由（如 /analysis/600519）仍高亮对应菜单项 */
const activeMenu = computed(() => {
  const p = route.path
  if (p === '/' || p.startsWith('/dashboard')) return '/dashboard'
  if (p.startsWith('/analysis')) return '/analysis'
  if (p.startsWith('/screener')) return '/screener'
  if (p.startsWith('/news')) return '/news'
  if (p.startsWith('/simulation')) return '/simulation'
  if (p.startsWith('/chat')) return '/chat'
  if (p.startsWith('/preferences')) return '/preferences'
  return p
})

function handleSearch() {
  if (searchText.value.trim()) {
    router.push(`/analysis/${searchText.value.trim()}`)
  }
}

function handleLogout() {
  auth.logout()
  preferencesStore.resetState()
  router.replace('/login')
}
</script>

<style>
:root {
  --app-bg: #f4f7fb;
  --surface: #ffffff;
  --surface-muted: #f8fafc;
  --line: #dfe7f1;
  --line-soft: #edf2f7;
  --text-main: #111827;
  --text-regular: #334155;
  --text-muted: #64748b;
  --brand: #2563eb;
  --brand-soft: #eff6ff;
  --success: #0f766e;
  --danger: #dc2626;
  --shadow-sm: 0 6px 18px rgba(15, 23, 42, 0.05);
  --shadow-md: 0 12px 30px rgba(15, 23, 42, 0.07);
  --radius: 10px;
  --radius-sm: 8px;
}

* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html, body, #app, #app-container {
  height: 100%;
  font-family: 'Helvetica Neue', Helvetica, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif;
  color: var(--text-main);
  background: var(--app-bg);
}

.main-container {
  height: 100%;
}

/* 侧边栏：图标 + 文字标题，固定宽度避免挤压 */
.sidebar {
  flex-shrink: 0;
  min-width: 176px;
  width: 176px !important;
  background: var(--surface);
  border-right: 1px solid var(--line);
  overflow-x: visible;
  overflow-y: auto;
}

.sidebar-logo {
  height: 64px;
  display: flex;
  align-items: center;
  justify-content: flex-start;
  gap: 10px;
  padding: 0 14px;
  color: var(--brand);
  border-bottom: 1px solid var(--line-soft);
}

.sidebar-logo-text {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-main);
  letter-spacing: 0;
  white-space: nowrap;
}

.sidebar-nav {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  padding: 10px 8px;
  gap: 4px;
}

.sidebar-link {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: flex-start;
  gap: 10px;
  width: 100%;
  min-height: 44px;
  padding: 8px 12px;
  border-radius: 8px;
  color: var(--text-muted);
  text-decoration: none;
  transition: background 0.15s, color 0.15s;
  box-sizing: border-box;
}

.sidebar-link-text {
  font-size: 13px;
  font-weight: 500;
  line-height: 1.3;
  white-space: nowrap;
}

.sidebar-link:hover {
  color: var(--brand);
  background: var(--brand-soft);
}

.sidebar-link.is-active {
  color: var(--brand);
  background: var(--brand-soft);
  box-shadow: inset 3px 0 0 var(--brand);
}

.sidebar-nav-icon {
  display: inline-flex;
}

.sidebar-nav-icon svg {
  fill: currentColor;
}

/* 顶部栏 */
.app-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: rgba(255, 255, 255, 0.96);
  border-bottom: 1px solid var(--line);
  padding: 0 20px;
  height: 64px;
  z-index: 5;
}

.app-title {
  font-size: 18px;
  color: var(--text-main);
  font-weight: 600;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.header-search {
  width: 280px;
}

.header-search .el-input__wrapper {
  border-radius: 8px;
  box-shadow: 0 0 0 1px var(--line) inset;
}

.header-user {
  max-width: 120px;
  overflow: hidden;
  color: var(--text-muted);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 主内容区：flex 子项默认可溢出隐藏，需 min-width:0 + 横向滚动，图表左边才不会被「吃掉」 */
.app-main {
  background: var(--app-bg);
  padding: 20px;
  min-width: 0;
  overflow-x: auto;
}

.el-card {
  border-color: var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
}

.el-card.is-hover-shadow:hover,
.el-card.is-always-shadow {
  box-shadow: var(--shadow-md);
}

.el-card__header {
  padding: 14px 16px;
  border-bottom: 1px solid var(--line-soft);
}

.el-button {
  border-radius: 8px;
}

.el-button.is-circle {
  border-radius: 50%;
}

.el-table {
  --el-table-border-color: var(--line-soft);
  --el-table-header-bg-color: var(--surface-muted);
  --el-table-header-text-color: var(--text-regular);
  --el-table-row-hover-bg-color: #f1f5f9;
  color: var(--text-regular);
}

.el-table th.el-table__cell {
  font-weight: 700;
}

.el-tabs--border-card {
  border-color: var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
  overflow: hidden;
}

.el-tabs--border-card > .el-tabs__header {
  background: var(--surface-muted);
  border-bottom-color: var(--line);
}

.el-tag {
  border-radius: 999px;
}

@media (max-width: 900px) {
  .sidebar {
    min-width: 148px;
    width: 148px !important;
  }

  .sidebar-link {
    padding: 8px 10px;
  }

  .header-search {
    width: 200px;
  }
}

@media (max-width: 720px) {
  .main-container {
    min-width: 720px;
  }
}
</style>
