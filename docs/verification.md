# 验证与已知边界快照

本文只记录**最近一次已完成的验证快照、测试地图与当前已知边界**。历史逐轮报告、旧测试计数与已删除的评测计划不再保留在文档树（需要查 git 历史）。测试/构建计数只在本文件维护，其他文档只链接此处。

## 0. 当前快照：R2 环境清理 + 验收缺口补齐 + 覆盖率 provider（2026-12-27，`feat/local-single-user` @ `aa5b41d`，基线 `bc68f90`）

本轮在上一轮（A 配置拆分、非人类消息/前端四处修复）未提交工作树上，按用户“三个都做”继续收口：① 清理本机旧环境残留 ② 补齐 §4 登记的验收缺口（并修复验收新发现的生产缺陷）③ 提交并推 `origin/feat/local-single-user`、盯 CI。测试由 verify-backend/verify-frontend 独立编写与最终验证；生产缺陷由 backend-fix/backend-fix-path 修复；覆盖率 provider 由 frontend-fix 接入；Lead 负责裁决、审阅、独立复核、文档、服务重启与提交。

- **① 环境清理（本地未跟踪环境；`.env`/`data/` 不提交）**
  - `.env` 删除旧 `HARNESS_MEMORY_ENABLED`、`HARNESS_MEMORY_PG_DSN`、`HARNESS_MEMORY_EMBEDDING_API_KEY` 3 个键；现存 `HARNESS_MEMORY_*` 键计数 **0**，保留 `HARNESS_INSTRUCTIONS_FILES=off`。`.env` 仍为未跟踪/忽略文件，不写入文档、不提交、无密钥备份。
  - 删除 `data/memory/`（旧目录含空的 `books/`、`self/.collector_state.json`、`self/SOUL.md`）；`data/` 现余 `harness, library, novel, session-index, sessions, model-selection*.json`。
  - 旧 PostgreSQL 库 `bookfriend_memory`（表 `memory_embeddings/memory_items/memory_meta/memory_migrations/memory_sessions/memory_sources`）终止连接后已 DROP；复查 `%bookfriend%`/`%memory%` 数据库查询为空。`postgresql-x64-18` 服务保留运行、未动其他库；本机未发现 `local-embed` 进程。
- **② 生产缺陷修复（由独立验收暴露）**
  - **评测错误被吞成超时**（`novel_app/eval.py`，backend-fix task-17）：`_turn_finished` 原先只在有 assistant 文本时判完成，模型/适配器错误回合无文本而被等满 timeout，并在 `run_case` 被 cancel 后写成 `timeout`。修复：`retryState.active` 为真时不结束；无 assistant 文本但存在终止性 `lastTurnError` 时可结束；`run_case` 非超时且存在 `lastTurnError` 时置 `status="error"`、`error="<code>: <message>"`；`CONTENT_REFUSED` 自动重试耗尽后同样报 error，重试成功仍 ok；仅真正挂起/无输出无错误才 timeout；setup 异常（`NovelError` 经 `SessionPolicy` 映射为 `LocalError`）记录 `LocalError: ...`。`wait_for_turn` 返回/quiet/子代理逻辑与结果字段未改。契约见 [novel.md](novel.md) §10。
  - **书库/章节路径越界**（`novel/store.py`、`novel/search.py`，backend-fix-path task-18）：真实 junction 测试暴露 `<book>/chapters` 与 `<library>`（及 `novel` 根）指向数据目录外时仍被读取。修复：以 `data_dir.resolve()` 为根校验 `novel`/`novel/library` 归属；`library/<book_id>` 链接越界 `INVALID_BOOK_ID`（list_books 归 errors）；书内 `book.json`/`chapters`/章文件链接越界 `BOOK_CORRUPT`；规则库文件/临时文件越界 `STORAGE_ERROR`；写/导入/清理/删除/规则使用清理均先校验且不跟随链接；`_remove_path`/`cleanup_library` 遇链接 artifact 报 `STORAGE_ERROR` 并保留，真实 artifact 内嵌链接只删链接本身；`search` 指纹扫描前校验 chapters 归属。`_chapter_file_path` 正常章文件快路径仅 `lstat` 级 link 检测、**0 次 `resolve`**（40 章书实测 load_book=9、read=14、search=16 次 resolve，不随章数增长）。契约见 [novel.md](novel.md) §1。
- **② 验收缺口补齐（独立测试）**
  - 后端新增 6 个验收文件、**41 用例**（`tests/acceptance/`）：`test_http_compact_resume_contracts.py` 5（HTTP compact 成功落盘 checkpoint/摘要/续聊与 no-op；resume 404/200 no-op/运行中 409 且不破坏运行）、`test_backup_restore_contracts.py` 15（缺 manifest/坏 JSON/schema/非法 files 条目/重复/缺失/symlink 等 13 组拒绝且无半成品；中途失败回滚；CLI exit 2）、`test_eval_case_contracts.py` 7（模型错误/CONTENT_REFUSED 耗尽/挂起 timeout/缺失书 setup 异常/wait_for_turn 超时与 retry active 不提前结束）、`test_cross_process_lock_contracts.py` 4（真实子进程共享读并发、读阻塞写、写阻塞读、释放可重获）、`test_novel_link_escape_contracts.py` 6（chapters/library/novel 根/book id/book.json/章文件真实 junction/symlink 越界拒绝，外部文件快照不变、不泄漏标记/路径）、`test_search_query_cache_contracts.py` 4（默认 8/100_000 与 LRU 淘汰、超匹配数不缓存查询但仍复用行缓存、分页仍正确）。
  - 前端新增/加强 **10 用例**：`ThreadConnection.test.tsx` 3（`SSE_OVERFLOW` 警告+短延迟重连+新 snapshot 恢复+旧帧不污染；`closed` 显示并停止自动重连，点击“重新连接”恢复；`onerror` 退避重连，与 closed 区分）；`ThreadPaging.test.tsx` +2（loadEarlier 失败返回 false/loadingEarlier 复位/锚点不变/toast 含错误与建议/重试成功；App 层按钮复位与重试）；`WorkspaceExport.test.tsx` 2（历史加载失败 toast“导出会话失败”+busy 复位+不下载+重试成功；下载对象 URL 抛错 toast+重试 Markdown/JSON 成功）；`NovelCitation.test.tsx` +3（章节失败“引用出处无法定位”不读原文；原文读取失败可关闭重开恢复；空结果“未读取到原文”）。
  - E2E 新增 `integrity.spec.ts` **2 用例**（真实 fixture/后端）：坏书目录写入 `E2E_DATA_DIR/novel/library/bad-e2e-book/book.json` → 书架 `role=status` 非阻塞警告、消毒 message、无“书架加载失败”、正常书可开/返回、上传入口可用、body 不含路径探针/JSON，`finally` 清理；`tool-jobs` 隐藏 → fixture-only 路由 `POST /__e2e/sessions/{id}/tool-jobs-notice` 经真实 `Session.append("user/message")` 追加 source.kind=`tool-jobs` notice，页面实时刷新与 reload 后、以及 Markdown 导出均不显示通知文本，人类/助手消息仍可见；GET 会话确认事件确已落盘；原始 JSON 导出按设计保留内部字段，未断言隐藏。
  - 覆盖率 provider：`frontend` 新增 devDependency `@vitest/coverage-v8@^5.1.2`（安装 5.1.2，vitest 未升）、脚本 `pnpm test:coverage`、`vite.config.ts` 仅 `test.coverage`（v8、`text`/`text-summary`、reportsDirectory `./coverage`、include `src/**/*.{ts,tsx}`；无阈值）；CI `frontend` job 单测步骤改为 `pnpm test:coverage`。报告不落盘（text only），`frontend/coverage/` 已在 `.gitignore`。
- **最终验证结果（冻结树；verify-backend task-15 PASS、verify-frontend task-16 PASS；Lead 独立复核）**
  - **后端**：`pytest tests/acceptance -q` → **exit 0，123 passed**（verify 8.99s；Lead 9.96s）；`coverage run -m pytest tests -q` → **exit 0，332 passed**（verify 109.16s / Lead 97.53s；2 条 websockets/uvicorn 第三方 DeprecationWarning，非失败）；`coverage report` → **74%**（TOTAL 21061 stmts / 5442 missed；verify 5441 missed）；`ruff check src/bookfriend tests` exit 0；`compileall -q src/bookfriend tests` exit 0。**44 测试文件 = 35 原有 + 9 独立验收**；332 = 上轮 291 + 本轮 41；123 = 原 82 + 新 41。
  - **前端**：`pnpm lint` exit 0；`pnpm typecheck` exit 0；`pnpm test -- --run` → **exit 0，29 文件 / 151 passed**（verify 15.88s/17.74s；Lead exit 0/15.21s）；`pnpm test:coverage` → **exit 0，29 文件 / 151 passed**，Statements **82.07–82.1%**（2696/2697 of 3285）、Branches **75.19–75.22%**（2550/2551 of 3391）、Functions **85.38%**（637/746）、Lines **85.6%**（2409/2814）；`pnpm exec prettier --check --end-of-line auto .` exit 0；`git diff --check` exit 0。
  - **Playwright E2E 全套**：`pnpm e2e` → **10 passed / 0 failed，6 spec**（verify 49.23s/Playwright 47.4s；Lead 46.8s）：`integrity.spec.ts` 2、`interaction.spec.ts` 3、`novel-reading.spec.ts` 1、`quality.spec.ts` 1（含 12 次 axe 稳态）、`shell.spec.ts` 2、`tool-progress.spec.ts` 1；每轮 axe 17 次（quality 12 + shell 4 + novel-reading 1），serious/critical=0；默认系统 Chrome。
  - **构建产物**：本轮未改生产前端源码；frontend-fix 重跑 `pnpm build` 产物内容/hash 不变（mtime 11:22:45）：`src/bookfriend/local/web/index.html` 1,287 B（sha256 前缀 `776574DB53C2D570`）指向 `assets/index-DKriwWFy.js` **923,956 B**（`2A263CB8ECFBE739`）与 `assets/index-DlOrYaLA.css` **54,074 B**（`39FF322BA5D32E8B`）；旧资产已删除（属上一轮未提交改动，故当前 `git diff` 对 HEAD 仍显示上一轮产物替换；本轮无新增差异）。
  - **本地服务**：按收尾约束停止旧进程（launcher 30456/listener 24044）并重启最终代码与清理后的 `.env`：launcher PID **28876** → 监听 PID **12504**，`127.0.0.1:8000`；`GET /api/health` → **200 `ok:true`**（provider `mimo`、model `mimo-v2.6-flash`、modelConfigured=true、`instructions.files=[]`、`chars=0`）；`GET /` → **200** 且引用 `index-DKriwWFy.js`。日志 `logs/server.out.log` / `logs/server.err.log`（忽略不提交）。
  - **提交与 CI**：本轮改动已由 Lead 提交为 `aa5b41d`（`feat: 收口本地书友验收缺口并修复评测与路径越界`）并推送 `origin/feat/local-single-user`（远端 HEAD 与本地一致；只推当前分支；不含 `.env`/`data/`/日志/临时产物）。GitHub Actions `python-ci` run [52053947953](https://github.com/WhereLee/bookfriend-ai/actions/runs/52053947953) 在该提交上 **四项全绿**：`backend`（Ubuntu 3.12 + coverage 门禁）、`backend-windows`（Windows 3.13）、`frontend`（lint/typecheck/`test:coverage`/format:check/build 产物检查）、`e2e`（Chromium）均 completed/success；Linux 侧实际覆盖 POSIX file symlink/`fcntl.flock` 分支与 Chromium E2E。本文件随后的纯文档提交会再次触发同 workflow。
- **未跑/未验证**：真实付费模型对话/评测、真实浏览器手工验收、Firefox/WebKit/移动设备/多视口/`prefers-color-scheme` 初始浅色；本机 Windows 未实跑 POSIX 分支，但已由上述 Linux CI 覆盖（见 §4）。

## 1. 历史与归档

- 2026-12-27 R1（上一轮）：A 配置拆分（`.env.example`/本地 `.env` `HARNESS_INSTRUCTIONS_FILES=off`，根 `AGENTS.md` 只给开发 agent）、9 种内部用户来源统一分类、前端 `tool-jobs` 隐藏/`AGENT_BUSY` 建议/坏书 errors 归一/审批拒绝安静态；38 测试文件/291 passed、前端 27 文件/141 passed、E2E 5 spec/8 passed（本轮已扩展并覆盖）。
- 2026-12-27 更早：文档/测试清洗（`docs/novel-eval-plan.md` 与旧 `docs/screenshots/` 删除，历史查 git；当时快照 37 文件/212 passed、前端 27 文件/131 passed）。
- 2026-12-26 及更早：旧 v2 拆除、引用/上下文用量功能、旧评测轮次与逐轮细节查 git（如 `4ba4244`、`bc68f90` 及更早提交）。
- 当前评测器口径（`VERIFIER_VERSION=5`、锚点/引文/成本统计、`--rescore-run`、错误/超时判定）见 [novel.md](novel.md) §10。

## 2. 测试地图（只写职责；用例数与结果以 §0 为准）

### Python（`tests/`，44 文件 = 35 原有 + 9 个独立验收）

- **独立验收层 `tests/acceptance/`（9 文件 / 123 用例）**：
  - `test_http_message_pagination.py`（HTTP 尾部窗口 + `before`/`limit` 游标跨页重组、不重不漏、非法 limit 400、缺失会话 404）。
  - `test_instructions_contract.py`（显式 instructions 进 prompt 且 cwd 诱饵 AGENTS 不串入、`off` 禁用、空配置自动发现、`.env.example` 必须 `off` 且该配置不加载 AGENTS、`.gitignore` 排除 `.env` 保留 `!.env.example`）。
  - `test_message_source_classification.py`（9 种内部来源独立字面量构造；标题/投影/Runtime 未加载与已加载路径；`_last_real_user_text`、`first_user_brief_seqs`；合法与畸形事件校验；函数级探针已注明）。
  - `test_http_compact_resume_contracts.py`（真实 TestClient + runtime + scripted adapter：compact 成功 200 `{compacted:true,sessionId}`、JSONL 恰一次 `compaction/start→summary→end`、checkpoint 为 `compact-checkpoint`、摘要进视图/后续 prompt 且原文不回流、继续对话；无压缩区间 no-op `{compacted:false}`；resume 缺失 404 `SESSION_NOT_FOUND` 统一信封、无 pending 200 `resumed:false`、运行中 409 `AGENT_BUSY` retryable=true 且 cancel 后恢复）。
  - `test_backup_restore_contracts.py`（13 组损坏归档参数化：缺 manifest/坏 JSON/schemaVersion=2/files 非 list/entry 非法/size=bool/sha256 过短/重复 path/反斜杠/缺文件/目录冒充文件/symlink 条目/归档重复条目 → ValueError、目标不创建、无 `.restore-*` 残留；force+checksum 中途失败回滚且无 `.pre-restore-*`；CLI 缺 manifest exit 2）。
  - `test_eval_case_contracts.py`（adapter RuntimeError → `status=error` 且 error 含 `UNKNOWN`+`adapter exploded`、不误报 timeout；挂起模型 → timeout 且不挂死；CONTENT_REFUSED 三次自动重试耗尽 → error 含 code+message、calls=3、retryState exhausted；缺失书 setup 异常 → `LocalError`+消息+未调用 adapter；`wait_for_turn` 运行中/retry active/终止性 lastTurnError 三个 stub 回归）。
  - `test_cross_process_lock_contracts.py`（真实子进程 stdin 握手 + 内部 `_data_dir_lock` 协议探针，已注明：两进程同时持共享读；共享读阻塞独占写、释放后可获取；独占写阻塞共享读、释放后可获取；释放后重获独占；严格超时/清理；无 skip/flake）。
  - `test_novel_link_escape_contracts.py`（真实 junction/symlink 自动按平台选择：`chapters` junction → load_book/validate_book/read/search `BOOK_CORRUPT`、list_books errors 且不列出；`library` junction 与 `novel` 根 junction → 全入口 `STORAGE_ERROR` 且不读写外部；`<library>/<book_id>` junction → `INVALID_BOOK_ID` + list_books errors；`book.json`/章文件指外 → `BOOK_CORRUPT`；外部目录快照 sha 前后不变、错误不含路径/标记；finally 清理恢复）。
  - `test_search_query_cache_contracts.py`（默认上限 8/100_000 字面量；小容量下 LRU 淘汰与分页正确、命中提为最近；超 `max_query_matches` 查询不入 query_cache 但仍复用行缓存、不污染；`NovelLibrary` 9 次不同查询后至多保留最新 8 条且分页正确；内部缓存容器探针已注明）。
- 架构/边界守卫：`test_architecture_boundaries.py`、`test_harness_boundaries.py`、`test_novel_service.py`、`test_local_web_ui.py`。
- 内核与标准：`test_standards_config.py`、`test_session_events_repair.py`、`test_session_read_model.py`、`test_compaction_invariants.py`、`test_agent_lifecycle.py`、`test_tools_approval_budget.py`、`test_llm_resilience.py`、`test_llm_adapter_contracts.py`、`test_harness_fixes.py`、`test_local_errors_parity.py`。
- 本地运行时/HTTP/SSE/安全/生命周期：`test_local_features.py`、`test_local_http_sse.py`、`test_local_read_model.py`、`test_local_view_model.py`、`test_local_session_lifecycle.py`、`test_local_sessions_recovery.py`、`test_local_orchestration.py`、`test_local_sse_wake.py`、`test_local_security.py`、`test_artifacts_and_index.py`、`test_backup.py`。
- 书友域：`test_novel_import.py`、`test_novel_rules.py`、`test_novel_reading.py`、`test_novel_service.py`、`test_novel_search_cache.py`、`test_novel_data_safety.py`、`test_novel_cross_process_lock.py`、`test_novel_cli.py`、`test_novel_api.py`、`test_novel_eval.py`、`test_novel_acceptance.py`。

### 前端 Vitest（`frontend/tests/`，29 文件 / 151 用例）

- API 与纯逻辑：`api/{client,novel}`、`lib/{citations,errorGuidance,helpers,sessionExport,sessionState,stream,threadPagingReducer,threadReducer}`。
- 通用组件/壳/交互：`components/{Markdown,ToolViews}`、`features/{AppFlows,Composer,ContextUsage,Inspector,ModelSelect,Sidebar,Thread,ThreadPaging,ThreadConnection,ToolCard,Topbar,useStickToBottom,WorkspaceExport}`。
- 书友产品壳：`features/{NovelApp,NovelCitation,NovelImport,NovelUtils}`。
- R2 新增/加强：`ThreadConnection.test.tsx`（SSE_OVERFLOW/closed/onerror 重连与恢复 3 例）；`WorkspaceExport.test.tsx`（导出历史/下载异常 toast、busy 复位、重试 2 例）；`ThreadPaging.test.tsx`（hook/App 层 loadEarlier 失败与重试 2 例）；`NovelCitation.test.tsx`（章节失败、原文失败重试恢复、空结果 3 例）；`ToolCard.test.tsx`/`ToolViews.test.tsx` 拒绝安静态与普通错误；`sessionExport.test.ts` Markdown“已拒绝”/协议码保留；`NovelApp.test.tsx` 坏书警告；`helpers.test.tsx` 9 种内部来源隐藏；`ToolViews`/`Markdown` 等沿用 R1 断言。

### Playwright E2E（`frontend/e2e/`，6 spec / 10 用例）

- `integrity.spec.ts`（R2 新增 2 例：坏书目录→非阻塞警告/正常书可开/上传入口/无路径 JSON 泄漏；tool-jobs notice 真实事件注入→实时刷新、reload、Markdown 导出不可见，人类/助手消息可见；`finally` 清理坏书）。
- `interaction.spec.ts`（审批允许/拒绝安静态+续答、慢流中断保留并续聊、发送失败保留草稿重试+思考过程展开/折叠）、`novel-reading.spec.ts`（单一阅读体验、刷新持久化）、`quality.spec.ts`（浅深主题、长标题、移动端、界面基调、模型切换、多处 axe）、`shell.spec.ts`（自定义格式/复用/规则移除/移除小说确认框 axe/旧会话只读/有书深链/移动端）、`tool-progress.spec.ts`（慢速 `search_text` 准备行→正式工具卡）。
- **fixture**（`fixture_server.py`）：真实 FastAPI + `LocalRuntime` + SSE + `build_novel_feature`（共享 `NovelLibrary`）+ 脚本化 `FixtureAdapter`（providers `fixture`/`fixture-alt`）+ `save_note` 非只读 fixture 工具（真实书友 4 工具全只读）。`install_test_hooks` 仅注册 test-only 路由 `POST /__e2e/sessions/{id}/tool-jobs-notice`（不进生产 app，不替代 SSE/读模型）；`FailFirstSend` 包装首个含“请模拟发送失败”的 `POST .../messages` 返回 500；`playwright.config.ts` 单 worker、`retries` CI=1、45s 超时、`E2E_PORT` 默认 8231、隔离 `E2E_DATA_DIR`（默认 `%TEMP%\bookfriend-e2e-data`，启动前/退出/兜底清理；不写仓库/`.env`/`data/`）。
- `real-smoke.mjs` 为手工真实浏览器脚本，不被自动 E2E glob 匹配。

## 3. R2 独立验证与红/绿证据

- **顺序**：verify-backend/verify-frontend 先从契约写独立验收并保持失败验收为红；backend-fix/backend-fix-path/frontend-fix 分别完成 eval、路径包含与覆盖率基础设施；Lead 审阅 diff 后宣布冻结；verify-backend（task-15）与 verify-frontend（task-16）在冻结树独立跑全量并均判 **PASS**；Lead 随后独立重跑后端 acceptance + 全量 coverage + ruff/compileall、前端 lint/typecheck/Vitest/coverage/prettier/E2E，结果见 §0。
- **后端红/绿**：
  - eval（task-17）：verify-backend 用 `git archive HEAD` 隔离提取修复前基线运行 `test_eval_case_contracts.py` → **3 failed / 4 passed**（模型错误被误报 timeout；CONTENT_REFUSED 耗尽误报 timeout；终止性 lastTurnError stub 不结束）；修复后 **7 passed**。
  - 路径越界（task-18）：修复前 `test_novel_link_escape_contracts.py` → **4 failed / 2 passed**（chapters junction、library junction、novel 根 junction、book_id junction 在 list_books 未归 errors）；修复后 **6 passed**，其中原 4 红精准转绿，外部快照/错误文案断言全部保留；修复者另以临时 junction 自测 rules/临时文件/artifact 链接/删除/保存/import/cleanup 及 40 章 resolve 计数。
  - 其余新增验收（compact/resume、backup 异常分支、跨进程共享读/独占写、查询缓存上限）在现有实现上首跑即绿（既有行为正确，未捕获产品红）；如实记录，不伪造红。
  - 复跑稳定性：链接越界 + 跨进程锁 10 用例额外连续复跑 2 次均 10 passed；verify-backend 最终 `tests/acceptance` 123 passed（8.99s），Lead 123 passed（9.96s）；全量 332 passed（97.53–109.16s）。冻结窗口内 `src/`、`tests/`、`frontend/`、`docs/`、配置等 329 文件 SHA256 清单前后无变化。
- **前端红/绿**：
  - 坏书警告 E2E：verify-frontend 以临时 detached worktree（旧源+旧 build）回放 `integrity.spec.ts` 坏书用例 → warning 未出现（`element(s) not found`），**exit 1**；新树通过。`tool-jobs` 隐藏 E2E：旧树 body 出现通知文本（`not.toContainText` 19 次重试失败），**exit 1**；新树通过（page/GET 确认事件在真实后端/读模型中，Markdown 导出隐藏）。
  - 其余 Vitest A–D（SSE_OVERFLOW/closed/onerror、loadEarlier 失败、导出失败 toast、NovelCitation 失败/空结果）在现有实现上首跑即绿（既有行为正确，未捕获产品红）；NovelCitation 一条初次失败为测试侧 focus/hover 重开时序，修正为持续失败+重开换成功，未改生产/断言强度。覆盖率 provider 接入后 29 文件/151 用例全绿；无阈值门禁。
  - 新测试审查：新增/修改测试无 `.skip/.only/.todo`、无 `page.route` 冒充真实后端、无源码字符串扫描/自证常量；新增 fixture 路由仅测试用且经真实运行时事件协议；E2E 坏书 `finally` 清理、tool-jobs 无残留；全套 6 spec/10 用例同轮通过无跨 spec 污染。
- **验收测试独立性**：verify-backend 复核期望为契约字面量（未 import 生产常量/来源集合作 expected）、无 `getsource`/skip/xfail/裸异常；内部/函数级探针（`_data_dir_lock`、缓存容器、`wait_for_turn` stub、此前 retry/pin 函数级回归）均注明，不作为唯一主验收；真实 junction 用系统调用构造并在 finally 清理，不 skip（Windows file symlink 无权限，以目录 junction 覆盖同名拒绝；POSIX file symlink 分支由 Linux CI 跑）。
- **归属**：生产代码由 backend-fix（`eval.py`）、backend-fix-path（`store.py`/`search.py`）与 frontend-fix（仅 package/lock/vite coverage/CI，不改源码）完成；测试由 verify-backend/verify-frontend 独立编写；Lead 未改测试换绿，负责口径裁决、审阅、文档、环境清理/服务重启、提交与最终复核。

## 4. 已知边界与待处理

- **环境清理已完成（2026-12-27 R2）**：`.env` 无旧 `HARNESS_MEMORY_*` 键（保留 `HARNESS_INSTRUCTIONS_FILES=off`）；`data/memory/` 不存在；PostgreSQL `bookfriend_memory` 已 DROP、查询为空；PostgreSQL 服务与其他库保留；未发现 `local-embed` 进程。`.env` 仍是本地未跟踪文件，不提交/不记录值。说明：verify-backend 独立 psql 复核因本机 pgpass 认证被拒未能再次查询；DROP 与复查为空为 Lead 使用原 `.env` DSN（不打印）实测结果。
- **运行指令配置**：`.env.example`（tracked）与本地 `.env` 均为 `HARNESS_INSTRUCTIONS_FILES=off`，根 `AGENTS.md` 只给开发 agent。若需产品级运行指令，另建独立文件显式指向，不复用根 `AGENTS.md`；通用空值自动发现行为由 `tests/acceptance/test_instructions_contract.py` 覆盖。
- **本轮已补缺口（不再列为已知缺口）**：HTTP compact 成功/续聊与 resume 错误边界；备份损坏 manifest/缺项/清单不一致分支；评测错误/超时与 `CONTENT_REFUSED` 重试耗尽；跨进程共享读/独占写互斥；真实 junction/符号链接越界；查询缓存上限；坏书警告与 tool-jobs 隐藏 E2E；SSE_OVERFLOW/closed/onerror 重连；loadEarlier/导出失败 toast；NovelCitation 失败/空结果；前端覆盖率 provider。
- **仍存边界/设计取舍**：
  - **路径安全范围**：`data_dir` 自身可为符号链接/junction（以其 resolve 为根）；`novel`/`novel/library` 越界、`<book_id>` 链接越界、书内 `book.json`/`chapters`/章文件链接越界、规则文件越界均拒绝（错误码矩阵见 §0 与 [novel.md](novel.md) §1）。`cleanup_library` 对**链接 artifact** 选择报 `STORAGE_ERROR` 并**保留链接**（不自动移除/不追目标）；真实 artifact 内嵌链接只移除链接本身。校验后路径被外部进程瞬间替换的 TOCTOU 不在本轮威胁模型内；未做文件级 ACL/权限隔离。
  - **POSIX 分支本机未实跑**：本机 Windows 无法以 `os.symlink` 创建 file symlink（WinError 1314），Windows 以 junction 覆盖同一拒绝断言；POSIX 文件 symlink、`fcntl.flock` 路径及 Chromium E2E 已由 `aa5b41d` 的 Linux CI（run 52053947953）实际通过覆盖；本地未实跑。
  - **评测**：`run_case` 模型/适配器错误现返回 `status="error"` 且 error 含 code/message；`CONTENT_REFUSED` 自动重试期间不提前结束，耗尽后 error；仅未输出且无终止错误才 timeout。缺失书等 setup 异常经 `SessionPolicy` 映射为 `LocalError`（error 字符串 `LocalError: ...`，非字面 `NovelError:`，不要求改策略）；自动重试线程异常致 `retryState.active` 永久为真时仍按未完成→最终 timeout；真实付费模型整轮评测未跑。
  - **审批/工具/导出**：`APPROVAL_REJECTED` 仅在 ToolCard 与 Markdown 导出安静显示“已拒绝”（原始 JSON 保留协议码；`TOOL_ABORTED`/aborted 在 Markdown 导出仍按“失败”，未改设计）；真实非拒绝错误仍显示 code/message；原始 JSON 导出保留内部通知/协议字段（E2E 只断言 Markdown/UI 隐藏）；E2E 审批仍只经 fixture `save_note` 触发（真实书友 4 工具全只读）；tool-jobs E2E 依赖 fixture-only 注入路由，非生产 API；坏书 E2E 直写/清理隔离 `E2E_DATA_DIR`，不覆盖真实导入损坏文件。
  - **覆盖率**：provider `@vitest/coverage-v8@5.1.2`，仅 `text`/`text-summary`、reportsDirectory `./coverage` 不落盘、**无阈值门禁**，不生成 lcov/html；`include` 覆盖 `src/**/*.{ts,tsx}`（含未测试的 `main.tsx`/`ErrorBoundary.tsx` 与纯类型 `api/types.ts` 显示 0%）；不同轮次时序相关覆盖 ±0.1% 属正常波动；基线约 Statements 82%、Branches 75%、Functions 85%、Lines 86%。
  - **技术债（未处理，非本轮阻断）**：`tests/test_harness_fixes.py` 仍为巨型白盒回归；测试 QueryClient `retry:false` 与生产 `retry:1` 不一致；部分 E2E 使用 CSS 类名/精确样式/时间等待（含连接测试/完整性刷新 settle 等待与 no-reconnect 观察窗口）；`pnpm format:check` 在 Windows CRLF 有噪声（本地用 `--end-of-line auto`，CI Linux 通过）；`pnpm test:coverage` 与 `pnpm test` 计数相同但需运行两遍时耗时增加。
- **未运行的真实环境验证**：真实付费 LLM 对话/评测、真实浏览器手工 `real-smoke`、Firefox/WebKit、真实移动设备/多视口/`prefers-color-scheme` 初始浅色。自动测试只用 fake/scripted adapter、本机回环假 provider 或前端 fixture；真实模型/浏览器验证需本地 `.env` 手工执行，结果写回本文件（不记录密钥）。

## 5. CI 与复现

- 自动测试不调用真实付费 LLM/外网；真实模型/真实浏览器验证需本地 `.env` 手工执行，结果写回本文件（不记录密钥）。
- CI（`.github/workflows/python-ci.yml`）：`backend`（Ubuntu 3.12；ruff、coverage 门禁 `fail_under=70`、compileall）、`backend-windows`（Windows 3.13；ruff/pytest/compileall）、`frontend`（lint/typecheck/**test:coverage**/format:check/build + `git diff --exit-code -- ../src/bookfriend/local/web` 产物新鲜度）、`e2e`（Chromium + `PLAYWRIGHT_CHANNEL=chromium`，始终上传报告/结果）。R2 代码提交 `aa5b41d` 的远端 CI run [52053947953](https://github.com/WhereLee/bookfriend-ai/actions/runs/52053947953) 四项全部 success；本地等价命令亦全绿（见 §0）。

```bash
python -m pytest tests -q
python -m coverage run -m pytest tests -q && python -m coverage report
ruff check src/bookfriend tests
python -m compileall -q src tests

cd frontend
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm format:check && pnpm build
pnpm test -- --run            # 不收集覆盖率；与 test:coverage 互替
pnpm e2e                      # 默认系统 Chrome；PLAYWRIGHT_BROWSER=firefox|webkit|chromium 可切换；CI 用 PLAYWRIGHT_CHANNEL=chromium
# Windows CRLF 工作树格式检查：pnpm exec prettier --check --end-of-line auto .

# 手工评测/验收/运维（真实模型/真实浏览器需本机 .env；资料/证据放仓库外）
python -m bookfriend.novel_app.eval --cases <cases.jsonl> --book-id <id> --run-dir <dir>
python -m bookfriend.novel_app.acceptance --book-id <id> --cases <bank.jsonl> --case-id <id> --browser
python -m bookfriend.backup export --data-dir data --output <outside.zip>
python -m bookfriend.benchmark [--book-file <external.txt>] [--search-query <term>]
```
