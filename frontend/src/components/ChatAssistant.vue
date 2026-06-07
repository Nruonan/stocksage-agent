<template>
  <div class="chat-assistant">
    <div class="chat-messages" ref="msgContainer">
      <div
        v-for="(msg, idx) in messages"
        :key="idx"
        :class="['msg-item', msg.role]"
      >
        <div class="msg-avatar">{{ msg.role === 'user' ? 'U' : 'AI' }}</div>
        <div class="msg-content">
          <div class="msg-text" v-html="renderContent(msg.content)"></div>
        </div>
      </div>

      <div v-if="isStreaming" class="msg-item assistant">
        <div class="msg-avatar">AI</div>
        <div class="msg-content">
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
        placeholder="输入您的问题..."
        @keyup.enter.exact="sendMessage"
        :disabled="isStreaming"
        clearable
      >
        <template #append>
          <el-button
            type="primary"
            @click="sendMessage"
            :loading="isStreaming"
            :disabled="!inputText.trim()"
          >
            发送
          </el-button>
        </template>
      </el-input>
    </div>

    <div class="chat-actions">
      <span class="session-indicator">{{ sessionId ? `会话 #${sessionId}` : '新会话' }}</span>
      <el-button
        v-if="props.context === 'general'"
        size="small"
        :type="buffettToolEnabled ? 'danger' : 'info'"
        :plain="!buffettToolEnabled"
        @click="buffettToolEnabled = !buffettToolEnabled"
        :disabled="isStreaming"
      >
        <el-icon><MagicStick /></el-icon> 巴菲特工具
      </el-button>
      <el-button size="small" type="primary" plain @click="startNewChat" :disabled="isStreaming">
        新聊天
      </el-button>
      <el-button size="small" @click="clearChat">清空对话</el-button>
      <el-button size="small" @click="historyVisible = true">
        <el-icon><Clock /></el-icon> 历史记录
      </el-button>
    </div>

    <HistoryDrawer
      v-model:visible="historyVisible"
      type="chat"
    />
  </div>
</template>

<script>
export default { name: 'ChatAssistant' }
</script>

<script setup>
import { computed, ref, nextTick, watch, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { MagicStick } from '@element-plus/icons-vue'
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
  messages.value = []
  streamingContent.value = ''
  traceBlocks.value = []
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
  border: 1px solid #ebeef5;
  border-radius: 8px;
  overflow: hidden;
}

.chat-messages {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
  background: #fafafa;
}

.msg-item {
  display: flex;
  gap: 10px;
  margin-bottom: 16px;
}

.msg-item.user { flex-direction: row-reverse; }

.msg-avatar {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 600;
  flex-shrink: 0;
}

.msg-item.user .msg-avatar { background: #409eff; color: white; }
.msg-item.assistant .msg-avatar { background: #67c23a; color: white; }

.msg-content {
  max-width: 75%;
}

.msg-item.user .msg-content { text-align: right; }

.msg-text {
  padding: 10px 14px;
  border-radius: 8px;
  font-size: 14px;
  line-height: 1.6;
  word-break: break-word;
}

.msg-item.user .msg-text { background: #409eff; color: white; }
.msg-item.assistant .msg-text { background: white; border: 1px solid #ebeef5; }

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
  padding: 6px 10px;
  color: #606266;
  background: #f5f7fa;
  border-left: 3px solid #c0c4cc;
  border-radius: 4px;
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
  padding: 1px 4px;
  font-family: Consolas, Monaco, monospace;
  font-size: 12px;
  color: #d63384;
  background: #f6f8fa;
  border-radius: 4px;
}

.msg-text :deep(pre code) {
  padding: 0;
  color: inherit;
  background: transparent;
}

.msg-text :deep(a) {
  color: #337ecc;
  text-decoration: none;
}

.msg-text :deep(a:hover) {
  text-decoration: underline;
}

.msg-thinking {
  font-size: 12px;
  color: #e6a23c;
  margin-bottom: 4px;
  display: flex;
  align-items: center;
  gap: 4px;
}

.msg-emotion {
  font-size: 12px;
  color: #67c23a;
  margin-top: 4px;
  padding: 4px 8px;
  background: #f0f9eb;
  border-radius: 4px;
}

.streaming-text {
  background: #ecf5ff !important;
}

.chat-input-area {
  padding: 12px 16px;
  border-top: 1px solid #ebeef5;
  background: white;
}

.chat-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 8px 16px;
  background: #fafafa;
  border-top: 1px solid #ebeef5;
}

.session-indicator {
  margin-right: auto;
  color: #909399;
  font-size: 12px;
}
</style>
