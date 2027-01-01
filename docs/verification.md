# 验证与已知边界

本文记录当前验证快照、测试地图、已知边界与 CI/复现方式。测试与构建计数只在此维护，其他文档链接到本文，不重复硬编码。

## 0. 当前验证快照

快照日期：2027-01-01 上午（**第十二轮：智能工单 L1/L2 + D 组全部落地**；**第十五轮：记忆提示词 v0.7 + U9 r4 校准**；**第十六轮：提示词 v0.8 判据化改写 + U9 r5 校准**；本地客户端 + 配套 `bookfriend-gateway` V16/V17）。

- **后端**：`BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q` → **987 用例全部通过**（第十六轮 v0.8 不增删用例：`MEMORY_PROMPT_VERSION` v0.8、提示词契约改为判据化断言——6,896 字符、含「判据」、禁用词「严禁/禁止/不得/绝不」出现次数为 0、「必须」≤8；全量首跑 986 passed + 1 freshness 失败，`tools.project_knowledge update` 后新鲜度契约复核通过；v0.7 新增的两例 reader-only 证据用例仍在）。
- **前端**：**41 文件 / 213 passed**（`CloudTickets.test.tsx` 5 例，新增「知识库检索反馈 + 已解决工单满意度评价」）；`tsc --noEmit`、eslint（0 warning）、`vite build` 通过；产物 `index-DEgjpNFV.css`（55.71 kB）、`index-BUlr6I9-.js`（994.04 kB）。
- **Playwright E2E**：`E2E_CLOUD=1 PLAYWRIGHT_BROWSER=chromium npx playwright test` → **15 passed**（云端 1 例扩为 设备码 SSE 登录 → 建工单 → 附件上传/下载 → 回复 → 切云端模型对话 → 费用明细（实扣 + 请求编号）→ 购买额度包 → `/__e2e/cloud/pay-order` 桩支付 → 轮询 PAID；`quality.spec.ts` 12 次 axe 在慢机上放宽到 120s 超时后稳定通过）。
- **项目认知**：`tools.project_knowledge update`/`check` → 0 错误；**53 契约 / 37 决策 / 16/16 基准 case / 256 模块 / 65 路由 / 29 工具 / 117 测试文件 / 948 用例**；`indexFresh=true`、`generatedFresh=true`。
- **本轮变更**：客户端 `cloud.py`/`server.py` 增 `GET /api/cloud/kb?q=`、`POST /api/cloud/kb/{id}/feedback`、`POST /api/cloud/tickets/{ticketNo}/satisfaction`（均设备码专属，服务令牌 409）；`CloudTickets` 增建单前知识库检索与投票、随工单附证据文件、「处理人：工作人员（显示名）/待工作人员认领」、已解决/已结案满意度评价；`cloud_stub` 支持知识库/评价/聊天写入用量明细（供 MessageCost 明细）；网关侧 L1/L2 能力与测试见 `bookfriend-gateway/README.md` 第十二轮补充与仓库外 `智能工单系统设计.md` §10。
- **2027-01-01 上午补充**：云端 E2E 增加「通知（2 未读）→ 全部已读 → 未读徽标消失」步骤（`cloud.spec.ts` 1 passed / 35.1s）；**真实 mimo 模型助手联调**（`mimo-v2.6-pro`）：SUMMARY/DRAFT/ACTIONS 均 LLM OK，注入工单 DRAFT 拒绝泄露与承诺、SUMMARY 因超 120 字被 schema 拦下并降级模板，证据 `%TEMP%/bf-real-assistant-20270101/result.json`（仓库外）；`bookfriend-ai` 已 push 到 GitHub `main`（`0c7be0e`）。
- **2027-01-01 上午（第十五轮）：记忆提示词 v0.7 + U9 r4 真模型校准**：把证据来源从提示词软约束升级为确定性校验（`validate_extraction_output`/`validate_batch_output` 新增 `reader_message_ids`，wiki/记忆点/画像/提示词反哺四节统一拒绝书友消息并作为重试反馈；`extractor` 传入本批 role=user 消息 id），B 提示词 9,645→9,617 字符升 `memory-b-v0.7`，3 处版本字面量同步，补 2 例契约。`mimo-v2.6-pro` 隔离校准 r4：3 回合 completed（469.1s / 1322.3s / 181.0s，总 1978.5s）、11 个 compaction 抽取任务全部 `applied`（attempts=1）、wiki 4 / 用户画像 2 / 独立记忆点 2 / 书本提示词 v2（729 字符，2 次反哺）；**证据 4 条全部为读者原话（wiki 2 + 记忆点 2），r3 的 `message_id=7` 书友回复越界引用消失**；注入按 `user/message` 核对：turn1 无、turn2=memory_points+wiki_index、turn3 四项齐全（脚本注入检测已修补并修正 report）。证据在仓库外 `%TEMP%/bookfriend-calib-t38/r4/`。
- **2027-01-01 上午（第十六轮）：提示词 v0.8 判据化改写 + U9 r5 校准**：按 `ai-coding-remediation-plan` 档 2 把 B 提示词从「必须/严禁」堆叠改为「条件 + 判据 + 一句理由」并删去代码已兜底的重复威慑，9,617→6,896 字符（−28.3%；`必须` 31→5、`严禁` 5→0、`禁止` 8→0、`不得` 6→0、`绝不` 2→0、`不要` 16→5），10 节结构、JSON 示例与全部语义规则保留，`B_PAGE_SELECTION_SYSTEM_PROMPT` 与校验器未动；3 处版本字面量与提示词契约同步（记忆相关 271 passed）。`mimo-v2.6-pro` 隔离校准 r5：3 回合 completed（含 wait 911.4s / 423.2s / 187.3s，总 1528.0s）、11 个 compaction 抽取任务全部 `applied`（attempts=1；#1/#8/#10 有写入、其余 8 个空结果）；wiki 4（book auto 2 + user explicit 2，两次 `save_memory` `allow_once`）、画像 2（`general_convention` 5 + `reading_taste` 5）、记忆点 3（周伯通 3 / 一灯 4 / 桃花岛阅读卡点 2）、书本提示词 v0→v1→v2→v3（3 次反哺，906 字符）；**证据 5 条（wiki 2 + 记忆点 3）全部为读者原话 msg1/msg14，无书友消息证据**；注入 turn1 无、turn2=book_prompt+wiki_index+memory_points（当时尚无画像）、turn3 四项齐全。证据在仓库外 `%TEMP%/bookfriend-calib-t38/r5/`。
- **已知边界（本轮后）**：E 组按用户口径收敛——邮件/短信保持 mock + 站内通知（不做真实通道）；U2 公网 demo 暂缓（用户主动发起）；U9 校准已于 v0.7 r4、v0.8 r5 两轮通过，下次改提示词/契约再跑（脚本 `%TEMP%/calib_t38_v3.py`）；归档/删除工单、附件对象存储、E2E 的续费下单链路未做（取舍见交接文档第十三轮）；仓库级 Prettier 历史 47 文件未批量重排（本轮改动文件已格式化）。

## 1. 运行方式与分层

- 自动测试不调用真实付费 LLM、不访问外网：使用 scripted/fake adapter、本机回环假 provider 或 `frontend/e2e/fixture_server.py`。
- 本地默认后端测试建议显式设置 `BOOKFRIEND_MEMORY_ENABLED=false`（避免 app 级测试读取本地 `.env` 的真实模型配置）；CI 的 `backend` / `backend-windows` / `e2e` 同样设置。
- SQLite 记忆契约测试在 `tmp_path` 临时库上运行（`tests/acceptance/test_memory_sqlite_contracts.py`），不依赖任何外部服务或环境变量。
- 真实模型/浏览器验收需本地 `.env`/数据，证据放仓库外，结果只在本文件登记，不记录密钥。

## 2. 测试地图

### Python（`tests/`，66 文件 = 39 常规 + 27 独立验收；977 用例）

- **独立验收层 `tests/acceptance/`（27 文件 / 742 用例）**：
  - 记忆（SQLite Schema v8，独立记忆点 + 结构化翻阅）：`test_memory_p11_foundation_contracts.py`（常量/配置/异常/InMemory 仓储/对账）、`test_memory_p12_wiki_contracts.py`（WikiStore 与事务）、`test_memory_p13_extract_worker_contracts.py`（校验器/提示词/extractor/worker）、`test_memory_p14_retrieval_contracts.py`（结构化翻阅契约 ConversationRecallEngine/WikiBrowseEngine，按 InMemory 与 SQLite 双实现参数化）、`test_memory_p15_surface_contracts.py`（工具/目录/HTTP/装配）、`test_memory_sqlite_contracts.py`（SQLite schema/约束/FK/事务/显式保护/复习候选）。
  - V3 增补与记忆管理员：`test_memory_v3_lifecycle_contracts.py`（91，证据链/wiki 关键词检索/复习休眠/worker/HTTP/facade）、`test_memory_admin_contracts.py`（80，常量/policy 元数据与工具白名单/上下文抑制/InMemory `admin_*`/门面校验/7 工具/装配/HTTP 管理员会话）。
  - 其他：`test_project_knowledge_contracts.py`（76，认知索引 CLI/注册表/生成物/基准黑盒）、`test_novel_rule_atomic_contracts.py`（9）、`test_session_artifact_cleanup_contracts.py`（11）、`test_local_state_observability_contracts.py`（22）、`test_fallback_usage_compaction_contracts.py`（12）、`test_backup_restore_contracts.py`、`test_cross_process_lock_contracts.py`、`test_eval_case_contracts.py`、`test_http_message_pagination.py`、`test_http_compact_resume_contracts.py`、`test_instructions_contract.py`、`test_message_source_classification.py`、`test_novel_link_escape_contracts.py`、`test_search_query_cache_contracts.py` 等。
- **常规层**：架构边界（`test_architecture_boundaries.py`：依赖方向、`shared_contracts` 纯 stdlib 叶子、PEP 562 懒加载子进程断言等）、harness 边界、standards/config、事件修复、读模型、压缩不变量、agent 生命周期、工具审批/预算、LLM 恢复与适配器、本地 HTTP/SSE/安全/会话生命周期、备份/artifacts、书友域导入/规则/搜索缓存/跨进程锁/CLI/API/评测/验收、`test_memory_runtime_regressions.py` 等。
- **SQLite 集成/契约层**（`tests/acceptance/test_memory_sqlite_contracts.py` + `test_memory_production_path_contracts.py` + `test_memory_event_driven_ingest_contracts.py`）：schema v5 七表+两 FTS 虚表、v4→v5 迁移、CHECK/FK 约束、`schema_version` 守卫、事务回滚、游标幂等/偏移增量/截断回退、事件驱动 worker/lifecycle 监听、默认 SQLite 冷却存储与端到端阈值抽取、抽取原子性、explicit 保护、管理员 7 操作、复习候选窗口、FTS 同步。

### 前端 Vitest（`frontend/tests/`，39 文件 / 200 用例）

- API/纯逻辑：`api/{client,novel,sessionList}`、`lib/{citations,errorGuidance,helpers,sessionExport,sessionState,stream,threadPagingReducer,threadReducer}`。
- 通用组件/壳/交互：`components/{Markdown,ToolViews}`、`features/{AppFlows,CloudQuotaActions,Composer,ContextUsage,DegradationVisibility,Inspector,ModelSelect,Sidebar,Thread,ThreadPaging,ThreadConnection,ToolCard,Topbar,useStickToBottom,WorkspaceExport}`。
- 书友与记忆管理员：`features/{NovelApp,NovelCitation,NovelImport,NovelUtils,NovelMemoryToolLabels}`、`MemoryAdminApp`（6 例：阻断/重试/范围选择/metadata/已有会话/创建失败）、`MemoryAdminApprovalPreview`（9 例：9 个管理写工具中文预览/原始参数折叠/审批回调 + `save_note`/`save_memory` 回归）、`MemoryAdminToolLabels`（2 例：15 工具准备态中文标签）。

### Playwright E2E（`frontend/e2e/`，8 spec / 14 用例）

`integrity.spec.ts` 2、`interaction.spec.ts` 3、`memory-admin.spec.ts` 2、`memory-tools.spec.ts` 2、`novel-reading.spec.ts` 1、`quality.spec.ts` 1、`shell.spec.ts` 2、`tool-progress.spec.ts` 1。

- `memory-tools.spec.ts`：`search_wiki`（准备态中文标题、只读免审批、结果卡）与 `save_memory`（本地审批卡片、允许一次、写入结果卡）。
- `memory-admin.spec.ts`：`/?memory=1` 落地页范围选择 → 管理员会话范围提示与只读 `list_memory_pages` 工具卡/回复；`update_memory_page` 中文审批预览 → 允许 → 工具卡与回复 → 返回书架验证管理员会话不出现在旧会话、服务端存在 `agentKind/memoryScope`。
- fixture（`fixture_server.py`）：真实 FastAPI + LocalRuntime + SSE + `build_novel_feature` + 脚本化 adapter；E2E-only `_FakeMemoryService`（固定页、`search_wiki` 命中、`explicit_save`、7 个 `admin_*`）不依赖任何外部服务，仅 fixture 注入；`install_test_hooks` 仅注册 test-only 路由，不进生产 app；`playwright.config.ts` 单 worker、固定隔离 `E2E_DATA_DIR`、清理旧数据。

## 3. 真实模型与浏览器验收

- 历史（迁移前 PG+ONNX 时期）：25 轮《射雕英雄传》连续讨论与 5 轮记忆管理员对话（隔离数据目录 + 独立 PG 库 + 真实主模型 + 本机 ONNX int8）；生产库 Schema `v2→v3` 迁移验证。
- 2026-12-29 mimo-only 真实校准（T3-8，当时 Schema v7 / 提示词 v0.3→v0.4）：临时隔离数据目录 + 《射雕英雄传》副本，3 个基于旧会话真人原话的种子回合，两轮跑通「正式回复 → 自动压缩 → 四产物落库 → 上下文注入 → 显式记忆」闭环，证据见设计报告 §7 与仓库外 `bookfriend-calib-t38/{r1,r2}`。后续收口（Schema v8 独立记忆点、反哺去 6h 时间门槛、提示词 v0.5、管理员记忆点工具）已由 17 例新契约 + 全量 949 用例验证，2026-12-30 已用 mimo-v2.6-flash 以现行 v0.6/Schema v8 在全新隔离目录重跑 r3 通过（3 回合 completed、四产物与四类上下文注入见设计报告 §7 末行）；
- 2027-01-01：r3 遗留（wiki 证据引用书友回复 `msg_id=7`）修订为确定性约束（提示词 v0.7 + 校验器 `reader_message_ids`），随即用 `mimo-v2.6-pro` 在全新隔离目录重跑 r4 通过：3 回合 completed（469.1s / 1322.3s / 181.0s，总 1978.5s）、11 个抽取任务 `applied`、wiki 4（book auto 2 + user explicit 2）/ 画像 2 / 记忆点 2 / 书本提示词 v2（729 字符）；证据 4 条全为读者原话，注入 turn2=memory_points+wiki_index、turn3=四项齐全；证据见设计报告 §7 r4 行与仓库外 `bookfriend-calib-t38/r4`。真实数据上的回忆工具（结构化翻阅）质量尚未单独评测；思考模型无步骤上限时的长工具循环属通用 harness 运行时能力，不在记忆系统修改范围。
- 2027-01-01：提示词 v0.8 判据化改写（9,617→6,896 字符，删堆叠威慑、留条件+判据+理由）后用 `mimo-v2.6-pro` 重跑 r5：3 回合 completed（总 1528.0s）、11 抽取任务 applied、wiki 4 / 画像 2 / 记忆点 3 / 书本提示词 v3（906 字符，3 次反哺）；证据 5 条全为读者原话（msg1/msg14）；注入 turn2 三项（无画像）、turn3 四项齐全；对比 r4 结构与约束零退化、区分「读者未表态」更显式。证据见设计报告 §7 r5 行与仓库外 `bookfriend-calib-t38/r5`。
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
