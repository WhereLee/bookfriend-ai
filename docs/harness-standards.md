# Harness 标准与数字登记

适用范围：`src/bookfriend/harness/`、`src/bookfriend/local/`、`src/bookfriend/novel/`、`src/bookfriend/novel_app/`。本文是当前生效标准，原来的“旧值→新值迁移表”和逐轮验证计数已移除（历史在 git；最近验证见 [verification.md](verification.md)）。

**原则**：每条默认值/限制要么由模型能力或公式推导，要么在代码中显式登记并经启动/调用校验，要么是协议常量；有对应测试。禁止在实现中留下未登记的模型窗口、压缩、工具输出、队列或恢复相关魔数。新增/修改限制时，先改代码登记（`harness/standards.py`、`local/config.py` 或所属域模块）与测试，再更新本文件；测试与验证计数只记录在 `docs/verification.md`。

## 1. Token 计量（`harness/standards.py`、`harness/meter/`）

- `TokenPolicy`：`ascii_chars_per_token=4.0`、`wide_chars_per_token=1.0`、`block_overhead_tokens=4`。宽字符 = `ord >= 0x1F000` 或 Unicode east-asian width `W/F`（覆盖 CJK、全角、emoji）。`tokens = ceil(wide/1 + narrow/4)`；空文本 0。`chars_budget(tokens, wide)=max(1, int(tokens*rate))`（tokens<=0 返回 0）。
- 估算只用于上下文/压缩/诊断，不是配额；不设 24M/单轮 token 预算。provider usage 优先（`assistant/message`/`assistant/attempt`/`compaction/summary` 中归一后的 `inputTokens/outputTokens/totalTokens/cacheRead...`），缺失时用估算补齐并在该事件 `data.usageEstimated=True`（压缩估算也按实际下发消息估算并打此标）；`views.usage_from_events` 与 `SessionProjection.usage()` 共同汇总上述三类带 `usage` 字典的事件，口径完全一致：`calls`（带 `usage` 的调用数，含压缩 LLM 调用）、`estimatedCalls`（其中 `usageEstimated=True` 的次数）、`totalTokens/inputTokens/outputTokens/cacheReadTokens/cacheWriteTokens/reasoningTokens`。`compaction/summary` 的 `usageEstimated` 若存在必须为 `true`。
- `TokenMeter.measure(session, header, tools)`：按事件 fold 的 surface 价格（`estimate_message`/`estimate_tools`），以最后一个带 usage 的 `assistant/message` 为 anchor（header 不一致则不用 anchor）；`baseline = max(usage_total, anchor_surface + tool_tokens)`、`total = baseline + surface_delta`；`compaction/summary` 与 `compaction/prune` 的 `shadowedTokenCount` 按 source seq 集合参与替换定价。回归：`tests/test_standards_config.py`、`test_compaction_invariants.py`、`test_local_view_model.py`、`test_harness_fixes.py`。

## 2. 模型能力与压缩（`local/config.py`、`harness/standards.py`、`harness/compaction/`）

### 2.1 能力声明与保守包络

- 每条启用的模型路由必须显式提供 `context_window` 与 `max_output_tokens`（`HARNESS_CONTEXT_WINDOW` 等；`HARNESS_FALLBACK_CONTEXT_WINDOW` / `HARNESS_THIRD_CONTEXT_WINDOW` 同理；缺失/非正/非法启动失败）。主路由 `HARNESS_*`、备用 `HARNESS_FALLBACK_*`、可选第三 `HARNESS_THIRD_*` 中，备用/第三要么全空、要么配置齐全（`base_url`+`api_key` 等），半配置失败；各路必须按 `(provider, 归一化 protocol)` 形成不同 route id。provider 约定见 [architecture.md](architecture.md) §2。
- 有效配置对全部已配置路由取保守包络（手动模型切换不改变包络）：

```text
W_eff  = min(context_window_i)
O_eff  = min(max_output_tokens_i)
usable = min(context_window_i - max_output_tokens_i)
M      = usable - headroom                     # message_budget，必须 > 0
T      = min(floor(W_eff * threshold_ratio), M) # 压力阈值，必须 > 0
R      = retain_tokens 或 floor(usable_min * retain_ratio)   # 0 <= R < T
S      = summary_max_tokens 或 O_eff           # 1 <= S <= O_eff
P      = prune_max_tokens 或 min(O_eff, max(1, floor(M * 0.125)))
```

### 2.2 压缩配置默认值（`HARNESS_COMPACT_*`）

| 项 | 环境变量 | 默认 / 公式 | 校验 |
|---|---|---|---|
| 启用 | `HARNESS_COMPACT_ENABLED` | `true` | 布尔词 |
| 压力阈值比例 | `HARNESS_COMPACT_THRESHOLD_RATIO` | `0.8` | `(0, 1)` |
| headroom | `HARNESS_COMPACT_HEADROOM_TOKENS` | `0` | `>=0` 且 `M>0` |
| 保留比例/固定值 | `HARNESS_COMPACT_RETAIN_RATIO` / `_RETAIN_TOKENS` | `0.16` / `None` | 比例 `[0,1)`；固定值 `>0`；`0<=R<T` |
| 摘要上限 | `HARNESS_COMPACT_SUMMARY_MAX_TOKENS` | `O_eff` | `1..O_eff` |
| 额外补压次数 | `HARNESS_COMPACT_RETRIES` | `1`（首轮 + 1 次 = 最多 2 轮） | `>=0` |
| 溢出恢复次数 | `HARNESS_COMPACT_OVERFLOW_RETRIES` | `1` | `>=0` |
| 剪枝预算 | `HARNESS_COMPACT_PRUNE_MAX_TOKENS` | 派生 `P`（`0.125` share） | 显式值 `>0` |
| pinned 首条 user brief | `HARNESS_COMPACT_PIN_USER_BRIEF` | `true` | 布尔 |
| 暖前缀摘要 | `HARNESS_COMPACT_WARM_PREFIX` | `true` | 布尔 |

- 运行时 `CompactSpec`（`compaction/types.py`）自带公式：threshold、retain、prune（`head=0.5`/`tail=0.125` 裁剪比例）、evidence 预算 `max(128, floor(base*0.25))`（`base=S` 或 reserved_completion）、收敛因子 `(1, 1/2, 1/4, 1/8)`、条目份额 `10%`/`12.5%`、证据锚点 24 字符、fallback `600 tokens`。`local` 用 `LocalSettings.effective_profile()` 的派生值构造 `CompactSpec`。
- 摘要请求：默认结构化暖前缀（保留原始消息角色与顺序、末尾追加 `INSTRUCTION`），`LlmSummarizer` 构造参数 `warm_prefix` 默认 `True`（与 `LocalSettings.compact_warm_prefix` / `HARNESS_COMPACT_WARM_PREFIX=true` 一致）。摘要请求**不携带 `tools`**（`tools=None`，提示词本身要求不调用工具，省去工具 schema 预算并避免工具调用）。`warm_prefix=True` 时：`request_messages` 必须 1:1 转换全部输入消息（不得静默丢消息）；输入估算（实际结构化消息 + 指令，按 `TokenPolicy` 块开销计算，不含未登记魔数）若超出 `max_input_tokens`（当 `max_input_tokens` 非 None）**直接抛 `CompactionError(code="summary")`** 并记服务端 `log.warning`——**严禁静默退化为扁平 transcript 或改变消息角色**（扁平化既不显著减 token 又毁掉前缀缓存与角色结构）。只有显式配置 `warm_prefix=False`（`HARNESS_COMPACT_WARM_PREFIX=false`）才使用扁平 transcript 渲染。摘要必须严格小于被压缩区间的 token 估算；工具证据在 checkpoint 仍小于被压缩区间时附加，超预算逐级收缩预算；摘要失败按 `COMPACTION_SUMMARY_FAILED` warning 语义处理（pre-step 压缩失败发 SSE `warning` 不打断当前 turn；手动 `POST /compact` 失败返回 `502 COMPACTION_SUMMARY_FAILED`（`retryable=true`）错误信封；落盘 JSONL 有带 `error` 的 `compaction/end`）。
- 裁剪：`prune_session` 先于阈值检查执行，按 token 预算 head/tail 裁剪超预算 `tool/result` 内容（保留 `meta/callView/resultView/spillPath` 等；marker 精确记录省略字符数）。
- pinned brief：第一条非内部注入的真实人类 `user/message` 估算 ≤ 保留预算时 pin，压缩时跳过；内部注入来源（全部 9 种，含 `agent-message`/`subagent-settled`/`tool-jobs`）一律跳过并继续寻找人类消息，仅内部消息时不 pin；若 pin 后无压缩区间则回退不 pin。
- pending 预压缩：`next_step` 全部 + `next_turn` 首条在持久化前参与阈值与复测。
- 触发：pre-step 压力（`total+extra >= T`）、`context-overflow`（`CONTEXT_WINDOW_EXCEEDED` 后按 `max_overflow_retries`）、模型切换（`MODEL_SWITCH_COMPACTION_FAILED`）、手动 `POST /api/sessions/{id}/compact`。
- 手动压缩错误映射：未配置模型 `503 MODEL_NOT_CONFIGURED`（先检查）→ 禁用 `409 COMPACTION_DISABLED` → 无 agent `503 MODEL_NOT_CONFIGURED` → 运行中 `409 AGENT_BUSY` → `COMPACTION_CANCELLED/CHANGED/COMMIT/SUMMARY_FAILED/PERSISTENCE_FAILED` 见 `local/errors.py::COMPACTION_REASON_CODES`。
- 声明窗口/阈值驱动压缩，不是发送前硬拦截：单条消息本身超窗口不会自动截断，provider 拒绝报 `CONTEXT_WINDOW_EXCEEDED`；`max_steps` 到点 `turn/end=aborted`（hook 原因 `turn-step-budget`），`max_tokens` 缺口保留部分 assistant 为 `max-tokens`，不自动续写。

### 2.3 手动模型切换

- `PUT /api/model`（`{provider, model, protocol?}`）或输入框底部模型选择器：在 `settings.configured_endpoints()` 中按 provider+model+归一化 protocol 精确匹配；匹配不上 `400 INVALID_REQUEST`；未配置模型 `503 MODEL_NOT_CONFIGURED`；同一当前活动路由幂等返回（不写文件）。
- 新 `RoutePlan`：所选路由置首，其余原有路由按顺序保留为失败回退；`allow_fallback_codes` 保持；有效上下文/压缩包络始终按全部配置路由的保守包络，不随选择重算。
- 持久化 `<HARNESS_DATA_DIR>/model-selection.json`：仅 `{provider, model, protocol}`（无密钥），临时文件+`os.replace` 原子写。**读取规则（显式可观测）**：文件不存在（`FileNotFoundError`）属正常首次运行，直接回退默认主路由且无告警；文件**存在**但读取 `OSError`、非 UTF-8、JSON 解析失败、顶层非对象、`provider/model/protocol` 缺失或为空非字符串、协议非法、或不匹配当前任何已配置路由时，回退默认主路由，同时记服务端 `log.warning` 并置运行时 `modelSelectionWarning = {code: "MODEL_SELECTION_IGNORED", message: "<不含路径与密钥的中文说明>"}`；该字段在 `GET /api/health` 顶层返回（无告警为 `null`）。**写入规则（先落盘后切内存）**：`PUT /api/model` 先原子写盘成功，再更新内存 `_active_model_index`/`route_plan`/会话路由并清空 `modelSelectionWarning`；写盘 `OSError` 时清理临时文件并抛 `500 MODEL_SELECTION_PERSIST_FAILED`（`retryable=true`，统一错误信封，文案不泄露路径），**内存活动路由保持原值不变**，`active_endpoint` 与 health 顶层模型不变。
- 生效：已加载空闲根会话立即更新 `Agent.set_route_plan`（busy 时抛 `AgentBusyError`）、重建 compaction engine、清上下文/视图缓存；运行中回合/子代理保持当前路由到结束，在 `_on_status("idle")` / 子代理下一次交付前同步；新会话直接使用当前 `route_plan`。子代理 `SubagentRuntime.set_route_plan` 只同步非 busy 成员。
- `GET /api/health` 顶层 `provider/model/protocol` 返回活动路由，`routes` 列出全部配置路由。

## 3. LLM 运行时自保（`harness/standards.py`、`harness/llm/`）

| 项 | 默认值 | 位置/说明 |
|---|---|---|
| 请求超时 / 流空闲超时 | `120s` / `360s` | `HARNESS_[FALLBACK_|THIRD_]REQUEST_TIMEOUT_S` / `STREAM_IDLE_TIMEOUT_S` 可覆盖（>=0.1s） |
| 默认最大输出（provider 配置兜底） | `65536` | 实际 Agent 输出预算来自模型能力/生成选项 |
| 响应体/SSE 帧上限 | `1 MiB` / `1 MiB` | `LLM_MAX_RESPONSE_BODY_BYTES`、`LLM_MAX_FRAME_BYTES` |
| 错误详情上限 | `1000` 字符 | `LLM_ERROR_DETAIL_MAX_CHARS` |
| 重试次数/超时重试 | `max_retries=5`、`timeout_max_retries=1` | 环境变量 `HARNESS_[FALLBACK_|THIRD_]MAX_RETRIES` / `TIMEOUT_MAX_RETRIES`（>=0） |
| 退避 | 初始 `500ms` → 最大 `10s`、指数封顶 `1024`、jitter `0.1` | `RetryPolicy` 默认；`Retry-After` 仅在不超过 max_delay 的 normal 模式下采用 |
| 熔断 | 阈值 `3` 失败、冷却 `30s` | `HARNESS_LLM_CIRCUIT_ENABLED`(true)/`_THRESHOLD`(3)/`_COOLDOWN_S`(30)；半开只允许一个探测 |
| 传输读块 | `8192` 字节 | `LLM_TRANSPORT_READ_BYTES` |
| 流式进度节流 | 默认 `250ms`、下限 `50ms` | `HARNESS_STREAM_PROGRESS_MS`、`STREAM_PROGRESS_DEFAULT_MS/MIN_MS` |
| 工具准备摘要 | `80` 字符 | `TOOL_PROGRESS_DETAIL_MAX_CHARS` |
| 标题/诊断上限 | `80` 字符 / `4096` 字节 | `TITLE_MAX_CHARS`、`DIAGNOSTIC_MAX_BYTES` |
| 会话 ID 上限 | `128` 字符 | `SESSION_ID_MAX_CHARS`；格式 `^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$` |

- 协议：`chat_completions`（OpenAI Chat）、`responses`（OpenAI Responses）、`anthropic_messages`（Anthropic Messages）。协议常量与能力表在 `llm/protocols.py`（`normalize_protocol`/`protocol_route_id`/`route_protocol`/`PROTOCOLS`）；环境协议选择**只**由 `local/config.py` 的每路 `{prefix}PROTOCOL`（`HARNESS_PROTOCOL` / `HARNESS_FALLBACK_PROTOCOL` / `HARNESS_THIRD_PROTOCOL`，缺省回落 `HARNESS_PROTOCOL` → `chat_completions`）决定，`ModelEndpoint.__post_init__` 统一 `normalize_protocol` 归一并 fail-fast（未知协议 `ValueError`）。`llm/protocols.py` 原先无人调用的 `configured_protocol_order` / `protocol_preference` / `select_protocols` / `ProtocolSelection` / `AGENT_REQUIRED_CAPABILITIES` 及 `<PROVIDER>_PROTOCOL` 环境变量约定**已移除/废弃**，不得据此做任何自动协议替换。Route id 规则 `provider-chat` / `provider` / `provider-messages`。
- 跨路由回退与熔断跳过的可观测契约：`FallbackExecutor` 在可回退失败切换下一路由时 yield `FallbackSchedule`（保持原字段）；在某路由因熔断器打开被跳过时，必须先 yield `CircuitSkip` 帧（`{provider, model, next_provider, next_model, type:"circuit-skip"}`，`next_*` 为链上下一候选路由，无后续候选则为 `None`）再跳过，不得静默 `continue`（全跳过仍抛 `PROVIDER_CIRCUIT_OPEN`）。`AgentLoop` 消费这两类帧时同步 `session.append("llm/fallback", ...)`（非 surface 事件，不生成气泡）：`data = {turn:int, step:int, kind:"switch"|"circuit-skip", fromProvider:str, fromModel:str, toProvider:str|null, toModel:str|null, failure:{code:str, message:str, status?:int(100..599), providerRetryAfterMs?:int>=1, requestId?:str}}`；`kind="switch"` 时 `toProvider/toModel` 必须非空字符串、`failure` 为真实 `LlmFailure.to_record()`；`kind="circuit-skip"` 时 `fromProvider/fromModel` 为被跳过路由、`failure.code` 固定字面量 `"PROVIDER_CIRCUIT_OPEN"`（`to*` 可空）。事件载荷由 `payloads.llm_fallback_data` 构造、`validate_event_data` 严格校验（含 `failure` 共用校验函数）。
- 默认自动回退码 `DEFAULT_FALLBACK_CODES = {RATE_LIMIT, SERVER, TIMEOUT, TRANSPORT, EMPTY_RESPONSE, STREAM_CLOSED}`；终态错误（AUTH/QUOTA/INVALID_REQUEST/CONTENT_REFUSED/CONTEXT_WINDOW_EXCEEDED 等）不自动回退，除非显式 `RoutePlan.allow_fallback_codes`。生产环境同一路由一旦产出过内容（`chunk_has_content`）不再回退；回退跳过熔断打开的 route（须按上条发 `CircuitSkip` 并落 `llm/fallback`），全被跳过报 `PROVIDER_CIRCUIT_OPEN`。`SessionView.lastFallback` 由事件纯 fold 派生（`turn/start` 清空，后续 `llm/fallback` 覆盖为最新一条，`turn/end` 保留），结构 `{kind,fromProvider,fromModel,toProvider,toModel,code,turn,step}`；`views.py` 提供同口径全量派生 oracle。
- `RetryPolicy.retryable_codes` 默认 `DEFAULT_RETRYABLE_CODES = {EMPTY_RESPONSE, INVALID_TOOL_ARGUMENTS, RATE_LIMIT, SERVER, STREAM_CLOSED, TIMEOUT, TRANSPORT}`（7 项）；`DEFAULT_FALLBACK_CODES` 为其中不含 `INVALID_TOOL_ARGUMENTS` 的 6 项（见 `llm/fallback.py`）。SSE 错误的 `retryable` 与之对齐（`local/errors.py` 中 `MODEL_UNAVAILABLE`/`COMPACTION_*` 等另行登记）。本地 HTTP/SSE 错误映射回归：`tests/test_local_errors_parity.py`、`tests/test_llm_resilience.py`。
- 取消：`CancelToken` 组合/截止时间/回调；`FallbackExecutor` 在消费端 close/break 时也必须释放熔断 probe（`circuit.release`）；`LlmRuntime.stream` 将适配器异常转 `FinishChunk(Error/Aborted)`，不在自身重试/熔断。
- 尝试预算（可选 `turn_time_budget_s` 时）：非最终路由占剩余预算 `55%`；`attempt_allowance` normal=`max(1, max_retries-retry+1)` / always=`max(1, timeout_max_retries+1)`；请求/流空闲超时进一步被 route budget / slow attempt 数限制，最低 0.05s。

## 4. 工具、审批与输出（`harness/tools/`、`local/approval.py`）

- `ToolDefinition` 副作用元数据默认保守：`read_only=False, idempotent=False, destructive=False, open_world=False, requires_approval=False`；`read_only` 与 `destructive` 互斥，`read_only` 不得要求审批。
- 默认本地执行策略 `LocalRuntime._local_pre_execute`：`read_only and not requires_approval` → 直接 `allow`；本地编排/控制工具 allowlist（本地注册的 job/subagent 工具）→ `allow`；其余 → `ask`（经 `LocalApprovalBroker` 走网页审批）。显式注入自定义 `ApprovalProvider` 时 health 的 `approval.mode="custom"`；仅注入自定义 `pre_execute` 不改变 `mode`（`health_payload` 只比较 approval provider 与 broker 身份）；未注入 provider 时 pipeline 返回 `APPROVAL_UNAVAILABLE`/fail-closed；`ApprovalOutcome ∈ {allow_once, rejected, cancelled, unavailable}`。审批审计事件 `approval/asked`、`approval/decided`（outcome `allowed-once/rejected/cancelled/unavailable`）。
- `LocalApprovalBroker`：请求入 `pending` 并发 `approval` 帧；解决发 `approval_resolved`；`POST /api/sessions/{id}/approvals/{aid}` 接受 `{"decision":"allow"|"reject"}` → `{resolved,sessionId,approvalId,outcome}`；非 pending/跨会话/重复返回 `None` → `409 APPROVAL_NOT_PENDING`；非法 decision 400 `INVALID_REQUEST`；`cancel`/`delete_session`/`close`/取消令牌将 pending 解决为 `cancelled`。子代理审批映射到根会话（可跨父回合空闲保留）。
- `ToolRuntimePolicy`：`max_parallel=10`、`batch_cancel_grace_s=1.0`、`batch_poll_s=0.02`、`body_drain_grace_s=0.5`、`body_poll_s=0.05`。`HARNESS_TOOL_DEFAULT_TIMEOUT_S` 默认空（无统一 deadline）；工具自身 `timeout_s` 优先。超时 `TOOL_TIMEOUT`；调用方取消 `TOOL_ABORTED`/`TOOL_ABORTED_BEFORE_DISPATCH`；并行仅连续 `concurrency_safe(args)==True` 调用，独占工具作为屏障；输出校验失败 `INVALID_TOOL_OUTPUT`。
- 工具输出预算：`HARNESS_TOOL_OUTPUT_MAX_TOKENS` 为空时取有效压缩的 `P`（`prune_budget_tokens`）；超预算把完整输出写入 `<data_dir>/artifacts/<session_id>/<tool>-<callId>-<8hex>.txt`（失败时 marker 写 `full output unavailable`），历史内保留 head/tail + marker，事件/结果记录 `truncated/originalTokens/omittedChars/spillPath`；`render`/schema 校验先于落盘截断；`meta/callView/resultView` 独立保存并供前端消费。`ToolOutputPolicy` 默认 `head_ratio=0.5, tail_ratio=0.125`（须 `0<=r<1, 和<1` 校验）。落盘由 `harness/tools/artifacts.py::ArtifactStore` 管理：按归属会话分目录、临时文件 + `os.replace` 原子写；`HARNESS_ARTIFACTS_MAX_BYTES`（默认 `512 MiB`，`0` 关闭裁剪）按最旧文件裁剪且保留刚写入文件；会话删除（父会话按 catalog 连带子会话）回收目录；启动清理不属于现存会话文件的目录（保留旧版平铺文件）并裁剪。
- **`ArtifactStore` 归属目录命名与删除安全契约（禁止有损名称映射与静默删除失败）**：合法会话 ID（`^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`，与 `jsonl.py` session ID 规则一致、上限引用 `SESSION_ID_MAX_CHARS`）的 artifact 目录名**就是该 ID 原字符串**（`root/<session_id>`，不做 `_` 替换、不去首尾字符、**不截断到 80 位**——避免前 80 位相同的两个不同长 ID 共用目录互相误删），临时文件名内部组件（工具名/callId 清洗）规则不变；无归属溢写（仅 `session_id is None`）落 `root/_unowned/`（`_` 开头不可能是合法 session ID，零碰撞）。`delete_session(session_id)` 对非合法会话 ID（如 `"../escape"`、`"../session-b"`、`"a/b"`、`""`、`".."`、`None`）一律**返回 `0` 且不触碰任何目录**（绝不把 `"../session-b"` 清洗映射成 `"session-b"` 而跨会话误删）；合法 ID 目录不存在时返回 `0`（幂等），目录存在但删除（`shutil.rmtree`）抛 `OSError` 时**直接上抛不吞**（成功后才清 `_entries` 索引）。`write(session_id, ...)` 对 `session_id is None` 写 `_unowned`；对非 `None` 但非合法 session ID 返回 `(None, "spill write failed: invalid session id")` 不落盘。`cleanup_orphans(known_sessions)` 只把合法 session ID 原名（及显式 `_unowned` 若传入）视为已知目录，删除其余子目录（不跟随 symlink）并保留根目录平铺文件。
- **`delete_session` 两阶段预检与可重试提交契约（禁止静默吞错/半清理）**：`DELETE /api/sessions/{id}`（`runtime.delete_session`）分三阶段：① **预检（零副作用、零内存状态变更）**：在 `_states.pop`/`_deleting` 标记/取消 agent 之前解析归属 ID 列表 `[session_id, ...catalog childId]`——会话在内存则从 `state.handle.session.events`、不在内存则用 `persistence.open(session_id, access="read")` 读取事件经 `_catalog_entries` 提取（handle 在 `finally` 关闭）；父会话正文损坏/IO 失败抛 `CorruptSessionError`（HTTP **422 `SESSION_CORRUPT`**）、格式版本不支持抛 `UnsupportedSessionVersionError`（HTTP **422 `SESSION_VERSION_UNSUPPORTED`**）、文件不存在抛 `SessionNotFoundError`（HTTP **404 `SESSION_NOT_FOUND`**）、catalog 含非合法会话 ID 的 `childId` 抛 `CorruptSessionError`（422 `SESSION_CORRUPT`，固定无路径文案），**预检阶段抛出的 `CorruptSessionError`（不含需单独放行的 `UnsupportedSessionVersionError` 子类）统一转为固定无文件路径文案的 `CorruptSessionError` 再输出（原始异常 `exc_info` 只记服务端日志），保证 422 响应 `message`/`detail` 不含 `data_dir` 路径**，**预检失败不删任何文件、不改 `_states`/`_deleting`、不取消 agent、父 `.jsonl` 与主/子 artifacts 目录全部保留**；子会话自身 header `origin=="subagent"` 仍按既有顺序返回 `409 SUBAGENT_SESSION_READ_ONLY`。② **提交（保持生命周期 lease 安全顺序，先回收 artifacts 后删父日志）**：完成既有的 `_deleting`/`closing` 标记、`wait_for_leases`、取消/清理 agent（`keep_inbox=False`）与关闭 handle 后，**先对所有 `artifact_owners` 调 `artifacts.delete_session(owner_id)` 回收 artifacts 目录，最后才 `unlink` 父会话 `.jsonl`**；任一 artifacts 目录删除抛 `OSError` 时记服务端 `log.warning`（含 `exc_info`，可含内部诊断但不上抛路径）并抛 `LocalError`（code **`SESSION_DELETE_FAILED`**，HTTP **500**，`retryable=true`，中文无路径文案“会话临时文件清理失败，请稍后重试删除。”），此时**父 `.jsonl` 保留未删**，撤销故障后重试 `DELETE` 幂等收敛（已删目录返回 `0` 跳过，继续删剩余 artifacts 与父 `.jsonl`）；父 `.jsonl` `unlink` 失败仍按既有契约抛 `LocalError(code="AGENT_ERROR", 500)`（重试同样幂等）。③ **父子 `.jsonl` 保留边界不变**：单独 `DELETE` 子会话返回 `409 SUBAGENT_SESSION_READ_ONLY`；删除父会话只删父 `.jsonl`，**子会话 `.jsonl` 按既有契约保留且字节不变**（只读子记录）；正因子 `.jsonl` 保留而启动 `cleanup_orphans` 以 `sessions/*.jsonl` 存在判定已知目录，删父时**必须完整回收全部 catalog 子会话的 artifacts 目录**，不得漏删后依赖启动清理兜底。
- 展示：`callView`（`generic/terminal/diff`）与 `resultView`（`generic/terminal/diff/search matches/search paths/read/web`）在 `tool/call`/`tool/result` 事件中可选持久化；校验失败降级为 `None`。前端 `ToolViews` 消费各卡片类型，不安全 URL 仅作纯文本。
- 本地错误码表 `local/errors.py::ERROR_CATALOG`：如 `MODEL_NOT_CONFIGURED`(503)、`AGENT_BUSY`(409, retryable)、`PENDING_INPUTS`(409)、`COMPACTION_*`、`APPROVAL_NOT_PENDING`(409)、`SUBAGENT_SESSION_READ_ONLY`(409)、`SUBAGENT_NOT_FOUND`/`JOB_NOT_FOUND`/`SESSION_NOT_FOUND`/`BOOK_NOT_FOUND`(404)、`JOB_FOREIGN_SESSION`(403)、`HOST_NOT_ALLOWED`(421)、`CROSS_SITE_BLOCKED`/`ORIGIN_NOT_ALLOWED`(403)、`REQUEST_TOO_LARGE`(413)、`SSE_OVERFLOW`(503, retryable)、`MODEL_SELECTION_PERSIST_FAILED`(500, retryable=true)、`STATE_READ_FAILED`(500, retryable=true)、`SESSION_DELETE_FAILED`(500, retryable=true)、`AGENT_ERROR`(500)、`NOT_FOUND`(404)/`METHOD_NOT_ALLOWED`(405)、`SESSION_CORRUPT`/`SESSION_VERSION_UNSUPPORTED`(422)。`local` 所有显式抛出的运行时状态/持久化异常统一走 `LocalError`/会话异常处理器输出标准 JSON 错误信封，不得退化为纯文本 `Internal Server Error`。novel 专属码表在 `novel_app/errors.py`；`local/errors.py` 中的 `BOOK_NOT_FOUND`(404) 仅用于 `SessionPolicy` 把 `NovelError` 跨层映射为统一信封。记忆域 5 个错误码（`MEMORY_UNAVAILABLE` 503 retryable、`MEMORY_PAGE_NOT_FOUND` 404、`MEMORY_CONFLICT` 409 retryable、`MEMORY_INVALID_INPUT` 400、`MEMORY_CONFIG_INVALID` 500）见 §12。

## 5. 指令、上下文与会话/恢复

- 指令：`HARNESS_INSTRUCTIONS_FILES` 空=自动发现启动目录 `AGENTS.md`（存在则加载，缺失跳过）；`off`/disabled 禁用；逗号/分号/换行分隔显式路径（相对启动目录，`~` 展开）。显式缺失/不可读/非 UTF-8/所有文件总字节超 `HARNESS_INSTRUCTIONS_MAX_BYTES`（默认 `65536`）启动失败；内容拼成 `## Instructions from <label>\n...` 放 `SystemPrompt` section `local-instructions`（在 `local-untrusted-content` 之前）；空文件跳过；启动时一次加载，修改需重启。health/视图 `instructions` 只给 `{files, chars, maxBytes}`。**本仓库配置**：根 `AGENTS.md` 是开发指南，`.env.example` 与本地 `.env` 均设 `HARNESS_INSTRUCTIONS_FILES=off`，不注入运行时；产品级指令应使用独立文件（见 [architecture.md](architecture.md) §2、[verification.md](verification.md) §0）。
- `SystemPrompt`：section/context 按 order 与注册顺序组合，支持 `complete`（只保留 complete sections）、`interpolate`（`{{var}}`；未定义变量报错）、`tool_order`（未列工具按名排序追加）。`SystemPrompt` 使用 system admission（`context/admission.py`）：首次/变化时写 `system/message`（source `system-prompt`），压缩后按 head seq replace；`StaticSystemPrompt` 走普通 system message。`local-*` section 与 domain prompt context 在每步组装；runtime context（时间/会话引用等）以 `runtime-context` 来源 user message 注入（内容转义，`<system-reminder>` 包装；未变化不重复写，被压缩/shadow 后重发）。
- 事件与 JSONL：`<data_dir>/sessions/<id>.jsonl` 首行 header，其后每行事件 `{seq,time,type,data}`（可选 `surfaceOp`/`sourceEventSeqs`）；seq 从 0 连续递增；lossless JSON（无 NaN/Inf/-0.0、仅字符串键）；surface 事件（system/developer/user/assistant message、tool/result）带 `surfaceOp`（`"append"` 或 `{"op":"replace","startSeq","endSeq"}`，replace 必须列出全部被 shadow 的 `sourceEventSeqs` 且 seq<event.seq）；`SessionSurface` 是纯 fold。损坏行：仅末行可残缺（read 容错，write 打开时重写修剪，之前任何坏行 `SESSION_CORRUPT`）；写以临时文件 + `os.replace` 创建。
- 修复：启动 `repair_all_open_turns` 先校验 header，再以 `SESSION_REPAIR_TAIL_BYTES=65536` 从文件尾部向前解析；尾部完整且最后 turn 已闭合时直接返回 `clean` 跳过全量解析，任何不确定（撕裂尾、解析失败、未闭合 turn、无换行结尾）回退全量解析；对每个未闭合 turn 写 `tool/result`（`TOOL_OUTCOME_UNKNOWN`/`TOOL_NOT_STARTED`）+ `step/end`（如需）+ `turn/end(interrupted)`；`open(access="read")` 只在内存中投影修复，不写盘。重复执行幂等。坏会话列表不静默消失：`GET /api/sessions` 返回 `{"sessions": [...], "errors": [...]}`（`runtime.list_sessions()` 仍返回会话列表供内部调用，HTTP 使用 `runtime.list_sessions_report()` 返回二者）；`errors` 每项 `{id, code, message}`，`id` 为会话 id，`code` 为 `"SESSION_CORRUPT"` 或 `"SESSION_VERSION_UNSUPPORTED"`，`message` 为不含文件系统路径/异常原文的中文通用文案；header 损坏、正文中段损坏（非末行撕裂容错）或 inbox 恢复投影（`_events_need_resume` 不得再 `except: return False`）失败未加载会话均记入 `errors` 且不放进 `sessions`；`origin="subagent"` 子会话在读取正文前过滤不进根列表也不进 `errors`；扫描过程中被并发删除（`SessionNotFoundError`/文件消失）的会话直接跳过不计错误；直接 GET 坏会话仍返回 `422 SESSION_CORRUPT` / `422 SESSION_VERSION_UNSUPPORTED` 统一信封。
- 标题与内部来源：`normalise_title` 空白折叠，上限 `HARNESS_TITLE_MAX_CHARS`（默认 80，超出截断末尾 `…`）；显式标题优先；否则取第一条非内部注入的真实人类 `user/message` 文本；列表与视图共用。`session/events.py::INTERNAL_USER_SOURCE_KINDS` 是唯一权威集合（9 种）：6 种 context（`runtime-context`、`compact-checkpoint`、`system-prompt`、`agent-instructions`、`time-context`、`session-reference`）+ `agent-message`、`subagent-settled`、`tool-jobs`；谓词 `is_internal_user_message` 供标题、`SessionProjection`、retry 原文（`_last_real_user_text`）与 pinned brief（`first_user_brief_seqs`）共用。`CONTEXT_SOURCE_KINDS` 仍只含前 6 种 context，供 context 校验分支使用；`agent-message`/`subagent-settled`/`tool-jobs` 在 `_validate_user_message_source` 走各自严格分支（relay/notice 必填字段不得放宽）。前端 `frontend/src/lib/messages.ts` 的隐藏集合与后端一致覆盖 9 种（含 `tool-jobs`）。
- 会话列表索引（`local/session_index.py::SessionIndexStore`）：`<data_dir>/session-index/<id>.json` 存 `{version: SESSION_INDEX_VERSION(=2), signature:[mtime_ns,size,tailDigest], title, needsResume, eventCount, updatedAt}`，`tailDigest` 为末尾 `SESSION_INDEX_TAIL_BYTES=4096` 字节的 sha256；命中不打开事件文件；旧版本/签名不符/坏索引回退只读扫描并原子重建；创建、`turn/end`/`session/end-seed`、close、稳定扫描时更新；删除时同步删；`repair_all_open_turns` 启动期使用上面的尾部分析快路径。列表缓存按 `_data_version` 失效（`_list_cache_version`；外部文件变化只在未命中缓存重建时按文件签名校验，不主动失效）。已加载会话摘要由 `SessionSlot`/`SessionProjection` 直接生成（不构造完整视图），未加载会话 `needsResume` 由 `InboxProjection` 从持久化事件推导；已加载视图 `needsResume = !busy && status!="running" && pendingInputs 非空`（合成 claim-pending 无 open-turn 时二者可能不同，属已知边界）。列表缓存同时缓存 `_list_cache`（sessions）与 `_list_errors_cache`（errors），在 `_lock` 下成对读写、共用 `_list_cache_version` 失效。状态投影与编排视图禁止伪装空态：`_events_need_resume` 不捕获吞掉投影异常；`subagents_info` 读取父会话事件失败直接上抛会话异常（HTTP 404 `SESSION_NOT_FOUND` / 422 `SESSION_CORRUPT` / 422 `SESSION_VERSION_UNSUPPORTED` 等标准信封）；`_subagent_summary` 仅捕获 `SessionNotFoundError`/`FileNotFoundError` 映射为 `status="missing"`，`CorruptSessionError` 等损坏/IO 异常上抛走标准信封（422 `SESSION_CORRUPT` 等）；`jobs_info` 的 `public_job` 失败抛 `LocalError(code="STATE_READ_FAILED")`（500，`retryable=true`），不 `continue` 丢弃。
- 增量读模型（`harness/session/read_model.py::SessionProjection`）：按事件前缀增量维护 surface 消息、presentations、usage、title、interrupted 标记与 interruptedDraft，视图请求不再从事件 0 全量重建；冷启动/加载时构建一次，`_on_events` 推送增量并缓存子代理 catalog。旧 `SessionSurface`/`views.py` 全量派生保留为正确性 oracle（`tests/test_session_read_model.py` 在每前缀/压缩替换/中断下严格对比）。`page(before=...)` 的 `MessagePage.cursor_stale`（HTTP 字段 `cursorStale`）恒为布尔：仅当 `before` 非 None、不在当前可见 `anchorSeq` 集合且 `before > 0` 时为 `true`（返回空页、`has_earlier=False`、`next_before=None`，表示游标因压缩/裁剪/失效过期而非历史到头）；`before=0` 或 `before` 在当前可见锚点时 `cursor_stale=false`（`before=0` 空页 `has_earlier=False`，`before` 在当前可见锚点且为第一条时 `end=0` 同样空页 `has_earlier=False`）；`before` 等于某可见锚点时语义与之前完全一致（严格取该锚点之前的可见消息）。会话消息 API：`GET /api/sessions/{id}` 返回尾部窗口 `messages`（带 `anchorSeq`）、`messagesTotal/hasEarlierMessages/nextBefore/messageWindow`；`GET /api/sessions/{id}/messages?before=<anchorSeq>&limit=<n>` 返回更早一页（恒含 `cursorStale`；`limit` 默认 `messageWindow`、允许 1..`HARNESS_SESSION_MESSAGE_WINDOW`，默认 `200`，超限 400 `INVALID_REQUEST`）；`presentations` 仅返回窗口消息/运行中调用所需。
- 会话运行时（`local/session_runtime.py`）：`SessionSlot` 持有单个已加载会话（handle/agent/loop/meter/projection/cache/lease 计数/lifecycle/LRU 时间）；`SessionRegistry` 提供单飞加载、每会话 lease（`with lease(session_id)`）、closing 等待与删除/关闭/卸载协调；全局 `_lock` 只做映射与短临界区，JSONL 全量解析在锁外完成。`cancel`/`compact`/`resolve_approval`/`get_session`/`submit`/`resume` 等均通过 lease 或轻量 `require_session_access`（仅 header/存在性，不加载完整视图/Agent），消除与 `delete_session`/`close` 的竞态；已 `dispose` 的 Agent 拒绝启动维护（`AgentDisposed`）。空闲卸载：`HARNESS_SESSION_MAX_LOADED`（默认 16，0 关闭计数卸载）与 `HARNESS_SESSION_IDLE_UNLOAD_S`（默认 1800s，0 关闭空闲卸载）按 LRU 卸载未被订阅/审批/待恢复输入/子代理/活跃任务/在途 lease 固定的空闲会话（`dispose(keep_inbox=True)` 后写索引关 handle，重载视图一致）。
- 恢复：`dispose(keep_inbox=True)`（close）保留排队输入；`delete_session` 清理输入（`keep_inbox=False`）并取消子代理树；空闲但有 pending 时 `submit` 返回 409 `PENDING_INPUTS`；显式 `POST /resume` 调用 `restore_interrupted` + `resume_pending`；运行中 `submit` 走 follow-up 队列（`followup`）；已提交（committed）的 followup 在取消时不被清掉直到持久化。取消/关闭产生 `assistant/message(interrupted=true)`（保留非空 text/reasoning 块，不含 tool-call；text 与 reasoning 均为空/仅空白时不产生中断消息）；硬崩溃由 repair 后 `interruptedDraft` 重放。
- Agent 取消原因：`user`/`parent`/`hook`/`disposed`；hook 原因（含 `turn-time-budget`、`turn-step-budget`、`turn-tool-call-budget`）写入 `turn/end` 的 `reason.kind="aborted"` 记录。`AgentOptions.turn_time_budget_s/max_steps/max_tool_calls` 默认 `None`。

## 6. SSE、HTTP 与本地安全

- 本地服务只监听 loopback：`HARNESS_HOST` ∈ `{127.0.0.1, localhost, ::1}`；默认端口 8000；违反启动失败（CLI 退出码 2）。`create_app` 文档关闭（`/docs`、`/redoc`、`/openapi.json` 404）。
- 安全中间件（ASGI 外层）：Host 必须 header 形式合法且 hostname ∈ `LOOPBACK_HOSTS ∪ {settings.host}`，否则 `421 HOST_NOT_ALLOWED`；`Sec-Fetch-Site` 仅允许 `same-origin`/`none`，或仅对 `/` 的 `GET/HEAD` + `Sec-Fetch-Mode: navigate` + `Sec-Fetch-Dest: document` 放行，否则 `403 CROSS_SITE_BLOCKED`；`Origin` 必须 http/https、hostname 在白名单、无 userinfo/path/query/fragment、端口等于 `settings.port` 或 Host 端口，否则 `403 ORIGIN_NOT_ALLOWED`；请求体上限 `body_limit_overrides.get(path)` 否则 `HARNESS_MAX_BODY_BYTES`（默认 8 MiB，`/api/novel/import` override 32 MiB），超限 `413 REQUEST_TOO_LARGE`（中间件在路由前缓冲并重放 body；`nosniff` 仅由中间件自产拒绝响应与 SSE 响应设置，业务/校验错误 JSON 不带该头）。缺失 Origin/Sec-Fetch-Site 的非浏览器客户端按通过处理（仍受 Host 限制）。`/` 响应带 `X-Frame-Options: DENY`、`Content-Security-Policy: frame-ancestors 'none'`。
- SSE：`GET /api/sessions/{id}/events` 首帧 `snapshot` = 完整 SessionView（含 `eventCount=P` 已发布事件前缀长度、`streamSeq` 全局帧水位、`liveText`、`pendingApprovals`、`presentations`、`usage`、`interruptedDraft`、`lastFallback`、`jobs`、`subagents`、`pendingInputs`、`needsResume`、`contextTokens`、`circuit`、`instructions`、feature view fields）；后续帧带全局递增 `seq`（所有会话共享 `_stream_seq` 计数，`id:` 行同 seq）；SSE 只发送 `type=="closed"` 或 `seq > snapshot.streamSeq` 的帧。
- 帧类型：`live`（`delta`：text/reasoning 增量或 `kind:"tool"` 工具准备进度）、`event`（持久化事件记录）、`status`（running/idle）、`error`/`warning`、`approval`/`approval_resolved`、`job_event`、`subagent_event`、`closed`。订阅缓冲 `local/sse.py::SubscriptionBuffer`（有界 `HARNESS_SSE_QUEUE_MAX_EVENTS` 默认 1024，满则标记 overflow 并移除订阅者）；发布/溢出/关闭通过线程安全 `notify` 唤醒事件循环，SSE 生成器消费缓冲后等待唤醒而非固定短轮询；`HARNESS_SSE_POLL_S`（默认 0.5s，语义为最大空转等待/兜底检查间隔）仅用于心跳、断开与关停检查。溢出输出 `SSE_OVERFLOW` 帧（retryable）后断开；心跳 `HARNESS_SSE_HEARTBEAT_S`（10s）。请求断开/取消时 `unsubscribe()` 并清除唤醒回调。
- 关停：`DEFAULT_SHUTDOWN_GRACE_S=5.0`（CLI/fixture 的 uvicorn `timeout_graceful_shutdown` 兜底）；`create_app` 暴露 `app.state.shutdown_event`；`LocalServer.shutdown` 在等连接前 `request_shutdown(app)` 置位；lifespan 在主线程链式接管 `SIGINT`/`SIGTERM` 先置事件，退出时恢复信号并调用幂等 `runtime.close()`；SSE 生成器看到事件后先发 `closed` 帧退出。直接 `uvicorn bookfriend.composition:create_app --factory` 的信号关停可用，但仅程序化 `should_exit`、无信号且无 timeout 时原生 uvicorn 仍可能在 lifespan 前等待 SSE（嵌入方用 `LocalServer` 或显式 `shutdown_event.set()`）。
- 错误信封：`{"detail": message, "error": {"code","message","retryable","prompt"?}}`（`prompt` 仅 novel `NEEDS_CHAPTER_FORMAT`）；`RequestValidationError` → `400 INVALID_REQUEST`；`LocalError` 按 `ERROR_CATALOG`；会话异常映射 `SESSION_NOT_FOUND`(404)/`INVALID_SESSION`(400)/`SESSION_BUSY`(409)/`SESSION_CORRUPT`(422)/`SESSION_VERSION_UNSUPPORTED`(422)；路径命中 feature 声明的 `error_prefixes`（novel 为 `/api/novel`）时，未知路径/方法 404/405 用统一信封 `NOT_FOUND`/`METHOD_NOT_ALLOWED`（405 保留 `Allow`）；其他未知路径走默认 404/405。
- 会话列表与视图字段：`SessionView` 见 [architecture.md](architecture.md)；`eventCount` 与 `streamSeq` 双水位及前端 `streamSeq`/`viewSeq` 刷新守卫是契约；`liveText` 在 `assistant/message`/`assistant/attempt`/`turn/start`/`turn/end` 时清空；`messages` 为尾部窗口（`anchorSeq`、`messagesTotal`、`hasEarlierMessages`、`nextBefore`、`messageWindow`），更早消息经 `GET /api/sessions/{id}/messages` 游标分页。
- 会话运行时数字：`HARNESS_SESSION_MAX_LOADED=16`、`HARNESS_SESSION_IDLE_UNLOAD_S=1800`、`HARNESS_SESSION_MESSAGE_WINDOW=200`、`HARNESS_ARTIFACTS_MAX_BYTES=536870912`；索引/修复常量 `SESSION_INDEX_VERSION=2`、`SESSION_INDEX_TAIL_BYTES=4096`、`SESSION_REPAIR_TAIL_BYTES=65536`（`harness/standards.py`）。

## 7. 本地编排默认值

- 开关/上限（`LocalSettings` 校验）：`HARNESS_JOBS_ENABLED`(on)、`HARNESS_JOB_GLOBAL_LIMIT`(64)、`HARNESS_JOB_MAX_CONCURRENT_PER_OWNER`(10)、`HARNESS_SUBAGENTS_ENABLED`(on)、`HARNESS_SUBAGENT_MAX_ACTIVE`(8，每根会话)、`HARNESS_SUBAGENT_MAX_DEPTH`(1)、`HARNESS_MAX_ACTIVE_SUBAGENTS`(64，全局)。这些是本地运行时资源护栏，不是多用户配额/计费/准入。
- 模块内常量（`harness/jobs`、`harness/subagent`）：`DEFAULT_RETAIN_BYTES=256 KiB`、`DEFAULT_SETTLED_RETAIN_BYTES=16 KiB`、`DEFAULT_PUMP_POLL_MS=150`、`DEFAULT_INLINE_OUTPUT_BYTES=2048`、`CONTEXT_SUMMARY_MAX_CHARS=120`；`SETTLE_WAIT_SECONDS=5.0`；`DIAGNOSTIC_MAX_BYTES=4096` 定义在 `harness/standards.py`（`subagent/runtime.py` 引用）；子代理控制工具超时：delegate 30s、control 15s、wait 默认 10s–3600s（默认 30s，工具超时 3605s），`WAIT_MIN_MS=10000`、`WAIT_MAX_MS=3600000`、`WAIT_DEFAULT_MS=30000`；job 工具等待/输出/控制超时与轮询上限在 `jobs/controls.py`（`WAIT_DEFAULT_MS=30000`、`WAIT_CAP_MS=600000`、`JOB_OUTPUT_TIMEOUT_S=605.0`、`JOB_CONTROL_TIMEOUT_S=10.0`、轮询上限 200ms），输出 pump 退避在 `jobs/pump.py`。它们由模块常量管理，不是本地配额。
- 子代理：`origin="subagent"` 不进主列表；只读记录经父会话 `/subagents/{child_id}`；`subagent` 工具支持 `spawn`/`fork`、`description`/`prompt`/`name?`/`model?`/`reasoning_effort?`/`agent_preset?`，v3 descriptor 可恢复继续；父取消/删除/关闭取消子代理树并清理监听；父快照 `resultText` 仅预览 `SUBAGENT_RESULT_PREVIEW_CHARS=400`（完整结果查详情）。
- 书友 session policy：metadata `bookId` 校验见 [novel.md](novel.md)；书友会话始终过滤 `subagent/send_message/list_agents/interrupt_agent/wait_agent/job_output/job_list/job_kill`（通用 harness 保留 subagent 能力但不接入书友 Agent）。

## 8. 书友域数字与协议常量

- 章节规则：行长度上限 `MAX_TITLE_LINE_CHARS=100`；中文标题 `MAX_ZH_TITLE_CHARS=60`；英文/Markdown 标题 `MAX_EN_TITLE_CHARS=100`/`MAX_MD_TITLE_CHARS=100`；以 `。` 结尾、空行、多行均不匹配。内置规则与切片语义见 `docs/novel.md`。
- 元数据/存储：`MAX_TITLE_CHARS=200`、`MAX_AUTHOR_CHARS=120`、`_MAX_SOURCE_NAME_CHARS=255`（模块私有常量）、slug 上限 55 + `-` + sha256 前 8 位（`book_id` 总长 3..64，正则 `^[a-z0-9][a-z0-9-]{2,63}$`）；`SCHEMA_VERSION=1`；`MAX_TITLE_LINE_CHARS` 等见 `novel/rules.py`/`store.py`。
- 上传/分页：`/api/novel/import` body 上限 32 MiB（其他端点默认 8 MiB）；`list_chapters` 默认 200/上限 500；`search_text` 默认 50/上限 200；`chapters_page` 默认 200。
- 搜索缓存（`novel/cache.py::BookTextCache`）：`SEARCH_CACHE_MAX_BOOKS=4`、`SEARCH_CACHE_MAX_CHARS=4_000_000`（按书字符总量 LRU，折叠行计入权重）、`SEARCH_QUERY_CACHE_MAX_ENTRIES=8`、`SEARCH_QUERY_CACHE_MAX_MATCHES=100_000`（缓存匹配行号元组，翻页按行号切片构建结果）；指纹由 `book.json` + 章文件 `(mtime_ns,size)` 通过目录扫描推导，文件变化即重建并保留 `BOOK_CORRUPT` 校验；超过单查询匹配上限的结果不入查询缓存但仍使用行缓存。
- 本地运维/验收/基准工具（手工执行，不在自动测试中调用真实模型）：`bookfriend/backup.py` 归档 `schemaVersion=1`（导出 `sessions/`、`session-index/`、`novel/library/`、`novel/rules.json`、`model-selection.json`，可选 `artifacts/`；不导出 `.env`/无关文件）；`novel_app/acceptance.py` 默认 `--route-timeout 90s`、`--browser-timeout-ms 180000`；`benchmark.py` 默认合成 20,000 事件 + 8×200 事件会话、搜索每页 20 条最多 10 页、消息分页最多 30 页、artifact 40×4096 B。真实书导入基准只读源文件并使用临时数据目录，不进入仓库数据。
- 用户规则 id：`user-<sha256(pattern + "\0" + flags)[:8]>`（`novel/learning.py`）；内置规则 id 保留（`builtin:*` 不得被用户占用）。
- 锁：同进程读写锁 + 跨进程 `LockFileEx`（Windows）/`flock`（Unix）；锁文件 `<temp>/bookfriend-novel-locks/<hash>.lock`；获取失败 `STORAGE_ERROR`。

## 9. 前端常量与 UX 约束

- `frontend/src/lib/constants.ts`（纯 UX/IO，参与模型/压缩决策需另登记）：`MESSAGE_WINDOW=200`、`COMPOSER_MAX_HEIGHT=220`、`SCROLL_PIN_THRESHOLD=96`、`EVENT_REFRESH_MS=60`、`MAX_TOASTS=4`、`TOOLTIP_DELAY_MS=350`、`STORAGE_PREFIX="local-harness:"`、`THEME_STORAGE_KEY`/`INSPECTOR_STORAGE_KEY`、`SSE_RECONNECT_BASE_MS=1000`、`SSE_RECONNECT_MAX_MS=8000`。
- 其他前端常量：`useThread` 会话列表失效去抖 `450ms`、status 刷新 `30ms`、job/subagent 刷新 `40ms`、overflow 重连 `250ms`、请求页 `staleTime 5s`（health 30s/sessions 3s/books 3s）、布局断点 `1024px`（侧栏抽屉）与 `1280px`（Inspector 常驻）；Vite chunk 警告阈值 `1000 kB`。
- 主题：深色默认、浅色 `[data-theme="light"]`、`localStorage["local-harness:theme"]`；无远程字体/CDN/遥测；辅助字号 ≥12px；Markdown 禁用 `rehype-raw`/`dangerouslySetInnerHTML`、启用 `skipHtml` 丢弃原始 HTML，URL 白名单 `http/https/mailto/tel/#`，远程图片仅链接。详见 `frontend/README.md`。

## 10. 新增数字准入（S1–S8）

1. **推导值**：由模型能力或预算公式得出（`W_eff/O_eff/usable/M/T/R/S/P/E`），不得另写常数。
2. **可配置策略默认值**：有 env/构造参数、范围校验、文档与边界测试（如 headroom、SSE、body、title、max_parallel、编排上限）。
3. **协议/安全常量**：由 HTTP/SSE/JSON-RPC/文件格式决定（如状态码、`1 MiB` 响应/帧、`4096` 诊断字节、`128` session id、`24` 证据锚点、`8192` 读块）。
4. **provider 策略默认值**：超时/重试/熔断/退避，集中登记在 `harness/standards.py`，可被 provider 配置覆盖。
5. **本地编排与指令默认值**：instructions 字节上限、jobs/subagent 并发/深度、模块保留/等待/控制常量和 `DEFAULT_SHUTDOWN_GRACE_S=5.0`；novel 元数据上限、上传限额等登记在所属模块。
6. **纯 UX/IO 常量**：前端 `constants.ts` 或组件局部可追踪常量（窗口、节流、重连、布局），不参与模型/压缩决策。

新增数字必须：在 `standards.py`/`local/config.py`/所属域模块命名并登记；读取时校验有限性/范围（非法启动或调用失败）；加边界测试；在本文/对应文档说明用途；不得用“够用/差不多”作为理由。

## 11. 验证与测试映射

- 修改标准/压缩/模型路由/工具/恢复/安全行为时先跑对应测试再跑全量：`python -m pytest tests -q`、`ruff check src/bookfriend tests`、`python -m compileall -q src tests`、`cd frontend && pnpm lint && pnpm typecheck && pnpm test && pnpm format:check && pnpm build && pnpm e2e`。
- 测试文件职责与最近一次结果、真实模型/浏览器验证、未覆盖边界见 [verification.md](verification.md)。自动测试只使用 fake/scripted adapter、本机回环假 provider 或前端 fixture server，不调用真实付费 LLM/外网。

## 12. 记忆域标准（`novel_app/memory/constants.py`、`novel_app/memory_admin/constants.py`、`docs/memory-coding-spec.md`、`docs/memory-architecture-v3.md`、`docs/memory-admin-architecture.md`）

记忆系统（Spec v2 基础：第二层 wiki + 第三层 RAG；V3 增补：可检索、可溯源的长期记忆与复习/可逆休眠；记忆管理员：独立于书友对话的 AI Agent 系统，记忆管理 v1 / Schema v3）运行时数字集中登记在 `src/bookfriend/novel_app/memory/constants.py`（基础/V3，72 个）与 `src/bookfriend/novel_app/memory_admin/constants.py`（管理员 13 个公开常量；其中与会话/工具/底座校验共享的 9 个常量规范定义在纯 stdlib 叶子 `src/bookfriend/novel_app/shared_contracts.py`，由 `memory_admin/constants.py` 与 `policy.py` 重导出，`memory_admin` 仅在 `constants.py` 保留 4 个专属常量），业务代码内禁止散落未登记魔数；本表与 [memory-coding-spec.md](memory-coding-spec.md) §4.2、[memory-architecture-v3.md](memory-architecture-v3.md)、[memory-admin-architecture.md](memory-admin-architecture.md) §4 同步维护。存储介质为独立 PostgreSQL 库 `bookfriend_memory`（PG 集成测试用 `bookfriend_memory_test`，绝不连接本机其他项目库）+ pgvector `0.8.2`，Schema v3 共七张 `memory_*` 表（`memory_meta`、`memory_conversations` 含 `embedding vector(1792)`、`memory_wiki_pages` 含 wiki 向量/重要度/访问统计、`memory_wiki_revisions` actor 允许 `memory_admin`、`memory_wiki_evidence`、`memory_ingest_cursors`、`memory_batches_state`；`v1→v2→v3` / `v2→v3` 事务内幂等迁移保留旧数据，版本不支持 fail-fast）。唯一经用户批准的运行时依赖例外为 `psycopg[binary]`、`onnxruntime`、`tokenizers`、`jieba`、`rank_bm25`，仅限 `src/bookfriend/novel_app/memory/` 直接导入（`memory_admin` 只调用记忆域门面，不直接导入这 5 个包）；`harness/` 保持纯 stdlib。记忆只索引读者与书友的历史对话原话，不索引小说原文/canon；记忆管理员对话走 JSONL 会话存储、不写入 `memory_conversations`、不被 B 摄入、不进入 `search_conversation`；检索无匹配返回空结果，存储/模型故障必须显式报 `MEMORY_UNAVAILABLE`（不得伪装成“没说过”）。

| 常量名 | 值 | 说明 |
|---|---|---|
| `MEMORY_SCHEMA_VERSION` | `3` | PG `memory_meta` 中 `schema_version` 值（v3 = 记忆管理员增补：修订 actor 扩 `memory_admin`） |
| `MEMORY_DEFAULT_PG_HOST` | `"127.0.0.1"` | 环境变量未配时的默认 PG host |
| `MEMORY_DEFAULT_PG_PORT` | `5432` | 默认 PG 端口 |
| `MEMORY_DEFAULT_PG_DB` | `"bookfriend_memory"` | 默认数据库名 |
| `MEMORY_DEFAULT_PG_USER` | `"postgres"` | 默认 PG 用户 |
| `MEMORY_PG_CONNECT_TIMEOUT_S` | `5` | `psycopg.connect` 连接超时秒数（int） |
| `MEMORY_PG_STATEMENT_TIMEOUT_MS` | `15000` | PG 连接 `options` 中 `-c statement_timeout=15000` |
| `MEMORY_DEFAULT_TURN_THRESHOLD` | `10` | 未处理闭合回合达 10 触发 B（env 可覆盖） |
| `MEMORY_DEFAULT_ENABLED` | `True` | 默认开启记忆 feature（env `BOOKFRIEND_MEMORY_ENABLED` 可覆盖） |
| `B_BATCH_MAX_MESSAGES` | `80` | 单批送入 B 的最大消息条数（含一并翻 1 的 progress 条） |
| `B_BATCH_USER_PROMPT_MAX_CHARS` | `48000` | 组批后 `<dialogue_batch>` 内对话文本总字符硬上限 |
| `B_SINGLE_MESSAGE_PROMPT_CHARS` | `6000` | 单条对话送入 B prompt 时的展示字符上限（入库原文不截断） |
| `B_RETIRE_REASON_MAX_CHARS` | `300` | `retire` 操作 `reason` 最大字符数 |
| `B_MIN_CANDIDATE_FILL` | `3` | 候选页关键词零/少命中时的最小保底补足页数 |
| `MEMORY_INGEST_INTERVAL_S` | `5.0` | 后台自动从 JSONL 增量对账的时间间隔秒数（float） |
| `SAVE_MEMORY_AUTO_TITLE_CHARS` | `24` | `save_memory` 未传 `title` 时自动截取 `content` 前多少字符作标题 |
| `B_MAX_CANDIDATE_PAGES` | `12` | 预筛候选 wiki 页最大数量 |
| `B_CANDIDATE_FULL_MAX_CHARS` | `24000` | `<candidate_pages_full>` 中候选页正文总字符硬上限 |
| `B_SUMMARY_MAX_CHARS` | `120` | wiki `summary` 最大字符数 |
| `B_BODY_MAX_CHARS` | `6000` | wiki `body_markdown` 最大字符数 |
| `B_TITLE_MAX_CHARS` | `40` | wiki `title` 最大字符数 |
| `B_LLM_MAX_TOKENS` | `32768` | B 调用 `GenerateOptions.max_tokens`（覆盖推理模型 reasoning + JSON 正文） |
| `B_LLM_TIMEOUT_BUDGET_S` | `120.0` | B 单次 LLM 调用总时间预算秒数（float） |
| `B_MAX_ATTEMPTS_PER_RUN` | `2` | 单批次在一次执行周期内的最大尝试次数 |
| `B_FAILURE_COOLDOWN_S` | `300.0` | 同一批次达到最大尝试仍失败后的冷却期秒数 |
| `B_REQUEST_TIMEOUT_S` | `60.0` | `GenerateOptions.request_timeout_s` |
| `B_STREAM_IDLE_TIMEOUT_S` | `30.0` | `GenerateOptions.stream_idle_timeout_s` |
| `MEMORY_PROMPT_VERSION` | `"memory-b-v0.2"` | B 提示词版本标识（V3 增加证据与重要度字段） |
| `WIKI_INDEX_MAX_USER_ITEMS` | `20` | 目录中 `user` 组最大条数 |
| `WIKI_INDEX_MAX_BOOK_ITEMS` | `30` | 目录中 `book` 组最大条数 |
| `WIKI_INDEX_MAX_CHARS` | `6000` | 目录快照最大总字符数（超限截尾部条目并加省略说明） |
| `EMBEDDING_DIM` | `1792` | `ritrieve-zh-v1-onnx-int8` 实测输出维度，DDL `vector(1792)` 一致 |
| `EMBEDDING_MAX_TOKENS` | `512` | 向量输入 token 截断长度 |
| `EMBEDDING_BATCH_SIZE` | `16` | 单次批量算向量的行数上限 |
| `EMBEDDING_POLL_INTERVAL_S` | `2.0` | worker 检查待算向量行的空闲轮询间隔秒数 |
| `RERANK_MAX_TOKENS` | `512` | 重排 pair 编码最大 token 数 |
| `RERANK_BATCH_SIZE` | `16` | 单次重排 `session.run` 的最大 pair 数 |
| `RAG_VECTOR_TOP_K` | `20` | 向量通道召回 Top K |
| `RAG_BM25_TOP_K` | `20` | BM25 通道召回 Top K |
| `RAG_BM25_MIN_SCORE` | `0.0` | BM25 分数必须 `> 0.0` 才进入召回 |
| `RAG_RRF_K` | `60` | RRF 常数 k（`1 / (k + rank)`） |
| `RAG_RERANK_TOP_N` | `30` | 进入重排的候选条数上限 |
| `RAG_FINAL_LIMIT_DEFAULT` | `5` | `search_conversation` 默认返回条数 |
| `RAG_FINAL_LIMIT_MAX` | `10` | `search_conversation` 入参 `limit` 上限 |
| `RAG_ITEM_MAX_CHARS` | `1200` | 单条返回片段最大字符数 |
| `RAG_TOOL_TIMEOUT_S` | `30.0` | `search_conversation` 工具 `timeout_s` |
| `MEMORY_HTTP_LIST_DEFAULT_LIMIT` | `50` | HTTP 列表接口默认分页条数 |
| `MEMORY_HTTP_LIST_MAX_LIMIT` | `200` | HTTP 列表接口最大分页条数 |
| `EMBEDDING_MODEL_DIR_DEFAULT` | `r"D:\Models\onnx-int8\ritrieve-zh-v1-onnx-int8"` | 默认向量模型目录（`BOOKFRIEND_MEMORY_EMBEDDING_MODEL_DIR` 可覆盖） |
| `RERANK_MODEL_DIR_DEFAULT` | `r"D:\Models\onnx-int8\bge-reranker-v2-m3-onnx-int8"` | 默认重排模型目录（`BOOKFRIEND_MEMORY_RERANK_MODEL_DIR` 可覆盖） |
| `MEMORY_EVIDENCE_QUOTE_MAX_CHARS` | `200` | 证据原话快照最大字符数 |
| `WIKI_IMPORTANCE_MIN` | `1` | wiki 页重要度下界 |
| `WIKI_IMPORTANCE_MAX` | `5` | wiki 页重要度上界 |
| `WIKI_IMPORTANCE_DEFAULT` | `3` | wiki 页默认重要度 |
| `MEMORY_MS_PER_DAY` | `86400000` | 毫秒/天换算 |
| `MEMORY_REVIEW_HALF_LIFE_DAYS` | `30.0` | 记忆强度半衰期天数 |
| `MEMORY_REVIEW_DECAY_BASE` | `0.5` | 每个半衰期的衰减底数 |
| `MEMORY_REVIEW_ACCESS_BOOST_STEP` | `0.25` | 每次有效访问的强化系数增量 |
| `MEMORY_REVIEW_ACCESS_BOOST_MAX_STEPS` | `4` | 访问强化最多计 4 次 |
| `MEMORY_REVIEW_MIN_AGE_DAYS` | `45.0` | 进入休眠考察的最小未访问天数 |
| `MEMORY_REVIEW_DORMANCY_THRESHOLD` | `0.30` | 休眠强度阈值（严格小于才休眠） |
| `MEMORY_REVIEW_EXPLICIT_STRENGTH` | `1.0` | explicit 页固定强度（永不休眠） |
| `MEMORY_REVIEW_INTERVAL_S` | `3600.0` | 后台 worker 周期复习间隔秒数 |
| `MEMORY_REVIEW_MAX_PAGES_PER_RUN` | `200` | 单次复习扫描页数上限 |
| `WIKI_RAG_VECTOR_TOP_K` | `12` | wiki 向量通道 Top K |
| `WIKI_RAG_BM25_TOP_K` | `12` | wiki BM25 通道 Top K |
| `WIKI_RAG_RRF_K` | `60` | wiki RRF 常数 k |
| `WIKI_RAG_RERANK_TOP_N` | `20` | 进入重排的 wiki 候选上限 |
| `WIKI_RAG_FINAL_LIMIT_DEFAULT` | `5` | `search_wiki` 默认返回条数 |
| `WIKI_RAG_FINAL_LIMIT_MAX` | `10` | `search_wiki` limit 上限 |
| `WIKI_RAG_SNIPPET_MAX_CHARS` | `300` | wiki 搜索片段最大字符数 |
| `WIKI_RAG_TOOL_TIMEOUT_S` | `30.0` | `search_wiki` 工具 timeout_s |

**记忆管理员常量（`memory_admin/constants.py`，13 个）**：

| 常量名 | 值 | 说明 |
|---|---|---|
| `MEMORY_ADMIN_AGENT_KIND` | `"memory_admin"` | 管理员会话元数据 `agentKind` 唯一值 |
| `MEMORY_ADMIN_PROMPT_VERSION` | `"memory-admin-v0.1"` | 记忆管理员提示词版本 |
| `MEMORY_ADMIN_DOMAIN_ID` | `"novel-memory-admin"` | 管理员 DomainPack id |
| `MEMORY_ADMIN_CONTEXT_NAME` | `"memory-admin-domain"` | 管理员 PromptContext name |
| `ADMIN_LIST_PAGES_DEFAULT_LIMIT` | `20` | `list_memory_pages` 默认 limit |
| `ADMIN_LIST_PAGES_MAX_LIMIT` | `50` | `list_memory_pages` 最大 limit |
| `ADMIN_PAGE_REVISIONS_LIMIT` | `20` | `read_memory_page` 返回最近修订条数 |
| `ADMIN_REASON_MAX_CHARS` | `500` | 管理写工具 `reason` 最大字符数 |
| `ADMIN_QUERY_MAX_CHARS` | `100` | `list_memory_pages.query` 最大字符数 |
| `ADMIN_MERGE_MAX_PAGES` | `8` | `merge_memory_pages` 单次最多合并页数 |
| `ADMIN_TOOL_TIMEOUT_S` | `30.0` | 管理员工具超时秒数 |
| `ADMIN_ONLY_TOOL_NAMES` | `7` 元组 | 仅管理员会话可见的专属工具名（见架构文档 §2.2） |
| `MEMORY_ADMIN_TOOL_NAMES` | `9` 元组 | 管理员会话白名单（7 专属 + 共享只读 `search_conversation`/`search_wiki`） |

环境变量统一前缀 `BOOKFRIEND_MEMORY_`（`ENABLED`、`PG_HOST`、`PG_PORT`、`PG_DB`、`PG_USER`、`PG_PASSWORD`、`TURN_THRESHOLD`、`EMBEDDING_MODEL_DIR`、`RERANK_MODEL_DIR`）；密码只存本地 `.env`，不写入源码默认值、文档示例真实值或日志。HTTP 错误码由 `local/errors.py::ERROR_CATALOG` 登记（`tests/test_local_errors_parity.py` 字面量同步）：

| code | http_status | retryable | 触发场景 |
|---|---|---|---|
| `MEMORY_UNAVAILABLE` | `503` | `true` | 记忆未启用、生命周期未就绪、后台存储或模型推理服务临时故障 |
| `MEMORY_PAGE_NOT_FOUND` | `404` | `false` | HTTP 查询不存在/跨书/已废止页 |
| `MEMORY_CONFLICT` | `409` | `true` | 乐观锁版本冲突 |
| `MEMORY_INVALID_INPUT` | `400` | `false` | HTTP 参数越界/非法枚举/空 query |
| `MEMORY_CONFIG_INVALID` | `500` | `false` | HTTP 查询到配置异常或管理端重配异常（启动期配置错误直接抛异常阻止启动） |

工具层 `ToolRuntimeError` 使用独立字符串 code（`INVALID_ARGS`、`MEMORY_CONFLICT`、`MEMORY_PAGE_NOT_FOUND`、`MEMORY_UNAVAILABLE`），由工具框架渲染为工具错误结果。记忆实现契约与任务包白名单见 [memory-coding-spec.md](memory-coding-spec.md) 与 [memory-development-plan.md](memory-development-plan.md)。
