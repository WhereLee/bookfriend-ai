# 验证与已知边界

本文记录当前验证快照、测试地图、已知边界与 CI/复现方式。测试与构建计数只在此维护，其他文档链接到本文，不重复硬编码。

## 0. 当前验证快照

快照日期：2026-12-29（工作树版本；文档整理前的最新全量验证结果）。

- **后端全量**：`BOOKFRIEND_MEMORY_ENABLED=false coverage run -m pytest tests -q` → **996 passed**，用时 356.11s，退出码 0；覆盖率 **TOTAL 25,623 stmts / 6,176 missed / 76%**（门禁 `fail_under=70` 通过）。
- **测试层规模**：`tests/` 57 个测试文件 = 36 个常规 + 21 个独立验收；`tests/acceptance/` 共 21 文件 / 784 收集用例；`tests_pg/` 6 文件（`conftest.py` + 5 个测试文件）/ 92 用例 → **92 passed**，用时 320.92s。
- **静态检查**：`ruff check src/bookfriend tests tools`、`ruff check tests_pg`、`python -m compileall -q src/bookfriend tests tools` 全部通过。
- **前端**：`pnpm lint`、`pnpm typecheck`、`pnpm test:coverage`（**35 文件 / 181 passed**；Statements 80.52% 2989/3712、Branches 73.72% 2766/3752、Functions 83.57% 697/834、Lines 83.92% 2674/3186）、`pnpm format:check`（Windows 工作树按 `pnpm exec prettier --check --end-of-line auto .` 通过）、`pnpm build` 通过；构建产物 `index-BTviGG13.js`（946,912 B）、`index-DANJyBmf.css`（54,371 B）、`index.html`（1,287 B）。
- **Playwright E2E**：8 spec / **14 passed**（系统 Chrome；axe serious/critical = 0）。
- **项目认知**：`python -m tools.project_knowledge update` / `check` → 0 错误；**42 契约 / 25 决策 / 15/15 基准 case / 243 模块 / 2,869 符号 / 33 路由 / 22 工具 / 101 测试文件 / 879 静态用例**；`indexFresh=true`、`generatedFresh=true`。
- **真实模型验收**：
  - 书友 25 轮连续真实对谈（隔离数据目录 + 独立 PG 库 + 真实主模型 + 本机 ONNX 模型）：最终 10 个 active wiki 页（3 user / 7 book；4 explicit / 6 auto），`search_wiki` / `search_conversation` / `save_memory` / `read_wiki_page` 正常；验证了 explicit 保护、证据链与访问强化。
  - 记忆管理员 5 轮真实对话：只读查看 → 审批修改 → 审批回退 → 审批遗忘 → 审批恢复；修订 actor 均为 `memory_admin`，证据保留/复制、explicit 页可恢复遗忘、管理会话不进入书友检索。
  - 生产库 Schema 迁移：`v2 → v3` 自动事务迁移，旧 33 条消息 / 0 页 / 0 修订保留；迁移前备份与烟雾库已按验证流程保存/清理（不随仓库分发）。
- **本次文档整理未重跑**：文档整理只改文档，未改运行代码，因此未重跑上述后端/前端/E2E/真实模型全量；计数以整理前最近一次全量结果为准。

## 1. 运行方式与分层

- 自动测试不调用真实付费 LLM、不访问外网：使用 scripted/fake adapter、本机回环假 provider 或 `frontend/e2e/fixture_server.py`。
- 本地默认后端测试建议显式设置 `BOOKFRIEND_MEMORY_ENABLED=false`（避免 app 级测试读取本地 `.env` 的真实模型/PostgreSQL 配置）；CI 的 `backend` / `backend-windows` / `e2e` 同样设置。
- `tests_pg/` 不在默认 `testpaths` 内；运行时必须设置 `BOOKFRIEND_TEST_PG_DSN` 指向独立测试库（库名必须含 `test`），缺失时收集阶段直接报错、不 skip。
- 真实模型、真实 PG 迁移与浏览器验收均需本地 `.env`/数据，证据放仓库外，结果只在本文件登记，不记录密钥。

## 2. 测试地图

### Python（`tests/`，57 文件 = 36 常规 + 21 独立验收；996 用例）

- **独立验收层 `tests/acceptance/`（21 文件 / 784 用例）**：
  - 记忆 Spec v2：`test_memory_p11_foundation_contracts.py`（67，常量/配置/异常/InMemory 仓储/对账）、`test_memory_p12_wiki_contracts.py`（18，WikiStore 与事务）、`test_memory_p13_extract_worker_contracts.py`（115，校验器/提示词/extractor/worker）、`test_memory_p14_retrieval_contracts.py`（72，ONNX 封装/BM25/RRF/rerank）、`test_memory_p15_surface_contracts.py`（84，工具/目录/HTTP/装配）。
  - V3 增补与记忆管理员：`test_memory_v3_lifecycle_contracts.py`（95，证据链/wiki 混合检索/复习休眠/worker/HTTP/facade）、`test_memory_admin_contracts.py`（80，常量/policy 元数据与工具白名单/上下文抑制/InMemory `admin_*`/门面校验/7 工具/装配/HTTP 管理员会话）。
  - 其他：`test_project_knowledge_contracts.py`（76，认知索引 CLI/注册表/生成物/基准黑盒）、`test_novel_rule_atomic_contracts.py`（9）、`test_session_artifact_cleanup_contracts.py`（11）、`test_local_state_observability_contracts.py`（22）、`test_fallback_usage_compaction_contracts.py`（12）、`test_backup_restore_contracts.py`、`test_cross_process_lock_contracts.py`、`test_eval_case_contracts.py`、`test_http_message_pagination.py`、`test_http_compact_resume_contracts.py`、`test_instructions_contract.py`、`test_message_source_classification.py`、`test_novel_link_escape_contracts.py`、`test_search_query_cache_contracts.py` 等。
- **常规层**：架构边界（`test_architecture_boundaries.py`：依赖方向、`shared_contracts` 纯 stdlib 叶子、PEP 562 懒加载子进程断言等）、harness 边界、standards/config、事件修复、读模型、压缩不变量、agent 生命周期、工具审批/预算、LLM 恢复与适配器、本地 HTTP/SSE/安全/会话生命周期、备份/artifacts、书友域导入/规则/搜索缓存/跨进程锁/CLI/API/评测/验收、`test_memory_runtime_regressions.py` 等。
- **真实 PG 集成层 `tests_pg/`（6 文件 / 92 用例）**：`conftest.py`（临时库工厂、DSN 校验）、`test_pg_schema_contracts.py`（7，v3 七表/约束/索引/证据表/版本）、`test_pg_repo_sql.py`（25，PgMemoryRepo 全方法/事务回滚/乐观锁/explicit/向量检索/统计/BM25 语料）、`test_pg_memory_regressions.py`（1，unembedded 统计只算 user/reply）、`test_pg_memory_v3_contracts.py`（25，v1→v2 迁移、wiki 向量/证据/复习）、`test_pg_memory_admin_contracts.py`（34，v3/迁移/7 个 `admin_*` 方法）。

### 前端 Vitest（`frontend/tests/`，35 文件 / 181 用例）

- API/纯逻辑：`api/{client,novel,sessionList}`、`lib/{citations,errorGuidance,helpers,sessionExport,sessionState,stream,threadPagingReducer,threadReducer}`。
- 通用组件/壳/交互：`components/{Markdown,ToolViews}`、`features/{AppFlows,Composer,ContextUsage,DegradationVisibility,Inspector,ModelSelect,Sidebar,Thread,ThreadPaging,ThreadConnection,ToolCard,Topbar,useStickToBottom,WorkspaceExport}`。
- 书友与记忆管理员：`features/{NovelApp,NovelCitation,NovelImport,NovelUtils,NovelMemoryToolLabels}`、`MemoryAdminApp`（6 例：阻断/重试/范围选择/metadata/已有会话/创建失败）、`MemoryAdminApprovalPreview`（7 例：5 个管理写工具中文预览/原始参数折叠/审批回调 + `save_note`/`save_memory` 回归）、`MemoryAdminToolLabels`（2 例：9 工具准备态中文标签）。

### Playwright E2E（`frontend/e2e/`，8 spec / 14 用例）

`integrity.spec.ts` 2、`interaction.spec.ts` 3、`memory-admin.spec.ts` 2、`memory-tools.spec.ts` 2、`novel-reading.spec.ts` 1、`quality.spec.ts` 1、`shell.spec.ts` 2、`tool-progress.spec.ts` 1。

- `memory-tools.spec.ts`：`search_wiki`（准备态中文标题、只读免审批、结果卡）与 `save_memory`（本地审批卡片、允许一次、写入结果卡）。
- `memory-admin.spec.ts`：`/?memory=1` 落地页范围选择 → 管理员会话范围提示与只读 `list_memory_pages` 工具卡/回复；`update_memory_page` 中文审批预览 → 允许 → 工具卡与回复 → 返回书架验证管理员会话不出现在旧会话、服务端存在 `agentKind/memoryScope`。
- fixture（`fixture_server.py`）：真实 FastAPI + LocalRuntime + SSE + `build_novel_feature` + 脚本化 adapter；E2E-only `_FakeMemoryService`（固定页、`search_wiki` 命中、`explicit_save`、7 个 `admin_*`）不依赖 PG/ONNX，仅 fixture 注入；`install_test_hooks` 仅注册 test-only 路由，不进生产 app；`playwright.config.ts` 单 worker、固定隔离 `E2E_DATA_DIR`、清理旧数据。

## 3. 真实模型与浏览器验收

- 25 轮《射雕英雄传》连续讨论与 5 轮记忆管理员对话均使用隔离数据目录与独立 PG 库，真实模型 + 本机 ONNX int8；覆盖只读解释、显式写入、自动抽取、证据链、检索、复习/休眠与管理员审批写操作。
- 生产库 Schema v3 迁移验证：`v2→v3` 保留原有 33 条消息与全部表/约束，`memory_wiki_revisions.actor` 放行 `memory_admin`；启动后 `/api/health`、`/`、`/api/memory/status` 正常。
- 未运行环境：Firefox/WebKit 真实浏览器验收、Linux/macOS 本地实跑（由 CI 覆盖）、多用户/高并发压力测试（产品定位外，未做）。

## 4. 已知边界与待处理

- **项目认知系统边界**（详见 [project/README.md](project/README.md) §8）：静态词法/AST 索引，不做类型推断或运行时行为证明；`impact` 是候选影响面；`context` 是确定性词面匹配；`benchmark` 只验证召回覆盖，不替代真实模型评测与人工评审；契约/决策语义靠人维护。
- **测试与运行环境**：
  - `.env.example` 显式 `HARNESS_INSTRUCTIONS_FILES=off`，根 `AGENTS.md` 不注入运行时；本地 `.env` 不提交。
  - 记忆启用时依赖本机 PostgreSQL + pgvector 与本地 ONNX 模型（默认路径见 `memory/constants.py`，可用环境变量覆盖）；缺配置 fail-fast 启动失败。
  - 自动测试只使用 fake/scripted adapter、回环假 provider 或 fixture 假服务；真实模型/真实 PG 验收需本地配置并写回本文件（不记密钥）。
  - Windows 工作树 CRLF：`pnpm format:check` 裸跑会报既有 CRLF 警告，仓库惯例使用 `pnpm exec prettier --check --end-of-line auto .` 或 CI Linux LF。
  - 前端覆盖率使用 `@vitest/coverage-v8`，text/text-summary，无阈值门禁，不落盘 lcov/html。
- **产品/实现边界**：
  - 本地单用户 loopback，无账号/多租户/鉴权/配额计费；不接旧 Java 平台/旧前端。
  - 书友会话固定隐藏子代理/任务工具与管理员专属工具；记忆管理员会话固定 9 工具白名单，不读原著正文、不提供直接编辑 wiki 表单、遗忘仅可恢复、无物理删除。
  - 记忆只索引读者/书友历史对话原话，不索引小说 canon；检索无匹配返回空结果，服务/模型故障显式 `MEMORY_UNAVAILABLE`。
  - 单次 `read_chapter` 不截断，超长由工具输出预算截断落盘；TXT 仅支持自动编码探测（BOM→UTF-8→GB18030）与正则章节规则+样例学习，不支持 PDF/EPUB。
  - 权限/符号链接/锁在 Windows 与 Linux CI 覆盖；TOCTOU 不在威胁模型。
- **技术债**：`tests/test_harness_fixes.py` 体积较大；认知验收单文件较长；`index.json`/`repo-map.md` 体积较大；测试 QueryClient `retry:false` 与生产 `retry:1` 不一致；部分 E2E 使用精确样式/等待；`tools` 无缓存使 check 约数秒。

## 5. CI 与复现

- CI（`.github/workflows/python-ci.yml`）六个 job：
  - `backend`：Ubuntu + Python 3.12，`BOOKFRIEND_MEMORY_ENABLED=false`；ruff、`coverage run -m pytest -q` + `coverage report`（`fail_under=70`）、compileall。
  - `backend-windows`：Windows + Python 3.13；ruff/pytest/compileall，覆盖 `LockFileEx` 与路径差异；`BOOKFRIEND_MEMORY_ENABLED=false`。
  - `postgres-integration`：Ubuntu + `pgvector/pgvector:pg17` service；`BOOKFRIEND_MEMORY_ENABLED=false`、`BOOKFRIEND_TEST_PG_DSN` 指向 `bookfriend_memory_test`，运行 `pytest tests_pg -q`（0 skip）。
  - `knowledge`：Ubuntu + Python 3.12，`python -m tools.project_knowledge check`。
  - `frontend`：pnpm lint / typecheck / test:coverage / format:check / build + `git diff --exit-code -- ../src/bookfriend/local/web`。
  - `e2e`：Chromium (`PLAYWRIGHT_CHANNEL=chromium`)；始终上传报告/结果。
- 本地闭环：

```bash
# 后端
BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q
BOOKFRIEND_MEMORY_ENABLED=false python -m coverage run -m pytest tests -q && python -m coverage report
BOOKFRIEND_MEMORY_ENABLED=false BOOKFRIEND_TEST_PG_DSN=postgresql://postgres:<密码>@127.0.0.1:5432/bookfriend_memory_test python -m pytest tests_pg -q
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
