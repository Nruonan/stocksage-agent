# 数据库存储与对话记忆设计文档

## 目标

把当前项目中的 AI 舆情分析、AI 数据分析、巴菲特评估、AI 对话助手都沉淀到数据库，并让后续对话可以从数据库读取历史记录作为上下文。

本文只描述数据库现状与推荐设计，不表示这些能力已经全部实现。

## 当前数据库现状

### 数据库配置

当前后端通过 SQLAlchemy async engine 连接数据库：

- 配置入口：`backend/app/config.py`
- 连接入口：`backend/app/models/database.py`
- 默认 `DATABASE_URL`：`postgresql+asyncpg://stocksage:stocksage@localhost:5432/stocksage`
- Docker Compose 中包含 PostgreSQL 服务，并给后端注入 PostgreSQL `DATABASE_URL`

注意：`README.md`、`.env.example` 与当前代码均指向 PostgreSQL。本地如果没有启动 PostgreSQL 或没有正确配置 `DATABASE_URL`，历史表初始化和写入会失败。

### 当前已有 ORM 表

| 表名 | 模型 | 主要用途 |
| --- | --- | --- |
| `analysis_history` | `AnalysisHistory` | 存储舆情、数据分析、巴菲特、聊天等历史内容 |
| `analysis_reports` | `AnalysisReport` | 旧版个股深度分析报告 |
| `user_preferences` | `UserPreference` | 用户偏好设置 |

### 当前保存链路观察

| 功能 | 当前保存状态 | 说明 |
| --- | --- | --- |
| AI 舆情分析 | 部分已保存 | `agent_api.py` 收集 `delta` 内容后后台线程调用 `history_service.save_analysis(type=sentiment)` |
| AI 数据分析 | 部分已保存 | 同上，保存为 `type=data_analysis` |
| 巴菲特流式评估 | 未完整保存 | `buffett_service.iter_buffett_ai_report_events()` 当前只流式 yield 事件，没有在完成后落库 |
| AI 对话助手 | 已保存 | `chat_service.iter_chat_stream_events()` 按 `session_id` 装载服务端会话上下文，并在 `finally` 中落 `conversation_messages` + `analysis_history`（异常/取消也保存已生成部分） |
| 历史记录查询 | 已有接口 | `/api/v1/history/list`、详情、删除、清空 |

### 为什么会感觉“数据库没有作用”

1. 数据库默认依赖 PostgreSQL，本地未启动 PostgreSQL 时写库会失败。
2. 舆情和数据分析保存逻辑在后台线程中执行，并吞掉异常，失败时前端无感知。
3. 巴菲特评估和聊天没有完整落库链路。
4. 对话上下文依赖前端传入的 `history`，没有主动从数据库加载历史。
5. 当前只有一个通用 `analysis_history` 表，缺少会话、消息、流式事件、上下文引用等细粒度记录。

## 推荐设计原则

- 保留现有 `analysis_history` 作为兼容历史列表的聚合表。
- 新增多张细粒度表，分别记录会话、消息、分析任务、流式事件、报告产物、上下文引用。
- 前端仍可调用现有历史记录接口，后端内部逐步切换为更细的表结构。
- 每次 AI 调用都要有可追踪的 `run_id` 或 `session_id`。
- 聊天时从数据库读取最近会话和相关分析摘要，再传给 coordinator。
- 不保存 API Key、原始密钥、完整系统 prompt 等敏感信息。

## 推荐多表结构

### 1. `conversation_sessions`

记录一次聊天会话。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint / integer PK | 会话 ID |
| `user_id` | varchar(64) | 用户标识，当前可固定为 `default` |
| `title` | varchar(256) | 会话标题，可由首条消息生成 |
| `stock_code` | varchar(16) nullable | 关联股票代码 |
| `stock_name` | varchar(64) nullable | 关联股票名称 |
| `status` | varchar(32) | `active` / `archived` |
| `created_at` | datetime | 创建时间 |
| `updated_at` | datetime | 更新时间 |

用途：

- 支持一个用户多轮连续对话。
- 聊天记录不再只依赖前端内存。
- 可以按股票维度恢复历史会话。

### 2. `conversation_messages`

记录每条用户消息和助手回复。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint / integer PK | 消息 ID |
| `session_id` | bigint FK | 所属会话 |
| `user_id` | varchar(64) | 用户标识 |
| `role` | varchar(32) | `user` / `assistant` / `system` |
| `content` | text | 消息正文 |
| `stock_code` | varchar(16) nullable | 消息关联股票 |
| `stock_name` | varchar(64) nullable | 消息关联股票名 |
| `token_count` | integer nullable | 估算 token 数 |
| `created_at` | datetime | 创建时间 |

用途：

- 保存每一轮问答。
- 对话时读取最近 N 条消息作为上下文。
- 支持按股票过滤聊天历史。

### 3. `analysis_runs`

记录一次 AI 分析任务，包括舆情、数据分析、巴菲特评估、DeepResearch 等。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint / integer PK | 分析任务 ID |
| `user_id` | varchar(64) | 用户标识 |
| `session_id` | bigint nullable | 若由聊天触发，可关联会话 |
| `analysis_type` | varchar(32) | `sentiment` / `data_analysis` / `buffett` / `chat` / `research` |
| `stock_code` | varchar(16) nullable | 股票代码 |
| `stock_name` | varchar(64) nullable | 股票名称 |
| `title` | varchar(256) | 分析标题 |
| `status` | varchar(32) | `running` / `succeeded` / `failed` / `cancelled` |
| `request_payload` | text / json | 请求参数快照 |
| `error_message` | text nullable | 失败原因 |
| `started_at` | datetime | 开始时间 |
| `finished_at` | datetime nullable | 结束时间 |
| `created_at` | datetime | 创建时间 |

用途：

- 每次分析都可追踪状态。
- 流式分析中途失败也能留下记录。
- 未来可以展示“任务执行历史”和“失败原因”。

### 4. `analysis_events`

记录流式输出事件。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint / integer PK | 事件 ID |
| `run_id` | bigint FK | 所属分析任务 |
| `event_index` | integer | 事件顺序 |
| `event_type` | varchar(32) | `thinking` / `status` / `delta` / `summary` / `error` / `done` |
| `content` | text nullable | 事件内容 |
| `raw_event` | text / json nullable | 原始事件 JSON |
| `created_at` | datetime | 创建时间 |

用途：

- 可回放流式输出过程。
- 便于排查 Agent 在哪一步失败。
- 也可以只在开发模式保存，生产只保存最终报告。

### 5. `analysis_artifacts`

记录最终产物，例如 Markdown 报告、摘要、结构化评分。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint / integer PK | 产物 ID |
| `run_id` | bigint FK | 所属分析任务 |
| `artifact_type` | varchar(32) | `markdown` / `summary` / `json` / `download` |
| `title` | varchar(256) | 产物标题 |
| `content` | text | 产物正文 |
| `content_hash` | varchar(64) nullable | 内容 hash，避免重复 |
| `created_at` | datetime | 创建时间 |

用途：

- 舆情分析、数据分析、巴菲特报告都保存为产物。
- 历史记录列表可以读取这里的摘要。
- 下载 Markdown 时直接读取最终产物。

### 6. `conversation_context_refs`

记录某次聊天引用了哪些历史分析或消息。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | bigint / integer PK | 记录 ID |
| `session_id` | bigint FK | 会话 ID |
| `message_id` | bigint FK | 当前用户消息或助手消息 |
| `source_type` | varchar(32) | `message` / `analysis_run` / `artifact` / `analysis_history` |
| `source_id` | bigint | 来源 ID |
| `reason` | varchar(256) nullable | 引用原因 |
| `created_at` | datetime | 创建时间 |

用途：

- 对话回答可追溯：知道本次回答参考了哪些历史记录。
- 后续可做“引用来源”展示。
- 便于排查 AI 是否使用了错误上下文。

### 7. `analysis_history`

建议继续保留，但定位改为“历史列表兼容聚合表”。

当前字段已包含：

| 字段 | 说明 |
| --- | --- |
| `id` | 记录 ID |
| `user_id` | 用户标识 |
| `date` | 日期 |
| `type` | `sentiment` / `data_analysis` / `buffett` / `chat` |
| `stock_code` | 股票代码 |
| `stock_name` | 股票名称 |
| `title` | 标题 |
| `content` | Markdown 内容 |
| `created_at` | 创建时间 |

推荐调整方式：

- 短期：继续把最终报告写入该表，保证现有历史抽屉可用。
- 中期：新增 `run_id` 或 `artifact_id` 字段，指向细粒度表。
- 长期：历史列表从 `analysis_artifacts` 聚合，不再依赖重复正文。

## 推荐关系图

```text
conversation_sessions
  └── conversation_messages
        └── conversation_context_refs

analysis_runs
  ├── analysis_events
  └── analysis_artifacts

analysis_history
  └── 兼容历史列表，可指向 analysis_runs / analysis_artifacts
```

## 数据流设计

### 舆情分析 / 数据分析 / 巴菲特评估

```text
用户触发分析
  -> 创建 analysis_runs(status=running)
  -> 流式事件逐条写入 analysis_events
  -> 聚合 delta 得到最终 Markdown
  -> 写入 analysis_artifacts
  -> 同步写入 analysis_history 兼容历史抽屉
  -> 更新 analysis_runs(status=succeeded, finished_at)
```

如果失败：

```text
异常发生
  -> 写入 analysis_events(type=error)
  -> 更新 analysis_runs(status=failed, error_message)
  -> 前端仍收到 error 事件
```

### AI 对话助手

```text
用户发送消息
  -> 若没有 session_id，创建 conversation_sessions
  -> 写入 conversation_messages(role=user)
  -> 从数据库读取上下文：
       1. 当前 session 最近 N 条消息
       2. 当前股票最近 N 条分析产物
       3. 用户最近 N 条全局聊天摘要
  -> 记录 conversation_context_refs
  -> 调用 coordinator / Agent
  -> 聚合 assistant delta
  -> 写入 conversation_messages(role=assistant)
  -> 可选写入 analysis_history(type=chat)
```

## 对话上下文读取策略

建议按以下优先级取上下文：

1. 当前会话最近 8-12 条消息。
2. 当前股票最近 3 条分析产物，例如舆情、数据分析、巴菲特。
3. 用户最近 3 条全局聊天记录。
4. 用户偏好设置，例如风险偏好、投资风格。

上下文应压缩后传给 LLM，避免超长：

```text
每条历史记录保留：
- 类型
- 标题
- 股票
- 生成时间
- 关键摘要或前 800-1200 字
```

不建议直接把所有历史全文塞给模型。

## 最小可行实现顺序

### Phase 1：补齐现有单表历史

目标：先让现有 `analysis_history` 真正覆盖四类记录。

1. 聊天完成后，把用户问题和助手回答保存为 `type=chat`。
2. 巴菲特流式报告完成后保存为 `type=buffett`。
3. 对话开始前，从 `analysis_history` 读取最近聊天和当前股票分析记录，合并到 coordinator history。
4. 保存失败时记录日志，不再静默吞掉异常。

优点：改动最小，前端历史抽屉可继续使用。

缺点：一条记录同时承担会话、消息、报告三种职责，不够细。

### Phase 2：新增会话与消息表

目标：让聊天具备真正的数据库会话记忆。

新增：

- `conversation_sessions`
- `conversation_messages`

保留：

- `analysis_history(type=chat)` 作为历史列表兼容层。

### Phase 3：新增分析任务与产物表

目标：让每次流式分析有状态、有事件、有最终产物。

新增：

- `analysis_runs`
- `analysis_events`
- `analysis_artifacts`

保留：

- `analysis_history` 作为列表聚合与旧接口兼容。

### Phase 4：新增上下文引用表

目标：让每次 AI 回答知道自己引用了哪些历史记录。

新增：

- `conversation_context_refs`

## 推荐索引

| 表 | 索引 |
| --- | --- |
| `conversation_sessions` | `(user_id, updated_at)`、`(user_id, stock_code, updated_at)` |
| `conversation_messages` | `(session_id, created_at)`、`(user_id, created_at)` |
| `analysis_runs` | `(user_id, analysis_type, created_at)`、`(stock_code, created_at)` |
| `analysis_events` | `(run_id, event_index)` |
| `analysis_artifacts` | `(run_id, artifact_type)`、`(created_at)` |
| `analysis_history` | `(user_id, type, created_at)`、`(stock_code, created_at)` |

## 示例 ORM 结构草案

下面是结构草案，不是当前已实现代码。

```python
class ConversationSession(Base):
    __tablename__ = "conversation_sessions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(64), nullable=False, default="default")
    title = Column(String(256), nullable=True)
    stock_code = Column(String(16), nullable=True)
    stock_name = Column(String(64), nullable=True)
    status = Column(String(32), nullable=False, default="active")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"
    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, nullable=False)
    user_id = Column(String(64), nullable=False, default="default")
    role = Column(String(32), nullable=False)
    content = Column(Text, nullable=False)
    stock_code = Column(String(16), nullable=True)
    stock_name = Column(String(64), nullable=True)
    token_count = Column(Integer, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(64), nullable=False, default="default")
    session_id = Column(Integer, nullable=True)
    analysis_type = Column(String(32), nullable=False)
    stock_code = Column(String(16), nullable=True)
    stock_name = Column(String(64), nullable=True)
    title = Column(String(256), nullable=True)
    status = Column(String(32), nullable=False, default="running")
    request_payload = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    started_at = Column(DateTime, server_default=func.now())
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class AnalysisEvent(Base):
    __tablename__ = "analysis_events"
    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(Integer, nullable=False)
    event_index = Column(Integer, nullable=False)
    event_type = Column(String(32), nullable=False)
    content = Column(Text, nullable=True)
    raw_event = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class AnalysisArtifact(Base):
    __tablename__ = "analysis_artifacts"
    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(Integer, nullable=False)
    artifact_type = Column(String(32), nullable=False)
    title = Column(String(256), nullable=True)
    content = Column(Text, nullable=False)
    content_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
```

## 实现注意事项

1. 不要在流式接口中直接阻塞写大量事件，可以批量写或只保存最终产物。
2. 如果保留后台线程保存历史，需要记录失败日志，不能静默吞异常。
3. 对话上下文读取要有数量和字符数上限。
4. 同一条助手回答可以同时写入 `conversation_messages` 和 `analysis_history(type=chat)`，前者用于记忆，后者用于现有历史抽屉。
5. 对 AI 输出要继续保留投资风险免责声明。
6. 数据库连接应与文档保持一致：当前 README、环境模板与代码默认值均应保持 PostgreSQL + `asyncpg`。

## 建议下一步

如果要最小改动补齐功能，建议先做 Phase 1：

- 保留现有 `analysis_history` 表。
- 修复巴菲特和聊天的保存缺口。
- 对话时从 `analysis_history` 读取最近记录。
- 增加保存失败日志。

如果要做长期可扩展版本，再按 Phase 2 和 Phase 3 新增多表结构。
