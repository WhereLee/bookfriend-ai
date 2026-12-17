# Local Harness 指南

作用域：`bookfriend-ai` 仓库的 `feat/local-single-user` 分支。

## 分支定位

- **本地单用户 + 本地网页前端**的通用 Agent harness；不是多用户在线服务，不是 Java 平台适配器，也不是旧 `bookfriend-web` 的前端配套。
- 独立于 `bookfriend-platform`、`bookfriend-web` 和生产环境；不读 Java 配额/网关，不改旧前端契约，不部署生产。
- 小说处理、书库/知识库/档案/证据/Journal 已移除；不要把 novel domain 或业务包重新加回。通用内核 + 长文本 domain 演进方向见 `README.md`。
- 五百万字以内的长文本是设计目标；编码/IDE/桌面/插件生态能力不属于通用内核（见 `README.md` 的筛选表）。

## 结构

- `src/bookfriend/harness/`：通用 Agent harness。`agent`、`session`、`projection`、`llm`、`tools`、`compaction`、`context`、`meter`、`domain`、`jobs`、`subagent`。
- `src/bookfriend/local/`：本地运行壳。`config.py`（`HARNESS_*` 环境配置）、`runtime.py`（本地会话/Agent 管理）、`server.py`（HTTP/SSE）、`web/`（独立网页 UI）。
- `tests/`：通用 harness 测试 + 本地运行时/API/config 测试。
- `.env.example`：本地配置示例；`.env` 不进仓库。

## 关键约束

- **harness 边界**：`src/bookfriend/harness/` 只能导入 harness 内部标准库；不得导入 `bookfriend.local`、业务层或旧 app/domain/quota。`tests/test_harness_boundaries.py` 做静态检查。
- **通用 harness 不做配额/计费/多用户/并发准入**：没有 24M 或单轮累计 token 预算；没有每用户/全局并发限制；没有账号/JWT/租户/归属/quota/gateway。成本/额度若未来需要，属于上层产品/平台，不属于本内核。
- **可选工程护栏默认关闭**：`AgentOptions.max_steps=None`、`max_tool_calls=None`、`turn_time_budget_s=None`；需要时由本地配置显式开启，不要改回通用硬编码。`turn_token_budget` 已移除。
- **保留运行时自保**：上下文压缩、LLM 请求/流超时、重试/回退/错误分类、熔断、工具超时、取消、会话恢复。它们不是 quota。
- **本地单用户**：默认只绑定 `127.0.0.1`；不引入登录、鉴权、多租户或并发队列；不要暴露公网。
- **前端独立**：`src/bookfriend/local/web/` 是独立轻量网页 UI；不引入旧 `V1-06` 契约或 `bookfriend-web` 代码。
- **密钥与数据**：不输出/提交 `.env`、密钥；`data/` 是本地运行数据，不提交。
- **通用 harness 保持业务无关**：文本源/切块/检索/引用等长文本能力放 domain/tools 扩展层；不要写进 `harness/`。
- **代码风格**：harness 目录保持无注释/docstring；靠命名、类型和测试表达。不要堆大段过程文档；架构说明放 `README.md`。
- **分支纪律**：只在 `feat/local-single-user` 工作；不修改 `main`、`bookfriend-platform`、`bookfriend-web`、生产或 ECS。

## 常用命令

```bash
python -m pytest tests -q
ruff check src/bookfriend tests
python -m compileall -q src tests
bookfriend --host 127.0.0.1 --port 8000
```

## 开发方式

1. 先用搜索定位入口、调用链和相邻测试，再修改。
2. 改 harness 时保持事件只追加、投影纯 fold、session 可恢复；不要破坏 `AgentLoop`/`Session` 约定。
3. 新增长文本能力时先判断属于 `harness`（通用机制）还是 `local`/domain（产品/业务）；能放外层就不要放内核。
4. 不启动真实付费 LLM 的自动测试；用 scripted/fake adapter。真实浏览器/模型验证需用户配置 `.env` 后手工进行。
5. 除用户明确要求外不要 commit/push；若授权，只推 `origin` 的当前分支，不推 `main` 或 `ecs`。
