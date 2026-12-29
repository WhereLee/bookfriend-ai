# 开发指南

本文件是 `bookfriend-ai` 的开发规则与文档阅读路由；架构、契约、数字、验证各有 owner 文档，不要凭旧摘要或历史记忆猜代码。

> 运行时说明：`.env.example` 与本地 `.env` 均显式设置 `HARNESS_INSTRUCTIONS_FILES=off`，本文件不会作为 `local-instructions` 注入书友会话。需要产品级运行指令时另建独立文件并由 `HARNESS_INSTRUCTIONS_FILES` 指向；通用 harness 的空值自动发现行为见 [docs/architecture.md](docs/architecture.md) §2。

## 文档阅读路由

| 任务 | 先读 |
|---|---|
| 产品定位、快速开始、命令 | [README.md](README.md) |
| 模块、调用链、跨层不变量 | [docs/architecture.md](docs/architecture.md)（修改前对照 §9） |
| 数字、默认值、公式、策略 | [docs/harness-standards.md](docs/harness-standards.md)（代码登记：`harness/standards.py`、`local/config.py`） |
| 书友域：导入/章节/规则/CLI/HTTP/工具 | [docs/novel.md](docs/novel.md) |
| 前端协议、组件结构、样式、测试 | [frontend/README.md](frontend/README.md) |
| 最新验证、测试地图、已知边界 | [docs/verification.md](docs/verification.md) §0 |
| 项目认知、契约/决策账本、影响分析与更新纪律 | [docs/project/README.md](docs/project/README.md)（生成地图：[docs/project/generated/repo-map.md](docs/project/generated/repo-map.md)） |
| 记忆系统（Spec v2 + V3） | [docs/memory-coding-spec.md](docs/memory-coding-spec.md)、[docs/memory-architecture-v3.md](docs/memory-architecture-v3.md)；设计背景见 [docs/memory-system-design.md](docs/memory-system-design.md)、里程碑见 [docs/memory-development-plan.md](docs/memory-development-plan.md) |
| 记忆管理员（独立 Agent / 记忆管理 v1 / Schema v3） | [docs/memory-admin-architecture.md](docs/memory-admin-architecture.md) |
| 只读 MCP server（stdio，8 个只读工具） | [docs/mcp-server.md](docs/mcp-server.md) |
| 产品概念基线 | [docs/设计概念.md](docs/设计概念.md) |
| harness 子目录局部规则 | [src/bookfriend/harness/AGENTS.md](src/bookfriend/harness/AGENTS.md) |

> 单一事实源：数字/默认值只在代码登记与 `docs/harness-standards.md` 维护；测试/构建计数与最近验证只写 `docs/verification.md` §0；其他文档不重复硬编码。发现文档与代码不一致时，以代码和当前契约为准并同步修正文档。

## 工程原则

- **先查证再动手**：先定位入口、调用链、相邻测试与 owner 文档，不凭旧摘要猜代码；存在多种合理解释时先说明理解、选项与取舍。
- **从根因修复**：不靠临时特判、硬编码兼容、绕过状态机或安全边界换绿；若只做局部修复，需说明为何不做更大重构及风险。
- **禁止静默降级**：错误、不可用、空结果、校验失败、版本冲突必须显式区分并暴露可观测状态；不得 `except Exception: pass` 吞错、返回空值伪装成功或静默回退默认值。

## 产品与架构边界

- **产品形态**：本地单用户 loopback 应用——书架导入单本 TXT → 书友“边说边查”对话；长期记忆（wiki 页 + 独立记忆点 + 用户画像 + 书本提示词反哺 + 证据链 + 复习休眠）；独立记忆管理员工作区 `/?memory=1`（只读/解释/校正/合并/可恢复遗忘/回退，写前审批中文预览，不读原著正文）。
- **不恢复已裁撤方向**：调研模式、链式编排、分组 handoff、旧难题链式评测、M2 阅读器/overlay/`?view=novel`、旧 `bookfriend-web`/书库/V1-06 契约及旧讨论文档中的方向。
- **书友边界**：书友是读书讨论伙伴，不做亲密度/好感度数值、角色扮演、自动 persona/relationship/affect 反思晋升。记忆只记录读者对话产生的信息，不对小说原文/章节/人物设定/书内事实（canon）建记忆；`bookId` 只作不透明作用域字符串；原著检索保持 `search_text`/`read_chapter`，不改为向量检索；第三层对话索引只索引读者与书友历史对话原话。
- **记忆管理员边界**：独立会话 `agentKind="memory_admin"`（无 `bookId`=user 作用域，有合法 `bookId`=book 作用域），固定 15 工具白名单（13 管理专属：wiki 页 7 + 记忆点 6；另共享只读 `search_conversation`/`search_wiki`）；管理对话走本地 JSONL，不写入 SQLite 记忆库、不被 B 摄入、不进入书友 `search_conversation`；遗忘仅可恢复，无物理删除；种子迁移只允许扩 actor/新增表（Schema v8）。

## 硬规则

- **导入方向**：`harness` 只依赖 stdlib/`bookfriend.harness.*`；`novel` 只依赖 stdlib/`bookfriend.novel.*`；`local` 不导入 `novel`/`novel_app` 且代码中不出现 `novel` 字样；`novel_app` 可依赖三者、不得被反向导入。`memory` 不得 import `memory_admin`/`policy`/`domain`；`memory_admin` 不得 import `policy`/`domain`/`feature`/`memory.lifecycle`/`memory.facade`；跨域共享元数据/工具名/上限放纯 stdlib 叶子 `novel_app/shared_contracts.py`。
- **单一库与装配**：`NovelLibrary` 仅由 `build_novel_feature` 创建一次，供 HTTP/Agent domain/SessionPolicy 共用；`create_app(runtime, features=...)` 对未绑定 domain/policy、重复 feature/domain/路由/body-limit、settings 不一致 fail-fast；不要绕过接缝另建实例。
- **内核不变量**：会话事件 append-only、seq 单调、surface 读模型纯 fold；`harness/` 代码不写注释/docstring；不得为绕问题改 `AgentOptions` 默认护栏、事件协议、surface/纯 fold 语义或 `harness/` 分层。恢复/取消/半成品、lease/LRU、SSE 双水位、错误信封、本地安全边界见 `docs/architecture.md` 与 `docs/harness-standards.md`。
- **数字登记**：新增/修改限制数字先在 `harness/standards.py` / `local/config.py`（或域 `constants.py`）登记默认值/来源/校验，再更新 `docs/harness-standards.md` 与测试；不得留未登记魔数。
- **前端**：`src/bookfriend/local/web/` 是构建产物，禁止手改；改 `frontend/` 必须 `pnpm build` 并提交产物。Markdown 用 `react-markdown` + `remark-gfm`；禁用 `rehype-raw`/`dangerouslySetInnerHTML`，启用 `skipHtml`；URL 只允许 `http/https/mailto/tel/#` 与受控 `cite:`；远程图片仅渲染为链接；不引入远程字体/CDN/遥测；保持中性安静界面、辅助字号 ≥12px、零 console/page error；E2E axe serious/critical=0。
- **安全与依赖**：仅监听 loopback；Host/Origin/`Sec-Fetch-Site` 校验；请求体上限、统一错误信封、关闭 `/docs`/`/redoc`/`/openapi.json`；不泄露数据目录/密钥/指令正文。当前运行时依赖：FastAPI/uvicorn；记忆存储为内建 `sqlite3`（Schema v6，无 FTS5/jieba/向量检索；结构化翻阅回忆，`harness/` 保持纯 stdlib）；新增依赖需登记并更新锁定与 CI。不提交 `.env`、密钥、`data/`、日志、临时报告；不改写共享历史或强推受保护分支。

## 测试与验证纪律

- **契约优先**：非琐碎改动先从 owner 文档契约与公开接口/事件/落盘结果写验收测试；期望值用独立字面量或独立推导，不 import 生产常量作为 expected；禁止 `inspect.getsource` 源码字符串守卫。
- **先红后绿**：修 bug/新增契约先写失败用例并记录失败，再修到绿；禁止 skip/xfail/弱化断言/放宽超时/删测试换绿；无法先红需说明原因并补负例证据。
- **黑盒优先**：验收走真实 HTTP/CLI/公开 API/落盘结果/文档化 SSE 事件流；mock 只替代外部边界（LLM transport/回环假 provider/文件系统故障/时钟），不替换被测对象或镜像内部调用。
- **禁止弱断言**：不得 `pytest.raises(Exception)`、裸 `is not None`、恒真/空集合真、`except Exception: pass`；错误必须断言 status/code/retryable/信封结构 + 可观察副作用。
- **测试分层**：
  - 文档/提示词文案等局部改动：受影响子集 + `ruff`、`compileall`（不跑全量、不重跑整套覆盖率）。
  - 前端改动：相关 Vitest + `pnpm lint/typecheck/test/format:check/build`；按需跑相关 Playwright spec。
  - 全量后端/前端/Playwright：改动 `harness/`、`local/runtime*`、`local/server.py`、feature 装配/安全边界、共享依赖/构建配置，或发版前/明确要求时；同时更新 [docs/verification.md](docs/verification.md) §0。
- 默认后端测试显式 `BOOKFRIEND_MEMORY_ENABLED=false`，不连外部服务/不加载本地模型；SQLite 记忆契约测试使用临时库（`tests/acceptance/test_memory_sqlite_contracts.py`）。自动测试不调用真实付费 LLM/外网。

## 工作流

1. 阅读入口、调用链、相邻测试与 owner 文档，确认工作区基线。
2. 写/改测试复现问题或表达新契约，再实现行为。
3. 按改动面运行检查；前端改动同步 `pnpm build`；更新 owner 文档与验证快照。
4. 行为/契约/决策/测试变化时同步 `docs/project/contracts.json`、`decisions.json`、测试与 `docs/verification.md`，运行 `python -m tools.project_knowledge update` 与 `check`；`docs/project/generated/` 禁止手改。
5. 涉及本地服务运行行为改动时，重启本地服务并验证 `GET /api/health` 与 `GET /`（纯文档/测试/工具改动无需重启）。

## 常用命令

```bash
BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q
ruff check src/bookfriend tests tools
python -m compileall -q src/bookfriend tests tools

# 项目认知（每次代码/测试/契约/决策改动后）
python -m tools.project_knowledge update
python -m tools.project_knowledge check
python -m tools.project_knowledge context --task "<当前任务>" --output <仓库外路径>

# 前端（cd frontend）
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm format:check && pnpm build
pnpm e2e

# 手工/运维
python -m bookfriend.backup --help
python -m bookfriend.benchmark --help
python -m bookfriend.novel_app.acceptance --help
```
