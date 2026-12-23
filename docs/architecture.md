# 架构与工程地图

面向后续开发者/Agent 的当前实现说明。书友域细则见 [novel.md](novel.md)，数字与默认值见 [harness-standards.md](harness-standards.md)，最近验证快照见 [verification.md](verification.md)，前端开发见 [../frontend/README.md](../frontend/README.md)。带日期的旧方案/审查/实施任务卡已删除（需要历史时查 git）。

## 1. 总览与依赖方向

```text
bookfriend.composition.create_app()          # 生产组合根；bookfriend.__main__ / uvicorn factory / E2E fixture 共用
  ├─ LocalSettings.from_env()                # local/config.py：校验 env、模型能力、指令、编排上限
  ├─ build_novel_feature(settings)           # novel_app/feature.py：唯一 NovelLibrary + domain/router/policy
  └─ local.server.create_app(settings, features)
       ├─ LocalRuntime(settings, domains, session_policy)   # local/runtime.py + runtime_* mixins
       │    ├─ harness.*                    # 内核：AgentLoop、Session、tools、compaction、context、meter、jobs、subagent
       │    └─ web/                         # frontend 构建产物（FastAPI 托管）
       └─ FastAPI + _SecurityMiddleware + feature routers
```

硬导入规则（`tests/test_harness_boundaries.py`、`tests/test_architecture_boundaries.py`、`test_novel_service.py`、`frontend/eslint.config.js` 静态守卫）：

| 包/层 | 允许依赖 | 禁止 |
|---|---|---|
| `harness` | stdlib + `bookfriend.harness.*` | `local`、`novel`、`novel_app`、FastAPI 等业务/壳依赖 |
| `novel` | stdlib + `bookfriend.novel.*` | `local`、`harness`、`novel_app` |
| `local` | stdlib、FastAPI/Uvicorn/Pydantic、`harness`、`local` | `novel`、`novel_app`、旧 `local/novel_*` 模块 |
| `novel_app` | `local`、`harness`、`novel` | 被 `local`/`harness`/`novel` 反向 import |
| 前端通用层 | React/DOM/通用组件/`api/client.ts`、`api/types.ts` | `features/novel`、`api/novel` 及任何 novel 模块 |

`harness` 目录代码保持无注释/docstring 风格（靠命名/类型/测试）。旧 DAO/旧 `bookfriend-web`/Java platform/quota/projection 模块均不在本树。

## 2. 组合与配置

- `LocalSettings.from_env()`（`local/config.py`）：读取 `.env`（cwd 与仓库根，`setdefault` 不覆盖已有环境变量）与 `os.environ`；校验所有 `HARNESS_*` 项并走 `__post_init__` fail-fast。
- 模型端点：主路由 `HARNESS_{PROVIDER,MODEL,BASE_URL,API_KEY,PROTOCOL,HEADERS,CONTEXT_WINDOW,MAX_OUTPUT_TOKENS,REQUEST_TIMEOUT_S,STREAM_IDLE_TIMEOUT_S,MAX_RETRIES,TIMEOUT_MAX_RETRIES}`；`provider=deepseek` 回退 `DEEPSEEK_API_KEY/BASE_URL`，`provider=mimo` 回退 `MIMO_API_KEY/BASE_URL` 并自动加 `api-key` header；`HARNESS_PROTOCOL` 默认 `chat_completions`（支持 `responses`、`anthropic_messages`）。备用路由 `HARNESS_FALLBACK_*` 要么全空、要么配置齐全（base_url+api_key 等）；部分配置启动失败。启用路由必须声明 `context_window` 与 `max_output_tokens`，否则启动失败。
- `EffectiveModelProfile`（`LocalSettings.effective_profile`）对全部启用路由取保守包络并派生压缩参数：`W_eff=min(window)`、`O_eff=min(max_output)`、`usable=min(window-max_output)`、`M=usable-headroom`、`T=min(floor(W_eff*threshold_ratio), M)`、`R=保留量或 floor(min_usable*retain_ratio)`、`S=显式或 O_eff`、`P=显式或 min(O_eff, floor(M*0.125))`；公式见标准文档。
- 指令：启动时按 `HARNESS_INSTRUCTIONS_FILES` 加载（空→cwd `AGENTS.md`，`off` 禁用；显式缺失/超限/非 UTF-8 失败）；文本加入 `SystemPrompt` 的 `local-instructions`；不写日志/health 正文。
- `LocalRuntime.__init__(settings, *, llm?, route_plan?, circuit_breaker?, tools?, domains?, session_policy?, approval?, pre_execute?, post_execute?)`：
  - 创建/修复持久化（`JsonlSessionPersistence(data_dir/sessions)` → `repair_all_open_turns()`）；
  - 若无注入 LLM，则按 settings 构建 `LlmRuntime` + `RoutePlan` + `ProviderCircuitBreaker`（`_build_llm`）；无模型配置时 `model_configured=False`，服务仍可启动，发送/压缩返回 `503 MODEL_NOT_CONFIGURED`；
  - 构建 `ToolOutputPolicy`（默认预算=有效剪枝预算 P，落盘 `data_dir/artifacts/`）、`SystemPrompt`（默认 system + instructions + `local-untrusted-content`）、工具注册表；
  - `jobs`/`subagent` 默认开启（`HARNESS_*_ENABLED` 可关），分别注册 `job_output/job_list/job_kill` 和 `subagent/send_message/interrupt_agent/list_agents/wait_agent`；
  - 挂载 feature `domains`（先注册/挂载 domain pack 的工具、prompt section/context，再绑定 policy 的工具注册表）；
  - 维护手动模型选择：`_base_route_plan`、`_model_choices`（由 `configured_endpoints` 与 routes 匹配）、`_active_model_index`；启动时加载 `<data_dir>/model-selection.json`（仅 `{provider,model,protocol}`）。
- `create_app(runtime=None, settings=None, features=())`（`local/server.py`）：
  - `_prepare_features` 校验：feature 必须是 `LocalFeature`；name 非空唯一；domain 必须是 `DomainPack` 且 id 唯一；router 路由 `(method,path)` 不重复；最多一个 `session_policy`；`body_limit_overrides` 路径合法、值为正 int 且不重复；`error_prefixes` 为以 `/` 开头、非根且不以 `/` 结尾的字符串，跨 feature 不重复；
  - `runtime is None`：用 settings/features domains/policy 新建 `LocalRuntime`；`runtime` 注入：必须 `LocalRuntime`，`settings`（若给）必须等于 `runtime.settings`，每个 feature domain 必须已按同一实例绑定（`runtime._domains.get(id) is domain`），policy 必须同一对象；否则 `ValueError` fail-fast，不创建任何新库；
  - 最后检查 feature router 的 `(method,path)` 不与框架已有路由冲突；默认无 feature 即无 novel 的通用 app；
  - lifespan：安装 SIGINT/SIGTERM 链式信号处理器（仅主线程），退出时恢复并置 `shutdown` 事件、调用幂等 `runtime.close()`；`app.state.runtime`、`app.state.shutdown_event` 暴露给嵌入方。`LocalServer(uvicorn.Server)` 重写 `shutdown()`，在等连接前调用 `request_shutdown(app)`（沿 `app` 链找 `state.shutdown_event` 置位）；CLI 非 reload 与 E2E fixture 使用 `LocalServer`，直接 `uvicorn --factory` 信号关停可靠、仅程序化 `should_exit` 且无 timeout 仍可能等 SSE。
- production 组合根 `composition.create_app()`：`LocalSettings.from_env()` → `build_novel_feature(settings)` → `local.server.create_app(settings=..., features=(feature,))`。E2E `frontend/e2e/fixture_server.py` 同样调用 `build_novel_feature` 并注入脚本化 LLM/额外 fixture domain。

## 3. 会话事件模型与读模型（`harness/session/`）

- 存储：`<data_dir>/sessions/<session_id>.jsonl`（id 为 uuid hex；`SESSION_ID_MAX_CHARS=128`）。首行 header（`id`、version、created_at、metadata 等），后续为 append-only 事件 `{seq, time, type, data}`；`SESSION_FORMAT_VERSION=1`。
- 已知事件类型（`KNOWN_SESSION_EVENT_TYPES`）：`turn/start|end`、`step/start|end`、`user/message`、`developer/message`、`system/message`、`assistant/message|attempt|stream`、`tool/call|result`、`request/header|context`、`session/end-seed`、`agent/inbox/spliced`、`llm/retry|retry-started`、`approval/asked|decided`、`compaction/start|summary|end|prune`、`subagent/catalog|descriptor|start|end`、`job/registered|settled`。载荷由 `session/events.py` 严格校验（lossless JSON、usage、blocks、surface 操作等）。
- Surface：`SURFACE_EVENT_TYPES`（system/developer/user/assistant message、tool/result）经 `SurfaceOp`（append/replace）折叠为当前可见消息；`SessionSurface` 是纯 fold。`assistant/stream` 等瞬时/日志事件不入 surface。`views.py` 从事件派生 `messages`（标注 `interrupted`）、`presentations`（按 callId 合并 `tool/call` 与 `tool/result` 的 `callView/resultView/meta/error/truncated/originalTokens/omittedChars/spillPath/resultText`）、`usage`（summary + attempts）、`interruptedDraft`（硬崩溃时从持久化 `assistant/stream` 重建 `{text,turn,reason}`）。`payloads.py` 构造事件载荷。
- 标题：显式标题优先（`normalise_title`，`title_max_chars` 默认 80，超出 `…`）；否则取全部事件中第一条非 context 人类 `user/message`；`compaction/checkpoint`/runtime context 不覆盖；列表与视图共用 `title_from_events`/`normalise_title`。
- 修复（`repair.py`）：启动时 `repair_all_open_turns` 对未闭合 turn 追加 `tool/result`（`TOOL_OUTCOME_UNKNOWN`/`TOOL_NOT_STARTED`）与 `turn/end(interrupted)`；重复执行幂等。坏 JSONL 在列表跳过并记 warning，直接 GET 返回 `422 SESSION_CORRUPT`；`persistence.list(strict=True)` 可严格列出。
- 恢复语义：关闭调 `agent.dispose(keep_inbox=True)` 保留未完成/排队输入；重启后视图暴露 `pendingInputs`、`needsResume`；必须显式 `POST /resume`；空闲且有 pending 时发送返回 `409 PENDING_INPUTS`；运行中发送进入 follow-up 队列；取消/关闭产生的半成品以 `assistant/message(interrupted=true)` 持久化，硬崩溃半成品经 repair 变 `interruptedDraft`，UI 统一“已中断的回复（未完成）”。

## 4. Agent / LLM / 工具内核（`harness/`）

- Agent 状态机：`Agent`（`agent/loop.py`）包装 `AgentLoop`、`AgentInbox`（`next-step`/`next-turn` 队列，基于事件 `agent/inbox/spliced` 的 `InboxProjection` 推导 pending/claim）；`Phase = IdlePhase | MaintenancePhase | RunningPhase`，`busy` 表示回合或维护进行中。`AgentOptions` 字段：provider/model、reasoning_effort、temperature、max_tokens、stop、`turn_time_budget_s`、`max_parallel_tools`、`route_plan`、`tool_filter`、`subagent_depth`、`max_steps`、`max_tool_calls`（后三者默认 `None`）。`Agent.cancel(cause)` 取消当前回合/维护并可选保留 inbox；`resume_pending()` 恢复 pending；`compact_now()` 手动压缩。
- `turn` 流程：消费 inbox → 可选 pre-step hook（`PreStepDecision(enter/reject/messages)`，reject/空 messages 必须归还 claim，不能吞输入）→ 组装 prompt/context → 反复 step：流式 LLM 增量（text/reasoning/tool-call 进度）→ 落 `assistant/message`/`assistant/attempt` → 执行工具调用 → 落 `tool/call`/`tool/result` → 直到无工具调用或终止原因；结束写 `turn/end`。
- `tool_filter`（`AgentOptions.tool_filter`）：工具名 allowlist，Steps capture 时过滤传给模型的 tools；由 `LocalRuntime._build_state` 使用 `SessionPolicy.tool_filter(header)`；domain `tool_deny` 仅作用于自身 domain 工具。
- LLM（`harness/llm/`）：
  - `LlmRuntime` 管理 adapter 注册/调用；adapter 协议：`chat_completions`（OpenAI Chat）、`responses`（OpenAI Responses）、`anthropic_messages`（Anthropic Messages）；HTTP/SSE 传输 helper 在 `transport.py`、`adapters/http_stream.py`、`stream.py`。
  - `FallbackExecutor` 按 `RoutePlan.routes` 顺序尝试；默认回退码 `RATE_LIMIT/SERVER/TIMEOUT/TRANSPORT/EMPTY_RESPONSE/STREAM_CLOSED`（不默认回退 AUTH/QUOTA/INVALID_REQUEST/CONTENT_REFUSED/CONTEXT_WINDOW_EXCEEDED 等终态）；`allow_fallback_codes` 可覆盖。`RetryExecutor` 处理瞬时错误重试/超时重试/退避抖动；失败分类在 `llm/errors.py`（`DEFAULT_RETRYABLE_CODES` 与回退集合一致）。
  - `ProviderCircuitBreaker` 按 provider 熔断（默认 3 次失败/30s 冷却，`HARNESS_LLM_CIRCUIT_*` 可配）；半开探测释放必须覆盖生成器 close/取消（B4 修复）。
  - usage 归一 `llm/usage.py`；`meter/`：`TokenPolicy` 估算（ASCII 4 chars/token、CJK/宽字符 1 char/token、每 block +4 tokens）与 `TokenMeter` 事件 fold 计量；仅本地展示/压缩判断，不是配额。
- 工具（`harness/tools/`）：
  - `ToolDefinition`: name/description/parameters(schema)/output(`ToolOutput` schema+render+可选 presentation_meta)/execute/timeout_s/concurrency_safe/present_call/present_result/guidance + 副作用字段。`ToolRegistry` 注册与 schema；`ToolPipeline` 做参数校验、pre_execute（默认策略：“只读工具”直接 allow；本地编排/控制工具由 runtime allowlist 直接 allow；其余 `ask` 或 requires_approval → ApprovalProvider；自定义 pre_execute 优先；无 approval provider 时 fail-closed）、并行/超时/取消（超时 `TOOL_TIMEOUT`，调用方取消 `TOOL_ABORTED`）、输出校验与预算。
  - 输出预算：`ToolOutputPolicy`（`local` 用 `settings.tool_output_max_tokens` 或有效 `prune_budget_tokens`）；超预算写完整输出到 `<data_dir>/artifacts/`，历史内保留 head/tail + 省略 marker + `truncated/originalTokens/omittedChars/spillPath`；每次结果（成功/失败/超时）都过预算。`tool/call` 记录 `sideEffects`；`tool/result` 记录 presentation（schema 校验失败不写）。
  - 审批：`ApprovalProvider`/`ApprovalOutcome`（`allow_once/rejected/cancelled/unavailable`）；`ApprovalAudit` 写 `approval/asked`、`approval/decided`。`local/approval.py::LocalApprovalBroker` 生成 `apr_<hex>`，按根会话映射（子代理审批映射到父会话），发布 `approval`/`approval_resolved`，支持 `pending(session)`、`resolve(session,id,decision)`、`cancel_session`/`cancel_all`；取消令牌触发 `cancelled`；resolver 无法匹配/已经解决返回 `None`（API `409 APPROVAL_NOT_PENDING`）。
- 压缩（`harness/compaction/`）：`BasicCompactionEngine` + `region.py`（选择可压缩区间、配对平衡、保留 pinned user brief、开放 turn 安全）、`pruner.py`（工具结果 head/tail 裁剪 token 预算）、`summarizer.py`（`LlmSummarizer`，暖前缀结构化请求，超出输入预算回退扁平 transcript，证据保留 `evidence.py`）、`types.py` 定义 `CompactSpec`。触发：pre-step 压力、手动 `compact`、溢出恢复/模型切换等；事件 `compaction/start|summary|end|prune` 进入会话流；失败按 warning/错误语义处理，不破坏 turn。
- 上下文（`harness/context/`）：`SystemPrompt`（default_text + `PromptSection`/`PromptContext` 按 order、channel、interpolate 组合）+ `agent/prompt.py` 组装；`context/runtime.py` 将动态 runtime context（时间、session reference 等）以 `system/message`/context 消息形式注入并管理刷新；`context/admission.py` 管理 system admission 状态；prompt 中不可信内容统一放入 `local-untrusted-content` section。
- 编排：`JobsNotifier`/`JobRegistry`（任务状态、环形输出缓冲、保留字节、并发上限来自 `LocalSettings`；本地不内置 job 生产者，domain/上层用 `runtime.jobs.start` 或工具）；`SubagentRuntime`（子代理会话 `origin="subagent"`、继承父 `metadata`、深度/并发/全局上限、`subagent/catalog|descriptor|start|end` 事件、审批映射、只读记录；`LocalRuntime` 缓存子代理摘要（按 child 失效），父快照 `resultText` 只给预览 `SUBAGENT_RESULT_PREVIEW_CHARS=400`，完整结果经子代理详情接口；`_child_listener_disposers` 在 settle/父删除/close 释放）。

## 5. 本地运行时与 HTTP/SSE（`local/`）

- `LocalFeature`（`local/features.py`）：`name`、`domains: tuple[DomainPack,...]`、`routers: tuple[APIRouter,...]`、`body_limit_overrides: Mapping[str,int]`、`session_policy: SessionPolicy|None`、`error_prefixes: tuple[str,...]`（feature 自己的 API 前缀，其下框架级 404/405 走统一错误信封；`local` 不硬编码任何业务前缀）。`SessionPolicy`：`prepare_metadata(metadata)->dict`（创建前校验/补默认值，返回新 JSON dict）、`tool_filter(header)->allowlist|None`、`view_fields(header)->mapping`（纯 header 计算，追加到 SessionView/Summary）。runtime 最多一个 policy。
- `LocalRuntime`（`local/runtime.py`，由 `RuntimeEventsMixin`/`RuntimeRoutingMixin`/`RuntimeViewsMixin`/`RuntimeIndexMixin` 组合；模块辅助在 `runtime_support.py`，事件/SSE/编排监听在 `runtime_events.py`，模型路由与元信息在 `runtime_routing.py`，视图与子代理/任务摘要在 `runtime_views.py`，列表摘要索引在 `runtime_index.py`；`runtime.py` 保留核心状态构建、会话生命周期与关闭，并重导出 `view_derived_fields`/`_error_payload` 与支持辅助）：
  - 会话状态 `_SessionState{handle, agent, loop, meter?, status, live_text, published_event_count, view_* 缓存, route_plan, ...}`；`_lifecycle` RLock 序列化 `create/get/submit/resume/subscribe/list/delete/close`，`_lock` 保护内存映射/发布；`_file_lock` 保护删除 unlink；`_deleting` 防止删除中被重开。创建失败清理孤儿文件；删除先置标记并摘除 state/subscribers，再释放 agent/关闭 handle/unlink，失败报错不留半删状态。
  - `create_session(title, *, metadata)`：校验 JSON 可序列化 → policy `prepare_metadata` → 写入 `header.metadata`（含 `title` 规范化）→ 持久化 → `_build_state`（builder 根据 policy tool_filter、model route plan 构建 `Agent`/`TokenMeter`/`BasicCompactionEngine`）→ 返回 `_session_view`。
  - `_session_view(state)`：按 `published_event_count` 取事件前缀，派生 messages/presentations/usage/draft + `pendingInputs/needsResume`（`needsResume = 非 busy 且 status!=running 且有 pending`）+ `title/updatedAt/status/busy/eventCount` + 全局 `streamSeq` + `liveText` + `pendingApprovals/circuit/instructions/jobs/subagents/contextTokens/contextWindow/compact*`，再合并 policy `view_fields`（不覆盖基字段）；带视图缓存，按发布前缀/`viewSeq` 失效。
  - 列表：`list_sessions` 支持 `<data_dir>/session-index/<id>.json` 摘要索引（`signature=[mtime_ns,size]`、title、needsResume、eventCount、updatedAt）；命中则只读 header+索引，不打开全量事件；未命中/legacy/坏索引回退只读扫描并原子写索引；创建/`turn/end`/`session/end-seed`/close 更新索引，删除时删索引；`repair_all_open_turns` 启动期仍扫描未闭合 turn。列表缓存按 `_data_version`/文件变化失效。
  - 事件/SSE：runtime 监听 agent/session 事件 → `_on_events` 更新 `published_event_count`、发布 `{"type":"event","seq":...,"event":...}`，在 turn/end 等写索引；`_on_live` 累计 `live_text` 并发布 `{"type":"live","seq":...,"delta":...}`（`kind=tool` 瞬时进度不污染 liveText）；`_on_status` 发布 status；错误 `error`/`warning`；`_publish` 在 `self._lock` 下全局单调 `_stream_seq += 1`，向有界 `queue.Queue(maxsize=sse_queue_max_events)` 投递；满则标记 `overflow` 并移除订阅者。`subscribe(id)` 返回 `(_Subscription, unsubscribe)`（有 overflow 标志）。SSE 端点：先 `runtime.subscribe` 再 `get_session` 得 snapshot，发送 `{type:"snapshot", **snapshot}`；之后只发送非 `closed` 且 `seq > snapshot.streamSeq` 的帧；`shutdown.is_set()` 发 `{"type":"closed"}` 退出；队列空时按 `sse_heartbeat_s` 发 `": ping"` 并按 `sse_poll_s` 轮询；溢出发 `SSE_OVERFLOW` 帧后断开；客户端断开结束。
  - 恢复/控制：`submit` 拒绝空消息/模型未配置/空闲有 pending（`PENDING_INPUTS`）；`cancel` 取消 agent、子代理树与 session approvals；`resume` 恢复 interrupted inbox 并 `resume_pending`；`compact` 手动压缩（disabled/busy/取消/摘要失败等映射见 errors）；`resolve_approval`；`kill_job`；`delete_session`。
  - 手动模型切换：`select_model(provider, model, protocol)` 校验模型已配置（否则 `MODEL_NOT_CONFIGURED`）并在 `_model_choices` 匹配（否则 `LocalValidationError`→400 `INVALID_REQUEST`）；相同则幂等返回；否则新 `RoutePlan` = 所选路由置首 + 其余原顺序保留；更新 `subagents.set_route_plan`，对已加载空闲会话 `_sync_state_route`（更新 `Agent.set_route_plan`、重建 compaction engine、清上下文缓存），运行中会话/子代理延后到 `_on_status("idle")` 或交付前同步；原子写 `model-selection.json`（仅 3 字段，失败只记 warning）；`active_endpoint` 供 health 顶层路由。
  - 子代理/任务：`subagents_info` 与 `get_subagent` 按父会话 `subagent/catalog` 事件查找 child；`GET /api/sessions/{child}` 返回 `409 SUBAGENT_SESSION_READ_ONLY`；`jobs_info`/`kill_job` 校验 owner 归属（`JOB_NOT_FOUND`/`JOB_FOREIGN_SESSION`/`JOBS_DISABLED`）。
  - `close()` 幂等：标记 closed，清理审批、订阅者、所有 state（`dispose(keep_inbox=True)` 后写索引/关 handle）、job notifier/registry、子代理监听/工具/运行时；`delete_session` 额外取消子代理树、`dispose_owner`、解除监听。
- HTTP 端点（`local/server.py`）：
  - `GET /api/health`：`ok/mode/modelConfigured/provider/model/protocol/contextWindow/maxOutputTokens/routes/compactEnabled/compactThresholdTokens/compactRetainTokens/compactSummaryMaxTokens/headroomTokens/maxParallelTools/maxBodyBytes/instructions{files,chars,maxBytes}/circuit{providers,counters,config}/approval{enabled,mode}/orchestration`（不泄露密钥、dataDir、指令正文）。
  - `PUT /api/model`：`{provider,model,protocol?}` → 切换并返回最新 health。
  - `GET/POST /api/sessions`、`GET/DELETE /api/sessions/{id}`。`POST /api/sessions`：Pydantic `CreateSessionRequest(title="", metadata=None)` 且 `extra="allow"`；server 把 legacy 顶层 extra 合并进 `metadata`：同键且 JSON 严格值/类型不同 → 400 `INVALID_REQUEST`（canonical JSON 比较，`1`/`true`/`1.0` 不同，键序无关）；同键相同则保留 metadata 值；之后交给 `runtime.create_session` → policy 校验；成功 201 返回 SessionView。
  - `POST /api/sessions/{id}/messages`（202，body `{text}`，空文本 400）；`POST .../cancel`、`.../resume`、`.../compact`；`POST .../approvals/{approval_id}`（body `{decision: allow|reject}`，返回 `{resolved,sessionId,approvalId,outcome}`）；`GET .../subagents`、`GET .../subagents/{child_id}`、`GET .../jobs`、`POST .../jobs/{job_id}/kill`；`GET .../events`（SSE）。
  - 错误统一 `{detail, error:{code,message,retryable}}`：`LocalError` 按 `ERROR_CATALOG` 状态码；`RequestValidationError` → 400 `INVALID_REQUEST`；`SessionNotFound/Validation/AlreadyOwned/Corrupt/UnsupportedVersion` 映射 `SESSION_*`；未知 `StarletteHTTPException` 在其路径命中 feature 声明的 `error_prefixes` 时，404/405 走统一信封（`NOT_FOUND`/`METHOD_NOT_ALLOWED`，保留 headers），否则默认处理器。`local/errors.py` 登记通用错误码；novel 码表只在 `novel_app/errors.py`。
- 安全中间件 `_SecurityMiddleware`（ASGI 包装）：Host 必须通过 `_valid_host_header` 且 hostname 在 `LOOPBACK_HOSTS ∪ {settings.host}`（否则 421 `HOST_NOT_ALLOWED`）；`Sec-Fetch-Site` 仅允许 `same-origin`/`none`，或仅对路径 `/` 的 GET/HEAD + `Sec-Fetch-Mode: navigate` + `Sec-Fetch-Dest: document` 放行（否则 403 `CROSS_SITE_BLOCKED`）；`Origin` 必须 http/https、host 在白名单、无 userinfo/path/query/fragment，端口匹配 `settings.port` 或 Host 端口（否则 403 `ORIGIN_NOT_ALLOWED`）；读取完整 body 并限制为 `body_limit_overrides.get(path, settings.max_body_bytes)`（超限 413 `REQUEST_TOO_LARGE`），再 replay body 给 app。Host/Origin/body-limit 都在 FastAPI 之前。
  - FastAPI 文档关闭（`docs_url/redoc_url/openapi_url=None`）；`/` 返回 `web/index.html`（带 `X-Frame-Options: DENY`、`Content-Security-Policy: frame-ancestors 'none'`），`/static` 挂载 `web/`；web 缺失时 `/` 返回安装提示 JSON。`/api/health` 不返回数据目录/密钥/指令正文。
- 前端产物：FastAPI 只托管 `src/bookfriend/local/web/`（`index.html`、`favicon.svg`、`assets/index-<hash>.{js,css}`）；由 `frontend` `pnpm build` 生成；Python 测试 `test_local_web_ui.py` 检查产物/契约标记。

## 6. 书友域与 feature（`novel/`、`novel_app/`）

- `NovelLibrary`（`novel/service.py`）业务门面；数据布局、规则/切片、编码、学习、锁、CLI、HTTP、工具、模式、错误映射全部见 [novel.md](novel.md)。
- `build_novel_feature(settings)`：唯一 `NovelLibrary(settings.data_dir)` + `NovelSessionPolicy(library)` + `create_novel_domain(library, orchestration_enabled=settings.subagents_enabled)` + `create_novel_router(library)`；upload body override `/api/novel/import` → 32 MiB。`composition.py` 与 `frontend/e2e/fixture_server.py` 共用它。
- `NovelSessionPolicy`：metadata `bookId`（`validate_book` 预校验，缺书 `BOOK_NOT_FOUND` 404、非法输入 400）、`mode`（默认 regular，旧无 mode 读 research）、`view_fields` 返回 `{bookId,mode}`、`tool_filter` regular 隐藏编排/任务工具；绑定 registry 后动态过滤。`novel_app/mode.py` 为常量/规范化纯函数。
- 模式：`regular` = 边说边查（主 agent 直接用 `search_text/list_chapters/read_chapter`，无子代理）；`research` = 子代理探索 + 主 agent 梳理（`NOVEL_ORCHESTRATION_GUIDANCE` + `NOVEL_BRIEF_DELEGATION_GUIDANCE`，`subagents_enabled=false` 时回退常规指引）。提示词全文在 `novel_app/domain.py`，不含回答字数/轮次/次数硬限制。

## 7. 前端架构（`frontend/`）

- 入口：`src/main.tsx`（QueryClient + ToastProvider + ErrorBoundary + App）；`src/App.tsx` 仅渲染 `features/novel/NovelApp`。
- `features/novel/NovelApp.tsx` 拥有书友产品编排：加载 `health`/`sessions`/`novel-books` 查询；书架/书内路由（`?book=<id>`、裸 `#<sessionId>` 自动定位有书会话、旧无书会话只读、`hashchange` 监听）；`openBook/returnToShelf/handleSelectSession/handleNewChat/openLegacySession` 均 `bumpNavigation()`（`navigationEpochRef`）；`useDraft` 按会话或 `novel-new:<bookId>` 持久化草稿；懒创建会话 `api.createSession("", {metadata:{bookId, mode}})`；首条消息握手（`pendingSend` 等 `connection==="live"` 再发，3s `fallbackTimerRef` 单飞，离开/abandon 时把文本写回目标会话草稿）；失败恢复草稿；`handleSelectModel` 调 `api.selectModel` 并更新 `["health"]` 缓存；模式/标签/欢迎/工具标题/ResearchActivity 配置传给通用 `Workspace`。
- `features/workspace/Workspace.tsx`：通用壳组合 Sidebar/Topbar/Thread/Approval/Composer/Inspector/SubagentDialog/DeleteConfirm；只接收 props，不 import novel。`features/novel/` 其余：`novelConfig.ts`（模式标签/欢迎文案/工具标题/建议）、`NovelModeSelector.tsx`（radiogroup/方向键/单一 Tab 停靠，仅草稿态渲染）、`BookshelfPage.tsx`（空/加载/错误/上传/规则/移除小说/旧会话分组/skip link/焦点迁移）、`NovelUploadDialog.tsx`、`useNovelImport.ts`（上传→`NEEDS_CHAPTER_FORMAT` 样例重试状态机）、`NovelRulesDialog.tsx`、`ResearchActivity.tsx`（仅 research 且子代理运行时的安静进度面板）。
- 线程（`features/thread/`）：`useThread(sessionId)` 单一控制器：初始 `GET /api/sessions/{id}` → 若 `running` 或正在连接则 EventSource `/api/sessions/{id}/events`；`parseStreamMessage` 解析 snapshot/live/event/status/approval/approval_resolved/job_event/subagent_event/error/warning/closed；持久化事件（`REFRESH_EVENT_TYPES`）去抖 60ms `GET` 刷新（`performRefresh` 串行/合并、session 切换用 epoch 丢弃旧响应）；`live` 帧直接 reducer 累积；断线指数退避 1s→8s；`closed` 停止并显示重连按钮；写操作独立 busy 集合（approval/cancel/resume/compact/job）。`threadReducer` 纯函数维护 `{view, liveText, liveReasoning, liveTools, loading, loadError, streamSeq, viewSeq}`：`snapshot/initial` adoptView 重置 live 缓冲，`refresh` 以 `incoming < viewSeq` 丢弃、`incoming > streamSeq` 抬升水位并采纳 liveText、本地领先时仅采纳视图字段；`live`/`event`/`status`/`approval*` 按 seq 去重；`liveTools` 按 index 更新并在 `presentations.callId` 出现/非 running/clear 时清理。`Thread` 渲染 200 条窗口（`MESSAGE_WINDOW`）、贴底滚动（阈值 96px，仅读者实际向下滚到近底才重新贴底）、思考过程（生成中展开、`liveText` 出现自动折叠、最终默认折叠可开合）、安静无边框的工具调用行（仅审批/错误自动展开，完成后 `grid-template-rows` 过渡折叠）、审批区、中断消息/草稿、待恢复/排队条、错误/加载态。`useStickToBottom` 管理滚动。
- 状态/标签：`lib/sessionState.ts` 纯函数派生 phase（`needs-resume/awaiting-approval/compacting/running/researching/idle`）、Topbar/Inspector 状态、Composer 禁用原因/队列文案；通用组件接收 feature 配置（`modeLabel/backToShelfLabel/toolLabels/showSubagents/welcomeExtra/beforeComposer` 等）。
- API 层：`api/client.ts` 共享 `apiRequest`（JSON/rawBody、网络/解析错误归一为 `ApiError{code,status,retryable,prompt}`、Abort 透传）、`api` 对象全部通用端点；`api/novel.ts` 复用 `apiRequest` 提供书友 API（列表/上传/章节/规则/移除书）与扩展类型；`api/types.ts` 通用 DTO 不要求 `bookId/mode`。React Query 管 health/sessions/novel-books/subagent detail；线程由 `useThread` 单一拥有。
- Inspector（`features/runtime/Inspector.tsx`）：概览（模型/路由只读展示、审批模式、并行与请求上限、上下文用量/阈值/保留/摘要上限/headroom、usage、熔断、指令元数据）、子代理（仅 `showSubagents`）、任务（kill job）；宽屏侧栏可折叠、<1280px 抽屉；只读 props。模型切换入口在输入框底部 `features/runtime/ModelSelect.tsx`（供应商分组/搜索/当前标记/运行中禁用），经 `/` 的 `Workspace/NovelApp` 注入。
- 安全/可访问性/界面：见 [../frontend/README.md](../frontend/README.md) 与根 `AGENTS.md`；`components/markdown/Markdown.tsx` 用 `react-markdown`+`remark-gfm`，`skipHtml`、无 `rehype-raw`、URL 白名单、远程图片渲染为链接；Radix UI 对话框/下拉/Tooltip；样式 token 在 `src/styles/index.css`（深色默认 + `data-theme="light"`，单一低饱和蓝强调，无渐变/发光/远程字体）。

## 8. 测试与 CI 地图

- Python（`tests/`，`test_*.py` + conftest/support，文件与用例计数见 `docs/verification.md`）：`test_standards_config`（标准/公式/配置 fail-fast）、`test_session_events_repair`（事件 payload/修复）、`test_agent_lifecycle`、`test_llm_resilience`、`test_tools_approval_budget`、`test_compaction_invariants`、`test_harness_fixes`（B1–B5 回归）、`test_harness_boundaries`、`test_architecture_boundaries`、`test_local_view_model`（视图/水位/模型切换/回退/持久化/运行中延后）、`test_local_http_sse`（真实 uvicorn SSE/审批/重连/水位）、`test_local_security`（Host/Origin/跨站/静态/文档关闭）、`test_local_web_ui`（构建产物/契约标记）、`test_local_sessions_recovery`（恢复/标题/needsResume/摘要索引）、`test_local_errors_parity`、`test_local_orchestration`（jobs/subagent/摘要缓存预览）、`test_local_features`（feature 装配/单库/D3/统一信封/SSE 关停/删除竞态/监听释放）、`test_novel_data_safety`、`test_novel_service`、`test_novel_api`、`test_novel_modes`、`test_novel_{rules,import,cli}`。
- 前端：`frontend/tests/`（Vitest + jsdom + Testing Library；测试文件 + setup/support）；`frontend/e2e/`（Playwright spec + `fixture_server.py` + helpers + teardown；fixture 用真实 FastAPI/LocalRuntime/SSE/`build_novel_feature` + 脚本化 LLM + 可切浏览器）。具体用例与最近结果见 `docs/verification.md`。
- CI（`.github/workflows/python-ci.yml`）：`backend`（ruff、`coverage run -m pytest` + `coverage report` 覆盖率门禁 `fail_under=70`、compileall）；`frontend`（pnpm lint/typecheck/test/format:check/build + `git diff --exit-code -- ../src/bookfriend/local/web` 新鲜度检查）；`e2e`（Chromium + `PLAYWRIGHT_CHANNEL=chromium`，始终上传报告/结果）。
- 测试/构建规模、运行时间与最近结果只在 `docs/verification.md` 记录并更新；不要在其他文档复制具体计数。

## 9. 跨层不变量（修改前对照）

1. 事件只追加、seq 单调；派生视图是纯 fold；不要引入可变 projection。
2. `eventCount` 是视图已反映的事件前缀长度，`streamSeq` 是全局帧水位；SSE 过滤 `seq > snapshot.streamSeq`；前端刷新守卫按 `streamSeq`/`viewSeq`，不要改为每帧全量 GET。
3. 删除/创建/订阅的并发由 `_lifecycle` + `_deleting` 串行/标记保护；删除后不能重开幽灵 state。
4. `LocalFeature`/`SessionPolicy` 是 `local` 唯一业务扩展接缝；`local` 不感知书友模式/字段/工具名；`NovelLibrary` 单实例共享。
5. 压缩/工具输出/证据/摘要预算从模型能力派生；新增数字按标准文档登记并校验。
6. 手动模型切换只在路由间重排 `RoutePlan`，不改变保守包络；运行中 agent 延后同步。
7. 工具副作用声明、审批/输出预算/呈现 schema 校验均在 pipeline；未声明副作用的工具必须按只读/需审批规则 fail-closed。
8. 前端通用层保持 feature-agnostic；安全 Markdown/URL 白名单/无原始 HTML；构建产物随源码重建。
9. 自动测试不访问真实付费 LLM/外网，不读取 `.env`/`data/`；真实模型证据单独记录。
