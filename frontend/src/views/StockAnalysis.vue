<template>
  <div class="analysis-page">
    <!-- 搜索栏（无股票代码时显示） -->
    <div v-if="!stockCode" class="search-section">
      <h2>股票分析</h2>
      <el-text type="info" style="display:block; margin-bottom:20px;">
        支持 A股（600519 / 贵州茅台）、港股（00700）、美股（AAPL）；A股支持名称搜索，确认标的后再进入分析
      </el-text>
      <div class="search-row">
        <el-select v-model="marketChoice" class="market-select" size="large">
          <el-option label="自动识别" value="auto" />
          <el-option label="A股" value="cn" />
          <el-option label="港股" value="hk" />
          <el-option label="美股" value="us" />
        </el-select>
        <el-input
          v-model="searchInput"
          placeholder="代码或名称：600519 / 贵州茅台 / 00700 / AAPL"
          class="search-input"
          size="large"
          clearable
          @keyup.enter="handleSearch"
        >
          <template #append>
            <el-button type="primary" :loading="searchLoading" @click="handleSearch">查询</el-button>
          </template>
        </el-input>
      </div>

      <!-- 名称搜索联想：A股支持名称，港股/美股只支持代码 -->
      <div v-if="searchResults.length" class="search-results">
        <div
          v-for="item in searchResults"
          :key="item.storage_code"
          class="search-result"
          @click="pickSearchResult(item)"
        >
          <el-tag size="small" type="info">{{ marketLabelOf(item.market) }}</el-tag>
          <span class="result-code">{{ item.code }}</span>
          <span class="result-name">{{ item.name || '—' }}</span>
        </div>
      </div>

      <!-- 跳转前确认：避免输入即跳页，先展示解析结果 -->
      <div v-if="pendingStock" class="confirm-card">
        <div class="confirm-text">
          即将分析
          <el-tag size="small" type="info" class="confirm-market">{{ pendingStock.marketLabel }}</el-tag>
          <strong class="confirm-code">{{ pendingStock.displayCode }}</strong>
          <span v-if="pendingStock.name" class="confirm-name">{{ pendingStock.name }}</span>
        </div>
        <div class="confirm-actions">
          <el-button size="small" @click="cancelSearch">取消</el-button>
          <el-button size="small" type="primary" @click="confirmSearch">确认分析</el-button>
        </div>
      </div>

      <div class="stock-examples">
        <span class="example-label">热门股票：</span>
        <span v-for="s in hotStocks" :key="s.code" class="hot-stock-wrap">
          <el-tag
            class="example-tag"
            type="info"
            @click="selectStock(s.code)"
          >
            {{ s.name }}（{{ s.code }}）
          </el-tag>
          <el-button
            type="warning"
            link
            size="small"
            class="hot-add-wl"
            :loading="quickWlLoading === s.code"
            @click.stop="handleQuickAddWatchlist(s.code)"
          >
            <el-icon><Star /></el-icon>
          </el-button>
        </span>
      </div>
    </div>

    <!-- 分析内容（有股票代码时显示） -->
    <div v-if="stockCode" class="stock-layout">
      <!-- 左侧毛玻璃导航：贴住浏览器左边，切换分析维度 -->
      <nav class="tab-rail" aria-label="分析维度">
        <button
          v-for="tab in analysisTabs"
          :key="tab.name"
          type="button"
          class="rail-item"
          :class="{ 'is-active': activeTab === tab.name }"
          @click="activeTab = tab.name"
        >
          {{ tab.label }}
        </button>
      </nav>

      <el-card shadow="never" class="stock-main-card">
        <!-- 股票头部信息 -->
        <div class="stock-header">
          <div class="header-info">
            <h2>{{ stockName }} <span class="stock-code">{{ stockCode }}</span></h2>
            <el-text type="info" v-if="profileData.company_name">
              {{ profileData.company_name }}
            </el-text>
          </div>
          <!-- `--` 等为「暂无数据」占位，不是股票名称；名称在左侧标题 -->
          <div class="header-quote" v-if="showHeaderQuote">
            <div class="quote-metric">
              <span class="quote-label">现价</span>
              <span class="quote-price">{{ quoteData.price }}</span>
            </div>
            <div class="quote-metric" v-if="quoteChangeDisplay.text">
              <span class="quote-label">涨跌幅</span>
              <span :class="['quote-change', quoteChangeDisplay.cls]">
                {{ quoteChangeDisplay.text }}
              </span>
            </div>
          </div>
          <el-text v-else-if="stockCode && !quoteLoading" type="info" size="small">
            暂无实时行情
          </el-text>
          <div class="header-actions">
            <el-button
              type="warning"
              plain
              :loading="watchlistBtnLoading"
              @click="handleAddCurrentToWatchlist"
            >
              <el-icon><Star /></el-icon>
              加自选
            </el-button>
            <el-button plain @click="goChat">
              <el-icon><ChatDotRound /></el-icon>
              对话
            </el-button>
            <el-button @click="stockCode = ''; searchInput = ''">更换股票</el-button>
          </div>
        </div>
        <!-- 行情明细：与页头同卡，只有「行情图表」维度才展示 -->
        <el-descriptions
          v-if="quoteData.raw && activeTab === 'chart'"
          :column="4"
          border
          class="quote-detail"
        >
          <el-descriptions-item
            v-for="(val, key) in quoteExtracted"
            :key="key"
            :label="key"
          >
            {{ val }}
          </el-descriptions-item>
        </el-descriptions>
        <!-- 各维度内容：左侧导航在卡片外，隐藏 el-tabs 自带头部 -->
        <el-tabs v-model="activeTab" class="analysis-tabs">
          <!-- lazy：仅首次进入该标签时才挂载内容，避免未选中的标签（如巴菲特）里的大按钮出现在布局最上方 -->
          <!-- Tab 1: 行情图表（优先加载，与头部报价同源） -->
          <el-tab-pane label="行情图表" name="chart" lazy>
            <div v-loading="quoteLoading" class="chart-tab-body">
              <div class="kline-toolbar">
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
              <div v-loading="klineLoading" class="chart-container">
                <v-chart
                  ref="klineChartRef"
                  v-if="hasChartData"
                  :option="chartOption"
                  autoresize
                  class="chart-fill"
                />
                <el-empty v-else description="暂无K线数据（数据源可能限流），稍后重试" />
              </div>
              <!-- 技术指标副图：MACD / KDJ / RSI 可切换 -->
              <el-card shadow="hover" class="indicator-card">
                <template #header>
                  <div class="indicator-header">
                    <el-radio-group v-model="indicatorTab" size="small">
                      <el-radio-button label="macd">MACD</el-radio-button>
                      <el-radio-button label="kdj">KDJ</el-radio-button>
                      <el-radio-button label="rsi">RSI</el-radio-button>
                    </el-radio-group>
                    <span class="indicator-hint">{{ indicatorHint }}</span>
                  </div>
                </template>
                <div v-loading="indicatorLoading" class="indicator-chart">
                  <v-chart
                    v-if="indicatorRows.length"
                    :key="indicatorTab"
                    :option="indicatorOption"
                    autoresize
                    class="chart-fill indicator-fill"
                  />
                  <el-empty v-else description="暂无技术指标数据" :image-size="60" />
                </div>
              </el-card>
            </div>
          </el-tab-pane>

          <!-- Tab 2: 财务数据 -->
          <el-tab-pane label="财务数据" name="financial" lazy>
            <div v-loading="finLoading">
              <!-- 财务指标卡片 -->
              <el-row :gutter="16" v-if="finData.length > 0">
                <el-col :span="6" v-for="item in finData" :key="item.label">
                  <el-card shadow="hover" class="fin-card">
                    <div class="fin-label">{{ item.label }}</div>
                    <div class="fin-value">{{ item.value }}</div>
                  </el-card>
                </el-col>
              </el-row>
              <el-empty v-else-if="!finLoading" description="暂无财务数据" :image-size="60" />

              <!-- 公司概况：宽表字段用描述列表网格展示，长文案占满一行 -->
              <el-card shadow="hover" class="profile-card" v-if="profileData.entries?.length">
                <template #header><span class="card-title">公司概况</span></template>
                <el-descriptions
                  :column="2"
                  border
                  size="small"
                  class="profile-desc"
                >
                  <el-descriptions-item
                    v-for="(row, idx) in profileData.entries"
                    :key="idx"
                    :label="row.label"
                    :span="row.span"
                  >
                    <span class="profile-value">{{ row.value }}</span>
                  </el-descriptions-item>
                </el-descriptions>
              </el-card>

              <!-- 十大股东 -->
              <el-card shadow="hover" class="holders-card" v-if="holdersData.length > 0">
                <template #header><span class="card-title">十大股东</span></template>
                <el-table
                  :data="holdersData"
                  stripe
                  border
                  size="small"
                  class="holders-table"
                  style="width: 100%"
                >
                  <el-table-column
                    prop="name"
                    label="股东名称"
                    min-width="200"
                    show-overflow-tooltip
                  />
                  <el-table-column
                    v-if="holdersShowRatioColumn"
                    prop="ratio"
                    label="持股比例"
                    width="120"
                    align="right"
                  />
                  <el-table-column
                    v-if="holdersShowSharesColumn"
                    prop="shares"
                    label="持股数量"
                    min-width="140"
                    align="right"
                  />
                </el-table>
              </el-card>
            </div>
          </el-tab-pane>

          <!-- Tab 3: AI舆情分析 -->
          <el-tab-pane label="AI舆情分析" name="sentiment" lazy>
            <AIAnalysisPanel
              :stockCode="stockCode"
              :stockName="stockName"
              apiEndpoint="/agent/sentiment/stream"
              historyType="sentiment"
              buttonLabel="AI舆情分析"
              buttonType="warning"
              buttonIcon="ChatLineSquare"
              description="点击按钮，AI将自动搜索最新资讯并分析市场舆情，结果以流式输出"
            />
          </el-tab-pane>

          <!-- Tab 4: AI数据分析 -->
          <el-tab-pane label="AI数据分析" name="data_analysis" lazy>
            <AIAnalysisPanel
              :stockCode="stockCode"
              :stockName="stockName"
              apiEndpoint="/agent/data-analysis/stream"
              historyType="data_analysis"
              buttonLabel="AI数据分析"
              buttonType="primary"
              buttonIcon="TrendCharts"
              description="点击按钮，AI将自动查询行情、财务数据并进行分析，结果以流式输出"
            />
          </el-tab-pane>

          <!-- Tab 5: 巴菲特评估 -->
          <el-tab-pane label="巴菲特评估" name="buffett" lazy>
            <div class="buffett-section">
              <div class="buffett-generate" v-if="!buffettStreaming && !buffettAiMarkdown.trim()">
                <el-empty description="点击下方按钮开始巴菲特式价值投资评估" :image-size="72">
                  <el-button
                    type="danger"
                    size="large"
                    :loading="buffettStreaming"
                    @click="runBuffettAiReportStream"
                  >
                    <el-icon><MagicStick /></el-icon> 生成巴菲特评估报告
                  </el-button>
                </el-empty>
              </div>

              <div v-if="buffettStreaming && buffettStreamRaw" class="buffett-stream-wrap">
                <div class="buffett-stream-label">正在生成（实时预览）</div>
                <div class="buffett-stream-body buffett-template-body" v-html="buffettStreamHtml" />
              </div>

              <div v-if="buffettStreaming && !buffettStreamRaw" class="buffett-stream-wait">
                <el-icon class="is-loading" :size="28"><Loading /></el-icon>
                <span>正在准备数据并连接模型...</span>
              </div>

              <div v-if="buffettAiMarkdown.trim() && !buffettStreaming" class="buffett-ai-wrap">
                <div class="buffett-ai-header">
                  <h3 class="buffett-title">巴菲特价值投资评估报告</h3>
                  <div class="buffett-ai-header-actions">
                    <el-button size="small" @click="runBuffettAiReportStream" :loading="buffettStreaming">重新生成</el-button>
                    <el-button size="small" type="primary" plain @click="downloadBuffettReport"><el-icon><Download /></el-icon>下载报告</el-button>
                    <el-button text type="danger" @click="clearBuffettAiReport">清除</el-button>
                  </div>
                </div>
                <div class="buffett-template-body buffett-ai-body" v-html="buffettAiReportHtml" />
              </div>

              <el-alert v-if="buffettAiError && !buffettStreaming" type="warning" :closable="false" show-icon :title="buffettAiError" class="buffett-error-alert" />

              <div style="margin-top: 12px; text-align: right;">
                <el-button size="small" @click="historyVisibleBuffett = true"><el-icon><Clock /></el-icon>历史记录</el-button>
              </div>
              <HistoryDrawer v-model:visible="historyVisibleBuffett" type="buffett" />
            </div>
          </el-tab-pane>

          <!-- Tab 6: 深度报告（数据驱动的模板化研报，与巴菲特 AI 定性分析互补） -->
          <el-tab-pane label="深度报告" name="report" lazy>
            <div class="report-section">
              <!-- 未生成：生成入口 + 最近任务 -->
              <div v-if="!reportJob || (!reportJobStreaming && reportJob.status !== 'succeeded')" class="report-empty">
                <el-empty :description="reportEmptyText" :image-size="72">
                  <el-button type="primary" size="large" :loading="reportJobStreaming" @click="createReportJob">
                    <el-icon><DataAnalysis /></el-icon> 生成深度报告
                  </el-button>
                </el-empty>
              </div>

              <!-- 进行中：阶段进度 -->
              <div v-if="reportJob && (reportJobStreaming || ['pending', 'collecting', 'analyzing', 'rendering'].includes(reportJob.status))" class="report-progress-wrap">
                <div class="report-progress-head">
                  <span>正在生成：{{ reportJob.stock_code }}</span>
                  <el-tag size="small">{{ reportStatusText }}</el-tag>
                </div>
                <el-progress :percentage="reportJob.progress || 0" :stroke-width="14" striped striped-flow />
                <div class="report-progress-stage">{{ reportJob.stage || '' }}</div>
              </div>

              <!-- 失败提示 -->
              <el-alert
                v-if="reportJob && reportJob.status === 'failed'"
                type="warning"
                :closable="false"
                show-icon
                :title="`报告生成失败：${reportJob.error_message || '未知原因'}`"
                class="report-error-alert"
              />

              <!-- 完成：iframe 预览 + 下载 -->
              <div v-if="reportJob && reportJob.status === 'succeeded' && reportJob.html_path" class="report-done-wrap">
                <div class="report-done-header">
                  <div>
                    <span class="report-done-title">数据时点 {{ reportJob.as_of }}</span>
                    <el-tag size="small" type="success" style="margin-left: 8px;">生成完成</el-tag>
                  </div>
                  <div>
                    <el-button size="small" :loading="reportJobStreaming" @click="createReportJob">重新生成</el-button>
                    <el-button size="small" type="primary" plain @click="openReportInNewTab">
                      <el-icon><Document /></el-icon> 新窗口打开
                    </el-button>
                  </div>
                </div>
                <iframe
                  :src="reportJob.html_path"
                  class="report-preview-frame"
                  :title="`深度报告预览 ${reportJob.stock_code}`"
                ></iframe>
              </div>
            </div>
          </el-tab-pane>

        </el-tabs>

        <!-- 数据质量问题只在分析类维度展示：固定在卡片底部，不改变卡片与竖栏高度 -->
        <div
          v-if="qualityIssues.length && ['sentiment', 'data_analysis'].includes(activeTab)"
          class="quality-issues-panel"
        >
          <div class="quality-issues-header">
            <div>
              <div class="quality-issues-title">最近数据质量问题</div>
              <div class="quality-issues-subtitle">{{ stockCode }} · 最近 7 天</div>
            </div>
            <el-button
              size="small"
              text
              :loading="qualityIssuesLoading"
              @click="loadQualityIssues(analysisLoadSeq)"
            >
              刷新
            </el-button>
          </div>
          <div class="quality-issues-list">
            <div
              v-for="item in qualityIssues"
              :key="item.id || `${item.data_type}-${item.created_at}`"
              class="quality-issue-item"
            >
              <div class="quality-issue-main">
                <el-tag :type="qualityStatusTagType(item.status)" size="small">
                  {{ qualityStatusLabel(item.status) }}
                </el-tag>
                <span class="quality-issue-type">{{ qualityDataTypeLabel(item.data_type) }}</span>
                <span class="quality-issue-score">{{ Number(item.quality_score || 0) }} 分</span>
              </div>
              <div class="quality-issue-desc">{{ qualityIssueDescription(item) }}</div>
              <div class="quality-issue-meta">
                {{ item.source || 'unknown' }} · {{ formatQualityIssueTime(item.created_at) }}
              </div>
            </div>
          </div>
        </div>
      </el-card>
    </div>
  </div>
</template>

<script>
export default { name: 'StockAnalysis' }
</script>

<script setup>
/**
 * 股票分析页面
 *
 * 提供个股深度分析功能：行情图表、财务数据、舆情分析、AI分析报告。
 * 路由参数 :code 可选，未指定时显示搜索框。
 */
import { ref, computed, watch, onMounted, onActivated, onBeforeUnmount, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Star, MagicStick, Download, ChatDotRound, DataAnalysis, Document } from '@element-plus/icons-vue'
import api, { fetchWithRetry } from '@/api'
import AIAnalysisPanel from '@/components/AIAnalysisPanel.vue'
import HistoryDrawer from '@/components/HistoryDrawer.vue'
import { addStockToWatchlist } from '@/utils/watchlist'
import { renderMarkdown } from '@/utils/markdown'

// =========================================================================
// ECharts 注册（K线图所需组件）
// =========================================================================
import VChart from 'vue-echarts'
import { use } from 'echarts/core'
import { LineChart, BarChart, CandlestickChart } from 'echarts/charts'
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
  TitleComponent,
  MarkLineComponent,
  DataZoomComponent,
  ToolboxComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import * as echarts from 'echarts/core'

use([
  CanvasRenderer,
  LineChart,
  BarChart,
  CandlestickChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  TitleComponent,
  ToolboxComponent,
  MarkLineComponent,
  DataZoomComponent,
])

// =========================================================================
// 路由
// =========================================================================
const route = useRoute()
const router = useRouter()

// 热门股票快捷入口
const hotStocks = [
  { name: '贵州茅台', code: '600519' },
  { name: '比亚迪', code: '002594' },
  { name: '宁德时代', code: '300750' },
  { name: '招商银行', code: '600036' },
  { name: '中国平安', code: '601318' },
  { name: '腾讯控股', code: 'hk00700' },
  { name: '苹果', code: 'usAAPL' },
]

// =========================================================================
// 响应式状态
// =========================================================================
const searchInput = ref('')
/** 搜索市场：auto 自动识别 / cn / hk / us */
const marketChoice = ref('auto')
/** 待确认标的：确认后才跳转分析页 */
const pendingStock = ref(null)
/** 名称搜索联想列表 */
const searchResults = ref([])
const searchLoading = ref(false)
const stockCode = ref('')
const stockName = ref('')
/** 仅行情与图表区域 loading（与财务/舆情异步） */
const quoteLoading = ref(false)
const activeTab = ref('chart')

/** 左侧导航项：name 与下方 el-tab-pane 一一对应（对话已独立为页头跳转按钮） */
const analysisTabs = [
  { name: 'chart', label: '行情图表' },
  { name: 'financial', label: '财务数据' },
  { name: 'sentiment', label: 'AI舆情分析' },
  { name: 'data_analysis', label: 'AI数据分析' },
  { name: 'buffett', label: '巴菲特评估' },
  { name: 'report', label: '深度报告' },
]

/** 携带当前标的跳转通用聊天，聊天页据此展示并绑定该股票 */
function goChat() {
  router.push({
    path: '/chat',
    query: { code: stockCode.value, name: stockName.value },
  })
}

// 行情数据
const quoteData = ref({ price: null, change: null, raw: null })
const quoteExtracted = ref({})
const qualityIssues = ref([])
const qualityIssuesLoading = ref(false)

// K 线图表：day=日K，minute=分钟线
const klineMode = ref('day')
const minutePeriod = ref('1')
const klineRows = ref([])
const klineLoading = ref(false)

// 技术指标副图：indicatorTab=macd/kdj/rsi，indicatorRows 来自 /market/indicators
const indicatorTab = ref('macd')
const indicatorRows = ref([])
const indicatorKlines = ref([])
const indicatorLoading = ref(false)

// 财务数据
const finData = ref([])
const finLoading = ref(false)
const profileData = ref({})
const holdersData = ref([])

/** 十大股东单元格是否为有效数据（无数据则不展示整列，避免出现满屏「--」） */
function holderMetricCellHasData(val) {
  if (val == null) return false
  const s = String(val).trim()
  if (!s || s === '--' || s === '—' || s === '-' || s === '暂无') return false
  return true
}

// 主图与副图 ref：用于 echarts.connect 联动缩放/平移
const klineChartRef = ref(null)
const indicatorChartRef = ref(null)

/** 两图联动：任一图滚轮缩放/拖动，另一图同步 */
function connectCharts() {
  const a = klineChartRef.value
  const b = indicatorChartRef.value
  if (!a || !b) return
  echarts.connect([a.chart, b.chart])
}

// 指标 tab 切换（:key 重建实例）后重新建立联动
watch(indicatorTab, () => nextTick(connectCharts))

const holdersShowRatioColumn = computed(() =>
  holdersData.value.some((r) => holderMetricCellHasData(r.ratio)),
)
const holdersShowSharesColumn = computed(() =>
  holdersData.value.some((r) => holderMetricCellHasData(r.shares)),
)

// 巴菲特评估：NDJSON 流式 POST /buffett/report/generate-ai/stream
const buffettStreaming = ref(false)
const buffettStreamRaw = ref('')
const buffettAiMarkdown = ref('')
const buffettAiError = ref('')
const historyVisibleBuffett = ref(false)

/** 巴菲特报告最终态：与其它流式输出共用同一 markdown 渲染管线 */
const buffettAiReportHtml = computed(() => renderMarkdown(buffettAiMarkdown.value || ''))

/** 流式增量内容即时渲染，末尾保留闪烁光标 */
const buffettStreamHtml = computed(() => {
  const html = renderMarkdown(buffettStreamRaw.value)
  return html ? `${html}<span class="buffett-stream-caret">\u258D</span>` : ''
})

const watchlistBtnLoading = ref(false)
/** 搜索页热门股旁「加自选」按钮 loading */
const quickWlLoading = ref('')

/** 名称列：行情表里常见「证券简称」等；若无则用热门股列表兜底（避免标题只剩代码） */
function pickStockNameFromDict(dict, code) {
  const skipKey = /代码|编号|类别|交易所|^市场|类型/
  for (const [k, v] of Object.entries(dict)) {
    if (skipKey.test(k)) continue
    if (!/名称|简称/.test(k)) continue
    const s = String(v ?? '').trim()
    if (s && s !== '--' && s !== '—') return s
  }
  const hit = hotStocks.find((s) => s.code === code)
  return hit?.name ?? ''
}

function isPlaceholderQuote(val) {
  if (val == null || val === '') return true
  const s = String(val).trim()
  return s === '--' || s === '—' || s === '-' || s === '暂无'
}

/** 头部报价区：有真实价格时才展示，避免大号 `--` 被误认为名称 */
const showHeaderQuote = computed(() => !isPlaceholderQuote(quoteData.value.price))

function parseChangeForDisplay(val) {
  if (isPlaceholderQuote(val)) return { text: '', cls: '', num: null }
  const raw = String(val).trim()
  const n = parseFloat(raw.replace(/[%％]/g, ''))
  if (!Number.isFinite(n)) return { text: '', cls: '', num: null }
  const hasPct = /%|％/.test(raw)
  const text = hasPct
    ? `${n >= 0 ? '+' : ''}${raw.replace(/^\+/, '')}`
    : `${n >= 0 ? '+' : ''}${n}%`
  return { text, cls: n >= 0 ? 'up' : 'down', num: n }
}

const quoteChangeDisplay = computed(() => {
  const { text, cls } = parseChangeForDisplay(quoteData.value.change)
  return { text, cls }
})

function qualityStatusLabel(status) {
  const labels = {
    usable: '可用',
    degraded: '降级',
    unusable: '不可用',
  }
  return labels[status] || status || '未知'
}

function qualityStatusTagType(status) {
  if (status === 'unusable') return 'danger'
  if (status === 'degraded') return 'warning'
  return 'success'
}

function qualityDataTypeLabel(dataType) {
  const labels = {
    quote: '行情',
    financial: '财务',
    profile: '概况',
    holders: '股东',
    sentiment: '舆情',
    news: '资讯',
    cache: '缓存',
    index: '指数',
    sector: '板块',
  }
  return labels[dataType] || dataType || '数据'
}

function qualityIssueDescription(item) {
  const warnings = Array.isArray(item?.warnings) ? item.warnings.filter(Boolean) : []
  if (warnings.length) return warnings.slice(0, 2).join('；')
  const codes = Array.isArray(item?.issue_codes) ? item.issue_codes.filter(Boolean) : []
  if (codes.length) return codes.slice(0, 3).join(' / ')
  return '该数据存在质量问题，请谨慎参考。'
}

function formatQualityIssueTime(value) {
  if (!value) return '时间未知'
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return value
  return d.toLocaleString()
}

// =========================================================================
// ECharts 图表配置（日K / 分钟K 蜡烛图 + 成交量；无 K 线数据时回退当日五价快照）
// =========================================================================
/** 从行情宽表按候选列名取第一个可解析数值（兼容千分位） */
function pickQuoteNumber(extracted, keys) {
  for (const k of keys) {
    const raw = extracted[k]
    if (raw == null || raw === '') continue
    const n = parseFloat(String(raw).replace(/,/g, ''))
    if (Number.isFinite(n) && n > 0) return n
  }
  return null
}

/** 五价完全相同时拉开 Y 轴，避免 ECharts 画成「一条看不见的线」 */
function chartYAxisBoundsFromSeries(data) {
  const nums = data.map(Number).filter((n) => Number.isFinite(n) && n > 0)
  if (nums.length === 0) return {}
  const minV = Math.min(...nums)
  const maxV = Math.max(...nums)
  if (minV === maxV) {
    const pad = Math.max(minV * 0.0015, 0.01)
    return { min: minV - pad, max: maxV + pad }
  }
  const span = maxV - minV
  const margin = Math.max(span * 0.12, 0.01)
  return { min: minV - margin, max: maxV + margin }
}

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

/** 将 klineRows 转换为 ECharts 需要的类目 / K 线 / 成交量数据 */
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
    // akshare 字段顺序为 开/收/高/低，candlestick 需要 [open, close, low, high]
    candles.push([open, close, low, high])
    const vol = parseKlineNumber(row['成交量'])
    volumes.push({
      value: Number.isNaN(vol) ? 0 : vol,
      itemStyle: { color: close >= open ? '#f6465d' : '#0ecb81' },
    })
  }
  return { categories, candles, volumes }
})

const hasQuoteSnapshot = computed(() => quotePriceArray.value.some((v) => Number(v) > 0))
const hasChartData = computed(
  () => klineChartData.value.candles.length > 0 || hasQuoteSnapshot.value,
)

function formatKlineAxisLabel(value, isDay) {
  const s = String(value ?? '')
  return isDay ? s.slice(2) : s.slice(5, 16)
}

/** K 线主图：上蜡烛图 + 下成交量（双 grid 共享类目轴） */
/**
 * 主图叠加：MA5 / MA10 / MA20 与 BOLL 上中下轨。
 * 主图与指标同源同长度（日K 走 /market/indicators?days=30，分钟走 /market/minute），
 * 这里仍按日期对齐并给缺失值 null，切周期时不会错位。
 */
function buildOverlaySeries(categories) {
  const rows = indicatorRows.value
  if (!Array.isArray(rows) || rows.length === 0) return []

  const byDate = new Map(rows.map((row) => [String(row['日期'] ?? ''), row]))
  const pick = (field) =>
    categories.map((day) => {
      const row = byDate.get(String(day))
      const value = row ? row[field] : null
      return Number.isFinite(value) ? value : null
    })

  const line = (name, field, color, lineStyle) => ({
    name,
    type: 'line',
    data: pick(field),
    smooth: true,
    showSymbol: false,
    lineStyle: lineStyle || { width: 1, color },
    itemStyle: { color },
    z: 3,
  })

  return [
    line('MA5', 'ma5', '#f0b90b'),
    line('MA10', 'ma10', '#2f9bf0'),
    line('MA20', 'ma20', '#b06bf0'),
    line('BOLL上轨', 'boll_up', '#8b949e', { width: 1, color: '#8b949e', type: 'dashed' }),
    line('BOLL中轨', 'boll_mid', '#5a6672', { width: 1, color: '#5a6672', type: 'dotted' }),
    line('BOLL下轨', 'boll_low', '#8b949e', { width: 1, color: '#8b949e', type: 'dashed' }),
  ]
}


function buildKlineOption() {
  const { categories, candles, volumes } = klineChartData.value
  const isDay = klineMode.value === 'day'
  const mainLabel = isDay ? '日K' : `${minutePeriod.value}分钟`
  return {
    animation: false,
    tooltip: { trigger: 'axis', axisPointer: { type: 'cross' }, confine: true },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    title: {
      text: `${stockName.value || stockCode.value} ${mainLabel}K线`,
      subtext: isDay ? '前复权（qfq）' : '近 5 个交易日',
      left: 'center',
      subtextStyle: { fontSize: 11, color: '#8b949e' },
    },
    toolbox: {
      feature: {
        restore: {},
        saveAsImage: {},
      },
    },
    // 图表不拦截滚轮（滚轮留给页面滚动），仅保留底部滑条拖动查看数据
    dataZoom: [
      {
        type: 'inside',
        xAxisIndex: [0, 1],
        zoomOnMouseWheel: false,
        moveOnMouseWheel: false,
        start: klineChartData.value.candles.length > 20 ? 40 : 0,
        end: 100,
      },
      {
        type: 'slider',
        xAxisIndex: [0, 1],
        start: klineChartData.value.candles.length > 20 ? 40 : 0,
        end: 100,
        bottom: 4,
        height: 16,
      },
    ],
    grid: [
      { left: 8, right: 16, top: 56, height: '48%', containLabel: true },
      { left: 8, right: 16, top: '68%', height: '14%', containLabel: true },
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
      // 均线与布林带（仅日K；分钟模式不叠加）
      ...buildOverlaySeries(categories),
    ],
  }
}

/** 回退配置：当日五价快照折线（K 线请求失败时不让图表全空） */
function buildQuoteSnapshotOption() {
  const seriesData = quotePriceArray.value
  const yBounds = chartYAxisBoundsFromSeries(seriesData)
  return {
    tooltip: { trigger: 'axis', confine: true },
    grid: { left: 8, right: 16, top: 56, bottom: 40, containLabel: true },
    title: {
      text: stockCode.value ? `${stockName.value || stockCode.value} 当日价位快照` : '',
      subtext: 'K 线数据不可用，展示开盘/高/低/收/昨收截面数据',
      left: 'center',
      subtextStyle: { fontSize: 11, color: '#8b949e' },
    },
    toolbox: {
      feature: {
        restore: {},
        saveAsImage: {},
      },
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: ['开盘', '最高', '最低', '收盘', '昨收'],
    },
    yAxis: {
      type: 'value',
      scale: true,
      ...yBounds,
    },
    series: [
      {
        name: '价格',
        type: 'line',
        data: seriesData,
        markLine: {
          silent: true,
          data: [{ type: 'average', name: '五价均值' }],
        },
        itemStyle: { color: '#f0b90b' },
        areaStyle: {
          color: {
            type: 'linear',
            x: 0,
            y: 0,
            x2: 0,
            y2: 1,
            colorStops: [
              { offset: 0, color: 'rgba(240,185,11,0.3)' },
              { offset: 1, color: 'rgba(240,185,11,0.02)' },
            ],
          },
        },
      },
    ],
  }
}

/** 无任何可用数据时的安全空配置 */
function buildEmptyChartOption() {
  return {
    title: {
      text: stockCode.value ? `${stockName.value || stockCode.value} 暂无K线数据` : '',
      subtext: '数据源可能限流，稍后重试',
      left: 'center',
      subtextStyle: { fontSize: 11, color: '#8b949e' },
    },
    xAxis: { type: 'category', data: [] },
    yAxis: { type: 'value' },
    series: [],
  }
}

const chartOption = computed(() => {
  if (klineChartData.value.candles.length > 0) return buildKlineOption()
  if (hasQuoteSnapshot.value) return buildQuoteSnapshotOption()
  return buildEmptyChartOption()
})

// =========================================================================
// 技术指标副图（MACD / KDJ / RSI）
// =========================================================================

/** 指标数值转 number：null/NaN 统一返回 null，让 ECharts 断线而不是画成 0 */
function toIndicatorNumber(value) {
  if (value == null || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

/** 横轴类目取 indicators 的日期，与 klines 一一对应 */
const indicatorCategories = computed(() =>
  indicatorRows.value.map((row) => String(row['日期'] ?? '')),
)

/** 轴标签只显示 MM-DD，完整日期留给 tooltip */
function formatIndicatorAxisLabel(value) {
  const s = String(value ?? '')
  // 日线只显示 MM-DD；分钟线时间段集中在同一天，必须显示 HH:MM 才能区分
  if (klineMode.value !== 'day') {
    const match = s.match(/(\d{2}:\d{2})/)
    if (match) return match[1]
  }
  return s.length >= 10 ? s.slice(5) : s
}

const indicatorHint = computed(() => {
  const n = indicatorRows.value.length
  const scope =
    klineMode.value === 'day' ? '日线（前复权）' : `${minutePeriod.value} 分钟`
  return n ? `近 ${n} 根 · ${scope}` : scope
})

/** 单条指标折线：无数据点保持 null，避免误连成 0 */
function buildIndicatorLine(name, key) {
  return {
    name,
    type: 'line',
    showSymbol: false,
    connectNulls: false,
    lineStyle: { width: 1.2 },
    data: indicatorRows.value.map((row) => toIndicatorNumber(row[key])),
  }
}

const indicatorOption = computed(() => {
  const base = {
    // 副图不拦截滚轮（与主图一致，滚轮留给页面滚动）
    dataZoom: [{ type: 'inside', xAxisIndex: 0, zoomOnMouseWheel: false, moveOnMouseWheel: false }],
    grid: { left: 8, right: 16, top: 30, bottom: 6, containLabel: true },
    xAxis: {
      type: 'category',
      data: indicatorCategories.value,
      boundaryGap: true,
      splitLine: { show: false },
      axisLabel: { formatter: (value) => formatIndicatorAxisLabel(value) },
    },
    legend: { top: 0, itemHeight: 8, itemWidth: 12, textStyle: { fontSize: 11 } },
  }

  if (indicatorTab.value === 'kdj') {
    // J 值会冲出 0~100，y 轴不设 min/max，交由 scale 自适应
    return {
      ...base,
      legend: { ...base.legend, data: ['K', 'D', 'J'] },
      yAxis: { type: 'value', scale: true, splitLine: { show: false } },
      series: [
        buildIndicatorLine('K', 'k'),
        buildIndicatorLine('D', 'd'),
        buildIndicatorLine('J', 'j'),
      ],
    }
  }

  if (indicatorTab.value === 'rsi') {
    const rsi6 = buildIndicatorLine('RSI6', 'rsi6')
    rsi6.markLine = {
      silent: true,
      symbol: 'none',
      label: { show: false },
      lineStyle: { type: 'dashed', opacity: 0.35 },
      data: [{ yAxis: 20 }, { yAxis: 50 }, { yAxis: 80 }],
    }
    return {
      ...base,
      legend: { ...base.legend, data: ['RSI6', 'RSI12', 'RSI24'] },
      yAxis: {
        type: 'value',
        min: 0,
        max: 100,
        splitLine: { show: false },
        axisLabel: { formatter: (value) => Number(value).toFixed(0) },
      },
      series: [rsi6, buildIndicatorLine('RSI12', 'rsi12'), buildIndicatorLine('RSI24', 'rsi24')],
    }
  }

  // MACD：柱状 + DIF/DEA 共用同一 y 轴，红涨绿跌
  const macdBars = indicatorRows.value.map((row) => {
    const v = toIndicatorNumber(row.macd)
    return { value: v, itemStyle: { color: (v ?? 0) >= 0 ? '#f6465d' : '#0ecb81' } }
  })
  return {
    ...base,
    legend: { ...base.legend, data: ['DIF', 'DEA', 'MACD'] },
    yAxis: { type: 'value', scale: true, splitLine: { show: false } },
    series: [
      buildIndicatorLine('DIF', 'dif'),
      buildIndicatorLine('DEA', 'dea'),
      { name: 'MACD', type: 'bar', barMaxWidth: 8, data: macdBars },
    ],
  }
})

const quotePriceArray = computed(() => {
  const q = quoteData.value
  if (!q.raw) return [0, 0, 0, 0, 0]
  const extracted = {}
  if (q.raw?.tables && q.raw.tables[0]) {
    const t = q.raw.tables[0]
    const names = t.fieldnames || t.fieldNames || []
    const row0 = t.rows?.[0]
    if (row0) {
      names.forEach((name, i) => {
        extracted[name] = cellAt(names, row0, i)
      })
    }
  }

  const price =
    pickQuoteNumber(extracted, ['最新价', '现价', '收盘价', '最新']) ??
    (() => {
      const n = parseFloat(String(q.price ?? '').replace(/,/g, ''))
      return Number.isFinite(n) && n > 0 ? n : null
    })()

  if (price == null) return [0, 0, 0, 0, 0]

  const chgAmt = pickQuoteNumber(extracted, ['涨跌额'])
  let prevClose = pickQuoteNumber(extracted, [
    '昨收',
    '昨收盘价',
    '前收盘',
    '前收盘价',
    '昨日收盘',
    '昨收价',
  ])
  if (prevClose == null && chgAmt != null) prevClose = price - chgAmt
  if (prevClose == null) prevClose = price

  let open = pickQuoteNumber(extracted, ['今开', '开盘', '开盘价', '今日开盘价'])
  if (open == null) open = prevClose

  let high = pickQuoteNumber(extracted, ['最高', '最高价', '今日最高'])
  if (high == null) high = Math.max(price, open)

  let low = pickQuoteNumber(extracted, ['最低', '最低价', '今日最低'])
  if (low == null) low = Math.min(price, open)

  return [open, high, low, price, prevClose]
})

// =========================================================================
// 数据解析工具（mx_data 的 rows 为对象数组，列名为 key，不能用 rows[0][i]）
// =========================================================================
function cellAt(names, row, colIdx) {
  if (colIdx < 0 || row == null) return undefined
  if (Array.isArray(row)) return row[colIdx]
  const key = names[colIdx]
  return key != null ? row[key] : undefined
}

function parseTableToDict(data) {
  /** 将 mx-data 表格第一行转为键值对（宽表） */
  const result = {}
  if (!data?.tables) return result
  for (const table of data.tables) {
    const names = table.fieldnames || table.fieldNames || []
    const rows = table.rows || []
    if (rows.length > 0) {
      const row = rows[0]
      for (let i = 0; i < names.length; i++) {
        const k = names[i]
        if (k != null) result[k] = cellAt(names, row, i)
      }
    }
  }
  return result
}

function parseTableToCards(data) {
  /** 将 mx-data 表格数据转为卡片数据 */
  const dict = parseTableToDict(data)
  return Object.entries(dict).map(([label, value]) => ({ label, value }))
}

/**
 * 妙想 mx_data 对带 headName 维度的宽表将第一列固定命名为 date（见 skills/金融数据/mx-data），
 * 在公司概况/主营构成等场景下该列实为报告期或业务分项，不应展示为英文 date。
 */
function normalizeProfileFieldLabel(label, raw) {
  const k = String(label ?? '').trim()
  if (!/^date$/i.test(k)) return k
  const v = String(raw ?? '').trim()
  if (!v || v === '--') return '维度'
  if (
    /^\d{4}([-/.年]\d{1,2})?([-/.月]\d{1,2})?(日)?$/.test(v) ||
    /^\d{8}$/.test(v) ||
    /年报|中报|季报|半年报|第一季|第二季|第三季|第四季|报告期|截至|截止|期末/.test(v)
  ) {
    return '报告期'
  }
  return '项目'
}

function parseProfileData(data) {
  /** 解析公司概况：生成描述列表行；长字段跨两列便于阅读 */
  if (!data?.tables) return { company_name: '', entries: [] }
  const dict = parseTableToDict(data)
  const company_name =
    dict['证券简称'] ??
    dict['股票简称'] ??
    dict['A股简称'] ??
    dict['公司名称'] ??
    ''
  // 排除与页头重复的股票代码类字段（勿用 /[代码|编号]/：字符类里 | 只是普通字符）
  const skipKey = (k) => {
    const s = String(k).trim()
    return s === '证券代码' || s === '股票代码' || s === '代码'
  }

  const longLabel = (label, value) =>
    /简介|范围|业务|介绍|概况|描述|主营|项目/.test(String(label)) ||
    String(value || '').length > 100

  const entries = Object.entries(dict)
    .filter(([k]) => k != null && String(k).trim() !== '')
    .filter(([k]) => !skipKey(k))
    .map(([label, raw]) => {
      const value =
        raw == null || raw === '' ? '--' : String(raw).trim() === '' ? '--' : String(raw)
      const displayLabel = normalizeProfileFieldLabel(label, raw)
      return {
        label: displayLabel,
        value,
        span: longLabel(displayLabel, value) ? 2 : 1,
      }
    })

  return { company_name, entries }
}

/** 根据表头挑选十大股东各列（避免「持股变动」等命中错误的「持股」列） */
function pickHolderColumnIndices(names) {
  const list = (names || []).map((s) => String(s))
  const idx = (pred) => list.findIndex(pred)

  const namePrefer = ['股东名称', '持有人名称', '十大股东名称', '流通股东名称']
  let nameIdx = -1
  for (const p of namePrefer) {
    nameIdx = idx((h) => h.includes(p))
    if (nameIdx >= 0) break
  }
  if (nameIdx < 0) {
    // 妙想 mx_data 解析把维度列统一命名为 date，十大股东场景下常为股东名或报告期
    nameIdx = idx((h) => /^(date|Date)$/.test(h))
  }
  if (nameIdx < 0) {
    nameIdx = idx((h) => /名称/.test(h) && !/(代码|简称|证券)/.test(h))
  }
  if (nameIdx < 0) {
    nameIdx = idx((h) => /股东/.test(h) && !/(性质|类别|类型|变动|比例|数量)/.test(h))
  }

  const ratioPrefer = ['持股比例', '占总股本比例', '持股占总股本比例', '持股比例(%)', '持股占比']
  let ratioIdx = -1
  for (const p of ratioPrefer) {
    ratioIdx = idx((h) => h.includes(p))
    if (ratioIdx >= 0) break
  }
  if (ratioIdx < 0) {
    ratioIdx = idx(
      (h) =>
        /比例|占比/.test(h) &&
        !/(变动|市值|性质|类别|类型|增减|人数)/.test(h),
    )
  }

  const sharesPrefer = ['持股数量', '持有数量', '期末持股数量', '期末持股数', '持股股数', '持股(股)']
  let sharesIdx = -1
  for (const p of sharesPrefer) {
    sharesIdx = idx((h) => h.includes(p))
    if (sharesIdx >= 0) break
  }
  if (sharesIdx < 0) {
    sharesIdx = idx(
      (h) =>
        (/数量|股数/.test(h) || /^持股$/.test(h)) &&
        !/比例|占比|变动|市值/.test(h),
    )
  }

  return { nameIdx, ratioIdx, sharesIdx }
}

/** 首行即有非空单元格的对象行（避免标题空行误导 fieldnames 对齐） */
function firstDictRowWithValues(rows) {
  for (const row of rows || []) {
    if (row != null && typeof row === 'object' && !Array.isArray(row)) {
      const vals = Object.values(row).filter((v) => v != null && String(v).trim() !== '')
      if (vals.length) return row
    }
  }
  return null
}

/** fieldnames 与 row 的 key 不一致时用首行实际 key 列表 */
function resolveHolderFieldnames(table) {
  let names = table.fieldnames || table.fieldNames || []
  const rows = table.rows || []
  const r0 = firstDictRowWithValues(rows)
  if (!r0) return names

  const keys = Object.keys(r0)
  const nonempty = (ns, colIdx) => {
    if (colIdx < 0 || !ns.length) return false
    const v = cellAt(ns, r0, colIdx)
    return v != null && String(v).trim() !== ''
  }

  const picked = pickHolderColumnIndices(names)
  const ok =
    nonempty(names, picked.nameIdx) ||
    nonempty(names, picked.ratioIdx) ||
    nonempty(names, picked.sharesIdx)

  if (!ok && keys.length) return keys
  return names
}

/** 妙想常见「两列长表」：列名为证券名+报告期，首列为指标名、次列为数值 */
function shouldTryVerticalHolders(table) {
  const fn = table.fieldnames || []
  const rows = table.rows || []
  if (fn.length !== 2 || rows.length < 2) return false
  const k = fn[0]
  const hits = rows.slice(0, 50).filter((row) => {
    const label = String(row[k] ?? '').trim()
    return (
      /^(股东名称|持有人名称|持股比例|持股数量|占总股本比例|持股数量\(股\)|期末持股数量)/.test(label) ||
      label === '名称'
    )
  }).length
  return hits >= 2
}

function parseHoldersVerticalTwoCol(table, { force = false } = {}) {
  const fn = table.fieldnames || []
  const rows = table.rows || []
  if (fn.length !== 2 || !rows.length) return []
  if (!force && !shouldTryVerticalHolders(table)) return []

  const kLabel = fn[0]
  const kVal = fn[1]
  const holders = []
  let cur = null

  const flush = () => {
    if (!cur) return
    if (cur.name || cur.ratio || cur.shares) {
      holders.push({
        name: cur.name != null && String(cur.name).trim() !== '' ? cur.name : '--',
        ratio: cur.ratio != null && String(cur.ratio).trim() !== '' ? cur.ratio : '--',
        shares: cur.shares != null && String(cur.shares).trim() !== '' ? cur.shares : '--',
      })
    }
    cur = null
  }

  for (const row of rows) {
    const label = String(row[kLabel] ?? '').trim()
    const val = row[kVal]
    const valStr = val == null ? '' : String(val).trim()
    if (!label) continue

    if (/股东\s*名称|持有人\s*名称/.test(label) || label === '名称') {
      flush()
      cur = { name: valStr, ratio: undefined, shares: undefined }
      continue
    }
    if (/第\s*\d+\s*(名|大)?\s*股东/.test(label)) {
      flush()
      cur = { name: valStr, ratio: undefined, shares: undefined }
      continue
    }

    if (!cur) cur = { name: undefined, ratio: undefined, shares: undefined }

    if (/比例|占比/.test(label) && !/数量/.test(label)) cur.ratio = valStr
    else if (/数量|股数/.test(label)) cur.shares = valStr
  }
  flush()
  return holders
}

function holderRowHasValue(h) {
  return (
    (h.name && h.name !== '--') ||
    (h.ratio && h.ratio !== '--') ||
    (h.shares && h.shares !== '--')
  )
}

function parseHoldersData(data) {
  /** 解析股东数据（宽表 / 两列长表 / fieldnames 与 key 不一致） */
  if (!data?.tables) return []
  const holders = []
  for (const table of data.tables) {
    let vertical = parseHoldersVerticalTwoCol(table)
    if (vertical.length && vertical.some(holderRowHasValue)) {
      holders.push(...vertical)
      continue
    }

    let names = resolveHolderFieldnames(table)
    let { nameIdx, ratioIdx, sharesIdx } = pickHolderColumnIndices(names)
    const batch = []

    for (const row of table.rows || []) {
      let name = nameIdx >= 0 ? cellAt(names, row, nameIdx) : undefined
      let ratio = ratioIdx >= 0 ? cellAt(names, row, ratioIdx) : undefined
      let shares = sharesIdx >= 0 ? cellAt(names, row, sharesIdx) : undefined
      if (row != null && typeof row === 'object' && !Array.isArray(row)) {
        const o = row
        const pick = (patterns) => {
          for (const k of Object.keys(o)) {
            if (patterns.some((re) => re.test(k))) return o[k]
          }
          return undefined
        }
        if (name == null || String(name).trim() === '') {
          name =
            pick([/股东名称|持有人/, /^(date|Date)$/]) ??
            pick([/名称/, /股东[^类]*$/])
        }
        if (ratio == null || String(ratio).trim() === '') {
          ratio = pick([/持股比例|占总股本比例|持股占比|持有比例/, /^比例$/])
        }
        if (shares == null || String(shares).trim() === '') {
          shares = pick([/持股数量|持有数量|期末持股|股数/, /^持股$/])
        }
      }

      batch.push({
        name: name != null && String(name).trim() !== '' ? name : '--',
        ratio: ratio != null && String(ratio).trim() !== '' ? ratio : '--',
        shares: shares != null && String(shares).trim() !== '' ? shares : '--',
      })
    }

    if (batch.length && !batch.some(holderRowHasValue) && (table.fieldnames || []).length === 2) {
      vertical = parseHoldersVerticalTwoCol(table, { force: true })
      if (vertical.some(holderRowHasValue)) {
        holders.push(...vertical)
        continue
      }
    }

    holders.push(...batch)
  }
  return holders
}

// =========================================================================
// 数据加载
// =========================================================================

/** 统一解包：拦截器已返回 { code, message, data, meta } */
function unwrapData(res) {
  if (!res || res.code !== 0 || res.data == null) return null
  return res.data
}

/** 切换股票时递增，防止异步请求乱序覆盖 */
let analysisLoadSeq = 0

async function loadQualityIssues(seq = analysisLoadSeq) {
  if (!stockCode.value || seq !== analysisLoadSeq) return
  qualityIssuesLoading.value = true
  try {
    const res = await api
      .get('/quality/issues', {
        params: {
          stock_code: stockCode.value,
          days: 7,
          limit: 6,
        },
      })
      .catch(() => null)

    if (seq !== analysisLoadSeq) return
    if (res?.code === 0) {
      qualityIssues.value = (res.data?.items || []).filter((item) => item.status !== 'usable')
    } else {
      qualityIssues.value = []
    }
  } finally {
    if (seq === analysisLoadSeq) {
      qualityIssuesLoading.value = false
    }
  }
}

/** 将行情接口结果写入头部与图表依赖的状态 */
function applyQuotePayload(quoteRes) {
  if (quoteRes?.success) {
    const dict = parseTableToDict(quoteRes)
    const priceRaw =
      dict['最新价'] ?? dict['现价'] ?? dict['收盘价'] ?? dict['最新'] ?? null
    const changeRaw = dict['涨跌幅'] ?? dict['当日涨跌幅'] ?? dict['涨跌幅度'] ?? null
    quoteData.value = {
      price: isPlaceholderQuote(priceRaw) ? null : priceRaw,
      change: isPlaceholderQuote(changeRaw) ? null : changeRaw,
      raw: quoteRes,
    }
    quoteExtracted.value = dict
    const nm = pickStockNameFromDict(dict, stockCode.value)
    if (nm) stockName.value = nm
  } else {
    quoteData.value = { price: null, change: null, raw: null }
    quoteExtracted.value = {}
  }
}

/** 第二阶段：财务 / 概况 / 股东（与行情并行解耦，_tab 内单独 loading） */
async function loadSecondaryAnalysis(seq) {
  if (!stockCode.value || seq !== analysisLoadSeq) return

  finLoading.value = true

  try {
    const [finRes, profileRes, holdersRes] = await Promise.all([
      api.get(`/financial/indicators/${stockCode.value}`).then(unwrapData).catch(() => null),
      api.get(`/financial/profile/${stockCode.value}`).then(unwrapData).catch(() => null),
      api.get(`/financial/holders/${stockCode.value}`).then(unwrapData).catch(() => null),
    ])

    if (seq !== analysisLoadSeq) return

    if (finRes?.success) {
      finData.value = parseTableToCards(finRes)
    } else {
      finData.value = []
    }
    if (profileRes?.success) {
      profileData.value = parseProfileData(profileRes)
    } else {
      profileData.value = { company_name: '', entries: [] }
    }

    if (holdersRes?.success) {
      holdersData.value = parseHoldersData(holdersRes)
    } else {
      holdersData.value = []
    }
  } finally {
    if (seq === analysisLoadSeq) {
      finLoading.value = false
      loadQualityIssues(seq)
    }
  }
}

/** K 线请求序号：快速切换模式/周期时丢弃过期响应 */
let klineLoadSeq = 0

/**
 * 加载 K 线数据：日K 走 /market/history，分钟线走 /market/minute。
 * 失败时置空，由模板显示空状态（数据源限流属预期情况，不抛出）。
 */
async function loadKlineData(seq = analysisLoadSeq) {
  if (!stockCode.value || seq !== analysisLoadSeq) return
  const mySeq = ++klineLoadSeq
  const isDay = klineMode.value === 'day'
  indicatorLoading.value = true
  try {
    // 日K 走指标接口：一次拿回 klines + indicators，主图与副图天然对齐且都保持 30 根
    // 分钟走分钟接口：同样带回 indicators，切周期时副图跟着换
    const res = isDay
      ? await api.get(`/market/indicators/${stockCode.value}`, { params: { days: 30 } })
      : await api.get(`/market/minute/${stockCode.value}`, {
          params: { period: minutePeriod.value, days: 1 },
        })
    const data = unwrapData(res)
    if (mySeq !== klineLoadSeq || seq !== analysisLoadSeq) return
    klineRows.value = isDay ? data?.klines || [] : normalizeKlineRows(data?.tables?.[0])
    indicatorRows.value = Array.isArray(data?.indicators) ? data.indicators : []
    // 两图都渲染后再建立联动（nextTick 等实例就绪）
    nextTick(connectCharts)
  } catch (e) {
    if (mySeq === klineLoadSeq) {
      klineRows.value = []
      indicatorRows.value = []
      indicatorKlines.value = []
    }
    console.warn('[K线/指标] 加载失败', e)
  } finally {
    if (mySeq === klineLoadSeq) {
      klineLoading.value = false
      indicatorLoading.value = false
    }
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

/**
 * 加载分析数据：先行情（头部 + 图表 Tab），再后台拉财务/概况/股东/舆情。
 */
async function loadAllData() {
  if (!stockCode.value) return
  const seq = ++analysisLoadSeq

  // 切换代码时清空展示数据，避免图表/报价短暂停留在上一只股票
  quoteData.value = { price: null, change: null, raw: null }
  quoteExtracted.value = {}
  qualityIssues.value = []
  qualityIssuesLoading.value = false
  profileData.value = { company_name: '', entries: [] }
  holdersData.value = []
  finData.value = []
  klineRows.value = []
  indicatorRows.value = []
  indicatorKlines.value = []
  buffettAiMarkdown.value = ''
  buffettStreamRaw.value = ''
  buffettAiError.value = ''

  quoteLoading.value = true
  stockName.value = pickStockNameFromDict({}, stockCode.value)

  try {
    const quoteRes = await api
      .get(`/market/quote/${stockCode.value}`)
      .then(unwrapData)
      .catch(() => null)

    if (seq !== analysisLoadSeq) return

    applyQuotePayload(quoteRes)
    loadQualityIssues(seq)
  } finally {
    if (seq === analysisLoadSeq) {
      quoteLoading.value = false
    }
  }

  loadSecondaryAnalysis(seq)
  loadKlineData(seq)
}

/** 下载当前巴菲特报告为 Markdown 文件 */
function downloadBuffettReport() {
  const md = (buffettAiMarkdown.value || '').trim()
  if (!md) {
    ElMessage.warning('暂无报告可下载')
    return
  }
  const rawCode = (stockCode.value || 'stock').trim() || 'stock'
  const safeCode = rawCode.replace(/[\\/:*?"<>|]/g, '_')
  const d = new Date()
  const stamp = `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, '0')}${String(d.getDate()).padStart(2, '0')}`
  const filename = `巴菲特评估_${safeCode}_${stamp}.md`
  const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.rel = 'noopener'
  a.click()
  URL.revokeObjectURL(url)
  ElMessage.success('报告已开始下载')
}

/** 流式生成巴菲特 AI 评估报告（fetch + NDJSON，无 axios 全局超时限制） */
async function runBuffettAiReportStream() {
  if (!stockCode.value) return
  buffettStreaming.value = true
  buffettStreamRaw.value = ''
  buffettAiMarkdown.value = ''
  buffettAiError.value = ''
  try {
    const res = await fetchWithRetry('/api/v1/buffett/report/generate-ai/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/x-ndjson',
      },
      body: JSON.stringify({
        stock_code: stockCode.value.trim(),
        stock_name: (stockName.value || '').trim(),
      }),
    })
    if (!res.ok) {
      const t = await res.text()
      let msg = t || res.statusText
      try {
        const j = JSON.parse(t)
        if (j.message || j.detail) msg = j.message || j.detail
      } catch {
        /* ignore */
      }
      throw new Error(msg)
    }
    const reader = res.body?.getReader()
    if (!reader) throw new Error('无法读取响应流')

    const dec = new TextDecoder()
    let buf = ''
    let streamError = null
    let streamFinished = false

    while (true) {
      const { done: readerDone, value } = await reader.read()
      if (value) buf += dec.decode(value, { stream: true })

      let nl
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl).trim()
        buf = buf.slice(nl + 1)
        if (!line) continue
        let obj
        try {
          obj = JSON.parse(line)
        } catch {
          continue
        }
        const deltaPiece = obj.text ?? obj.content
        if (obj.type === 'delta' && deltaPiece) {
          buffettStreamRaw.value += deltaPiece
        } else if (obj.type === 'error') {
          streamError = obj.message || obj.content || '生成失败'
        } else if (obj.type === 'done') {
          streamFinished = true
        }
      }

      if (streamError) throw new Error(streamError)
      if (streamFinished || readerDone) break
    }

    const tail = buf.trim()
    if (tail) {
      try {
        const obj = JSON.parse(tail)
        if (obj.type === 'error') throw new Error(obj.message || obj.content || '生成失败')
        const tailDelta = obj.text ?? obj.content
        if (obj.type === 'delta' && tailDelta) buffettStreamRaw.value += tailDelta
      } catch (e) {
        if (!(e instanceof SyntaxError)) throw e
      }
    }

    const md = buffettStreamRaw.value.trim()
    buffettAiMarkdown.value = md
    buffettStreamRaw.value = ''
    if (!md) {
      buffettAiError.value = '模型未返回有效内容'
      ElMessage.warning(buffettAiError.value)
    } else {
      ElMessage.success('巴菲特评估报告已生成')
    }
  } catch (e) {
    const msg = e?.message || '请求失败'
    const isAbort = /aborted|timeout|AbortError/i.test(msg)
    buffettAiError.value = isAbort
      ? '连接超时或中断。可在 .env 增大 LLM_TIMEOUT 后重启后端，或检查网络后重试。'
      : msg
    ElMessage.error(buffettAiError.value)
    buffettAiMarkdown.value = ''
    buffettStreamRaw.value = ''
  } finally {
    buffettStreaming.value = false
  }
}

function clearBuffettAiReport() {
  buffettAiMarkdown.value = ''
  buffettStreamRaw.value = ''
  buffettAiError.value = ''
}

// =========================================================================
// 交互
// =========================================================================

async function handleAddCurrentToWatchlist() {
  if (!stockCode.value) return
  watchlistBtnLoading.value = true
  try {
    await addStockToWatchlist(stockCode.value)
  } finally {
    watchlistBtnLoading.value = false
  }
}

async function handleQuickAddWatchlist(code) {
  quickWlLoading.value = code
  try {
    await addStockToWatchlist(code)
  } finally {
    quickWlLoading.value = ''
  }
}

/**
 * 切换标的统一入口：换标的交给路由 watch 触发加载，
 * 同一标的才直接重载，避免一次操作打两轮全量请求。
 */
function goToStock(code) {
  searchInput.value = code
  if (route.params.code === code) {
    stockCode.value = code
    loadAllData()
    return
  }
  router.replace(`/analysis/${code}`)
}

const MARKET_LABELS = { cn: 'A股', hk: '港股', us: '美股' }

function marketLabelOf(market) {
  return MARKET_LABELS[market] || market
}


/**
 * 把用户输入解析成内部代码（cn 裸码 / hk+数字 / us+ticker）。
 * marketChoice 显式指定市场时按其规则拼接，否则自动识别。
 */
function resolveStockInput(input, market) {
  const s = String(input || '').trim()
  if (!s) return null

  if (market === 'hk') {
    const digits = s.replace(/^hk/i, '').replace(/\D/g, '')
    return digits ? { code: 'hk' + digits, market: 'hk' } : null
  }
  if (market === 'us') {
    const ticker = s.replace(/^us/i, '').trim()
    return ticker ? { code: 'us' + ticker.toUpperCase(), market: 'us' } : null
  }
  if (market === 'cn') {
    const digits = s.replace(/\D/g, '')
    return digits.length === 6 ? { code: digits, market: 'cn' } : null
  }

  // 自动识别：显式前缀优先，其次 6 位数字，最后按 ticker 当美股
  if (/^\d{6}$/.test(s)) return { code: s, market: 'cn' }
  let m = s.match(/^hk(\d{1,5})$/i)
  if (m) return { code: 'hk' + m[1], market: 'hk' }
  m = s.match(/^us([a-z0-9.\-]+)$/i)
  if (m) return { code: 'us' + m[1].toUpperCase(), market: 'us' }
  if (/^[a-z][a-z0-9.\-]*$/i.test(s)) return { code: 'us' + s.toUpperCase(), market: 'us' }
  m = s.match(/^(\d{1,5})$/)
  if (m) return { code: 'hk' + m[1].padStart(5, '0'), market: 'hk' }
  return null
}

/** 把解析结果放入「待确认」状态 */
function setPending(code, market, name) {
  pendingStock.value = {
    code,
    market,
    marketLabel: MARKET_LABELS[market] || market,
    displayCode: code.replace(/^(hk|us)/i, ''),
    name: name || hotStocks.find((s) => s.code === code)?.name || '',
  }
}

/** 搜索：能直接解析成代码就确认；否则按名称/代码走服务端搜索给联想列表 */
async function handleSearch() {
  const raw = String(searchInput.value || '').trim()
  if (!raw) {
    ElMessage.warning('请输入股票代码或名称')
    return
  }

  const resolved = resolveStockInput(raw, marketChoice.value)
  if (resolved) {
    searchResults.value = []
    setPending(resolved.code, resolved.market)
    return
  }

  searchLoading.value = true
  try {
    const res = await api.get('/market/search', {
      params: { q: raw, market: marketChoice.value },
    })
    const data = unwrapData(res) || {}
    searchResults.value = data.items || []
    if (!searchResults.value.length) {
      ElMessage.warning(`未找到「${raw}」，可先直接输入代码；港股/美股名称搜索依赖索引预热`)
    } else if (searchResults.value.length === 1) {
      pickSearchResult(searchResults.value[0])
    }
  } catch (e) {
    ElMessage.error('搜索失败：' + (e.message || '未知错误'))
  } finally {
    searchLoading.value = false
  }
}

function pickSearchResult(item) {
  searchResults.value = []
  searchInput.value = item.code
  setPending(item.storage_code, item.market, item.name)
}

function cancelSearch() {
  pendingStock.value = null
}

function confirmSearch() {
  const target = pendingStock.value
  if (!target) return
  pendingStock.value = null
  goToStock(target.code)
}

function selectStock(code) {
  goToStock(code)
}

// =========================================================================
// 深度报告（数据驱动的模板化研报，独立 Tab）
// =========================================================================
const reportJob = ref(null)
const reportJobStreaming = ref(false)
let reportPollTimer = null

const reportEmptyText = computed(() =>
  stockCode.value ? '点击按钮，系统将采集行情/财务/资金/同业/宏观等数据，并由 AI 逐章撰写研报正文（约 5-10 分钟）' : ''
)

const reportStatusText = computed(() => {
  const labels = {
    pending: '排队中',
    collecting: '采集中',
    analyzing: 'AI 分析中',
    rendering: '渲染中',
    succeeded: '已完成',
    failed: '已失败',
  }
  return labels[reportJob.value?.status] || reportJob.value?.status || ''
})

/** 停止轮询 */
function stopReportPolling() {
  if (reportPollTimer) {
    clearInterval(reportPollTimer)
    reportPollTimer = null
  }
}

/** 创建报告任务并开始轮询进度 */
async function createReportJob() {
  if (!stockCode.value || reportJobStreaming.value) return
  reportJobStreaming.value = true
  try {
    // axios 拦截器已返回 {code, message, data}，直接按 body 解析
    const res = await api.post('/report/jobs', {
      code: stockCode.value,
      name: stockName.value,
      style: 'standard',
      reuse: true,
    })
    if (res.code !== 0) {
      ElMessage.warning(res.message || '创建报告任务失败')
      return
    }
    reportJob.value = res.data.job
    if (reportJob.value.status === 'succeeded') {
      // 同日已有报告（deduplicated），直接展示
      return
    }
    startReportPolling()
  } catch (err) {
    console.error('[report] 创建任务失败:', err)
    ElMessage.error('创建报告任务失败，请稍后重试')
  } finally {
    reportJobStreaming.value = false
  }
}

/** 轮询任务状态（1.2s 间隔；succeeded/failed 即停） */
function startReportPolling() {
  stopReportPolling()
  reportPollTimer = setInterval(async () => {
    const job = reportJob.value
    if (!job?.id) {
      stopReportPolling()
      return
    }
    try {
      const res = await api.get(`/report/jobs/${job.id}`)
      if (res.code === 0) {
        reportJob.value = res.data.job
        if (['succeeded', 'failed'].includes(reportJob.value.status)) {
          stopReportPolling()
          if (reportJob.value.status === 'succeeded') {
            ElMessage.success('深度报告已生成')
          }
        }
      }
    } catch (err) {
      console.warn('[report] 轮询失败:', err)
    }
  }, 1200)
}

/** 新窗口打开报告（下载用浏览器另存） */
function openReportInNewTab() {
  if (reportJob.value?.html_path) {
    window.open(reportJob.value.html_path, '_blank')
  }
}

// 切换标的或切到报告 Tab 时，拉取该股最近一次任务（同日已完成可直接复用展示）
async function loadLatestReportJob() {
  if (!stockCode.value) return
  try {
    const res = await api.get('/report/jobs', { params: { code: stockCode.value, limit: 1 } })
    if (res.code === 0 && res.data.items.length) {
      reportJob.value = res.data.items[0]
      if (!['succeeded', 'failed'].includes(reportJob.value.status)) {
        startReportPolling()
      }
    }
  } catch (err) {
    console.warn('[report] 查询最近任务失败:', err)
  }
}

watch(() => stockCode.value, () => {
  stopReportPolling()
  reportJob.value = null
  if (activeTab.value === 'report') {
    loadLatestReportJob()
  }
})

watch(activeTab, (tab) => {
  if (tab === 'report' && stockCode.value && !reportJob.value) {
    loadLatestReportJob()
  }
})

onBeforeUnmount(stopReportPolling)

// =========================================================================
// 监听路由变化
// =========================================================================
watch(() => route.params.code, (newCode) => {
  if (newCode) {
    stockCode.value = newCode
    searchInput.value = newCode
    loadAllData()
  }
}, { immediate: false })

// =========================================================================
// 生命周期
// =========================================================================
// 按当前路由参数加载数据（首次进入与激活复用）
function loadFromRoute() {
  if (route.params.code) {
    stockCode.value = route.params.code
    searchInput.value = route.params.code
    loadAllData()
  }
}

onMounted(loadFromRoute)
onActivated(loadFromRoute)
</script>

<style scoped>
.analysis-page {
  max-width: none;
  margin: 0;
}

/* 搜索区域 */
.search-section {
  text-align: center;
  max-width: 760px;
  margin: 48px auto 0;
  padding: 42px 28px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: 0 2px 10px rgba(15, 23, 42, 0.06);
}
.search-section h2 {
  color: var(--text-main);
  font-size: 24px;
  font-weight: 700;
  margin-bottom: 8px;
}
.search-row {
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: 640px;
  margin: 0 auto 20px;
}
.market-select {
  width: 130px;
  flex: none;
}
.search-input {
  flex: 1;
}
/* 跳转前确认卡片 */
.confirm-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  max-width: 640px;
  margin: 0 auto 20px;
  padding: 12px 16px;
  text-align: left;
  background: var(--surface-2, #f6f8fb);
  border: 1px solid var(--line);
  border-radius: var(--radius);
}
.confirm-text {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: var(--text-main);
}
.confirm-code {
  font-family: var(--mono, ui-monospace, monospace);
}
.confirm-name {
  color: var(--text-sub);
}
.confirm-actions {
  display: flex;
  gap: 8px;
  flex: none;
}
/* 名称搜索联想列表 */
.search-results {
  max-width: 640px;
  margin: 0 auto 20px;
  text-align: left;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  overflow: hidden;
}
.search-result {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 14px;
  cursor: pointer;
  border-bottom: 1px solid var(--line);
}
.search-result:last-child {
  border-bottom: none;
}
.search-result:hover {
  background: var(--surface-2, #f6f8fb);
}
.result-code {
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 13px;
  color: var(--text-main);
}
.result-name {
  font-size: 13px;
  color: var(--text-sub);
}
.stock-examples {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
}
.hot-stock-wrap {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}
.hot-add-wl {
  padding: 0 4px;
}
.example-label {
  color: var(--text-muted);
  font-size: 13px;
}
.example-tag {
  cursor: pointer;
}
.example-tag:hover {
  opacity: 0.8;
}

/* 页头 + 行情明细 + 各维度内容：合成一张卡片 */
.stock-main-card {
  margin-bottom: 0;
  border-color: var(--line);
  border-radius: var(--radius);
  /* 卡片填满网格行，内部再分成 页头 / 明细 / 可滚动内容 三段 */
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.stock-main-card :deep(.el-card__body) {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  padding: 12px 16px 18px;
}

/* 页面骨架：最左侧常驻毛玻璃导航 + 右侧卡片列。
   高度锁定视口（顶栏 64px + .app-main 上下内边距 24px×2），
   滚动只发生在每个维度自己的内容区。 */
.stock-layout {
  display: grid;
  grid-template-columns: 148px minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
  column-gap: 16px;
  row-gap: 16px;
  align-items: stretch;
  /* 顶栏 64px + .app-main 上下内边距 24px×2，再留 2px 兜底避免出现 1px 页面滚动条 */
  height: calc(100vh - 114px);
  min-height: 460px;
  /* 抵消 .app-main 的 24px 内边距，让导航贴住浏览器左边 */
  margin-left: -24px;
}
.stock-main-card {
  grid-column: 2;
}
.tab-rail {
  grid-column: 1;
  grid-row: 1 / -1;
  /* 高度贴合内容（5 个导航项），不再被拉伸到与卡片等高 */
  align-self: start;
  height: fit-content;
  position: sticky;
  top: 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 10px;
  border: 1px solid var(--line);
  border-left: 0;
  border-radius: 0 16px 16px 0;
  background: rgba(255, 255, 255, 0.62);
  backdrop-filter: blur(18px) saturate(160%);
  -webkit-backdrop-filter: blur(18px) saturate(160%);
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.07);
}
.rail-item {
  height: 38px;
  padding: 0 12px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  font-size: 13px;
  color: var(--text-regular);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}
.rail-item:hover {
  background: rgba(15, 23, 42, 0.04);
  color: var(--text-main);
}
.rail-item.is-active {
  background: #ffffff;
  color: var(--brand);
  font-weight: 600;
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.08);
}

/* 股票头部（卡片内，底部用分隔线与标签页区分） */
.stock-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  /* 与下方行情明细/维度内容留白，避免贴边 */
  padding-bottom: 16px;
}
.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.header-info h2 {
  margin: 0;
  color: var(--text-main);
  font-size: 20px;
  font-weight: 700;
  line-height: 1.35;
}
.stock-code {
  font-size: 14px;
  color: var(--text-muted);
  font-weight: 400;
  margin-left: 8px;
}
.header-quote {
  display: flex;
  align-items: flex-end;
  gap: 20px;
  min-width: 132px;
  padding: 8px 14px;
  background: var(--surface-muted);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
}
/* 现价 / 涨跌幅：标签在上、数值在下，两个数字各自独立可读 */
.quote-metric {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.quote-label {
  font-size: 11px;
  line-height: 1.2;
  color: var(--text-muted);
}
.quote-price {
  font-size: 24px;
  font-weight: 700;
  line-height: 1.15;
  color: var(--text-main);
  font-family: 'DIN', 'Helvetica Neue', monospace;
}
.quote-change {
  font-size: 16px;
  font-weight: 600;
  line-height: 1.2;
}
.quote-change.up { color: var(--success); }
.quote-change.down { color: var(--danger); }
.quality-issues-panel {
  flex: 0 0 auto;
  margin-top: 12px;
  max-height: 190px;
  overflow-y: auto;
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.06);
}
.quality-issues-header {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: center;
  margin-bottom: 10px;
}
.quality-issues-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-main);
}
.quality-issues-subtitle {
  margin-top: 2px;
  font-size: 12px;
  color: var(--text-muted);
}
.quality-issues-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 10px;
}
.quality-issue-item {
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--line-soft);
  border-radius: 8px;
  background: var(--surface-muted);
}
.quality-issue-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.quality-issue-type {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-main);
}
.quality-issue-score {
  margin-left: auto;
  flex-shrink: 0;
  font-size: 12px;
  color: var(--text-muted);
}
.quality-issue-desc {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-regular);
  word-break: break-word;
}
.quality-issue-meta {
  margin-top: 4px;
  font-size: 11px;
  color: var(--text-muted);
}

/* 各维度内容：导航已在卡片外，隐藏 el-tabs 自带头部，内容直接铺在页头卡片里 */
.analysis-tabs :deep(.el-tabs__header) {
  display: none;
}
/* 标签页内容区：各维度内部独立滚动，页面整体不再滚 */
.analysis-tabs {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}
.analysis-tabs :deep(.el-tabs__content) {
  flex: 1;
  min-height: 0;
  padding: 0 6px 0 0;
  overflow-y: auto;
  overflow-x: hidden;
  display: flex;
  flex-direction: column;
}
/* 行情图表 tab：内容区一屏放下，不产生内部滚动 */
.analysis-tabs :deep(.el-tabs__content > .el-tab-pane) {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}
.analysis-tabs :deep(.el-tab-pane > .chart-tab-body) {
  flex: 1;
  min-height: 0;
}

/* K 线切换工具条：与上方行情明细用分隔线 + 间距区分 */
.kline-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin: 14px 0 10px;
  padding-top: 14px;
  border-top: 1px solid var(--line-soft);
}

/* 图表：保证宽度参与布局，避免左侧画布被父级 clip */
.chart-tab-body {
  position: relative;
  /* 视口内一屏放下：页头/明细之外的剩余高度全部给两张图，随窗口自适应 */
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}
.chart-tab-body :deep(.el-card__body) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
/* ECharts 容器吃满父级剩余高度，autoresize 跟随窗口变化 */
.chart-fill {
  flex: 1;
  min-height: 0;
  width: 100%;
  height: 100%;
}
.chart-container {
  width: 100%;
  min-width: 280px;
  /* 高度完全自适应视口，不设固定下限，避免小屏出现纵向滚动条 */
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  padding: 10px 6px 10px 10px;
  overflow: visible;
  display: flex;
  flex-direction: column;
  flex: 1.3;
  min-height: 0;
}
.indicator-card {
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.indicator-chart {
  flex: 1;
  min-height: 140px;
  display: flex;
  flex-direction: column;
}
  /* 与页头同卡：上方留出与页头的间距，下方由卡片内边距收口 */
.quote-detail {
  margin: 14px 0 0;
}

/* 技术指标副图（MACD / KDJ / RSI）：高度随剩余空间自适应，不产生纵向滚动条 */
.indicator-card {
  margin-top: 12px;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.indicator-card :deep(.el-card__header) {
  padding: 10px 14px;
}
.indicator-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.indicator-hint {
  font-size: 12px;
  color: var(--text-muted);
}
.indicator-chart {
  /* 与卡片一样随剩余空间伸缩，ECharts autoresize 跟随 */
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
/* 财务卡片 */
.fin-card {
  text-align: center;
  margin-bottom: 16px;
}
.fin-card :deep(.el-card__body) {
  padding: 16px 12px;
}
.fin-label {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 6px;
}
.fin-value {
  font-size: 20px;
  font-weight: 700;
  color: var(--text-main);
  font-family: 'DIN', 'Helvetica Neue', monospace;
}

/* 公司概况（与上方财务卡片区间隔；fin-card 已有 margin-bottom） */
.profile-card {
  margin-top: 16px;
}
.card-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-main);
}
.profile-desc {
  width: 100%;
}
.profile-desc :deep(.el-descriptions__label) {
  width: 128px;
  white-space: nowrap;
}
.profile-desc :deep(.el-descriptions__content) {
  min-width: 0;
  word-break: break-word;
}
.profile-value {
  font-size: 13px;
  color: var(--text-regular);
  line-height: 1.75;
}

/* 十大股东 */
.holders-card {
  margin-top: 16px;
}
.holders-card :deep(.el-card__body) {
  padding-top: 8px;
}
.holders-table {
  min-width: 0;
}

/* 舆情 */
.sentiment-summary {
  margin-bottom: 16px;
}
.sent-card {
  margin-top: 16px;
}
.sent-card-header {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
@media (min-width: 768px) {
  .sent-card-header {
    flex-direction: row;
    align-items: baseline;
    gap: 12px;
  }
}
.news-scroll {
  max-height: 500px;
  overflow-y: auto;
}
.sent-news-item {
  padding: 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  cursor: pointer;
}
.sent-news-item:hover {
  background: var(--surface-muted);
  border-color: var(--line);
}
.sent-news-item:last-child { border-bottom: none; }
.sent-news-title {
  font-size: 13px;
  line-height: 1.5;
  margin-bottom: 6px;
}
.sent-news-meta {
  display: flex;
  gap: 12px;
  font-size: 11px;
  color: var(--text-muted);
  align-items: center;
}

/* AI报告 */
.report-section {
  min-height: 300px;
}
.report-generate {
  padding: 40px 0;
}
.report-loading {
  text-align: center;
  padding: 60px 0;
}
.report-loading p {
  margin: 12px 0 4px;
  font-size: 15px;
  color: var(--text-regular);
}
.report-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 20px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line-soft);
}
.report-header h3 {
  margin: 0;
  font-size: 18px;
}
.report-body {
  font-size: 14px;
  line-height: 1.9;
  color: var(--text-regular);
  padding: 0 20px;
}
.report-body :deep(strong) {
  color: var(--brand);
}

/* 巴菲特评估 */
.buffett-section {
  min-height: 280px;
}
.buffett-top-tip-row {
  margin-bottom: 14px;
  padding: 12px 14px;
  background: var(--surface-muted);
  border-radius: 8px;
}
.buffett-stream-wait {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 28px;
  color: var(--text-regular);
}
.buffett-stream-wrap {
  margin-top: 12px;
}
.buffett-stream-label {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 8px;
}
.buffett-stream-body {
  max-height: min(52vh, 520px);
  padding: 12px 14px;
  overflow-y: auto;
  background: var(--surface-muted);
  border: 1px solid var(--line-soft);
  border-radius: 8px;
}
.buffett-stream-body :deep(.buffett-stream-caret) {
  animation: buffett-caret-blink 1s step-end infinite;
  color: var(--success);
}
@keyframes buffett-caret-blink {
  50% { opacity: 0; }
}
.buffett-ai-wrap {
  margin-top: 20px;
  padding: 16px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
}
.buffett-ai-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line-soft);
}
.buffett-ai-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.buffett-title {
  margin: 0;
  font-size: 17px;
  font-weight: 600;
}
.buffett-ai-body :deep(h2) {
  color: var(--danger);
}
.buffett-generate {
  padding: 40px 0;
}
.buffett-template-body {
  font-size: 14px;
  line-height: 1.9;
  color: var(--text-regular);
}
.buffett-template-body :deep(h1) {
  padding-bottom: 6px;
  margin: 18px 0 10px;
  color: var(--text-main);
  font-size: 19px;
  border-bottom: 1px solid var(--line-soft);
}
.buffett-template-body :deep(h2) {
  padding-bottom: 6px;
  margin: 16px 0 10px;
  color: var(--text-main);
  font-size: 18px;
  border-bottom: 1px solid var(--line-soft);
}
.buffett-template-body :deep(h3) {
  margin: 14px 0 8px;
  color: var(--brand);
  font-size: 16px;
}
.buffett-template-body :deep(h4),
.buffett-template-body :deep(h5) {
  margin: 10px 0 6px;
  color: var(--text-regular);
  font-size: 14px;
}
.buffett-template-body :deep(p) { margin: 8px 0; }
.buffett-template-body :deep(ul),
.buffett-template-body :deep(ol) { margin: 8px 0; padding-left: 22px; }
.buffett-template-body :deep(li) { margin: 4px 0; }
.buffett-template-body :deep(strong) { color: var(--brand); }
.buffett-template-body :deep(blockquote) {
  margin: 10px 0;
  padding: 8px 12px;
  color: var(--text-muted);
  background: var(--surface-muted);
  border-left: 3px solid var(--brand);
  border-radius: 0 8px 8px 0;
}
.buffett-template-body :deep(table) {
  display: block;
  width: 100%;
  margin: 10px 0;
  overflow-x: auto;
  border-collapse: collapse;
  font-size: 13px;
}
.buffett-template-body :deep(th),
.buffett-template-body :deep(td) {
  padding: 6px 10px;
  border: 1px solid var(--line);
  text-align: left;
  white-space: nowrap;
}
.buffett-template-body :deep(th) {
  background: var(--surface-muted);
  font-weight: 600;
}
.buffett-template-body :deep(code) {
  padding: 2px 5px;
  background: var(--surface-muted);
  border-radius: 4px;
  font-size: 12px;
}
.buffett-template-body :deep(pre) {
  margin: 10px 0;
  padding: 12px;
  background: var(--app-bg);
  border-radius: 8px;
  overflow-x: auto;
}
.buffett-template-body :deep(pre code) { padding: 0; background: transparent; }
.buffett-template-body :deep(hr) {
  height: 1px;
  margin: 14px 0;
  border: none;
  background: var(--line-soft);
}
.buffett-error-alert {
  margin-top: 16px;
}

/* 深度报告 Tab */
.report-section {
  min-height: 320px;
}
.report-progress-wrap {
  padding: 12px 4px;
}
.report-progress-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
  font-size: 14px;
  font-weight: 600;
}
.report-progress-stage {
  margin-top: 8px;
  color: var(--text-secondary, #6b7280);
  font-size: 13px;
}
.report-error-alert {
  margin-top: 16px;
}
.report-done-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}
.report-done-title {
  font-size: 14px;
  font-weight: 600;
}
.report-preview-frame {
  width: 100%;
  height: 560px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #f6f7f9;
}

@media (max-width: 900px) {
  .stock-header {
    align-items: flex-start;
    flex-direction: column;
  }

  .header-quote {
    text-align: left;
  }

  .header-actions {
    flex-wrap: wrap;
  }
}

@media (max-width: 768px) {
  .search-section {
    margin-top: 18px;
    padding: 30px 16px;
  }

  /* 窄屏下左侧导航收窄、字号略小 */
  .stock-layout {
    grid-template-columns: 116px minmax(0, 1fr);
    column-gap: 10px;
  }

  .tab-rail {
    padding: 8px 6px;
  }

  .rail-item {
    height: 34px;
    padding: 0 10px;
    font-size: 12px;
  }
}
</style>
