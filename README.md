# Local Harness

`bookfriend-ai` 的 `feat/local-single-user` 分支：**本地单用户通用 Agent harness + 本地网页工作台**。当前网页产品形态是“书友”：本地导入单本 TXT 小说，在书架上打开单本，与书友以**边说边查、持续反馈**的方式连续阅读讨论；同时提供独立的“记忆管理员”工作区（`/?memory=1`），由与书友对话并列的独立 AI Agent 以对话方式查看、解释、校正、合并、可恢复遗忘与回退长期记忆。不再有常规/调研模式切换。

- 只跑本机 loopback，不做账号/多用户/租户/配额/计费/网关，不接 Java 平台或旧 `bookfriend-web`。
- 通用内核保持业务无关：长文本域在 `src/bookfriend/novel/`，显式装配在 `src/bookfriend/novel_app/`；`local/` 不依赖 novel。
- **记忆系统已实现（SQLite Schema v8，无 FTS5/向量）**：单文件 SQLite（`<data_dir>/memory.sqlite3`）承载双作用域 wiki 页、独立记忆点（原子要点+重要度+证据）、用户画像、书本提示词反哺与结构化翻阅回忆（`search_conversation`/`search_wiki`/`search_memory_points` 无关键词参数）；重要度/访问强化/可恢复休眠；独立记忆管理员 Agent 有独立入口/会话/提示词/15 工具白名单（13 专属 + 2 共享只读），写入经本地审批与中文改动预览；记忆只记录读者侧信息，不索引原著正文/canon。`BOOKFRIEND_MEMORY_ENABLED=false` 可显式关闭记忆集成。
- 旧 M2 阅读器/overlay/`?view=novel`、调研模式、链式编排、分组 handoff 已删除；历史查 git。无 `bookId` 的旧会话保留为只读“旧会话”，有 `bookId` 的旧会话可用裸 `#<sessionId>` 定位。

**文档地图**：[产品概念](docs/设计概念.md) · [架构与工程地图](docs/architecture.md) · [书友域契约](docs/novel.md) · [数字与策略标准](docs/harness-standards.md) · [最近验证快照](docs/verification.md) · [项目认知系统](docs/project/README.md)（[自动生成地图](docs/project/generated/repo-map.md)） · 记忆：[Spec v2 编码契约](docs/memory-coding-spec.md) · [V3 架构增补](docs/memory-architecture-v3.md) · [记忆管理员独立 Agent](docs/memory-admin-architecture.md) · [开发计划](docs/memory-development-plan.md) · [背景讨论与反哺记录](docs/memory-system-design.md) · [前端开发说明](frontend/README.md) · [开发指南/AGENTS](AGENTS.md)

## 快速开始

要求 Python >= 3.10（本机验证 3.13）；修改前端另需 Node >= 22.12 与 pnpm 11。

长期记忆默认开启（`BOOKFRIEND_MEMORY_ENABLED=true`），无需任何外部服务：

- 存储为 `<HARNESS_DATA_DIR>/memory.sqlite3`（单文件 SQLite，WAL + FTS5；可用 `BOOKFRIEND_MEMORY_DB_PATH` 覆盖），首次启动幂等建表（`schema_version=4`）。
- 不再依赖 PostgreSQL/pgvector/本地 ONNX 或 jieba；Schema v6 无 FTS5/向量检索，回忆由模型理解问题 + 结构化翻阅客观字段记录完成。
- 未准备好数据目录时可显式设置 `BOOKFRIEND_MEMORY_ENABLED=false` 仅运行书友与通用 harness（不是运行时静默降级）。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# 编辑 .env：填写模型凭证与 HARNESS_CONTEXT_WINDOW / HARNESS_MAX_OUTPUT_TOKENS；
# 如需关闭长期记忆可设 BOOKFRIEND_MEMORY_ENABLED=false（默认开启，无需外部服务）
bookfriend --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000>；书架头部“记忆”按钮进入记忆管理员工作区 <http://127.0.0.1:8000/?memory=1>。只允许绑定 loopback（`127.0.0.1`/`localhost`/`::1`）；缺少模型 key 时仍可启动，页面提示配置模型，发送/压缩返回 `503 MODEL_NOT_CONFIGURED`；非法主机、缺失模型能力、压缩配置或（记忆已启用时）数据目录不可写会启动失败。

根 [AGENTS.md](AGENTS.md) 是开发指南，不是书友运行指令：`.env.example` 与本地 `.env` 显式设 `HARNESS_INSTRUCTIONS_FILES=off`，启动时不会把它加载进 `local-instructions`。若需要产品级运行指令，另建独立文件并由 `HARNESS_INSTRUCTIONS_FILES` 指向；通用 harness 的空值自动发现行为见 [docs/architecture.md](docs/architecture.md) §2。

网页使用仓库中已提交的构建产物 `src/bookfriend/local/web/`，运行时不需要 Node。只有修改前端源码才需要 pnpm：

```bash
cd frontend
pnpm install
pnpm dev          # http://127.0.0.1:5173，/api 代理到 127.0.0.1:8000（HARNESS_DEV_TARGET 可改目标）
pnpm build        # 重新生成 ../src/bookfriend/local/web/；产物须与源码一起提交，禁止手改
```

入口与组合：`bookfriend.composition:create_app` 显式组合 `LocalSettings.from_env()` + `build_novel_feature(settings)` + `local.server.create_app(features=(...))`；`local.server.create_app(features=())` 是无 novel 的通用 app；测试/嵌入注入 runtime 必须显式绑定 feature，否则 fail-fast。详见 [docs/architecture.md](docs/architecture.md)。

## 当前能力概览

- **书友产品**：书架（TXT 导入/章节规则学习与全局规则库/移除小说/坏书容错/“记忆”入口）→ 单本对话；书友统一“边说边查”，书友会话共 9 个工具 = 4 个原著只读工具（`list_books`/`list_chapters`/`read_chapter`/`search_text`）+ 5 个记忆工具（`read_wiki_page`/`save_memory`/`search_conversation`/`search_wiki`/`search_memory_points`；`save_memory` 非只读，经本地审批）；引用来源卡按需懒加载原文、数字占位引用降级、上下文用量环与容量弹层、模型切换、会话导出 Markdown/JSON。详见 [docs/novel.md](docs/novel.md) 与 [frontend/README.md](frontend/README.md)。
- **长期记忆（SQLite Schema v8）**：单文件 SQLite 库 `<data_dir>/memory.sqlite3`（17 张业务表：wiki 页/修订/证据、独立记忆点/修订/证据、画像/修订/证据、书本提示词/修订、对话/游标/任务/墓碑等，无 FTS5/向量）；`user`（跨书通用）/ `book`（当前书）双作用域；上下文注入 `book-prompt`(22)/`user-profile`(23)/`memory-points`(24)/`wiki-index`(25)；后台 B 在压缩事件/回合阈值/手动触发时增量整理，单事务输出 wiki 页、用户画像、独立记忆点、书本提示词反哺（默认不改、改与不改都留原因；无时间间隔门槛），任务结果在 `/api/memory/extract/jobs` 可查；`explicit` 页受保护；重要度/访问强化/衰减/可恢复休眠覆盖 wiki 页与记忆点（`dormant`，worker 每小时复习，`POST /api/memory/review` 手动触发）；检索无匹配与故障严格区分（故障显式 `MEMORY_UNAVAILABLE`）。详见 [docs/memory-system-design.md](docs/memory-system-design.md) 与 [docs/memory-sqlite-migration.md](docs/memory-sqlite-migration.md)。
- **记忆管理员（独立 Agent 系统，Schema v8）**：与书友对话系统（A 主对话 + B 后台整理）并列的独立 Agent，入口 `/?memory=1`（`MemoryAdminApp`）；独立会话元数据 `agentKind="memory_admin"`（无 `bookId`=跨书通用作用域，有合法 `bookId`=某本书作用域），独立提示词与 15 工具白名单（13 个管理专属工具：wiki 页 7 + 记忆点 6 + 共享只读 `search_conversation`/`search_wiki`），不暴露原著工具；管理对话走本地 JSONL、不写 SQLite 记忆库、不被 B 摄入、不进入书友 `search_conversation`；写工具（页与记忆点的修改/合并/遗忘/恢复/回退）全部非只读，经本地审批与中文结构化改动预览后执行；遗忘可恢复、无物理删除。契约见 [docs/memory-admin-architecture.md](docs/memory-admin-architecture.md)。
- **通用运行时**：append-only JSONL 会话 + 纯 fold 读模型、turn/step/attempt、恢复/显式 resume、消息窗口与游标分页、SSE 双水位、会话 lease/LRU；LLM 流式/重试/回退/熔断/usage、上下文压缩（暖前缀摘要/证据/工具结果裁剪与落盘）、工具 schema/审批/输出预算、instructions、通用 jobs/subagent 内核（书友会话隐藏其工具）。详见 [docs/architecture.md](docs/architecture.md)。
- **模型路由**：主路由 `HARNESS_*`、可选备用 `HARNESS_FALLBACK_*`、可选第三路由 `HARNESS_THIRD_*`；每条启用路由必须显式声明上下文窗口与最大输出，压缩参数按全部启用路由的保守包络推导。支持 `chat_completions`/`responses`/`anthropic_messages`，含 Hy4（`hy4`/`hunyuan`/`tokenhub`，`TOKENHUB_*` 回退）、DeepSeek、Mimo 等 provider 约定。见 `.env.example` 与 [docs/harness-standards.md](docs/harness-standards.md) §2。
- **本地安全**：仅 loopback；Host/Origin/`Sec-Fetch-Site` 校验；请求体默认 8 MiB（novel 上传 32 MiB）；关闭 `/docs`/`/redoc`/`/openapi.json`；统一错误信封且不泄露数据目录/密钥/指令正文。详见 [docs/architecture.md](docs/architecture.md) 与 [docs/harness-standards.md](docs/harness-standards.md) §6。

## 测试与检查

```bash
BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q
BOOKFRIEND_MEMORY_ENABLED=false python -m coverage run -m pytest tests -q && python -m coverage report
ruff check src/bookfriend tests tools
python -m compileall -q src/bookfriend tests tools
python -m tools.project_knowledge update    # 代码/测试/契约/决策/文档改动后：刷新 docs/project/generated 并校验
python -m tools.project_knowledge check     # 只读校验：注册表/锚点/链接/生成物新鲜度/基准（CI knowledge job 同命令）

cd frontend
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm format:check && pnpm build
pnpm e2e        # 默认系统 Chrome；PLAYWRIGHT_BROWSER=firefox|webkit|chromium 可切；CI 用 PLAYWRIGHT_CHANNEL=chromium
```

- 后端默认测试不连外部服务、不加载本地模型；本地跑 `tests/` 时建议显式设 `BOOKFRIEND_MEMORY_ENABLED=false`（避免 app 级测试读取本地 `.env` 的真实模型配置）。SQLite 记忆契约测试使用 `tmp_path` 临时库（`tests/acceptance/test_memory_sqlite_contracts.py`）。自动测试使用 scripted/fake adapter、本机回环假 provider 或 `frontend/e2e/fixture_server.py`（fixture-only 假记忆服务），**不调用真实付费 LLM、不访问外网**；真实模型/浏览器验收需本地 `.env` 手工执行，结果记录在 [docs/verification.md](docs/verification.md)（不记录密钥）。
- 最近一次测试/构建规模与结果只维护在 [docs/verification.md](docs/verification.md) §0；修改测试/构建后更新该文件，其他文档不重复硬编码计数。
- 测试分层与独立出题规则见 [AGENTS.md](AGENTS.md)「测试纪律」；自动测试不替代 docs/verification 中登记的契约验收。
- **认知资产必须随代码更新**：每次改动代码、测试、契约、决策或影响索引的配置后，按 [docs/project/README.md](docs/project/README.md) §6 同步相关契约/决策/测试/验证快照，并运行 `python -m tools.project_knowledge update` 与 `check`；`docs/project/generated/` 是生成物，不手改。红绿验收与影响面可用 `impact --changed`、`context --task`、`benchmark` 查询。
- CI：`.github/workflows/python-ci.yml` 的 `backend`（Ubuntu 3.12；ruff、覆盖率门禁 `fail_under=70`、compileall）、`backend-windows`（Windows + Python 3.13；ruff/pytest/compileall）、`knowledge`（Ubuntu 3.12；`python -m tools.project_knowledge check` 认知漂移门禁）、`frontend`（lint/typecheck/test:coverage/format:check/build + `git diff --exit-code -- ../src/bookfriend/local/web` 产物新鲜度检查）、`e2e`（Chromium + 报告/结果始终上传）。`backend`/`backend-windows`/`e2e` 显式设置 `BOOKFRIEND_MEMORY_ENABLED=false`。前端覆盖率使用 `@vitest/coverage-v8`（text 摘要、无阈值门禁），最近基线只记在 [docs/verification.md](docs/verification.md) §0。

## 手工评测与运维

真实模型评测、有界验收、合成基准与备份恢复均需本地数据/`.env`，不会在自动测试中运行：

```bash
python -m bookfriend.novel_app.eval --cases <cases.jsonl> --book-id <id> --run-dir <dir> ...
python -m bookfriend.novel_app.acceptance --book-id <id> --cases <bank.jsonl> --case-id <id> --browser
python -m bookfriend.benchmark [--book-file <external.txt>] [--search-query <term>]
python -m bookfriend.novel --help
python -m bookfriend.backup export --data-dir data --output <outside.zip>
python -m bookfriend.backup restore <archive.zip> --target <dir> [--force]
```

评测指标口径（当前核验器与题集格式）见 [docs/novel.md](docs/novel.md) 评测一节；备份/CLI 契约见 [docs/architecture.md](docs/architecture.md) 与各命令 `--help`。`bookfriend.backup` 只导出/恢复 `data/` 下的会话、小说库、规则与 artifacts；长期记忆内容与修订在 `data/memory.sqlite3`（SQLite Schema v4），升级或实验前请直接复制该单文件备份，不要手工删表。记忆可观测/运维接口：`GET /api/memory/status`、`GET /api/memory/pages`、`POST /api/memory/review`。

## 明确不做（边界）

shell/PTY/代码执行与编辑、sandbox/LSP/git、IDE/桌面/TUI/插件市场、skills/connectors 市场、遥测/云同步/账号/多人协作/配额计费；防剧透/阅读进度/跨本比较/写作续写（读者已通读、单本小说）；记忆不做物理删除（遗忘仅可恢复退休）、不提供读者直接编辑 wiki 的页面/表单、不索引原著原文/canon、管理对话不写入 SQLite 记忆库；不恢复旧小说/书库/知识库/旧前端/旧接口或已裁撤的调研/链式编排/handoff。引用来源卡/原文懒加载/导出已实现；更完整的理解与讨论评估仍以 [docs/设计概念.md](docs/设计概念.md) 为方向记录，以当前契约为准。
