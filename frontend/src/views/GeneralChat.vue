<template>
  <div class="general-chat-page">
    <ChatAssistant
      context="general"
      endpoint="/chat/general/stream"
      :stockCode="stockCode"
      :stockName="stockName"
      :chat-visible="true"
    />
  </div>
</template>

<script>
export default { name: 'GeneralChat' }
</script>

<script setup>
import { computed, onActivated, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import ChatAssistant from '@/components/ChatAssistant.vue'
import { usePreferencesStore } from '@/store/usePreferences'

const route = useRoute()
const preferencesStore = usePreferencesStore()

/** 个股页「对话」按钮跳转时带上的标的，用于展示上下文并随消息下发 */
const stockCode = computed(() => String(route.query.code || '').trim())
const stockName = computed(() => String(route.query.name || '').trim())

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
