<template>
  <div id="app-container">
  <router-view v-if="isAuthRoute" />
  <div v-else class="main-container">
    <!-- 顶部横向导航：logo + 横排 tab + 搜索 + 用户 -->
    <header class="topbar">
      <div class="topbar-logo">
        <span class="topbar-logo-badge">
          <el-icon :size="19"><TrendCharts /></el-icon>
        </span>
        <span class="topbar-logo-text">分析助手</span>
      </div>
      <nav class="topbar-nav" aria-label="主导航">
        <router-link
          v-for="nav in sidebarNav"
          :key="nav.index"
          :to="nav.index"
          class="topbar-link"
          :class="{ 'is-active': activeMenu === nav.index }"
          @mouseenter="prefetchRouteByNavPath(nav.index)"
        >
          <el-icon class="topbar-nav-icon" :size="16">
            <component :is="nav.icon" />
          </el-icon>
          <span>{{ nav.title }}</span>
        </router-link>
      </nav>
      <div class="topbar-right">
        <el-input
          v-model="searchText"
          placeholder="股票代码 / 名称"
          class="topbar-search"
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
        <span class="topbar-user">{{ auth.user?.username || '用户' }}</span>
        <el-button text @click="handleLogout">退出</el-button>
      </div>
    </header>

    <!-- 主内容区 -->
    <main class="app-main">
      <router-view v-slot="{ Component }">
        <KeepAlive :include="cachedViews">
          <component
            :is="Component"
            v-if="Component"
            :key="route.name ?? route.path"
          />
        </KeepAlive>
      </router-view>
    </main>
  </div>
  </div>
</template>

<script setup>
import { ref, computed, nextTick } from 'vue'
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
const CACHED_VIEW_NAMES = [
  'Dashboard',
  'StockAnalysis',
  'StockScreener',
  'NewsCenter',
  'Simulation',
  'GeneralChat',
  'PreferenceSettings',
]
/** 可清空的缓存名单：登出时置空以强制卸载缓存实例（关闭聊天 WS、丢弃上一账号消息） */
const cachedViews = ref([...CACHED_VIEW_NAMES])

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



async function handleLogout() {
  // 先清空 KeepAlive 白名单并等一次渲染：强制卸载缓存页面（关闭聊天 WS、丢弃上一账号的消息与 session_id）
  cachedViews.value = []
  await nextTick()
  auth.logout()
  preferencesStore.resetState()
  await router.replace('/login')
  await nextTick()
  cachedViews.value = [...CACHED_VIEW_NAMES]
}
</script>

<style>
:root {
  /* 浅色玻璃风（默认唯一主题） */
  --app-bg: #eef2f6;
  --surface: rgba(255, 255, 255, 0.8);
  --surface-muted: rgba(244, 247, 251, 0.85);
  --line: rgba(15, 23, 42, 0.08);
  --line-soft: rgba(15, 23, 42, 0.05);
  --text-main: #101418;
  --text-regular: #334155;
  --text-muted: #64748b;
  --text-faint: #94a3b8;
  --brand: #c99a05;
  --brand-soft: rgba(201, 154, 5, 0.14);
  --success: #0f9d58;
  --danger: #dc2626;
  --success-bg: rgba(15, 157, 88, 0.12);
  --danger-bg: rgba(220, 38, 38, 0.1);
  --shadow-sm: 0 2px 10px rgba(15, 23, 42, 0.06);
  --shadow-md: 0 12px 32px rgba(15, 23, 42, 0.1);
  --radius: 16px;
  --radius-sm: 12px;
  --glass-bg: rgba(255, 255, 255, 0.6);
  --glass-blur: 16px;
  --glass-border: rgba(255, 255, 255, 0.5);
}

* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html, body, #app, #app-container {
  height: 100%;
  font-family: 'Inter', 'Helvetica Neue', Helvetica, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif;
  font-size: 15px;
  color: var(--text-main);
  background: var(--app-bg);
  transition: background 0.3s ease;
}
.main-container {
  height: 100%;
  display: flex;
  flex-direction: column;
  /* 柔和渐变底，让顶部毛玻璃有内容可透 */
  background:
    radial-gradient(900px 420px at 10% -10%, rgba(240, 185, 11, 0.18), transparent 62%),
    radial-gradient(780px 400px at 90% -14%, rgba(99, 102, 241, 0.16), transparent 64%),
    linear-gradient(180deg, #f5f8fc 0%, #eef2f6 100%);
}

/* 顶部横向导航：毛玻璃 */
.topbar {
  display: flex;
  align-items: center;
  gap: 18px;
  height: 64px;
  padding: 0 20px;
  background: rgba(255, 255, 255, 0.55);
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
  border-bottom: 1px solid rgba(255, 255, 255, 0.72);
  box-shadow: 0 1px 0 rgba(15, 23, 42, 0.04), 0 12px 32px -20px rgba(15, 23, 42, 0.3);
  flex-shrink: 0;
  z-index: 10;
}

.topbar-logo {
  display: flex;
  align-items: center;
  gap: 9px;
  flex-shrink: 0;
  color: #ffffff;
}

.topbar-logo-badge {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 10px;
  background: linear-gradient(135deg, #f0b90b, #d9a406);
  box-shadow: 0 4px 12px -4px rgba(217, 164, 6, 0.6);
}

.topbar-logo-text {
  font-size: 16px;
  font-weight: 700;
  color: var(--text-main);
  letter-spacing: 0.01em;
  white-space: nowrap;
}

/* 横排导航：胶囊高亮，无下划线偏移问题 */
.topbar-nav {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: 1;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
}

.topbar-nav::-webkit-scrollbar {
  display: none;
}

.topbar-link {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 38px;
  padding: 0 14px;
  border-radius: 10px;
  font-size: 14px;
  font-weight: 500;
  color: var(--text-muted);
  text-decoration: none;
  white-space: nowrap;
  transition: background 0.16s, color 0.16s, box-shadow 0.16s;
}

.topbar-link:hover {
  color: var(--text-main);
  background: rgba(255, 255, 255, 0.75);
}

.topbar-link.is-active {
  color: var(--brand);
  font-weight: 600;
  background: linear-gradient(180deg, rgba(240, 185, 11, 0.24), rgba(240, 185, 11, 0.14));
  box-shadow: inset 0 0 0 1px rgba(240, 185, 11, 0.38), 0 1px 2px rgba(15, 23, 42, 0.04);
}

.topbar-nav-icon {
  display: inline-flex;
}

.topbar-nav-icon svg {
  fill: currentColor;
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.topbar-search {
  width: 220px;
}

.topbar-search .el-input__wrapper {
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.7);
  box-shadow: inset 0 0 0 1px rgba(15, 23, 42, 0.07);
}

.topbar-search .el-input__wrapper.is-focus {
  background: #ffffff;
  box-shadow: inset 0 0 0 1px var(--brand);
}

.topbar-user {
  max-width: 120px;
  overflow: hidden;
  color: var(--text-regular);
  font-size: 13px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 主内容区：flex 子项默认可溢出隐藏，需 min-width:0 + 横向滚动，图表左边才不会被「吃掉」 */
.app-main {
  background: transparent;
  padding: 24px;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: auto;
}

/* 卡片：毛玻璃 + 更大留白 */
.el-card {
  background: var(--glass-bg);
  backdrop-filter: blur(var(--glass-blur));
  -webkit-backdrop-filter: blur(var(--glass-blur));
  border: 1px solid var(--glass-border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
  font-size: 15px;
  transition: transform 0.2s ease, box-shadow 0.2s ease;
}

/* 栅格内并排卡片等高，避免一高一矮留白 */
.el-row > .el-col > .el-card {
  height: 100%;
}

.el-card.is-hover-shadow:hover,
.el-card.is-always-shadow {
  box-shadow: var(--shadow-md);
  transform: translateY(-2px);
}

.el-card__header {
  padding: 18px 20px;
  border-bottom: 1px solid var(--line-soft);
  font-size: 17px;
  font-weight: 600;
}

.el-card__body {
  padding: 20px;
  font-size: 15px;
}

.el-button {
  border-radius: var(--radius-sm);
  font-size: 14px;
  font-weight: 600;
}

.el-button.is-circle {
  border-radius: 50%;
}

.el-table {
  --el-table-border-color: var(--line-soft);
  --el-table-header-bg-color: var(--surface-muted);
  --el-table-header-text-color: var(--text-regular);
  --el-table-row-hover-bg-color: var(--surface-muted);
  color: var(--text-regular);
  font-size: 15px;
}

.el-table th.el-table__cell {
  font-weight: 700;
  font-size: 14px;
}

/* 标签页暗色适配 */
.el-tabs {
  --el-tabs-header-text-color: var(--text-muted);
}

.el-tabs__item {
  color: var(--text-muted);
}

.el-tabs__item.is-active {
  color: var(--brand);
}

.el-tabs__item:hover {
  color: var(--text-main);
}

.el-tabs--border-card {
  background: var(--surface);
  border-color: var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-sm);
  overflow: hidden;
}

.el-tabs--border-card > .el-tabs__header {
  background: var(--surface-muted);
  border-bottom-color: var(--line);
}

.el-tabs--border-card > .el-tabs__header .el-tabs__item {
  color: var(--text-muted);
  border-color: var(--line-soft);
}

.el-tabs--border-card > .el-tabs__header .el-tabs__item.is-active {
  background: var(--surface);
  color: var(--brand);
}

.el-tabs__active-bar {
  background-color: var(--brand);
}

.el-tabs__content {
  background: var(--surface);
}

.el-tag {
  border-radius: 999px;
}

@media (max-width: 1000px) {
  .topbar-search {
    width: 160px;
  }
}

@media (max-width: 720px) {
  .main-container {
    min-width: 720px;
  }
}

/* Element Plus 暗色适配：组件默认白底在暗色主题下需覆盖 */
.el-input__wrapper,
.el-textarea__inner,
.el-select__wrapper {
  background-color: var(--surface-muted);
  box-shadow: 0 0 0 1px var(--line) inset;
  color: var(--text-main);
}

.el-input__inner,
.el-textarea__inner {
  color: var(--text-main);
}

.el-input__inner::placeholder,
.el-textarea__inner::placeholder {
  color: var(--text-faint);
}

.el-card {
  background: var(--surface);
  color: var(--text-regular);
}

.el-dialog,
.el-drawer {
  background: var(--surface);
  color: var(--text-regular);
}

.el-drawer__header {
  color: var(--text-main);
  border-bottom: 1px solid var(--line-soft);
  margin-bottom: 0;
  padding-bottom: 16px;
}

.el-table {
  background: var(--surface);
}

.el-table tr,
.el-table th.el-table__cell {
  background: var(--surface);
}

.el-table .el-table__body tr:hover > td {
  background: var(--surface-muted);
}

.el-popper.is-light,
.el-select__popper.el-popper,
.el-picker__popper.el-popper {
  background: var(--surface-muted) !important;
  border: 1px solid var(--line) !important;
  color: var(--text-regular);
}

.el-select-dropdown__item {
  color: var(--text-regular);
}

.el-select-dropdown__item.is-hovering {
  background: var(--line);
}

.el-select-dropdown__item.is-selected {
  color: var(--brand);
}

.el-button--primary {
  --el-button-bg-color: var(--brand);
  --el-button-border-color: var(--brand);
  --el-button-text-color: #ffffff;
  --el-button-hover-bg-color: #d9b812;
  --el-button-hover-border-color: #d9b812;
}

.el-tag {
  --el-tag-bg-color: var(--surface-muted);
  --el-tag-border-color: var(--line);
  --el-tag-text-color: var(--text-regular);
}

.el-pagination {
  --el-pagination-bg-color: var(--surface-muted);
  --el-pagination-button-disabled-bg-color: var(--surface);
  --el-pagination-hover-color: var(--brand);
  color: var(--text-regular);
}

.el-message-box {
  background: var(--surface);
  border-color: var(--line);
}

.el-overlay {
  background: rgba(0, 0, 0, 0.6);
}

/* 单选/多选按钮组（button 风格）暗色适配 */
.el-radio-button__inner {
  background: var(--surface-muted);
  border-color: var(--line);
  color: var(--text-regular);
  box-shadow: none;
}

.el-radio-button.is-active .el-radio-button__inner,
.el-radio-button__original-radio:checked + .el-radio-button__inner {
  background: var(--brand-soft);
  border-color: var(--brand);
  color: var(--brand);
}

.el-radio__inner,
.el-checkbox__inner {
  background: var(--surface-muted);
  border-color: var(--line);
}

.el-radio__label,
.el-checkbox__label {
  color: var(--text-regular);
}

.el-radio__input.is-checked .el-radio__inner,
.el-checkbox__input.is-checked .el-checkbox__inner {
  background: var(--brand);
  border-color: var(--brand);
}

.el-checkbox__input.is-checked + .el-checkbox__label,
.el-radio__input.is-checked + .el-radio__label {
  color: var(--brand);
}

/* plain 按钮暗色适配 */
.el-button.is-plain {
  background: var(--surface-muted);
  border-color: var(--line);
  color: var(--text-regular);
}

.el-button.is-plain:hover {
  border-color: var(--brand);
  color: var(--brand);
  background: var(--brand-soft);
}

.el-button.is-plain.el-button--primary {
  color: var(--brand);
  border-color: var(--brand);
  background: var(--brand-soft);
}

.el-button.is-plain.el-button--primary:hover {
  background: var(--brand);
  color: #ffffff;
}

/* 浅色玻璃主题主按钮文字 */
.el-button--primary {
  --el-button-text-color: #ffffff;
}
</style>
