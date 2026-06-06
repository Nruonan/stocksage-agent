import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import api from '@/api'
import { clearAuthSession, getAuthToken, getStoredUser, setAuthSession } from '@/utils/auth'

export const useAuthStore = defineStore('auth', () => {
  const token = ref(getAuthToken())
  const user = ref(getStoredUser())
  const loading = ref(false)
  const initialized = ref(false)

  const isAuthenticated = computed(() => !!token.value)

  function applySession(payload) {
    token.value = payload.access_token
    user.value = payload.user
    setAuthSession(token.value, user.value)
  }

  function logout() {
    token.value = ''
    user.value = null
    clearAuthSession()
  }

  async function login(credentials) {
    loading.value = true
    try {
      const response = await api.post('/auth/login', credentials, { skipAuthRedirect: true })
      if (response.code !== 0 || !response.data?.access_token) {
        return { success: false, message: response.message || '登录失败' }
      }
      applySession(response.data)
      return { success: true }
    } catch (e) {
      return { success: false, message: e?.response?.data?.message || e.message || '登录失败' }
    } finally {
      loading.value = false
    }
  }

  async function register(credentials) {
    loading.value = true
    try {
      const response = await api.post('/auth/register', credentials, { skipAuthRedirect: true })
      if (response.code !== 0 || !response.data?.access_token) {
        return { success: false, message: response.message || '注册失败' }
      }
      applySession(response.data)
      return { success: true }
    } catch (e) {
      return { success: false, message: e?.response?.data?.message || e.message || '注册失败' }
    } finally {
      loading.value = false
    }
  }

  async function fetchMe() {
    if (!token.value) {
      initialized.value = true
      return null
    }
    try {
      const response = await api.get('/auth/me', { skipAuthRedirect: true })
      if (response.code === 0 && response.data?.user) {
        user.value = response.data.user
        setAuthSession(token.value, user.value)
        return user.value
      }
      logout()
      return null
    } catch {
      logout()
      return null
    } finally {
      initialized.value = true
    }
  }

  return {
    token,
    user,
    loading,
    initialized,
    isAuthenticated,
    login,
    register,
    logout,
    fetchMe,
  }
})
