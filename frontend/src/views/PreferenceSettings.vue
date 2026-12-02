<template>
  <div class="preferences-page">
    <div class="page-header">
      <div>
        <h2>偏好设置</h2>
        <div class="profile-line" v-if="profile">
          {{ profile.risk_label }} / {{ profile.style_label }} / 目标 {{ profile.target_return }}
        </div>
      </div>
      <div class="header-actions">
        <el-button @click="handleReset" :loading="saving">重置默认</el-button>
        <el-button type="primary" @click="handleSave" :loading="saving">保存</el-button>
      </div>
    </div>

    <div v-loading="loading" class="preferences-layout">
      <section class="settings-section">
        <div class="section-title">投资偏好</div>
        <el-form :model="form" label-position="top" class="settings-form">
          <el-row :gutter="16">
            <el-col :xs="24" :md="12">
              <el-form-item label="风险承受度">
                <el-radio-group v-model="form.risk_tolerance">
                  <el-radio-button label="conservative">保守型</el-radio-button>
                  <el-radio-button label="moderate">稳健型</el-radio-button>
                  <el-radio-button label="aggressive">激进型</el-radio-button>
                </el-radio-group>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :md="12">
              <el-form-item label="投资风格">
                <el-select v-model="form.investment_style" class="full-width">
                  <el-option label="价值投资" value="value" />
                  <el-option label="成长投资" value="growth" />
                  <el-option label="动量投资" value="momentum" />
                  <el-option label="股息投资" value="dividend" />
                  <el-option label="混合风格" value="blend" />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :md="12">
              <el-form-item label="投资期限">
                <el-radio-group v-model="form.investment_horizon">
                  <el-radio-button label="short">短期</el-radio-button>
                  <el-radio-button label="medium">中期</el-radio-button>
                  <el-radio-button label="long">长期</el-radio-button>
                </el-radio-group>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :md="12">
              <el-form-item label="目标年化收益率">
                <el-input-number
                  v-model="form.target_return_rate"
                  :min="0"
                  :max="100"
                  :step="0.5"
                  controls-position="right"
                  class="number-input"
                />
                <span class="unit">%</span>
              </el-form-item>
            </el-col>
          </el-row>

          <el-form-item label="偏好行业">
            <div class="tag-editor">
              <el-tag
                v-for="sector in form.preferred_sectors"
                :key="sector"
                closable
                @close="removeSector('preferred_sectors', sector)"
              >
                {{ sector }}
              </el-tag>
              <el-input
                v-if="inputVisible.preferred"
                ref="preferredInputRef"
                v-model="sectorInput.preferred"
                size="small"
                class="tag-input"
                @keyup.enter="confirmSector('preferred_sectors')"
                @blur="confirmSector('preferred_sectors')"
              />
              <el-button v-else size="small" @click="showSectorInput('preferred')">添加</el-button>
            </div>
          </el-form-item>

          <el-form-item label="排除行业">
            <div class="tag-editor">
              <el-tag
                v-for="sector in form.excluded_sectors"
                :key="sector"
                type="info"
                closable
                @close="removeSector('excluded_sectors', sector)"
              >
                {{ sector }}
              </el-tag>
              <el-input
                v-if="inputVisible.excluded"
                ref="excludedInputRef"
                v-model="sectorInput.excluded"
                size="small"
                class="tag-input"
                @keyup.enter="confirmSector('excluded_sectors')"
                @blur="confirmSector('excluded_sectors')"
              />
              <el-button v-else size="small" @click="showSectorInput('excluded')">添加</el-button>
            </div>
          </el-form-item>
        </el-form>
      </section>

      <section class="settings-section">
        <div class="section-title">风控参数</div>
        <el-form :model="form" label-position="top" class="settings-form">
          <el-row :gutter="16">
            <el-col :xs="24" :md="12">
              <el-form-item label="单票最大仓位">
                <el-input-number
                  v-model="form.max_position_ratio"
                  :min="1"
                  :max="100"
                  :step="1"
                  controls-position="right"
                  class="number-input"
                />
                <span class="unit">%</span>
              </el-form-item>
            </el-col>
            <el-col :xs="24" :md="12">
              <el-form-item label="最大回撤预警线">
                <el-input-number
                  v-model="form.max_drawdown_limit"
                  :min="-100"
                  :max="0"
                  :step="1"
                  controls-position="right"
                  class="number-input"
                />
                <span class="unit">%</span>
              </el-form-item>
            </el-col>
          </el-row>
        </el-form>
      </section>

      <section class="settings-section">
        <div class="section-head">
          <div class="section-title">会话洞察与投资记忆</div>
          <div class="section-actions">
            <el-button size="small" @click="handleRebuildInsight" :loading="insightLoading">重建</el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :disabled="!userInsight"
              @click="handleClearInsight"
            >
              清空
            </el-button>
          </div>
        </div>
        <div v-loading="insightLoading" class="insight-panel">
          <template v-if="userInsight">
            <div class="insight-summary">{{ userInsight.summary }}</div>
            <div class="insight-tags" v-if="userInsight.focus_stocks?.length">
              <span class="insight-label">关注标的</span>
              <el-tag v-for="code in userInsight.focus_stocks.slice(0, 8)" :key="code" size="small">
                {{ code }}
              </el-tag>
            </div>
            <div class="insight-tags" v-if="userInsight.themes?.length">
              <span class="insight-label">关注主题</span>
              <el-tag
                v-for="theme in userInsight.themes.slice(0, 8)"
                :key="theme"
                size="small"
                type="success"
              >
                {{ theme }}
              </el-tag>
            </div>
            <div class="insight-meta">更新时间：{{ userInsight.updated_at || '--' }}</div>
          </template>
          <el-empty v-else description="暂无会话洞察" :image-size="60" />
        </div>
      </section>

      <el-collapse v-model="openAdvanced" class="advanced-collapse">
        <el-collapse-item title="通知设置" name="notifications">
          <el-form :model="form" label-position="top" class="settings-form">
            <el-row :gutter="16">
              <el-col :xs="24" :md="8">
                <el-form-item label="启用通知">
                  <el-switch v-model="form.notification_enabled" />
                </el-form-item>
              </el-col>
              <el-col :xs="24" :md="8">
                <el-form-item label="通知渠道">
                  <el-checkbox-group v-model="form.notification_channels">
                    <el-checkbox label="push">站内</el-checkbox>
                    <el-checkbox label="email">邮件</el-checkbox>
                    <el-checkbox label="sms">短信</el-checkbox>
                  </el-checkbox-group>
                </el-form-item>
              </el-col>
              <el-col :xs="24" :md="8">
                <el-form-item label="异动提醒阈值">
                  <el-input-number
                    v-model="form.market_alert_threshold"
                    :min="0"
                    :max="100"
                    :step="0.5"
                    controls-position="right"
                    class="number-input"
                  />
                  <span class="unit">%</span>
                </el-form-item>
              </el-col>
            </el-row>
          </el-form>
        </el-collapse-item>

        <el-collapse-item title="界面偏好" name="ui">
          <el-form :model="form" label-position="top" class="settings-form">
            <el-row :gutter="16">
              <el-col :xs="24" :md="8">
                <el-form-item label="语言">
                  <el-select v-model="form.language" class="full-width">
                    <el-option label="中文" value="zh" />
                    <el-option label="English" value="en" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :xs="24" :md="8">
                <el-form-item label="主题">
                  <el-select v-model="form.theme" class="full-width">
                    <el-option label="跟随系统" value="auto" />
                    <el-option label="浅色" value="light" />
                    <el-option label="深色" value="dark" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :xs="24" :md="8">
                <el-form-item label="默认首页">
                  <el-select v-model="form.default_view" class="full-width">
                    <el-option label="仪表盘" value="dashboard" />
                    <el-option label="自选股" value="watchlist" />
                  </el-select>
                </el-form-item>
              </el-col>
            </el-row>
          </el-form>
        </el-collapse-item>
      </el-collapse>
    </div>
  </div>
</template>

<script>
export default { name: 'PreferenceSettings' }
</script>

<script setup>
import { computed, nextTick, onActivated, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '@/api'
import { usePreferencesStore } from '@/store/usePreferences'

const preferencesStore = usePreferencesStore()
const loading = computed(() => preferencesStore.loading)
const profile = computed(() => preferencesStore.profile)
const saving = ref(false)
const openAdvanced = ref(['notifications'])
const insightLoading = ref(false)
const userInsight = ref(null)
const preferredInputRef = ref(null)
const excludedInputRef = ref(null)
const inputVisible = reactive({ preferred: false, excluded: false })
const sectorInput = reactive({ preferred: '', excluded: '' })

const form = reactive({
  risk_tolerance: 'moderate',
  investment_style: 'blend',
  investment_horizon: 'medium',
  target_return_rate: 10.0,
  max_position_ratio: 30.0,
  max_drawdown_limit: -15.0,
  notification_enabled: true,
  notification_channels: ['push'],
  market_alert_threshold: 5.0,
  language: 'zh',
  theme: 'auto',
  default_view: 'dashboard',
  preferred_sectors: [],
  excluded_sectors: [],
})

function syncForm() {
  Object.assign(form, {
    ...preferencesStore.preferences,
    preferred_sectors: [...(preferencesStore.preferences.preferred_sectors || [])],
    excluded_sectors: [...(preferencesStore.preferences.excluded_sectors || [])],
    notification_channels: [...(preferencesStore.preferences.notification_channels || [])],
  })
}

function showSectorInput(kind) {
  inputVisible[kind] = true
  nextTick(() => {
    const refMap = { preferred: preferredInputRef, excluded: excludedInputRef }
    refMap[kind].value?.focus?.()
  })
}

function confirmSector(field) {
  const kind = field === 'preferred_sectors' ? 'preferred' : 'excluded'
  const value = sectorInput[kind].trim()
  if (value && !form[field].includes(value)) {
    form[field].push(value)
  }
  sectorInput[kind] = ''
  inputVisible[kind] = false
}

function removeSector(field, sector) {
  form[field] = form[field].filter((item) => item !== sector)
}

function payloadFromForm() {
  return {
    risk_tolerance: form.risk_tolerance,
    investment_style: form.investment_style,
    investment_horizon: form.investment_horizon,
    target_return_rate: Number(form.target_return_rate),
    max_position_ratio: Number(form.max_position_ratio),
    max_drawdown_limit: Number(form.max_drawdown_limit),
    notification_enabled: Boolean(form.notification_enabled),
    notification_channels: [...form.notification_channels],
    market_alert_threshold: Number(form.market_alert_threshold),
    language: form.language,
    theme: form.theme,
    default_view: form.default_view,
    preferred_sectors: [...form.preferred_sectors],
    excluded_sectors: [...form.excluded_sectors],
  }
}

async function handleSave() {
  saving.value = true
  try {
    const result = await preferencesStore.updatePreferences(payloadFromForm())
    if (!result.success) {
      throw new Error(result.message || '保存失败')
    }
    await preferencesStore.fetchProfile()
    syncForm()
    ElMessage.success('偏好已保存')
  } catch (e) {
    ElMessage.error(e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function handleReset() {
  try {
    await ElMessageBox.confirm('确认恢复默认偏好？', '重置偏好', {
      confirmButtonText: '重置',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  saving.value = true
  try {
    const result = await preferencesStore.resetToDefaults()
    if (!result.success) {
      throw new Error(result.message || '重置失败')
    }
    await preferencesStore.fetchProfile()
    syncForm()
    ElMessage.success('已恢复默认偏好')
  } catch (e) {
    ElMessage.error(e.message || '重置失败')
  } finally {
    saving.value = false
  }
}

async function loadInsight() {
  insightLoading.value = true
  try {
    const res = await api.get('/insights/me')
    if (res.code === 0) {
      userInsight.value = res.data?.insight || null
    }
  } catch (e) {
    console.error('加载会话洞察失败:', e)
  } finally {
    insightLoading.value = false
  }
}

async function handleRebuildInsight() {
  insightLoading.value = true
  try {
    const res = await api.post('/insights/rebuild')
    if (res.code === 0) {
      userInsight.value = res.data?.insight || null
      ElMessage.success('会话洞察已重建')
    } else {
      throw new Error(res.message || '重建失败')
    }
  } catch (e) {
    ElMessage.error(e.message || '重建失败')
  } finally {
    insightLoading.value = false
  }
}

async function handleClearInsight() {
  try {
    await ElMessageBox.confirm('确认清空系统记住的会话洞察？', '清空会话洞察', {
      confirmButtonText: '清空',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  insightLoading.value = true
  try {
    const res = await api.delete('/insights/me')
    if (res.code === 0) {
      userInsight.value = null
      ElMessage.success('会话洞察已清空')
    } else {
      throw new Error(res.message || '清空失败')
    }
  } catch (e) {
    ElMessage.error(e.message || '清空失败')
  } finally {
    insightLoading.value = false
  }
}

async function loadAll() {
  await preferencesStore.fetchPreferences()
  await preferencesStore.fetchProfile()
  await loadInsight()
  syncForm()
}

onMounted(loadAll)
onActivated(loadAll)
</script>

<style scoped>
.preferences-page {
  max-width: 1180px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 20px;
}

.page-header h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--text-main);
}

.profile-line {
  margin-top: 4px;
  color: var(--text-muted);
  font-size: 13px;
}

.header-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

.preferences-layout {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.settings-section {
  padding: 20px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
}

.section-title {
  margin-bottom: 14px;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-main);
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.section-head .section-title {
  margin-bottom: 0;
}

.section-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

.insight-panel {
  min-height: 96px;
}

.insight-summary {
  margin-bottom: 12px;
  color: var(--text-main);
  line-height: 1.6;
}

.insight-tags {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}

.insight-label,
.insight-meta {
  color: var(--text-muted);
  font-size: 12px;
}

.insight-meta {
  margin-top: 12px;
}

.settings-form :deep(.el-form-item) {
  margin-bottom: 16px;
}

.full-width {
  width: 100%;
}

.number-input {
  width: 180px;
}

.unit {
  margin-left: 8px;
  color: var(--text-regular);
}

.tag-editor {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.tag-input {
  width: 140px;
}

.advanced-collapse {
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--surface);
}

.advanced-collapse :deep(.el-collapse-item__header) {
  padding: 0 16px;
  font-weight: 600;
}

.advanced-collapse :deep(.el-collapse-item__content) {
  padding: 16px;
}

@media (max-width: 768px) {
  .page-header {
    align-items: stretch;
    flex-direction: column;
  }

  .header-actions {
    justify-content: flex-end;
  }

  .number-input {
    width: calc(100% - 28px);
  }
}
</style>
