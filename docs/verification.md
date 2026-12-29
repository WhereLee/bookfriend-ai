# 验证与已知边界

本文记录当前验证快照、测试地图、已知边界与 CI/复现方式。测试与构建计数只在此维护，其他文档链接到本文，不重复硬编码。

## 0. 当前验证快照

快照日期：2026-12-30（T0-1/T1-1 + T2-1 检索路线重定 + T2-2/T2-3/T3-1–T3-7/T4-1/T4-2 实施 + T3-8 mimo-only 校准 + T3-8 收口：Schema v8 独立记忆点 / 书本提示词反哺去时间门槛 / B 提示词 v0.6 + AI 编码审查整改 DEC-032 / 暂缓项施工 DEC-033 / 剩余候选清零与吞错审计 DEC-034 / 全仓 ≥120 行函数清零 DEC-035 / 招聘对照收尾：只读 MCP server + 对外展示包 DEC-036 后工作树）。

- **后端全量（T3-8 收口 + 四轮 AI 编码审查整改 + 招聘对照收尾后）**：`BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q` → **959 用例全部通过**（949 基线 + 首轮整改 4 例：`tests/test_meter_surface_fold_contracts.py` 2 例单份 surface 折叠契约、`tests/acceptance/test_memory_repo_parity_contracts.py` 2 例内存/SQLite 仓储一致性契约；+ 暂缓项施工 2 例：`test_memory_sqlite_contracts.py` 抽取事务跨段回滚护栏；+ 只读 MCP server 4 例：`tests/test_mcp_server_contracts.py` 握手/白名单、真实绑定读取、未绑定与错误码、记忆关闭不暴露）；`ruff check src/bookfriend tests tools`、`python -m compileall -q src/bookfriend tests tools` 通过。
- **测试层规模**：`tests/acceptance/` 与常规层全量 959 用例通过（含两轮整改新增 2 个测试文件 / 6 例与只读 MCP 契约 4 例）；内存参考实现与冷却替身已迁至 `tests/support/{memory_inmemory,memory_doubles}.py`，生产包不再包含测试替身；`tests_pg/` 已随 PostgreSQL 移除删除。只读 MCP server 复用 `create_novel_domain`/`build_memory_tools` 只读定义与 `memory/read_service.py::MemoryReadService`（`MemoryServiceFacade` 只读基类），`pyproject.toml` 增加 `bookfriend-mcp` 入口。
- **静态检查**：`ruff check src/bookfriend tests tools`、`python -m compileall -q src/bookfriend tests tools` 全仓通过。
- **前端**：`pnpm lint`、`pnpm typecheck`、`pnpm test`（**36 文件 / 187 passed**，新增记忆点工具标签与审批预览断言）、`pnpm build` 通过；改动文件 Prettier 检查通过（全仓 `format:check` 仍含既有 CRLF 基线，不属本次改动）；构建产物更新为 `index-CGLSjZWr.css`（54.40 kB）、`index-_kaoWxLV.js`（953.45 kB）、`index.html`（1.28 kB）；未重跑 Playwright E2E。
- **项目认知**：`python -m tools.project_knowledge update` / `check` → 0 错误；**52 契约 / 36 决策 / 16/16 基准 case / 249 模块 / 3,111 符号 / 38 路由 / 29 工具 / 110 测试文件 / 893 静态用例**；`indexFresh=true`、`generatedFresh=true`。
- **真实模型验收（T3-8 mimo 校准已完成；本收口未重跑真模型）**：校准两轮（Schema v7 / B 提示词 v0.3→v0.4）仅用 `mimo-v2.6-flash`（隔离临时目录、单端点无 fallback/third、context 65536 / max_output 16384 / summary cap 16384 / compact ratio 0.35、无步骤上限、threshold=50），3 个由旧会话真人原话种子组成的回合全部 completed：r1 发现用户画像漏抽、书本提示词混入书友未表态观点与单轮习惯推断；v0.4 修订后 r2（全新目录）画像 1 条并注入回合3、书本提示词按读者侧边界重新生成、显式 `save_memory` 经本地审批落 explicit 页。完整证据与来源甄别见 [设计报告-v1.md](设计报告-v1.md) §7 与仓库外 `bookfriend-calib-t38/{r1,r2}`。**2026-12-29 后续收口**（Schema v8/提示词 v0.5→v0.6：独立记忆点 + 反哺去 6h 时间门槛 + 管理员记忆点工具 + 档 1 去重）已由确定性契约测试覆盖（17 例先红后绿 + 全量 955 用例），并已于 2026-12-30 用 mimo-v2.6-flash 真模型重跑 r3 通过（3 回合 completed 合计 1259.7s；8 次压缩/8 个任务 applied；wiki 4、画像 2、独立记忆点 3、书本提示词 v3；turn2 注入 book-prompt/memory-points/wiki-index，turn3 注入四类上下文；遗留发现：周伯通页证据链引用了一条书友正式回复 msg7 而非读者原话）；思考模型无步骤上限时的长工具循环属通用 harness 能力，不在记忆系统范围。
- **本次变更与决策**：T0-1 冷却存储 SQLite 化、T1-1 事件驱动摄入 + Schema v5、T2-1 Schema v6 去 FTS5/jieba 结构化翻阅、T2-2/T2-3/T3-1–T3-7 Schema v7 画像/书本提示词反哺/压缩任务/删除清理/改名、T4-1 harness 等待事件化、T4-2 文档重写、T3-8 mimo-only 校准（DEC-030）、T3-8 收口 Schema v8 独立记忆点 + 反哺去时间门槛 + 提示词 v0.5 + 管理员 15 工具白名单（DEC-031）；详见 [memory-sqlite-migration.md](memory-sqlite-migration.md) §10–§14、决策 [DEC-027](project/decisions.json)/DEC-028/DEC-029/DEC-030/DEC-031、[设计报告-v1.md](设计报告-v1.md) §7；AI 编码审查整改（surface 折叠单一实现、仓储协议直调、测试替身出生产包、宽泛捕获收窄、魔数登记、测试去盲睡/去宽断言）见 [ai-coding-review.md](ai-coding-review.md) §2.7 与 DEC-032；暂缓项施工（抽取事务拆编排器、create_novel_domain/register_*_tools/create_app 拆构建与注册函数、工具助手合并、JSON 解析统一、B 提示词档 1 去重升 v0.6）见 §2.8、[ai-coding-remediation-plan.md](ai-coding-remediation-plan.md) §9 与 DEC-033；剩余候选清零（`_admin_call`、worker 报告直读、渲染预算合并、去盲睡）与 61 处 `except …: pass` 审计（43 处补日志、18 处受控惯用法登记）见 [ai-coding-review.md](ai-coding-review.md) §2.9 与 DEC-034。全仓 ≥120 行函数清零（43→0，最长 119 行）见 [ai-coding-review.md](ai-coding-review.md) §2.10 与 DEC-035。真模型已于 2026-12-30 以 mimo-v2.6-flash 重跑 r3（v0.6/Schema v8）通过，详见 [设计报告-v1.md](设计报告-v1.md) §7 末行与仓库外 `bookfriend-calib-t38/r3`；前端本轮未改动、未复跑；提示词档 2 未做；工作树未提交。

## 1. 运行方式与分层

- 自动测试不调用真实付费 LLM、不访问外网：使用 scripted/fake adapter、本机回环假 provider 或 `frontend/e2e/fixture_server.py`。
- 本地默认后端测试建议显式设置 `BOOKFRIEND_MEMORY_ENABLED=false`（避免 app 级测试读取本地 `.env` 的真实模型配置）；CI 的 `backend` / `backend-windows` / `e2e` 同样设置。
- SQLite 记忆契约测试在 `tmp_path` 临时库上运行（`tests/acceptance/test_memory_sqlite_contracts.py`），不依赖任何外部服务或环境变量。
- 真实模型/浏览器验收需本地 `.env`/数据，证据放仓库外，结果只在本文件登记，不记录密钥。

## 2. 测试地图

### Python（`tests/`，65 文件 = 38 常规 + 27 独立验收；959 用例）

- **独立验收层 `tests/acceptance/`（22 文件 / 775 用例）**：
  - 记忆（SQLite Schema v8，独立记忆点 + 结构化翻阅）：`test_memory_p11_foundation_contracts.py`（常量/配置/异常/InMemory 仓储/对账）、`test_memory_p12_wiki_contracts.py`（WikiStore 与事务）、`test_memory_p13_extract_worker_contracts.py`（校验器/提示词/extractor/worker）、`test_memory_p14_retrieval_contracts.py`（结构化翻阅契约 ConversationRecallEngine/WikiBrowseEngine，按 InMemory 与 SQLite 双实现参数化）、`test_memory_p15_surface_contracts.py`（工具/目录/HTTP/装配）、`test_memory_sqlite_contracts.py`（SQLite schema/约束/FK/事务/显式保护/复习候选）。
  - V3 增补与记忆管理员：`test_memory_v3_lifecycle_contracts.py`（91，证据链/wiki 关键词检索/复习休眠/worker/HTTP/facade）、`test_memory_admin_contracts.py`（80，常量/policy 元数据与工具白名单/上下文抑制/InMemory `admin_*`/门面校验/7 工具/装配/HTTP 管理员会话）。
  - 其他：`test_project_knowledge_contracts.py`（76，认知索引 CLI/注册表/生成物/基准黑盒）、`test_novel_rule_atomic_contracts.py`（9）、`test_session_artifact_cleanup_contracts.py`（11）、`test_local_state_observability_contracts.py`（22）、`test_fallback_usage_compaction_contracts.py`（12）、`test_backup_restore_contracts.py`、`test_cross_process_lock_contracts.py`、`test_eval_case_contracts.py`、`test_http_message_pagination.py`、`test_http_compact_resume_contracts.py`、`test_instructions_contract.py`、`test_message_source_classification.py`、`test_novel_link_escape_contracts.py`、`test_search_query_cache_contracts.py` 等。
- **常规层**：架构边界（`test_architecture_boundaries.py`：依赖方向、`shared_contracts` 纯 stdlib 叶子、PEP 562 懒加载子进程断言等）、harness 边界、standards/config、事件修复、读模型、压缩不变量、agent 生命周期、工具审批/预算、LLM 恢复与适配器、本地 HTTP/SSE/安全/会话生命周期、备份/artifacts、书友域导入/规则/搜索缓存/跨进程锁/CLI/API/评测/验收、`test_memory_runtime_regressions.py` 等。
- **SQLite 集成/契约层**（`tests/acceptance/test_memory_sqlite_contracts.py` + `test_memory_production_path_contracts.py` + `test_memory_event_driven_ingest_contracts.py`）：schema v5 七表+两 FTS 虚表、v4→v5 迁移、CHECK/FK 约束、`schema_version` 守卫、事务回滚、游标幂等/偏移增量/截断回退、事件驱动 worker/lifecycle 监听、默认 SQLite 冷却存储与端到端阈值抽取、抽取原子性、explicit 保护、管理员 7 操作、复习候选窗口、FTS 同步。

### 前端 Vitest（`frontend/tests/`，36 文件 / 187 用例）

- API/纯逻辑：`api/{client,novel,sessionList}`、`lib/{citations,errorGuidance,helpers,sessionExport,sessionState,stream,threadPagingReducer,threadReducer}`。
- 通用组件/壳/交互：`components/{Markdown,ToolViews}`、`features/{AppFlows,Composer,ContextUsage,DegradationVisibility,Inspector,ModelSelect,Sidebar,Thread,ThreadPaging,ThreadConnection,ToolCard,Topbar,useStickToBottom,WorkspaceExport}`。
- 书友与记忆管理员：`features/{NovelApp,NovelCitation,NovelImport,NovelUtils,NovelMemoryToolLabels}`、`MemoryAdminApp`（6 例：阻断/重试/范围选择/metadata/已有会话/创建失败）、`MemoryAdminApprovalPreview`（9 例：9 个管理写工具中文预览/原始参数折叠/审批回调 + `save_note`/`save_memory` 回归）、`MemoryAdminToolLabels`（2 例：15 工具准备态中文标签）。

### Playwright E2E（`frontend/e2e/`，8 spec / 14 用例）

`integrity.spec.ts` 2、`interaction.spec.ts` 3、`memory-admin.spec.ts` 2、`memory-tools.spec.ts` 2、`novel-reading.spec.ts` 1、`quality.spec.ts` 1、`shell.spec.ts` 2、`tool-progress.spec.ts` 1。

- `memory-tools.spec.ts`：`search_wiki`（准备态中文标题、只读免审批、结果卡）与 `save_memory`（本地审批卡片、允许一次、写入结果卡）。
- `memory-admin.spec.ts`：`/?memory=1` 落地页范围选择 → 管理员会话范围提示与只读 `list_memory_pages` 工具卡/回复；`update_memory_page` 中文审批预览 → 允许 → 工具卡与回复 → 返回书架验证管理员会话不出现在旧会话、服务端存在 `agentKind/memoryScope`。
- fixture（`fixture_server.py`）：真实 FastAPI + LocalRuntime + SSE + `build_novel_feature` + 脚本化 adapter；E2E-only `_FakeMemoryService`（固定页、`search_wiki` 命中、`explicit_save`、7 个 `admin_*`）不依赖任何外部服务，仅 fixture 注入；`install_test_hooks` 仅注册 test-only 路由，不进生产 app；`playwright.config.ts` 单 worker、固定隔离 `E2E_DATA_DIR`、清理旧数据。

## 3. 真实模型与浏览器验收

- 历史（迁移前 PG+ONNX 时期）：25 轮《射雕英雄传》连续讨论与 5 轮记忆管理员对话（隔离数据目录 + 独立 PG 库 + 真实主模型 + 本机 ONNX int8）；生产库 Schema `v2→v3` 迁移验证。
- 2026-12-29 mimo-only 真实校准（T3-8，当时 Schema v7 / 提示词 v0.3→v0.4）：临时隔离数据目录 + 《射雕英雄传》副本，3 个基于旧会话真人原话的种子回合，两轮跑通「正式回复 → 自动压缩 → 四产物落库 → 上下文注入 → 显式记忆」闭环，证据见设计报告 §7 与仓库外 `bookfriend-calib-t38/{r1,r2}`。后续收口（Schema v8 独立记忆点、反哺去 6h 时间门槛、提示词 v0.5、管理员记忆点工具）已由 17 例新契约 + 全量 949 用例验证，2026-12-30 已用 mimo-v2.6-flash 以现行 v0.6/Schema v8 在全新隔离目录重跑 r3 通过（3 回合 completed、四产物与四类上下文注入见设计报告 §7 末行）；真实数据上的回忆工具（结构化翻阅）质量尚未单独评测；思考模型无步骤上限时的长工具循环属通用 harness 运行时能力，不在记忆系统修改范围。
- 未运行环境：Firefox/WebKit 真实浏览器验收、Linux/macOS 本地实跑（由 CI 覆盖）、多用户/高并发压力测试（产品定位外，未做）。

## 4. 已知边界与待处理

- **项目认知系统边界**（详见 [project/README.md](project/README.md) §8）：静态词法/AST 索引，不做类型推断或运行时行为证明；`impact` 是候选影响面；`context` 是确定性词面匹配；`benchmark` 只验证召回覆盖，不替代真实模型评测与人工评审；契约/决策语义靠人维护。
- **测试与运行环境**：
  - `.env.example` 显式 `HARNESS_INSTRUCTIONS_FILES=off`，根 `AGENTS.md` 不注入运行时；本地 `.env` 不提交。
  - 记忆启用时只依赖 `<data_dir>/memory.sqlite3`（可用 `BOOKFRIEND_MEMORY_DB_PATH` 覆盖），无需 PostgreSQL/pgvector/本地模型；数据目录不可写或建表失败启动 fail-fast。
  - 检索为结构化翻阅（无 FTS5/向量/rerank）：`search_conversation` 按 scope/session_id/role/kind/时间范围游标翻阅对话原话记录（`user/reply/progress`）；`search_wiki` 按 scope/status 游标浏览记忆页清单（active/dormant），由模型阅读返回记录自行判断相关性。
  - 自动测试只使用 fake/scripted adapter、回环假 provider、fixture 假服务或临时 SQLite 库；真实模型验收需本地配置并写回本文件（不记密钥）。
  - Windows 工作树 CRLF：`pnpm format:check` 裸跑会报既有 CRLF 警告，仓库惯例使用 `pnpm exec prettier --check --end-of-line auto .` 或 CI Linux LF。
  - 前端覆盖率使用 `@vitest/coverage-v8`，text/text-summary，无阈值门禁，不落盘 lcov/html。
- **产品/实现边界**：
  - 本地单用户 loopback，无账号/多租户/鉴权/配额计费；不接旧 Java 平台/旧前端。
  - 书友会话固定隐藏子代理/任务工具与管理员专属工具；记忆管理员会话固定 15 工具白名单（13 专属：wiki 页 7 + 记忆点 6；共享只读 2），不读原著正文、不提供直接编辑 wiki/记忆点表单、遗忘仅可恢复、无物理删除。
  - 记忆只索引读者/书友历史对话原话，不索引小说 canon；检索无匹配返回空结果，服务/模型故障显式 `MEMORY_UNAVAILABLE`。
  - 单次 `read_chapter` 不截断，超长由工具输出预算截断落盘；TXT 仅支持自动编码探测（BOM→UTF-8→GB18030）与正则章节规则+样例学习，不支持 PDF/EPUB。
  - 权限/符号链接/锁在 Windows 与 Linux CI 覆盖；TOCTOU 不在威胁模型。
- **技术债**：`tests/test_harness_fixes.py` 体积较大；认知验收单文件较长；`index.json`/`repo-map.md` 体积较大；测试 QueryClient `retry:false` 与生产 `retry:1` 不一致；部分 E2E 使用精确样式/等待；`tools` 无缓存使 check 约数秒；`fetch_unprocessed_batch` 首组不受 `B_BATCH_USER_PROMPT_MAX_CHARS` 约束且 `context_per_message_chars` 未实现；旧 PG 记忆数据不自动迁移。

## 5. CI 与复现

- CI（`.github/workflows/python-ci.yml`）五个 job：
  - `backend`：Ubuntu + Python 3.12，`BOOKFRIEND_MEMORY_ENABLED=false`；ruff、`coverage run -m pytest -q` + `coverage report`（`fail_under=70`）、compileall。
  - `backend-windows`：Windows + Python 3.13；ruff/pytest/compileall，覆盖 `LockFileEx` 与路径差异；`BOOKFRIEND_MEMORY_ENABLED=false`。
  - `knowledge`：Ubuntu + Python 3.12，`python -m tools.project_knowledge check`。
  - `frontend`：pnpm lint / typecheck / test:coverage / format:check / build + `git diff --exit-code -- ../src/bookfriend/local/web`。
  - `e2e`：Chromium (`PLAYWRIGHT_CHANNEL=chromium`)；始终上传报告/结果。
- 本地闭环：

```bash
# 后端
BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q
BOOKFRIEND_MEMORY_ENABLED=false python -m coverage run -m pytest tests -q && python -m coverage report
ruff check src/bookfriend tests tools
python -m compileall -q src/bookfriend tests tools

# 认知资产（代码/测试/契约/决策/文档变化后）
python -m tools.project_knowledge update
python -m tools.project_knowledge check
python -m tools.project_knowledge benchmark

# 前端
cd frontend
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm format:check && pnpm build
pnpm e2e

# 手工评测/验收/运维（需本地 .env；证据放仓库外）
python -m bookfriend.novel_app.eval --cases <cases.jsonl> --book-id <id> --run-dir <dir>
python -m bookfriend.novel_app.acceptance --book-id <id> --cases <bank.jsonl> --case-id <id> --browser
python -m bookfriend.backup export --data-dir data --output <outside.zip>
python -m bookfriend.benchmark [--book-file <external.txt>] [--search-query <term>]
```
