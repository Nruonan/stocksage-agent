<template>
  <div class="screener-page">
    <!-- 页面标题 -->
    <div class="page-header">
      <h2>智能选股</h2>
      <el-text type="info">多条件股票筛选，自然语言驱动的智能选股引擎</el-text>
    </div>

    <!-- 筛选面板 -->
    <el-card shadow="hover" class="filter-panel">
      <!-- 自然语言查询输入 -->
      <div class="query-row">
        <el-input
          v-model="query"
          placeholder="输入选股条件，如：市盈率小于20且ROE大于15%的A股"
          size="large"
          clearable
          class="query-input"
          @keyup.enter="handleSearch"
        >
          <template #prepend>
            <el-icon><Search /></el-icon>
          </template>
          <template #append>
            <el-button
              type="primary"
              :loading="searching"
              :icon="Search"
              @click="handleSearch"
            >
              筛选
            </el-button>
          </template>
        </el-input>
      </div>

      <!-- 快捷条件标签 -->
      <div class="quick-tags" v-if="conditions">
        <span class="tags-label">快捷条件：</span>
        <el-tag
          v-for="cat in conditions.categories"
          :key="cat.name"
          class="quick-tag"
          type="info"
          @click="showExamples(cat)"
        >
          {{ cat.name }}
        </el-tag>
      </div>

      <!-- 条件参考展开区 -->
      <el-collapse v-if="showRef" v-model="activeRefs" class="ref-collapse">
        <el-collapse-item
          v-for="cat in conditions?.categories"
          :key="cat.name"
          :title="cat.name"
          :name="cat.name"
        >
          <el-text type="info" size="small">{{ cat.description }}</el-text>
          <div class="example-list">
            <el-tag
              v-for="ex in cat.examples"
              :key="ex"
              class="example-tag"
              @click="applyExample(ex)"
            >
              {{ ex }}
            </el-tag>
          </div>
        </el-collapse-item>
      </el-collapse>

      <el-button
        type="primary"
        link
        size="small"
        class="toggle-ref"
        @click="showRef = !showRef"
      >
        <el-icon><ArrowDown v-if="!showRef" /><ArrowUp v-else /></el-icon>
        {{ showRef ? '收起' : '展开' }}条件参考
      </el-button>
    </el-card>

    <!-- 筛选结果 -->
    <el-card shadow="hover" class="result-panel" v-loading="searching">
      <template #header>
        <div class="result-header">
          <span class="card-title">
            筛选结果
            <template v-if="results.total_count > 0">
              （共 {{ results.total_count }} 只）
            </template>
          </span>
          <el-button
            v-if="selectedStocks.length > 0"
            type="primary"
            size="small"
            @click="showCompare = true"
          >
            对比选中（{{ selectedStocks.length }}）
          </el-button>
        </div>
      </template>

      <!-- 筛选条件概览 -->
      <div v-if="results.conditions.length > 0" class="condition-summary">
        <el-tag
          v-for="(cond, i) in results.conditions"
          :key="i"
          type="success"
          effect="plain"
          class="cond-tag"
        >
          <span v-if="cond.describe">{{ cond.describe }}（{{ cond.stock_count }} 只）</span>
          <span v-else>{{ cond.stock_count }} 只</span>
        </el-tag>
      </div>

      <!-- 结果表格：列与数值格式由后端 columns 元信息驱动 -->
      <el-table
        v-if="results.stocks.length > 0"
        :data="results.stocks"
        :row-key="rowKey"
        :default-sort="defaultSort"
        stripe
        class="result-table"
        @selection-change="handleSelectionChange"
        @sort-change="handleSortChange"
      >
        <el-table-column type="selection" width="45" :reserve-selection="true" />
        <el-table-column
          v-for="col in results.columns"
          :key="col.key"
          :prop="col.key"
          :label="col.label"
          :align="col.align"
          :min-width="columnWidth(col)"
          :sortable="col.sortable ? 'custom' : false"
          show-overflow-tooltip
        >
          <template #default="{ row }">
            <span :class="cellClass(col, row)">{{ formatCell(col, row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <el-button
              type="primary"
              link
              size="small"
              @click="goToAnalysis(row)"
            >
              分析
            </el-button>
            <el-button
              type="warning"
              link
              size="small"
              :loading="Boolean(wlAdding[pickScreenerStockCode(row)])"
              @click="handleAddWatchlistRow(row)"
            >
              加自选
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-empty
        v-else-if="!searching"
        description="输入条件开始筛选"
        :image-size="80"
      />

      <!-- 服务端分页：只取当前页，避免整表渲染 -->
      <div v-if="results.total_count > 0" class="result-pagination">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="results.total_count"
          :page-sizes="[20, 50, 100]"
          layout="total, sizes, prev, pager, next, jumper"
          background
          @current-change="handlePageChange"
          @size-change="handleSizeChange"
        />
      </div>
    </el-card>

    <!-- 多股对比弹窗 -->
    <el-dialog
      v-model="showCompare"
      title="多股对比"
      width="80%"
      top="5vh"
      destroy-on-close
    >
      <el-table
        :data="compareData"
        border
        stripe
        v-if="selectedStocks.length > 0"
      >
        <el-table-column prop="field" label="指标" width="120" fixed />
        <el-table-column
          v-for="stock in selectedStocks"
          :key="stock['代码'] || stock['名称']"
          :label="stock['名称'] || stock['代码'] || '--'"
        >
          <template #default="{ row }">
            {{ row[stock['代码'] || stock['名称']] ?? '--' }}
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<script>
export default { name: 'StockScreener' }
</script>

<script setup>
/**
 * 智能选股页面
 *
 * 支持自然语言选股条件输入，快捷标签，条件参考，结果展示与多股对比。
 * 数据来源：后端 /api/v1/screener
 */
import { ref, computed, onActivated, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '@/api'
import {
  addStockToWatchlist,
  pickScreenerStockCode,
} from '@/utils/watchlist'

const router = useRouter()

// =========================================================================
// 状态
// =========================================================================
const query = ref('')
const searching = ref(false)
const showRef = ref(false)
const activeRefs = ref([])
const showCompare = ref(false)

const conditions = ref(null)
const results = ref({ stocks: [], columns: [], conditions: [], total_count: 0 })
const selectedStocks = ref([])
/** 选股表格「加自选」逐行 loading：key 为股票代码 */
const wlAdding = ref({})

// 分页与排序都交给后端，前端只持有当前请求参数
const page = ref(1)
const pageSize = ref(20)
const sortBy = ref('涨跌幅')
const sortOrder = ref('desc')

// =========================================================================
// 计算属性
// =========================================================================

/** 表头默认排序箭头与服务端默认排序（涨跌幅降序）保持一致 */
const defaultSort = computed(() => ({
  prop: sortBy.value,
  order: sortOrder.value === 'asc' ? 'ascending' : 'descending',
}))

const COLUMN_MIN_WIDTH = { 代码: 96, 名称: 132 }

function columnWidth(col) {
  return COLUMN_MIN_WIDTH[col.key] ?? 108
}

/** 数值列按后端给的精度补小数位，文本列原样展示 */
function formatCell(col, row) {
  const value = row[col.key]
  if (value === undefined || value === null || value === '') return '--'
  if (typeof value === 'number') {
    return col.digits ? value.toFixed(col.digits) : String(value)
  }
  return String(value)
}

/** 涨跌幅上红下绿 */
function cellClass(col, row) {
  if (col.key !== '涨跌幅') return ''
  const value = row[col.key]
  if (typeof value !== 'number' || value === 0) return ''
  return value > 0 ? 'text-up' : 'text-down'
}

function rowKey(row) {
  return row['代码'] || row['名称'] || ''
}

/** 将选中的股票转换为对比表格数据（字段名换成表头文案） */
const compareData = computed(() => {
  if (selectedStocks.value.length === 0) return []
  const labels = Object.fromEntries((results.value.columns || []).map(col => [col.key, col.label]))
  const present = new Set()
  for (const stock of selectedStocks.value) {
    Object.keys(stock).forEach(key => present.add(key))
  }
  const order = (results.value.columns || []).map(col => col.key)
  const fields = [
    ...order.filter(key => present.has(key)),
    ...[...present].filter(key => !order.includes(key)),
  ]
  return fields.map(field => {
    const row = { field: labels[field] || field }
    for (const stock of selectedStocks.value) {
      row[stock['代码'] || stock['名称']] = stock[field] ?? '--'
    }
    return row
  })
})

// =========================================================================
// 方法
// =========================================================================

/** 加载可用的筛选条件参考 */
async function loadConditions() {
  try {
    const res = await api.get('/screener/conditions')
    if (res.code === 0 && res.data) {
      conditions.value = res.data
    }
  } catch (e) {
    console.error('加载筛选条件失败:', e)
  }
}

// 分页器改页/改每页条数可能连续触发同一个请求，用序号丢弃过期响应
let requestSeq = 0

/** 按当前条件、页码与排序拉取一页结果 */
async function fetchResults() {
  const q = query.value.trim()
  if (!q) return null

  const seq = ++requestSeq
  searching.value = true
  try {
    const res = await api.post('/screener/search', null, {
      params: {
        query: q,
        page: page.value,
        page_size: pageSize.value,
        sort_by: sortBy.value,
        sort_order: sortOrder.value,
      },
    })
    if (seq !== requestSeq) return null
    if (res.code === 0 && res.data) {
      results.value = {
        stocks: res.data.stocks || [],
        columns: res.data.columns || [],
        conditions: res.data.conditions || [],
        total_count: res.data.total_count || 0,
      }
      // 后端会把越界页码收敛到最后一页
      page.value = res.data.page || 1
    } else {
      ElMessage.error(res.message || '选股失败')
    }
    return res
  } catch (e) {
    if (seq === requestSeq) {
      ElMessage.error('选股请求失败: ' + (e.message || '未知错误'))
    }
    return null
  } finally {
    if (seq === requestSeq) searching.value = false
  }
}

/** 执行选股：新条件回到第 1 页并清空已选 */
async function handleSearch() {
  const q = query.value.trim()
  if (!q) {
    ElMessage.warning('请输入选股条件')
    return
  }

  page.value = 1
  results.value = { stocks: [], columns: [], conditions: [], total_count: 0 }
  selectedStocks.value = []

  const res = await fetchResults()
  if (!res || res.code !== 0) return
  if (results.value.total_count === 0) {
    ElMessage.info('未找到符合条件的股票')
  } else {
    ElMessage.success(`筛选完成，共 ${results.value.total_count} 只股票`)
  }
}

/** 翻页只换页，不重置条件 */
function handlePageChange() {
  fetchResults()
}

function handleSizeChange() {
  page.value = 1
  fetchResults()
}

/** 表头排序交给后端处理（只有数值列会标 sortable） */
function handleSortChange({ prop, order }) {
  const nextBy = order ? prop : null
  const nextOrder = order === 'ascending' ? 'asc' : 'desc'
  if (nextBy === sortBy.value && nextOrder === sortOrder.value) return
  sortBy.value = nextBy
  sortOrder.value = nextOrder
  page.value = 1
  fetchResults()
}

/** 应用快捷条件示例 */
function applyExample(example) {
  query.value = example
  handleSearch()
}

/** 展开某类条件参考 */
function showExamples(cat) {
  showRef.value = true
  activeRefs.value = [cat.name]
}

/** 表格选中变化 */
function handleSelectionChange(selection) {
  selectedStocks.value = selection
}

/** 跳转到分析页面 */
function goToAnalysis(row) {
  const code = pickScreenerStockCode(row)
  if (code) {
    router.push(`/analysis/${code}`)
  }
}

/** 将选股结果加入妙想自选股 */
async function handleAddWatchlistRow(row) {
  let input = pickScreenerStockCode(row)
  if (!input) {
    input = String(row['名称'] ?? '').trim()
  }
  if (!input) {
    ElMessage.warning('无法识别该股票的代码或名称')
    return
  }
  wlAdding.value = { ...wlAdding.value, [input]: true }
  try {
    await addStockToWatchlist(input)
  } finally {
    const next = { ...wlAdding.value }
    delete next[input]
    wlAdding.value = next
  }
}

// =========================================================================
// 生命周期
// =========================================================================
onMounted(loadConditions)
// KeepAlive 首次激活与 mounted 都会触发，避免重复请求
onActivated(() => {
  if (!conditions.value) loadConditions()
})
</script>

<style scoped>
/* 结果表列多，占满内容区宽度，不再用 max-width 挤成窄条 */
.screener-page {
  width: 100%;
}

.page-header {
  margin-bottom: 20px;
}
.page-header h2 {
  margin: 0 0 4px 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--text-main);
}
.page-header .el-text {
  font-size: 13px;
  color: var(--text-muted);
}

/* 筛选面板 */
.filter-panel {
  margin-bottom: 16px;
}

.query-row {
  display: flex;
  gap: 12px;
  align-items: center;
}
.query-input {
  flex: 1;
}

.quick-tags {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  flex-wrap: wrap;
}
.tags-label {
  font-size: 12px;
  color: var(--text-muted);
}
.quick-tag {
  cursor: pointer;
}
.quick-tag:hover {
  opacity: 0.8;
}

.ref-collapse {
  margin-top: 12px;
}

.example-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.example-tag {
  cursor: pointer;
  font-size: 12px;
}
.example-tag:hover {
  color: var(--brand);
  border-color: var(--brand);
}

.toggle-ref {
  margin-top: 8px;
}

/* 结果面板 */
.result-panel {
  min-height: 200px;
}

.card-title {
  font-size: 15px;
  font-weight: 600;
}

.result-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.condition-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
}
.cond-tag {
  cursor: default;
}

/* 结果表格：数字等宽对齐，涨跌幅胶囊上红下绿 */
.result-table {
  width: 100%;
}
.result-table :deep(.cell) {
  font-variant-numeric: tabular-nums;
}
.text-up,
.text-down {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-weight: 600;
}
.text-up {
  color: var(--success);
  background: var(--success-bg);
}
.text-down {
  color: var(--danger);
  background: var(--danger-bg);
}

.result-pagination {
  display: flex;
  justify-content: flex-end;
  margin-top: 14px;
}
</style>
