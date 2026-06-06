<template>
  <div class="general-chat-page">
    <div class="page-header">
      <div>
        <h2>通用聊天</h2>
        <div class="profile-line" v-if="profile">
          当前偏好：{{ profile.risk_label }} / {{ profile.style_label }} / 最大回撤 {{ profile.max_drawdown }}
        </div>
      </div>
      <el-button @click="router.push('/preferences')">偏好设置</el-button>
    </div>

    <ChatAssistant context="general" endpoint="/chat/general/stream" :chat-visible="true" />
  </div>
</template>

<script>
export default { name: 'GeneralChat' }
</script>

<script setup>
import { computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import ChatAssistant from '@/components/ChatAssistant.vue'
import { usePreferencesStore } from '@/store/usePreferences'

const router = useRouter()
const preferencesStore = usePreferencesStore()
const profile = computed(() => preferencesStore.profile)

onMounted(async () => {
  await preferencesStore.fetchPreferences()
  await preferencesStore.fetchProfile()
})
</script>

<style scoped>
.general-chat-page {
  max-width: 1180px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.page-header h2 {
  margin: 0;
  font-size: 22px;
}

.profile-line {
  margin-top: 6px;
  color: #606266;
  font-size: 13px;
}

.general-chat-page :deep(.chat-assistant) {
  height: calc(100vh - 152px);
  min-height: 520px;
}

@media (max-width: 768px) {
  .page-header {
    align-items: stretch;
    flex-direction: column;
  }

  .general-chat-page :deep(.chat-assistant) {
    height: calc(100vh - 180px);
    min-height: 480px;
  }
}
</style>
