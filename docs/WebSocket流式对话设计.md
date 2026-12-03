# WebSocket 流式对话设计文档

> 版本 v1.1（2026-06 落地） | 前置文档：[重构优化项.md](./重构优化项.md)（优化项 #8~#11 的落地设计；v1.1 已实现工具事件、心跳、断线续接与旧端点下线）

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
| `chat.cancel` | `id`（对应 chat.send 的 id） | 中断当前生成。服务端置取消标志（协作式 `asyncio.Event`，**不是** `Task.cancel`），生成循环在下一次事件边界收尾；正在执行的工具调用需等本次调用返回/超时才会真正停手，随后回 `chat.done` + `cancelled: true` |
| `session.resume` | `id?, session_id, last_seq?` | 断线重连续接：按 `msg_id`（优先）或 `session_id` 找可续接的流，回放 `seq > last_seq` 的事件后接着实时推送（见 §5） |
| `ping` | — | 应用层心跳探测，服务端回 `pong` |
| `pong` | — | 对服务端空闲 `ping` 的应答；服务端 75s 无任何入站帧即主动关闭（4408） |

### 3.2 服务端 → 客户端

| type | 字段 | 说明 | 映射现有事件 |
|---|---|---|---|
| `session.ready` | `session_id` | 认证成功/新会话创建后下发 | — |
| `chat.delta` | `id, content` | 文本增量（打字机） | `synthesis.delta` → `delta` |
| `chat.trace` | `id, stage, title, content, payload` | 过程事件：识别意图/策略检查/工具结果/证据汇总 | 现有 `trace` |
| `chat.tool_start` | `id, seq, tool, content, payload` | **已实现**：工具调用开始（"正在执行 mx_search…"） | `core/execution.py` 的 `tool_call_started` → trace |
| `chat.tool_result` | `id, seq, tool, status, content, payload` | **已实现**：工具完成/失败摘要（耗时、错误） | `tool_call_completed` / `tool_call_failed` / `tool_call_fallback` |
| `chat.tool_retry` | `id, seq, tool, content` | **已实现**：工具重试 | `tool_call_retried` |
| `chat.evidence` | `id, seq, items[], gaps[]` | **已实现**：证据折叠块，`items[].{source,slot,slotLabel,summary,sourceKind,freshness,reliability,asOf,webSources[]}` | `evidence.normalized`（core）/ pipeline 的 `evidence` 事件 |
| `chat.rag_source` | `id, sources[]` | **预留（P1 RAG）**：引用文档来源 `[{doc_name, page, snippet}]` | 后续 #47/#49 实现 |
| `chat.recommendation` | `id, items[]` | **预留（P1 推荐）**：推荐卡片结构化数据 | 后续 #29 实现 |
| `chat.done` | `id, seq, cancelled?` | 本轮生成结束（由 hub 统一发布，保证只发一次） | `synthesis.completed` 之后 |
| `session.resumed` | `id, session_id, from_seq, finished` | 续接成功回执（`finished=true` 表示流已结束，仅回放尾部） | — |
| `error` | `id?, code, message` | 错误。致命错误（认证失败等）随后关闭连接 | 现有 `error` |
| `ping` | `ts` | 服务端空闲心跳，客户端回 `pong` | — |
| `pong` | — | 客户端 `ping` 的应答 | — |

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
backend/app/api/chat_ws.py            # WS 路由与连接生命周期（收帧/转发/心跳/续接）
backend/app/services/chat_ws_hub.py   # 生成流注册表：事件缓冲、订阅者队列、取消、TTL 清理
```

- `chat_ws.py`：FastAPI `WebSocket` 端点。职责：收帧 → 校验 → 分发；每个连接一个 receive 协程 + 一个转发协程 + 一个心跳协程。生成任务**只往流里 publish**，不直接写 socket，因此断线重连后新连接可以接着转发。
- `chat_ws_hub.py`（`GenerationStream`）：
  - `open_stream` / `publish`：登记生成流；每个事件加自增 `seq`，写入缓冲并广播给订阅者。
  - `attach` / `detach`：订阅与退订；`attach` 在同一 tick 内完成"回放 backlog + 入列"，不会漏事件。无订阅者时启动 20s 宽限期（`DETACH_GRACE_SECONDS`），超时才取消生成，避免断线后 LLM 空跑。
  - `cancel_task`：协作式取消（置 `asyncio.Event`）。
  - `finish_stream`：广播结束哨兵；流保留 5 分钟（`STREAM_TTL_SECONDS`，单用户最多 4 条）供重连回放尾部。
  - `push_to_user`：服务端主动推送入口（为后续推荐异步结果预留，当前无调用方）。
- Agent 侧改动：复用 `chat_service.iter_chat_stream_events()` 事件生成器，WS 适配层把事件改名映射为 §3.2 的 type。工具事件来自 `core/execution.py` 的 `on_event`（`core/runtime.py` 线程 + 队列透传）与 `general_chat/executor.py` 的 `on_event`（`general_chat/pipeline.py` 线程 + 队列透传）。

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
- 心跳：服务端每 25s 下发 `ping`，75s 内没有任何入站帧（含客户端 `pong`）判定对端已死并以 4408 关闭；客户端每 25s 发 `ping`，70s 无 `pong` 主动 close 触发重连。
- 断线**不立即取消生成**：先解绑订阅者，宽限期内重连即续接，超时才取消（`chat_ws_hub.DETACH_GRACE_SECONDS`）。转发协程写失败（半开连接）会解绑并以 1011 关闭连接。

---

## 五、断线续接

- 每轮生成的事件按 `msg_id` 缓冲在内存，每个事件带自增 `seq`；`chat.done` 也进缓冲，保证重连后能收到收尾帧。
- 客户端重连 → `auth` → `session.resume({id, session_id, last_seq})`：
  - 该 `msg_id` 的流仍在跑 → 回放 `seq > last_seq` 的事件后接实时流，并回 `session.resumed{finished:false}`；
  - 若已完成且在保留期内 → 只回放尾部（含 `chat.done`）+ 结束哨兵，`session.resumed{finished:true}`；
  - 找不到 → `session_not_found`，前端把该轮标记为"未完整结束"。
- 前端按 `seq` 去重（丢弃 `seq <= lastSeq`），并用 `resumedFor` 记录已续接的 `msg_id`，避免新会话首发被整轮重放。
- 不引入 Redis；单进程内存足够，exe 打包场景也兼容（多实例部署需外部共享状态）。

---

## 六、前端改造

| 位置 | 改动 |
|---|---|
| `frontend/src/api/chatWs.js` | WS 封装：连接管理、自动重连（指数退避，最多 3 次）、auth 首帧、`ping/pong` 心跳、断线保留 pending 并按 `last_seq` 续接 |
| `frontend/src/components/ChatAssistant.vue` | 消费 `chat.delta/trace/tool_start/tool_result/tool_retry/evidence`、`chat.cancel` 停止生成；`chat.evidence` 交给 `ChatEvidence.vue` 渲染证据折叠块 |
| `frontend/src/components/ChatEvidence.vue` | 证据折叠块：来源、槽位标签、采集时点、可信度、时效、网页链接 |
| 路由/模式选择 | `mode` 字段替代原来的两个端点选择（旧 NDJSON 端点已删除，无回退分支） |

---

## 七、实施步骤

1. ~~`chat_ws.py` + `chat_ws_hub.py`：端点、认证、chat.send/cancel/done 闭环~~（已完成）
2. ~~前端 `chatWs.js` + ChatAssistant 切换，跑通普通/general 两种 mode~~（已完成；旧 NDJSON 端点与 `endpoint` 参数已删除）
3. ~~`core/execution.py` 补发 `tool_start/tool_result` 事件，前端过程卡片~~（已完成，通用聊天链路同样补发）
4. ~~`session.resume` 断线续接 + 前端自动重连 + 双向心跳~~（已完成）
5. 预留事件（`chat.rag_source`、`chat.recommendation`）随 RAG（#47~#49）/推荐（#29）阶段实装。
6. ~~联调稳定后移除旧 NDJSON 端点与前端回退分支~~（已完成）

## 八、风险与注意点

- **认证时序**：首帧 auth 之前不得处理任何业务帧。
- **任务泄漏**：断线后先留 20s 宽限期（等重连续接），超时未重连才取消生成；转发协程异常会主动关闭连接，避免事件堆在无人消费的队列里。
  - 单进程内存：流缓冲与取消标志都在 `chat_ws_hub` 进程内，多实例部署时续接请求必须落到同一实例（需要粘性会话或外部共享存储）。
- **并发写**：所有 send 经单一写锁/队列，禁止多协程直接写同一 WebSocket。
- **exe 部署**：uvicorn 需 `ws="websockets"`（`uvicorn[standard]` 已含），无额外依赖。
- **心跳**：同时启用协议层 ping/pong 与应用层超时，穿透代理（Nginx 默认 60s 空闲断连需配 `proxy_read_timeout`）。
