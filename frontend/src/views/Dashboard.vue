<template>
  <div class="dashboard-page">
    <!-- 页面标题 -->
    <div class="page-header">
      <h2>仪表盘</h2>
      <el-text type="info">市场概览 · 自选股动态 · 热点快讯</el-text>
    </div>

    <!-- 市场概览 — 指数卡片 -->
    <el-row :gutter="16" class="index-row" v-loading="indexLoading">
      <el-col :span="6" v-for="item in indices" :key="item.name">
        <el-card shadow="hover" class="index-card">
          <div class="index-name">{{ item.name }}</div>
          <div class="index-value">{{ item.price ?? '--' }}</div>
          <div
            v-if="Number.isFinite(item.change)"
            :class="['index-change', item.change >= 0 ? 'up' : 'down']"
          >
            <el-icon v-if="item.change >= 0" class="change-icon"><CaretTop /></el-icon>
            <el-icon v-else class="change-icon"><CaretBottom /></el-icon>
            {{ item.change >= 0 ? '+' : '' }}{{ item.change }}
            <span class="change-unit">%</span>
          </div>
          <el-text v-else-if="indexLoading" type="info" size="small">加载中...</el-text>
          <el-text v-else type="info" size="small">--</el-text>
        </el-card>
      </el-col>
    </el-row>

    <!-- 行情走势：日K / 分钟线（默认展示自选首只标的） -->
    <el-card shadow="hover" class="kline-card">
      <template #header>
        <div class="card-header">
          <div class="card-title-row">
            <span class="card-title">行情走势</span>
            <el-text size="small" type="info">{{ chartTargetLabel }}</el-text>
          </div>
          <div class="kline-toolbar">
            <el-select
              v-if="watchlist.length > 0"
              v-model="chartCode"
              size="small"
              class="kline-select"
            >
              <el-option
                v-for="item in watchlist"
                :key="item.code"
                :label="`${item.name} ${item.code}`"
                :value="item.code"
              />
            </el-select>
            <el-radio-group v-model="klineMode" size="small" @change="handleKlineModeChange">
              <el-radio-button label="day">日K</el-radio-button>
              <el-radio-button label="minute">分钟</el-radio-button>
            </el-radio-group>
            <el-radio-group
              v-if="klineMode === 'minute'"
              v-model="minutePeriod"
              size="small"
              @change="handleMinutePeriodChange"
            >
              <el-radio-button label="1">1分</el-radio-button>
              <el-radio-button label="5">5分</el-radio-button>
              <el-radio-button label="15">15分</el-radio-button>
              <el-radio-button label="30">30分</el-radio-button>
              <el-radio-button label="60">60分</el-radio-button>
            </el-radio-group>
          </div>
        </div>
      </template>

      <div v-loading="klineLoading" class="kline-body">
        <v-chart v-if="hasKlineData" :option="klineOption" autoresize class="kline-chart" />
        <el-empty v-else :description="klineEmptyText" :image-size="80" />
      </div>
    </el-card>

    <!-- 自选股 + 热点快讯 双栏，等高填满 -->
    <div class="content-grid">
      <el-card shadow="hover" class="watchlist-card">
        <template #header>
          <div class="card-header">
            <span class="card-title">自选股动态</span>
            <el-button type="primary" link @click="$router.push('/analysis')">
              查看更多 <el-icon><ArrowRight /></el-icon>
            </el-button>
          </div>
        </template>

        <div v-loading="watchlistLoading" class="card-body-fill">
          <div v-if="qualityAlerts.length" class="quality-alert-strip">
            <div class="quality-alert-strip-title">自选股数据质量提醒</div>
            <div class="quality-alert-list">
              <div
                v-for="item in qualityAlerts"
                :key="`${item.stock_code}-${item.data_type}-${item.alert_type}`"
                class="quality-alert-item"
              >
                <el-tag :type="qualityAlertTagType(item.severity)" size="small">
                  {{ item.title }}
                </el-tag>
                <span class="quality-alert-stock">{{ item.stock_code }}</span>
                <span class="quality-alert-message">{{ item.message }}</span>
              </div>
            </div>
          </div>

          <el-table
            v-if="watchlist.length > 0"
            :data="watchlist"
            stripe
            style="width: 100%"
            @row-click="(row) => $router.push(`/analysis/${row.code}`)"
          >
            <el-table-column prop="name" label="股票名称" min-width="140" />
            <el-table-column prop="code" label="代码" width="110" />
            <el-table-column prop="price" label="最新价" width="110" />
            <el-table-column label="涨跌幅" width="120">
              <template #default="{ row }">
                <span :class="parseFloat(row.change) >= 0 ? 'text-up' : 'text-down'">
                  {{ row.change ?? '--' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="100" align="right">
              <template #default="{ row }">
                <el-button
                  type="danger"
                  link
                  size="small"
                  @click.stop="handleRemoveWatch(row)"
                >
                  移除
                </el-button>
              </template>
            </el-table-column>
          </el-table>

          <el-empty
            v-else-if="!watchlistLoading"
            description="暂无自选股"
            :image-size="90"
          >
            <el-button type="primary" @click="$router.push('/screener')">
              去选股
            </el-button>
          </el-empty>
        </div>
      </el-card>

      <el-card shadow="hover" class="news-card">
        <template #header>
          <div class="card-header">
            <div class="card-title-row">
              <span class="card-title">热点快讯</span>
              <el-text size="small" type="info">点击查看全文</el-text>
            </div>
            <el-tag size="small" type="danger">实时</el-tag>
          </div>
        </template>

        <div v-loading="newsLoading" class="news-list">
          <el-empty
            v-if="hotNews.length === 0 && !newsLoading"
            description="暂无热门资讯"
            :image-size="70"
          />
          <div
            v-for="(item, idx) in hotNews"
            :key="idx"
            class="news-item"
            role="button"
            tabindex="0"
            @click="openNewsDetail(item)"
            @keyup.enter="openNewsDetail(item)"
          >
            <div class="news-title">{{ item.title }}</div>
            <div class="news-meta">
              <el-tag
                size="small"
                :type="item.info_type === 'REPORT' ? 'warning' : item.info_type === 'ANNOUNCEMENT' ? '' : 'success'"
              >
                {{ item.info_type_cn || item.info_type }}
              </el-tag>
              <span class="news-date">{{ item.date }}</span>
            </div>
          </div>
        </div>
      </el-card>
    </div>

    <!-- 热点快讯：点击查看全文 / 原文链接 -->
    <NewsDetailDrawer v-model="newsDrawerVisible" :item="newsDetailItem" />
  </div>
</template>

<script>
/** KeepAlive 按组件 name 缓存，须与 App.vue 中 cachedViews 一致 */
export default { name: 'Dashboard' }
</script>

<script setup>
/**
 * 仪表盘页面
 *
 * 展示市场概览指数卡片、自选股动态表格、热点快讯列表。
 * 数据来源：后端 /api/v1/market, /api/v1/watchlist, /api/v1/news
 */
import { ref, computed, watch, onMounted, onActivated, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '@/api'
import NewsDetailDrawer from '@/components/NewsDetailDrawer.vue'
import VChart from 'vue-echarts'
import { use } from 'echarts/core'
import { BarChart, CandlestickChart } from 'echarts/charts'
import {
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

// K 线图所需组件（main.js 未注册 candlestick，此处按个股页同样方式补注册）
use([
  CanvasRenderer,
  BarChart,
  CandlestickChart,
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
])
import {
  WATCHLIST_CHANGED_EVENT,
  DASHBOARD_SNAPSHOT_LS_KEY,
  dashboardSnapshotStorageKey,
  consumeWatchlistRefreshPending,
} from '@/utils/watchlist'

const router = useRouter()

/** 关注的四大指数 */
const INDEX_LIST = ['上证指数', '深证成指', '创业板指', '沪深300']

// =========================================================================
// 响应式状态
// =========================================================================
const indices = ref(INDEX_LIST.map(name => ({ name, price: null, change: null })))
const indexLoading = ref(false)

const watchlist = ref([])
const watchlistLoading = ref(false)
const qualityAlerts = ref([])

const hotNews = ref([])
const newsLoading = ref(false)

/** 资讯全文抽屉 */
const newsDrawerVisible = ref(false)
const newsDetailItem = ref(null)

function openNewsDetail(item) {
  newsDetailItem.value = item
  newsDrawerVisible.value = true
}

/** 默认 TTL 与后端 MX_CACHE_TTL_SECONDS（秒）一致 */
const _ttlMs = Number(import.meta.env.VITE_DASHBOARD_CACHE_MS)
const DASHBOARD_CACHE_TTL_MS =
  Number.isFinite(_ttlMs) && _ttlMs > 0 ? _ttlMs : 10 * 60 * 1000

function readDashboardSnapshot() {
  try {
    const raw = localStorage.getItem(dashboardSnapshotStorageKey())
      || localStorage.getItem(DASHBOARD_SNAPSHOT_LS_KEY)
    if (!raw) return null
    const o = JSON.parse(raw)
    if (!o || typeof o.ts !== 'number' || !Array.isArray(o.indices)) return null
    return o
  } catch {
    return null
  }
}

function writeDashboardSnapshot() {
  try {
    localStorage.setItem(
      dashboardSnapshotStorageKey(),
      JSON.stringify({
        ts: Date.now(),
        indices: indices.value,
        watchlist: watchlist.value,
        qualityAlerts: qualityAlerts.value,
        hotNews: hotNews.value,
      }),
    )
  } catch (e) {
    console.warn('仪表盘缓存写入失败:', e)
  }
}

/**
 * 局部刷新自选后回写快照：只覆盖自选相关字段并保留原 ts，
 * 避免指数/快讯被误认为刚刚拉取过。
 */
function patchDashboardSnapshotWatchlist() {
  const snap = readDashboardSnapshot()
  if (!snap) return
  try {
    localStorage.setItem(
      dashboardSnapshotStorageKey(),
      JSON.stringify({
        ...snap,
        watchlist: watchlist.value,
        qualityAlerts: qualityAlerts.value,
      }),
    )
  } catch (e) {
    console.warn('仪表盘缓存更新失败:', e)
  }
}

function clearDashboardSnapshot() {
  try {
    localStorage.removeItem(dashboardSnapshotStorageKey())
  } catch {
    /* ignore */
  }
}

function applyDashboardSnapshot(o) {
  indices.value = o.indices
  watchlist.value = Array.isArray(o.watchlist) ? o.watchlist : []
  qualityAlerts.value = Array.isArray(o.qualityAlerts) ? o.qualityAlerts : []
  hotNews.value = Array.isArray(o.hotNews) ? o.hotNews : []
}

// =========================================================================
// 数据解析工具函数
// =========================================================================

/**
 * 将表格单元格解析为数值（涨跌幅常见："+1.23%"、"-0.5"、"--"、全角符号）
 * 无法解析时返回 null，避免出现 NaN%
 */
function parseNumericCell(val) {
  if (val === null || val === undefined) return null
  if (typeof val === 'number') {
    return Number.isFinite(val) ? val : null
  }
  const raw = String(val).trim()
  if (!raw || raw === '--' || raw === '—' || raw === '-' || raw === '暂无') return null
  const cleaned = raw
    .replace(/[%％]/g, '')
    .replace(/,/g, '')
    .replace(/＋/g, '+')
    .replace(/——|--|−|－/g, '-')
  const m = cleaned.match(/[-+]?[\d.]+(?:e[-+]?\d+)?/i)
  if (!m) return null
  const num = parseFloat(m[0])
  return Number.isFinite(num) ? num : null
}

/** 宽表：按列下标取单元格（mx_data 的 rows 为对象数组，须用 fieldnames 作 key） */
function cellAt(names, row, colIdx) {
  if (colIdx < 0 || row == null) return null
  if (Array.isArray(row)) return row[colIdx]
  const key = names[colIdx]
  return key != null ? row[key] : null
}

/** 根据表头与单元格内容推断「涨跌幅」列下标 */
function findIndexChangeColumn(fieldnames, row) {
  const names = fieldnames || []
  let idx = names.findIndex(f =>
    /涨跌幅|涨跌幅度|当日涨幅|涨跌幅幅度|日涨跌幅/.test(String(f))
  )
  if (idx < 0) {
    idx = names.findIndex(f => /^涨幅$|涨跌幅度|变动率/.test(String(f)))
  }
  if (idx >= 0) return idx
  // 兜底：找首个带 % 且能解析为数的列
  for (let j = 0; j < names.length; j++) {
    const v = cellAt(names, row, j)
    if (v != null && /%/.test(String(v)) && parseNumericCell(v) !== null) return j
  }
  return -1
}

/**
 * 长表：mx_data 在「单行日期」模式下 fieldnames 恰为两列，每行 { 列0: 指标名, 列1: 数值 }
 */
function parseIndexLongTable(names, rows) {
  if (!names || names.length !== 2 || rows.length < 1) return null
  const labelKey = names[0]
  const valueKey = names[1]
  if (!labelKey || !valueKey) return null

  let price = null
  let change = null
  for (const r of rows) {
    const label = String(r[labelKey] ?? '').trim()
    const rawVal = r[valueKey]
    if (/涨跌幅|涨跌幅度|当日涨幅|涨跌|涨幅|变动率/.test(label)) {
      const n = parseNumericCell(rawVal)
      if (n !== null) change = n
    } else if (
      /点位|最新点|收盘点|指数点位|收盘价|最新价|现价|收盘|价格|最新|上证|深证|成指|沪深300|创业板指/.test(
        label
      )
    ) {
      if (price == null && rawVal != null && String(rawVal).trim() !== '') price = rawVal
    }
  }
  if (price == null && change == null) return null
  return { price, change }
}

/** 单张 mx sheet 解析指数点位与涨跌幅（与后端 market_service 列名兜底蕴思路对齐） */
function parseIndexFromSingleTable(table) {
  try {
    const names = table.fieldnames || table.fieldNames || []
    const rows = table.rows || []
    if (rows.length === 0) return null

    const dateColIdx = names.findIndex(f => /日期|时间|^date$/i.test(String(f)))
    const dataRow =
      dateColIdx >= 0 && rows.length > 1 ? rows[rows.length - 1] : rows[0]

    const priceColRe =
      /点位|最新点|收盘点|指数点位|收盘价|最新价|现价|收盘|价格|数值|报价|行情/
    // 宽表：一行多指标列
    const priceIdx = names.findIndex(f => priceColRe.test(String(f)))
    const changeIdx = findIndexChangeColumn(names, dataRow)
    const rawPrice = priceIdx >= 0 ? cellAt(names, dataRow, priceIdx) : null
    const rawChange = changeIdx >= 0 ? cellAt(names, dataRow, changeIdx) : null
    if (
      (rawPrice != null && rawPrice !== '') ||
      (rawChange != null && String(rawChange).trim() !== '')
    ) {
      return {
        price: rawPrice != null && rawPrice !== '' ? rawPrice : null,
        change: changeIdx >= 0 ? parseNumericCell(rawChange) : null,
      }
    }

    // 长表：多行「指标名 → 数值」
    const longParsed = parseIndexLongTable(names, rows)
    if (longParsed) return longParsed

    // 兼容旧版：row 为数组
    if (Array.isArray(dataRow)) {
      const pIdx = names.findIndex(f => priceColRe.test(String(f)))
      const cIdx = findIndexChangeColumn(names, dataRow)
      return {
        price: pIdx >= 0 ? dataRow[pIdx] : null,
        change: cIdx >= 0 ? parseNumericCell(dataRow[cIdx]) : null,
      }
    }

    return null
  } catch {
    return null
  }
}

/**
 * 从 mx-data 表格数据中提取指数行情值
 * API: tables[].fieldnames + rows（rows 为对象数组；妙想常返回多 sheet，须遍历合并）
 */
function parseIndexData(data) {
  try {
    if (!data || !data.success) return null

    let price =
      data.display_price != null && String(data.display_price).trim() !== ''
        ? data.display_price
        : null
    let change = null
    const rawCh = data.display_change_pct
    if (typeof rawCh === 'number' && Number.isFinite(rawCh)) {
      change = rawCh
    } else if (rawCh != null && String(rawCh).trim() !== '') {
      change = parseNumericCell(rawCh)
    }

    if (data.tables && data.tables.length > 0) {
      for (const table of data.tables) {
        const parsed = parseIndexFromSingleTable(table)
        if (!parsed) continue
        if (
          (price == null || String(price).trim() === '') &&
          parsed.price != null &&
          String(parsed.price).trim() !== ''
        ) {
          price = parsed.price
        }
        if (
          (change == null || !Number.isFinite(change)) &&
          parsed.change != null &&
          Number.isFinite(parsed.change)
        ) {
          change = parsed.change
        }
        if (
          price != null &&
          String(price).trim() !== '' &&
          change != null &&
          Number.isFinite(change)
        ) {
          break
        }
      }
    }

    if (
      (price == null || String(price).trim() === '') &&
      (change == null || !Number.isFinite(change))
    ) {
      return null
    }
    return { price, change }
  } catch {
    return null
  }
}

/**
 * 从 mx-data 表格数据中提取个股行情
 * 与指数解析对齐：多行且含日期列时取最后一行（通常为最新）；涨跌幅列用 findIndexChangeColumn 兜底
 */
function parseStockQuote(data) {
  try {
    if (!data || !data.success || !data.tables || data.tables.length === 0) return null
    const table = data.tables[0]
    const names = table.fieldnames || table.fieldNames || []
    const rows = table.rows || []
    if (rows.length === 0) return null

    const dateColIdx = names.findIndex(f => /日期|时间|^date$/i.test(String(f)))
    const dataRow =
      dateColIdx >= 0 && rows.length > 1 ? rows[rows.length - 1] : rows[0]

    const nameIdx = names.findIndex(f => /名称|简称|股票/.test(String(f)))
    const priceIdx = names.findIndex(f =>
      /点位|最新点|收盘点|收盘价|最新价|现价|收盘|价格|报价|数值/.test(String(f))
    )
    const changeIdx = findIndexChangeColumn(names, dataRow)

    const rawPrice = priceIdx >= 0 ? cellAt(names, dataRow, priceIdx) : null
    const rawChange = changeIdx >= 0 ? cellAt(names, dataRow, changeIdx) : null
    const parsedChange = changeIdx >= 0 ? parseNumericCell(rawChange) : null

    if (
      (rawPrice != null && rawPrice !== '') ||
      (parsedChange != null && Number.isFinite(parsedChange))
    ) {
      return {
        name: nameIdx >= 0 ? cellAt(names, dataRow, nameIdx) : null,
        price: rawPrice != null && rawPrice !== '' ? rawPrice : null,
        change: parsedChange,
      }
    }

    // 长表：两列指标名→数值
    if (!Array.isArray(dataRow) && names.length === 2) {
      const long = parseIndexLongTable(names, rows)
      if (long && (long.price != null || long.change != null)) {
        const row0 = rows[0]
        return {
          name: nameIdx >= 0 && row0 && !Array.isArray(row0) ? cellAt(names, row0, nameIdx) : null,
          price: long.price,
          change: long.change != null ? long.change : null,
        }
      }
    }

    const longParsed = parseIndexLongTable(names, rows)
    if (longParsed && (longParsed.price != null || longParsed.change != null)) {
      const row0 = rows[0]
      return {
        name:
          nameIdx >= 0 && row0 && !Array.isArray(row0) ? cellAt(names, row0, nameIdx) : null,
        price: longParsed.price,
        change: longParsed.change != null ? longParsed.change : null,
      }
    }

    if (Array.isArray(dataRow)) {
      const pIdx = names.findIndex(f =>
        /最新价|现价|收盘|价格/.test(String(f))
      )
      const cIdx = findIndexChangeColumn(names, dataRow)
      return {
        name: nameIdx >= 0 ? dataRow[nameIdx] : null,
        price: pIdx >= 0 ? dataRow[pIdx] : null,
        change: cIdx >= 0 ? parseNumericCell(dataRow[cIdx]) : null,
      }
    }

    return null
  } catch {
    return null
  }
}

/** 自选列表 mx_zixuan 返回的涨跌幅字段可能是数字或带 % 的字符串 */
function parseWatchlistChangePct(raw) {
  if (raw == null || raw === '') return null
  const n = parseNumericCell(raw)
  return n != null && Number.isFinite(n) ? n : null
}

function qualityAlertTagType(severity) {
  if (severity === 'high') return 'danger'
  if (severity === 'medium') return 'warning'
  return 'info'
}

// =========================================================================
// 行情走势（日K / 分钟K）
// =========================================================================

/** 图表标的代码；为空表示无自选股，不请求接口 */
const chartCode = ref('')
const klineMode = ref('day')
const minutePeriod = ref('1')
const klineRows = ref([])
const klineLoading = ref(false)
/** 请求序号：切换标的/模式/周期时丢弃过期响应 */
let klineLoadSeq = 0

/** 当前标的名称+代码（无自选时回落到指数，仅用于展示） */
const chartTarget = computed(() => {
  if (!chartCode.value) return { name: '沪深300', code: '' }
  const hit = watchlist.value.find((item) => item.code === chartCode.value)
  return { name: hit?.name || chartCode.value, code: chartCode.value }
})

const chartTargetLabel = computed(() =>
  chartTarget.value.code
    ? `${chartTarget.value.name} ${chartTarget.value.code}`
    : chartTarget.value.name
)

const klineEmptyText = computed(() =>
  chartCode.value ? '暂无K线数据，请稍后重试' : '暂无可展示标的，请先添加自选股'
)

/** 解析数值（兼容千分位），非法返回 NaN，由调用方过滤 */
function parseKlineNumber(value) {
  const n = parseFloat(String(value ?? '').replace(/,/g, ''))
  return Number.isFinite(n) ? n : NaN
}

/** 宽表 rows 归一化为对象数组（rows 可能是数组或对象，列名以 fieldnames 为准） */
function normalizeKlineRows(table) {
  const names = table?.fieldnames || table?.fieldNames || []
  const rows = Array.isArray(table?.rows) ? table.rows : []
  if (!names.length) return rows.filter((r) => r && (r['日期'] || r['时间']))
  return rows
    .map((row) => {
      const dict = {}
      names.forEach((name, i) => {
        if (name != null) dict[name] = cellAt(names, row, i)
      })
      return dict
    })
    .filter((r) => r['日期'] || r['时间'])
}

/** 转换为 ECharts 需要的类目 / K 线 / 成交量数据 */
const klineChartData = computed(() => {
  const isDay = klineMode.value === 'day'
  const categories = []
  const candles = []
  const volumes = []
  for (const row of klineRows.value) {
    const label = String((isDay ? row['日期'] : row['时间']) ?? '')
    const open = parseKlineNumber(row['开盘'])
    const close = parseKlineNumber(row['收盘'])
    const low = parseKlineNumber(row['最低'])
    const high = parseKlineNumber(row['最高'])
    if (!label || [open, close, low, high].some((n) => Number.isNaN(n))) continue
    categories.push(label)
    // 源字段顺序为 开/收/高/低，candlestick 需要 [open, close, low, high]
    candles.push([open, close, low, high])
    const vol = parseKlineNumber(row['成交量'])
    volumes.push({
      value: Number.isNaN(vol) ? 0 : vol,
      itemStyle: { color: close >= open ? '#f6465d' : '#0ecb81' },
    })
  }
  return { categories, candles, volumes }
})

const hasKlineData = computed(() => klineChartData.value.candles.length > 0)

function formatKlineAxisLabel(value, isDay) {
  const s = String(value ?? '')
  return isDay ? s.slice(2) : s.slice(5, 16)
}

/** K 线主图：上蜡烛图 + 下成交量（双 grid 共享类目轴） */
function buildKlineOption() {
  const { categories, candles, volumes } = klineChartData.value
  const isDay = klineMode.value === 'day'
  return {
    animation: false,
    tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [
      { left: 8, right: 16, top: 12, height: '56%', containLabel: true },
      { left: 8, right: 16, top: '76%', height: '14%', containLabel: true },
    ],
    xAxis: [
      {
        type: 'category',
        data: categories,
        boundaryGap: true,
        splitLine: { show: false },
        axisLabel: {
          formatter: (value) => formatKlineAxisLabel(value, isDay),
        },
        min: 'dataMin',
        max: 'dataMax',
      },
      {
        type: 'category',
        gridIndex: 1,
        data: categories,
        boundaryGap: true,
        axisLabel: { show: false },
        axisTick: { show: false },
        axisLine: { show: false },
        splitLine: { show: false },
        min: 'dataMin',
        max: 'dataMax',
      },
    ],
    yAxis: [
      {
        scale: true,
        axisLabel: { formatter: (value) => Number(value).toFixed(2) },
        splitLine: { show: false },
      },
      {
        gridIndex: 1,
        scale: true,
        splitNumber: 2,
        axisLabel: { show: false },
        axisTick: { show: false },
        axisLine: { show: false },
        splitLine: { show: false },
      },
    ],
    dataZoom: [
      { type: 'inside', xAxisIndex: [0, 1], start: 60, end: 100 },
      { type: 'slider', xAxisIndex: [0, 1], bottom: 6, height: 16, start: 60, end: 100 },
    ],
    series: [
      {
        name: 'K线',
        type: 'candlestick',
        data: candles,
        itemStyle: {
          color: '#f6465d',
          color0: '#0ecb81',
          borderColor: '#f6465d',
          borderColor0: '#0ecb81',
        },
      },
      {
        name: '成交量',
        type: 'bar',
        xAxisIndex: 1,
        yAxisIndex: 1,
        data: volumes,
      },
    ],
  }
}

const klineOption = computed(() => buildKlineOption())

// =========================================================================
// 数据加载
// =========================================================================

/** 加载指数行情 */
async function loadIndices() {
  indexLoading.value = true
  try {
    // 一次请求拿全部指数，避免首屏多个并发请求各自触发一次远端加载
    const res = await api.get('/market/indices', {
      params: { names: INDEX_LIST.join(',') },
    })
    const items = res && res.code === 0 && res.data ? res.data.items || [] : []
    const byName = new Map(items.map((it) => [it.name, it]))
    indices.value = INDEX_LIST.map((name) => {
      const hit = byName.get(name)
      const rawPrice = hit ? hit.price : null
      return {
        name,
        price:
          rawPrice != null && String(rawPrice).trim() !== '' ? rawPrice : null,
        change: hit && Number.isFinite(hit.change) ? hit.change : null,
      }
    })
  } catch (e) {
    console.error('加载指数行情失败:', e)
  } finally {
    indexLoading.value = false
  }
}

/** 加载自选股列表 */
async function loadWatchlist() {
  watchlistLoading.value = true
  try {
    const res = await api.get('/watchlist/')
    if (res.code === 0 && res.data?.stocks) {
      watchlist.value = res.data.stocks.map(stock => {
        const zPrice =
          stock.price != null && String(stock.price).trim() !== '' ? stock.price : null
        const zChange = parseWatchlistChangePct(stock.change_pct)
        return {
          code: stock.code || stock.name,
          name: stock.name || stock.code || '--',
          price: zPrice ?? '--',
          change: zChange ?? '--',
        }
      })
      await loadQualityAlertsForWatchlist()
    } else {
      qualityAlerts.value = []
    }
  } catch (e) {
    console.error('加载自选股失败:', e)
    qualityAlerts.value = []
  } finally {
    watchlistLoading.value = false
  }
}

async function loadQualityAlertsForWatchlist() {
  const codes = watchlist.value.map((item) => item.code).filter(Boolean)
  if (!codes.length) {
    qualityAlerts.value = []
    return
  }
  try {
    const res = await api.get('/quality/alerts', {
      params: {
        stock_codes: codes.join(','),
        days: 7,
        limit: 8,
      },
    })
    qualityAlerts.value = res.code === 0 ? (res.data?.items || []) : []
  } catch {
    qualityAlerts.value = []
  }
}

/**
 * 加载 K 线数据：日K 走 /market/history，分钟线走 /market/minute。
 * 失败时置空，由模板显示空状态（数据源限流属预期情况，不抛出）。
 */
async function loadKlineData() {
  if (!chartCode.value) {
    klineRows.value = []
    klineLoading.value = false
    return
  }
  const mySeq = ++klineLoadSeq
  const code = chartCode.value
  klineLoading.value = true
  try {
    const res =
      klineMode.value === 'day'
        ? await api.get(`/market/history/${code}`, { params: { adjust: 'qfq' } })
        : await api.get(`/market/minute/${code}`, {
            params: { period: minutePeriod.value, days: 1 },
          })
    if (mySeq !== klineLoadSeq) return
    const data = res && res.code === 0 ? res.data : null
    klineRows.value = normalizeKlineRows(data?.tables?.[0])
  } catch (e) {
    if (mySeq === klineLoadSeq) klineRows.value = []
    console.warn('[仪表盘K线] 加载失败', e)
  } finally {
    if (mySeq === klineLoadSeq) klineLoading.value = false
  }
}

function handleKlineModeChange() {
  klineRows.value = []
  loadKlineData()
}

function handleMinutePeriodChange() {
  if (klineMode.value !== 'minute') return
  klineRows.value = []
  loadKlineData()
}

/** 自选列表刷新后同步标的：为空则清空，标的失效则回落到首只 */
watch(
  watchlist,
  (list) => {
    const codes = list.map((item) => item.code).filter(Boolean)
    if (!codes.length) {
      chartCode.value = ''
      return
    }
    if (!chartCode.value || !codes.includes(chartCode.value)) {
      chartCode.value = codes[0]
    }
  },
  { immediate: true }
)

/** 标的切换（含自动选中首只）后重新拉取 K 线 */
watch(chartCode, () => {
  klineRows.value = []
  loadKlineData()
})

/** 加载热点快讯 */
async function loadHotNews() {
  newsLoading.value = true
  try {
    const res = await api.get('/news/hot')
    if (res.code === 0 && res.data?.items) {
      // 只取前8条
      hotNews.value = res.data.items.slice(0, 8)
    }
  } catch (e) {
    console.error('加载热点快讯失败:', e)
  } finally {
    newsLoading.value = false
  }
}

/** 移除自选股 */
async function handleRemoveWatch(row) {
  try {
    await ElMessageBox.confirm(
      `确定要从自选股中移除 ${row.name}（${row.code}）吗？`,
      '移除确认',
      { confirmButtonText: '确定移除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }

  try {
    const res = await api.delete(`/watchlist/${row.code}`)
    if (res.code === 0) {
      ElMessage.success(`已移除 ${row.name}`)
      // 只有自选板块受影响：不重拉指数与热点快讯
      await refreshWatchlistOnly()
    } else {
      ElMessage.error(res.message || '移除失败')
    }
  } catch (e) {
    ElMessage.error('移除失败')
  }
}

// =========================================================================
// 生命周期
// =========================================================================

/**
 * 仪表盘三大板块并行请求：
 * - 指数卡片：内部已对 4 个指数并发 GET（Promise.all）
 * - 自选股：先拉列表再对多只股票并发询价（Promise.all）
 * - 热点快讯：单次 GET
 * 三者之间用 Promise.allSettled 同时发起，互不阻塞；任一失败不影响其它板块展示。
 */
async function loadDashboardParallel() {
  await Promise.allSettled([
    loadIndices(),
    loadWatchlist(),
    loadHotNews(),
  ])
}

/** 只刷新自选板块（含质量预警），不动指数与热点快讯 */
async function refreshWatchlistOnly() {
  await loadWatchlist()
  patchDashboardSnapshotWatchlist()
}

/**
 * 10 分钟内复用本地快照，不再请求后端（后端妙想链路亦有 TTL 缓存）。
 * KeepAlive 返回本页时通过 onActivated 再次命中快照。
 */
async function loadDashboardWithClientCache() {
  const snap = readDashboardSnapshot()
  if (snap && Date.now() - snap.ts < DASHBOARD_CACHE_TTL_MS) {
    applyDashboardSnapshot(snap)
    return
  }
  await loadDashboardParallel()
  writeDashboardSnapshot()
}

/**
 * 进入仪表盘时：
 * - 若其它页曾变更自选（localStorage 待刷新标记），快照仍在 TTL 内则只补拉自选，否则全量拉取；
 * - 无待刷新标记则沿用 TTL 内快照，减轻请求。
 */
async function hydrateDashboard() {
  const pendingWl = consumeWatchlistRefreshPending()
  if (pendingWl) {
    const snap = readDashboardSnapshot()
    if (snap && Date.now() - snap.ts < DASHBOARD_CACHE_TTL_MS) {
      applyDashboardSnapshot(snap)
      await refreshWatchlistOnly()
      return
    }
    await loadDashboardParallel()
    writeDashboardSnapshot()
    return
  }
  await loadDashboardWithClientCache()
}

/** 其他页加入自选后：只补拉自选板块（指数/快讯与自选无关，保持不动） */
function onWatchlistChangedExternally() {
  consumeWatchlistRefreshPending()
  refreshWatchlistOnly()
}

onMounted(() => {
  window.addEventListener(WATCHLIST_CHANGED_EVENT, onWatchlistChangedExternally)
  hydrateDashboard()
})

onActivated(() => {
  // 切回时强制全量拉取，跳过 10 分钟本地快照，保证接口重新加载
  clearDashboardSnapshot()
  consumeWatchlistRefreshPending()
  loadDashboardParallel().then(() => writeDashboardSnapshot())
})

onUnmounted(() => {
  window.removeEventListener(WATCHLIST_CHANGED_EVENT, onWatchlistChangedExternally)
})
</script>

<style scoped>
.dashboard-page {
  max-width: 1400px;
  margin: 0 auto;
}

.page-header {
  margin-bottom: 20px;
}
.page-header h2 {
  margin: 0 0 4px 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--text-main);
  line-height: 1.35;
}
.page-header .el-text {
  font-size: 13px;
  color: var(--text-muted);
}

/* 指数卡片行 */
.index-row {
  margin-bottom: 16px;
}

/* 行情走势卡片 */
.kline-card {
  margin-bottom: 16px;
}
.kline-card :deep(.el-card__body) {
  padding: 8px 18px 6px;
}
.kline-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.kline-select {
  width: 180px;
}
.kline-body {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 340px;
}
.kline-chart {
  width: 100%;
  height: 340px;
}

.index-card {
  position: relative;
  text-align: left;
  cursor: default;
  overflow: hidden;
  transition: transform 0.2s ease, box-shadow 0.2s ease;
}
.index-card:hover {
  transform: translateY(-3px);
}
.index-card::before {
  position: absolute;
  top: 0;
  left: 0;
  width: 4px;
  height: 100%;
  background: var(--brand);
  content: '';
}
.index-card :deep(.el-card__body) {
  padding: 20px 20px 18px;
}
.index-name {
  font-size: 13px;
  color: var(--text-muted);
  margin-bottom: 10px;
  letter-spacing: 0.02em;
}
.index-value {
  font-size: 30px;
  font-weight: 800;
  color: var(--text-main);
  margin-bottom: 10px;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.01em;
  line-height: 1.1;
}
/* 涨跌：币安式彩色胶囊徽标 */
.index-change {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 14px;
  font-weight: 700;
  padding: 3px 10px;
  border-radius: 999px;
  font-variant-numeric: tabular-nums;
}
.index-change.up {
  color: var(--success);
  background: var(--success-bg);
}
.index-change.down {
  color: var(--danger);
  background: var(--danger-bg);
}
.change-icon {
  font-size: 12px;
}
.change-unit {
  font-size: 12px;
  font-weight: 500;
}

/* 内容双栏：等高填满 */
.content-grid {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
  gap: 16px;
  align-items: stretch;
}

/* 卡片通用 */
.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.card-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-main);
}
.card-title-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
@media (min-width: 900px) {
  .card-title-row {
    flex-direction: row;
    align-items: baseline;
    gap: 10px;
  }
}

.watchlist-card,
.news-card {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 460px;
  transition: transform 0.2s ease, box-shadow 0.2s ease;
}
.watchlist-card:hover,
.news-card:hover {
  transform: translateY(-2px);
}

.quality-alert-strip {
  margin-bottom: 12px;
  padding: 12px;
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 8px;
}
.quality-alert-strip-title {
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-main);
}
.quality-alert-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 8px;
}
.quality-alert-item {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  font-size: 12px;
  color: var(--text-regular);
}
.quality-alert-stock {
  flex-shrink: 0;
  color: var(--text-main);
  font-variant-numeric: tabular-nums;
}
.quality-alert-message {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 行情颜色：表格涨跌幅胶囊 */
.text-up,
.text-down {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.text-up {
  color: var(--success);
  background: var(--success-bg);
}
.text-down {
  color: var(--danger);
  background: var(--danger-bg);
}

/* 热点快讯列表 */
.news-list {
  flex: 1;
  min-height: 0;
  padding-right: 4px;
  overflow-y: auto;
}
.news-item {
  padding: 12px 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}
.news-item:last-child {
  border-bottom: none;
}
.news-item:hover {
  background: var(--surface-muted);
  border-color: var(--line);
}
.news-title {
  font-size: 15px;
  color: var(--text-main);
  line-height: 1.5;
  margin-bottom: 6px;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.news-meta {
  display: flex;
  align-items: center;
  gap: 8px;
}
.news-date {
  font-size: 12px;
  color: var(--text-muted);
}

/* 表格点击样式 */
.el-table tbody tr {
  cursor: pointer;
}

.watchlist-card :deep(.el-card__body),
.news-card :deep(.el-card__body) {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  padding: 16px 18px 18px;
}

/* 自选股区域撑满卡片 */
.card-body-fill {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}

@media (max-width: 1024px) {
  .index-row :deep(.el-col) {
    max-width: 100%;
    flex: 0 0 100%;
    margin-bottom: 12px;
  }

  .content-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .watchlist-card,
  .news-card {
    min-height: 0;
  }
}
</style>
