<template>
  <el-drawer v-model="visible" :title="title" size="500px" @open="loadHistory">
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
import { ref, computed } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '@/api'

const props = defineProps({
  visible: { type: Boolean, default: false },
  type: { type: String, default: '' },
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

const title = computed(() => {
  const labels = {
    sentiment: '舆情分析历史',
    data_analysis: '数据分析历史',
    buffett: '巴菲特评估历史',
    chat: 'AI对话历史',
  }
  return labels[props.type] || '分析历史记录'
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

async function resumeSession(item) {
  try {
    const data = await loadSessionDetail(item)
    emit('session-selected', data)
    visible.value = false
  } catch (e) {
    console.error('恢复会话失败:', e)
    ElMessage.error('恢复会话失败')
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
  color: #c0c4cc;
  padding: 40px 0;
  font-size: 14px;
}

.history-search {
  margin-bottom: 12px;
}

.history-item {
  padding: 12px;
  margin-bottom: 8px;
  background: #fafafa;
  border-radius: 6px;
  border: 1px solid #ebeef5;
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
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.item-date {
  font-size: 12px;
  color: #c0c4cc;
}

.item-preview {
  font-size: 13px;
  color: #606266;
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
}
</style>
