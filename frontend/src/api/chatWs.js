/**
 * WebSocket 聊天通道 — 双向流式对话封装。
 * 协议见 docs/WebSocket流式对话设计.md。
 *
 * 用法：
 *   const channel = createChatChannel({ onEvent })
 *   await channel.connect()
 *   await channel.send({ content, mode, history, ... })  // 事件经 onEvent 回调
 *   channel.cancel()                                      // 中断当前生成
 *
 * 能力：
 * - 应用层心跳（客户端 ping / 服务端 ping 均回 pong），无 pong 超时主动断开重连；
 * - 断线重连后凭 session_id + last_seq 续接未完成的生成，已收到的增量不重复。
 */
import { getAuthToken } from '@/utils/auth'

const MAX_RECONNECT_ATTEMPTS = 3
const BASE_RECONNECT_DELAY_MS = 800
const PING_INTERVAL_MS = 25000
// 超过该时长没有任何 pong/业务帧即判定死连接（服务端 75s 无入站帧会主动断开）
const PONG_TIMEOUT_MS = 70000
// 软失败：服务端仍会继续产出正文并以 chat.done 收尾，不能在此终结本轮
export const SOFT_ERROR_CODES = new Set([
  'tool_failed',
  'gap_incomplete',
  'budget_exhausted',
  'deep_degraded',
  'llm_failed',
])

function buildWsUrl() {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${window.location.host}/api/v1/chat/ws`
}

export function createChatChannel({ onEvent, onStateChange } = {}) {
  let ws = null
  let reconnectAttempts = 0
  let reconnectTimer = null
  let pingTimer = null
  let lastPongAt = 0
  let intentionallyClosed = false
  let disconnectedOnce = false
  let sessionId = null
  // 进行中的一轮：{ id, sessionId, lastSeq, resolve, reject }
  let pending = null
  // 已为该 msg id 发过 resume，避免重放整轮
  let resumedFor = null
  let connectResolve = null
  let connectReject = null

  function setState(state) {
    if (onStateChange) onStateChange(state)
  }

  function settlePending(event) {
    if (!pending) return
    const { resolve, reject } = pending
    pending = null
    if (event && event.type === 'error') {
      // 带上 code，调用方据此区分硬失败类型；真实原因走 message
      const error = new Error(event.message || event.content || '对话失败')
      error.code = event.code || ''
      reject(error)
      return
    }
    resolve(event)
  }

  function dispatch(event) {
    if (onEvent) onEvent(event)
  }

  function trackSeq(event) {
    if (!pending) return
    if (event.id && pending.id && event.id !== pending.id) return
    if (typeof event.seq === 'number' && event.seq > pending.lastSeq) {
      pending.lastSeq = event.seq
    }
  }

  function sendFrame(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload))
      return true
    }
    return false
  }

  function startHeartbeat() {
    stopHeartbeat()
    lastPongAt = Date.now()
    pingTimer = setInterval(() => {
      if (!ws || ws.readyState !== WebSocket.OPEN) return
      if (Date.now() - lastPongAt > PONG_TIMEOUT_MS) {
        // 心跳无应答：主动断开，交给 onclose 走重连
        try {
          ws.close()
        } catch {
          /* ignore */
        }
        return
      }
      sendFrame({ type: 'ping' })
    }, PING_INTERVAL_MS)
  }

  function stopHeartbeat() {
    if (pingTimer) clearInterval(pingTimer)
    pingTimer = null
  }

  function handleMessage(raw) {
    let event
    try {
      event = JSON.parse(raw)
    } catch {
      return
    }
    lastPongAt = Date.now()

    if (event.type === 'pong') return
    if (event.type === 'ping') {
      sendFrame({ type: 'pong' })
      return
    }

    if (event.type === 'session.ready') {
      if (event.session_id) sessionId = event.session_id
      reconnectAttempts = 0
      setState('ready')
      if (connectResolve) {
        const resolve = connectResolve
        connectResolve = null
        connectReject = null
        resolve()
      }
      // 只在"确实断过线且这一轮还没续接过"时补发 resume，避免新会话首发也被重放
      if (disconnectedOnce && pending && resumedFor !== pending.id) {
        disconnectedOnce = false
        resumedFor = pending.id
        sendFrame({
          type: 'session.resume',
          id: pending.id,
          session_id: pending.sessionId || sessionId,
          last_seq: pending.lastSeq,
        })
      }
      dispatch(event)
      return
    }

    if (event.type === 'session.resumed') {
      if (event.session_id) sessionId = event.session_id
      dispatch(event)
      return
    }

    if (event.type === 'error' && (event.code === 'auth_failed' || event.code === 'bad_request')) {
      // 认证级错误：终结当前轮并停止重连
      intentionallyClosed = true
      settlePending(event)
      dispatch(event)
      return
    }
    if (event.type === 'error' && event.code === 'session_not_found') {
      settlePending(event)
      dispatch(event)
      return
    }

    // 重放保护：seq 不大于已见水位的事件直接丢弃，避免续接时重复追加
    if (
      pending &&
      typeof event.seq === 'number' &&
      (!event.id || event.id === pending.id) &&
      event.seq <= pending.lastSeq
    ) {
      return
    }
    trackSeq(event)
    dispatch(event)

    if (event.type === 'chat.done') {
      settlePending(event)
      return
    }
    if (event.type === 'error') {
      // 软失败不终结本轮：后续还有 delta 与 chat.done，提前 reject 会丢掉剩余正文
      if (SOFT_ERROR_CODES.has(event.code)) return
      settlePending(event)
    }
  }

  function scheduleReconnect() {
    if (intentionallyClosed) return
    if (reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
      setState('failed')
      if (pending) {
        const { reject } = pending
        pending = null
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
      const socket = new WebSocket(buildWsUrl())
      ws = socket
      connectResolve = resolve
      connectReject = reject

      // 只处理"当前 socket"的落定，旧连接回调不得改动新连接的状态
      function settleConnect(error) {
        if (ws !== socket) return
        const resolveConnect = connectResolve
        const rejectConnect = connectReject
        connectResolve = null
        connectReject = null
        if (error) {
          if (rejectConnect) rejectConnect(error)
        } else if (resolveConnect) {
          resolveConnect()
        }
      }

      socket.onopen = () => {
        socket.send(JSON.stringify({ type: 'auth', token }))
        startHeartbeat()
      }
      socket.onmessage = (msg) => {
        handleMessage(msg.data)
      }
      socket.onerror = () => {
        settleConnect(new Error('WebSocket 连接失败'))
      }
      socket.onclose = () => {
        if (ws === socket) ws = null
        stopHeartbeat()
        // 握手/认证阶段就断开（auth_failed、网络抖动）也必须落定 connect()，否则 send() 永久挂起
        settleConnect(new Error('WebSocket 连接未就绪即断开'))
        if (intentionallyClosed) {
          // 主动关闭：终结悬挂的一轮，避免界面卡住
          if (pending) {
            const { reject: rejectPending } = pending
            pending = null
            rejectPending(new Error('连接已关闭，本次回答未完整结束'))
          }
          return
        }
        setState('disconnected')
        // 保留 pending：重连后凭 last_seq 续接，只有重连彻底失败才报错
        disconnectedOnce = true
        scheduleReconnect()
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
          const id = payload.id || `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
          // 新一轮开始：上一轮的续接状态清零，避免误发 resume 触发整轮重放
          resumedFor = null
          disconnectedOnce = false
          pending = {
            id,
            sessionId: payload.session_id || sessionId,
            lastSeq: 0,
            resolve,
            reject,
          }
          ws.send(JSON.stringify({ type: 'chat.send', ...payload, id }))
        })
        .catch(reject)
    })
  }

  function cancel(msgId) {
    const target = msgId || (pending && pending.id)
    if (target) sendFrame({ type: 'chat.cancel', id: target })
  }

  function close() {
    intentionallyClosed = true
    if (reconnectTimer) clearTimeout(reconnectTimer)
    stopHeartbeat()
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
