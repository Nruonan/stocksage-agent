const TOKEN_KEY = 'stock_analyzer_auth_token'
const USER_KEY = 'stock_analyzer_auth_user'

export function getAuthToken() {
  return localStorage.getItem(TOKEN_KEY) || ''
}

export function getStoredUser() {
  const raw = localStorage.getItem(USER_KEY)
  if (!raw) return null
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}

export function setAuthSession(token, user) {
  localStorage.setItem(TOKEN_KEY, token)
  localStorage.setItem(USER_KEY, JSON.stringify(user || null))
}

export function clearAuthSession() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export function buildAuthHeaders(headers = {}) {
  const token = getAuthToken()
  if (!token) return { ...headers }
  return {
    ...headers,
    Authorization: `Bearer ${token}`,
  }
}

export function scopedStorageKey(baseKey) {
  const user = getStoredUser()
  return user?.id ? `${baseKey}_${user.id}` : baseKey
}
