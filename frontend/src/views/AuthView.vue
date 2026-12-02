<template>
  <div class="auth-page">
    <section class="auth-panel">
      <div class="auth-brand">
        <el-icon :size="32"><TrendCharts /></el-icon>
        <div>
          <h1>智能股票分析助手</h1>
          <p>登录后使用个人偏好、分析历史与 AI 对话记忆。</p>
        </div>
      </div>

      <el-tabs v-model="mode" class="auth-tabs" stretch @tab-change="syncRoute">
        <el-tab-pane label="登录" name="login">
          <el-form :model="form" label-position="top" @submit.prevent="submit">
            <el-form-item label="用户名">
              <el-input v-model.trim="form.username" autocomplete="username" maxlength="32" />
            </el-form-item>
            <el-form-item label="密码">
              <el-input
                v-model="form.password"
                type="password"
                autocomplete="current-password"
                maxlength="128"
                show-password
                @keyup.enter="submit"
              />
            </el-form-item>
            <el-button type="primary" class="auth-submit" :loading="auth.loading" @click="submit">
              登录
            </el-button>
          </el-form>
        </el-tab-pane>

        <el-tab-pane label="注册" name="register">
          <el-form :model="form" label-position="top" @submit.prevent="submit">
            <el-form-item label="用户名">
              <el-input
                v-model.trim="form.username"
                autocomplete="username"
                maxlength="32"
                placeholder="3-32位字母、数字或下划线"
              />
            </el-form-item>
            <el-form-item label="密码">
              <el-input
                v-model="form.password"
                type="password"
                autocomplete="new-password"
                maxlength="128"
                placeholder="至少6位"
                show-password
                @keyup.enter="submit"
              />
            </el-form-item>
            <el-button type="primary" class="auth-submit" :loading="auth.loading" @click="submit">
              注册并登录
            </el-button>
          </el-form>
        </el-tab-pane>
      </el-tabs>
    </section>
  </div>
</template>

<script>
export default { name: 'AuthView' }
</script>

<script setup>
import { reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { TrendCharts } from '@element-plus/icons-vue'
import { useAuthStore } from '@/store/useAuth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const mode = ref(route.path === '/register' ? 'register' : 'login')
const form = reactive({
  username: '',
  password: '',
})

watch(
  () => route.path,
  (path) => {
    mode.value = path === '/register' ? 'register' : 'login'
  }
)

function syncRoute(nextMode) {
  const path = nextMode === 'register' ? '/register' : '/login'
  if (route.path !== path) {
    router.replace({ path, query: route.query })
  }
}

function validateForm() {
  const username = form.username.trim()
  if (!/^[a-zA-Z0-9_]{3,32}$/.test(username)) {
    return '用户名需为3-32位字母、数字或下划线'
  }
  if (!form.password || form.password.length < 6) {
    return '密码至少需要6位'
  }
  return ''
}

async function submit() {
  const message = validateForm()
  if (message) {
    ElMessage.warning(message)
    return
  }

  const credentials = {
    username: form.username.trim(),
    password: form.password,
  }
  const result = mode.value === 'register'
    ? await auth.register(credentials)
    : await auth.login(credentials)

  if (!result.success) {
    ElMessage.error(result.message || (mode.value === 'register' ? '注册失败' : '登录失败'))
    return
  }

  ElMessage.success(mode.value === 'register' ? '注册成功' : '登录成功')
  router.replace(route.query.redirect?.toString() || '/dashboard')
}
</script>

<style scoped>
.auth-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: var(--app-bg);
}

.auth-panel {
  width: min(420px, 100%);
  padding: 28px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
}

.auth-brand {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 22px;
  color: var(--brand);
}

.auth-brand h1 {
  margin: 0 0 4px;
  color: var(--text-main);
  font-size: 20px;
  line-height: 1.25;
}

.auth-brand p {
  margin: 0;
  color: var(--text-muted);
  font-size: 13px;
  line-height: 1.5;
}

.auth-tabs {
  width: 100%;
}

.auth-submit {
  width: 100%;
  margin-top: 4px;
}
</style>
