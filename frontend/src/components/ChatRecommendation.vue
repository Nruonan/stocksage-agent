<template>
  <div v-if="candidates.length" class="msg-recommend">
    <div class="msg-recommend-header">
      <span>推荐候选（{{ candidates.length }} 只）</span>
      <span v-if="asOf" class="msg-recommend-asof">数据时点 {{ asOf }}</span>
    </div>
    <div v-if="filters.length" class="msg-recommend-filters">
      筛选：{{ filters.join('；') }}
      <span v-if="degraded" class="msg-recommend-degraded">{{ degraded }}</span>
    </div>
    <div class="msg-recommend-list">
      <div v-for="item in candidates" :key="item.code" class="msg-recommend-card">
        <div class="msg-recommend-title">
          <span class="msg-recommend-name">{{ item.name }}</span>
          <span class="msg-recommend-code">{{ item.code }}</span>
          <span class="msg-recommend-score" :class="scoreClass(item.score)">{{ item.score }} 分</span>
          <span class="msg-recommend-tier">{{ item.tier }}</span>
        </div>
        <div class="msg-recommend-metrics">
          <span v-if="item.price != null">现价 {{ item.price }}</span>
          <span v-if="item.change_pct != null" :class="item.change_pct >= 0 ? 'is-up' : 'is-down'">
            {{ item.change_pct >= 0 ? '+' : '' }}{{ item.change_pct }}%
          </span>
          <span v-if="item.pe != null">PE {{ item.pe }}</span>
          <span v-if="item.roe != null">ROE {{ item.roe }}%</span>
          <span class="msg-recommend-coverage">覆盖率 {{ item.coverage_pct }}%</span>
        </div>
        <ul class="msg-recommend-reasons">
          <li v-for="(reason, idx) in (item.reasons || []).slice(0, 2)" :key="idx">{{ reason }}</li>
        </ul>
        <div v-if="item.risks && item.risks.length" class="msg-recommend-risks">
          风险：{{ item.risks.join('；') }}
        </div>
      </div>
    </div>
    <div class="msg-recommend-disclaimer">{{ disclaimer }}</div>
  </div>
</template>

<script>
export default { name: 'ChatRecommendation' }
</script>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  /** 后端 chat.recommendation 事件的完整 payload */
  data: { type: Object, default: () => ({}) },
})

const candidates = computed(() => props.data?.candidates || [])
const asOf = computed(() => props.data?.as_of || '')
const filters = computed(() => props.data?.filters_applied || [])
const degraded = computed(() => props.data?.degraded || '')
const disclaimer = computed(() => props.data?.disclaimer || '以上内容仅供参考，不构成投资建议。')

function scoreClass(score) {
  if (score >= 75) return 'is-high'
  if (score >= 60) return 'is-mid'
  return 'is-low'
}
</script>

<style scoped>
.msg-recommend {
  margin-top: 12px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
  padding: 12px;
  background: var(--el-fill-color-blank);
}
.msg-recommend-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-weight: 500;
  font-size: 13px;
  margin-bottom: 8px;
}
.msg-recommend-asof {
  font-weight: 400;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.msg-recommend-filters {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-bottom: 8px;
}
.msg-recommend-degraded {
  margin-left: 6px;
  color: var(--el-color-warning);
}
.msg-recommend-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.msg-recommend-card {
  border: 1px solid var(--el-border-color-extra-light);
  border-radius: 8px;
  padding: 10px;
}
.msg-recommend-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.msg-recommend-name {
  font-weight: 500;
}
.msg-recommend-code {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.msg-recommend-score {
  margin-left: auto;
  font-weight: 500;
}
.msg-recommend-score.is-high {
  color: #c0392b;
}
.msg-recommend-score.is-mid {
  color: #b7791f;
}
.msg-recommend-score.is-low {
  color: var(--el-text-color-secondary);
}
.msg-recommend-tier {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.msg-recommend-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 6px;
  font-size: 12px;
  color: var(--el-text-color-regular);
}
.msg-recommend-coverage {
  color: var(--el-text-color-secondary);
}
.is-up {
  color: #c0392b;
}
.is-down {
  color: #1d9e75;
}
.msg-recommend-reasons {
  margin: 6px 0 0;
  padding-left: 16px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-regular);
}
.msg-recommend-risks {
  margin-top: 6px;
  font-size: 12px;
  color: var(--el-color-warning);
}
.msg-recommend-disclaimer {
  margin-top: 10px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  border-top: 1px dashed var(--el-border-color-lighter);
  padding-top: 8px;
}
</style>
