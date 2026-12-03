<template>
  <div v-if="items.length" class="msg-evidence">
    <div class="msg-evidence-header" @click="expanded = !expanded">
      <span>引用来源（{{ items.length }} 条）</span>
      <el-icon :class="{ 'is-reversed': expanded }"><ArrowDown /></el-icon>
    </div>
    <div v-show="expanded" class="msg-evidence-body">
      <div v-for="(item, idx) in items" :key="idx" class="msg-evidence-item">
        <div class="msg-evidence-title">
          <span v-if="item.slotLabel" class="msg-evidence-slot">{{ item.slotLabel }}</span>
          <span class="msg-evidence-source">{{ item.source }}</span>
          <span v-if="item.grade" class="msg-evidence-grade" :class="`grade-${item.grade}`">
            {{ gradeLabel(item.grade) }}{{ item.evidenceId ? ` · ${item.evidenceId}` : '' }}
          </span>
          <span v-if="item.reliability" class="msg-evidence-quality" :class="`is-${item.reliability}`">
            {{ reliabilityLabel(item.reliability) }}
          </span>
        </div>
        <div class="msg-evidence-summary">{{ item.summary }}</div>
        <div class="msg-evidence-meta">
          <span v-if="item.asOf">采集于 {{ formatTime(item.asOf) }}</span>
          <span v-if="item.freshness">时效 {{ item.freshness }}</span>
          <span v-if="item.fresh === false" class="msg-evidence-stale">已超时效阈值</span>
        </div>
        <div v-if="item.webSources && item.webSources.length" class="msg-evidence-links">
          <a
            v-for="(source, sidx) in item.webSources"
            :key="sidx"
            :href="source.url"
            target="_blank"
            rel="noopener noreferrer"
          >
            {{ source.title || source.url }}
          </a>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
export default { name: 'ChatEvidence' }
</script>

<script setup>
import { ref } from 'vue'
import { ArrowDown } from '@element-plus/icons-vue'

const props = defineProps({
  /** 后端 chat.evidence 事件里的 items */
  items: { type: Array, default: () => [] },
  defaultExpanded: { type: Boolean, default: false },
})

const expanded = ref(props.defaultExpanded)

const QUALITY_LABELS = { high: '高可信', medium: '中等', low: '待核实' }
const GRADE_LABELS = { A: 'A·一手数据', B: 'B·公告研报', C: 'C·网页/推理' }

function reliabilityLabel(value) {
  return QUALITY_LABELS[value] || value
}

function gradeLabel(value) {
  return GRADE_LABELS[value] || value
}

function formatTime(value) {
  if (!value) return ''
  // 后端给的是 UTC ISO 字符串，转本地展示
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}
</script>

<style scoped>
.msg-evidence {
  max-width: 100%;
  margin-top: 10px;
  border: 1px solid #ececec;
  border-radius: 12px;
  background: #fafbfc;
  overflow: hidden;
}

.msg-evidence-header {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 14px;
  font-size: 13px;
  color: #6b6b6b;
  cursor: pointer;
  user-select: none;
}

.msg-evidence-header:hover {
  background: #f3f5f7;
}

.msg-evidence-header .el-icon {
  transition: transform 0.2s;
}

.msg-evidence-header .is-reversed {
  transform: rotate(180deg);
}

.msg-evidence-body {
  border-top: 1px solid #ececec;
  padding: 10px 14px;
}

.msg-evidence-item {
  margin-bottom: 12px;
}

.msg-evidence-item:last-child {
  margin-bottom: 0;
}

.msg-evidence-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  margin-bottom: 4px;
}

.msg-evidence-slot {
  padding: 1px 8px;
  border-radius: 999px;
  color: #4d6bfe;
  background: rgba(77, 107, 254, 0.1);
}

.msg-evidence-source {
  color: #4b4b4b;
  font-weight: 600;
}

.msg-evidence-grade {
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 12px;
}

.msg-evidence-grade.grade-A {
  color: #0f9d58;
  background: rgba(15, 157, 88, 0.1);
}

.msg-evidence-grade.grade-B {
  color: #1a73e8;
  background: rgba(26, 115, 232, 0.1);
}

.msg-evidence-grade.grade-C {
  color: #a05a00;
  background: rgba(160, 90, 0, 0.1);
}

.msg-evidence-quality {
  font-size: 12px;
  color: #8a8a8a;
}

.msg-evidence-quality.is-high {
  color: #0f9d58;
}

.msg-evidence-quality.is-low {
  color: #d2691e;
}

.msg-evidence-summary {
  font-size: 13px;
  color: #5b6472;
  line-height: 1.6;
  word-break: break-word;
}

.msg-evidence-meta {
  display: flex;
  gap: 12px;
  margin-top: 4px;
  font-size: 12px;
  color: #a5a5a5;
}

.msg-evidence-stale {
  color: #d2691e;
}

.msg-evidence-links {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 4px;
  font-size: 12px;
}

.msg-evidence-links a {
  color: #4d6bfe;
  text-decoration: none;
  word-break: break-all;
}

.msg-evidence-links a:hover {
  text-decoration: underline;
}
</style>
