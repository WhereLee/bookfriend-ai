# Local Harness

`bookfriend-ai` 的 `feat/local-single-user` 分支：**本地单用户通用 Agent harness + 本地网页前端**。

它不再依赖 Java 平台、配额/网关、原来的 `bookfriend-web` 前端，也不做多用户并发、配额或计费；旧小说/书库/知识库/档案等业务层已移除，只保留通用 harness 内核和本地运行壳。新的“书友”长文本小说阅读/调研域在 `src/bookfriend/novel/` 增量实现（M1：章节处理/规则库/CLI；见 [设计概念](docs/设计概念.md) 与 [设计文档](docs/设计文档.md)），装配与前端 feature 分别在 `src/bookfriend/novel_app/`、`frontend/src/features/`（外部组合根 `src/bookfriend/composition.py`）。

> 工程标准（数字来源、公式、默认值、校验与测试）见 [docs/harness-standards.md](docs/harness-standards.md)；真实模型/浏览器验收与性能基线见 [docs/harness-verification.md](docs/harness-verification.md)。本文描述如何运行与边界，不再重复全部公式。
>
> 这是独立实验分支。`main`、`bookfriend-platform`、`bookfriend-web` 和生产环境都不随本分支变化。
>
> **2026-12-22 当前状态**：按 [解耦重构实施规范](docs/解耦重构实施规范.md) 完成 D0=B 解耦：`local` 只保留通用壳（`features.py`/`runtime.py`/`server.py`），novel 装配迁到 `novel_app`；当前网页前端是书友产品壳“书架 → 单本对话（常规/调研两模式）”，通用壳在 `frontend/src/features/workspace/`，书友编排在 `frontend/src/features/novel/NovelApp.tsx`；旧阅读器/overlay/`?view=novel` 不在当前树（[M2 设计](docs/M2-前端接入设计.md) 为历史）。无 `bookId` 的旧会话按 D1 只读可访问。审查证据见 [项目审查与解耦准备](docs/审查与解耦准备.md)。

## 快速开始

要求 Python >= 3.10（本地验证过 3.13）。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# 编辑 .env：填写模型凭证，并填写与实际模型一致的 HARNESS_CONTEXT_WINDOW 和 HARNESS_MAX_OUTPUT_TOKENS
bookfriend --host 127.0.0.1 --port 8000
# 或：PYTHONPATH=src python -m bookfriend --host 127.0.0.1 --port 8000
```

浏览器打开 <http://127.0.0.1:8000>。只允许绑定 loopback（`127.0.0.1` / `localhost` / `::1`）；`--host 0.0.0.0` 会启动失败。模型窗口/输出上限或压缩配置缺失、非法时启动失败（退出码 2），不会用隐藏默认值假装可用。默认入口 `bookfriend.composition:create_app` 显式组合 `local` 与 `novel_app` feature；默认 `local.server.create_app(features=())` 是无 novel 的通用 app，测试/嵌入注入 runtime 时必须显式绑定 feature，否则 fail-fast。

健康检查：`GET /api/health`。没有配置模型 key 时服务仍可启动，页面会提示配置模型，消息提交返回 503；但一旦提供了 key/base URL，就必须同时声明模型能力。

页面使用仓库中已提交的构建产物，**运行时不依赖 Node**。只有修改前端源码时才需要 Node >= 22.12 与 pnpm 11：

```bash
cd frontend
pnpm install
pnpm dev          # 开发服务器 http://127.0.0.1:5173，/api 代理到 127.0.0.1:8000
pnpm build        # 重新生成 ../src/bookfriend/local/web/（产物需与源码一起提交）
```

前端工程、交互、设计系统（含“去 AI 味”调研与取舍）、测试说明见 [frontend/README.md](frontend/README.md)。

## 这个分支是什么

- **本地单用户**：一个进程、一份本地数据目录、一台机器的一个用户；没有账号、JWT、租户、归属、网关签名、quota、计费、套餐，也没有每用户/全局并发额度。
- **网页前端工作台**：FastAPI 提供本地会话/消息/SSE 接口；前端是 `frontend/` 下的独立 React 19 + TypeScript + Vite + Tailwind CSS 4 工程，构建产物由 FastAPI 从 `/static` 托管；不复用旧前端代码或旧 `V1-06` 契约。
- **前端工程**：语义化 token/双主题、Radix 可访问原语、纯 reducer + SSE 控制器、Markdown 白名单安全渲染、Vitest 组件/逻辑测试、Playwright 真实浏览器 E2E 与 axe 扫描、CI 构建产物同步校验。
- **通用 harness 在内核**：会话/事件、Agent 循环、LLM/provider、工具管线、上下文压缩、token 计量、恢复与安全边界；旧小说/书库等业务已移除；书友域在 `src/bookfriend/novel/`（harness 外），通过 `src/bookfriend/novel_app/` 显式 feature 装配。
- **标准先行**：隐藏的模型窗口/压缩/工具输出/队列魔数改为显式配置、公式推导或协议常量；详见标准文档。

## 目录

| 路径 | 职责 |
|---|---|
| `src/bookfriend/harness/` | 通用 harness：`agent`（turn/step/attempt、inbox、取消、恢复）、`session`（append-only 事件、JSONL、修复、`surface`/`views` 读模型、`payloads` 事件载荷）、`llm`（适配器、流式、工具调用、usage、重试/回退/熔断、attempt 计划与 HTTP transport helper）、`tools`（registry/schema/pipeline/审批/批次/输出预算/presentation）、`compaction`（压缩/裁剪/摘要/证据/pinned brief）、`context`（system prompt/动态上下文）、`meter`（token 估算）、`standards.py`（集中策略）、`domain`、`jobs`/`subagent`（本地已接入的编排模块）；不导入 `local`/`novel`/`novel_app` |
| `src/bookfriend/local/` | 本地通用运行壳：`config.py`（校验与有效模型包络）、`features.py`（`SessionPolicy`/`LocalFeature` 接缝）、`runtime.py`（会话/Agent 生命周期/SSE 双水位/恢复/编排装配/删除竞态/needsResume）、`approval.py`、`instructions.py`、`server.py`（通用 HTTP/SSE/安全边界与 feature 装配校验）、`web/`（前端构建产物）；不导入 `bookfriend.novel`/`novel_app` |
| `src/bookfriend/novel/` | 书友长文本小说阅读/调研纯域（harness 外）：TXT 导入、详细正则章节识别、全局规则库、用户补格式反哺、章节存储/读取、坏书容错/规则锁/原子清理与 CLI；不使用固定字数片段保底/读取截断；只依赖 stdlib/novel |
| `src/bookfriend/novel_app/` | 书友显式 feature 装配：`mode.py`、`policy.py`、`domain.py`、`http.py`、`errors.py`、`feature.py`；`build_novel_feature` 只创建一次 `NovelLibrary` 并共享给 domain/router/policy；`local`/`harness`/`novel` 不反向导入 |
| `src/bookfriend/composition.py` | 生产组合根：`LocalSettings.from_env()` + `build_novel_feature(settings)` → `local.server.create_app`；`bookfriend` CLI 的 uvicorn factory |
| `frontend/` | 前端工程源码（React 19 + TypeScript 5.9 + Vite 8 + Tailwind CSS 4 + Radix UI + TanStack Query）；通用壳 `features/workspace/`，书友产品壳 `features/novel/NovelApp.tsx`；Vitest 86 例（18 文件）、Playwright E2E 8 条（5 spec：`interaction`、`novel-mode`、`quality`、`shell`、`tool-progress`）；**构建产物写入 `src/bookfriend/local/web/`** |
| `src/bookfriend/local/web/` | 提交进仓库的前端构建产物：`index.html`、`favicon.svg`、`assets/index-<hash>.js|css`；当前 `index-Dj3vS07y.js` / `index-B25fqabK.css`；不要手改，改 `frontend/` 后 `pnpm build` |
| `docs/harness-standards.md` | 标准、公式、默认值、数字迁移表、已知边界 |
| `docs/harness-verification.md` | 自动测试结果、真实模型/浏览器验收、性能基线与未覆盖边界 |
| `docs/screenshots/` | 历史真实 Chrome 验收截图（早期界面重做阶段；当前构建以源码与 E2E 为准） |
| `tests/` | 通用 harness 测试 + 本地运行时/接口/安全/SSE/恢复/编排测试 + 书友数据层/装配/模式/API 测试 + 架构边界测试（24 个 `test_*.py` + support/conftest；145 例 / 7,800 非空 LOC；D2 预算 ≤145 例/≤24 文件/≤7,800 LOC） |
| `.env.example` | 实际生效的本地配置示例 |

`harness/` 不导入 `local/`、`novel/`、`novel_app/`；`novel/` 只依赖 stdlib/novel；`local/` 不导入 novel/novel_app；`novel_app/` 是外层 feature，依赖 local/harness/novel 且不被反向导入；没有旧小说/书库/知识库/档案、quota、gateway、Java 契约或旧前端联动。

## 本地运行模型

- 会话事件以 append-only JSONL 存在 `<HARNESS_DATA_DIR>/sessions/`；重启时修复未闭合 turn，读取与视图派生是事件纯 fold（`SessionSurface` / `session/views.py`；不再有独立 `projection` 模块）。`LocalRuntime` 通过 `LocalFeature`/`SessionPolicy` 接缝装配 feature；`local` 本身不感知书友模式/字段。
- 创建会话：`POST /api/sessions` 接受推荐 `{"title":"...","metadata":{"bookId":"...","mode":"regular"}}`，兼容旧顶层 `{"title":"...","bookId":"...","mode":"..."}`（合并进 metadata；同键冲突且 JSON 值/类型不同返回 400 `INVALID_REQUEST`，如 `1` 与 `true`/`1.0`）；`SessionView`/`SessionSummary` 顶层字段由 feature policy 提供（书友为 `bookId`/`mode`，旧无 mode 会话按 `research`）。legacy 无 `bookId` 会话可访问但前端只读。
- 列表的 `needsResume` 对未加载会话从事件前缀推导（崩溃修复/优雅关闭排队输入），缓存按事件计数/更新时间失效；删除竞态有 `_deleting` 标记，`delete`/`get`/`submit`/`subscribe` 原子化并在关闭 handle 后 unlink；子代理会话监听在 settle/父删除/close 时释放。
- SSE 关停有界：CLI/fixture 使用 `DEFAULT_SHUTDOWN_GRACE_S=5.0` 的 uvicorn `timeout_graceful_shutdown` 兜底；`create_app` 暴露 `app.state.shutdown_event`，`LocalServer` 在 shutdown 等待连接前触发该事件；app lifespan 在主线程链式接管 `SIGINT`/`SIGTERM`，先置 shutdown 事件让 SSE 发出 `closed` 帧并退出，lifespan shutdown 再调用幂等 `runtime.close()`，runtime 关闭、subscriber 清空。程序化关停与信号关停均在无 timeout 自动测试覆盖；原生 `uvicorn ... --factory` 下仅程序化 `server.should_exit`（无信号、无 timeout）仍无应用钩子，需 `LocalServer`/显式触发事件或 timeout。`/docs`、`/redoc`、`/openapi.json` 关闭，跨站顶层导航豁免仅 `/`。
- 模型能力必须显式：`HARNESS_CONTEXT_WINDOW`、`HARNESS_MAX_OUTPUT_TOKENS`。主/备用路由都配置时取保守包络，压缩阈值、保留量、摘要上限、剪枝/证据/工具输出预算由标准公式推导（见标准文档第 2 节）。
- 上下文超过阈值时自动压缩；也可 `POST /api/sessions/{id}/compact` 手动触发。压缩是上下文治理，不是花费限制；摘要上限默认等于模型输出上限，不再写死 2048；headroom 默认 0，不再写死 65536。
- 摘要采用结构化暖前缀（system + 消息 + 工具 schema），超出预算时回退扁平 transcript；首个任务 brief 在不超过保留预算时 pinned；工具证据有派生预算；pending 输入在持久化前参与预压缩。
- 工具输出进入历史前受 token 预算约束；完整输出落盘到 `<HARNESS_DATA_DIR>/artifacts/`，事件记录 `truncated/originalTokens/omittedChars/spillPath`。工具声明 `read_only/idempotent/destructive/open_world/requires_approval`，默认仅只读工具与本地编排/控制工具无需审批；其余非只读工具在网页审批区（停靠 Composer 上方）等待“允许一次/拒绝”，未注入审批 provider 时 pipeline 侧 fail-closed。工具可通过 `present_call/present_result/presentation_meta` 提供 `callView/resultView/meta`，网页渲染为工具卡片（diff/read/search/terminal/web/generic）。
- 指令文件：启动时按 `HARNESS_INSTRUCTIONS_FILES` 加载到 system prompt 的 `local-instructions` section；为空自动发现工作目录 `AGENTS.md`（缺失跳过），`off` 禁用；显式文件缺失/非 UTF-8/超 `HARNESS_INSTRUCTIONS_MAX_BYTES` 启动失败；修改后需重启。
- 本地编排已接入：`jobs` 与 `subagent` 默认启用，模型可用 `subagent` 委派/控制子代理，用 `job_list/job_output/job_kill` 查看/终止后台任务；子代理会话隐藏在主列表，只读记录从父会话查看；后台任务由 domain/上层通过 `runtime.jobs.start` 或工具启动。
- 恢复是显式的：关闭/崩溃后，未完成或排队的输入显示为 `pendingInputs`/`needsResume`；`POST /resume` 继续；空闲且有 pending 时发送新消息返回 409 `PENDING_INPUTS`。运行中再发消息进入队列。流式增量持久化到事件文件；运行中重连用 snapshot 的 `liveText` 续接；取消/关闭产生的半成品以中断消息呈现，硬崩溃后的 `assistant/stream` 半成品经 repair 后由 `interruptedDraft` 重放，UI 标为“已中断的回复（未完成）”，不会冒充正常完成消息。
- 步数/工具次数/单轮时间都是可选上层配置，默认关闭（`AgentOptions.max_steps=None`、`max_tool_calls=None`、`turn_time_budget_s=None`）；需要时在 `.env` 显式开启。
- LLM 请求/流超时、重试、熔断、工具超时、取消属于运行时自保，默认保留；终端错误（AUTH/QUOTA/无效请求/内容拒绝/上下文溢出等）默认不自动回退到备用路由。
- token/usage 计量用于本机展示与诊断；会话视图 `usage` 汇总调用/token/缓存/推理，运行状态 Inspector 同时展示 provider 熔断快照与计数；没有 24M 或其他单轮累计 token 预算，没有配额扣费。
- 同一会话的 turn 由 harness 串行执行，允许 follow-up 排队；SSE 每订阅者有界队列是内存保护，不是用户并发准入。

### 本地 API（供网页前端）

- `GET /api/health`：模式、模型配置、路由能力、压缩生效值、instructions/circuit/approval/orchestration 摘要与本地策略；不返回数据目录、指令正文和密钥。
- `GET /api/sessions`、`POST /api/sessions`、`GET/DELETE /api/sessions/{id}`。
- `POST /api/sessions/{id}/messages`：提交用户消息（后台运行 turn，202 返回；运行中为排队）。
- `POST /api/sessions/{id}/cancel`：取消运行中 turn 或维护中的压缩。
- `POST /api/sessions/{id}/resume`：显式恢复 pending 输入。
- `POST /api/sessions/{id}/compact`：手动压缩；禁用 `409 COMPACTION_DISABLED`、忙碌 `409 AGENT_BUSY`、取消 `409 COMPACTION_CANCELLED`、摘要/模型失败 `502 COMPACTION_SUMMARY_FAILED`、持久化问题 `503`。
- `POST /api/sessions/{id}/approvals/{approval_id}`：`{"decision":"allow"|"reject"}`；非 pending 返回 `409 APPROVAL_NOT_PENDING`，非法 decision `400`；审批可经 `pendingApprovals` 重连恢复。
- `GET /api/sessions/{id}/subagents`、`GET /api/sessions/{id}/subagents/{child_id}`：父会话的子代理目录与只读对话记录；直接 `GET /api/sessions/{child_id}` 返回 `409 SUBAGENT_SESSION_READ_ONLY`。
- `GET /api/sessions/{id}/jobs`、`POST /api/sessions/{id}/jobs/{job_id}/kill`：查看/终止后台任务（`404 JOB_NOT_FOUND` / `403 JOB_FOREIGN_SESSION` / `409 JOBS_DISABLED`）。
- `GET /api/sessions/{id}/events`：SSE；`snapshot` 携带 `eventCount`（=P，已反映到 `messages`/`presentations`/`usage`/`interruptedDraft` 的事件前缀数；提交与发布之间的窗口可暂时小于 `session.seq`）与 `streamSeq`（全局一致水位）以及 `liveText`、`pendingApprovals`、`circuit`、`instructions`、`jobs`、`subagents` 等完整视图；之后只推送 `seq > snapshot.streamSeq` 的事件/live delta/状态/警告/错误/`approval`/`approval_resolved`/`job_event`/`subagent_event`/`closed`，慢订阅溢出发送 `SSE_OVERFLOW` 并断开重连。双水位语义：`eventCount=P` 定位一致的事件前缀，`streamSeq` 定位流帧不重不漏；前端 `threadReducer` 另以已应用帧水位 `streamSeq` 与最近采纳视图水位 `viewSeq` 做刷新守卫（旧刷新丢弃、领先视图抬升水位并采用其 `liveText`、本地帧领先时保留本地 live 文本）。
- 错误响应统一包含 `detail` 字符串和 `error: {code, message, retryable}`；`RequestValidationError` 返回 400 `INVALID_REQUEST`；`/api/novel/*` 同形（仅 `NEEDS_CHAPTER_FORMAT` 在 `error.prompt` 附提示）；HTTP 状态映射见标准文档第 6 节。

安全边界：服务只监听 loopback；校验 Host、Origin、`Sec-Fetch-Site`；请求体默认上限 8 MiB（`/api/novel/import` 单独 32 MiB override；冲突/非法 limit 启动 fail-fast）；跨站请求/非 loopback Host 被拒绝；默认文档/OpenAPI 关闭；顶层文档导航只豁免 `/`。浏览器打开 <http://127.0.0.1:8000>，不要通过反向代理暴露。

### 书友 API（本地小说，`/api/novel`）

- `POST /api/novel/import?filename=&title=&author=&encoding=&sample=…`：原始 TXT 字节为 body（非 multipart）；成功 `200 {"book":{…},"learnedRule":…}`；需要第一章标题写法时 `422 {"detail","error":{"code":"NEEDS_CHAPTER_FORMAT","message":…,"retryable":false,"prompt":…}}`（不建书/不写规则）；样例失败 `422 SAMPLE_INVALID/CHAPTER_FORMAT_FAILED`；坏编码 `422 ENCODING_ERROR`。**上传上限 32 MiB**（其余端点仍 8 MiB，`413 REQUEST_TOO_LARGE`）。
- `GET /api/novel/books`（损坏书跳过并在有错误时附 `errors` 诊断）、`GET /api/novel/books/{id}/chapters`、`GET /api/novel/books/{id}/chapters/{seq}?startLine=&endLine=`（默认整章；无固定字数/行数截断、无 `truncated`）、`GET /api/novel/rules`、`DELETE /api/novel/rules/{id}`（仅用户规则；内置 `400 BUILTIN_RULE`）、`DELETE /api/novel/books/{id}`（移除小说，含损坏目录）。
- 错误体 `{"detail","error":{"code","message","retryable","prompt"?}}`；422=需要格式/样例/编码/空文件，400=参数/行范围/内置规则，404=书/章/规则不存在，500=存储/规则/书损坏（`STORAGE_ERROR` retryable=true）；中文、不泄露数据目录。`novel_app` 与 `local.errors` 分离，novel 专属码表只存在于 `novel_app/errors.py`。

## 网页工作台（前端工程）

构建产物在 `src/bookfriend/local/web/`，源码在 `frontend/`；完整工程说明、设计系统与“去 AI 味”调研、借鉴来源与维护清单见 [frontend/README.md](frontend/README.md)。

- **界面基调**：中性石墨/纸白配色 + 单一低饱和蓝强调，默认深色/可切浅色。空状态只有短标题、说明和 3 条可点击任务行（无 hero、营销标语、功能卡或运行环境卡）；顶栏只显示动态状态（生成中/等待审批/待恢复/压缩中/模型未配置/断线），空闲时不显示状态徽章、事件计数或上下文占用；模型名与诊断数据收进消息头/侧栏底部/Inspector。调研依据见 [frontend/README.md 的「界面基调：去 AI 味」](frontend/README.md#界面基调去-ai-味)。
- **信息架构**：左侧会话栏（搜索/分组/状态/更多菜单/模型状态/主题）＋ 对话列（顶栏动态状态与停止/压缩、消息流、审批区、草稿/恢复条、Composer）＋ 可折叠运行状态 Inspector（概览/子代理/任务；宽屏侧栏、窄屏右侧抽屉）。
- **书友（当前产品形态）**：网页为“书架 → 单本对话”；`App.tsx` 只渲染 `features/novel/NovelApp`（书架/`?book` 路由/书内会话过滤/模式选项/旧会话分组/书友工具标签），通用壳抽在 `features/workspace/Welcome/Sidebar/Topbar/Thread/Inspector` 等，通过 props/feature 配置接收模式标签、欢迎文案、工具准备标题与 `showSubagents`，不 import novel/不硬编码书友模式。上传 TXT 与规则库入口在书架；识别失败时在弹窗内提示给出“第一章标题行原文”，学到的规则写入全局规则库。书架行尾「小说操作」菜单支持移除小说（确认弹窗、失败保留原书、成功后刷新；会话不删，关联书已不存在的会话进入“旧会话”只读）；旧 M2 的阅读器/目录/overlay 不在当前树；`?view=novel` 与章节阅读 API 无 UI 调用方，已清理无调用辅助。无 `bookId` 或关联书已不存在的旧会话归入书架“旧会话”分组，可只读查看/删除，不继续发送；有 `bookId` 的旧会话从裸 `#<sessionId>` 自动定位到书。导航 epoch + 3s 回退单飞防止创建中离开再进入同书被劫持；发送中返回草稿并改写时保留新草稿；书架有 skip link/焦点迁移，模式选择器为 radiogroup（方向键/单一 Tab 停靠）。
- **对话行为**：懒创建草稿（首条消息才建会话，创建时提交 `metadata: {bookId, mode}`）、会话深链 `#<sessionId>`、逐会话本地草稿、IME 安全 `Enter`/`Shift+Enter`/`Ctrl+Enter`、首条消息等待 SSE `live` 的发送握手、错误/取消/显式恢复/排队语义、贴底滚动与 200 条历史窗口、中断回复与 `interruptedDraft` 统一标记、Markdown/代码复制/思考过程（生成中展开→回答开始/完成折叠，可手动开合）/工具卡视图。
- **审批与恢复**：审批区停靠 Composer 上方，展示参数与 `非只读 · 幂等` 纯文本副作用，逐项允许/拒绝；等待时隐藏“正在思考”，内联工具卡保持展开并提示“等待审批后执行。”。`needsResume` 显式显示“恢复执行”，绝不自动 resume；运行中发送进入队列。
- **运行状态**：模型/路由/审批模式、上下文与压缩生效值、usage 明细、provider 熔断快照、instructions 元数据、子代理容量与只读记录、任务终止；以细线分节 + 平面列表呈现，窄屏不丢功能。
- **安全与可访问性**：`react-markdown` 不启用 `rehype-raw`、`skipHtml`、链接白名单、远程图片只渲染为链接，不使用 `dangerouslySetInnerHTML`；跳转链接、`focus-visible`、语义状态/live 区域、Radix 焦点管理、减少动效；`@axe-core/playwright` WCAG A/AA 扫描（serious/critical = 0）。
- **测试**：Vitest **86 个**（18 文件；3,981 非空行含 support），Playwright E2E **8 条 / 5 spec**（`interaction.spec.ts`、`novel-mode.spec.ts`、`quality.spec.ts`、`shell.spec.ts`、`tool-progress.spec.ts`；1,043 非空行含 fixture/helpers/teardown；D2 上限 ≤86/≤18/≤4,000 与 ≤8/≤5/≤1,100；`PLAYWRIGHT_BROWSER=firefox|webkit|chromium|chrome` 可切浏览器）。fixture server 使用真实 FastAPI/`LocalRuntime`/SSE/`build_novel_feature`，只替换脚本化 LLM；E2E 覆盖常规/调研模式切换与持久化、工具准备进度、书内审批允许/拒绝、中断续聊、发送失败保留草稿并可重试、思考过程实时展开/折叠、浅深主题、长标题、移动端、18 次稳定态 axe（`quality` 12 + `shell` 4 + `novel-mode` 2）、书架自定义格式学习/复用/移除规则、无书旧会话只读/删除、有书深链与移除小说 UI；Chrome/Firefox/WebKit 各 8/8 最终通过。真实模型 2026-12-22 最终收口轮有界复验（主路由/回退路由/主路由故障自动回退各一次，最终树与 `index-Dj3vS07y.js`）见 [docs/harness-verification.md](docs/harness-verification.md) §2.12/§3；自动测试不调用真实付费 LLM。
- **构建**：`pnpm build` 生成 hashed 资源（2026-12-22 实测：`index-Dj3vS07y.js` 892.66 KB / gzip 271.31 KB、`index-B25fqabK.css` 48.83 KB / gzip 10.27 KB；`@source not "../../README.md"` 防止文档文本生成 utility）；CI 用 `git diff --exit-code` 校验构建产物与源码同步，并保留 Chromium E2E job（report/test-results 始终上传）；wheel 打包 `web/*` 与 `web/assets/*`。
- **构建**：`pnpm build` 生成 hashed 资源（2026-12-22 实测：`index-Dj3vS07y.js` 892.66 KB / gzip 271.31 KB、`index-B25fqabK.css` 48.83 KB / gzip 10.27 KB；`@source not "../../README.md"` 防止文档文本生成 utility）；CI 用 `git diff --exit-code` 校验构建产物与源码同步，并保留 Chromium E2E job（report/test-results 始终上传）；wheel 打包 `web/*` 与 `web/assets/*`。

以下为历史真实 Chrome + MiMo 验收截图（2026-12-19 早期界面重做阶段；非当前 R2/F2/F3/B1/B2 后构建的逐像素截图，仅作历史记录）：

![空状态（深色）](docs/screenshots/desktop-welcome-dark.png)

![桌面端深色对话](docs/screenshots/desktop-chat-dark.png)

![审批区与工具卡](docs/screenshots/desktop-approval-dark.png)

## 长文本边界：五百万字以内

“长文本”按**五百万字以内**考虑：约数百万 token，通常超过单个模型上下文窗口，也超过“一次 prompt 塞进去”的范围。它要求的是**可恢复的多轮/多步工作流**，而不是一个更大的单次请求：

- 会话/事件必须持久化、可恢复；浏览器断开/服务重启不丢进展。
- 上下文靠压缩、裁剪和工具按需读取来治理；不假设全文进一个 context。
- 工具结果/证据需要有来源和范围；书友域在 `src/bookfriend/novel/`（不放进通用内核）：TXT 导入、详细正则章节识别、全局规则库、用户补格式反哺、章节存储/读取与 CLI；`src/bookfriend/novel_app/` 通过 `LocalFeature` 接入：`build_novel_feature` 只建一次 `NovelLibrary` 共享给 domain/router/policy，HTTP `/api/novel/*` 与 Agent 工具同源；前端 `features/novel/`（`NovelApp`）与通用 `features/workspace/` 通过 feature 配置组合；不使用固定字数片段保底/读取截断；检索/引用证据体系留待后续。
- 需要时用 `jobs`/`subagent` 做分块处理或并行子任务；两者已接入本地 HTTP/UI（可关闭）；书友工具（`list_books/list_chapters/read_chapter/search_text`）与常规/调研模式已接入，常规模式经 `SessionPolicy.tool_filter` 隐藏编排工具，调研/旧无 mode 不过滤。
- usage/context 计量用于本机观察压缩与成本，不做计费。

本轮已准备好的通用机制：工具输出边界与 spill、副作用元数据与网页审批、工具卡片视图、instructions 加载、usage/熔断展示、本地 jobs/subagent 编排、domain/guidance 契约、证据预算、pinned brief、结构化摘要暖前缀、pending 预压缩、CJK 计量、恢复/pending/中断草稿重放、SSE 水位与有界队列。书友域的文本源与章节处理（详细正则 + 全局规则库 + 用户补格式反哺）已在 `src/bookfriend/novel/` 实现并通过独立验证（M1 CLI；见验证文档 §2.6）；Agent 工具与检索已接入（4 个工具 + 常规/调研模式）；引用/证据体系与阅读器视图未实现。

### 书友：章节处理 CLI 与网页入口（M1/M2，2026-12-20）

```bash
# 网页：<http://127.0.0.1:8000> → 左侧「书友」→「上传小说」（或移动端顶栏「打开书友」）
# 上传后按章阅读；识别不了章节时按弹窗提示贴出第一章标题那一行；规则库可查看/移除用户规则

# CLI（与网页共用同一 data-dir / 全局规则库）
python -m bookfriend.novel --help
python -m bookfriend.novel import "天龙八部.txt"          # 内置规则识别；失败时交互提示第一章标题样例
python -m bookfriend.novel import "天龙八部.txt" --chapter-sample "【第一话】初遇" --json
python -m bookfriend.novel books
python -m bookfriend.novel chapters <book_id>
python -m bookfriend.novel read <book_id> 1              # 默认整章；可选 --start-line/--end-line
python -m bookfriend.novel rules list                    # 内置 + 全局用户规则
python -m bookfriend.novel rules remove <rule_id>        # 仅用户规则
```

- 数据在 `<data-dir>/novel/`：书库 `library/<book_id>/`；**全局用户规则** `rules.json`（样例验证成功后写入，对所有书生效）。
- 章节只靠详细正则；无固定字数“片段”保底；读取无固定字数/行数截断；`--json` 不交互，缺少规则时返回 `NEEDS_CHAPTER_FORMAT`；交互模式失败会提示粘贴第一章标题行并可重试。
- `--json` 的 stdout（成功与错误）统一 UTF-8（Windows 管道同样可直接 `json.loads`）；`--json --help` 仍是 argparse 人类帮助；人类模式/交互提示不改终端编码。
- 书友 API：`/api/novel/import`（raw TXT，上传上限 32 MiB）、`/api/novel/books`、`/api/novel/books/{id}/chapters[/{seq}]`、`/api/novel/rules`、`DELETE /api/novel/rules/{id}`、`DELETE /api/novel/books/{id}`；错误 envelope 统一为 `{"detail","error":{"code","message","retryable","prompt"?}}`。后端装配在 `novel_app`（`build_novel_feature`）、`local` 无 novel import；`POST /api/sessions` 用 metadata 建书绑定会话。
- 单次读取的上下文边界暂不处理；Agent 工具/对话已接入（`list_books/list_chapters/read_chapter/search_text`，常规/调研模式）；空章节/损坏章节统一 `BOOK_CORRUPT`，工具参数错误统一 `INVALID_ARGS`；`title`/`author` 清洗控制字符并限制长度（200/120），用户规则不得占用内置 ID；引用/证据与阅读器视图未实现。完整行为/边界见 [设计文档](docs/设计文档.md) 与 [M2 前端接入设计](docs/M2-前端接入设计.md)（后者为历史设计），当前状态见 [审查与解耦准备](docs/审查与解耦准备.md)。

### 从 DSH / OpenCode / Codex 借鉴什么、排除什么

保留（对长文本有用）：

| 通用层 | 借鉴点 |
|---|---|
| Agent 循环 | turn/step/attempt、inbox/steer、取消、生命周期钩子、失败恢复 |
| 会话/事件 | append-only 事件、surface/视图派生、JSONL 持久化、崩溃修复、会话恢复 |
| LLM/provider | 流式、工具调用、推理块、usage 归一、重试/回退/错误分类、超时/熔断 |
| 工具管线 | schema 校验、registry、并行、超时、审批/权限、结果归一与有界输出 |
| 上下文/压缩 | system/instructions、token 估算、压力压缩、溢出恢复、证据保留、暖前缀 |
| 恢复/接口 | 显式 resume、pending 输入、SSE 水位、安全边界、会话标题/列表 |

明确排除（对长文本处理无用或属于产品层）：

- **编码/执行类**：shell/PTY、命令执行、sandbox/execpolicy、apply_patch/代码编辑、LSP、git/worktree、终端面板、code mode。长文本处理不靠执行任意代码。
- **IDE/桌面外壳**：TUI、桌面 Electron、IDE 插件、ACP/SDK/app-server 远程协议、浏览器/桌面自动化（CUA）、远程机器/工作区自动化。
- **插件/生态**：DSH 的 Cordis 插件运行时、插件市场/HMR/官方 bundle；WorkBuddy/Qoder 的 IDE/云/积分/套餐/账号/插件市场；Codex/OpenCode 的完整 provider 目录、connectors、skills 市场、遥测/统计。
- **产品功能**：语音/实时音视频/图片视频生成、日程/自动化、记忆/知识库产品、多人协作、账号登录、云同步、配额/计费/订单/退款。
- **多用户与配额**：用户并发/租户隔离/网关鉴权/内部签名/额度账本；本分支明确不做。

本分支先完成**通用内核 + 本地网页壳**；旧小说/书库业务已移除。新的“书友”长文本阅读/调研域在 `src/bookfriend/novel/` 增量实现（M1 章节处理/规则库/CLI，见 [设计文档](docs/设计文档.md)），不重新污染 `harness/`；Agent 工具与检索已接入，引用/阅读器视图未实现。

## 配置

见 [.env.example](.env.example)；公式与校验见 [docs/harness-standards.md](docs/harness-standards.md)。关键项：

- `HARNESS_PROVIDER` / `HARNESS_MODEL` / `HARNESS_BASE_URL` / `HARNESS_API_KEY` / `HARNESS_PROTOCOL`：主模型。
- `HARNESS_CONTEXT_WINDOW`、`HARNESS_MAX_OUTPUT_TOKENS`：必填，必须与实际模型一致。
- `HARNESS_FALLBACK_*`：可选备用路由；要么全空，要么完整配置；规则与主路由不同。
- `HARNESS_COMPACT_*`：阈值/保留/headroom/摘要上限/重试/剪枝/pinned brief/暖前缀；默认由模型能力推导。
- `HARNESS_TOOL_OUTPUT_MAX_TOKENS`：工具输出内联预算；空则用压缩剪枝预算。完整输出落盘 `<HARNESS_DATA_DIR>/artifacts/`。
- `HARNESS_MAX_PARALLEL_TOOLS`、`HARNESS_TITLE_MAX_CHARS`、`HARNESS_SSE_*`、`HARNESS_MAX_BODY_BYTES`：本地运行策略。
- `HARNESS_INSTRUCTIONS_FILES`、`HARNESS_INSTRUCTIONS_MAX_BYTES`：启动加载指令文件；空=自动 cwd `AGENTS.md`，`off` 禁用，默认上限 65536 字节。
- `HARNESS_JOBS_ENABLED`、`HARNESS_JOB_GLOBAL_LIMIT`、`HARNESS_JOB_MAX_CONCURRENT_PER_OWNER`、`HARNESS_SUBAGENTS_ENABLED`、`HARNESS_SUBAGENT_MAX_ACTIVE`、`HARNESS_SUBAGENT_MAX_DEPTH`、`HARNESS_MAX_ACTIVE_SUBAGENTS`：本地编排开关与并发/深度上限（默认 64/10、8/1/64），是本地运行时策略，不是用户配额。
- `HARNESS_TURN_TIME_BUDGET_S`、`HARNESS_MAX_STEPS`、`HARNESS_MAX_TOOL_CALLS`：可选工程护栏，默认关闭。
- `HARNESS_DATA_DIR`、`HARNESS_HOST`、`HARNESS_PORT`：本地服务与数据；host 必须 loopback。
- `HARNESS_LLM_CIRCUIT_*`、`HARNESS_STREAM_PROGRESS_MS`：provider 自保/流式进度；非法值启动失败。

不要提交 `.env`、密钥、`data/` 或 `data/artifacts/`。

## 测试与检查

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

当前共 **145 个 Python 测试**（`tests/`，24 个 `test_*.py` + support/conftest；7,800 非空 LOC；D2 预算 ≤145 例/≤24 文件/≤7,800 LOC）与 **86 个前端单元/组件测试（18 文件；3,981 非空行含 support）+ 8 个 Playwright E2E（5 spec；1,043 非空行含 fixture/helpers/teardown）**；全部使用 scripted/fake LLM、本机回环假 provider 或前端脚本化 fixture server，不调用真实付费 API；不连接 Java 或旧前端。真实 uvicorn SSE 测试在本机回环端口启动，不访问外网；E2E 默认使用系统 Chrome，可设 `PLAYWRIGHT_BROWSER=firefox|webkit|chromium`，CI 使用 `PLAYWRIGHT_CHANNEL=chromium` 与 Playwright Chromium；固定 `E2E_DATA_DIR` + global teardown 加固。旧全量套件（历史 684 Python / 67 Vitest / 13 E2E）已淘汰，旧 oracle 仅作归档参考（见验证文档）。2026-12-20 做过有界真实模型验证（mimo/deepseek chat 各一次 + 主路由传输失败自动回退一次 + P5 思考过程显示 2 次；见验证文档 §2.5/§3）；**2026-12-22 最终收口轮用最终树/构建 `index-Dj3vS07y.js` 复验**：主路由 `mimo-v2.6-flash` 2.05s、回退 `deepseek-flash` 1.01s、主路由传输失败自动回退 29.20s（熔断仍 closed、failures=1），0 console/page error；不记录密钥。全量自动测试当前通过（Python 145、Vitest 86、E2E 8×Chrome/Firefox/WebKit）；结果见验证文档 §2.12。

覆盖范围：标准/公式与配置 fail-fast、session 事件/修复/恢复、压缩不变量、Agent 生命周期、工具审批/输出预算、LLM 韧性与错误映射、本机真实 HTTP/SSE 审批流/重连/视图水位/有界关停、安全边界（Host/Origin/跨站/静态资源/仅 `/` 顶层导航/文档关闭）、本地编排（jobs/subagent）、feature 装配 fail-fast/单库共享/D3 会话 metadata 兼容/统一错误信封、删除竞态与子会话监听释放、构建产物与契约标记、harness/local/novel/novel_app 边界；书友域覆盖详细正则章节识别/防误判、卷、排序/编码、全局规则库与用户补格式反哺、坏书容错/并发规则锁与读写锁/条件回滚/损坏章节/空页/参数边界/元数据清洗/原子清理/CLI/HTTP API（32MiB 限额、删除隔离）；前端工程覆盖流协议/reducer/API 错误归一/Markdown 安全/工具卡/审批/Composer/Sidebar/Topbar/Inspector/Thread/通用 Workspace、3s 回退/导航 epoch、发送中草稿保护、旧会话只读与旧会话分组、裸 hash 书内定位、模式 radiogroup、上传/格式兜底/规则移除/移除小说状态机；E2E 覆盖常规/调研模式切换与刷新、工具准备进度、书内审批允许/拒绝、中断续聊、发送失败保留草稿并可重试、思考过程实时展开/折叠、浅深主题、长标题、移动端、18 次稳定态 axe（`quality` 12 + `shell` 4 + `novel-mode` 2）、书架自定义格式学习/复用/移除规则、旧会话只读删除、有书深链与移除小说 UI；Chrome/Firefox/WebKit 三浏览器矩阵已通过。**旧阅读器/overlay 与旧通用聊天 E2E 已删除（发送失败/思考过程路径已在书友产品 E2E 恢复）；真实移动设备/更多视口与完整真实模型故障矩阵等仍见验证文档 §2.12/§4。**

## 后续

- 书友域（`src/bookfriend/novel/`，在 `harness` 之外）：章节处理/全局规则库/CLI、`novel_app` 显式 feature（`/api/novel`、上传/格式兜底/规则、4 个 Agent 工具/常规-调研模式、统一错误信封、单一 `NovelLibrary`）与前端书友产品壳已实现；后续：引用/证据体系、理解/讨论（见 [设计概念](docs/设计概念.md)）、迁移旧数据/旧无书会话按需策略、更多 E2E/axe 覆盖；解耦与审查缺口见 [审查与解耦准备](docs/审查与解耦准备.md)。
- 后台任务生产者：按需由长文本 domain/tools 通过 `runtime.jobs.start` 或 job 工具启动具体任务（本地运行/查看/终止已通）。
- 不引入 DSH 式插件系统；子代理记录为只读快照，不提供子会话直接继续。
- 不恢复旧小说/旧书库架构与 Java/quota/多用户耦合；如未来要做多用户产品，另立分支和阶段设计。
