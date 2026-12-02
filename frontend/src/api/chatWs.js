/**
 * WebSocket 聊天通道 — 双向流式对话封装。
 * 协议见 docs/WebSocket流式对话设计.md。
 *
 * 用法：
 *   const channel = createChatChannel({ onEvent })
 *   await channel.connect()
 *   await channel.send({ content, mode, history, ... })  // 事件经 onEvent 回调
 *   channel.cancel()                                      // 中断当前生成
 */
import { getAuthToken } from '@/utils/auth'

const MAX_RECONNECT_ATTEMPTS = 3
const BASE_RECONNECT_DELAY_MS = 800

function buildWsUrl() {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${window.location.host}/api/v1/chat/ws`
}

export function createChatChannel({ onEvent, onStateChange } = {}) {
  let ws = null
  let reconnectAttempts = 0
  let reconnectTimer = null
  let intentionallyClosed = false
  let pendingResolve = null
  let pendingReject = null
  let connectResolve = null

  function setState(state) {
    if (onStateChange) onStateChange(state)
  }

  function dispatch(event) {
    if (onEvent) onEvent(event)
    // chat.done / error 终结当前 send 的 Promise
    if (pendingResolve && (event.type === 'chat.done' || event.type === 'error')) {
      const resolve = pendingResolve
      pendingResolve = null
      pendingReject = null
      resolve(event)
    }
  }

  function handleMessage(raw) {
    let event
    try {
      event = JSON.parse(raw)
    } catch {
      return
    }
    if (event.type === 'session.ready') {
      reconnectAttempts = 0
      setState('ready')
      if (connectResolve) {
        const resolve = connectResolve
        connectResolve = null
        resolve()
      }
      // 需要把 session_id 一并交给上层（后端在 meta 帧里下发），否则会话无法续接
      dispatch(event)
      return
    }
    if (event.type === 'error' && (event.code === 'auth_failed' || event.code === 'bad_request')) {
      // 认证级错误：拒绝 pending send，不再重连
      if (pendingReject) {
        const reject = pendingReject
        pendingReject = null
        pendingResolve = null
        reject(new Error(event.message || '认证失败'))
      }
    }
    dispatch(event)
  }

  function scheduleReconnect() {
    if (intentionallyClosed) return
    if (reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
      setState('failed')
      if (pendingReject) {
        const reject = pendingReject
        pendingReject = null
        pendingResolve = null
        reject(new Error('连接断开且重连失败'))
      }
      return
    }
    const delay = BASE_RECONNECT_DELAY_MS * 2 ** reconnectAttempts
    reconnectAttempts += 1
    setState('reconnecting')
    reconnectTimer = setTimeout(() => connect().catch(() => {}), delay)
  }

  function connect() {
    return new Promise((resolve, reject) => {
      const token = getAuthToken()
      if (!token) {
        reject(new Error('未登录，无法建立对话连接'))
        return
      }
      intentionallyClosed = false
      setState('connecting')
      ws = new WebSocket(buildWsUrl())
      connectResolve = resolve

      ws.onopen = () => {
        ws.send(JSON.stringify({ type: 'auth', token }))
      }
      ws.onmessage = (msg) => {
        handleMessage(msg.data)
      }
      ws.onerror = () => {
        connectResolve = null
        reject(new Error('WebSocket 连接失败'))
      }
      ws.onclose = () => {
        ws = null
        connectResolve = null
        // 断连后服务端不会再补 chat.done，必须在这里终结悬挂的 send，避免界面卡住
        if (pendingReject) {
          const reject = pendingReject
          pendingReject = null
          pendingResolve = null
          reject(new Error('连接已断开，本次回答未完整结束'))
        }
        if (!intentionallyClosed) {
          setState('disconnected')
          scheduleReconnect()
        }
      }
    })
  }

  function ensureReady() {
    if (ws && ws.readyState === WebSocket.OPEN) return Promise.resolve()
    return connect()
  }

  function send(payload) {
    return new Promise((resolve, reject) => {
      ensureReady()
        .then(() => {
          pendingResolve = resolve
          pendingReject = reject
          const frame = {
            type: 'chat.send',
            id: payload.id || `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
            ...payload,
          }
          ws.send(JSON.stringify(frame))
        })
        .catch(reject)
    })
  }

  function cancel(msgId) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'chat.cancel', id: msgId }))
    }
  }

  function close() {
    intentionallyClosed = true
    if (reconnectTimer) clearTimeout(reconnectTimer)
    if (ws) {
      try {
        ws.close()
      } catch {
        /* ignore */
      }
      ws = null
    }
  }

  return { connect, send, cancel, close }
}
