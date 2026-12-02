<template>
  <div class="general-chat-page">
    <ChatAssistant context="general" endpoint="/chat/general/stream" :chat-visible="true" />
  </div>
</template>

<script>
export default { name: 'GeneralChat' }
</script>

<script setup>
import { onActivated, onMounted } from 'vue'
import ChatAssistant from '@/components/ChatAssistant.vue'
import { usePreferencesStore } from '@/store/usePreferences'

const preferencesStore = usePreferencesStore()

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
