<template>
  <div class="chat-assistant" :class="{ 'is-general': props.context === 'general' }">
    <aside class="chat-history-side">
      <HistoryDrawer
        inline
        type="chat"
        :active-id="sessionId || ''"
        @session-selected="loadSessionFromHistory"
      >
        <template #action>
          <button class="new-chat-btn" type="button" @click="startNewChat" :disabled="isStreaming">
            <el-icon><Plus /></el-icon>
            <span>开启新对话</span>
          </button>
        </template>
      </HistoryDrawer>
    </aside>

    <div class="chat-main">
      <div class="chat-toolbar">
        <div class="chat-heading">
          <span class="chat-title">{{ contextTitle }}</span>
          <span class="chat-subtitle">{{ contextSubtitle }}</span>
        </div>
        <div class="chat-toolbar-actions">
          <el-tooltip content="清空对话" placement="bottom">
            <span class="action-tooltip-wrap">
              <el-button size="small" circle text @click="clearChat" :disabled="isStreaming">
                <el-icon><Delete /></el-icon>
              </el-button>
            </span>
          </el-tooltip>
        </div>
      </div>

      <div class="chat-messages" ref="msgContainer">
        <div v-if="messages.length === 0 && !isStreaming" class="chat-empty">
          <div class="chat-empty-title">有什么可以帮你的？</div>
          <div class="chat-empty-desc">{{ contextSubtitle }}</div>
        </div>

        <div
          v-for="(msg, idx) in messages"
          :key="idx"
          :class="['msg-item', msg.role]"
        >
          <el-avatar :size="34" class="msg-avatar" :class="msg.role">
            <el-icon v-if="msg.role === 'user'"><UserFilled /></el-icon>
            <el-icon v-else><ChatDotRound /></el-icon>
          </el-avatar>
          <div class="msg-content">
            <div class="msg-meta">{{ msg.role === 'user' ? '你' : assistantLabel }}</div>
            <div v-if="msg.trace && msg.trace.length" class="msg-trace">
              <div class="msg-trace-header" @click="msg.traceExpanded = !msg.traceExpanded">
                <span>思考过程（{{ msg.trace.length }} 步）</span>
                <el-icon :class="{ 'is-reversed': msg.traceExpanded }"><ArrowDown /></el-icon>
              </div>
              <div v-show="msg.traceExpanded" class="msg-trace-body">
                <div v-for="(block, tidx) in msg.trace" :key="tidx" class="msg-trace-item">
                  <div class="msg-trace-title">{{ tidx + 1 }}. {{ block.title }}</div>
                  <div class="msg-trace-content">{{ block.content }}</div>
                </div>
              </div>
            </div>
            <div class="msg-text" v-html="renderMarkdown(msg.content)"></div>
            <ChatRecommendation v-if="msg.recommendation" :data="msg.recommendation" />
            <ChatEvidence :items="msg.evidence || []" />
          </div>
        </div>

        <div v-if="isStreaming" class="msg-item assistant">
          <el-avatar :size="34" class="msg-avatar assistant">
            <el-icon><ChatDotRound /></el-icon>
          </el-avatar>
          <div class="msg-content">
            <div class="msg-meta">{{ assistantLabel }}</div>
            <div v-if="currentThinking" class="msg-thinking">
              <el-icon class="is-loading"><Loading /></el-icon> {{ currentThinking }}
            </div>
            <div v-if="traceBlocks.length" class="msg-trace">
              <div class="msg-trace-header" @click="traceExpanded = !traceExpanded">
                <el-icon class="is-loading" v-if="!streamingContent"><Loading /></el-icon>
                <span>思考过程（{{ traceBlocks.length }} 步）</span>
                <el-icon :class="{ 'is-reversed': traceExpanded }"><ArrowDown /></el-icon>
              </div>
              <div v-show="traceExpanded" class="msg-trace-body">
                <div v-for="(block, idx) in traceBlocks" :key="idx" class="msg-trace-item">
                  <div class="msg-trace-title">{{ idx + 1 }}. {{ block.title }}</div>
                  <div class="msg-trace-content">{{ block.content }}</div>
                </div>
              </div>
            </div>
            <div v-if="streamingContent" class="msg-text streaming-text" v-html="renderMarkdown(streamingContent)"></div>
            <ChatRecommendation v-if="currentRecommendation" :data="currentRecommendation" />
            <ChatEvidence v-if="currentEvidence.length" :items="currentEvidence" />
            <div v-if="currentEmotion" class="msg-emotion">{{ currentEmotion }}</div>
          </div>
        </div>
      </div>

      <!-- 通用对话：标的上下文行，可自行搜索选择或清除 -->
      <div v-if="props.context === 'general'" class="stock-context-row">
        <template v-if="stockCodeAvailable">
          <el-tag size="large" closable @close="clearStockContext">
            <span class="stock-context-name">{{ stockName || '未命名标的' }}</span>
            <span class="stock-context-code">{{ props.stockCode }}</span>
          </el-tag>
        </template>
        <template v-else>
          <el-input
            v-model="stockSearchInput"
            placeholder="选择标的（可选）：600519 / 贵州茅台 / 00700 / AAPL，回车搜索"
            size="default"
            clearable
            @keyup.enter="searchStockCandidates"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
          <el-button
            class="stock-search-btn"
            size="default"
            :loading="stockSearchLoading"
            @click="searchStockCandidates"
          >
            搜索
          </el-button>
        </template>
        <!-- 名称/代码联想列表（A股名称、港股/美股代码），与个股页搜索逻辑一致 -->
        <div v-if="stockSearchResults.length" class="stock-search-results">
          <div
            v-for="item in stockSearchResults"
            :key="item.storage_code"
            class="stock-search-result"
            @click="pickStockCandidate(item)"
          >
            <el-tag size="small" type="info">{{ stockMarketLabel(item.market) }}</el-tag>
            <span class="stock-result-code">{{ item.code }}</span>
            <span class="stock-result-name">{{ item.name || '—' }}</span>
          </div>
        </div>
      </div>

      <div class="chat-input-area">
        <div class="chat-input-row">
          <div class="chat-input-box">
          <el-input
            v-model="inputText"
            class="chat-input"
            placeholder="给助手发送消息，Enter 发送"
            @keyup.enter.exact="sendMessage"
            :disabled="isStreaming"
            clearable
          >
            <template #suffix>
              <el-button
                v-if="isStreaming"
                circle
                size="small"
                type="danger"
                @click="stopGeneration"
              >
                <el-icon><Promotion /></el-icon>
              </el-button>
              <el-button
                v-else
                circle
                size="small"
                type="primary"
                @click="sendMessage"
                :disabled="!inputText.trim()"
              >
                <el-icon><Promotion /></el-icon>
              </el-button>
            </template>
          </el-input>
          </div>
          <el-tooltip
            v-if="props.context === 'general'"
            :content="deepResearchEnabled ? '关闭深度研究（约 1~3 分钟，多智能体并行分析）' : (stockCodeAvailable ? '开启深度研究（约 1~3 分钟，多智能体并行分析）' : '开启深度研究前请先在下方选择标的')"
            placement="top"
          >
            <button
              class="tool-chip"
              :class="{ 'is-on': deepResearchEnabled }"
              type="button"
              :disabled="isStreaming || !stockCodeAvailable"
              @click="deepResearchEnabled = !deepResearchEnabled"
            >
              <el-icon><DataAnalysis /></el-icon>
              <span>深度研究</span>
            </button>
          </el-tooltip>
          <el-tooltip
            v-if="props.context === 'general'"
            :content="buffettToolEnabled ? '关闭巴菲特工具' : '启用巴菲特工具'"
            placement="top"
          >
            <button
              class="tool-chip"
              :class="{ 'is-on': buffettToolEnabled }"
              type="button"
              :disabled="isStreaming"
              @click="buffettToolEnabled = !buffettToolEnabled"
            >
              <el-icon><MagicStick /></el-icon>
              <span>巴菲特</span>
            </button>
          </el-tooltip>
        </div>
        <div class="chat-footer">
          <span class="session-indicator">
            <el-icon><Connection /></el-icon>
            {{ sessionLabel }}
          </span>
          <span class="chat-state" :class="{ 'is-active': isStreaming }">
            {{ isStreaming ? '模型生成中' : '可继续提问' }}
          </span>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
export default { name: 'ChatAssistant' }
</script>

<script setup>
import { computed, ref, nextTick, watch, onMounted, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { renderMarkdown } from '@/utils/markdown'
import {
  ArrowDown,
  ChatDotRound,
  Connection,
  DataAnalysis,
  Delete,
  MagicStick,
  Plus,
  Promotion,
  Search,
  UserFilled,
} from '@element-plus/icons-vue'
import { createChatChannel } from '@/api/chatWs'
import api from '@/api'
import { scopedStorageKey } from '@/utils/auth'
import HistoryDrawer from './HistoryDrawer.vue'
import ChatEvidence from './ChatEvidence.vue'
import ChatRecommendation from './ChatRecommendation.vue'

const props = defineProps({
  stockCode: { type: String, default: '' },
  stockName: { type: String, default: '' },
  context: { type: String, default: 'stock' },
  /** 当前是否在「AI对话助手」标签页（用于首次进入时展示问候语） */
  chatVisible: { type: Boolean, default: false },
})

const inputText = ref('')
const messages = ref([])
const isStreaming = ref(false)
const streamingContent = ref('')
const currentThinking = ref('')
const currentEmotion = ref('')
const traceBlocks = ref([])
const currentEvidence = ref([])
const currentRecommendation = ref(null)
const traceExpanded = ref(true)
const msgContainer = ref(null)
// 会话 ID 持久化到 sessionStorage（按用户隔离），刷新后仍能续接同一会话
const CHAT_SESSION_STORAGE_KEY = 'stock_analyzer_chat_session_id'

function readStoredSessionId() {
  try {
    const raw = sessionStorage.getItem(scopedStorageKey(CHAT_SESSION_STORAGE_KEY))
    const id = Number(raw)
    return Number.isFinite(id) && id > 0 ? id : null
  } catch {
    return null
  }
}

function persistSessionId(id) {
  try {
    const key = scopedStorageKey(CHAT_SESSION_STORAGE_KEY)
    if (id) sessionStorage.setItem(key, String(id))
    else sessionStorage.removeItem(key)
  } catch {
    /* 隐私模式下不可用，忽略 */
  }
}

function applySessionId(id) {
  const next = id || null
  sessionId.value = next
  persistSessionId(next)
}

const sessionId = ref(readStoredSessionId())
const buffettToolEnabled = ref(false)
// 深度研究开关：需先选定标的（无标的代码时置灰），显式触发走深通道
const deepResearchEnabled = ref(false)
const stockCodeAvailable = computed(() => Boolean((props.stockCode || '').trim()))
const deepModeActive = computed(() => deepResearchEnabled.value && stockCodeAvailable.value)
const selectedTools = computed(() =>
  props.context === 'general' && buffettToolEnabled.value ? ['buffett'] : []
)

// —— 通用对话：标的选择（输入框上方搜索行），route query 仅作初始值 ——
const emit = defineEmits(['stock-context-change'])
const stockSearchInput = ref('')
const stockSearchLoading = ref(false)
const stockSearchResults = ref([])

const STOCK_MARKET_LABELS = { cn: 'A股', hk: '港股', us: '美股' }

function stockMarketLabel(market) {
  return STOCK_MARKET_LABELS[market] || market
}

/** 与个股页一致的输入解析：显式前缀 / 6 位数字 / 裸 ticker → 内部 storage code */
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

function unwrapData(res) {
  return res?.data?.data ?? res?.data ?? null
}

/** 搜索标的：能直接解析成代码就选定为上下文；否则走 /market/search 给联想列表 */
async function searchStockCandidates() {
  const raw = String(stockSearchInput.value || '').trim()
  if (!raw || stockSearchLoading.value) return

  const resolved = resolveStockInput(raw, 'auto')
  if (resolved) {
    stockSearchResults.value = []
    stockSearchInput.value = ''
    emitStockContext(resolved.code, resolved.market, '')
    return
  }

  stockSearchLoading.value = true
  try {
    const res = await api.get('/market/search', { params: { q: raw, market: 'auto', limit: 8 } })
    const data = unwrapData(res) || {}
    stockSearchResults.value = data.items || []
    if (!stockSearchResults.value.length) {
      ElMessage.warning(`未找到「${raw}」，可尝试直接输入代码（如 600519 / 00700 / AAPL）`)
    } else if (stockSearchResults.value.length === 1) {
      pickStockCandidate(stockSearchResults.value[0])
    }
  } catch (e) {
    ElMessage.error('搜索失败：' + (e.message || '未知错误'))
  } finally {
    stockSearchLoading.value = false
  }
}

/** 选中联想项 → 上报为当前标的 */
function pickStockCandidate(item) {
  stockSearchResults.value = []
  stockSearchInput.value = ''
  emitStockContext(item.storage_code, item.market, item.name || '')
}

/** 选中后上报给页面，由页面更新 route query 与标题 */
function emitStockContext(code, market, name) {
  const label = String(name || STOCK_MARKET_LABELS[market] || '').trim()
  emit('stock-context-change', { code: String(code || ''), name: label })
}

/** 清除标的上下文，回到纯通用聊天 */
function clearStockContext() {
  emit('stock-context-change', { code: '', name: '' })
}
const assistantLabel = computed(() =>
  props.context === 'general' ? '金融助手' : '个股助手'
)
const contextTitle = computed(() =>
  props.context === 'general' ? '通用金融聊天' : 'AI 对话助手'
)
const contextSubtitle = computed(() => {
  const name = (props.stockName || '').trim()
  const code = (props.stockCode || '').trim()
  const stockText = name && code ? `${name}（${code}）` : code
  if (props.context === 'general') {
    return stockText
      ? `当前标的 ${stockText}，可围绕它继续追问`
      : '围绕市场、行业、资产配置和风险控制进行连续对话'
  }
  if (stockText) return `${stockText} 的上下文对话`
  return '结合当前个股页面上下文进行分析'
})
const sessionLabel = computed(() =>
  sessionId.value ? `会话 #${sessionId.value}` : '新会话'
)

// WebSocket 通道：组件级单例，卸载时关闭。
// 用事件转发而非直接引用 handleChatEvent，避免 const 在 function 声明前初始化时的 TDZ 问题。
const chatChannel = createChatChannel({
  onEvent: (event) => handleChatEvent(event),
  onStateChange: (state) => {
    if (state === 'failed') {
      ElMessage.error('对话连接失败，请稍后重试')
    }
  },
})
const currentMsgId = ref('')

onBeforeUnmount(() => {
  chatChannel.close()
})

function stopGeneration() {
  if (currentMsgId.value) {
    chatChannel.cancel(currentMsgId.value)
  }
}

function buildGreetingText() {
  const name = (props.stockName || '').trim()
  const code = (props.stockCode || '').trim()
  const stockText = name && code ? `${name}（${code}）` : code
  if (props.context === 'general') {
    const ctx = stockText
      ? `已从个股页带入标的 **${stockText}**，可以直接问它近期的行情、财务、舆情与风险。\n\n`
      : ''
    return (
      '您好！我是通用金融聊天助手。' +
      '我可以结合您的投资偏好，讨论市场、行业、资产配置、风险控制和投资方法。\n\n' +
      ctx +
      '请直接输入问题，例如：**按我的偏好，最近应该关注哪些风险？**'
    )
  }
  const ctx = stockText ? `当前正在查看 **${stockText}**。` : ''
  return (
    `您好！我是 AI 对话助手。${ctx ? ctx + ' ' : ''}` +
    '我可以帮您分析舆情与财务数据、提供投资参考与风险提示、解答股票相关问题。\n\n' +
    '请直接在下方输入您的问题，例如：**分析该股的投资价值与主要风险**。'
  )
}

function seedGreeting() {
  if (messages.value.length > 0) return
  messages.value.push({ role: 'assistant', content: buildGreetingText(), ephemeral: true })
  scrollToBottom()
}

watch(
  () => props.chatVisible,
  (visible) => {
    if (visible) seedGreeting()
  }
)

onMounted(() => {
  if (props.chatVisible) seedGreeting()
})


async function sendMessage() {
  const text = inputText.value.trim()
  if (!text || isStreaming.value) return

  messages.value.push({ role: 'user', content: text })
  inputText.value = ''
  isStreaming.value = true
  streamingContent.value = ''
  currentThinking.value = ''
  currentEmotion.value = ''
  traceBlocks.value = []
  currentEvidence.value = []
  currentRecommendation.value = null
  scrollToBottom()

  currentMsgId.value = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`

  try {
    await chatChannel.send({
      id: currentMsgId.value,
      content: text,
      mode: deepModeActive.value ? 'deep' : (props.context === 'general' ? 'general' : 'analysis'),
      stock_code: props.stockCode,
      stock_name: props.stockName,
      selected_tools: selectedTools.value,
      session_id: sessionId.value,
      history: messages.value
        .slice(0, -1)
        .filter((msg) => !msg.ephemeral)
        .slice(-12)
        .map(({ role, content }) => ({ role, content })),
    })

    const assistantText = (streamingContent.value || '').trim()
    if (assistantText) {
      const traceSnapshot = traceBlocks.value.length ? [...traceBlocks.value] : null
      const evidenceSnapshot = currentEvidence.value.length ? [...currentEvidence.value] : null
      messages.value.push({
        role: 'assistant',
        content: assistantText,
        trace: traceSnapshot,
        traceExpanded: false,
        evidence: evidenceSnapshot,
        recommendation: currentRecommendation.value,
      })
    } else if (traceBlocks.value.length || currentEvidence.value.length || currentRecommendation.value) {
      // 整轮没有任何正文（如模型空回复）但过程有产出：把 trace/evidence 落成消息，
      // 避免「看起来什么都没发生、会话消息也没了」
      const traceSnapshot = traceBlocks.value.length ? [...traceBlocks.value] : null
      const evidenceSnapshot = currentEvidence.value.length ? [...currentEvidence.value] : null
      messages.value.push({
        role: 'assistant',
        content: '（本轮没有生成正文内容，以下是执行过程记录。）',
        trace: traceSnapshot,
        traceExpanded: true,
        evidence: evidenceSnapshot,
        recommendation: currentRecommendation.value,
      })
    }
  } catch (e) {
    // 中断/断连时保留已经流出的内容，避免用户看着答案凭空消失
    const partial = (streamingContent.value || '').trim()
    if (partial) {
      messages.value.push({
        role: 'assistant',
        content: `${partial}\n\n（回答中断，未完整结束）`,
        trace: null,
        traceExpanded: false,
        recommendation: currentRecommendation.value,
      })
    } else if (traceBlocks.value.length) {
      messages.value.push({
        role: 'assistant',
        content: '（回答中断，未生成正文；以下为执行过程记录。）',
        trace: [...traceBlocks.value],
        traceExpanded: true,
        recommendation: currentRecommendation.value,
      })
    }
    ElMessage.error('对话失败: ' + (e.message || '未知错误'))
  } finally {
    isStreaming.value = false
    streamingContent.value = ''
    currentThinking.value = ''
    currentEmotion.value = ''
    currentMsgId.value = ''
    traceBlocks.value = []
    currentEvidence.value = []
    currentRecommendation.value = null
    traceExpanded.value = true
  }
}

function handleChatEvent(event) {
  switch (event.type) {
    case 'session.ready':
      if (event.session_id) {
        applySessionId(event.session_id)
      }
      break
    case 'chat.thinking':
      currentThinking.value = event.content
      break
    case 'chat.emotional':
      currentEmotion.value = event.content
      break
    case 'chat.status':
      currentThinking.value = event.content
      break
    case 'chat.trace':
      if (event.stage === 'llm_start') {
        currentThinking.value = `调用模型: ${event.provider}/${event.model}`
      } else if (event.stage === 'llm_done') {
        currentThinking.value = `模型完成: ${event.duration_ms || 0}ms`
      } else {
        appendTraceEvent(event)
      }
      break
    case 'chat.tool_start':
    case 'chat.tool_result':
    case 'chat.tool_retry':
      appendTraceEvent(event)
      break
    case 'chat.evidence':
      currentEvidence.value = Array.isArray(event.items) ? event.items : []
      break
    case 'chat.recommendation':
      currentRecommendation.value = {
        candidates: Array.isArray(event.candidates) ? event.candidates : [],
        as_of: event.as_of || '',
        filters_applied: event.filters_applied || [],
        degraded: event.degraded || '',
        disclaimer: event.disclaimer || '',
      }
      break
    case 'chat.delta':
      streamingContent.value += event.content || event.text || ''
      break
    case 'chat.summary':
      streamingContent.value += '\n\n**总结**：' + (event.content || '') + '\n'
      break
    case 'session.resumed':
      // 断线重连后续接同一轮回答，已收到的增量由 seq 去重，这里只提示状态
      currentThinking.value = '连接已恢复，继续接收回答…'
      break
    case 'chat.done':
      currentThinking.value = ''
      break
    case 'error':
      streamingContent.value += '\n\n' + (event.content || event.message || '发生错误')
      break
  }
  scrollToBottom()
}

function clearChat() {
  applySessionId(null)
  messages.value = []
  streamingContent.value = ''
  traceBlocks.value = []
  currentEvidence.value = []
  currentRecommendation.value = null
  currentThinking.value = ''
  currentEmotion.value = ''
  seedGreeting()
}

function startNewChat() {
  applySessionId(null)
  messages.value = []
  streamingContent.value = ''
  currentThinking.value = ''
  currentEmotion.value = ''
  traceBlocks.value = []
  currentEvidence.value = []
  currentRecommendation.value = null
  seedGreeting()
}

// 深通道 trace 分组图标（stage → 标签），与 docs/deep-research-multi-agent-design.md 第七节对应
const TRACE_STAGE_TAGS = {
  agent: '🧩 分析师',
  review: '🛡 红队',
  arbitration: '⚖ 仲裁',
  evidence: '📚 证据',
}

function appendTraceEvent(event) {
  const title = (event.title || '过程记录').trim()
  const content = (event.content || '').trim()
  if (!content) return
  const stageTag = TRACE_STAGE_TAGS[event.stage]
  traceBlocks.value.push({
    stage: event.stage || '',
    title: stageTag ? `${stageTag}｜${title}` : title,
    content,
  })
}

function loadSessionFromHistory(payload) {
  const session = payload?.session || {}
  const sessionMessages = Array.isArray(payload?.messages) ? payload.messages : []
  applySessionId(session.id || payload?.session_id || null)
  messages.value = sessionMessages
    .filter((msg) => msg.role === 'user' || msg.role === 'assistant')
    .map((msg) => ({ role: msg.role, content: msg.content || '' }))
    .filter((msg) => msg.content.trim())
  streamingContent.value = ''
  currentThinking.value = ''
  currentEmotion.value = ''
  traceBlocks.value = []
  currentEvidence.value = []
  currentRecommendation.value = null
  if (messages.value.length === 0) {
    seedGreeting()
  }
  scrollToBottom()
}

function scrollToBottom() {
  nextTick(() => {
    if (msgContainer.value) {
      msgContainer.value.scrollTop = msgContainer.value.scrollHeight
    }
  })
}
</script>

<style scoped>
/* DeepSeek 风聊天界面：白底、无头像、用户浅灰气泡、AI 纯文本、悬浮圆角输入框 */
.chat-assistant {
  display: flex;
  height: 100%;
  min-height: 520px;
  color: #1a1a1a;
  background: linear-gradient(135deg, #ffffff 0%, #f5f8fd 48%, #fdf9ef 100%);
  border: 1px solid #ececec;
  border-radius: var(--radius);
  overflow: hidden;
}

.chat-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: #ffffff;
}

/* 左侧常驻历史栏 */
.chat-history-side {
  width: 280px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
}

.chat-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 24px;
  background: #ffffff;
}

.chat-heading {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.chat-title {
  color: #1a1a1a;
  font-size: 20px;
  font-weight: 700;
  letter-spacing: 0.01em;
  white-space: nowrap;
}

.chat-subtitle {
  overflow: hidden;
  color: #8a8f99;
  font-size: 15px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.action-tooltip-wrap {
  display: inline-flex;
}

.chat-messages {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  overflow-y: auto;
  padding: 8px 24px 24px;
  background: #ffffff;
  scrollbar-width: thin;
  scrollbar-color: #e5e5e5 transparent;
}

.chat-messages::-webkit-scrollbar {
  width: 8px;
}

.chat-messages::-webkit-scrollbar-thumb {
  background: #e0e0e0;
  border-radius: 999px;
}

.chat-messages::-webkit-scrollbar-track {
  background: transparent;
}

/* 空状态：居中问候语 */
.chat-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex: 1;
  padding-bottom: 60px;
  text-align: center;
}

.chat-empty-title {
  font-size: 29px;
  font-weight: 600;
  color: #1a1a1a;
}

.chat-empty-desc {
  font-size: 16px;
  color: #9b9b9b;
}

/* 消息：双方各有头像与气泡 */
.msg-item {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  width: 100%;
  max-width: 1000px;
  margin: 0 auto 22px;
  flex-shrink: 0;
}

.msg-item.user {
  flex-direction: row-reverse;
}

.msg-avatar {
  flex-shrink: 0;
  border-radius: 50%;
  font-size: 17px;
}

.msg-avatar.user {
  color: #5b6472;
  background: #eceef3;
  border: 1px solid #e2e5eb;
}

.msg-avatar.assistant {
  color: #ffffff;
  background: linear-gradient(135deg, #f0b90b, #d9a406);
  box-shadow: 0 2px 8px rgba(217, 164, 6, 0.28);
}

/* 内容占满剩余宽度：用户消息靠右对齐，避免气泡漂移 */
.msg-content {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
}

.msg-item.user .msg-content {
  align-items: flex-end;
}

.msg-meta {
  margin-bottom: 6px;
  color: #9b9b9b;
  font-size: 13px;
  line-height: 1.2;
}

.msg-text {
  max-width: 100%;
  font-size: 18px;
  line-height: 1.8;
  text-align: left;
  word-break: break-word;
  border-radius: 14px;
  padding: 14px 18px;
}

.msg-item.user .msg-text {
  max-width: 760px;
  color: #3a2f07;
  background: #fdf6e3;
  border: 1px solid #f2e4b8;
  border-top-right-radius: 4px;
}

.msg-item.assistant .msg-text {
  color: #1a1a1a;
  background: #f7f8fa;
  border: 1px solid #eceef1;
  border-top-left-radius: 4px;
}

.msg-text :deep(h1),
.msg-text :deep(h2),
.msg-text :deep(h3),
.msg-text :deep(h4) {
  margin: 16px 0 8px;
  font-weight: 600;
  line-height: 1.4;
}

.msg-text :deep(h1) { font-size: 24px; }
.msg-text :deep(h2) { font-size: 22px; }
.msg-text :deep(h3) { font-size: 20px; }
.msg-text :deep(h4) { font-size: 18px; }

.msg-text :deep(p) {
  margin: 8px 0;
}

.msg-text :deep(> :first-child) {
  margin-top: 0;
}

.msg-text :deep(> :last-child) {
  margin-bottom: 0;
}

.msg-text :deep(ul),
.msg-text :deep(ol) {
  margin: 8px 0;
  padding-left: 22px;
}

.msg-text :deep(li) {
  margin: 4px 0;
}

.msg-text :deep(li > p) {
  margin: 0;
}

.msg-text :deep(blockquote) {
  margin: 10px 0;
  padding: 8px 14px;
  color: #4b4b4b;
  background: #f7f8fa;
  border-left: 3px solid #d7d7d7;
  border-radius: 0 8px 8px 0;
}

.msg-text :deep(pre) {
  margin: 12px 0;
  padding: 14px;
  overflow-x: auto;
  color: #e6edf3;
  background: #1e1e1e;
  border-radius: 10px;
  white-space: pre;
}

.msg-text :deep(code) {
  padding: 2px 5px;
  font-family: Consolas, Monaco, monospace;
  font-size: 13px;
  color: #d6336c;
  background: #f5f6f8;
  border-radius: 4px;
}

.msg-text :deep(pre code) {
  padding: 0;
  color: inherit;
  background: transparent;
}

.msg-text :deep(a) {
  color: #4d6bfe;
  text-decoration: none;
}

.msg-text :deep(a:hover) {
  text-decoration: underline;
}

.msg-text :deep(table) {
  display: block;
  width: 100%;
  margin: 12px 0;
  overflow-x: auto;
  border-collapse: collapse;
  font-size: 15px;
}

.msg-text :deep(th),
.msg-text :deep(td) {
  padding: 8px 12px;
  border: 1px solid #ececec;
  text-align: left;
  white-space: nowrap;
}

.msg-text :deep(th) {
  background: #f7f8fa;
  font-weight: 600;
}

.msg-text :deep(hr) {
  height: 1px;
  margin: 16px 0;
  border: none;
  background: #ececec;
}

.msg-text :deep(img) {
  max-width: 100%;
  border-radius: 8px;
}

.msg-text :deep(del) {
  color: #9b9b9b;
}

.msg-thinking {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  margin-bottom: 10px;
  color: #6b6b6b;
  background: #f5f6f8;
  border-radius: 999px;
  font-size: 13px;
}

.msg-emotion {
  display: inline-block;
  margin-top: 8px;
  padding: 5px 12px;
  font-size: 12px;
  color: #0f9d58;
  background: #eefaf3;
  border-radius: 999px;
}

/* 思考过程区块 */
.msg-trace {
  max-width: 100%;
  margin-bottom: 10px;
  border: 1px solid #ececec;
  border-radius: 12px;
  background: #fafbfc;
  overflow: hidden;
}

.msg-trace-header {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 14px;
  font-size: 13px;
  color: #6b6b6b;
  cursor: pointer;
  user-select: none;
}

.msg-trace-header:hover {
  background: #f3f5f7;
}

.msg-trace-header .el-icon {
  transition: transform 0.2s;
}

.msg-trace-header .is-reversed {
  transform: rotate(180deg);
}

.msg-trace-body {
  border-top: 1px solid #ececec;
  padding: 10px 14px;
}

.msg-trace-item {
  margin-bottom: 10px;
}

.msg-trace-item:last-child {
  margin-bottom: 0;
}

.msg-trace-title {
  font-size: 13px;
  font-weight: 600;
  color: #4b4b4b;
  margin-bottom: 3px;
}

.msg-trace-content {
  font-size: 13px;
  color: #8a8a8a;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.streaming-text {
  color: #1a1a1a !important;
}

/* 通用对话：标的上下文行（输入框上方） */
.stock-context-row {
  max-width: 1000px;
  margin: 0 auto;
  padding: 0 24px 8px;
}

.stock-context-tag {
  max-width: 420px;
  height: auto;
  padding: 6px 10px;
  font-weight: 600;
}

.stock-context-tag .stock-context-name {
  margin-right: 6px;
}

.stock-context-tag .stock-context-code {
  color: #8a8f99;
  font-weight: 400;
  font-size: 12px;
}

.stock-context-hint {
  margin-left: 10px;
  color: #b0b0b0;
  font-size: 12px;
}

.stock-search-input {
  max-width: 560px;
}

.stock-search-btn {
  margin-left: 10px;
}

.stock-search-results {
  margin-top: 8px;
  padding: 4px;
  background: #ffffff;
  border: 1px solid #e5e5e5;
  border-radius: 10px;
  box-shadow: 0 6px 18px rgba(15, 23, 42, 0.08);
}

.stock-search-result {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 14px;
  cursor: pointer;
}

.stock-search-result:hover {
  background: #f2f6ff;
}

.stock-result-code {
  font-weight: 600;
  color: #1a1a1a;
}

.stock-result-name {
  color: #5b6472;
}

/* 底部输入区：输入框 + 右侧工具按钮 */
.chat-input-area {
  padding: 8px 24px 12px;
  background: #ffffff;
}

.chat-input-row {
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: 1000px;
  margin: 0 auto;
}

.chat-input-box {
  flex: 1;
  min-width: 0;
}

.tool-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 40px;
  padding: 0 14px;
  border-radius: 999px;
  border: 1px solid #e5e5e5;
  background: #ffffff;
  color: #5b6472;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background 0.15s, color 0.15s, border-color 0.15s, box-shadow 0.15s;
}

.tool-chip:hover {
  border-color: #d4d4d4;
  background: #f7f8fa;
}

.tool-chip.is-on {
  color: #8a6a02;
  border-color: rgba(240, 185, 11, 0.5);
  background: linear-gradient(180deg, rgba(240, 185, 11, 0.22), rgba(240, 185, 11, 0.12));
  box-shadow: 0 2px 8px -2px rgba(217, 164, 6, 0.35);
}

.tool-chip:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

/* 左栏「开启新对话」按钮 */
.new-chat-btn {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  height: 44px;
  padding: 0 14px;
  border-radius: 10px;
  border: 1px solid #e4e6eb;
  background: #ffffff;
  color: #2f3440;
  font-size: 15px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s, box-shadow 0.15s;
}

.new-chat-btn:hover {
  background: #f2f3f5;
  border-color: #d9dce2;
}

.new-chat-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.chat-input :deep(.el-input__wrapper) {
  min-height: 52px;
  padding: 0 8px 0 18px;
  border-radius: 26px;
  background: #ffffff;
  box-shadow: 0 0 0 1px #e5e5e5 inset, 0 2px 10px rgba(15, 23, 42, 0.04);
}

.chat-input :deep(.el-input__wrapper:hover) {
  box-shadow: 0 0 0 1px #d4d4d4 inset, 0 2px 10px rgba(15, 23, 42, 0.06);
}

.chat-input :deep(.el-input__wrapper.is-focus) {
  box-shadow: 0 0 0 1px #b9b9b9 inset, 0 2px 12px rgba(15, 23, 42, 0.08);
}

.chat-input :deep(.el-input__inner) {
  color: #1a1a1a;
  font-size: 16px;
}

.chat-input :deep(.el-input__inner::placeholder) {
  color: #b0b0b0;
}

.chat-input :deep(.el-input__suffix) {
  gap: 0;
}

.chat-footer {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  max-width: 780px;
  margin: 0 auto;
  padding-top: 8px;
}

.session-indicator {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  color: #b0b0b0;
  font-size: 12px;
}

.chat-state {
  color: #b0b0b0;
  font-size: 12px;
}

.chat-state.is-active {
  color: #4d6bfe;
}

@media (max-width: 900px) {
  .chat-history-side {
    display: none;
  }

  .chat-messages {
    padding: 8px 16px 20px;
  }

  .chat-input-area {
    padding: 8px 16px 12px;
  }
}
</style>
