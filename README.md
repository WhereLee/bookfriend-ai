# Local Harness

`bookfriend-ai` 的 `feat/local-single-user` 分支：**本地单用户通用 Agent harness + 本地网页前端**。

它不再依赖 Java 平台、配额/网关、原来的 `bookfriend-web` 前端，也不做多用户并发、配额或计费；小说处理与书库/知识库/档案等业务层已从本分支移除，先只保留通用 harness 内核和本地运行壳。

> 这是独立实验分支。`main`、`bookfriend-platform`、`bookfriend-web` 和生产环境都不随本分支变化。

## 快速开始

要求 Python >= 3.10（本地验证过 3.13）。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# 编辑 .env：至少填写模型凭证和模型/窗口配置
bookfriend --host 127.0.0.1 --port 8000
# 或：PYTHONPATH=src python -m bookfriend --host 127.0.0.1 --port 8000
```

浏览器打开 <http://127.0.0.1:8000>。默认只监听 `127.0.0.1`；这是本地单用户程序，**不要直接暴露到公网**。

健康检查：`GET /api/health`。没有配置模型 key 时服务仍可启动，页面会提示配置模型，消息提交返回 503。

## 这个分支是什么

- **本地单用户**：一个进程、一份本地数据目录、一台机器的一个用户；没有账号、JWT、租户、归属、网关签名、quota、计费、套餐，也没有每用户/全局并发额度。
- **网页当前端**：FastAPI 提供本地会话/消息/SSE 接口，并提供独立的轻量网页 UI；不复用旧前端代码或旧 `V1-06` 契约。
- **通用 harness 在内核**：会话/事件、Agent 循环、LLM/provider、工具管线、上下文压缩、token 计量；小说/书库等业务已移除。
- **独立于 Java/旧前端**：不读取 Java 配额接口，不依赖旧前端 fixture，不修改或部署旧系统。

## 目录

| 路径 | 职责 |
|---|---|
| `src/bookfriend/harness/` | 通用 harness：`agent`（turn/step/attempt、inbox、取消、重试）、`session`（append-only 事件、JSONL、恢复）、`projection`、`llm`（适配器、流式、工具调用、usage、重试/回退、熔断）、`tools`（registry/schema/pipeline/审批/批次）、`compaction`（压缩/裁剪/摘要）、`context`（system prompt/动态上下文）、`meter`（token 估算）、`domain`（领域扩展接口）、`jobs` / `subagent`（可选编排） |
| `src/bookfriend/local/` | 本地运行壳：`config.py`（环境配置）、`runtime.py`（单用户本地运行时）、`server.py`（HTTP/SSE）、`web/`（独立本地网页前端） |
| `tests/` | 通用 harness 测试 + 本地运行时/接口测试 |
| `.env.example` | 本地模型/服务/压缩配置 |

`harness/` 不导入 `local/` 或任何业务层；没有 novel 目录、书库/知识库/档案、quota、gateway、Java 契约或旧前端联动。

## 本地运行模型

- 会话事件以 append-only JSONL 存在 `<HARNESS_DATA_DIR>/sessions/`，重启后从磁盘恢复；会话读取/投影是事件纯 fold。
- 模型调用通过 `LlmRuntime` 适配器；默认 OpenAI-compatible `chat_completions`，也支持 `responses` 与 `anthropic_messages`。provider 配置只有薄适配层，不内置厂商目录。
- 上下文超过阈值时自动压缩；也可以调用 `POST /api/sessions/{id}/compact` 手动触发。压缩是上下文治理，**不是花费限制**。
- token/usage 计量用于本机展示与诊断；没有 24M 或其他单轮累计 token 预算，没有配额扣费。
- 步数/工具次数/单轮时间都是可选上层配置，默认关闭（`AgentOptions.max_steps=None`、`max_tool_calls=None`、`turn_time_budget_s=None`）；需要可在 `.env` 显式开启，不应写死成通用内核规则。
- LLM 请求/流超时、重试、熔断、工具超时、取消属于运行时自保，默认保留；它们不是 quota。
- 本地单用户下不设计并发队列、每用户准入或连接上限；同一会话的 turn 由 harness 自身串行执行。

### 本地 API（供网页前端）

- `GET /api/health`：服务/模型配置状态。
- `GET /api/sessions`、`POST /api/sessions`、`GET/DELETE /api/sessions/{id}`。
- `POST /api/sessions/{id}/messages`：提交用户消息（后台运行 turn，202 返回）。
- `POST /api/sessions/{id}/cancel`、`POST /api/sessions/{id}/compact`。
- `GET /api/sessions/{id}/events`：SSE；先发 `snapshot`，随后推送事件/live delta/状态/错误。

## 长文本边界：五百万字以内

“长文本”按**五百万字以内**考虑：约数百万 token，通常超过单个模型上下文窗口，也超过“一次 prompt 塞进去”的范围。它要求的是**可恢复的多轮/多步工作流**，而不是一个更大的单次请求：

- 会话/事件必须持久化、可恢复；浏览器断开/服务重启不丢进展。
- 上下文靠压缩、裁剪和工具按需读取来治理；不假设全文进一个 context。
- 工具结果/证据需要有来源和范围；具体文档读取、切块、检索、引用属于后续长文本 domain/tools，不放进通用内核。
- 需要时用 `jobs`/`subagent` 做分块处理或并行子任务，但它们是可选编排，不是默认内核。
- usage/context 计量用于本机观察压缩与成本，不做计费。

### 从 DSH / OpenCode / Codex 借鉴什么、排除什么

保留（对长文本有用）：

| 通用层 | 借鉴点 |
|---|---|
| Agent 循环 | turn/step/attempt、inbox/steer、取消、生命周期钩子、失败恢复 |
| 会话/事件 | append-only 事件、投影、JSONL 持久化、崩溃修复、会话恢复 |
| LLM/provider | 流式、工具调用、推理块、usage 归一、重试/回退/错误分类、超时/熔断 |
| 工具管线 | schema 校验、registry、并行、超时、审批/权限、结果归一与裁剪 |
| 上下文/压缩 | system/instructions、token 估算、压力压缩、溢出恢复、工具输出裁剪 |
| usage/诊断 | 按 attempt/turn 记录 provider usage，供本机展示/上报 |

明确排除（对长文本处理无用或属于产品层）：

- **编码/执行类**：shell/PTY、命令执行、sandbox/execpolicy、apply_patch/代码编辑、LSP、git/worktree、终端面板、code mode。长文本处理不靠执行任意代码。
- **IDE/桌面外壳**：TUI、桌面 Electron、IDE 插件、ACP/SDK/app-server 远程协议、浏览器/桌面自动化（CUA）、远程机器/工作区自动化。
- **插件/生态**：DSH 的 Cordis 插件运行时、插件市场/HMR/官方 bundle；WorkBuddy/Qoder 的 IDE/云/积分/套餐/账号/插件市场；Codex/OpenCode 的完整 provider 目录、connectors、skills 市场、遥测/统计。
- **产品功能**：语音/实时音视频/图片视频生成、日程/自动化、记忆/知识库产品、多人协作、账号登录、云同步、配额/计费/订单/退款。
- **多用户与配额**：用户并发/租户隔离/网关鉴权/内部签名/额度账本；本分支明确不做。

本分支先完成**通用内核 + 本地网页壳**；小说处理已移除。后续长文本能力（文本源接入、切块/检索、引用/证据、长文档工具）作为 domain/tools 增量添加，不重新污染 `harness/`。

## 配置

见 [.env.example](.env.example)。关键项：

- `HARNESS_PROVIDER` / `HARNESS_MODEL` / `HARNESS_BASE_URL` / `HARNESS_API_KEY` / `HARNESS_PROTOCOL`：主模型。
- `HARNESS_CONTEXT_WINDOW`、`HARNESS_MAX_OUTPUT_TOKENS`：必须与实际模型一致；压缩阈值由它们计算。
- `HARNESS_COMPACT_*`：压缩阈值/保留/摘要输出。
- `HARNESS_FALLBACK_*`：可选备用路由（provider/协议需与主路由不同）。
- `HARNESS_TURN_TIME_BUDGET_S`、`HARNESS_MAX_STEPS`、`HARNESS_MAX_TOOL_CALLS`：可选工程护栏，默认关闭。
- `HARNESS_DATA_DIR`、`HARNESS_HOST`、`HARNESS_PORT`：本地服务与数据。

不要提交 `.env`、密钥或 `data/`。

## 测试与检查

```bash
python -m pytest tests -q
ruff check src/bookfriend tests
python -m compileall -q src tests
```

当前测试为 scripted/fake LLM，不调用真实付费 API；不启动真实 LLM、不连接 Java 或旧前端。本机真实模型/浏览器 UI 需要在配置 `.env` 后手工验证。

## 后续

- 长文本 domain/tools：文本源、切块、检索、引用/证据、工具结果裁剪策略（在 `harness` 之外扩展）。
- 前端：在当前独立 web 壳上继续完善长文本阅读/引用视图。
- 可选编排：按需接入 `jobs`/`subagent` 做分块处理；不引入 DSH 式插件系统。
- 不恢复旧小说/Java/quota/多用户耦合；如未来要做多用户产品，另立分支和阶段设计。
