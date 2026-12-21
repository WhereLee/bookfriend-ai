# Harness 指南

作用域：`src/bookfriend/harness/`。这是通用 Agent 运行时内核；本地单用户装配在 `../local/`。harness 不得导入 `local`、旧 app/domain/quota 或任何业务层。

## 模块

- `agent/`：`AgentLoop` / `Agent` / `AgentHandle`、inbox、消息转换、prompt 装配、流式阶段、工具 step、取消原因与错误。入口：`agent/loop.py`。
- `session/`：append-only `Session`、事件类型、JSONL 持久化、修复、`surface`、标题；读模型走 `SessionSurface`、`views.py` 纯函数派生视图与 `payloads.py` 事件载荷构造。
- `llm/`：provider 适配器（OpenAI chat/responses、Anthropic messages）、运行时路由、重试/回退/熔断/取消/SSE/usage；attempt 预算/许可计划（`attempt_plan.py`）、attempt 执行辅助（`attempts.py`）与 HTTP/SSE 传输 helper（`transport.py`、`adapters/http_stream.py`）。
- `tools/`：工具注册、schema、pipeline、batch、approval、presentation。
- `compaction/`：压缩区域选择/校验、pruner、pairing、summarizer、engine；压缩是 durable 事件流的一部分。
- `context/`：system prompt、动态上下文、runtime 准入与组装。
- `domain/`：领域包注册与类型；具体领域在 harness 外。
- `jobs/`：后台任务注册、pump、ring（本地装配已接入；仍不依赖 `local/`）。
- `subagent/`：子代理运行时、控制、注册表（本地装配已接入；仍不依赖 `local/`）。
- `meter/`：token 估算与计量。
- `standards.py`：集中策略/默认值/公式常量（token、压缩、证据、工具输出、provider 自保、标题、session 诊断/ID 上限）。

## 不变量

- 会话事件只追加、seq 单调；surface 与派生视图是事件纯 fold，不依赖可变外部状态。
- 做长文本时，上下文靠压缩/裁剪治理，不是 token 预算；harness 没有单轮累计 token 预算、没有默认步数/工具次数/时间硬上限。`AgentOptions` 的 `max_steps`/`max_tool_calls`/`turn_time_budget_s` 都可选且默认 `None`。
- 保留运行时自保：LLM 请求/流超时、重试/回退/熔断、工具超时、取消、会话修复/恢复；这些与配额无关。
- `local/` 负责本地单用户装配与 HTTP/SSE；harness 不感知 `HARNESS_*` 服务配置（仅保留通用环境项：`HARNESS_STREAM_PROGRESS_MS`、`HARNESS_PROTOCOL`、`HARNESS_LLM_CIRCUIT_*`；`jobs`/`subagent` 模块直接使用时的回退 env 仍为 `HARNESS_JOB_GLOBAL_LIMIT`、`HARNESS_MAX_ACTIVE_SUBAGENTS`，本地装配由 `LocalSettings` 校验后显式传参，不依赖模块静默回退）。
- 新增/修改限制数字时先在 `standards.py` 或 `local/config.py` 登记来源与校验，并更新 `docs/harness-standards.md` 与测试；不要写未登记的模型窗口/压缩/工具输出/队列魔数。
- 该目录代码保持无注释/docstring；靠命名、类型和测试理解行为，不要堆解释性注释。
- 不引入插件市场/Cordis/IDE/桌面/沙箱执行/技能市场等多用户产品层；长文本 domain 通过 `domain`/`tools` 在外部扩展。

## 测试定位

- 会话/事件/修复/恢复/读模型：`tests/test_session_events_repair.py`、`tests/test_local_sessions_recovery.py`、`tests/test_local_view_model.py`（`eventCount`/`streamSeq`/视图字段）
- LLM 韧性/错误/attempt：`tests/test_llm_resilience.py`、`tests/test_local_errors_parity.py`
- B1–B5 harness 修复：`tests/test_harness_fixes.py`（pre-step reject、subagent interrupt 队列、TokenMeter anchor、circuit probe、tool cancel/prune/ring/interruptedDraft）
- 工具/审批/输出预算：`tests/test_tools_approval_budget.py`
- Agent 生命周期：`tests/test_agent_lifecycle.py`
- 压缩/上下文不变量：`tests/test_compaction_invariants.py`（上下文/压缩生效值与标准另见 `tests/test_standards_config.py`、`tests/test_local_view_model.py`）
- 本地编排（jobs/subagent）：`tests/test_local_orchestration.py`
- 本地装配与 HTTP/SSE/安全：`tests/test_local_http_sse.py`、`tests/test_local_security.py`、`tests/test_local_web_ui.py`、`tests/test_local_features.py`
- 书友数据/API/模式：`tests/test_novel_data_safety.py`、`tests/test_novel_service.py`、`tests/test_novel_api.py`、`tests/test_novel_modes.py`、`tests/test_novel_{import,rules,cli}.py`
- 标准/配置/边界：`tests/test_standards_config.py`、`tests/test_harness_boundaries.py`、`tests/test_architecture_boundaries.py`

当前共 24 个 `test_*.py` / 143 例（tests 全部 `.py` 含 support/conftest 7,775 非空 LOC；D2 预算 ≤145/≤24/≤7,800）。`test_harness_fixes.py` 含 B1–B5 回归（低风险轮新增 B1 改写+abort、B2 cancel/watcher、contextTokens 3 例；B3/B4 合并于 `test_token_meter_and_circuit_probe_regressions`）。常用命令：`python -m pytest tests -q && ruff check src/bookfriend tests && python -m compileall -q src tests`
