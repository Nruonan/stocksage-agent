<template>
  <!-- inline 模式：右侧常驻面板；否则为抽屉 -->
  <div v-if="inline" class="history-inline-panel">
    <div class="history-search">
      <el-input
        v-model="searchQuery"
        placeholder="搜索对话"
        clearable
        @keyup.enter="runSearch"
        @clear="loadHistory"
      />
    </div>
    <div v-if="$slots.action" class="history-inline-action">
      <slot name="action" />
    </div>
    <div class="history-inline-label">历史对话</div>
    <div v-loading="loading" class="history-inline-body">
      <div v-if="items.length === 0 && !loading" class="empty">
        {{ searchMode ? '未找到匹配结果' : '暂无历史记录' }}
      </div>
      <!-- 只展示标题，点击继续该会话 -->
      <div
        v-for="item in items"
        :key="itemKey(item)"
        :class="['history-title-item', { 'is-active': isActiveItem(item) }]"
        role="button"
        tabindex="0"
        @click="handlePick(item)"
        @keyup.enter="handlePick(item)"
      >
        <span class="history-title-text">
          {{ item.title || item.stock_name || item.stock_code || '未命名对话' }}
        </span>
        <el-icon
          v-if="canDeleteItem(item)"
          class="history-title-del"
          @click.stop="deleteItem(item.id || item.source_id)"
        >
          <Delete />
        </el-icon>
      </div>
    </div>
  </div>

  <el-drawer v-else v-model="visible" :title="title" size="500px" @open="loadHistory">
    <div class="history-search">
      <el-input
        v-model="searchQuery"
        placeholder="搜索历史、产物和文件缓存"
        clearable
        @keyup.enter="runSearch"
        @clear="loadHistory"
      >
        <template #append>
          <el-button @click="runSearch" :loading="loading">搜索</el-button>
        </template>
      </el-input>
    </div>
    <div v-loading="loading">
      <div v-if="items.length === 0 && !loading" class="empty">
        {{ searchMode ? '未找到匹配结果' : '暂无历史记录' }}
      </div>
      <div v-for="item in items" :key="itemKey(item)" class="history-item">
        <div class="item-header">
          <el-tag :type="typeTag(item.type || item.analysis_type)" size="small">
            {{ itemLabel(item) }}
          </el-tag>
          <span class="item-title">{{ item.title || item.stock_name || item.stock_code || '--' }}</span>
          <span class="item-date">{{ item.date || formatDate(item.created_at) }}</span>
        </div>
        <div class="item-preview" v-html="previewContent(item.content || item.snippet)"></div>
        <div class="item-actions">
          <el-button size="small" text @click="viewDetail(item)">查看详情</el-button>
          <el-button
            v-if="canResumeSession(item)"
            size="small"
            text
            type="primary"
            @click="resumeSession(item)"
          >
            继续对话
          </el-button>
          <el-button
            v-if="canDeleteItem(item)"
            size="small"
            text
            type="danger"
            @click="deleteItem(item.id || item.source_id)"
          >
            删除
          </el-button>
        </div>
      </div>
    </div>
    <el-dialog v-model="detailVisible" :title="detailTitle" width="700px">
      <div class="detail-content" v-html="detailContent"></div>
    </el-dialog>
  </el-drawer>
</template>

<script>
export default { name: 'HistoryDrawer' }
</script>

<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete } from '@element-plus/icons-vue'
import api from '@/api'

const props = defineProps({
  visible: { type: Boolean, default: false },
  type: { type: String, default: '' },
  inline: { type: Boolean, default: false },
  /** 当前会话 id，用于高亮选中的历史项 */
  activeId: { type: [String, Number], default: '' },
})

const emit = defineEmits(['update:visible', 'session-selected'])

const visible = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

const loading = ref(false)
const items = ref([])
const detailVisible = ref(false)
const detailTitle = ref('')
const detailContent = ref('')
const searchQuery = ref('')
const searchMode = ref(false)
/** 当前高亮的会话项，点击立即生效，会话加载成功后由 activeId 同步 */
const activeKey = ref(String(props.activeId || ''))

watch(
  () => props.activeId,
  (v) => {
    activeKey.value = v ? String(v) : ''
  }
)
const title = computed(() => {
  const labels = {
    sentiment: '舆情分析历史',
    data_analysis: '数据分析历史',
    buffett: '巴菲特评估历史',
    chat: 'AI对话历史',
  }
  return labels[props.type] || '分析历史记录'
})

// inline 模式挂载即加载；抽屉模式由 @open 触发
onMounted(() => {
  if (props.inline) loadHistory()
})
async function loadHistory() {
  searchMode.value = false
  loading.value = true
  try {
    const res = props.type === 'chat'
      ? await api.get('/history/chat/sessions')
      : await api.get('/history/list', { params: props.type ? { type: props.type } : {} })
    if (res.code === 0 && res.data) {
      items.value = res.data.items || []
    }
  } catch (e) {
    console.error('加载历史记录失败:', e)
    ElMessage.error('加载历史记录失败')
  } finally {
    loading.value = false
  }
}

async function runSearch() {
  const q = searchQuery.value.trim()
  if (!q) {
    await loadHistory()
    return
  }
  loading.value = true
  searchMode.value = true
  try {
    const params = { q, limit: 30 }
    if (props.type) params.type = props.type
    const res = await api.get('/search', { params })
    if (res.code === 0 && res.data) {
      items.value = res.data.items || []
    }
  } catch (e) {
    console.error('搜索历史记录失败:', e)
    ElMessage.error('搜索失败')
  } finally {
    loading.value = false
  }
}

function typeLabel(type) {
  const labels = {
    sentiment: '舆情分析',
    data_analysis: '数据分析',
    buffett: '巴菲特评估',
    chat: 'AI对话',
  }
  return labels[type] || type
}

function sourceLabel(sourceType) {
  const labels = {
    history: '历史',
    conversation_session: '会话',
    artifact: '产物',
    cache: '缓存',
  }
  return labels[sourceType] || sourceType
}

function itemLabel(item) {
  if (item.source_type) {
    return `${sourceLabel(item.source_type)} / ${typeLabel(item.analysis_type)}`
  }
  return typeLabel(item.type)
}

function itemKey(item) {
  return `${item.source_type || 'history'}-${item.id || item.source_id}`
}

/** 会话项的会话 id（需与 ChatAssistant 的 sessionId 对齐，用于高亮） */
function itemSessionId(item) {
  return String(item.extra?.session_id || item.source_id || item.id || '')
}

function isActiveItem(item) {
  return !!activeKey.value && itemSessionId(item) === activeKey.value
}

function canDeleteItem(item) {
  if (item.source_type === 'conversation_session') return false
  return !searchMode.value || item.source_type === 'history'
}

function canResumeSession(item) {
  return item.source_type === 'conversation_session' || item.analysis_type === 'chat'
}

function formatDate(value) {
  if (!value) return ''
  return String(value).slice(0, 10)
}

function typeTag(type) {
  const tags = {
    sentiment: 'warning',
    data_analysis: 'primary',
    buffett: 'danger',
    chat: 'success',
  }
  return tags[type] || 'info'
}

function previewContent(content) {
  if (!content) return ''
  const text = content.substring(0, 150)
  return formatRichText(text)
}

async function viewDetail(item) {
  detailTitle.value = item.title || '分析详情'
  detailContent.value = formatRichText(item.content || item.snippet || '')
  detailVisible.value = true
  if (item.source_type === 'conversation_session') {
    try {
      const data = await loadSessionDetail(item)
      detailTitle.value = data.session?.title || detailTitle.value
      detailContent.value = formatRichText(data.content || '')
    } catch (e) {
      console.error('加载会话详情失败:', e)
      ElMessage.error('加载会话详情失败')
    }
    return
  }
  const sourceType = item.source_type || 'history'
  if (sourceType !== 'history') return
  try {
    const recordId = item.source_id || item.id
    if (!recordId) return
    const res = await api.get(`/history/${recordId}`)
    if (res.code === 0 && res.data) {
      detailTitle.value = res.data.title || detailTitle.value
      detailContent.value = formatRichText(res.data.content || '')
    }
  } catch (e) {
    console.error('加载历史详情失败:', e)
  }
}

async function loadSessionDetail(item) {
  const sessionId = item.extra?.session_id || item.source_id
  if (!sessionId) throw new Error('missing session id')
  const res = await api.get(`/search/session/${sessionId}`)
  if (res.code !== 0 || !res.data) throw new Error(res.message || '加载失败')
  return res.data
}

/** 点击历史项：先立即高亮，再加载会话；失败则回退到原选中项 */
async function handlePick(item) {
  const prev = activeKey.value
  activeKey.value = itemSessionId(item)
  const ok = await resumeSession(item)
  if (!ok) activeKey.value = prev
}

async function resumeSession(item) {
  try {
    const data = await loadSessionDetail(item)
    emit('session-selected', data)
    visible.value = false
    return true
  } catch (e) {
    console.error('恢复会话失败:', e)
    ElMessage.error('恢复会话失败')
    return false
  }
}

function escapeHtml(value) {
  return String(value || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function formatRichText(value) {
  return escapeHtml(value)
    .replace(/\n/g, '<br>')
    .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
}

async function deleteItem(id) {
  try {
    await ElMessageBox.confirm('确定删除这条历史记录？', '确认删除', { type: 'warning' })
    await api.delete(`/history/${id}`)
    ElMessage.success('已删除')
    loadHistory()
  } catch {
    // cancelled
  }
}
</script>

<style scoped>
.empty {
  text-align: center;
  color: var(--text-faint);
  padding: 40px 0;
  font-size: 15px;
}

.history-search {
  margin-bottom: 12px;
}

.history-item {
  padding: 12px;
  margin-bottom: 8px;
  background: var(--surface-muted);
  border-radius: 6px;
  border: 1px solid var(--line-soft);
}

.item-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.item-title {
  font-weight: 500;
  font-size: 14px;
  color: var(--text-main);
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.item-date {
  font-size: 12px;
  color: var(--text-faint);
}

.item-preview {
  font-size: 13px;
  color: var(--text-muted);
  line-height: 1.5;
  max-height: 60px;
  overflow: hidden;
}

.item-actions {
  display: flex;
  gap: 4px;
  margin-top: 8px;
}

.detail-content {
  max-height: 500px;
  overflow-y: auto;
  line-height: 1.8;
  font-size: 14px;
  color: var(--text-regular);
}

/* 左侧常驻历史面板（DeepSeek 风浅灰侧栏） */
.history-inline-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  /* 毛玻璃侧栏 */
  background: rgba(255, 255, 255, 0.52);
  backdrop-filter: blur(22px) saturate(180%);
  -webkit-backdrop-filter: blur(22px) saturate(180%);
  border-right: 1px solid rgba(255, 255, 255, 0.7);
  box-shadow: inset -1px 0 0 rgba(15, 23, 42, 0.05);
  padding: 16px 12px 10px;
  overflow: hidden;
}

.history-search :deep(.el-input__wrapper) {
  min-height: 42px;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.85);
  box-shadow: inset 0 0 0 1px rgba(15, 23, 42, 0.08);
}

.history-search :deep(.el-input__inner) {
  font-size: 15px;
}

.history-search :deep(.el-input__wrapper.is-focus) {
  background: #ffffff;
  box-shadow: inset 0 0 0 1px rgba(15, 23, 42, 0.18);
}

.history-inline-action {
  margin-top: 12px;
}

.history-inline-label {
  padding: 18px 8px 8px;
  font-size: 13px;
  font-weight: 600;
  color: #8a8f99;
  letter-spacing: 0.02em;
}

.history-inline-body {
  flex: 1;
  overflow-y: auto;
  min-height: 0;
}

.history-inline-body::-webkit-scrollbar {
  width: 6px;
}

.history-inline-body::-webkit-scrollbar-thumb {
  background: #dcdfe4;
  border-radius: 999px;
}

.history-inline-body::-webkit-scrollbar-track {
  background: transparent;
}

/* 会话列表项：只显示标题，点击继续对话 */
.history-title-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 9px;
  margin-bottom: 2px;
  border-radius: 8px;
  font-size: 15px;
  color: #3f4451;
  cursor: pointer;
  transition: background 0.15s, color 0.15s, box-shadow 0.15s, transform 0.08s;
}

.history-title-item:hover {
  background: rgba(255, 255, 255, 0.72);
}

/* 选中态：金色高亮 + 左侧强调条，点击有明确反馈 */
.history-title-item.is-active {
  color: #7a5c02;
  background: linear-gradient(90deg, rgba(240, 185, 11, 0.3), rgba(240, 185, 11, 0.1));
  box-shadow: inset 0 0 0 1px rgba(240, 185, 11, 0.45), inset 3px 0 0 var(--brand);
  font-weight: 600;
}

.history-title-item:active {
  transform: scale(0.985);
}

.history-title-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-title-del {
  flex-shrink: 0;
  color: #a3a8b3;
  opacity: 0;
  transition: opacity 0.15s, color 0.15s;
}

.history-title-item:hover .history-title-del {
  opacity: 1;
}

.history-title-del:hover {
  color: #e5484d;
}
</style>
