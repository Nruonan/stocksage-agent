<template>
  <div class="stream-output">
    <div v-if="isStreaming" class="streaming-bar">
      <el-icon class="is-loading"><Loading /></el-icon>
      <span>{{ statusText || '正在分析...' }}</span>
    </div>

    <div v-if="metaInfo" class="meta-info">
      <el-tag size="small" type="info">{{ metaInfo.stock_code }}</el-tag>
      <span v-if="metaInfo.stock_name" class="stock-name">{{ metaInfo.stock_name }}</span>
    </div>

    <div v-if="telemetryInfo" class="telemetry-info">
      <el-tag size="small" type="success">{{ telemetryInfo.provider }}</el-tag>
      <span>{{ telemetryInfo.model }}</span>
      <span v-if="telemetryInfo.duration_ms">{{ telemetryInfo.duration_ms }}ms</span>
      <span v-if="telemetryInfo.finish_reason">finish: {{ telemetryInfo.finish_reason }}</span>
    </div>

    <div v-if="emotionalText" class="emotional-block">
      {{ emotionalText }}
    </div>

    <div v-if="renderedContent" class="content-block markdown-body" v-html="renderedContent"></div>

    <el-empty v-if="!isStreaming && !renderedContent && !error" description="点击上方按钮开始分析" :image-size="60" />

    <div v-if="error" class="error-block">
      <el-alert :title="error" type="error" :closable="false" show-icon />
    </div>

    <div v-if="!isStreaming && renderedContent" class="action-bar">
      <el-button size="small" @click="$emit('save')" :disabled="!renderedContent">
        <el-icon><FolderChecked /></el-icon> 保存历史
      </el-button>
      <el-button size="small" @click="$emit('download')" :disabled="!renderedContent">
        <el-icon><Download /></el-icon> 下载报告
      </el-button>
      <el-button size="small" @click="$emit('clear')">
        <el-icon><Delete /></el-icon> 清除
      </el-button>
    </div>
  </div>
</template>

<script>
export default { name: 'StreamOutput' }
</script>

<script setup>
import { ref, computed } from 'vue'

const props = defineProps({
  content: { type: String, default: '' },
  statusText: { type: String, default: '' },
  emotionalText: { type: String, default: '' },
  metaInfo: { type: Object, default: null },
  telemetryInfo: { type: Object, default: null },
  isStreaming: { type: Boolean, default: false },
  error: { type: String, default: '' },
})

defineEmits(['save', 'download', 'clear'])

function simpleMarkdown(text) {
  if (!text) return ''
  let html = text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
  html = html.replace(/^### (.*$)/gim, '<h3>$1</h3>')
  html = html.replace(/^## (.*$)/gim, '<h2>$1</h2>')
  html = html.replace(/^# (.*$)/gim, '<h1>$1</h1>')
  html = html.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
  html = html.replace(/`([^`]+)`/g, '<code>$1</code>')
  html = html.replace(/^- (.*$)/gim, '<li>$1</li>')
  html = html.replace(/(<li>.*<\/li>)/s, '<ul>$1</ul>')
  html = html.replace(/\n\n/g, '</p><p>')
  html = html.replace(/\n/g, '<br>')
  html = '<p>' + html + '</p>'
  return html
}

const renderedContent = computed(() => {
  return simpleMarkdown(props.content)
})
</script>

<style scoped>
.stream-output {
  min-height: 200px;
  position: relative;
  padding: 2px 0;
}

.streaming-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  background: var(--brand-soft);
  border: 1px solid rgba(240, 185, 11, 0.3);
  border-radius: 8px;
  margin-bottom: 12px;
  font-size: 13px;
  color: var(--brand);
}

.meta-info {
  margin-bottom: 8px;
  display: flex;
  align-items: center;
  gap: 8px;
}

.telemetry-info {
  margin-bottom: 8px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
  color: var(--text-muted);
}

.stock-name {
  font-size: 14px;
  color: var(--text-main);
  font-weight: 500;
}

.emotional-block {
  padding: 9px 12px;
  background: var(--success-bg);
  border: 1px solid rgba(14, 203, 129, 0.3);
  border-radius: 8px;
  margin-bottom: 12px;
  font-size: 13px;
  color: var(--success);
  line-height: 1.6;
}

.content-block {
  padding: 16px;
  margin-bottom: 12px;
  color: var(--text-main);
  background: var(--surface);
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  line-height: 1.8;
  font-size: 14px;
}

.content-block :deep(h2) {
  padding-bottom: 6px;
  border-bottom: 1px solid var(--line-soft);
  font-size: 17px;
  margin: 16px 0 10px;
}
.content-block :deep(h3) { font-size: 15px; margin: 12px 0 6px; }
.content-block :deep(p) { margin: 6px 0; }
.content-block :deep(ul), .content-block :deep(ol) { padding-left: 20px; }
.content-block :deep(li) { margin: 4px 0; }
.content-block :deep(code) {
  color: var(--danger);
  background: var(--surface-muted);
  padding: 2px 5px;
  border-radius: 4px;
  font-size: 12px;
}
.content-block :deep(pre) {
  color: var(--text-main);
  background: var(--app-bg);
  padding: 12px;
  border-radius: 8px;
  overflow-x: auto;
}

.error-block {
  margin-bottom: 12px;
}

.action-bar {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--line-soft);
}

@media (max-width: 768px) {
  .content-block {
    padding: 12px;
  }

  .action-bar {
    justify-content: flex-start;
  }
}
</style>

