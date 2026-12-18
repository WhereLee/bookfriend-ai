# Harness 指南

作用域：`src/bookfriend/harness/`。这是通用 Agent 运行时内核；本地单用户装配在 `../local/`。harness 不得导入 `local`、旧 app/domain/quota 或任何业务层。

## 模块

- `agent/`：`AgentLoop` / `Agent` / `AgentHandle`、inbox、消息转换、prompt 装配、流式阶段、工具 step、取消原因与错误。入口：`agent/loop.py`。
- `session/`：append-only `Session`、事件类型、JSONL 持久化、修复、surface、标题。
- `projection/`：基础投影、会话列表/活跃 turn/最新 turn 等投影与 registry。
- `llm/`：provider 适配器（OpenAI chat/responses、Anthropic messages）、运行时路由、重试/回退/熔断/取消/SSE/usage。
- `tools/`：工具注册、schema、pipeline、batch、approval、presentation。
- `compaction/`：压缩区域选择/校验、pruner、pairing、summarizer、engine；压缩是 durable 事件流的一部分。
- `context/`：system prompt、动态上下文、runtime 准入与组装。
- `domain/`：领域包注册与类型；具体领域在 harness 外。
- `jobs/`：后台任务注册、pump、ring、投影（本地装配已接入；仍不依赖 `local/`）。
- `subagent/`：子代理运行时、控制、注册表、投影（本地装配已接入；仍不依赖 `local/`）。
- `meter/`：token 估算与计量。
- `standards.py`：集中策略/默认值/公式常量（token、压缩、证据、工具输出、provider 自保、标题、session 诊断/ID 上限）。

## 不变量

- 会话事件只追加、seq 单调；投影是事件纯 fold，不依赖可变外部状态。
- 做长文本时，上下文靠压缩/裁剪治理，不是 token 预算；harness 没有单轮累计 token 预算、没有默认步数/工具次数/时间硬上限。`AgentOptions` 的 `max_steps`/`max_tool_calls`/`turn_time_budget_s` 都可选且默认 `None`。
- 保留运行时自保：LLM 请求/流超时、重试/回退/熔断、工具超时、取消、会话修复/恢复；这些与配额无关。
- `local/` 负责本地单用户装配与 HTTP/SSE；harness 不感知 `HARNESS_*` 服务配置（仅保留通用环境项：`HARNESS_STREAM_PROGRESS_MS`、`HARNESS_PROTOCOL`、`HARNESS_LLM_CIRCUIT_*`；`jobs`/`subagent` 模块直接使用时的回退 env 仍为 `HARNESS_JOB_GLOBAL_LIMIT`、`HARNESS_MAX_ACTIVE_SUBAGENTS`，本地装配由 `LocalSettings` 校验后显式传参，不依赖模块静默回退）。
- 新增/修改限制数字时先在 `standards.py` 或 `local/config.py` 登记来源与校验，并更新 `docs/harness-standards.md` 与测试；不要写未登记的模型窗口/压缩/工具输出/队列魔数。
- 该目录代码保持无注释/docstring；靠命名、类型和测试理解行为，不要堆解释性注释。
- 不引入插件市场/Cordis/IDE/桌面/沙箱执行/技能市场等多用户产品层；长文本 domain 通过 `domain`/`tools` 在外部扩展。

## 测试定位

- 会话/事件/投影/修复：`tests/test_harness_v1_01_*.py`、`tests/test_harness_v1_10b_events.py`
- LLM：`tests/test_harness_v1_02a_*.py`、`test_harness_v1_02b_*.py`、`test_llm_*.py`
- 工具：`tests/test_harness_v1_03_*.py`
- Agent：`tests/test_harness_v1_04_*.py`、`test_harness_v1_05_*.py`
- 上下文/压缩：`tests/test_context_*.py`、`tests/test_compaction_*.py`
- 任务/子代理：`tests/test_harness_v1_08a_*.py`、`test_harness_v1_09a_*.py`
- 本地装配：`tests/test_local_*.py`（真实本机 HTTP 故障矩阵 `tests/test_local_http_provider.py`；10k 事件规模预算 `tests/test_local_scale.py`）
- 边界：`tests/test_harness_boundaries.py`

常用命令：`python -m pytest tests -q && ruff check src/bookfriend tests`
