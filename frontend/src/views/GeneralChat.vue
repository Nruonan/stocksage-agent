<template>
  <div class="general-chat-page">
    <ChatAssistant
      context="general"
      :stockCode="stockCode"
      :stockName="stockName"
      :chat-visible="true"
      @stock-context-change="handleStockContextChange"
    />
  </div>
</template>

<script>
export default { name: 'GeneralChat' }
</script>

<script setup>
import { ref, onActivated, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ChatAssistant from '@/components/ChatAssistant.vue'
import { usePreferencesStore } from '@/store/usePreferences'

const route = useRoute()
const router = useRouter()
const preferencesStore = usePreferencesStore()

/**
 * 标的上下文：route query 仅作初始值（个股页「对话」按钮跳转带入），
 * 页面内可自行搜索选择/清除，通过组件事件写回 URL 保持可分享、可刷新。
 */
const stockCode = ref(String(route.query.code || '').trim())
const stockName = ref(String(route.query.name || '').trim())

/** 组件上报标的变更 → 同步本地状态与 route query（replace 不产生历史记录） */
function handleStockContextChange({ code, name }) {
  stockCode.value = String(code || '').trim()
  stockName.value = String(name || '').trim()
  router.replace({
    path: '/chat',
    query: stockCode.value ? { code: stockCode.value, name: stockName.value } : {},
  })
}

async function loadPreferences() {
  await preferencesStore.fetchPreferences()
  await preferencesStore.fetchProfile()
}

onMounted(loadPreferences)
onActivated(loadPreferences)
</script>

<style scoped>
.general-chat-page {
  height: calc(100vh - 64px);
  margin: -24px;
}

.general-chat-page :deep(.chat-assistant) {
  height: 100%;
  min-height: 0;
  border: none;
  border-radius: 0;
}
</style>
