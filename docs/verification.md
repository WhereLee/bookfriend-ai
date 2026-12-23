# 验证与已知边界快照

本文记录**最近一次已完成的自动验证快照、真实模型/浏览器有界验证与当前未覆盖边界**。它是测试数、运行时间、构建产物大小与验证结论的唯一常驻记录；其他文档只链接这里，不重复硬编码计数。历史逐轮报告已从文档树移除（需要细节时查 git 历史）。

## 1. 当前快照（2026-12-24，`feat/local-single-user` 生命周期/资源/读模型重构）

- 代码基线：`c800686`（`feat: 收口书友工作台模型接入、引用交互与阶段验证`）+ 本轮重构工作树：`SessionRegistry`/`SessionSlot` lease 生命周期与空闲卸载（`local/session_runtime.py`）、增量 `SessionProjection` 与消息窗口/游标分页（`harness/session/read_model.py`、`GET /api/sessions/{id}/messages`、前端历史合并/加载更早页）、`ArtifactStore` 按会话归属/配额/回收/孤儿清理（`harness/tools/artifacts.py`）、`SessionIndexStore` v2 尾摘要签名与启动修复尾部快路径、`BookTextCache` 有界搜索缓存与 `list_books` 共享读锁、`SubscriptionBuffer` 事件唤醒（`local/sse.py`，`HARNESS_SSE_POLL_S` 默认 0.5s 兜底）；函数 UI 文案与模式工具面未改，前端仅新增历史分页/合并与滚动历史版本处理。
- 构建产物（本次全量 `pnpm build`）：`src/bookfriend/local/web/assets/index-TFUB-2lQ.js`（913,107 B / gzip 277.08 kB）、`index-CReFSHrx.css`（53,890 B / gzip 11.01 kB）、`index.html`、`favicon.svg`。
- 本次验证为**全量收口验证**：后端 `coverage run -m pytest tests -q`、ruff、compileall；前端 `pnpm lint`、`pnpm typecheck`、`pnpm test`、`pnpm build`、`prettier --check --end-of-line auto .`；全套 Playwright E2E（Chrome）；**本轮未重跑真实付费模型/真实浏览器多引擎矩阵**（历史记录保留在 §3）。Windows 工作树 `core.autocrlf=true` 导致默认 `pnpm format:check` 对所有文件报 CRLF；CI Linux LF 不受影响，本轮用 `--end-of-line auto` 验证改动文件格式。
- 运行环境：Windows、Python 3.13.7、Node 24 / pnpm 11.28.5；E2E 默认系统 Chrome。

| 套件 | 当前规模 | 最近实测 | 说明 |
|---|---|---|---|
| Python | 33 个 `test_*.py`（另有 `tests/support/` 与 `conftest.py`）；**193 例** | 全量 `coverage run -m pytest tests -q` → **193 passed，67.5s**；`ruff check src/bookfriend tests`、`python -m compileall -q src/bookfriend tests` 通过 | 覆盖标准/配置、事件/修复/恢复、读模型 oracle 与分页、会话 lease/卸载、artifact/索引/尾部修复、SSE 唤醒、Agent 生命周期、LLM 韧性、三协议适配器文本/usage 契约、工具/审批/预算、压缩、本地 HTTP/SSE/安全/feature 装配（含 `error_prefixes`）/编排、书友域/API/模式（4 工具）、搜索缓存/跨进程锁、小说侧评测器、引用输出与静态边界 |
| 后端覆盖率 | coverage 7.18.0，`source=bookfriend`；语句 **19,977** / 未覆盖 **5,097** | **74%**（`coverage report --format=total`）；门禁 `fail_under=70`（`pyproject.toml` + CI `backend` 的 `coverage report --sort=cover`） | 仅行覆盖率；`harness/llm` 部分协议适配器（工具调用/错误分支）/CLI/真实模型路径、`novel_app/eval.py` 的部分 CLI/真实生成分支未覆盖，属已知边界 |
| 前端 Vitest | **25 个测试文件**，**111 例** | 全量 `pnpm lint`、`pnpm typecheck`、`pnpm test`（111 passed，约 13.9s）、`pnpm build` 通过；改动文件格式经 `prettier --check --end-of-line auto` 通过 | jsdom + Testing Library；新增 `threadPagingReducer.test.ts`（尾部窗口/旧页合并/compaction 重置/去重）与 `ThreadPaging.test.tsx`（`loadEarlier`、刷新保留旧页），其余覆盖流协议/reducer 双水位、共享 API 错误归一、Markdown 安全/引用解析、工具卡/中止态、审批、Composer/Sidebar/Topbar/ModelSelect/Inspector/Thread、AppFlows、NovelImport/NovelApp/NovelCitation/ResearchActivity、novelUtils |
| E2E | 5 个 spec / **8 条用例**；含 fixture/helpers/teardown 共 1,159 非空 LOC | 本轮 Chrome **8/8 43.0s**；18 次稳定态 axe（serious/critical=0）；此前 Firefox 8/8 54.3s、WebKit 8/8 48.8s 为历史记录 | 脚本化 fixture + 真实 FastAPI/`LocalRuntime`/SSE/`build_novel_feature`；无外网/真实付费 API |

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
| `test_llm_resilience.py`、`test_llm_adapter_contracts.py` | 重试/回退/超时/取消/熔断/usage/错误码/适配器协议转换（fake transport/回环假 provider）；三协议（chat/responses/messages）共享文本流/usage/请求体/响应关闭契约 |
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
| `test_novel_modes.py` | mode 规范化、旧无 mode 默认 research、新会话默认 regular/持久化/非法 400、提示词与工具暴露、常规模式边说边查脚本流程 |
| `test_novel_data_safety.py` | 坏书列表容错/诊断、可删损坏目录、线程并发读写锁、条件回滚/回滚失败、内置 ID 保护、坏章/空章 `BOOK_CORRUPT`、分页/参数契约、元数据清洗与限长、原子覆盖/备份恢复/删除 tombstone 清理 |
| `test_novel_search_cache.py`、`test_novel_cross_process_lock.py` | 搜索行/查询缓存复用、分页、文件/损坏变化失效与 LRU/查询上限；跨进程独占锁阻塞与释放 |
| `test_novel_eval.py` | 小说侧评测器（12 例）：常见/上下文/`seq`/裸行号引用解析、无行号旁注不串章号与跨段上下文回归、等价锚点命中与非法 `replaces` schema、章节回退与非法行段、锚点召回与原文/术语引号分类核验、题库 schema/重复 ID/非法类型、隔离 run 复制、scripted 运行、`rescore_run` 离线重算 |

### 前端 Vitest（`frontend/tests/`，25 个测试文件 / 111 例）

- 逻辑/API：`lib/threadReducer.test.ts`（双水位/迟到帧/审批/live reasoning/tool）、`lib/threadPagingReducer.test.ts`（历史刷新合并/compaction 重置/旧页去重）、`lib/stream.test.ts`、`lib/sessionState.test.ts`、`lib/helpers.test.tsx`（投影/窗口/标签）、`lib/citations.test.ts`（`cite:` 解析/裸标记归一/重复引文合并/复制清理）、`features/NovelUtils.test.ts`、`api/client.test.ts`（含 `PUT /api/model`）、`api/novel.test.ts`（错误归一/上传/章节元数据）。
- 组件/流程：`components/Markdown.test.tsx`（XSS/白名单/远程图片/复制）、`components/tool/ToolViews.test.tsx`、`features/ThreadPaging.test.tsx`（`loadEarlier` 合并、刷新保留旧页）、`features/AppFlows.test.tsx`（审批失败/刷新隔离/3s 握手单飞/活动行点击/草稿保护/首条消息握手/移动端 Ctrl+K/模式仅草稿）、`Composer`、`ModelSelect`、`Inspector`（含只读路由/诊断/子代理页签）、`NovelApp`（深链/旧会话/书库失败/radiogroup/导航 epoch/模型切换）、`NovelCitation`（来源卡/悬浮聚焦/无效来源/复制）、`NovelImport`（上传/格式兜底/规则/移除小说/旧会话/书架）、`ResearchActivity`、`Sidebar`、`Thread`（欢迎/错误/流式/草稿/205→200 窗口/实时 reasoning/准备工具）、`ToolCard`（普通错误/审批自动展开/中止态）、`useStickToBottom`、`Topbar`。

### Playwright E2E（`frontend/e2e/`，5 spec / 8 条用例）

- `interaction.spec.ts`（3）：① 书内审批允许（结果卡/保存）→ 拒绝（`APPROVAL_REJECTED`/继续回复）；② 慢流中断保留半成品并可续聊；③ 首条发送失败（`E2E_SEND_FAILED`）保留草稿并可重试 + 思考过程实时展开/折叠。
- `novel-mode.spec.ts`（1）：默认常规（无 ResearchActivity/`mode=regular`）+ 刷新持久化；新会话选择调研 → `mode=research`、ResearchActivity 可见、Inspector 子代理页签；2 次 axe。
- `shell.spec.ts`（2）：① 自定义格式上传 → 格式兜底 → 学规则 → 移动端模式 radiogroup → 规则库展示 → 第二本复用规则 → 移除规则 → 移除小说（确认框 axe）→ 390×844 无横向溢出；② 有书深链 `#sessionId` 自动定位 `?book=`；旧无书会话只读（禁用 Composer/无模式选择器/axe）并可删除。
- `quality.spec.ts`（1）：浅/深主题持久化与对比度、长标题、移动端、Inspector 模型路由手动切换（fixture→fixture-alt 并更新活动路由）、12 次 axe、界面基调（无 hero/功能卡/金色/常驻遥测等）。
- `tool-progress.spec.ts`（1）：慢速 `search_text` 参数流 → “正在准备搜索原文”+部分 detail → 准备行消失并出现正式工具卡。
- axe 合计：12 + 4（shell：书架/欢迎/移除确认框/旧会话只读）+ 2 = **18 次/轮**。
- fixture 能力：`fixture_server.py` 注册 `fixture`/`fixture-alt` 双路由（`fixture-markdown` 主、`fixture-backup` 备用，base URL 指向不监听的 `127.0.0.1:9` 由内存 adapter 响应）、`save_note` 非只读 domain 工具、触发词（Markdown/思考过程/慢流取消/子代理/慢 `search_text`/审批）、`FailFirstSend` 首条失败包装；临时 `E2E_DATA_DIR` 隔离并清理。

## 3. 真实模型与真实浏览器验证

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

- **真实模型矩阵**：真实工具/审批、压缩、429/5xx/超时/流中断、熔断打开后恢复、多次手动切换、Anthropic Messages / OpenAI Responses 真实端点均未做真实联网验证（有 fake transport/回环测试与三协议文本/usage 契约测试；工具调用/错误分支契约仍待补）。
- **SSE/生命周期框架边界**：CLI/fixture 用 `LocalServer` + `timeout_graceful_shutdown=5.0`，`create_app` 暴露 `app.state.shutdown_event`；SSE 发布即唤醒、`HARNESS_SSE_POLL_S` 仅兜底检查；原生 `uvicorn bookfriend.composition:create_app --factory` 的信号关停可用，但仅程序化改 `server.should_exit`、无信号且无 timeout 时仍可能等待活跃 SSE（嵌入方需 `LocalServer` 或显式置事件）。
- **列表/性能**：snapshot 改为尾部窗口 + 游标分页且投影增量推进，但未做 10k/50k 事件墙钟基线门禁（有复杂度/不重算断言测试）；前端 `Ctrl+F` 仅覆盖已加载页；窗口/页上限由 `HARNESS_SESSION_MESSAGE_WINDOW` 控制，超过时游标空页需刷新快照；`repair_all_open_turns` 对已闭合会话走尾部快路径，未闭合/不确定仍全量，启动仍需读取每个会话 header/尾部；`session-index` 旧版/坏索引/尾摘要不符仍回退全量只读扫描；历史合成 claim-pending 无 open turn 时 list/view `needsResume` 可能不一致（线上不可达）。
- **书友域边界**：仅详细正则识别，带说明文字的目录条目、仅 1 个标题/无前置的单章、连续卷标记、混合多格式一次最多学一条规则、中文标题 60 字符上限、`节/话/集/幕` 需分隔均按设计处理；`--json --help` 仍为 argparse 人类帮助；CLI `books --json` 不输出坏书 `errors`（HTTP/Agent 才带）；单次读取不设上下文边界（超长章节由工具输出预算截断并提示分段）；整文件上传在内存处理、无进度百分比。
- **并发/锁**：同进程读写锁与跨进程独占锁（Windows `LockFileEx`/Unix `flock`）均已有自动测试（`test_novel_cross_process_lock.py`，Windows CI job 另行覆盖本机主环境）；`list_books` 稳定态共享读、仅残留清理时先独占写；会话 lease/删除/卸载竞态有确定性测试，但真实高并发多客户端并非本地单用户目标；`ArtifactStore` 配额裁剪会使旧会话工具卡片的完整输出路径失效（有意取舍）。
- **小说侧评测边界**：目前仅《射雕英雄传》1 本、10 题（3 线索/4 串联/2 讨论/1 边界）、`regular` 模式；真实模型历史记录为 `baseline-v0`、`m2-nav-v1`、`m2-nav-v2` 三轮整组 + `m3-smoke-SD08` 单题（无 `research` 模式基线；人工评分为单人判读）。题库 v0.1 仅在本地 `data/`，补 4 个同场景等价锚点（不对应新增判断点）；引文分为“原文引文/术语泛引号”为启发式分类（凭前置出处/紧邻引用标记），`notFound` 主要是 OCR/标点/内层引号差异；裸行号章号继承仍是启发式（优先最近仅章号提及，遇复杂旁注可能误挂）。章节索引、派生 canon、段落检索与定位工具已按用户决定移除；当前书友只保留原文/章节/行号与 4 个只读工具。评测题库/真实书/原始报告只在本地 `data/`，自动测试只用合成样本书；`novel_app/eval.py` 的部分 CLI/真实生成分支未全覆盖。测试分层见 `AGENTS.md`：此类局部评测/提示/题库改动只跑相关子集，默认不跑全量。
- **前端/E2E**：E2E 仅脚本化 fixture（无真实付费模型/真实工具调用流）；真实移动设备、更多视口、`prefers-color-scheme` 初始浅色未逐项覆盖；3s 首条握手回退与 205 条消息窗口只在 Vitest 组件层断言（helper 依赖 `delay===3000` 且调用栈含 `NovelApp.tsx`）；历史分页/旧页合并/`loadEarlier` 有 Vitest 与后端集成测试，未新增 E2E 长历史用例；重连/刷新不重放实时 reasoning；无全局“始终展开/折叠思考过程”偏好；无会话重命名/PATCH API、无任务完整输出读取接口、子代理只读快照无实时直播；Markdown 远程图片只渲染链接；仅中文界面；无 PWA/离线缓存/旧浏览器保证。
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
```

- E2E 配置：单 worker、CI `retries=1`、45s 超时；`E2E_PORT` 默认 8231、`reuseExistingServer:false`；`E2E_DATA_DIR` 默认 `%TEMP%\bookfriend-e2e-data`，basename 以 `bookfriend-e2e-` 开头时 fixture 启动前清旧、正常退出/global-teardown 清理；硬杀最多留单个固定空目录，下次运行清理。
- 真实模型验收需要本地 `.env`（模型凭证、真实 `HARNESS_CONTEXT_WINDOW`/`HARNESS_MAX_OUTPUT_TOKENS`）；建议使用临时 `--data-dir` 与临时端口，完成后停服清理，不把密钥/证据写入仓库，结果回填本文 §3/§4 的简明记录即可。
