# 验证与已知边界快照

本文只记录**最近一次已完成的验证快照、测试地图与当前已知边界**。历史逐轮报告、旧测试计数与已删除的评测计划不再保留在文档树（需要查 git 历史）。测试/构建计数只在本文件维护，其他文档只链接此处。

## 0. 当前快照：R3 项目认知系统落地（2026-12-27，`feat/local-single-user` @ `21c0425` + 本轮改动）

R3 按用户“那你就做吧”实现完整**项目认知系统**，并落实“每次编码之后必须做相关更新”的纪律：代码/测试/契约/决策变化 → 更新 owner 文档、契约/决策注册表、测试与验证快照 → `update` 重建事实层 → `check` 校验 → CI `knowledge` 门禁。系统只在开发工具层，零第三方依赖、不新增运行时/前端依赖、不调用外部模型、不被 `src/bookfriend/` 导入。设计、CLI、schema 与边界见 [project/README.md](project/README.md)。

- **交付物**
  - 事实层/查询/编译/校验：`tools/`（20 个 Python 文件 / 6,827 行；其中 `tools/project_knowledge/` 19 个 / 6,826 行；纯标准库；`python -m tools.project_knowledge`）。实现 Python AST + 前端静态声明/导入/词法引用提取、路由/工具/事件来源常量、测试映射、注册表与链接校验、`impact`、L0–L3 `context`、`benchmark`、`update`/`check`。
  - 意图层：`docs/project/contracts.json` **27 契约**（5 条 `core`；锚定 owner 文档真实标题，code/tests 模式全部命中真实文件）；`docs/project/decisions.json` **14 条 accepted 决策**（补录 2026-12-27，含来源；`supersedes` 支持已校验）；`docs/project/benchmark-cases.json` **9 个自然语言理解基准**。
  - 生成物（`update` 重建，不手改）：`docs/project/generated/index.json` **1,853,549 B**（sha256 `d9574cae…098d`）、`repo-map.md` **83,054 B / 574 行**（sha256 `9385b94d…0889`）、`manifest.json` **466 B**（sha256 `ec70ff39…e720`）；`sourceFingerprint=37fbaafb8ead477c2e5ef01c7e16b1c05f06724db7de5108b263e7be3b2a135b`（输入 307 文件；LF、相对 POSIX 路径、无时间戳/绝对路径/提交号，单尾换行）。
  - 索引规模：**210 模块**（138 Python + 72 前端）、**2,398 符号**、**4,376 调用/引用候选边**（Python AST 3,481 + 前端词法 895）、**27 路由**、**11 工具**、**2 事件来源常量**（`CONTEXT_SOURCE_KINDS` 6 值 / `INTERNAL_USER_SOURCE_KINDS` 9 值含 `tool-jobs`）、**81 测试文件 / 470 静态用例标题**（含 `frontend/e2e/fixture_server.py` 测试支持条目 `python/e2e`；与运行期 pytest/Vitest 计数口径不同）、**240 testTargets**。
  - 工作流/文档集成：`AGENTS.md` 阅读路由 + 每次编码后硬性更新步骤；`README.md` 命令/CI/认知纪律；`docs/architecture.md` §8/§10；`frontend/README.md` 维护清单；`.github/workflows/python-ci.yml` 新增 **`knowledge` job**（`python -m tools.project_knowledge check`），`backend`/`backend-windows` 的 ruff/compileall 覆盖 `tools/`，pytest 包含认知验收。
- **验证结果（同一工作树）**
  - **Lead 独立复核**：认知验收 `pytest tests/acceptance/test_project_knowledge_contracts.py -q` → **76 passed**（68.51s）；全量后端 `coverage run -m pytest tests -q` → **408 passed**，2 条第三方 DeprecationWarning（websockets/uvicorn，非失败），144.72s；coverage **74%**（TOTAL 21,061 stmts / 5,445 missed）；`ruff check src/bookfriend tests tools` exit 0；`compileall -q src/bookfriend tests tools` exit 0；`check --json` → `ok=true, errors=[], indexFresh=true, generatedFresh=true`，基准 **9/9**。前端回归：`pnpm lint`/`typecheck`/`test -- --run`（29 文件 / **151 passed**）/`prettier --check --end-of-line auto .` 全部 exit 0；全套 `pnpm e2e` **10 passed / 6 spec**（40.7s，系统 Chrome，无前端/后端运行时源码改动）；构建产物未变（`index-DKriwWFy.js` 923,956 B / `index-DlOrYaLA.css` 54,074 B / `index.html` 1,287 B）。
  - **verify-knowledge 最终验证（task-22 重验，冻结窗口 21:05:40–21:11:12，集成修复后）PASS**：认知验收 **76 passed**（72.31s）；全量 **408 passed**（144.62s；coverage TOTAL 21,061 / 5,451 missed / 74%）；ruff/compileall exit 0；`check`/`benchmark 9/9`/`overview`/`impact --changed`（34 changedFiles → 3 契约 / 5 决策 / 4 测试 / 5 reminders）全通过；在干净临时副本（无 `.git`/`.env`/data）删生成物重建，三产物与冻结版**逐字节一致**且二次 update 幂等；冻结窗口内 371 个受控文件快照 **added=[]/removed=[]/changed=[]**；生成物 2,969 个 path 字段全部相对/允许前缀/无敏感目录，无绝对路径/密钥，全 LF；验收测试无 skip/xfail/源码扫描/内部 import。冻结哈希：index `d9574cae…098d`、repo-map `9385b94d…0889`、manifest `ec70ff39…e720`、测试 `fa7da8b6…d92ca`。
  - **计数**：pytest **45 测试文件 = 35 常规 + 10 验收**（原 44 + 认知验收 1）；**408 = 332 + 76**；验收收集 **199 = 123 + 76**；静态索引 81 测试文件 = 45 Python test_*.py + `frontend/e2e/fixture_server.py` + 29 前端 unit + 6 e2e spec。
  - **耗时**（Lead/impl 实测）：`update` 约 5.2s、`check` 约 4.6–5.0s、`benchmark` 约 4.8s、`context` 约 3.8s、`impact runtime.py` 约 4.2s；全量 `check` 无缓存，重复构建索引（按设计）。
  - **本地服务**：按收尾约束停旧（28876/12504）并重启：launcher PID **20336** → 监听 PID **22620**，`127.0.0.1:8000`；`GET /api/health` → **200 `ok:true`**（provider `mimo` / model `mimo-v2.6-flash`，`instructions.files=[]`、`chars=0`）；`GET /` → 200 且引用 `index-DKriwWFy.js`。
  - **提交与 CI**：R3 改动由 Lead 提交为 `d7c4ba4`（`feat: 落地项目认知系统与每次编码后的知识更新门禁`）并推送 `origin/feat/local-single-user`（只推当前分支；不含 `.env`/`data/`/日志/临时上下文包）。首轮 GitHub Actions run [52113839281](https://github.com/WhereLee/bookfriend-ai/actions/runs/52113839281)：`knowledge`、`backend`、`frontend`、`e2e` 均 success；`backend-windows` **唯一失败** `test_real_repo_check_passes_and_generated_artifacts_are_fresh` 的 `_assert_manifest_hashes`（raw SHA-256）。根因：Windows autocrlf 检出把生成物 LF 转 CRLF，工作树 raw bytes 哈希 `8e5937…` ≠ manifest 中 LF 哈希 `d957…`；工具 `check`（换行归一）本身通过。修复：`.gitattributes` 增加 `docs/project/generated/* text eol=lf linguist-generated=true`，固定生成物在任何 checkout 都是 LF（blob 与 manifest 哈希一致，`git check-attr`/`git ls-files --eol` 已核）；验收测试未放宽。修复提交 `e3adcaa`（`fix: 固定项目认知生成物 LF 检出，修复 Windows CI 哈希漂移`）推送后，GitHub Actions run [52114421105](https://github.com/WhereLee/bookfriend-ai/actions/runs/52114421105) **五项全绿**：`backend`、`backend-windows`、`knowledge`、`frontend`、`e2e` 均 completed/success；本文件随后的纯文档提交会再次触发同 workflow。
- **未跑/未验证**：真实付费模型评测/真实模型理解基准、真实浏览器手工验收、Firefox/WebKit/移动设备；Linux 上本轮未本地实跑（由远端 CI 的 `knowledge`/backend/e2e 覆盖，见 §4/§5）。

## 1. 历史与归档

- 2026-12-27 R2：清理旧环境残留（`.env` 旧 memory 键、`data/memory/`、PostgreSQL `bookfriend_memory`）；补齐 41 个后端 + 10 个前端验收与 2 个真实后端 E2E；修复 `eval.run_case` 吞模型错误误报超时、`novel/store.py` library/chapters junction 越界；接入 `@vitest/coverage-v8` 与 CI `test:coverage`；提交 `aa5b41d` + 文档 `21c0425`，CI run 52053947953/52054213056 四项全绿（后端 332 passed / 74%；前端 29 文件 151；E2E 6 spec 10；详见 git 历史与本文件旧版）。
- 2026-12-27 R1：A 配置拆分（`.env`/`.env.example` `HARNESS_INSTRUCTIONS_FILES=off`、根 `AGENTS.md` 只给开发 agent）、9 种内部用户来源统一分类、前端 `tool-jobs` 隐藏/`AGENT_BUSY`/坏书 errors 归一/审批拒绝安静态；38 测试文件/291 passed、前端 27/141、E2E 5 spec/8。
- 2026-12-27 更早：文档/测试清洗（`docs/novel-eval-plan.md` 与旧 `docs/screenshots/` 删除，历史查 git）。
- 2026-12-26 及更早：旧 v2 拆除、引用/上下文用量、旧评测轮次与逐轮细节查 git（如 `4ba4244`、`bc68f90` 及更早提交）。当前评测器口径见 [novel.md](novel.md) §10。

## 2. 测试地图（只写职责；用例数与结果以 §0 为准）

### Python（`tests/`，45 文件 = 35 常规 + 10 独立验收）

- **独立验收层 `tests/acceptance/`（10 文件 / 199 运行期用例）**：
  - `test_project_knowledge_contracts.py`（R3 新增，76 用例 / 3,076 行（2,752 非空行）；独立黑盒 CLI 验收：真实仓库只读事实/注册表/生成物/基准抽查；临时 fixture 的 update→check→stale→update、幂等/确定性/CRLF 归一、注册表/锚点/决策/基准/坏链接负例、update 失败不覆盖、find/module/symbol/contract/decision/impact（含 git `--changed`）/context L0–L3/`--output` 字节一致/benchmark/usage exit2、只读快照）。
  - `test_http_message_pagination.py`（HTTP 尾部窗口 + `before`/`limit` 游标跨页重组、不重不漏、非法 limit 400、缺失会话 404）。
  - `test_instructions_contract.py`（显式 instructions 进 prompt 且 cwd 诱饵 AGENTS 不串入、`off` 禁用、空配置自动发现、`.env.example` 必须 `off` 且该配置不加载 AGENTS、`.gitignore` 排除 `.env` 保留 `!.env.example`）。
  - `test_message_source_classification.py`（9 种内部来源独立字面量构造；标题/投影/Runtime；`_last_real_user_text`、`first_user_brief_seqs`；合法与畸形事件校验；函数级探针已注明）。
  - `test_http_compact_resume_contracts.py`（HTTP compact 成功 200/一次 `compaction/start→summary→end`/checkpoint/续聊与 no-op；resume 404 `SESSION_NOT_FOUND` 信封、无 pending 200 `resumed:false`、运行中 409 `AGENT_BUSY` retryable=true 且 cancel 后恢复）。
  - `test_backup_restore_contracts.py`（13 组损坏归档参数化拒绝且无半恢复残留；force+checksum 中途失败回滚；CLI 缺 manifest exit 2）。
  - `test_eval_case_contracts.py`（适配器 RuntimeError → `status=error` 含 code+message；挂起 timeout；CONTENT_REFUSED 耗尽 → error/calls=3/retryState exhausted；缺失书 → `LocalError`；wait_for_turn 运行中/retry active/终止性错误 stub）。
  - `test_cross_process_lock_contracts.py`（真实子进程共享读并发、读阻塞写、写阻塞读、释放可重获；严格清理）。
  - `test_novel_link_escape_contracts.py`（真实 junction/symlink：chapters/library/novel 根/book_id/book.json/章文件越界正确错误码、外部快照不变、list_books errors 归位；finally 清理；POSIX 文件 symlink 分支由 Linux CI 覆盖）。
  - `test_search_query_cache_contracts.py`（8/100_000 上限、LRU、超匹配数不入查询缓存仍复用行缓存、分页正确、默认缓存最多 8 条）。
- 架构/边界守卫：`test_architecture_boundaries.py`、`test_harness_boundaries.py`、`test_novel_service.py`、`test_local_web_ui.py`。
- 内核与标准：`test_standards_config.py`、`test_session_events_repair.py`、`test_session_read_model.py`、`test_compaction_invariants.py`、`test_agent_lifecycle.py`、`test_tools_approval_budget.py`、`test_llm_resilience.py`、`test_llm_adapter_contracts.py`、`test_harness_fixes.py`、`test_local_errors_parity.py`。
- 本地运行时/HTTP/SSE/安全/生命周期：`test_local_features.py`、`test_local_http_sse.py`、`test_local_read_model.py`、`test_local_view_model.py`、`test_local_session_lifecycle.py`、`test_local_sessions_recovery.py`、`test_local_orchestration.py`、`test_local_sse_wake.py`、`test_local_security.py`、`test_artifacts_and_index.py`、`test_backup.py`。
- 书友域：`test_novel_import.py`、`test_novel_rules.py`、`test_novel_reading.py`、`test_novel_service.py`、`test_novel_search_cache.py`、`test_novel_data_safety.py`、`test_novel_cross_process_lock.py`、`test_novel_cli.py`、`test_novel_api.py`、`test_novel_eval.py`、`test_novel_acceptance.py`。

### 前端 Vitest（`frontend/tests/`，29 文件 / 151 用例；R3 未改前端）

- API/纯逻辑：`api/{client,novel}`、`lib/{citations,errorGuidance,helpers,sessionExport,sessionState,stream,threadPagingReducer,threadReducer}`。
- 通用组件/壳/交互：`components/{Markdown,ToolViews}`、`features/{AppFlows,Composer,ContextUsage,Inspector,ModelSelect,Sidebar,Thread,ThreadPaging,ThreadConnection,ToolCard,Topbar,useStickToBottom,WorkspaceExport}`。
- 书友产品壳：`features/{NovelApp,NovelCitation,NovelImport,NovelUtils}`。
- R2 新增/加强：SSE_OVERFLOW/closed/onerror 重连；导出历史/下载异常与重试；loadEarlier 失败/重试；NovelCitation 章节/原文失败、空结果；审批拒绝安静态与普通错误；`tool-jobs` 过滤；坏书 errors 警告。

### Playwright E2E（`frontend/e2e/`，6 spec / 10 用例；R3 未改 E2E）

- `integrity.spec.ts`（坏书警告 + tool-jobs 隐藏 2 例）、`interaction.spec.ts` 3、`novel-reading.spec.ts` 1、`quality.spec.ts` 1、`shell.spec.ts` 2、`tool-progress.spec.ts` 1；系统 Chrome，axe 每轮 17 次（quality 12 + shell 4 + novel-reading 1），serious/critical=0。
- fixture：真实 FastAPI + `LocalRuntime` + SSE + `build_novel_feature` + 脚本化 adapter；`install_test_hooks` 仅注册 test-only `POST /__e2e/sessions/{id}/tool-jobs-notice`（不进生产 app）；`integrity.spec.ts` 在隔离 `E2E_DATA_DIR/novel/library/bad-e2e-book` 写坏书并 `finally` 清理；`fixture_server.py` 同时作为认知索引的测试支持条目（`python/e2e`，不进模块）。`real-smoke.mjs` 为手工脚本，不自动运行。

## 3. R3 独立验证与红/绿证据

- **顺序**：Lead 写 `docs/project/README.md` 契约与 §5.1 JSON 约定 → impl-knowledge/knowledge-content/verifier-knowledge 并行（编码、资产、验收）→ 期间 Lead 审阅/裁决（core 是否进 L1、fixture_server 测试条目、错误信封/退出码/stale 语义、NOVEL-BACKUP 锚点）→ 独立验收全绿后 Lead 宣布冻结 → verify-knowledge 执行 task-22 最终验证 **PASS** → Lead 补写本验证快照与记忆文档（纯文档改动后请 verifier 轻量复核）。
- **红/绿**：
  - 先红：实现未落地时 `pytest tests/acceptance/test_project_knowledge_contracts.py -q` → **71 failed / 1 passed**（`No module named tools.project_knowledge.__main__`；生成物不存在，8.02s）。
  - 首版实现：**66 passed / 10 failed**；其中 5 个同一**真实缺陷**：`overview` 误用 `stats['sourceKinds']` 触发 `KeyError`（`sourceKinds` 在 index 顶层），impl 修复后转绿；另 5 个为 verifier 按 README §8/§5.1 修正的测试假设（`fixture_server.py` 在 tests 清单为 `python/e2e`、`impact` 显式 target 计入 changedFiles、check benchmark 只断言错误 code 等），非产品缺陷。
  - 第二轮：**75 passed / 1 failed**，唯一失败为 verifier 修改 `tests/**/*.py` 后生成物 stale（真实 freshness 行为），impl 重跑 `update` 后 **76 passed**；后续复跑 98.00s / 75.78s / 72.34s / 71.75s 均 76 passed 0 failed；集成修复后最终重验 **76 passed / 72.31s**。
  - **提交前集成修复**：Lead 首次 `git add` 后 `git diff --cached --check` 报 `docs/project/generated/repo-map.md:575: new blank line at EOF`；根因 `tools/project_knowledge/artifacts.py::render_repo_map` 末尾多一次 `add("")`（尾字节 `\n\n`）。Lead 删除该空 add（1 行修复），重新 `update`：index 不变，repo-map 变为 83,054 B / 574 行、manifest 随哈希更新；`docs/verification.md` 同步新哈希/行数后重新冻结，verify-knowledge task-22 重验 PASS（新窗口 21:05:40–21:11:12，见 §0）。此缺陷是生成物纯格式问题，验收测试首轮未覆盖尾空行，但 `git diff --check` 捕获并已纳入最终门禁（提交前 `git diff --cached --check`）。
  - 内容侧：独立自检 27 契约 / 14 决策 / 9 基准锚点、glob、引用一致；`check` 0 errors；`benchmark` 9/9；`NOVEL-BACKUP` 初锚 README 偏弱，复核后改为 `docs/harness-standards.md` §8（与搜索缓存契约共用标题，README §4 允许）。工具允许同标题多契约；验收测试按每条 heading 在对应 doc 唯一命中校验。
  - 实现自测（仓库外 fixture，不写仓库 tests）：810 checks / 0 failures，覆盖 update→check→stale→update、27 类无效注册表/锚点/模式/决策取代/基准期望、坏链接、update 失败保留旧产物、`impact --changed` 暂存+未暂存+未跟踪、context `--file/--contract/--output` 字节一致、缺索引错误、usage exit2、只读快照、`.env/data/logs` 不泄漏。
  - **收尾 CI 可移植性修复**：首个 R3 推送 `d7c4ba4` 的远端 CI 中 `backend-windows` 暴露 raw-byte 哈希在 Windows CRLF 检出差 1 失败（其余 4 job 绿）；修复 `.gitattributes` 固定 `docs/project/generated/*` 为 LF（`text eol=lf linguist-generated=true`），未改工具/验收测试/生成物内容；修复提交 `e3adcaa` 的 CI run 52114421105 五项全绿（`backend`/`backend-windows`/`knowledge`/`frontend`/`e2e`）。
  - **独立性与质量**：验收测试只通过公开 CLI + 落盘产物观察，期望为 README 字面量/独立推导；无 `skip/xfail`、无 `inspect.getsource`、无 `import tools` 内部实现、无源码字符串守卫；真实仓库用例只读（update 仅在 tmp fixture）；测试自身为指纹输入，冻结前已稳定（SHA-256 `fa7da8b6…d92ca`）。
- **归属**：`tools/**` 与 `docs/project/generated/**` 由 impl-knowledge；`docs/project/{contracts,decisions,benchmark-cases}.json` 由 knowledge-content；验收测试由 verifier-knowledge；README §5.1 裁决、AGENTS/README/architecture/frontend README/CI/verification、服务重启、最终复核与提交由 Lead 完成。Lead 未修改实现/测试换绿。

## 4. 已知边界与待处理

- **项目认知系统边界（R3，详见 [project/README.md](project/README.md) §8）**
  - 静态索引不是程序分析器：Python 不解析动态分派/`getattr`/字符串反射/别名重绑定；前端为声明/导入/词法调用与 JSX 引用级（非 TS 类型检查器/调用图，HOC/动态组件/重导出链/模板字符串内调用可能漏，同名方法可能多边）；路由仅静态字面量/字符串常量/f-string 可求值部分；工具仅 `ToolDefinition|ToolSpec(name="…")`；事件常量仅模块级 `*_SOURCE_KINDS` 字符串集合。
  - `impact` 是候选影响面：基于模块 import 图、词法调用、直接测试导入与契约 code/tests 模式；不证明运行时行为，不替代测试/评审。`impact --changed` 对未跟踪的新源码文件只进 changedFiles/targets，`update` 后才成为索引模块。
  - `context` 是确定性词面匹配（ASCII 词 + 中文二元组），不理解同义词/隐含需求；无命中时返回警告与入口，不编造。L2 按命中契约全量展开 code/tests（示例 42 文件/34 测试），未设人为上限；交付后 agent 仍须阅读精确源码/文档。`benchmark` 只验证词面召回覆盖，不是模型答题正确率；真实模型理解质量未评测。
  - 契约/决策靠人维护：`check` 保证 schema/锚点/路径/测试存在/`update` 新鲜度/链接/基准引用，但无法判断“新行为是否应该登记契约/决策”或断言强度；靠更新纪律、独立验收与评审。没有真实测试的契约无法登记（tests 非空）；测试可能空洞覆盖。
  - 测试映射基于直接 import：setup/helper/动态导入不自动关联；跨层 E2E 通过契约 tests 显式登记；静态 `testCases=470` 与运行期 pytest/Vitest 数（408/151）口径不同。
  - 文档链接校验为近似 Markdown 语法（跳过代码块/行内代码/外链/`#` 锚点；不覆盖 HTML/参考式链接/图片）；`docs/project/generated/*` 被视为 update 将生成的计划产物，避免首次 update 前死锁；生成物缺失由 `freshness` 报错。
  - 性能/健壮性：无缓存，`check`/查询每次重建索引（约 4–6s）；`update` 全量校验通过后逐文件 tempfile+`os.replace`，三文件写入阶段极端 IO 失败未做跨文件事务回滚（正常路径未触发、失败前不写已在 fixture 验证）；`repo-map.md` 83KB、`index.json` 1.85MB、认知验收单文件 3,076 行（2,752 非空行）/125,575 B（约 123KB），属为完整性付出的维护成本（后续可拆分/压缩，但不影响当前契约）。
  - **每次编码后的纪律仍是人的责任 + CI 机械门禁**：`update`/`check` 只能发现“输入变了生成物旧了/锚点/链接/基准坏了”；忘记更新契约/决策语义或验证快照时，`check` 不会理解业务语义；必须按 [project/README.md](project/README.md) §6 与 AGENTS.md 硬性步骤执行。CI `knowledge` job 只跑 `check`（不跑 `update`、不调用真实模型）。
- **环境/运行指令**：本机旧残留已清理（`.env` 无 `HARNESS_MEMORY_*`、`data/memory/` 不存在、PostgreSQL `bookfriend_memory` 已 DROP；`.env` 仍为未跟踪本地文件；`HARNESS_INSTRUCTIONS_FILES=off`，根 `AGENTS.md` 只给开发 agent；新环境从 `.env.example` 复制即 off）。
- **R2 仍有效的安全/功能边界**：`data_dir` 自身可为链接；`novel`/`novel/library` 越界 `STORAGE_ERROR`，`<book_id>` 越界 `INVALID_BOOK_ID`，书内 `book.json`/`chapters`/章文件链接越界 `BOOK_CORRUPT`，规则/临时文件越界 `STORAGE_ERROR`；链接 artifact 报错并保留（不自动移除）；TOCTOU 不在威胁模型；Windows 本地用 junction 验证，POSIX 文件 symlink/`fcntl.flock` 由 Linux CI 覆盖。评测错误回合 `status=error` + `CODE: message`（setup 异常为 `LocalError`），`retryState.active` 不提前结束；仅真正无输出无错误才 timeout；`NovelError:` 字面前缀不是契约。审批拒绝仅在 ToolCard/Markdown 安静显示“已拒绝”，`TOOL_ABORTED` 仍“失败”，原始 JSON 保留协议字段/内部通知；E2E 审批仍只经 fixture `save_note`，tool-jobs 注入为 fixture-only。
- **前端覆盖率**：`@vitest/coverage-v8@5.1.2`、`pnpm test:coverage`、text/text-summary、无阈值、不落盘 lcov/html；include `src/**/*.{ts,tsx}`；基线约 Statements 82% / Branches 75% / Functions 85% / Lines 86%（R2 实测，R3 未改前端）。
- **技术债**：`tests/test_harness_fixes.py` 巨型白盒；R3 新增认知验收单文件 3,076 行（2,752 非空行）/125,575 B 偏大；`index.json` 1.85MB / `repo-map.md` 83KB 体积较大；测试 QueryClient `retry:false` 与生产 `retry:1` 不一致；部分 E2E 使用 CSS/精确样式/时间等待；`pnpm format:check` Windows CRLF 噪声（本地 `--end-of-line auto`、CI Linux 通过）；`tools` 无缓存导致 check 约 5s（可接受，未做增量）。
- **未运行的真实环境验证**：真实付费 LLM 对话/评测、真实模型理解基准、真实浏览器手工 `real-smoke`、Firefox/WebKit、真实移动设备/多视口/`prefers-color-scheme` 初始浅色。自动测试只用 fake/scripted adapter、本机回环假 provider 或前端 fixture；真实模型/浏览器验证需本地 `.env` 手工执行并写回本文件（不记录密钥）。

## 5. CI 与复现

- 自动测试不调用真实付费 LLM/外网；真实模型/真实浏览器验证需本地 `.env` 手工执行，结果写回本文件（不记录密钥）。
- CI（`.github/workflows/python-ci.yml`）：`backend`（Ubuntu 3.12；ruff 覆盖 `src/bookfriend tests tools`、`coverage run -m pytest` + `coverage report` 门禁 `fail_under=70`、compileall 覆盖 `src/bookfriend tests tools`）、`backend-windows`（Windows 3.13；ruff/pytest/compileall，覆盖 `LockFileEx` 与路径差异）、**`knowledge`**（Ubuntu 3.12；`python -m tools.project_knowledge check` 注册表/锚点/文档链接/生成物新鲜度/基准门禁）、`frontend`（lint/typecheck/test:coverage/format:check/build + `git diff --exit-code -- ../src/bookfriend/local/web` 产物检查）、`e2e`（Chromium + 报告/结果上传）。R3 首个 run 52113839281 仅 `backend-windows` 因生成物 CRLF 检出 raw 哈希失败（见 §0）；`.gitattributes` 固定 LF 后 run 52114421105 五项全绿（`e3adcaa`）；本地等价命令均通过。
- 每次编码/测试/契约/决策改动后的本地闭环：

```bash
# 1) 按改动面跑实现/验收测试（后端示例）
python -m pytest tests/acceptance/test_project_knowledge_contracts.py -q
python -m coverage run -m pytest tests -q && python -m coverage report
ruff check src/bookfriend tests tools
python -m compileall -q src/bookfriend tests tools

# 2) 更新相关契约/决策/验证快照后，刷新事实层并校验（不要手改 docs/project/generated）
python -m tools.project_knowledge update
python -m tools.project_knowledge check
python -m tools.project_knowledge benchmark
python -m tools.project_knowledge impact --changed        # 编码前/后查看受影响模块/测试/契约/决策
python -m tools.project_knowledge context --task "<当前任务>" --output <仓库外路径>

# 3) 前端改动时（R3 未改前端；CI 仍跑全套）
cd frontend
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm format:check && pnpm build
pnpm e2e
# Windows CRLF 工作树格式检查：pnpm exec prettier --check --end-of-line auto .

# 手工评测/验收/运维（真实模型/真实浏览器需本机 .env；资料/证据放仓库外）
python -m bookfriend.novel_app.eval --cases <cases.jsonl> --book-id <id> --run-dir <dir>
python -m bookfriend.novel_app.acceptance --book-id <id> --cases <bank.jsonl> --case-id <id> --browser
python -m bookfriend.backup export --data-dir data --output <outside.zip>
python -m bookfriend.benchmark [--book-file <external.txt>] [--search-query <term>]
```
