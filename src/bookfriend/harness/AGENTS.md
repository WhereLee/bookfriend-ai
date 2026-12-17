# Harness 指南

作用域：`src/bookfriend/harness/`。这是通用 Agent 运行时内核；本地单用户装配在 `../local/`。harness 不得导入 `local`、旧 app/domain/quota 或任何业务层。

## 模块

- `agent/`：`AgentLoop` / `Agent` / `AgentHandle`、inbox、消息转换、prompt 装配、流式阶段、工具 step、取消原因与错误。入口：`agent/loop.py`。
- `session/`：append-only `Session`、事件类型、JSONL 持久化、修复、surface、catalog。
- `projection/`：基础投影、会话列表/活跃 turn/最新 turn 等投影与 registry。
- `llm/`：provider 适配器（OpenAI chat/responses、Anthropic messages）、运行时路由、重试/回退/熔断/取消/SSE/usage。
- `tools/`：工具注册、schema、pipeline、batch、approval、presentation。
- `compaction/`：压缩区域选择/校验、pruner、pairing、summarizer、engine；压缩是 durable 事件流的一部分。
- `context/`：system prompt、动态上下文、runtime 准入与组装。
- `domain/`：领域包注册与类型；具体领域在 harness 外。
- `jobs/`：后台任务注册、pump、ring、投影（可选）。
- `subagent/`：子代理运行时、控制、注册表、投影（可选）。
- `meter/`：token 估算与计量。

## 不变量

- 会话事件只追加、seq 单调；投影是事件纯 fold，不依赖可变外部状态。
- 做长文本时，上下文靠压缩/裁剪治理，不是 token 预算；harness 没有单轮累计 token 预算、没有默认步数/工具次数/时间硬上限。`AgentOptions` 的 `max_steps`/`max_tool_calls`/`turn_time_budget_s` 都可选且默认 `None`。
- 保留运行时自保：LLM 请求/流超时、重试/回退/熔断、工具超时、取消、会话修复/恢复；这些与配额无关。
- `local/` 负责本地单用户装配与 HTTP/SSE；harness 不感知 `HARNESS_*` 服务配置（仅可选通用环境项：`HARNESS_STREAM_PROGRESS_MS`、`HARNESS_PROTOCOL`、`HARNESS_LLM_CIRCUIT_*`、`HARNESS_JOB_GLOBAL_LIMIT`、`HARNESS_MAX_ACTIVE_SUBAGENTS`）。
- 该目录代码保持无注释/docstring；靠命名、类型和测试理解行为，不要堆解释性注释。
- 不引入插件市场/Cordis/IDE/桌面/沙箱执行/技能市场等多用户产品层；长文本 domain 通过 `domain`/`tools` 在外部扩展。

## 测试定位

- 会话/事件/投影/修复：`tests/test_harness_v1_01_*.py`、`tests/test_harness_v1_10b_events.py`
- LLM：`tests/test_harness_v1_02a_*.py`、`test_harness_v1_02b_*.py`、`test_llm_*.py`
- 工具：`tests/test_harness_v1_03_*.py`
- Agent：`tests/test_harness_v1_04_*.py`、`test_harness_v1_05_*.py`
- 上下文/压缩：`tests/test_context_*.py`、`tests/test_compaction_*.py`
- 任务/子代理：`tests/test_harness_v1_08a_*.py`、`test_harness_v1_09a_*.py`
- 本地装配：`tests/test_local_*.py`
- 边界：`tests/test_harness_boundaries.py`

常用命令：`python -m pytest tests -q && ruff check src/bookfriend tests`
