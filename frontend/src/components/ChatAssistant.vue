<template>
  <div class="chat-assistant" :class="{ 'is-general': props.context === 'general' }">
    <div class="chat-toolbar">
      <div class="chat-heading">
        <div class="chat-title-row">
          <span class="status-dot" aria-hidden="true"></span>
          <span class="chat-title">{{ contextTitle }}</span>
          <el-tag size="small" type="success" effect="plain">流式响应</el-tag>
        </div>
        <div class="chat-subtitle">{{ contextSubtitle }}</div>
      </div>

      <div class="chat-toolbar-actions">
        <el-tooltip
          v-if="props.context === 'general'"
          :content="buffettToolEnabled ? '关闭巴菲特工具' : '启用巴菲特工具'"
          placement="bottom"
        >
          <span class="action-tooltip-wrap">
            <el-button
              class="tool-toggle"
              size="small"
              :type="buffettToolEnabled ? 'danger' : 'info'"
              :plain="!buffettToolEnabled"
              @click="buffettToolEnabled = !buffettToolEnabled"
              :disabled="isStreaming"
            >
              <el-icon><MagicStick /></el-icon>
              <span>巴菲特工具</span>
            </el-button>
          </span>
        </el-tooltip>

        <el-tooltip content="新聊天" placement="bottom">
          <span class="action-tooltip-wrap">
            <el-button size="small" circle plain @click="startNewChat" :disabled="isStreaming">
              <el-icon><Plus /></el-icon>
            </el-button>
          </span>
        </el-tooltip>
        <el-tooltip content="清空对话" placement="bottom">
          <span class="action-tooltip-wrap">
            <el-button size="small" circle plain @click="clearChat" :disabled="isStreaming">
              <el-icon><Delete /></el-icon>
            </el-button>
          </span>
        </el-tooltip>
        <el-tooltip content="历史记录" placement="bottom">
          <span class="action-tooltip-wrap">
            <el-button size="small" circle plain @click="historyVisible = true">
              <el-icon><Clock /></el-icon>
            </el-button>
          </span>
        </el-tooltip>
      </div>
    </div>

    <div class="chat-messages" ref="msgContainer">
      <div
        v-for="(msg, idx) in messages"
        :key="idx"
        :class="['msg-item', msg.role]"
      >
        <el-avatar
          :size="36"
          shape="square"
          :class="['msg-avatar', msg.role]"
        >
          <el-icon v-if="msg.role === 'user'"><UserFilled /></el-icon>
          <el-icon v-else><ChatLineRound /></el-icon>
        </el-avatar>
        <div class="msg-content">
          <div class="msg-meta">
            <span>{{ msg.role === 'user' ? '你' : assistantLabel }}</span>
          </div>
          <div class="msg-text" v-html="renderContent(msg.content)"></div>
        </div>
      </div>

      <div v-if="isStreaming" class="msg-item assistant">
        <el-avatar :size="36" shape="square" class="msg-avatar assistant">
          <el-icon><ChatLineRound /></el-icon>
        </el-avatar>
        <div class="msg-content">
          <div class="msg-meta">
            <span>{{ assistantLabel }}</span>
            <el-tag size="small" type="primary" effect="plain">生成中</el-tag>
          </div>
          <div v-if="currentThinking" class="msg-thinking">
            <el-icon class="is-loading"><Loading /></el-icon> {{ currentThinking }}
          </div>
          <div class="msg-text streaming-text" v-html="renderContent(streamingContent)"></div>
          <div v-if="currentEmotion" class="msg-emotion">{{ currentEmotion }}</div>
        </div>
      </div>
    </div>

    <div class="chat-input-area">
      <el-input
        v-model="inputText"
        class="chat-input"
        placeholder="输入市场、行业、资产配置或个股问题..."
        @keyup.enter.exact="sendMessage"
        :disabled="isStreaming"
        :prefix-icon="EditPen"
        clearable
      >
        <template #append>
          <el-button
            type="primary"
            @click="sendMessage"
            :loading="isStreaming"
            :disabled="!inputText.trim()"
          >
            <el-icon><Promotion /></el-icon>
            发送
          </el-button>
        </template>
      </el-input>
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

    <HistoryDrawer
      v-model:visible="historyVisible"
      type="chat"
      @session-selected="loadSessionFromHistory"
    />
  </div>
</template>

<script>
export default { name: 'ChatAssistant' }
</script>

<script setup>
import { computed, ref, nextTick, watch, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import {
  ChatLineRound,
  Connection,
  Delete,
  EditPen,
  MagicStick,
  Plus,
  Promotion,
  UserFilled,
} from '@element-plus/icons-vue'
import { streamRequest } from '@/api'
import HistoryDrawer from './HistoryDrawer.vue'

const props = defineProps({
  stockCode: { type: String, default: '' },
  stockName: { type: String, default: '' },
  context: { type: String, default: 'stock' },
  endpoint: { type: String, default: '/chat/stream' },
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
const msgContainer = ref(null)
const historyVisible = ref(false)
const sessionId = ref(null)
const buffettToolEnabled = ref(false)
const selectedTools = computed(() =>
  props.context === 'general' && buffettToolEnabled.value ? ['buffett'] : []
)
const assistantLabel = computed(() =>
  props.context === 'general' ? '金融助手' : '个股助手'
)
const contextTitle = computed(() =>
  props.context === 'general' ? '通用金融聊天' : 'AI 对话助手'
)
const contextSubtitle = computed(() => {
  if (props.context === 'general') {
    return '围绕市场、行业、资产配置和风险控制进行连续对话'
  }
  const name = (props.stockName || '').trim()
  const code = (props.stockCode || '').trim()
  if (name && code) return `${name}（${code}）的上下文对话`
  if (code) return `${code} 的上下文对话`
  return '结合当前个股页面上下文进行分析'
})
const sessionLabel = computed(() =>
  sessionId.value ? `会话 #${sessionId.value}` : '新会话'
)

function buildGreetingText() {
  if (props.context === 'general') {
    return (
      '您好！我是通用金融聊天助手。' +
      '我可以结合您的投资偏好，讨论市场、行业、资产配置、风险控制和投资方法。\n\n' +
      '请直接输入问题，例如：**按我的偏好，最近应该关注哪些风险？**'
    )
  }
  const name = (props.stockName || '').trim()
  const code = (props.stockCode || '').trim()
  const ctx =
    name && code
      ? `当前正在查看 **${name}（${code}）**。`
      : code
        ? `当前股票代码 **${code}**。`
        : ''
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

function renderContent(text) {
  if (!text) return ''
  const codeBlocks = []
  let html = escapeHtml(text).replace(/```([\s\S]*?)```/g, (_, code) => {
    const key = `__CODE_BLOCK_${codeBlocks.length}__`
    codeBlocks.push(`<pre><code>${code.trim()}</code></pre>`)
    return key
  })

  html = html
    .replace(/^###\s+(.+)$/gm, '<h4>$1</h4>')
    .replace(/^##\s+(.+)$/gm, '<h3>$1</h3>')
    .replace(/^#\s+(.+)$/gm, '<h2>$1</h2>')
    .replace(/^\s*&gt;\s?(.+)$/gm, '<blockquote>$1</blockquote>')
    .replace(/^\s*[-*]\s+(.+)$/gm, '<li>$1</li>')
    .replace(/^\s*(\d+)\.\s+(.+)$/gm, '<li>$1. $2</li>')
    .replace(/(<li>[\s\S]*?<\/li>)(?!\s*<li>)/g, '<ul>$1</ul>')
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*([^*\n]+)\*/g, '<em>$1</em>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/\n{2,}/g, '<br><br>')
    .replace(/\n/g, '<br>')

  codeBlocks.forEach((block, idx) => {
    html = html.replace(`__CODE_BLOCK_${idx}__`, block)
  })
  return html
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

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
  scrollToBottom()

  try {
    const response = await streamRequest(
      props.endpoint,
      {
        message: text,
        stock_code: props.stockCode,
        stock_name: props.stockName,
        selected_tools: selectedTools.value,
        session_id: sessionId.value,
        history: messages.value
          .slice(0, -1)
          .filter((msg) => !msg.ephemeral)
          .map(({ role, content }) => ({ role, content })),
      }
    )
    if (!response.ok) {
      const textBody = await response.text()
      let message = response.statusText || '请求失败'
      try {
        const parsed = JSON.parse(textBody)
        message = parsed.message || parsed.detail || message
      } catch {
        if (textBody) message = textBody
      }
      throw new Error(message)
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    while (true) {
      const { done, value } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''

      for (const line of lines) {
        if (!line.trim()) continue
        try {
          const event = JSON.parse(line)
          handleChatEvent(event)
        } catch {
          // skip
        }
      }
    }

    const tail = buffer.trim()
    if (tail) {
      try {
        const event = JSON.parse(tail)
        handleChatEvent(event)
      } catch {
        /* ignore incomplete tail */
      }
    }

    const assistantText = (streamingContent.value || '').trim()
    if (assistantText) {
      messages.value.push({ role: 'assistant', content: assistantText })
    }
  } catch (e) {
    ElMessage.error('对话失败: ' + (e.message || '未知错误'))
  } finally {
    isStreaming.value = false
    streamingContent.value = ''
    currentThinking.value = ''
    currentEmotion.value = ''
  }
}

function handleChatEvent(event) {
  switch (event.type) {
    case 'meta':
      if (event.session_id) {
        sessionId.value = event.session_id
      }
      break
    case 'thinking':
      currentThinking.value = event.content
      break
    case 'emotional':
      currentEmotion.value = event.content
      break
    case 'status':
      currentThinking.value = event.content
      break
    case 'trace':
      appendTraceEvent(event)
      break
    case 'telemetry':
      if (event.stage === 'llm_start') {
        currentThinking.value = `调用模型: ${event.provider}/${event.model}`
      } else if (event.stage === 'llm_done') {
        currentThinking.value = `模型完成: ${event.duration_ms || 0}ms`
      }
      break
    case 'delta':
      streamingContent.value += event.content || event.text || ''
      break
    case 'summary':
      streamingContent.value += '\n\n**总结**：' + (event.content || '') + '\n'
      break
    case 'done':
      currentThinking.value = ''
      break
    case 'error':
      streamingContent.value += '\n\n' + (event.content || event.message || '发生错误')
      break
  }
  scrollToBottom()
}

function clearChat() {
  sessionId.value = null
  messages.value = []
  streamingContent.value = ''
  traceBlocks.value = []
  currentThinking.value = ''
  currentEmotion.value = ''
  seedGreeting()
}

function startNewChat() {
  sessionId.value = null
  messages.value = []
  streamingContent.value = ''
  currentThinking.value = ''
  currentEmotion.value = ''
  traceBlocks.value = []
  seedGreeting()
}

function loadSessionFromHistory(payload) {
  const session = payload?.session || {}
  const sessionMessages = Array.isArray(payload?.messages) ? payload.messages : []
  sessionId.value = session.id || payload?.session_id || null
  messages.value = sessionMessages
    .filter((msg) => msg.role === 'user' || msg.role === 'assistant')
    .map((msg) => ({ role: msg.role, content: msg.content || '' }))
    .filter((msg) => msg.content.trim())
  streamingContent.value = ''
  currentThinking.value = ''
  currentEmotion.value = ''
  traceBlocks.value = []
  if (messages.value.length === 0) {
    seedGreeting()
  }
  scrollToBottom()
}

function appendTraceEvent(event) {
  const title = (event.title || '过程记录').trim()
  const content = (event.content || '').trim()
  if (!content) return
  traceBlocks.value.push({ stage: event.stage || '', title, content })
  const rendered = traceBlocks.value
    .map((item, idx) => {
      const body = item.content
        .replace(/^\*\*.*?\*\*\s*\n?/, '')
        .trim()
      return `### ${idx + 1}. ${item.title}\n${body}`
    })
    .join('\n\n')
  const traceSection = `## 过程记录\n${rendered}\n\n---\n\n`
  streamingContent.value = streamingContent.value.replace(/^## 过程记录[\s\S]*?\n\n---\n\n/, '')
  streamingContent.value = traceSection + streamingContent.value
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
.chat-assistant {
  display: flex;
  flex-direction: column;
  height: 500px;
  color: #1f2937;
  background: #ffffff;
  border: 1px solid #dfe7f1;
  border-radius: 10px;
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.07);
  overflow: hidden;
}

.chat-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 16px;
  background: #ffffff;
  border-bottom: 1px solid #e5edf5;
}

.chat-heading {
  min-width: 0;
}

.chat-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  background: #16a34a;
  box-shadow: 0 0 0 4px rgba(22, 163, 74, 0.12);
  flex-shrink: 0;
}

.chat-title {
  min-width: 0;
  overflow: hidden;
  color: #111827;
  font-size: 15px;
  font-weight: 700;
  line-height: 1.3;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-subtitle {
  margin-top: 4px;
  overflow: hidden;
  color: #6b7280;
  font-size: 12px;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-toolbar-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex-shrink: 0;
}

.action-tooltip-wrap {
  display: inline-flex;
}

.tool-toggle {
  border-radius: 999px;
}

.chat-messages {
  flex: 1;
  overflow-y: auto;
  padding: 18px;
  background:
    linear-gradient(180deg, rgba(248, 250, 252, 0.95), rgba(255, 255, 255, 0.96)),
    #f8fafc;
  scrollbar-width: thin;
  scrollbar-color: #cbd5e1 transparent;
}

.chat-messages::-webkit-scrollbar {
  width: 8px;
}

.chat-messages::-webkit-scrollbar-thumb {
  background: #cbd5e1;
  border-radius: 999px;
}

.chat-messages::-webkit-scrollbar-track {
  background: transparent;
}

.msg-item {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 18px;
}

.msg-item.user {
  flex-direction: row-reverse;
}

.msg-avatar {
  border-radius: 10px;
  flex-shrink: 0;
}

.msg-avatar.user {
  color: #ffffff;
  background: #2563eb;
}

.msg-avatar.assistant {
  color: #ffffff;
  background: #0f766e;
}

.msg-content {
  max-width: min(76%, 820px);
  min-width: 0;
}

.msg-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 5px;
  color: #6b7280;
  font-size: 12px;
  line-height: 1.2;
}

.msg-item.user .msg-content {
  text-align: right;
}

.msg-item.user .msg-meta {
  justify-content: flex-end;
}

.msg-text {
  padding: 11px 14px;
  border-radius: 10px;
  font-size: 14px;
  line-height: 1.7;
  text-align: left;
  word-break: break-word;
  box-shadow: 0 4px 14px rgba(15, 23, 42, 0.05);
}

.msg-item.user .msg-text {
  color: #ffffff;
  background: #2563eb;
  border-top-right-radius: 4px;
}

.msg-item.assistant .msg-text {
  color: #1f2937;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-top-left-radius: 4px;
}

.msg-text :deep(h2),
.msg-text :deep(h3),
.msg-text :deep(h4) {
  margin: 8px 0 6px;
  font-weight: 700;
  line-height: 1.35;
}

.msg-text :deep(h2) { font-size: 17px; }
.msg-text :deep(h3) { font-size: 15px; }
.msg-text :deep(h4) { font-size: 14px; }

.msg-text :deep(ul) {
  margin: 6px 0;
  padding-left: 20px;
}

.msg-text :deep(li) {
  margin: 3px 0;
}

.msg-text :deep(blockquote) {
  margin: 8px 0;
  padding: 7px 10px;
  color: #475569;
  background: #f8fafc;
  border-left: 3px solid #94a3b8;
  border-radius: 6px;
}

.msg-text :deep(pre) {
  margin: 8px 0;
  padding: 10px;
  overflow-x: auto;
  color: #e5e7eb;
  background: #1f2937;
  border-radius: 6px;
  white-space: pre;
}

.msg-text :deep(code) {
  padding: 2px 5px;
  font-family: Consolas, Monaco, monospace;
  font-size: 12px;
  color: #be123c;
  background: #f8fafc;
  border-radius: 4px;
}

.msg-text :deep(pre code) {
  padding: 0;
  color: inherit;
  background: transparent;
}

.msg-text :deep(a) {
  color: #2563eb;
  text-decoration: none;
}

.msg-text :deep(a:hover) {
  text-decoration: underline;
}

.msg-thinking {
  width: fit-content;
  max-width: 100%;
  padding: 6px 9px;
  margin-bottom: 6px;
  color: #92400e;
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 999px;
  font-size: 12px;
  display: flex;
  align-items: center;
  gap: 4px;
}

.msg-emotion {
  width: fit-content;
  max-width: 100%;
  font-size: 12px;
  color: #047857;
  margin-top: 6px;
  padding: 5px 9px;
  background: #ecfdf5;
  border: 1px solid #bbf7d0;
  border-radius: 999px;
}

.streaming-text {
  background: #eff6ff !important;
  border-color: #bfdbfe !important;
}

.chat-input-area {
  padding: 14px 16px 10px;
  border-top: 1px solid #e5edf5;
  background: #ffffff;
}

.chat-input :deep(.el-input__wrapper) {
  min-height: 42px;
  border-radius: 8px 0 0 8px;
  box-shadow: 0 0 0 1px #d8e2ee inset;
}

.chat-input :deep(.el-input__wrapper.is-focus) {
  box-shadow: 0 0 0 1px #2563eb inset;
}

.chat-input :deep(.el-input-group__append) {
  overflow: hidden;
  border-radius: 0 8px 8px 0;
  box-shadow: 0 0 0 1px #2563eb inset;
}

.chat-input :deep(.el-input-group__append .el-button) {
  min-height: 42px;
  padding: 0 16px;
  border-radius: 0;
}

.chat-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 16px 12px;
  background: #ffffff;
}

.session-indicator {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  color: #64748b;
  font-size: 12px;
}

.chat-state {
  color: #64748b;
  font-size: 12px;
}

.chat-state.is-active {
  color: #2563eb;
}

@media (max-width: 768px) {
  .chat-toolbar {
    align-items: stretch;
    flex-direction: column;
    gap: 12px;
  }

  .chat-toolbar-actions {
    justify-content: flex-start;
    flex-wrap: wrap;
  }

  .chat-messages {
    padding: 14px;
  }

  .msg-content {
    max-width: calc(100% - 48px);
  }

  .msg-text {
    padding: 10px 12px;
    font-size: 13px;
  }

  .chat-footer {
    align-items: flex-start;
    flex-direction: column;
    gap: 4px;
  }
}
</style>
