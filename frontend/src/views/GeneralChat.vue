<template>
  <div class="general-chat-page">
    <div class="chat-summary">
      <div class="chat-summary-main">
        <div class="eyebrow">General Finance Assistant</div>
        <h2>通用金融聊天</h2>
        <div class="profile-line" v-if="profile">
          <el-tag size="small" effect="plain">{{ profile.risk_label }}</el-tag>
          <el-tag size="small" type="success" effect="plain">{{ profile.style_label }}</el-tag>
          <el-tag size="small" type="warning" effect="plain">
            最大回撤 {{ profile.max_drawdown }}
          </el-tag>
        </div>
        <div class="profile-line is-muted" v-else>正在读取你的投资偏好...</div>
      </div>
      <el-button plain @click="router.push('/preferences')">
        <el-icon><Setting /></el-icon>
        偏好设置
      </el-button>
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
import { Setting } from '@element-plus/icons-vue'
import ChatAssistant from '@/components/ChatAssistant.vue'
import { usePreferencesStore } from '@/store/usePreferences'

const router = useRouter()
const preferencesStore = usePreferencesStore()
const profile = computed(() =>
  preferencesStore.profile || {
    risk_label: preferencesStore.riskLabel,
    style_label: preferencesStore.styleLabel,
    max_drawdown: `${preferencesStore.preferences.max_drawdown_limit}%`,
  }
)

onMounted(async () => {
  await preferencesStore.fetchPreferences()
  await preferencesStore.fetchProfile()
})
</script>

<style scoped>
.general-chat-page {
  max-width: 1240px;
  margin: 0 auto;
}

.chat-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
  padding: 16px 18px;
  background: #ffffff;
  border: 1px solid #dfe7f1;
  border-radius: 10px;
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.05);
}

.chat-summary-main {
  min-width: 0;
}

.eyebrow {
  margin-bottom: 3px;
  color: #2563eb;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0;
  text-transform: uppercase;
}

.chat-summary h2 {
  margin: 0;
  color: #111827;
  font-size: 22px;
  line-height: 1.35;
}

.profile-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
  color: #64748b;
  font-size: 13px;
}

.profile-line.is-muted {
  display: block;
}

.general-chat-page :deep(.chat-assistant) {
  height: calc(100vh - 176px);
  min-height: 520px;
}

@media (max-width: 768px) {
  .chat-summary {
    align-items: stretch;
    flex-direction: column;
    padding: 14px;
  }

  .general-chat-page :deep(.chat-assistant) {
    height: calc(100vh - 226px);
    min-height: 480px;
  }
}
</style>
