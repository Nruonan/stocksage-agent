# WebSocket 流式对话设计文档

> 版本 v1.0 | 前置文档：[重构优化项.md](./重构优化项.md)（优化项 #8~#11 的落地设计）

---

## 一、背景与目标

### 现状
- 对话流式基于 **HTTP POST + NDJSON 单向流**（`backend/app/api/chat.py` 的 `/chat/stream`、`/chat/general/stream`）。
- 事件类型已有雏形：`delta / trace / error / status / telemetry`（见 `agents/langchain_runtime/core/events.py`）。
- 局限：
  1. **单向**：连接建立后服务端无法主动推送（如后台任务完成、推荐结果异步就绪）。
  2. **无法中断**：用户点"停止生成"只能前端丢弃数据，后端 Agent 仍在跑，浪费 LLM token。
  3. **无状态**：每次请求重建上下文，断线后无法续接。
  4. **二端点分裂**：普通对话和 general 对话两条 NDJSON 通道，前端两套处理逻辑。

### 目标
- 用 **单条 WebSocket 连接**承载对话全生命周期：发送消息、流式接收、中途打断、会话续接、服务端主动推送。
- 协议设计为后续 RAG 引用、推荐卡片等结构化事件预留扩展位。
- 旧 NDJSON 端点保留一个版本周期做兼容，前端灰度切换。

---

## 二、连接与认证

### 端点
```
ws://{host}/api/v1/chat/ws      # chat_ws.py 的 router prefix=/chat，main.py 注册时再加 prefix=/api/v1
```

### 认证
浏览器 WebSocket 无法带自定义 Header，采用 **首帧认证**：
1. 前端连接后第一条消息发送 `{ "type": "auth", "token": "<JWT>" }`。
2. 服务端用现有 `auth_service` 校验；失败回 `{ "type": "error", "code": "auth_failed" }` 并关闭连接（code 4401）。
3. 未认证连接 5 秒内未发 auth 帧 → 关闭（code 4400）。
4. 认证成功后进入会话循环，连接上下文绑定 `user_id`。

---

## 三、消息协议

统一 JSON 文本帧。字段 `id` 用于请求-响应关联；`session_id` 标识会话（断线续接用）。

### 3.1 客户端 → 服务端

| type | 字段 | 说明 |
|---|---|---|
| `auth` | `token` | 首帧认证，见上 |
| `chat.send` | `id, session_id?, content, mode?` | 发送消息。`mode`: `general`（默认）/ `analysis`。无 `session_id` 则新建会话并回发 |
| `chat.cancel` | `id`（对应 chat.send 的 id） | 中断当前生成。服务端取消 Agent 任务（asyncio.Task.cancel），回 `chat.done` + `cancelled: true` |
| `session.resume` | `session_id` | 断线重连续接：回发该会话最后一条完整回复；若正在生成则续传 delta（见 §5） |
| `ping` | — | 应用层心跳（备用，WS 协议层 ping/pong 为主） |

### 3.2 服务端 → 客户端

| type | 字段 | 说明 | 映射现有事件 |
|---|---|---|---|
| `session.ready` | `session_id` | 认证成功/新会话创建后下发 | — |
| `chat.delta` | `id, content` | 文本增量（打字机） | `synthesis.delta` → `delta` |
| `chat.trace` | `id, stage, title, content, payload` | 过程事件：识别意图/策略检查/工具结果/证据汇总 | 现有 `trace` |
| `chat.tool_start` | `id, tool, title` | **新增**：工具调用开始（"正在查询行情…"） | `core/execution.py` 改造产生 |
| `chat.tool_result` | `id, tool, summary, payload` | 工具结果摘要（可折叠展示） | 现有 `tool.result` trace 升级 |
| `chat.rag_source` | `id, sources[]` | **预留（P1 RAG）**：引用文档来源 `[{doc_name, page, snippet}]` | 后续 #16/#17 实现 |
| `chat.recommendation` | `id, items[]` | **预留（P1 推荐）**：推荐卡片结构化数据 | 后续 #26 实现 |
| `chat.done` | `id, cancelled?, usage?` | 本轮生成结束 | `synthesis.completed` 拆分 |
| `error` | `id?, code, message` | 错误。致命错误（认证失败等）随后关闭连接 | 现有 `error` |
| `pong` | — | 心跳应答 | — |

### 3.3 错误码

| code | 含义 | 是否关连接 |
|---|---|---|
| `auth_failed` | token 无效/过期 | 是（4401） |
| `bad_request` | 帧格式非法 / 未知 type | 否 |
| `rate_limited` | 触发频率限制 | 否 |
| `agent_error` | Agent 执行内部错误 | 否（本轮终止） |
| `session_not_found` | resume 的会话不存在或不属于该用户 | 否 |

---

## 四、服务端设计

### 4.1 模块结构

```
backend/app/api/chat_ws.py            # 新增：WebSocket 路由与连接生命周期
backend/app/services/chat_ws_hub.py   # 新增：连接管理（user_id → 连接集）、进行中任务注册表
```

- `chat_ws.py`：FastAPI `WebSocket` 端点。职责：收帧 → 校验 → 分发；每个连接一个 receive 协程。
- `chat_ws_hub.py`：
  - `register_task(user_id, msg_id, ws)` / `cancel_task(user_id, msg_id, ws)`：支撑 `chat.cancel`；键含 user_id，避免不同客户端撞同一个 msg_id 时互相覆盖或互相取消。
  - `push_to_user(user_id, event)`：服务端主动推送入口（后续推荐异步结果复用）。
- Agent 侧改动：复用 `chat_service.iter_general_chat_stream_events()` 现有事件生成器，仅新增一个 **WS 适配层**把 `to_ndjson_event()` 的输出改名映射为 §3.2 的 type（`delta→chat.delta` 等），**不动 Agent 核心**。`tool_start` 事件在 `core/execution.py` 工具调用前后补发（优化项 #9）。

### 4.2 单连接执行模型

```
receive loop ──chat.send──▶ spawn asyncio.Task(run_agent)
                                 │ 事件生成器
                                 ▼
                          send_json(chat.delta / trace / ...)
                                 │
                          结束/异常/被取消 ──▶ chat.done / error
```

- 每连接**同时只允许一条进行中的生成**；进行中收到新 `chat.send` → 回 `error(rate_limited)` 提示先打断或等待。
- 断线检测：依赖 WS 协议层 ping/pong（服务端每 20s ping，2 次无 pong 断开）。

---

## 五、断线续接

- 每轮生成的增量事件按 `msg_id` 缓冲在内存（`dict[msg_id, list[event]]`，仅保留最近一次，回复完成后保留 5 分钟）。
- 客户端重连 → `auth` → `session.resume(session_id)`：
  - 若该会话有进行中的任务 → 从缓冲序号续传，之后接实时流；
  - 若已完成且在保留期内 → 一次性回发完整事件回放；
  - 否则 → `session_not_found`。
- 不引入 Redis；单进程内存足够，exe 打包场景也兼容。

---

## 六、前端改造

| 位置 | 改动 |
|---|---|
| `frontend/src/api/chatWs.js`（新增） | WS 封装：连接管理、自动重连（指数退避，最多 3 次）、auth 首帧、事件分发为回调/emitter |
| `frontend/src/store/` 聊天 store | 状态：`connecting / ready / streaming`；消息列表按 `chat.delta` 追加，`chat.trace`/`tool_*` 渲染过程卡片 |
| `frontend/src/components/ChatAssistant.vue` | 替换现有 NDJSON fetch 逻辑为 WS 调用；新增"停止生成"按钮（发 `chat.cancel`）；RAG 引用/推荐卡片渲染位预留 |
| 路由/模式选择 | `mode` 字段替代原来的两个端点选择 |

灰度策略：store 增加 `useWs` 开关（默认开，可回退 NDJSON），稳定一个版本后删除旧端点。

---

## 七、实施步骤

1. `chat_ws.py` + `chat_ws_hub.py`：端点、认证、chat.send/cancel/done 闭环（delta 直通现有事件生成器）。
2. 前端 `chatWs.js` + ChatAssistant 切换，跑通普通/general 两种 mode。
3. `core/execution.py` 补发 `tool_start/tool_result` 事件，前端过程卡片。
4. `session.resume` 断线续接 + 前端自动重连。
5. 预留事件（`chat.rag_source`、`chat.recommendation`）占位到协议文档，随 RAG/推荐阶段实装。
6. 联调稳定后移除旧 NDJSON 端点与前端回退分支。

## 八、风险与注意点

- **认证时序**：首帧 auth 之前不得处理任何业务帧。
- **任务泄漏**：连接断开必须 cancel 进行中的 Agent Task，避免 LLM 调用空跑。
- **并发写**：所有 send 经单一写锁/队列，禁止多协程直接写同一 WebSocket。
- **exe 部署**：uvicorn 需 `ws="websockets"`（`uvicorn[standard]` 已含），无额外依赖。
- **心跳**：同时启用协议层 ping/pong 与应用层超时，穿透代理（Nginx 默认 60s 空闲断连需配 `proxy_read_timeout`）。
