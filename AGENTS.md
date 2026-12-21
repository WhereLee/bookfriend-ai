# Local Harness 指南

作用域：`bookfriend-ai` 仓库的 `feat/local-single-user` 分支。

## 分支定位

- **本地单用户 + 本地网页前端**的通用 Agent harness；不是多用户在线服务，不是 Java 平台适配器，也不是旧 `bookfriend-web` 的前端配套。
- 独立于 `bookfriend-platform`、`bookfriend-web` 和生产环境；不读 Java 配额/网关，不改旧前端契约，不部署生产。
- 旧小说处理、书库/知识库/档案/证据/Journal 已移除；不要把旧业务包或旧平台耦合重新加回。新的“书友”长文本小说阅读/调研域在 `src/bookfriend/novel/`（harness 外）增量实现，按 `docs/设计概念.md` 与 `docs/设计文档.md`；不写进 `harness/`。
- 五百万字以内的长文本是设计目标；编码/IDE/桌面/插件生态能力不属于通用内核（见 `README.md` 的筛选表）。

## 结构

- `src/bookfriend/harness/`：通用 Agent harness。`agent`、`session`（`surface`/`views`/`payloads`）、`llm`（含 `attempts`/`attempt_plan`/`transport` 与 `adapters/http_stream.py`）、`tools`、`compaction`、`context`、`meter`、`domain`、`jobs`、`subagent`。
- `src/bookfriend/local/`：本地运行壳。`config.py`（`HARNESS_*` 环境配置）、`runtime.py`（本地会话/Agent 管理/编排装配）、`approval.py`（默认网页审批 broker）、`instructions.py`（`AGENTS.md`/指令文件加载）、`server.py`（HTTP/SSE）、`web/`（前端构建产物，提交进仓库）；工具卡片/usage/中断草稿视图派生在 `harness/session/views.py`。
- `frontend/`：独立前端工程源码（React 19 + TypeScript + Vite + Tailwind CSS 4 + Vitest/Playwright）；说明见 `frontend/README.md`。**不要手改 `src/bookfriend/local/web/` 下的产物**：改源码后运行 `pnpm build` 生成并提交。
- `src/bookfriend/novel/`：书友长文本小说阅读/调研域（harness 外）；M1 TXT 导入/详细正则章节识别/全局规则库/用户补格式反哺/章节存储读取/CLI；M2 增加 `NovelLibrary` 应用服务门面，由 `local/novel_api.py`（HTTP 适配器）与 `local/server.py`（挂载/上传限额）暴露 `/api/novel/*`，前端 `features/novel/` 接入；`novel` 不导入 `local/`/`harness/`，不被 `harness/` 导入；不使用固定字数片段保底/读取截断。
- `src/bookfriend/harness/standards.py` 与 `docs/harness-standards.md`：数字/策略的唯一登记处；新增限制先登记再实现。
- `docs/harness-verification.md`：自动测试、真实模型/浏览器验收与性能基线的验证记录；已知未覆盖边界以它为准。
- `tests/`：通用 harness 测试 + 本地运行时/API/安全/SSE/恢复/编排测试 + 书友 M1/M2（章节处理/规则库/CLI、NovelLibrary/HTTP API）测试（19 个 `test_*.py` + support/conftest；106 例 / 5,526 LOC；预算 5,800；`python -m pytest tests -q`）；`frontend/tests/` 为 50 例 Vitest（13 文件；2,098 测试 LOC + support 518；M2 未新增），`frontend/e2e/` 为 9 条 Playwright E2E（6 spec；598 LOC + support 385）。
- `.env.example`：本地配置示例；`.env` 不进仓库。

## 关键约束

- **harness 边界**：`src/bookfriend/harness/` 只能导入 harness 内部标准库；不得导入 `bookfriend.local`、业务层或旧 app/domain/quota。`tests/test_harness_boundaries.py` 做静态检查。
- **通用 harness 不做配额/计费/多用户/并发准入**：没有 24M 或单轮累计 token 预算；没有每用户/全局并发限制；没有账号/JWT/租户/归属/quota/gateway。成本/额度若未来需要，属于上层产品/平台，不属于本内核。
- **可选工程护栏默认关闭**：`AgentOptions.max_steps=None`、`max_tool_calls=None`、`turn_time_budget_s=None`；需要时由本地配置显式开启，不要改回通用硬编码。`turn_token_budget` 已移除。
- **保留运行时自保**：上下文压缩、LLM 请求/流超时、重试/回退/错误分类、熔断、工具超时、取消、会话恢复。它们不是 quota。
- **本地单用户**：默认只绑定 `127.0.0.1`；不引入登录、鉴权、多租户或并发队列；不要暴露公网。
- **本地边界**：host 强制 loopback；校验 Host/Origin/`Sec-Fetch-Site` 与请求体大小；`/api/health` 不泄露数据目录/密钥；模型窗口与输出上限必填、启动 fail-fast；SSE 队列有界并有 seq/水位；snapshot 的 `eventCount=P`（已反映事件前缀）与 `streamSeq`（全局一致水位）双水位及前端刷新守卫以 `docs/harness-standards.md` 为准。
- **恢复语义**：关闭/崩溃保留 pending；空闲且有 pending 时发送新消息返回 409；必须显式 `POST /resume`；运行中发送进入 follow-up 队列。流式半成品不得伪装为正常完成消息：取消/关闭的 `assistant/message` 带 `interrupted`；硬崩溃后由 repair 重建 `interruptedDraft`；UI 统一标为“已中断的回复（未完成）”。
- **工具边界**：工具声明副作用元数据；本地默认可直接放行只读工具与显式 allowlist 的编排/控制工具（job 工具、subagent 控制工具），其余非只读工具走网页审批面板（允许一次/拒绝）；自定义 `pre_execute` 优先；pipeline 在未注入 provider 时仍 fail-closed。工具输出超预算需落盘并截断入历史；`callView/resultView/meta` 必须由 UI 消费；本地不内置业务工具。
- **审批生命周期**：`LocalApprovalBroker` 发布 `approval`/`approval_resolved` 并通过 `pendingApprovals` 重连恢复；子代理审批映射到根会话，可跨父回合空闲保留；`cancel`/`delete_session`/`close` 必须清理 pending。非 pending 解决返回 409 `APPROVAL_NOT_PENDING`。
- **instructions**：`HARNESS_INSTRUCTIONS_FILES` 空=自动发现 cwd `AGENTS.md`（缺失跳过），`off` 禁用，显式列表相对 cwd；显式缺失/非 UTF-8/超 `HARNESS_INSTRUCTIONS_MAX_BYTES`（默认 65536）启动失败；内容只进 system prompt，不写日志/health；启动时加载，修改需重启。
- **本地编排（jobs/subagent）**：已接入 `LocalRuntime`，默认启用；环境项 `HARNESS_JOBS_ENABLED`、`HARNESS_JOB_GLOBAL_LIMIT`、`HARNESS_JOB_MAX_CONCURRENT_PER_OWNER`、`HARNESS_SUBAGENTS_ENABLED`、`HARNESS_SUBAGENT_MAX_ACTIVE`、`HARNESS_SUBAGENT_MAX_DEPTH`、`HARNESS_MAX_ACTIVE_SUBAGENTS` 由 `LocalSettings` 校验并显式传参，写入 `.env.example`。它们是本地运行时资源/编排上限，不是多用户配额或计费。子代理会话 `origin=subagent` 不进主列表，只读查看走父会话 API；关闭/删除须清理子代理树、job owner 与注册。
- **前端独立**：`frontend/` 是独立 React/TypeScript 工程，构建产物由 FastAPI 从 `src/bookfriend/local/web/` 托管；消费审批/工具卡片/usage/熔断/instructions/子代理/任务/中断草稿视图。安全策略：Markdown 用 `react-markdown` + `remark-gfm`，**不启用 `rehype-raw`**、`skipHtml`；链接/图片 URL 白名单，远程图片只渲染为链接不自动加载；不使用 `dangerouslySetInnerHTML`/动态 HTML 拼接；不引入远程字体/CDN/遥测、旧 `V1-06` 契约或 `bookfriend-web` 代码。改动后必须跑 lint/typecheck/unit/build/E2E 并保持构建产物与源码同步（见 `frontend/README.md`）。
- **界面基调**：保持安静、中性的本地工具风格，避免“AI 味”：不放营销 hero/口号/功能卡，不用金色或渐变/发光 CTA，空闲不显示常驻徽章/事件计数/上下文遥测，状态只在动态/异常时出现；辅助字号不低于 12px；副作用用 `非只读 · 幂等` 纯文本，不用多色胶囊。改动 UI 先读 `frontend/README.md` 的“界面基调：去 AI 味”，并跑 `e2e/quality.spec.ts`（axe + 界面基调反回归）；不要为“好看”加回已删除的装饰或遥测。
- **密钥与数据**：不输出/提交 `.env`、密钥；`data/` 是本地运行数据，不提交。
- **通用 harness 保持业务无关**：书友域的文本源/章节处理/规则库/检索/引用等长文本能力放 `src/bookfriend/novel/`（harness 外），Agent 工具经 `DomainPack` 接入；不要写进 `harness/`。
- **代码风格**：harness 目录保持无注释/docstring；靠命名、类型和测试表达。不要堆大段过程文档；架构说明放 `README.md`。
- **分支纪律**：只在 `feat/local-single-user` 工作；不修改 `main`、`bookfriend-platform`、`bookfriend-web`、生产或 ECS。

## 常用命令

```bash
python -m pytest tests -q
ruff check src/bookfriend tests
python -m compileall -q src tests
cd frontend && pnpm lint && pnpm typecheck && pnpm test && pnpm format:check && pnpm build && pnpm e2e
bookfriend --host 127.0.0.1 --port 8000
```

## 开发方式

1. 先用搜索定位入口、调用链和相邻测试，再修改。
2. 改 harness 时保持事件只追加、surface/视图纯 fold、session 可恢复；不要破坏 `AgentLoop`/`Session` 约定。
3. 新增长文本能力时先判断属于 `harness`（通用机制）还是 `local`/`novel`（产品/业务）；能放外层就不要放内核。
4. 不启动真实付费 LLM 的自动测试；用 scripted/fake adapter、本机回环假 HTTP provider 或前端 `e2e/fixture_server.py` 的脚本化模型。真实浏览器/模型验证需用户配置 `.env` 后手工进行，结果记入 `docs/harness-verification.md`。
5. 除用户明确要求外不要 commit/push；若授权，只推 `origin` 的当前分支，不推 `main` 或 `ecs`。
