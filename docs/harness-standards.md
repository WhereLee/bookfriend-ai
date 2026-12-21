# Local Harness 标准（feat/local-single-user）

本文是 `bookfriend-ai` 本地单用户 harness 的工程标准，不是“经验值清单”。每条规则都满足四个条件：**有明确来源或推导公式、可配置或有固定协议语义、启动/调用时校验、有测试覆盖**。任何新增数字限制必须先按本文第 9 节登记；不允许在实现中留下未登记的模型窗口、压缩、工具输出、队列或恢复相关魔数。

适用范围：`src/bookfriend/harness/`、`src/bookfriend/local/`、`src/bookfriend/novel/`（书友长文本阅读/调研纯域）与 `src/bookfriend/novel_app/`（书友 feature 装配）。

> **2026-12-22 当前基线**：Python **145 例 / 24 个 `test_*.py` / 7,800 非空 LOC**（D2 ≤145/≤24/≤7,800）；Vitest **86 例 / 18 文件 / 3,981 非空 LOC**（含 support；≤86/≤18/≤4,000）；Playwright E2E **8 条 / 5 spec / 1,043 非空 LOC**（≤8/≤5/≤1,100；Chrome/Firefox/WebKit 各通过）；`local` 不 import novel/novel_app，`novel_app` 是唯一 novel 装配。本文历史段落中的旧计数（106/50/9 等）与旧 `local/novel_api.py` 路径已过时；当前验证与残余风险见 [harness-verification](harness-verification.md) 与 [审查与解耦准备](审查与解耦准备.md)。

## 1. Token 与计量

- `TokenPolicy` 是唯一估算口径：ASCII `4 chars/token`，CJK/全角/emoji `1 char/token`，文本块固定 `4 tokens` 开销。估算取上界，不用于配额。
- 计量不计费、不设 24M 或单轮累计 token 上限；provider 返回的 usage 按原样记录；缺失时用估算补齐仅作诊断。会话视图 `usage` 汇总 `assistant/message` 与 `assistant/attempt` 的 `inputTokens/outputTokens/totalTokens/cacheReadTokens/cacheWriteTokens/reasoningTokens` 以及 `calls/estimatedCalls`，仅用于本机展示。
- CJK 不能再用 `chars/4`：`你好世界` 估 4 tokens；旧口径会把中文上下文低估约 4 倍。
- 回归：`tests/test_standards_config.py`（标准/计量/配置 fail-fast）。

## 2. 模型能力、上下文压缩与摘要

### 2.1 模型能力必须显式声明

每条启用的模型路由必须显式提供 `context_window`（W）与 `max_output_tokens`（O）；缺失时 `LocalSettings`/`LocalRuntime` 启动即失败，不再静默使用 `128000`/`8192`。`HARNESS_FALLBACK_*` 要么全空，要么完整配置；半配置失败。

若主路由与备用路由都启用，有效配置取保守包络：

```text
W_eff   = min(context_window_i)
O_eff   = min(max_output_tokens_i)
usable  = min(context_window_i - max_output_tokens_i)
M       = usable - headroom
```

### 2.2 压缩公式

| 量 | 公式 / 来源 | 默认 | 配置 |
|---|---|---|---|
| 消息预算 `M` | `usable - headroom` | headroom `0` | `HARNESS_COMPACT_HEADROOM_TOKENS` |
| 压力阈值 `T` | `min(floor(W_eff * threshold_ratio), M)` | `0.8` | `HARNESS_COMPACT_THRESHOLD_RATIO` |
| 保留 `R` | 显式值，或 `floor(usable * retain_ratio)` | `0.16` | `HARNESS_COMPACT_RETAIN_TOKENS` / `HARNESS_COMPACT_RETAIN_RATIO` |
| 摘要输出上限 `S` | 显式值，或 `O_eff` | 模型输出上限 | `HARNESS_COMPACT_SUMMARY_MAX_TOKENS` |
| 工具结果剪枝预算 `P` | 显式值，或 `min(O_eff, floor(M * 0.125))` | 派生 | `HARNESS_COMPACT_PRUNE_MAX_TOKENS` |
| 压缩通过次数 | 首次通过 + `compaction_retries` 次补压（首轮后压力仍高于阈值才继续）；单次摘要失败由 provider 重试/回退处理，不计入该次数 | 最多 `1 + 1` 次 | `HARNESS_COMPACT_RETRIES` |
| 溢出恢复尝试 | `max_overflow_retries` | `1` | `HARNESS_COMPACT_OVERFLOW_RETRIES` |

校验：`0 < threshold_ratio < 1`、`0 <= retain_ratio < 1`、`0 <= R < T`、`0 < S <= O_eff`、`0 <= P`、`headroom >= 0`、`M > 0`；非法值启动失败，不静默回退。现行实现不再包含以下魔数：`summary_max_tokens=2048`、`headroom=65536`、pruner 的 `8192/4096/1024` 字符阈值。

### 2.3 摘要请求

- 摘要上限默认来自模型输出上限 `O_eff`，不再有 2048 兜底。
- 暖前缀（默认开启）：请求保留原始 system + 结构化消息 + 与当前模型 payload 相同的工具 schema，末尾追加摘要指令；输入预算为 `W_eff - S`（估算含工具与指令开销）。超出预算或消息无法结构化还原时，回退到扁平 transcript，不放大请求。
- 工具结果证据（evidence）随 checkpoint 保留：证据预算 `E = max(128, floor(base * 0.25))`，`base = S` 或 `reserved_completion`；按 `(1, 1/2, 1/4, 1/8)` 逐级收缩；条目参数/结果上限分别为当前证据预算的 10% / 12.5%；锚点匹配取结果前 24 字符（协议匹配常量，不是大小限制）。`compact_region` 直调时使用 fallback `600 tokens`（ASCII 下 2400 字符，与旧行为一致），仅作为无模型配置时的显式 fallback。证据只在 checkpoint 仍小于被压缩区间时附加。
- pinned user brief（默认开启）：第一条非 context 的人类 user 消息，若其估算不超过 `R`，则压缩时跳过它并保留在 surface，避免首个任务 brief 被 checkpoint 覆盖；过大的首条消息不会 pin。若 pin 后已无任何可压缩区间，则回退为不 pin，优先保证压力能被释放。
- pending-input 预压缩：`next_step` 全部 + `next_turn` 首条在进入 step 前计入 `T` 与压缩后的复测；压缩发生在 pending 消息持久化前，避免先写入再压缩造成同一消息重复或丢失。
- 剪枝：`prune` 与工具输出都使用 token 预算的 head+tail+marker，不再按字符阈值；marker 精确记录省略字符数。
- 推理模型提醒：摘要生成同样消耗推理/可见输出 token，`S` 过小会以 `summarizer finished with max-tokens` 失败；失败按 warning 处理（`COMPACTION_SUMMARY_FAILED`），不改变当前 turn 的完成状态。默认取 `O_eff` 留足余量；真实 MiMo 验收中的调参观察见 [harness-verification.md](harness-verification.md)。
- 回归：`tests/test_compaction_invariants.py`、`tests/test_standards_config.py`。

## 3. 工具契约、输出边界与审批

### 3.1 副作用元数据

`ToolDefinition` 必须声明（默认保守）：`read_only=False`、`idempotent=False`、`destructive=False`、`open_world=False`、`requires_approval=False`。校验：`read_only` 与 `destructive` 互斥；`read_only` 不得要求审批。`tool/call` 事件写入 `sideEffects`，供审计/恢复消费者区分结果未知的调用（`TOOL_OUTCOME_UNKNOWN` 时只对 read-only/idempotent 重试）。

本地默认执行策略：`read_only=True` 的工具直接放行；`LocalRuntime` 注册的本地编排/控制工具（`job_output/job_list/job_kill`、`subagent/send_message/interrupt_agent/list_agents/wait_agent`）通过显式 allowlist 自动放行；其余非只读工具返回 `ask`，由默认 `LocalApprovalBroker` 在网页审批区（停靠 Composer 上方）等待用户显式允许一次或拒绝。未注入 `ApprovalProvider` 时 `ToolPipeline` 侧仍 fail-closed；本地默认总是注入网页 broker，显式传入自定义 `ApprovalProvider` 时改用自定义 provider、不启用网页审批。自定义 `pre_execute` 优先于本地默认策略。

审批生命周期：等待中的请求通过 SSE `approval` 发布，解决后发布 `approval_resolved`（`allow_once/rejected/cancelled/unavailable`）；`cancel`、`delete_session`、`close` 或取消令牌会唤醒并清理 pending，不泄漏等待线程。子代理发起的审批映射到根会话审批区，可跨父回合空闲保留。视图 `pendingApprovals` 与 snapshot 一致，重连可恢复；非 pending 的重复解决返回 `409 APPROVAL_NOT_PENDING`。

### 3.2 工具输出进历史前必须有界

- 内联预算：`HARNESS_TOOL_OUTPUT_MAX_TOKENS`；未配置时取压缩的 `P`。完整输出在截断前落到 `<HARNESS_DATA_DIR>/artifacts/`，文件名含工具名、call id 与随机后缀；写入失败时 marker 明确写 `full output unavailable`。
- 截断后内容保留 head/tail 与 marker，优先携带完整路径；marker 过小时逐级降级为短 marker，绝不把超预算内容原样塞回历史。
- `ToolResult` / `tool/result` 事件记录 `truncated`、`originalTokens`、`omittedChars`、`spillPath`；经执行/超时/输出校验路径的成功与失败结果都过同一预算。
- 事件消费：`tool/call` 记录 `sideEffects`；`tool/result` 记录可选的 `callView`、`resultView`、`meta`（由 `ToolDefinition.present_call/present_result/presentation_meta` 生成，类型校验失败则不写视图）以及 `error`。会话视图按 `callId` 组装 `presentations`（运行中 → 完成/失败，保留顺序、`callView/resultView/meta/error/truncated/originalTokens/omittedChars/spillPath/resultText/isError`），网页据此渲染工具卡片；尚未产生结果时显示调用中。
- 进入执行前的结构性拒绝（未知工具、审批失败、参数错误等）由 pipeline 直接生成短文本，不携带模型/工具的大段输出；它们不写 spill。
- 回归：`tests/test_tools_approval_budget.py`。

### 3.3 工具顺序与 domain 契约

- `DomainPolicies.tool_order` 必须真正改变模型 payload 的 `tools` 顺序（修复前只影响内部顺序）。模型请求、日志与 token 估算使用同一份 ordered schema。
- `DomainPack` 的 prompt section、tool guidance、context 与工具经 `LocalRuntime(domains=...)` 挂载到共享 `ToolRegistry`/`SystemPrompt`；不重写 harness。
- 最小契约由 `tests/test_tools_approval_budget.py` 验证：payload 顺序、 guidance 进入 system、只读工具执行、`sideEffects` 入事件、非只读工具 fail-closed。
- 工具超时：`ToolDefinition.timeout_s` 优先；未声明时使用 `HARNESS_TOOL_DEFAULT_TIMEOUT_S`（默认空 → 无统一 deadline，不拍脑袋设全局超时）。超时返回 `TOOL_TIMEOUT`，线程取消/宽限由 `ToolRuntimePolicy` 的 `batch/body` 参数控制。

### 3.4 指令文件（instructions）

- 启动时加载：`HARNESS_INSTRUCTIONS_FILES` 为空时自动发现当前工作目录的 `AGENTS.md`（不存在则跳过）；`off/none/0/false/no/disabled` 禁用；显式列表用逗号/分号分隔，相对路径按工作目录解析。显式路径缺失/不可读/非 UTF-8/超过 `HARNESS_INSTRUCTIONS_MAX_BYTES`（默认 `65536` 字节，按所有文件原始字节总和计）启动 fail-fast；自动发现缺失不报错。
- 内容加入 system prompt 的 `local-instructions` section，位于 `local-untrusted-content` 之前；文件按给定顺序拼接，带 `## Instructions from <name>` 标题。仅加载一次，运行时修改文件不热更新，需重启本地服务。
- `/api/health` 与会话视图 `instructions` 只返回 `{files, chars, maxBytes}` 元数据，不返回指令正文；空文件跳过。

## 4. Provider 运行时自保

- 默认 provider 策略集中在 `standards.py`：请求超时 `120s`、流空闲 `360s`、最大输出 `65536`、重试 `max_retries=5`、超时重试 `1`、退避 `500ms → 10s`、jitter `0.1`、退避指数封顶 `1024`、响应体上限 `1 MiB`、错误详情 `1000` 字符、工具准备进度摘要 `80` 字符（`TOOL_PROGRESS_DETAIL_MAX_CHARS`）、SSE 帧上限 `1 MiB`、传输读块 `8192B`、熔断 `3` 次 / `30s`。本地可配置请求/流超时与重试次数，并校验有限性/范围；其余为 provider 策略默认值，不伪装成本地配额。
- 熔断环境变量 `HARNESS_LLM_CIRCUIT_*` 非法值启动失败，不再静默回退；`enabled` 只接受明确布尔词。
- 会话视图与 `/api/health` 的 `circuit` 暴露 `providers` 快照（state/consecutiveFailures/opens/failures/recoveries/cooldownRemainingS）、`counters` 与生效 `config`；网页运行状态 Inspector（桌面侧栏/窄屏抽屉）展示，便于本机诊断。
- 回退默认只覆盖瞬态错误：`RATE_LIMIT / SERVER / TIMEOUT / TRANSPORT / EMPTY_RESPONSE / STREAM_CLOSED`。`AUTH / QUOTA / INVALID_REQUEST / CONTENT_REFUSED / CONTEXT_WINDOW_EXCEEDED` 等终态错误不自动换路由；需要时显式配置 `RoutePlan.allow_fallback_codes`。
- SSE `error` 的 `retryable` 统一取 `DEFAULT_RETRYABLE_CODES`（含 `STREAM_CLOSED` 等瞬态错误，不含 `AUTH`/`CONTEXT_WINDOW_EXCEEDED`），与重试/回退分类一致；本地映射回归见 `tests/test_local_errors_parity.py`，重试/回退/超时/取消见 `tests/test_llm_resilience.py`。
- 主/备用路由必须 provider+protocol 路由不同；重复路由启动失败；备用路由可带独立 headers/能力。
- 回归：`tests/test_llm_resilience.py`、`tests/test_standards_config.py`。

## 5. 会话、恢复与生命周期

- 事件只追加、seq 单调；启动时对未闭合 turn 运行 repair，写 `tool/result`（`TOOL_OUTCOME_UNKNOWN` / `TOOL_NOT_STARTED`）与 `turn/end(interrupted)`；再次打开幂等。
- 进程关闭时保留未完成/排队输入（`dispose(keep_inbox=True)`）；重启后 `session view` 暴露 `pendingInputs`、`needsResume`。恢复必须显式：`POST /api/sessions/{id}/resume`；空闲且有待继续输入时，发送新消息返回 `409 PENDING_INPUTS`，不会偷偷触发旧输入。
- 运行中再提交消息进入 follow-up 队列；回合出错后队列保留并等待显式 resume。
- 流式增量（`assistant/stream`）持久化到事件文件；运行中重连时 snapshot 的 `liveText` 由已持久化增量重建，UI 以它为起点续接后续 live delta，避免重复或丢半成品。
- 工具调用准备进度通过瞬时 `live` 帧（`kind:"tool"`、`phase:"preparing"|"ready"|"clear"`、`index/callId/name/detail/argsChars/argsComplete`）从 `BlockStart`/`ToolCallDelta`/`BlockEnd` 提取，仅发展示摘要（`TOOL_PROGRESS_DETAIL_MAX_CHARS=80`），不写入 `assistant/stream`、不改变会话 JSONL；首次出现与参数完成立即发，其余复用 `HARNESS_STREAM_PROGRESS_MS` 节流；结算/失败/取消/重试时发 `clear`。前端 `liveTools` 草稿按 `index` 更新，快照刷新按 `presentations.callId` 去重，`assistant/message`/`turn/end`/`status` 非 running/`clear` 时清理，避免与正式工具卡重复。
- 半成品重放：正常取消/关闭时已输出的可见块以 `assistant/message(interrupted=true)` 结算，视图给对应消息加 `interrupted` 标记；硬崩溃/重启时 repair 闭合 turn（`turn/end(interrupted)`），视图从持久化 `assistant/stream` 重建 `interruptedDraft = {text, turn, reason}`。网页把 `interrupted` 消息和 `interruptedDraft` 都标为“已中断的回复（未完成）”，不伪装成正常完成消息；下一轮开始或正常回答后 draft 自然清除。
- 本地编排的可观测字段随会话视图/snapshot 暴露：`presentations`、`usage`、`interruptedDraft`、`pendingApprovals`、`jobs`、`subagents`、`circuit`、`instructions`。对应测试见 `tests/test_local_view_model.py`、`tests/test_local_orchestration.py`；审批/工具卡片行为另见 `tests/test_tools_approval_budget.py`、`tests/test_local_http_sse.py`。
- 手动压缩：运行中/维护中返回 `409 AGENT_BUSY`；禁用返回 `409 COMPACTION_DISABLED`；取消返回 `409 COMPACTION_CANCELLED`；摘要/模型失败返回 `502 COMPACTION_SUMMARY_FAILED`；持久化/提交冲突返回 `409/503`，不再裸 500。压缩可被 `cancel` 取消；`delete_session`/`close` 会取消并等待维护任务结束，不留下孤儿 turn/文件。
- 会话创建/打开失败会关闭 handle、释放写租约；创建失败删除孤儿文件；失败后可以重试。
- 标题：显式标题优先（规范化、80 字符上限、超出加 `…`）；无显式标题时取**全部事件**中第一条非 context 的人类 user 消息；`compact-checkpoint`/runtime context 不会覆盖标题；压缩后标题稳定。列表标题来自同一规则。
- 列表：坏 JSONL 文件跳过并记录 warning，不影响其他会话；直接 GET 坏会话返回 `422 SESSION_CORRUPT`；严格解析可用 `persistence.list(strict=True)`。
- 列表/视图缓存按事件 seq/计数版本失效；运行中不反复全量重算上下文 token；`contextTokens` 计入当前可见工具 schema（按工具签名缓存，与压缩 pre-step 同口径）以及 pending 输入（`next_step` 全部 + `next_turn` 首条）的 `extra_tokens`。子代理会话以 `origin=subagent` 保存且不出现在会话列表，只能经父会话的只读详情 API 查看；直接打开返回 `409 SUBAGENT_SESSION_READ_ONLY`。列表对未加载会话用 `InboxProjection` 从事件前缀推导 `needsResume`，按 `(eventCount, updatedAt)` 内存缓存；最终收口轮增加 `<data_dir>/session-index/<session_id>.json` 持久化摘要索引（signature=`mtime_ns,size`、title、needsResume、eventCount、updatedAt），`list_sessions` 命中时只读 header 行+小 JSON、不打开会话事件；未命中/legacy/坏索引回退一次只读扫描并原子写索引，文件变化签名失配自动重扫；创建/`turn/end`/`session/end-seed`/close 更新，删除会话同步删索引；坏 JSONL 文件跳过并记录 warning。`repair_all_open_turns` 启动期仍按原语义修复未闭合 turn。
- 创建/删除并发：`LocalRuntime._lifecycle` 序列化 create/get/submit/resume/subscribe/list/delete/close，agent/session 锁不在 runtime 锁内获取；`delete_session` 先置 `_deleting` 标记并原子移除 state/subscribers，再释放/关闭 agent 与 handle、最后在 `_file_lock` 下 unlink；失败抛统一错误且不遗留半删除状态；`delete`/`get`/`submit`/`subscribe` 不会在删除中重开。子会话 listener 在 settle/父删除/close 时释放（`_child_listener_disposers` 按 childId 映射）。
- SSE 关停：CLI/fixture 用 `DEFAULT_SHUTDOWN_GRACE_S=5.0`（`local/config.py`）配置 uvicorn `timeout_graceful_shutdown` 兜底；`create_app` 暴露 `app.state.shutdown_event`，`LocalServer` 在 shutdown 等待连接前触发该事件；app lifespan 在主线程链式接管 `SIGINT`/`SIGTERM`（有可调用前序处理器时，退出恢复），收到信号先置 shutdown 事件；SSE 生成器发出 `closed` 帧并退出，随后 lifespan 调用幂等 `runtime.close()`。程序化 `should_exit` 自动测试与子进程 SIGINT 自动测试均覆盖无 timeout、收到 `closed` 帧；直接 `uvicorn bookfriend.composition:create_app --factory` 的信号关停不依赖 timeout，但原生 uvicorn 下仅程序化 `server.should_exit`（无信号、无 timeout）仍无应用钩子可提前唤醒 SSE。
- 测试：`tests/test_local_sessions_recovery.py`、`tests/test_local_view_model.py`、`tests/test_local_errors_parity.py`、`tests/test_local_orchestration.py`、`tests/test_local_features.py`。

## 6. 本地 HTTP、SSE、安全与网页

- 仅允许 loopback：`HARNESS_HOST` 只接受 `127.0.0.1/localhost/::1`；`--host 0.0.0.0` 启动失败。默认端口 8000。
- 请求边界：Host 必须在 loopback allowlist（否则 `421 HOST_NOT_ALLOWED`）；跨站 `Origin` 或 `Sec-Fetch-Site` 拒绝（`403`）；`Origin` 端口必须匹配本地服务，且带 path/query/fragment/userinfo 的 Origin 拒绝；请求体超过 `HARNESS_MAX_BODY_BYTES`（默认 8 MiB）返回 `413 REQUEST_TOO_LARGE`。
- 顶层链接导航：浏览器从其它页面点击本机工作台链接时会带 `Sec-Fetch-Site: same-site/cross-site` + `Sec-Fetch-Mode: navigate` + `Sec-Fetch-Dest: document`。仅对 `/` 的 `GET`/`HEAD` 文档导航放行（`index` 响应附带 `X-Frame-Options: DENY` 与 `Content-Security-Policy: frame-ancestors 'none'`）；其余路径与跨站 API 请求、表单提交、iframe 嵌套与子资源加载仍返回 `403 CROSS_SITE_BLOCKED`，`Origin` 检查不变。默认关闭 `/docs`、`/redoc`、`/openapi.json`（404）。回归：`tests/test_local_security.py::test_cross_site_top_level_navigation_allowed_but_actions_remain_blocked`。
- `GET /api/health` 只暴露模式、路由/能力、压缩生效值和本地策略，并含 `instructions`（files/chars/maxBytes，不含正文）、`circuit`、`approval`、`orchestration`；不返回 `dataDir`、路径或密钥。`--host`/配置错误在启动时退出码 2，不创建数据目录。
- `HARNESS_SSE_QUEUE_MAX_EVENTS` 默认 `1024`；订阅者队列有界，溢出时移除订阅并发送 `SSE_OVERFLOW`（可重连），内存不随慢客户端增长。
- SSE：每条事件带单调递增 `seq` 与 `id:`；snapshot 携带双水位 `eventCount=P` 与 `streamSeq=V`，以及 `liveText`、`pendingApprovals`、`presentations`、`jobs`、`subagents` 等完整视图；连接先收到 snapshot，随后只发送 `seq > snapshot.streamSeq` 的 live/event/status/error/approval/approval_resolved/job_event/subagent_event；事件顺序为事件先于状态；`closed` 终止流；心跳 `HARNESS_SSE_HEARTBEAT_S`（10s）、轮询 `HARNESS_SSE_POLL_S`（0.05s）可配。`eventCount=P` 是已发布并反映进 `messages`/`presentations`/`usage`/`interruptedDraft`/`updatedAt`/`title` 的事件前缀长度；提交与 runtime listener 之间的窗口可暂时小于 `session.seq`，静止后相等；`streamSeq` 是“事件/帧/状态/liveText 同锁发布”的一致水位，不新增 `eventSeq` 字段（旧 v1 的 `eventCount + eventSeq` 双字段方案已放弃）。
- 本地 API（续）：`POST /api/sessions/{id}/approvals/{approval_id}`，body `{"decision":"allow"|"reject"}`；成功返回 `{resolved, sessionId, approvalId, outcome}`；非 pending 返回 `409 APPROVAL_NOT_PENDING`，非法 decision `400`。`GET /api/sessions/{id}/subagents`、`GET /api/sessions/{id}/subagents/{child_id}` 返回父会话子代理目录与只读记录；`GET /api/sessions/{id}/jobs` 返回任务视图，`POST /api/sessions/{id}/jobs/{job_id}/kill` 终止运行中任务（`404 JOB_NOT_FOUND` / `403 JOB_FOREIGN_SESSION` / `409 JOBS_DISABLED`）。
- 网页前端（`frontend/`，React 19 + TypeScript + Vite + Tailwind CSS 4，构建产物在 `src/bookfriend/local/web/`）：`useThread` 以“初始 GET + SSE snapshot + seq 增量”驱动纯 reducer；snapshot 用 `liveText` 重置 `live` 并初始化 `streamSeq`/`viewSeq` 两水位，重连不会重复显示旧 live，也不会丢掉已持久化的半成品；刷新守卫按 `streamSeq`（已应用帧最高 seq）与 `viewSeq`（最近采纳视图的 `streamSeq`）判定：旧于 `viewSeq` 的 `refresh` 丢弃，领先于 `streamSeq` 时采用其 `liveText` 并抬升两水位，本地帧领先时保留本地 live 文本、仅采纳视图字段并推进 `viewSeq`；持久化事件合流刷新（不按文本帧全量 GET）；错误显示 code；上下文告警使用服务端 `compactThresholdTokens`（不再写死 75%），并在 Inspector 中显示阈值/告警；`needsResume` 显示“恢复执行”并显式 POST `/resume`，绝不自动恢复；运行中发送进入队列（“排队发送”/“已排队 N 条”）；`busy`/压缩中可停止。审批区消费 `pendingApprovals`、`approval`、`approval_resolved`，提供“拒绝/允许一次”并调用审批 API；工具卡消费 `presentations` 的 `callView/resultView/meta/sideEffects/error/truncated/originalTokens/omittedChars/spillPath/resultText`（generic/diff/read/search/terminal/web）；运行状态 Inspector 展示 `usage`、`circuit`、`instructions`、上下文/压缩生效值、子代理容量/只读记录与 `jobs`（运行中经确认对话框终止）；`interrupted` 消息与 `interruptedDraft` 统一显示为“已中断的回复（未完成）”。草稿懒创建会话，首条消息等待 SSE `live` 后再提交（避免快速错误帧丢失）；逐会话草稿、IME 安全 Enter、200 条历史窗口、贴底/未读提示、深浅主题与移动端抽屉均可用。界面基调为中性石墨/纸白 + 单一低饱和蓝强调，主操作单色反相；空状态只保留短标题、说明与 3 条任务行，顶栏仅在动态/异常状态显示状态行（空闲无徽章/事件数/上下文条），模型名与诊断计数进入消息头与 Inspector；辅助字号下限 12px；调研与取舍见 `frontend/README.md`。
- 前端安全与可访问性：Markdown 使用 `react-markdown` + `remark-gfm`，**不启用 `rehype-raw`**、`skipHtml`；只允许 `http/https/mailto/tel/#` URL，远程图片只渲染为链接不自动加载；不使用 `dangerouslySetInnerHTML`、`eval` 或动态 HTML 拼接。skip link（书架 `#bookshelf-main`、对话 `main#conversation-region`）、`focus-visible`、动态状态 `role="status"`/live 区域、进度条语义、Radix 焦点管理、减少动效、模式 radiogroup 方向键/单一 Tab；当前 E2E 共 **18 次稳定态 axe/轮**：`quality.spec.ts` 12 次＋`shell.spec.ts` 4 次（书架/欢迎页、移除确认框、旧会话只读页）＋`novel-mode.spec.ts` 2 次（research 模式选择器、Inspector 子代理页签），WCAG A/AA serious/critical=0；另覆盖浅深主题、长标题、移动端无横向溢出、审批/中断、旧会话只读/删除、有书深链与移除小说 UI。发送失败保留草稿/重试与思考过程实时展开/折叠已在 `interaction.spec.ts` 覆盖；旧通用聊天 `chat.spec.ts` 未按旧名恢复。源码说明、去 AI 味调研与借鉴清单见 `frontend/README.md`。
- HTTP 错误统一为 `{"detail": "...", "error": {"code", "message", "retryable"}}`，同时保留 `detail` 字符串兼容旧客户端；`RequestValidationError` 统一 400 `INVALID_REQUEST`；`/api/novel/*` 使用同一形状（`novel_app/errors.py`；仅 `NEEDS_CHAPTER_FORMAT` 在 `error.prompt` 附提示；`STORAGE_ERROR` retryable=true）；通用 `local.errors` 不登记 novel 专属码表，但登记通用路由错误 `NOT_FOUND`(404)/`METHOD_NOT_ALLOWED`(405)。
- `/api/sessions`（D3）：接受 `{"title","metadata"}` 推荐形式并合并旧顶层 extra 字段（`bookId`/`mode` 等）；同键冲突且 JSON 值/类型不同返回 400 `INVALID_REQUEST`（`1` 与 `true`/`1.0` 视为不同；键序不同等价）；policy 负责 metadata 校验/默认值/`view_fields`/`tool_filter`（书友 `regular` 隐藏 `subagent/send_message/list_agents/interrupt_agent/wait_agent/job_*`，`research`/旧无 mode 不过滤）。`LocalFeature` 的 body limit/路由/domain/policy 绑定冲突或注入 runtime 未绑定均 fail-fast `ValueError`。
- 验证：`tests/test_local_security.py`（静态资源/顶层导航/文档关闭）、`tests/test_local_http_sse.py`（真实 uvicorn + HTTP 流/审批/snapshot 重连与水位）、`tests/test_local_web_ui.py`（SPA 产物完整性/契约标记）、`tests/test_local_view_model.py`（视图字段/前缀/水位）、`tests/test_local_errors_parity.py`（错误映射）、`tests/test_local_sessions_recovery.py`（恢复/needsResume/标题/列表/摘要索引）、`tests/test_local_features.py`（feature 装配/D3/统一信封/SSE 程序化与信号关停/删除竞态/子会话释放）；前端 `frontend/tests/`（18 文件/86 例/3,981 非空 LOC 含 support）与 `frontend/e2e/`（5 spec/8 条/1,043 非空 LOC 含 fixture/helpers/teardown；Chrome/Firefox/WebKit 各 8 条见 §2.12 对应验证文档；`interaction` 审批/中断/发送失败与思考过程、`quality` 12 次 axe、`shell` 4 次 axe+旧会话/深链、`novel-mode` 2 次 axe、`tool-progress`）；固定 `E2E_DATA_DIR` + global teardown。

## 7. 本地编排（jobs / subagent）与清理

- `jobs`/`subagent` 已接入 `LocalRuntime`，由 `HARNESS_JOBS_ENABLED` / `HARNESS_SUBAGENTS_ENABLED`（默认 `on`）控制：启用后注册 `job_output/job_list/job_kill` 与 `subagent/send_message/interrupt_agent/list_agents/wait_agent`；这些本地编排/控制工具由默认 `pre_execute` allowlist 自动放行，领域非只读工具仍走审批。子代理发起的审批映射到根会话审批面板。
- 方案 B（当前默认）：书友编排提示包含 `NOVEL_BRIEF_DELEGATION_GUIDANCE`（子代理任务只写目标/范围/证据要求，不重复小说背景与完整问题；直接调用 `subagent`，不先输出计划说明），`subagent` 工具描述与 `prompt` 参数说明提示任务保持简洁。不做运行时开关；回退通过 git 历史恢复到 B 之前的提交。
- 本地显式配置与默认（`LocalSettings` 启动校验，非法值失败；不再依赖模块静默回退）：`HARNESS_JOB_GLOBAL_LIMIT=64`（全局后台任务上限）、`HARNESS_JOB_MAX_CONCURRENT_PER_OWNER=10`；`HARNESS_SUBAGENT_MAX_ACTIVE=8`（每个根会话并发子代理）、`HARNESS_SUBAGENT_MAX_DEPTH=1`、`HARNESS_MAX_ACTIVE_SUBAGENTS=64`（全局并发子代理上限）。这些是本地进程资源/编排策略，不是多用户配额、计费或准入；可显式关闭或调整。其余模块内部策略（任务保留 `DEFAULT_RETAIN_BYTES=256 KiB`、`DEFAULT_PUMP_POLL_MS=150`、`DEFAULT_INLINE_OUTPUT_BYTES=2048`、`CONTEXT_SUMMARY_MAX_CHARS=120`、子代理 `SETTLE_WAIT_SECONDS=5.0`、控制/等待工具超时与 `DIAGNOSTIC_MAX_BYTES` 等）沿用 `harness/jobs` 与 `harness/subagent` 自身常量，不当作本地配额。
- 生命周期：`LocalRuntime` 启动时创建 `JobRegistry`（`attach_controller`）、`JobsNotifier` 与 `SubagentRuntime`；`close` 取消/关闭并 `dispose_all`/`shutdown`，`delete_session`/`close` 取消该会话子代理树、`dispose_owner`、`unregister` 并解除根 agent 注册。子代理会话 `origin=subagent` 不出现在会话列表，只读记录经父会话详情 API 查看；子代理/任务里程碑通过 SSE `subagent_event`/`job_event` 刷新父视图。`jobs` 只提供运行时、工具与查看/终止 API；本地不内置具体后台任务生产者，由 domain/上层通过 `runtime.jobs.start(JobSpec(...))`（`owner` 为会话 id）或工具启动。
- 方案 C（当前默认）：`LocalRuntime._subagent_summary_cache` 按 `childId` 缓存子代理摘要；仅 `subagent/start`、`subagent/end`、`assistant/message`、`turn/end` 与新子会话事件使对应缓存失效；父快照 `subagents.subagents[].resultText` 返回 `SUBAGENT_RESULT_PREVIEW_CHARS=400` 的预览，完整结果经子代理详情接口返回；前端 `subagent_event` 仅在摘要相关事件类型时刷新父快照（`tool/call`/`tool/result` 只推进 seq/刷新子代理详情查询）。
- 书友会话模式（`SessionHeader.metadata.mode`）：由 `novel_app/policy.py::NovelSessionPolicy` 提供；新会话默认 `regular`，遗留无 mode 会话按 `research`；`regular` 使用 `NOVEL_REGULAR_GUIDANCE` 并通过 `AgentOptions.tool_filter` 隐藏 `REGULAR_HIDDEN_TOOL_NAMES`（`subagent`/控制/`job_*`）；`research` 保留现有编排指引与工具；提示词不加入回答字数/轮次/查询次数硬限制。`view_fields` 只从 header metadata 纯计算返回 `bookId`/`mode`，不覆盖基字段；`prepare_metadata` 在写 header 前校验书存在（缺书 404 `BOOK_NOT_FOUND`，其他 400）且不泄露路径。
- 本地编排生命周期：`LocalRuntime` 持唯一 `SessionPolicy`/feature domains；子代理 settle、删除父会话或 close 时释放子会话 listener；`_child_listener_disposers` 按 childId 映射，不随长调研累积。
- `llm/compat.py`（仅测试使用的旧 client shim）、`session/catalog.py`（未使用）、`AgentBudgetExceeded`（未使用）已删除；旧 `test_llm_compat.py` 与 compat 专用测试同步删除。
- 用户级硬性限制仍不存在：没有账号/JWT/租户/quota/24M/单轮 token 预算/每用户并发准入；`AgentOptions.max_steps/max_tool_calls/turn_time_budget_s` 默认 `None`，本地可按需显式开启。
- `.env.example` 只列实际生效配置；instructions 与本地编排配置均已列入。

## 8. 长文本 / 书友 domain（M1/M2）

`src/bookfriend/novel/` 是书友长文本小说阅读/调研纯域（harness 之外，不写进 `harness/`）：TXT 导入、详细正则章节识别、全局规则库、用户补格式反哺、章节存储/读取与 CLI（见 `docs/设计文档.md`）；`NovelLibrary` 应用服务门面（`novel/service.py`）被 `novel_app/feature.py` 只创建一次并共享给 domain/router/policy。`novel_app` 通过 `LocalFeature` 提供 `/api/novel/*`（`/api/novel/import` 32 MiB body override，其他端点默认 8 MiB）、4 个 Agent 工具（`list_books`/`list_chapters`/`read_chapter`/`search_text`）与 `SessionPolicy`；`local` 不 import novel/novel_app。**不使用固定字数片段保底、不使用固定字数/行数读取截断**；单本小说、读者已通读，不做防剧透/阅读进度/跨本/写作；前端 `features/novel/NovelApp` 产品壳与 `features/workspace` 通用壳分离。书友数据层：单本坏书容错（`BookList.errors`/`list_books_report`，API 有错误时附带 `errors`；`remove_book` 可删合法 ID 损坏目录）、按 `data_dir` 规则锁/条件回滚、读写锁（共享读/独占写；Windows `LockFileEx`/Unix `flock`；读读可并发、写阻塞读；`list_books` 因 artifact 清理持写锁）、坏章/空章/元数据不一致统一 `BOOK_CORRUPT`、`title`/`author` 清洗控制字符并限制 200/120 字符、用户规则不得占用内置 ID、原子覆盖/删除与 `.bak-*`/`.tmp-*`/`.rm-*`/`.rules.json.*.tmp` 清理、锁获取 IO 失败统一 `STORAGE_ERROR`、`remove_rule` 清理书籍历史 `rulesUsed` 中的已移除规则 ID、`validate_book` 校验正文章节并在 `bookId` 绑定时预校验；测试见 `tests/test_novel_data_safety.py`、`tests/test_novel_import.py`、`tests/test_novel_rules.py`、`tests/test_novel_cli.py`、`tests/test_novel_service.py`、`tests/test_novel_api.py`、`tests/test_novel_modes.py`。

M3 书友 Agent：`novel/search.py` 按行子串检索（章节号/标题/行号/原文；分页 `DEFAULT_SEARCH_LIMIT=50`、`MAX_SEARCH_LIMIT=200`，`offset`/`limit` 显式分页、`totalMatches`/`hasMore`，不静默截断）；`novel_app/domain.py` 封装只读 `DomainPack(id="novel")` 的 4 个工具（`list_chapters` 分页 200/上限 500；空页不渲染倒序范围并提示 offset 越界；工具参数错误统一 `INVALID_ARGS`，bool 不作为整数；损坏章节保留 `BOOK_CORRUPT`）并注入书友 prompt context（书名/作者单行清洗；legacy 无 mode 按 research；子代理继承父 header metadata/bookId）；`read_chapter` 不截断，超长输出由工具输出预算落盘/截断。会话通过 `POST /api/sessions` 的 `metadata.bookId/mode`（兼容旧顶层字段）绑定单本；响应顶层由 policy 返回 `bookId`/`mode`。

M3 书友编排流（2026-12-21）：根会话 prompt context 注入 `NOVEL_ORCHESTRATION_GUIDANCE`（辨题→拆维度/候选→按需用 `subagent`/`send_message`/`list_agents`/`interrupt_agent`/`wait_agent` 编排→汇总/缺口/反方→迭代到质量足够→主 agent 一次性梳理最终回答）；子代理会话注入 `NOVEL_SUBAGENT_GUIDANCE`（专注调查、先搜后读、返回章节/行号证据）。harness 子代理创建时继承父会话 `header.metadata`，因此书友子代理自动继承 `bookId` 并使用绑定书工具；`create_novel_domain(..., orchestration_enabled=settings.subagents_enabled)` 在关闭子代理时不注入编排指引。编排指引不设回答字数/轮次/子代理数量等硬性上限，是否继续由主 agent 按边际收益与质量闸门判断；本地子代理并发/深度仍由 `HARNESS_SUBAGENT_*` 资源护栏控制。

## 9. 新增数字的准入规则（S1–S8）

任何限制/默认值必须归入以下一类，并在代码、测试、本文登记：

1. **推导值**：由模型能力或预算公式得出（如 T/R/S/P/E），禁止另写常数。
2. **可配置策略默认值**：有 env/构造参数、校验、文档（如 headroom、SSE、body、title、max_parallel）。
3. **协议/安全常量**：由 HTTP/SSE/JSON-RPC/文件格式决定（如状态码、`1 MiB` 帧/响应体、`4096` 诊断字节、`128` session id、`24` 字符证据锚点）。
4. **provider 策略默认值**：超时/重试/熔断/退避，集中登记，可被 provider 配置覆盖。
5. **本地编排与指令默认值**：instructions 字节上限（`local/instructions.py`）、jobs/subagent 本地并发/深度（`local/config.py`）与模块内部保留/等待/控制超时常量（`harness/jobs`、`harness/subagent`）；本地装配的这些值可配置且启动校验，禁止被当作多用户配额宣传。`DEFAULT_SHUTDOWN_GRACE_S=5.0`（`local/config.py`，uvicorn 有界 graceful shutdown）；novel 元数据长度 `MAX_TITLE_CHARS=200` / `MAX_AUTHOR_CHARS=120` 与上传 `32 MiB` 限额登记在 `novel/store.py`/`novel_app/http.py` 并在本文与测试中覆盖。
6. **纯 UX/IO 常量**：如文本域输入框最大高度 220px、传输读块 8192B、前端历史窗口 200 条、贴底阈值 96px、事件刷新合流 60ms、SSE 重连 1s→8s，需在 `frontend/src/lib/constants.ts` 或代码中可追踪，不参与模型/压缩决策。

新增数字还必须：在 `standards.py` 或 `local/config.py` 命名；在读取时校验有限性/范围；加边界测试；在 `README.md` 或本文说明用途；不得用“够用/差不多”作为理由。

## 10. 数字迁移对照（旧 → 标准）

| 旧值/位置 | 旧问题 | 现在 |
|---|---|---|
| `summary_max_tokens=2048`（compaction/types, summarizer, local/config） | 拍脑袋、低于常见模型输出上限 | 默认 `None` → `O_eff`；`HARNESS_COMPACT_SUMMARY_MAX_TOKENS` 可显式覆盖 |
| `headroom=65536`（local/config） | 对 128k 窗口过重、无推导 | 默认 `0`；`HARNESS_COMPACT_HEADROOM_TOKENS` |
| pruner `8192/4096/1024` 字符 | 与 token/模型脱节 | token 预算 `P` + head/tail 比例 |
| evidence `2400/1200/600/300`、`240/320` | 固定字符数，与摘要上限无关 | `E = max(128, base*0.25)`、收缩因子、10%/12.5% 条目份额；直调 fallback 600 tokens |
| `75%` 前端上下文警告 | 与真实 `T` 不一致 | 使用 `compactThresholdTokens` |
| 标题 `28`（旧 `projection`，模块已移除；历史） | 与本地标题不一致 | `TITLE_MAX_CHARS=80`，同一 `normalise_title`，压缩后不丢 |
| `128000/8192` 端点默认 | 不填就假装模型能力 | 能力必填、启动 fail-fast；`W_eff/O_eff/usable/M/T/R/S/P` 推导 |
| `HARNESS_FALLBACK_*` 半配置忽略 | 静默无备用 | 半配置报错；headers 支持；有效包络 |
| SSE 无界队列、无 seq | 慢客户端/重连重复 | 有界队列 1024、`seq`、`streamSeq` + `eventCount=P` 双水位、前端 `streamSeq`/`viewSeq` 刷新守卫、snapshot 重置、overflow 错误、heartbeat/poll |
| `4 chars/token` 估算中文 | 低估 CJK 约 4 倍 | `TokenPolicy` 宽字符 1 char/token |
| `AUTH/QUOTA` 默认 fallback | 可能把终态错误转到备用路由 | 默认只回退瞬态错误 |
| `compat`/`catalog`/`AgentBudgetExceeded` | 测试专用/未使用死代码 | 删除；对应测试同步清理 |
| `HARNESS_JOB_GLOBAL_LIMIT` / `HARNESS_MAX_ACTIVE_SUBAGENTS` | 曾只作用于可选模块、本地不生效 | 本地生效并经 `LocalSettings` 校验；新增 `HARNESS_JOB_MAX_CONCURRENT_PER_OWNER`、`HARNESS_SUBAGENT_MAX_ACTIVE`、`HARNESS_SUBAGENT_MAX_DEPTH` |
| 无 instructions 加载 | prompt 只有 system/untrusted/domain | 启动加载 `HARNESS_INSTRUCTIONS_FILES`（空=自动 cwd `AGENTS.md`，`off` 禁用），`MAX_BYTES=65536`，fail-fast，`local-instructions` section，health 只报元数据 |
| 网页无审批/工具视图/统计 | 非只读工具只能注入 provider；视图未消费 presentation/usage/熔断 | 默认网页审批 broker + API + SSE + 审批区；工具卡片消费 `callView/resultView/meta/...`；运行状态 Inspector 展示 usage/熔断/指令/子代理/任务 |
| 手写 `web/app.js` + `styles.css` 的轻量 DOM UI | 无组件/类型/测试/主题/移动端/a11y 工程保障；易累积滚动、IME、XSS 与响应式缺陷 | `frontend/` React 19 + TypeScript + Vite + Tailwind + Radix；语义 token/双主题、纯 reducer + SSE 控制器、安全 Markdown、Vitest + Playwright + axe、构建产物提交并校验、wheel 打包 |
| jobs/subagent 未接入 | 可选模块孤岛 | 本地注册工具、视图、HTTP/UI、事件刷新、会话侧只读记录与生命周期清理 |
| 流式半成品不重放 | 崩溃后只存日志，repair 后视图看不到 | `interruptedDraft`（硬崩溃）与 `interrupted` 消息（取消/关闭）标记并在 UI 以“已中断的回复（未完成）”重放 |

## 11. 验证与测试

```bash
python -m pytest tests -q
ruff check src/bookfriend tests
python -m compileall -q src tests

cd frontend
pnpm lint
pnpm typecheck
pnpm test
pnpm format:check
pnpm build
pnpm e2e
```

当前套件共 **145 个 Python 测试**（`tests/`，24 个 `test_*.py` + support/conftest；7,800 非空 LOC；D2 上限 ≤145 例/≤24 文件/≤7,800 LOC，例数与 LOC 均触顶）与 **86 个前端 Vitest（18 文件；3,981 非空测试 LOC 含 support；D2 上限 ≤86/≤18/≤4,000）+ 8 个 Playwright E2E（5 spec；1,043 非空 LOC 含 fixture/helpers/teardown；D2 上限 ≤8/≤5/≤1,100）**，全部使用 scripted/fake LLM、本机回环假 provider 或前端 fixture server 的脚本化模型；真实 uvicorn SSE 测试不访问外网、不调用真实付费 API。旧全量套件（历史 684 Python / 67 Vitest / 13 E2E）已淘汰，旧 oracle 仅作归档参考（不计入当前门禁）。新增标准时至少包含：默认值/公式、非法配置 fail-fast、边界行为、HTTP/SSE/恢复集成测试各一条；修改压缩/工具/恢复/安全行为时优先跑对应测试文件，再跑全量。当前测试映射：`test_standards_config.py`（标准/配置/计量）、`test_session_events_repair.py`（事件/修复）、`test_local_sessions_recovery.py`（恢复/标题/列表 needsResume/摘要索引）、`test_local_view_model.py`（视图字段/`eventCount`/`streamSeq`）、`test_local_http_sse.py`（真实 uvicorn SSE/审批/重连/水位）、`test_local_security.py`（Host/Origin/跨站/静态资源/仅 `/` 顶层导航/文档关闭）、`test_local_web_ui.py`（构建产物/契约标记）、`test_local_errors_parity.py`（错误映射）、`test_local_features.py`（SessionPolicy/LocalFeature 装配 fail-fast/单库共享/D3 兼容/统一信封/SSE 程序化与信号关停/删除竞态/子会话监听）、`test_harness_fixes.py`（B1–B5 回归；B1 跨重启 claim 丢弃、B2 closing 窗口、contextTokens pending 口径；B3/B4 由 `test_token_meter_and_circuit_probe_regressions` 合并覆盖）、`test_llm_resilience.py`、`test_tools_approval_budget.py`、`test_agent_lifecycle.py`、`test_compaction_invariants.py`、`test_local_orchestration.py`、`test_harness_boundaries.py`、`test_architecture_boundaries.py`、`test_novel_data_safety.py`（坏书/读写锁并发与跨进程探针/并发 import 与 list/remove/cleanup/损坏章节/参数/清洗/原子清理/规则使用清理/锁错误/正文章节预校验）、`test_novel_rules.py`/`test_novel_import.py`/`test_novel_cli.py`（书友 M1 详细正则/卷与前置/规则/CLI）、`test_novel_service.py`/`test_novel_api.py`/`test_novel_modes.py`（`NovelLibrary`/HTTP API/常规调研模式与工具面/上传限额/删除隔离/架构守卫）。前端：`frontend/tests/`（18 文件/86 例）覆盖流协议/reducer/共享 API 核心/Markdown 安全/工具卡/审批区/Composer/Sidebar/Topbar/Inspector/Thread/AppFlows，含 3s 回退/导航 epoch/活动行点击/发送中草稿保护、205 窗口、实时思考过程、novel lib/api/`useNovelImport`/Bookshelf（含移除小说）/NovelApp 旧会话、书库失败深链与 radiogroup；`frontend/e2e/`（5 spec/8 条）覆盖模式切换/持久化、工具准备进度、书内审批/中断/发送失败与思考过程、浅深主题/长标题/移动端/12 次 axe、书架自定义格式规则/移除小说/axe、旧会话只读/删除与有书深链、research 选择器与 Inspector 子代理 axe。真实模型有界验证（2026-12-20 与 2026-12-22）与历史验收、旧 oracle 归档与未覆盖边界见 [harness-verification.md](harness-verification.md)；前端工程说明见 [frontend/README.md](../frontend/README.md)。

## 12. 已知边界

- 子代理记录对话框是打开时拉取的只读快照；不提供子会话直接输入/继续，也不对子代理内部流式直播（完成通知与里程碑刷新父视图）。
- instructions 仅在启动时加载，运行中修改文件需重启本地服务；显式配置缺失/非法启动失败，自动发现的 `AGENTS.md` 缺失则跳过。
- 列表/视图缓存为进程内缓存；会话列表摘要另持久化到 `<data_dir>/session-index/`（按文件签名失效），重启后已索引会话列表不读事件，legacy/未命中/坏索引仍首次磁盘扫描并重建索引；`repair_all_open_turns` 启动期仍扫描未闭合 turn；损坏文件被跳过并 warning，不提供自动修复损坏 JSONL 的能力。
- 真实联网模型：2026-12-20 P4 做过有界验证（mimo/deepseek Chat Completions 各一次 + 主路由传输失败自动回退一次；见验证文档 §3），P5 另做 2 次真实 MiMo 思考过程显示验证；**2026-12-22 最终收口轮用最终树/最终构建复验**：书内聊天主路由 `mimo-v2.6-flash` 2.05s、回退路由 `deepseek-flash` 1.01s、主路由传输失败自动回退 29.20s（熔断仍 closed、failures=1），0 console/page error（见验证文档 §2.12/§3）。真实工具/审批、压缩、主路由 429/5xx/timeout/流中断/熔断恢复/多次切换、Anthropic Messages/OpenAI Responses 仍未做真实联网验证（无对应凭据/未重跑）。早期完整真实 MiMo/DeepSeek + Chrome 验收记录与偶发失败观察见 [harness-verification.md](harness-verification.md)（附录 A 为历史）。
- 声明窗口 `W_eff`/阈值 `T` 驱动压缩，不是本地发送前的硬性长度拦截：压缩只能压已有历史；单条消息本身超过窗口时不会自动截断/裁剪，provider 拒绝则报 `CONTEXT_WINDOW_EXCEEDED`。`max_steps` 到点硬停（`turn/end=aborted`），`max-tokens` 保留部分 assistant 消息并结束该 turn，均不自动续写。
- snapshot 是全量历史视图，无分页；10k/50k 事件基线约 0.93/4.70 MiB 首帧、首读约 0.42/1.98s（历史本机观测；旧规模测试已淘汰，未作为当前门禁复测）。事件继续增长时连接/重算成本线性上升，长文本 domain 应通过压缩与工具输出落盘控制规模。
- 本地不内置后台任务生产者；`jobs` 的生产者需由 domain/上层通过 `runtime.jobs.start` 接入。
- 前端边界：无会话重命名 API；快照全量无分页（前端仅 200 条窗口挂载）；子代理只读快照、无实时直播；job 完整输出/退出码无读取接口；实时 `reasoning` 在生成中显示于展开的思考过程（可手动收起，回答开始/完成自动折叠；最终消息默认折叠；重连/刷新快照不重放实时 reasoning，无全局“始终不自动展开”偏好）；Markdown 远程图片只渲染为链接；SSE 断开期间禁止发送，但断线窗口内服务端快速错误帧不会在重连快照中重放；仅中文；单包约 892.7 KB（gzip ~271 KB）。详见 [frontend/README.md](../frontend/README.md) 的已知边界。
- 书友域（`src/bookfriend/novel/` + `novel_app/` + `frontend/src/features/novel/`）已做 TXT 导入、详细正则章节、全局规则库/用户补格式、章节存储读取/CLI、网页书架/上传/格式兜底/规则/移除小说/单本对话（常规/调研）与 4 个 Agent 工具；`/api/novel/import` 32 MiB 上传上限，其他端点仍 8 MiB；无固定字数/行数读取截断；坏书容错/删除、规则读写锁与数据目录锁（`import_bytes`/`save_user_rules`/`remove_rule`/`load_user_rules`/`cleanup_library`/`list_books`/`remove_book`/`save_book`/`load_book`/`read`/`search`）已落地；读锁已升级为共享读/独占写（读读可并发、写等待读者；`list_books` 因 artifact 清理仍持写锁），锁创建/加锁 IO 失败统一为 `STORAGE_ERROR`（不再裸 500），`remove_rule` 清理书籍历史 `rulesUsed`、规则临时文件随 cleanup 清理，`validate_book` 在绑定 bookId 时预校验正文章节；`load_book` 200 章约 86–100ms、全量 `search` 约 200–250ms（历史本机探针，锁本身开销可忽略；最终收口轮未复测）。坏章 `BOOK_CORRUPT`、工具参数 `INVALID_ARGS`、元数据清洗与原子清理已落地；`/api/novel/*` 未知路径/方法 404/405 用统一信封（`NOT_FOUND`/`METHOD_NOT_ALLOWED`，已登记 `ERROR_CATALOG`，405 保留 `Allow`）；metadata 冲突按 JSON 类型严格比较；Origin 带 path/query/fragment/userinfo 拒绝。当前 E2E 8 条/5 spec 在 Chrome/Firefox/WebKit 各通过，已恢复书内审批/中断/发送失败与思考过程、浅深主题/长标题/移动端/18 次 axe、移除小说 UI、旧会话只读/移除确认框/Inspector 子代理页签/research 模式选择器 axe；通用层产品文案已移出。引用/证据体系留待后续。
