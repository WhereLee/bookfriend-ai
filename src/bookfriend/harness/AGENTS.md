# Bookfriend Harness 指南

作用域：`src/bookfriend/harness/`。这是生产 Agent 运行时，也是 `src/bookfriend/app/runtime.py` 和 `server.py` 的底层协议/执行引擎。上层装配看 `../app/runtime.py`，HTTP 装配看 `../app/routes.py` 和 `../server.py`。

## 模块边界

- `agent/`：`AgentLoop` / `Agent` / `AgentHandle`、inbox、消息转换、prompt 装配、流式阶段、工具 step、取消原因与错误。入口：`agent/loop.py`
- `session/`：append-only `Session`、事件类型与词汇、JSONL 持久化 (`jsonl.py`)、修复 (`repair.py`)、surface
- `projection/`：基础投影 `TranscriptProjection` (v2)、`SessionListProjection`、`ActiveTurnProjection`、`LatestTurnProjection`、`PendingAskProjection` 与 registry
- `api/`：对外协议与 HTTP/WS 控制面
  - `controller.py`：`HarnessSessionService`（会话注册/权限/快照/分页/订阅）
  - `protocol.py`：client/server frame 编解码与校验，`PROJECTION_KEYS`、`ERROR_CODES`
  - `mux.py`：`MuxConnection` 与每个订阅 stream 的状态
  - `stream.py`：`ProjectionStream`（open/accept/item 状态机）
  - `fastapi.py`：`/api/harness/sessions/{id}`、`/api/harness/sessions/{id}/pages`、`/api/remote.mux`
  - `contract.py`：契约投影/快照/patch/fixture 生成
  - `jobs.py`、`subagent.py`：jobs/subagent 控制面路由
- `llm/`：模型协议适配（`adapters/openai_chat.py`、`openai_responses.py`、`anthropic_messages.py`）、运行时路由、重试/回退/取消/SSE/usage
- `tools/`：工具注册、schema、pipeline、batch、approval、presentation
- `compaction/`：上下文压缩区域选择/校验、pruner、pairing、summarizer、engine；压缩是 durable 事件流的一部分
- `context/`：system prompt 基础段、runtime 准入与组装 (`admission.py`)
- `domain/`：领域包注册与类型；具体领域在 `../domains/`
- `jobs/`：后台任务注册、pump、ring、投影
- `subagent/`：子代理运行时、控制、注册表、投影
- `knowledge/`：知识任务/策略/probe 集成
- `meter/`：token 估算与计量

## 关键不变量

- 会话事件只追加、seq 单调；投影是事件的纯 fold，不能依赖可变外部状态。
- `api/protocol.py` 的帧格式、错误码、projection key/stateVersion 是对外契约；共享 fixture 位于 `tests/fixtures/V1-06-contract.json`。独立前端仓库 `bookfriend-web` 维护同版本合物；变更契约时同步更新并跑两端测试。
- 生产路径 `assistant/stream` 不落盘：`AgentLoop(persist_stream_events=False)` 通过 `live_stream_listener` 发瞬态 delta，mux 仅对 open 时声明 `live: true` 的 stream 发送 `live` 帧；旧客户端未声明时只收最终 `assistant/message`，不会收到未知帧。
- 修改 projection key、状态版本或错误码时，同时更新 Python contract/fixture 与集成方契约，并跑契约测试。
- 生产路径的提交/取消/模型切换/删除会话有锁和状态约束（见 `app/runtime.py`），改 harness 时不要破坏上层 `ProductionHarness` 的并发假设。
- 该目录代码已清除注释/docstring；靠命名、类型和测试理解行为，不要重新堆叠解释性注释。

## 测试定位

- 协议/API：`tests/test_api_contract.py`、`tests/test_api_client_stream.py`、`tests/test_api_controller.py`、`tests/test_api_fastapi.py`、`tests/test_api_mux.py`、`tests/test_api_reconnect.py`
- 会话/事件：`tests/test_harness_v1_01_*.py`
- LLM：`tests/test_harness_v1_02a_*.py`、`tests/test_harness_v1_02b_*.py`、`tests/test_llm_compat.py`
- 工具：`tests/test_harness_v1_03_*.py`
- Agent：`tests/test_harness_v1_04_*.py`
- 上下文/压缩：`tests/test_context_*.py`、`tests/test_compaction_*.py`
- 子代理/任务/知识/领域：`tests/test_harness_v1_08*.py`、`tests/test_harness_v1_09*.py`、`tests/test_harness_v1_10*.py`、`tests/test_harness_v1_11*.py`
- 常用命令：`python -m pytest tests/test_api_contract.py tests/test_api_mux.py tests/test_harness_v1_01_events.py -q`
