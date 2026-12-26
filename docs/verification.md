# 验证与已知边界快照

本文记录**最近一次已完成的自动验证快照、真实模型/浏览器有界验证与当前未覆盖边界**。它是测试数、运行时间、构建产物大小与验证结论的唯一常驻记录；其他文档只链接这里，不重复硬编码计数。历史逐轮报告已从文档树移除（需要细节时查 git 历史）。

## 0. 引用原文展示、数字占位修复与一级页上下文用量入口验证（2026-12-26，当前工作树）

- 本轮改动：`frontend/src/lib/citations.ts` 将模型误输出的数字占位标签（如 `（[40:239](cite:40:239)）`、`（[cite:40:239]）`）归一为紧凑 citation marker，并去掉只包裹引用的括号；`stripCitationLinks`/`formatCitationLinks` 同步处理复制与导出，并在无 `cite:` 时直接返回；新增 `readNovelChapter`（`api/novel.ts`）与 `NovelCitation` 的 `CitationExcerpt`，来源卡展开时按行范围懒加载原文并显示在书名/章节/行号下方（多行保留换行、超长可滚动、加载/失败/空结果提示，React Query 5 分钟缓存；未展开不建查询，未解析章节不请求）。新增 `features/runtime/ContextUsage.tsx` 一级页输入区上下文入口（环形进度 + 百分比，点击/键盘打开「上下文容量」Popover，显示已用/窗口/百分比、带压缩阈值刻度的进度条与自动压缩/压缩阈值/保留预算/摘要上限；不显示消息/工具分类明细，`memo` 化避免输入时重复渲染），经 `Composer` 的 `contextControl` 插槽与 `Workspace` 接入；新增/更新 `tests/features/ContextUsage.test.tsx`、`NovelApp.test.tsx`、`NovelCitation.test.tsx`、`api/novel.test.ts`、`citations.test.ts`。未改后端/模型提示词；完整诊断仍在 Inspector。
- 前端验证：`pnpm lint`、`pnpm typecheck`、`pnpm test`（**131 passed / 27 文件**）、改动文件 `prettier --check --end-of-line auto`、`pnpm build` 通过；产物 `src/bookfriend/local/web/assets/index-Cgqg_4qC.js`（922.00 kB / gzip 279.78 kB）、`index-BNpzzRAs.css`（53.93 kB / gzip 11.03 kB）。Windows `core.autocrlf=true` 下默认 `pnpm format:check` 仍会全量报 CRLF，沿用 `--end-of-line auto` 校验。
- 全量 Playwright E2E：**8 passed（39.8s，`E2E_PORT=8232`，系统 Chrome）**，含书架/欢迎/对话/审批/Inspector/移动端 axe 稳态检查；同日早先的记忆系统拆除验证见 §0.1。
- 后端复核：`PYTHONPATH=src:tests python -m pytest tests -q` → **209 passed，51.57s**；`ruff check src/bookfriend tests`、`python -m compileall -q src/bookfriend tests` 通过（无后端代码改动，推送前复核）。
- 当前活动书友会话（`acf6ab335f264910b568beed87725f84`，《射雕英雄传》）：`contextTokens=135071` / `contextWindow=1048576`，约 **12.88%**；`compactThresholdTokens=838860`（0.8 × 1M），距阈值余量约 70.38 万 tokens。
- 本地服务：已停止旧进程并重启最终代码（PID **17840**，`127.0.0.1:8000`，Desktop `.venv` + `PYTHONPATH=<本工作树>/src` 加载本工作树代码与 Desktop `.env`）；`GET /api/health` → `ok:true`、provider `mimo`/model `mimo-v2.6-flash`；`GET /` → 200，返回新产物 `index-Cgqg_4qC.js`/`index-BNpzzRAs.css`。

### 0.1 记忆系统旧 v2 拆除验证（2026-12-26，同一工作树，较早快照）

- 代码基线：`6694425` + 当前未提交工作树：按用户要求拆除旧 v2 记忆系统——删除 `src/bookfriend/novel_app/memory/`（迁移/store/service/pipeline/domain/http/runtime/feature/backup/eval/smoke/migrate 等）、后端 memory 测试与 `tests/support/memory.py`、`composition.py` memory feature 装配、`backup.py` memory snapshot 导入/导出与 CLI 参数、`pyproject.toml` memory extra/package-data、`.env.example` 全部 `HARNESS_MEMORY_*` 配置；删除前端 `NovelMemoryDialog`/`memoryApi`/书架“记忆”入口/对应 Vitest、`frontend/e2e/memory.spec.ts` 与 fixture memory 装配；`test_architecture_boundaries` 改为守卫 memory 模块/导入/InMemory fake 不得恢复。保留现有会话/引用/重试/Markdown 兜底/乐观消息与取消保消息等修复。
- 保留文档：[docs/memory-system-design.md](memory-system-design.md) 保留为后续讨论记录（未定稿、实现暂停），不是当前实现契约；等用户与项目内书友继续讨论后再定。
- 后端自动验证：`PYTHONPATH=src:tests python -m pytest tests -q` → **209 passed，50.63s**；`ruff check src/bookfriend tests`、`python -m compileall -q src/bookfriend tests` 通过。当前无需 PostgreSQL DSN，已无 memory PG 集成测试。
- 前端：`pnpm lint`、`pnpm typecheck`、`pnpm test`（**120 passed / 26 文件**，旧 `NovelMemoryDialog` 测试与 memory E2E 已移除）、`prettier --check --end-of-line auto .`、`pnpm build` 通过；产物 `src/bookfriend/local/web/assets/index-DK_pvNBJ.js`（916.13 kB / gzip 278.59 kB）、`index-DYo2sJrI.css`（53.42 kB / gzip 10.96 kB）。
- 全量 Playwright E2E：**8 passed（34.4s，`E2E_PORT=8232`，系统 Chrome）**，覆盖 `interaction.spec.ts`、`novel-reading.spec.ts`、`quality.spec.ts`、`shell.spec.ts`、`tool-progress.spec.ts`（旧 `memory.spec.ts` 已删除；axe 检查通过）。
- 本地服务：已停止旧进程并重启最终代码（PID **31144**，`127.0.0.1:8000`，Desktop `.venv` + `PYTHONPATH=<本工作树>/src` 加载本工作树代码与 Desktop `.env`）；`GET /api/health` → `ok:true`、provider `mimo`/model `mimo-v2.6-flash`；`GET /` → 200，返回新产物 `index-DK_pvNBJ.js`/`index-DYo2sJrI.css`；`GET /api/memory/status` → 404（旧 API 已移除），前端 bundle 无 `NovelMemoryDialog`/记忆管理入口。
- 已知边界：旧 v2 本地 PostgreSQL 数据库 `bookfriend_memory` 中的表/数据与 Desktop `.env` 中的旧 `HARNESS_MEMORY_*` 键未删除/未修改（当前运行时不读取、不依赖）；如后续确认需要清库或移除旧配置再处理。本地 `local-embed` 进程可能仍在运行，但当前项目不再依赖。

## 1. 当前快照（2026-12-24，`feat/local-single-user` 裁撤调研模式 / 统一书友连续阅读）

- 代码基线：`ccdf3c4`（真实验收/日常 UX/剑来基准）+ 本轮工作树：**裁撤书友调研模式**（移除 `novel_app/mode.py`、模式选择器、ResearchActivity 与模式文案/测试）；书友会话统一“边说边查、回答一点做一点”的连续阅读体验，`NovelSessionPolicy` 对书友会话始终隐藏子代理/任务工具（通用 harness/local 仍保留 subagent 能力与 UI 组件，但暂不接入书友 Agent）；旧 `mode` 元数据被忽略并在新会话 metadata 中移除；评测 CLI 移除 `--mode`；所有相关单测/组件/E2E/文档同步。
- 构建产物（本次全量 `pnpm build` + Linux 对齐的 `index.html` LF/尾行清理）：`src/bookfriend/local/web/assets/index-BCvmT7L3.js`（912,443 B / gzip 273,087 B）、`index-Da942peR.css`（53,351 B / gzip 10,830 B）、`index.html`、`favicon.svg`。
- 本次验证为**全量收口验证**：后端 `coverage run -m pytest tests -q`、ruff、compileall；前端 `pnpm lint`、`pnpm typecheck`、`pnpm test`、`pnpm build`、`prettier --check --end-of-line auto .`；全套 Playwright E2E（Chrome）；**另执行了有界真实模型/真实 Chrome 冒烟（见 §3）**。Windows 工作树 `core.autocrlf=true` 导致默认 `pnpm format:check` 对所有文件报 CRLF；CI Linux LF 不受影响，本轮用 `--end-of-line auto` 验证格式。
- 运行环境：Windows、Python 3.13.7、Node 24 / pnpm 11.28.5；E2E 默认系统 Chrome。

| 套件 | 当前规模 | 最近实测 | 说明 |
|---|---|---|---|
| Python | 35 个 `test_*.py`（另有 `tests/support/` 与 `conftest.py`）；**204 例** | 全量 `coverage run -m pytest tests -q` → **204 passed，52.96s**；`ruff check src/bookfriend tests`、`python -m compileall -q src/bookfriend tests` 通过 | 覆盖标准/配置、事件/修复/恢复、读模型 oracle 与分页、会话 lease/卸载、artifact/索引/尾部修复、SSE 唤醒、Agent 生命周期、LLM 韧性、三协议适配器文本/usage/工具调用流契约、工具/审批/预算、压缩、本地 HTTP/SSE/安全/feature 装配/编排、书友域/API/统一阅读流程、搜索缓存/跨进程锁/规范路径守卫、备份恢复、验收工具、小说侧评测器（含 `--route`、`cite:` 协议核验 v5、子代理等待）与静态边界 |
| 后端覆盖率 | coverage 7.18.0，`source=bookfriend`；语句 **20,695** / 未覆盖 **5,434** | **74%**（`coverage report --format=total`）；门禁 `fail_under=70`（`pyproject.toml` + CI `backend` 的 `coverage report --sort=cover`） | 仅行覆盖率；`harness/llm` 部分协议适配器错误分支/CLI/真实模型路径、`novel_app/eval.py` 与 `acceptance.py` 的真实生成分支、备份恢复失败分支未全覆盖，属已知边界 |
| 前端 Vitest | **26 个测试文件**，**113 例** | 全量 `pnpm lint`、`pnpm typecheck`、`pnpm test`（113 passed，13.96s）、`pnpm build` 通过；`prettier --check --end-of-line auto .` 通过 | jsdom + Testing Library；覆盖流协议/reducer 双水位/分页、共享 API 错误归一、Markdown 安全/引用解析、工具卡/中止态、审批、Composer/Sidebar/Topbar/ModelSelect/Inspector/Thread、AppFlows、NovelImport/NovelApp（单一阅读欢迎/深链/旧会话/导航/模型切换）、NovelCitation、novelUtils、错误指引/会话导出/history 投影；已移除 ResearchActivity 测试 |
| E2E | 5 个 spec / **8 条用例**；含 fixture/helpers/teardown 共 1,159 非空 LOC | 本轮 Chrome **8/8 34.4s**；17 次稳定态 axe（serious/critical=0）；此前 Firefox 8/8 54.3s、WebKit 8/8 48.8s 为历史记录 | 脚本化 fixture + 真实 FastAPI/`LocalRuntime`/SSE/`build_novel_feature`；无外网/真实付费 API |

> 后续阶段性收口时重跑全量命令并把结果回填到本节（不要在其他文档复制计数）。

## 2. 自动测试覆盖地图

### Python（`tests/`）

| 文件 | 覆盖重点 |
|---|---|
| `test_standards_config.py` | Token/压缩/证据/默认值公式；`LocalSettings.from_env` fail-fast；`.env.example` 同步（未知/过期 key 检查）；instructions 发现/大小/非法；模型能力必填 |
| `test_session_events_repair.py` | 事件 payload 校验、JSONL 读写/损坏、surface fold、启动修复/幂等、标题规则 |
| `test_session_read_model.py` | `SessionProjection` 对全量 fold 的逐前缀 oracle（含压缩 replace、工具展示、中断草稿/消息）、分页锚点与 compaction、增量事件计数 |
| `test_local_session_lifecycle.py` | 删除等待在途 lease/拒绝新访问、空闲 LRU 卸载与重载一致、订阅/待输入固定、轻量 jobs/subagents/approval 不加载会话、新配置校验 |
| `test_local_read_model.py` | 窗口分页 API 重建历史、view/list 不重算历史前缀、卸载/重启后窗口一致、窗口配置校验 |
| `test_artifacts_and_index.py` | `ArtifactStore` 布局/配额/删除/孤儿/路径安全、运行时删会话回收、索引 v2/尾摘要/旧版失效、索引命中不打开全量、尾部修复快路径与 torn 回退 |
| `test_agent_lifecycle.py` | Agent turn/step/attempt、inbox、取消/恢复、pre-step hook、stream/tool 阶段 |
| `test_llm_resilience.py`、`test_llm_adapter_contracts.py` | 重试/回退/超时/取消/熔断/usage/错误码/适配器协议转换（fake transport/回环假 provider）；三协议（chat/responses/messages）共享文本流、工具调用参数增量/结束原因/usage 与请求体/响应关闭契约 |
| `test_compaction_invariants.py` | 压缩区间选择/配对/证据/暖前缀/prune/摘要失败与手动压缩不变量 |
| `test_tools_approval_budget.py` | schema、副作用元数据、审批 allow/reject/unavailable、工具输出预算/落盘/展示、domain 顺序与 guidance |
| `test_harness_fixes.py` | B1–B5 回归：pre-step reject/claim 归还与跨重启 claim 丢弃、子代理 interrupt+队列/closing 窗口/父取消、TokenMeter anchor、circuit probe 早退释放、工具取消/prune 元数据/OutputRing 偏移/interruptedDraft 清理、`contextTokens` 工具与 pending 口径 |
| `test_harness_boundaries.py`、`test_architecture_boundaries.py` | 静态导入边界：`harness` 仅 stdlib/harness；`local` 零 novel/novel_app 且整包无 novel 字样；`novel_app` 不被反向导入；旧 `local/novel_*` 不存在 |
| `test_local_view_model.py` | SessionView/列表健康一致性、快照前缀、事件/帧双水位、手动模型切换/回退/持久化/重启恢复/运行中延后/非法路由/未配置、工具准备 live 帧 |
| `test_local_http_sse.py` | 真实 uvicorn：审批允许/重复 409/取消清理、真实 SSE snapshot/seq/重连、overflow 规范帧、压缩错误码、半流重连 |
| `test_local_security.py` | loopback Host/Origin/Sec-Fetch-Site 校验、跨站顶层导航仅 `/`、文档关闭、body limit 413、静态资源保护、统一错误信封 |
| `test_local_web_ui.py` | 构建产物存在/哈希引用、无 sourcemap、无旧资源、无手写 app.js、契约标记 |
| `test_local_sessions_recovery.py` | 崩溃修复 pending、409 PENDING_INPUTS、显式 resume、子代理只读/父删除不级联/404、优雅关闭保留队列、session-index 命中不读事件、损坏/版本/缺失会话隔离、标题 |
| `test_local_sse_wake.py` | 订阅 buffer notify、溢出唤醒、真实 SSE 在超大轮询间隔下仍即时送达 |
| `test_local_errors_parity.py` | 错误码表单一来源、HTTP/SSE/手动压缩/警告映射一致、请求校验信封、模型切换压缩失败映射 |
| `test_local_orchestration.py` | jobs 工具/HTTP/终止、subagent 委派/通知/只读详情/摘要缓存与 400 字符预览/详情完整、子代理开关、空闲唤醒门控、精简委派 prompt |
| `test_local_features.py` | SessionPolicy metadata/view_fields/tool_filter、旧顶层兼容与严格 JSON 冲突、统一信封、`error_prefixes` 行为/校验、`create_app` feature 校验/单库共享、SSE 关停（程序化+真实 SIGINT）、删除竞态、子会话监听释放 |
| `test_novel_rules.py`、`test_novel_import.py`、`test_novel_cli.py` | 章节正则与切片、编码/BOM、全局规则学习/复用/移除、重导入覆盖、路径安全、无截断大章读取、CLI JSON/UTF-8/交互/退出码 |
| `test_novel_service.py`、`test_novel_api.py` | `NovelLibrary` 门面、HTTP 端点与 32 MiB/8 MiB 限制、删除隔离、安全守卫、统一错误信封、404/405 信封、架构边界 |
| `test_novel_reading.py` | 无模式字段、旧 `mode` 元数据忽略与新会话清理、统一“边说边查”提示、子代理/任务工具始终隐藏且通用 subagent 能力保留、连续流式查证脚本流程 |
| `test_novel_data_safety.py` | 坏书列表容错/诊断、可删损坏目录、线程并发读写锁、条件回滚/回滚失败、内置 ID 保护、坏章/空章 `BOOK_CORRUPT`、分页/参数契约、元数据清洗与限长、原子覆盖/备份恢复/删除 tombstone 清理、规范章节路径快速路径下的遍历/符号链接守卫 |
| `test_novel_search_cache.py`、`test_novel_cross_process_lock.py` | 搜索行/查询缓存复用、分页、文件/损坏变化失效与 LRU/查询上限；跨进程独占锁阻塞与释放 |
| `test_novel_eval.py` | 小说侧评测器（16 例）：常见/上下文/`seq`/裸行号引用解析、无行号旁注不串章号与跨段上下文回归、等价锚点命中与非法 `replaces` schema、章节回退与非法行段、锚点召回与原文/术语引号分类核验、题库 schema/重复 ID/非法类型、隔离 run 复制、scripted 运行、`rescore_run` 离线重算、`--route` 选择与活动路由元数据、`cite:` 协议链接/裸标记解析（屏蔽标签内文字防重复）与协议锚点/来源引文核验（核验器 v5）、research 子代理未终态/通知后续回合等待与静默稳定采样 |
| `test_backup.py` | 数据导出排除 `.env`/无关文件与往返恢复、`--no-artifacts`、非空目录需 `--force` 且保留改名备份、manifest/SHA-256/路径穿越/未列出文件/篡改拒绝、输出不得位于 data 目录内与 CLI 退出码 |
| `test_novel_acceptance.py` | 验收题目解析（显式问题优先于题库 case）、复制图书/规则到隔离临时数据目录、缺口与非法输入错误 |

### 前端 Vitest（`frontend/tests/`，26 个测试文件 / 113 例）

- 逻辑/API：`lib/threadReducer.test.ts`（双水位/迟到帧/审批/live reasoning/tool）、`lib/threadPagingReducer.test.ts`（历史刷新合并/compaction 重置/旧页去重）、`lib/stream.test.ts`、`lib/sessionState.test.ts`、`lib/helpers.test.tsx`（投影/窗口/标签）、`lib/citations.test.ts`（`cite:` 解析/裸标记归一/重复引文合并/复制清理）、`lib/errorGuidance.test.ts`（错误码到可操作提示、可重试/HTTP 状态详情）、`lib/sessionExport.test.ts`（游标全历史去重合并、Markdown 引用/工具摘要/思考过程/中断草稿、JSON/文件名清洗）、`features/NovelUtils.test.ts`、`api/client.test.ts`（含 `PUT /api/model`）、`api/novel.test.ts`（错误归一/上传/章节元数据）。
- 组件/流程：`components/Markdown.test.tsx`（XSS/白名单/远程图片/复制）、`components/tool/ToolViews.test.tsx`、`features/ThreadPaging.test.tsx`（`loadEarlier` 合并、刷新保留旧页）、`features/AppFlows.test.tsx`（审批失败/刷新隔离/3s 握手单飞/活动行点击/草稿保护/首条消息握手/移动端 Ctrl+K/模式仅草稿）、`Composer`、`ModelSelect`、`Inspector`（含只读路由/诊断/子代理页签）、`NovelApp`（深链/旧会话/书库失败/单一阅读欢迎/导航 epoch/模型切换）、`NovelCitation`（来源卡/悬浮聚焦/无效来源/复制）、`NovelImport`（上传/格式兜底/规则/移除小说/旧会话/书架）、`Sidebar`、`Thread`（欢迎/错误/流式/草稿/205→200 窗口/实时 reasoning/准备工具）、`ToolCard`（普通错误/审批自动展开/中止态）、`useStickToBottom`、`Topbar`（含导出 Markdown/JSON 菜单项）。

### Playwright E2E（`frontend/e2e/`，5 spec / 8 条用例）

- `interaction.spec.ts`（3）：① 书内审批允许（结果卡/保存）→ 拒绝（`APPROVAL_REJECTED`/继续回复）；② 慢流中断保留半成品并可续聊；③ 首条发送失败（`E2E_SEND_FAILED`）保留草稿并可重试 + 思考过程实时展开/折叠。
- `novel-reading.spec.ts`（1）：单一阅读体验（无模式选择器/研究进展/常规-调研切换）+ 流式回答 + 刷新持久化 + `view` 无 `mode` 字段；1 次 axe。
- `shell.spec.ts`（2）：① 自定义格式上传 → 格式兜底 → 学规则 → 移动端模式 radiogroup → 规则库展示 → 第二本复用规则 → 移除规则 → 移除小说（确认框 axe）→ 390×844 无横向溢出；② 有书深链 `#sessionId` 自动定位 `?book=`；旧无书会话只读（禁用 Composer/无模式选择器/axe）并可删除。
- `quality.spec.ts`（1）：浅/深主题持久化与对比度、长标题、移动端、Inspector 模型路由手动切换（fixture→fixture-alt 并更新活动路由）、12 次 axe、界面基调（无 hero/功能卡/金色/常驻遥测等）。
- `tool-progress.spec.ts`（1）：慢速 `search_text` 参数流 → “正在准备搜索原文”+部分 detail → 准备行消失并出现正式工具卡。
- axe 合计：12 + 4（shell：书架/欢迎/移除确认框/旧会话只读）+ 1（novel-reading）= **17 次/轮**。
- fixture 能力：`fixture_server.py` 注册 `fixture`/`fixture-alt` 双路由（`fixture-markdown` 主、`fixture-backup` 备用，base URL 指向不监听的 `127.0.0.1:9` 由内存 adapter 响应）、`save_note` 非只读 domain 工具、触发词（Markdown/思考过程/慢流取消/子代理/慢 `search_text`/审批）、`FailFirstSend` 首条失败包装；临时 `E2E_DATA_DIR` 隔离并清理。

## 3. 真实模型与真实浏览器验证

- **2026-12-24 当前轮（裁撤调研模式后）真实路由探测 + 真实 Chrome 冒烟**：在临时数据目录/端口复制《射雕英雄传》，三条路由探针 `hy4/hy4-flash`、`deepseek/deepseek-flash`、`mimo/mimo-v2.6-flash` 均 `ok`（1.368s / 1.152s / 1.572s）；真实系统 Chrome headless 走统一书友阅读流程完成 SD-01：79.0s，6 条 assistant 消息、7 个工具卡、15 个引用，0 console/page error，确认移除模式选择后“边说边查”连续反馈正常。证据仅保存在工作树 `logs/acceptance-reading.json`（不入库、无密钥）。
- **2026-12-24 此前轮真实路由探测 + 真实 Chrome 验收（最终构建）**：`python -m bookfriend.novel_app.acceptance --source-data-dir <项目 data> --book-id book-c1636e3e --cases <shediao-10.v0.1.jsonl> --case-id SD-01 --browser` 在临时数据目录/临时端口启动完整服务，复制《射雕英雄传》（44 章/943,677 字）到隔离目录（不改源 `data/`）。三条已配置路由 `hy4/hy4-flash`、`deepseek/deepseek-flash`、`mimo/mimo-v2.6-flash`（均 `chat_completions`）的探针全部 `ok`：1.531s / 0.727s / 1.707s，usage 1,777 / 1,861 / 1,778 tokens，均回复 `OK`。真实系统 Chrome headless 在 SD-01（黄蓉张家口初遇扮相/先吃果子细节）完成：47.4s，1 条用户消息、4 条 assistant 消息、4 个工具卡、10 个引用按钮，0 console/page error；回答正确指向第 07 章（章序号 8）并给出原文细节。证据仅保存在工作树 `logs/acceptance-final.json`（不入库、无密钥）。
- **2026-12-24 当前轮剑来 1221 节基准（不调用真实模型）**：`python -m bookfriend.benchmark --book-file C:/Users/lrs/Desktop/agame/txt/剑来.txt --search-query 陈平安 --search-query 练气士 --search-query 小镇 --events 20000 --extra-sessions 8`，只读源文件、导入临时数据目录（源 39,397,041 B，1221 节=1 序 + 1220 章，13,471,643 字；超过 HTTP 32 MiB 上传上限，仅走 `NovelLibrary`/基准，未放宽上传限制）。优化前：导入 9.22s，`book_meta` 1.145s、`chapters_payload` 0.974s、`read_chapter` 1.053s、`search_cold` 4.184s（49,252 匹配）、10 页翻页合计 19.059s（每页约 2s）、`search_warm` 2.147s。根因：Windows 上每章两次 `Path.resolve()` 约 0.4ms×1221，`load_book`/指纹/建缓存重复调用；查询缓存 2000 匹配上限未覆盖 49k 匹配的查询。优化后（目录扫描校验章节 + 规范路径快速路径 + 查询缓存保存行号且上限 100,000）：导入 8.48s，峰值 RSS 约 99 MB；`book_meta` 0.020s、`chapters_payload` 0.016s、`read_chapter` 0.024s、`search_cold` 2.463s、10 页合计 0.368s（每页 0.030–0.054s）、`case_sensitive` 0.125s、其余查询 0.104–0.111s、`search_warm` 0.036s。合成 20,006 事件（3.63 MB）/8×203 事件会话：启动修复 0.011s、打开大会话 0.420s（5,716 条消息）、重复视图 0.0002s、28 页历史合计 0.0075s、列表冷 0.075s/热 0s、重启+列表 0.019s；artifact 40×4096 B 写入 0.096s、配额裁剪后总量 81,920 B、删除 0.012s。原始 JSON 仅在 `logs/benchmark-after-path-fix.json`。
- **2026-12-24 当前轮射雕 regular 全量评测（核验器 v5 离线重算，不重复调模型）**：`mimo/mimo-v2.6-flash`（回退 `hy4/hy4-flash`）、`--route mimo/mimo-v2.6-flash`、`--mode regular`、题库 v0.1、10 题、每题 240s、隔离 run 目录 `refactor-regular-20261224`。**8/10 完成**，失败 `SD-04`（240.2s 超时，19 工具调用：12 search_text/6 read_chapter/1 list_chapters，最后只有“我列一下中后段章节…”而非答案；基线与 m2 轮该题也超时）与 `SD-08`（240.3s 超时，27 工具调用，0 引用，仅输出“我先在书里核对…”的计划文字；此前 M3 单题在加“讨论题收敛”提示后 223.8s 完成，本轮未带该提示再次超时）。**标准证据锚点 18/26（69.23%）**、全锚点 6/10；**引用 102 条**（含行号 84，仅章 18，非法行段 1，非法章 0）；**链接引文 133：verified 104 / notFound 29（78.2%）**，其中**原文引文 67：verified 59（88.06%）**，术语/泛引号 66；工具 101 次（`search_text` 69、`read_chapter` 26、`list_chapters` 5、模型误写的 `read_chchapter` 1）；usage **1,918,955 tokens**（68 calls，reasoning 25,049，cacheRead 1,572,352）；总耗时 **1,102.6s**（均 110.3s）。未达锚点集中在 SD-04/SD-08（5 处超时）与 SD-05 缺 1 处、SD-09 缺 2 处；`invalidRange=1`、18 条仅章号引用、16 条引文未关联引用标记。**核验器修复**：旧 v4 只解析“第X章 行Y/裸行号/seq”文本引用、不识别产品提示要求的 `[label](cite:seq:line)`，导致同一批答案重算前误报锚点 2/26、引用 22 条；v5 增加 `cite:` 链接/裸标记解析并屏蔽标签文字避免重复计数，同一 run 离线重算后恢复上列真实指标。原始 `results.json`/`report.md` 仅在本地 run 目录。
- **2026-12-24（历史记录；调研模式已后续裁撤）射雕 research 全量评测（核验器 v5 + 子代理等待修复）**：同模型/回退/题库 v0.1、`--mode research`、10 题、240s/题、隔离 run 目录 `refactor-research-20261224-v2`。**3/10 完成**（SD-01 170.1s、SD-03 37.4s、SD-10 75.9s），**7/10 超时**（SD-02/04/05/06/07/08/09 均约 240s；全部启用了子代理：根会话共 20 次 `subagent` 调用、多数同时派 2–3 个子代理，子代理每路 10–17 次 search/read 仍未在预算内结束）。完成题证据锚点 **5/5 全命中**（整组 5/26=19.23%、全锚点 3/10）；引用 29（含行号 23、仅章 6、非法 0）；链接引文 43：verified 39 / notFound 4（90.7%），原文引文 24：verified 23（95.83%）；根会话工具 33 次（`subagent` 20、`search_text` 7、`read_chapter` 4、`list_chapters` 1、`list_agents` 1），usage **346,948 tokens**（33 calls；子代理会话工具/用量未汇总）；总耗时 **1,964.9s**（均 196.5s，最大 240.3s）。**等待逻辑修复**：初版 `wait_for_turn` 把首回合 idle+任意 assistant 文本当完成，SD-04 只调 3 次 subagent 就结束采样（0 引用）；v5 在存在子代理时等所有子代理终态（`capacity.forSession`/catalog status）且主会话在静默窗口（`RESEARCH_SUBAGENT_QUIET_S=1.5s`）内无新事件后才采样，SD-01 由此拿到最终综合回答（170s、3/3 锚点）；7 题超时反映 research 模式在 240s 预算内完成率低，而非提前截断。原始 `results.json`/`report.md` 仅在本地 run 目录。
- **2026-12-24 本轮重构真实模型 + 真实 Chrome 有界冒烟**：使用隔离临时 `HARNESS_DATA_DIR` 与临时端口，加载本机 `.env` 真实凭证并 `PUT /api/model` 切到 `mimo/mimo-v2.6-flash`；真实系统 Chrome headless 打开书友界面，导入 2 章合成测试书后通过 Composer 提问“第一章里林舟在哪里发现了什么？请用一句中文回答，并注明章节。”。真实模型依次调用 `list_chapters`、`read_chapter`（只读自动放行），最终回答“林舟在旧书店的角落发现了一本没有署名的笔记…出自第一章《初遇》”并带 `cite:1:1` 引用；会话落盘 33 事件、`turn/end completed`；重开同一会话渲染确认最终回答与引用可见，全程 0 console/page error。未触碰用户 `data/`，未记录密钥。
- **2026-12-23 阶段收口真实模型隔离复测**：在临时数据目录分别复测三条引用/查询链路（不触碰网页 `data/sessions`）：（1）欧阳克三问按顺序复测后检索改为连续分页并调用 `read_chapter`，不再出现原“欧阳锋收徒→学九阴白骨爪→江南五怪”的错误因果链；（2）“推荐一个角色及其招牌武功”复测中回答改为单推荐自然表述，引用全部为 `cite:` 链接且无重复引文/裸标记；（3）提示词禁止备选模板后复测不再输出“主推/备选一/备选二”，并继续翻页与 read_chapter。原始临时 session 文件仅保留在系统临时目录。
- **2026-12-23 小说侧 M3 小收口（题库 v0.1 / 核验器 v4 / SD-08 单题）**：离线 `--rescore-run`（不调模型）重算同答案：`baseline-v0` 锚点 **18/26（69.23%）**、全锚点 5/10、原文引文 **61/72（84.72%）**、全量引文 137/186（73.66%）；`m2-nav-v2` 锚点 **21/26（80.77%）**、全锚点 **8/10**（SD-06/07/09 共 4 处同场景等价命中；仍缺 SD-08 4 处 + SD-09 的 18:191–195）、原文引文 **74/81（91.36%）**、全量引文 137/168（81.55%；其中 87 条为术语/泛引号）。提示加“讨论题写完主要判断和依据就作答、不要为逐引号回读原文”后，只对 SD-08 单题真实模型验证（`m3-smoke-SD08`，同模型/regular/240s）：**223.8s 完成**（前两轮超时），15 工具（find 6/locate 2/read 3/search 4）、32 引用（非法 0）、锚点 3/4、原文引文 17/19（89.47%）、212,671 tokens；人工 2（未单独展开“杀欧阳克”，从严可记 1）。其余 9 题未用新提示重跑。严格口径旧产物保留为 `results.verifier-v2/v3.json`。详见 [novel-eval-plan.md](novel-eval-plan.md) §8。
- **2026-12-23 小说侧 M2.1 `m2-nav-v2`（6 工具 + 章节索引 + 收敛/引用提示，核验器 v3）**：同题 `shediao-10.jsonl`、同模型 `mimo/mimo-v2.6-flash`、`regular`、240s/题、隔离目录 `data/novel/eval/runs/m2-nav-v2/`。结果：**9/10 完成**（SD-08 240.2s 超时，最后一条回答刚开始输出即被取消），**锚点 17/26（65.38%；核验器 v2 raw 为 16/26，v3 修跨段串号后重算）**，全锚点 6/10；**链接引文 168：verified 137 / notFound 31（81.55%）**，非法行段 13→2；工具 73 次（`find_passages` 22 / `locate_chapters` 9 / `read_chapter` 25 / `search_text` 17）；usage **950,368 tokens**（53 calls）；总耗时 **1026.3s**。人工 0/1/2：9×2 + SD-08=0，均分 **1.80/2**（完成题 2.00）。对照基线：完成 8→9、人工 1.50→1.80、引文 73.66%→81.55%、`search_text` 54→17；SD-04 由超时→104s/锚点 1/1，SD-05 1→2 分。首版 `m2-nav-v1`（8/10，锚点 8/26、引文 77.19%）暴露 `seq`/章号混用，已由工具渲染/提示修复。详见 [novel-eval-plan.md](novel-eval-plan.md) §7。
- **2026-12-23 小说侧基线 `baseline-v0`（射雕 10 题，真实模型，非 UI smoke）**：`mimo/mimo-v2.6-flash`（备用 `deepseek/deepseek-flash`）、`regular`、每题新会话、隔离数据目录 `data/novel/eval/runs/baseline-v0/data/`、单题 240s；`python -m bookfriend.novel_app.eval --cases data/novel/eval/shediao-10.jsonl --book-id book-c1636e3e --run-dir data/novel/eval/runs/baseline-v0 --timeout 240`。结果：**8/10 完成**（SD-04、SD-08 240s 超时），**标准证据行段 17/26（65.38%）**、全锚点 4/10；**链接引文 186 条：verified 137 / partial 3 / notFound 46（73.66%）**；工具 82 次（`search_text` 54 / `read_chapter` 24 / `list_chapters` 4）；usage 总计 **1,029,145 tokens**（57 calls）；总耗时 **1136.2s**（均 113.62s）。人工 0/1/2：7×2、SD-05=1、2×0（超时），均分 1.50/2（完成题 1.875）。失败主因见 [novel-eval-plan.md](novel-eval-plan.md) §6（查证停不下来/超时、SD-05 漏前因链、引文不逐字 46/186、部分锚点口径误差）；核验器 v2 重算，原始 v1 报告保留在本地同目录。原始 `results.json`/`report.md` 仅在本地 `data/`，不入库、不含密钥。
- **2026-12-22 最终收口轮（历史树构建 `index-Dj3vS07y.js`）**：在书友产品形态下用真实 `.env` 做有界书内聊天 smoke（真实 Chrome headless，临时数据目录/端口，不触碰用户 8000 实例与 `data/`，不记录密钥）：主路由 `mimo-v2.6-flash` 2.05s；回退路由 `deepseek-flash` 1.01s；主路由 base URL 指向关闭回环端口后自动回退 `deepseek-flash` 29.20s（`mimo-chat` 熔断仍 `closed`、failures=1）；三场景 0 console/page error。仅验证有界 chat smoke 与一次传输失败自动回退。
- **2026-12-22 手动模型切换轮**：使用本机回环/脚本化 provider 的自动测试与 E2E 验证切换/持久化/回退/运行中延后/Inspector 交互；**未重跑真实付费模型**。
- 更早的 2026-12-19/20/21 真实界面/模型/提示词 A/B/C 观察只保留在 git 历史；不作为当前构建验收。
- 自动测试/CI 不调用真实付费 LLM、不联网；真实模型验证需本地 `.env` 手工执行，证据放仓库外，不记录密钥。

## 4. 已知未覆盖 / 边界与风险（当前）

- **真实模型矩阵**：此前轮次已做 3 条配置路由的基础探针、射雕 regular/research 有界评测（research 模式已后续裁撤，仅作历史记录）与真实 Chrome 验收（均走已配置 chat_completions 真实模型）；真实工具审批、压缩、429/5xx/超时/流中断、熔断打开后恢复、多次手动切换、Anthropic Messages / OpenAI Responses 真实端点仍未做真实联网验证（有 fake transport/回环测试与三协议文本/usage/工具调用流契约测试；工具调用错误分支仍待补）。
- **SSE/生命周期框架边界**：CLI/fixture 用 `LocalServer` + `timeout_graceful_shutdown=5.0`，`create_app` 暴露 `app.state.shutdown_event`；SSE 发布即唤醒、`HARNESS_SSE_POLL_S` 仅兜底检查；原生 `uvicorn bookfriend.composition:create_app --factory` 的信号关停可用，但仅程序化改 `server.should_exit`、无信号且无 timeout 时仍可能等待活跃 SSE（嵌入方需 `LocalServer` 或显式置事件）。
- **列表/性能**：snapshot 改为尾部窗口 + 游标分页且投影增量推进，但未做 10k/50k 事件墙钟基线门禁（有复杂度/不重算断言测试）；前端 `Ctrl+F` 仅覆盖已加载页；窗口/页上限由 `HARNESS_SESSION_MESSAGE_WINDOW` 控制，超过时游标空页需刷新快照；`repair_all_open_turns` 对已闭合会话走尾部快路径，未闭合/不确定仍全量，启动仍需读取每个会话 header/尾部；`session-index` 旧版/坏索引/尾摘要不符仍回退全量只读扫描；历史合成 claim-pending 无 open turn 时 list/view `needsResume` 可能不一致（线上不可达）。
- **书友域边界**：仅详细正则识别，带说明文字的目录条目、仅 1 个标题/无前置的单章、连续卷标记、混合多格式一次最多学一条规则、中文标题 60 字符上限、`节/话/集/幕` 需分隔均按设计处理；`--json --help` 仍为 argparse 人类帮助；CLI `books --json` 不输出坏书 `errors`（HTTP/Agent 才带）；单次读取不设上下文边界（超长章节由工具输出预算截断并提示分段）；整文件上传在内存处理、无进度百分比。
- **大书/基准边界**：HTTP 导入上限仍为 32 MiB，剑来 38 MiB 只通过 `NovelLibrary` 临时目录基准验证，未改安全上限；千章书每次 `load_book`/指纹仍做一次目录扫描，优化后约 0.02–0.04s/次；首个新查询需全量扫描（剑来 1347 万字约 2.5s），相同查询缓存上限 100,000 匹配行号（最多 8 个查询/书），更高频匹配不入查询缓存；`benchmark.py` 是手工墙钟观测而非 CI 门禁，`logs/benchmark-after-path-fix.json` 不入库。
- **并发/锁**：同进程读写锁与跨进程独占锁（Windows `LockFileEx`/Unix `flock`）均已有自动测试（`test_novel_cross_process_lock.py`，Windows CI job 另行覆盖本机主环境）；`list_books` 稳定态共享读、仅残留清理时先独占写；会话 lease/删除/卸载竞态有确定性测试，但真实高并发多客户端并非本地单用户目标；`ArtifactStore` 配额裁剪会使旧会话工具卡片的完整输出路径失效（有意取舍）。
- **小说侧评测边界**：目前仅《射雕英雄传》1 本、10 题（3 线索/4 串联/2 讨论/1 边界），当前书友统一为单一“边说边查”阅读流程（`eval.py` 不再有 `--mode`）；真实模型历史记录为 `baseline-v0`、`m2-nav-v1`、`m2-nav-v2` 三轮整组 + `m3-smoke-SD08` 单题 + 2026-12-24 的 regular 整组与已裁撤的 research 历史整组（人工评分仍为单人判读，本轮未重做人工评分）。题库 v0.1 仅在本地 `data/`，补 4 个同场景等价锚点（不对应新增判断点）；引文分为“原文引文/术语泛引号”为启发式分类（凭前置出处/紧邻引用标记/`cite:` 链接标签），`notFound` 主要是 OCR/标点/内层引号差异；裸行号章号继承仍是启发式（优先最近仅章号提及，遇复杂旁注可能误挂）。核验器 v5 补 `cite:` 协议解析并保留子代理等待/静默采样（供历史 research 产物离线重算，当前书友不暴露子代理工具）。章节索引、派生 canon、段落检索与定位工具已按用户决定移除；当前书友只保留原文/章节/行号与 4 个只读工具。评测题库/真实书/原始报告只在本地 `data/`，自动测试只用合成样本书；`novel_app/eval.py` 的部分 CLI/真实生成分支未全覆盖。测试分层见 `AGENTS.md`：此类局部评测/提示/题库改动只跑相关子集，默认不跑全量。
- **前端/E2E**：E2E 仅脚本化 fixture（无真实付费模型/真实工具调用流）；导出菜单/全历史分页合并/Markdown 渲染与错误指引有 Vitest 测试，真实浏览器下载交互未纳入自动 E2E（`frontend/e2e/real-smoke.mjs` 仅手工验证问答/引用/零 console/page error）；备份/恢复 CLI 只有合成数据测试，未对真实用户数据执行过 restore；真实移动设备、更多视口、`prefers-color-scheme` 初始浅色未逐项覆盖；205 条消息窗口只在 Vitest 组件层断言；历史分页/旧页合并/`loadEarlier` 有 Vitest 与后端集成测试，未新增 E2E 长历史用例；重连/刷新不重放实时 reasoning；无全局“始终展开/折叠思考过程”偏好；无会话重命名/PATCH API、无任务完整输出读取接口、子代理只读快照无实时直播；Markdown 远程图片只渲染链接；仅中文界面；无 PWA/离线缓存/旧浏览器保证。
- **前端构建**：Tailwind 扫描排除 `tests/`、`e2e/`、`frontend/README.md`，但其它顶层配置/文档仍可能影响 utility 生成，改后必须 `pnpm build` 并提交产物；单包接近 1MB 的上限（未做路由级拆包）。
- **文档清理**：旧设计/审查/实施任务卡/历史研究方案已删除，历史可查 git；旧 `docs/screenshots/` 为 2026-12-19 早期界面截图，仅历史参考。

## 5. CI 与复现

- `.github/workflows/python-ci.yml`：`backend`（Ubuntu + Python 3.12：`pip install -e ".[dev]"`、`ruff check src/bookfriend tests`、`coverage run -m pytest -q` + 覆盖率门禁、`python -m compileall -q src/bookfriend tests`）；`backend-windows`（Windows + Python 3.13：ruff/pytest/compileall，覆盖 `LockFileEx` 与平台差异）；`frontend`（pnpm lint/typecheck/test/format:check/build，然后 `git diff --exit-code -- ../src/bookfriend/local/web`）；`e2e`（Chromium：`pnpm exec playwright install --with-deps chromium`，`PLAYWRIGHT_CHANNEL=chromium pnpm e2e`，`if: always()` 上传 `frontend/playwright-report`/`frontend/test-results`）。
- 本地复现（不需要密钥）：

```bash
python -m pytest tests -q
ruff check src/bookfriend tests
python -m compileall -q src tests

cd frontend
pnpm lint && pnpm typecheck && pnpm test && pnpm format:check && pnpm build
pnpm e2e
# 多浏览器：PLAYWRIGHT_BROWSER=firefox pnpm e2e / webkit / chromium；CI 用 PLAYWRIGHT_CHANNEL=chromium
# Windows CRLF 工作树格式检查：pnpm exec prettier --check --end-of-line auto .

# 本地运维/演练（手工；真实模型/浏览器需本机 .env，证据放仓库外）
python -m bookfriend.backup export --data-dir data --output <仓库外.zip>
python -m bookfriend.benchmark [--book-file <外部只读TXT>] [--search-query <词>]
python -m bookfriend.novel_app.acceptance --book-id <id> --cases <bank.jsonl> --case-id SD-01 --browser
python -m bookfriend.novel_app.eval --cases data/novel/eval/shediao-10.v0.1.jsonl --book-id <id> --route <provider/model|provider/model/protocol>
```

- E2E 配置：单 worker、CI `retries=1`、45s 超时；`E2E_PORT` 默认 8231、`reuseExistingServer:false`；`E2E_DATA_DIR` 默认 `%TEMP%\bookfriend-e2e-data`，basename 以 `bookfriend-e2e-` 开头时 fixture 启动前清旧、正常退出/global-teardown 清理；硬杀最多留单个固定空目录，下次运行清理。
- 真实模型验收需要本地 `.env`（模型凭证、真实 `HARNESS_CONTEXT_WINDOW`/`HARNESS_MAX_OUTPUT_TOKENS`）；建议使用临时 `--data-dir` 与临时端口，完成后停服清理，不把密钥/证据写入仓库，结果回填本文 §3/§4 的简明记录即可。
