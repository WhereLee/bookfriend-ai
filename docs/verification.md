# 验证与已知边界快照

本文记录**最近一次已完成的自动验证快照、真实模型/浏览器有界验证与当前未覆盖边界**。它是测试数、运行时间、构建产物大小与验证结论的唯一常驻记录；其他文档只链接这里，不重复硬编码计数。历史逐轮报告已从文档树移除（需要细节时查 git 历史）。

## 1. 当前快照（2026-12-22，`feat/local-single-user` 工作树）

- 代码基线：`d00181f`（`fix: 兼容 Chromium 422 状态文案差异`）+ 未提交的“手动模型切换”改动（`local/runtime.py`、`local/server.py`、`harness/agent/loop.py`、`harness/subagent/runtime.py`、前端 `api/client.ts`/`NovelApp.tsx`/`Inspector.tsx`/`Workspace.tsx`、fixture/E2E/测试、`.env.example` 与重建的 `local/web` 产物），以及本次文档清理（只改 `.md` 文档与 docs 增删，不改生产代码）。
- 构建产物（手动模型切换轮 `pnpm build`）：`src/bookfriend/local/web/assets/index-it6dHFo_.js`（894,429 B / gzip 271.79 KB）、`index-C66kZqZi.css`（49,048 B / gzip 10.30 KB）、`index.html`、`favicon.svg`。前端 README 被 `@source not` 排除；其它 docs 位于 `frontend/` 之外，不影响前端产物。
- 运行环境：Windows、Python 3.13.7、Node 24 / pnpm 11.28.5；E2E 默认系统 Chrome，另装 Playwright Firefox/WebKit/Chromium 做过矩阵。

| 套件 | 当前规模 | 最近实测 | 说明 |
|---|---|---|---|
| Python | 24 个 `test_*.py`（+ `tests/support/` 与 `conftest.py`，tests 全部 `.py` 7,932 非空 LOC）；**147 例** | 文档清理后重跑 `python -m pytest tests -q` → **147 passed, 2 warnings（40.96s）**；`ruff check src/bookfriend tests` 通过、`python -m compileall -q src tests` 通过（手动模型切换轮记录约 62.5s，耗时随机器负载波动） | 覆盖标准/配置、事件/修复/恢复、Agent 生命周期、LLM 韧性、工具/审批/预算、压缩、本地 HTTP/SSE/安全/feature 装配/编排、书友全部域/API/模式、静态边界；明细见 §2 |
| 前端 Vitest | 18 个测试文件（另 4 个 setup/support 文件），**87 例**，tests 目录 4,026 非空 LOC（含 support） | `pnpm lint`、`pnpm typecheck`、`pnpm test`（87 passed，约 12.9s）、`pnpm format:check`、`pnpm build` 通过 | jsdom + Testing Library；覆盖流协议/reducer 双水位、共享 API 错误归一、Markdown 安全、工具卡、审批、Composer/Sidebar/Topbar/Inspector/Thread、AppFlows、NovelImport/NovelApp/ResearchActivity |
| E2E | 5 个 spec / **8 条用例**；含 fixture/helpers/teardown 共 1,070 非空 LOC | Chrome **8/8 41.2s**、Firefox **8/8 54.3s**、WebKit **8/8 48.8s**；每轮 18 次稳定态 axe（serious/critical=0） | 脚本化 fixture + 真实 FastAPI/`LocalRuntime`/SSE/`build_novel_feature`；无外网/真实付费 API |

> 本次仅文档清理后如需更新快照，请重跑下列命令并把结果回填到本节（不要在其他文档复制计数）。

## 2. 自动测试覆盖地图

### Python（`tests/`）

| 文件 | 覆盖重点 |
|---|---|
| `test_standards_config.py` | Token/压缩/证据/默认值公式；`LocalSettings.from_env` fail-fast；`.env.example` 同步（未知/过期 key 检查）；instructions 发现/大小/非法；模型能力必填 |
| `test_session_events_repair.py` | 事件 payload 校验、JSONL 读写/损坏、surface fold、启动修复/幂等、标题规则 |
| `test_agent_lifecycle.py` | Agent turn/step/attempt、inbox、取消/恢复、pre-step hook、stream/tool 阶段 |
| `test_llm_resilience.py` | 重试/回退/超时/取消/熔断/usage/错误码/适配器协议转换（fake transport/回环假 provider） |
| `test_compaction_invariants.py` | 压缩区间选择/配对/证据/暖前缀/prune/摘要失败与手动压缩不变量 |
| `test_tools_approval_budget.py` | schema、副作用元数据、审批 allow/reject/unavailable、工具输出预算/落盘/展示、domain 顺序与 guidance |
| `test_harness_fixes.py` | B1–B5 回归：pre-step reject/claim 归还与跨重启 claim 丢弃、子代理 interrupt+队列/closing 窗口/父取消、TokenMeter anchor、circuit probe 早退释放、工具取消/prune 元数据/OutputRing 偏移/interruptedDraft 清理、`contextTokens` 工具与 pending 口径 |
| `test_harness_boundaries.py`、`test_architecture_boundaries.py` | 静态导入边界：`harness` 仅 stdlib/harness；`local` 零 novel/novel_app；`novel_app` 不被反向导入；旧 `local/novel_*` 不存在 |
| `test_local_view_model.py` | SessionView/列表健康一致性、快照前缀、事件/帧双水位、手动模型切换/回退/持久化/重启恢复/运行中延后/非法路由/未配置、工具准备 live 帧 |
| `test_local_http_sse.py` | 真实 uvicorn：审批允许/重复 409/取消清理、真实 SSE snapshot/seq/重连、overflow 规范帧、压缩错误码、半流重连 |
| `test_local_security.py` | loopback Host/Origin/Sec-Fetch-Site 校验、跨站顶层导航仅 `/`、文档关闭、body limit 413、静态资源保护、统一错误信封 |
| `test_local_web_ui.py` | 构建产物存在/哈希引用、无 sourcemap、无旧资源、无手写 app.js、契约标记 |
| `test_local_sessions_recovery.py` | 崩溃修复 pending、409 PENDING_INPUTS、显式 resume、子代理只读/父删除不级联/404、优雅关闭保留队列、session-index 命中不读事件、损坏/版本/缺失会话隔离、标题 |
| `test_local_errors_parity.py` | 错误码表单一来源、HTTP/SSE/手动压缩/警告映射一致、请求校验信封、模型切换压缩失败映射 |
| `test_local_orchestration.py` | jobs 工具/HTTP/终止、subagent 委派/通知/只读详情/摘要缓存与 400 字符预览/详情完整、子代理开关、空闲唤醒门控、精简委派 prompt |
| `test_local_features.py` | SessionPolicy metadata/view_fields/tool_filter、旧顶层兼容与严格 JSON 冲突、统一信封、`create_app` feature 校验/单库共享、SSE 关停（程序化+真实 SIGINT）、删除竞态、子会话监听释放 |
| `test_novel_rules.py`、`test_novel_import.py`、`test_novel_cli.py` | 章节正则与切片、编码/BOM、全局规则学习/复用/移除、重导入覆盖、路径安全、无截断大章读取、CLI JSON/UTF-8/交互/退出码 |
| `test_novel_service.py`、`test_novel_api.py` | `NovelLibrary` 门面、HTTP 端点与 32 MiB/8 MiB 限制、删除隔离、安全守卫、统一错误信封、404/405 信封、架构边界 |
| `test_novel_modes.py` | mode 规范化、旧无 mode 默认 research、新会话默认 regular/持久化/非法 400、提示词与工具暴露、常规模式边说边查脚本流程 |
| `test_novel_data_safety.py` | 坏书列表容错/诊断、可删损坏目录、线程并发读写锁、条件回滚/回滚失败、内置 ID 保护、坏章/空章 `BOOK_CORRUPT`、分页/参数契约、元数据清洗与限长、原子覆盖/备份恢复/删除 tombstone 清理 |

### 前端 Vitest（`frontend/tests/`，18 个测试文件 / 87 例）

- 逻辑/API：`lib/threadReducer.test.ts`（双水位/迟到帧/审批/live reasoning/tool）、`lib/stream.test.ts`、`lib/sessionState.test.ts`、`lib/helpers.test.tsx`（投影/窗口/标签）、`lib/novel.test.ts`、`api/client.test.ts`（含 `PUT /api/model`）、`api/novel.test.ts`（错误归一/上传）。
- 组件/流程：`components/Markdown.test.tsx`（XSS/白名单/远程图片/复制）、`components/tool/ToolViews.test.tsx`、`features/AppFlows.test.tsx`（审批失败/刷新隔离/3s 握手单飞/活动行点击/草稿保护/首条消息握手/移动端 Ctrl+K/模式仅草稿）、`Composer`、`Inspector`（含路由切换禁用/诊断/子代理页签）、`NovelApp`（深链/旧会话/书库失败/radiogroup/导航 epoch/模型切换）、`NovelImport`（上传/格式兜底/规则/移除小说/旧会话/书架）、`ResearchActivity`、`Sidebar`、`Thread`（欢迎/错误/流式/草稿/205→200 窗口/实时 reasoning/准备工具）、`Topbar`。

### Playwright E2E（`frontend/e2e/`，5 spec / 8 条用例）

- `interaction.spec.ts`（3）：① 书内审批允许（结果卡/保存）→ 拒绝（`APPROVAL_REJECTED`/继续回复）；② 慢流中断保留半成品并可续聊；③ 首条发送失败（`E2E_SEND_FAILED`）保留草稿并可重试 + 思考过程实时展开/折叠。
- `novel-mode.spec.ts`（1）：默认常规（无 ResearchActivity/`mode=regular`）+ 刷新持久化；新会话选择调研 → `mode=research`、ResearchActivity 可见、Inspector 子代理页签；2 次 axe。
- `shell.spec.ts`（2）：① 自定义格式上传 → 格式兜底 → 学规则 → 移动端模式 radiogroup → 规则库展示 → 第二本复用规则 → 移除规则 → 移除小说（确认框 axe）→ 390×844 无横向溢出；② 有书深链 `#sessionId` 自动定位 `?book=`；旧无书会话只读（禁用 Composer/无模式选择器/axe）并可删除。
- `quality.spec.ts`（1）：浅/深主题持久化与对比度、长标题、移动端、Inspector 模型路由手动切换（fixture→fixture-alt 并更新活动路由）、12 次 axe、界面基调（无 hero/功能卡/金色/常驻遥测等）。
- `tool-progress.spec.ts`（1）：慢速 `search_text` 参数流 → “正在准备搜索原文”+部分 detail → 准备行消失并出现正式工具卡。
- axe 合计：12 + 4（shell：书架/欢迎/移除确认框/旧会话只读）+ 2 = **18 次/轮**。
- fixture 能力：`fixture_server.py` 注册 `fixture`/`fixture-alt` 双路由（`fixture-markdown` 主、`fixture-backup` 备用，base URL 指向不监听的 `127.0.0.1:9` 由内存 adapter 响应）、`save_note` 非只读 domain 工具、触发词（Markdown/思考过程/慢流取消/子代理/慢 `search_text`/审批）、`FailFirstSend` 首条失败包装；临时 `E2E_DATA_DIR` 隔离并清理。

## 3. 真实模型与真实浏览器验证

- **2026-12-22 最终收口轮（历史树构建 `index-Dj3vS07y.js`）**：在书友产品形态下用真实 `.env` 做有界书内聊天 smoke（真实 Chrome headless，临时数据目录/端口，不触碰用户 8000 实例与 `data/`，不记录密钥）：主路由 `mimo-v2.6-flash` 2.05s；回退路由 `deepseek-flash` 1.01s；主路由 base URL 指向关闭回环端口后自动回退 `deepseek-flash` 29.20s（`mimo-chat` 熔断仍 `closed`、failures=1）；三场景 0 console/page error。仅验证有界 chat smoke 与一次传输失败自动回退。
- **2026-12-22 手动模型切换轮**：使用本机回环/脚本化 provider 的自动测试与 E2E 验证切换/持久化/回退/运行中延后/Inspector 交互；**未重跑真实付费模型**。
- 更早的 2026-12-19/20/21 真实界面/模型/提示词 A/B/C 观察只保留在 git 历史；不作为当前构建验收。
- 自动测试/CI 不调用真实付费 LLM、不联网；真实模型验证需本地 `.env` 手工执行，证据放仓库外，不记录密钥。

## 4. 已知未覆盖 / 边界与风险（当前）

- **真实模型矩阵**：真实工具/审批、压缩、429/5xx/超时/流中断、熔断打开后恢复、多次手动切换、Anthropic Messages / OpenAI Responses 真实端点均未做真实联网验证（有 fake transport/回环测试）。
- **SSE/生命周期框架边界**：CLI/fixture 用 `LocalServer` + `timeout_graceful_shutdown=5.0`，`create_app` 暴露 `app.state.shutdown_event`；原生 `uvicorn bookfriend.composition:create_app --factory` 的信号关停可用，但仅程序化改 `server.should_exit`、无信号且无 timeout 时可能等待活跃 SSE（嵌入方需 `LocalServer` 或显式置事件）。
- **列表/性能**：snapshot 是全量历史视图，无分页（前端仅 200 条窗口）；历史 10k/50k 事件基线不是当前门禁（随事件量线性增长）；`repair_all_open_turns` 启动期仍全量扫描未闭合 turn；`session-index` 未命中/legacy/坏索引会回退扫描；历史合成 claim-pending 无 open turn 时 list/view `needsResume` 可能不一致（线上不可达）。
- **书友域边界**：仅详细正则识别，带说明文字的目录条目、仅 1 个标题/无前置的单章、连续卷标记、混合多格式一次最多学一条规则、中文标题 60 字符上限、`节/话/集/幕` 需分隔均按设计处理；`--json --help` 仍为 argparse 人类帮助；CLI `books --json` 不输出坏书 `errors`（HTTP/Agent 才带）；单次读取不设上下文边界（超长章节由工具输出预算截断并提示分段）；整文件上传在内存处理、无进度百分比。
- **并发/锁**：同进程读写锁有并发/错误测试；跨进程共享/独占锁（Windows `LockFileEx`/Unix `flock`）已实现，但当前自动测试没有多进程探针（仅代码路径/历史仓库外探针）；`list_books` 因清理 artifact 持独占写锁；Windows 是主要验证平台。
- **前端/E2E**：E2E 仅脚本化 fixture（无真实付费模型/真实工具调用流）；真实移动设备、更多视口、`prefers-color-scheme` 初始浅色未逐项覆盖；3s 首条握手回退与 205 条消息窗口只在 Vitest 组件层断言（helper 依赖 `delay===3000` 且调用栈含 `NovelApp.tsx`）；重连/刷新不重放实时 reasoning；无全局“始终展开/折叠思考过程”偏好；无会话重命名/PATCH API、无任务完整输出读取接口、子代理只读快照无实时直播；Markdown 远程图片只渲染链接；仅中文界面；无 PWA/离线缓存/旧浏览器保证。
- **前端构建**：Tailwind 扫描排除 `tests/`、`e2e/`、`frontend/README.md`，但其它顶层配置/文档仍可能影响 utility 生成，改后必须 `pnpm build` 并提交产物；单包接近 1MB 的上限（未做路由级拆包）。
- **文档清理**：旧设计/审查/实施任务卡/历史研究方案已删除，历史可查 git；旧 `docs/screenshots/` 为 2026-12-19 早期界面截图，仅历史参考。

## 5. CI 与复现

- `.github/workflows/python-ci.yml`：`backend`（Python 3.12：`pip install -e ".[dev]"`、`ruff check src/bookfriend tests`、`python -m pytest -q`、`python -m compileall -q src/bookfriend tests`）；`frontend`（pnpm lint/typecheck/test/format:check/build，然后 `git diff --exit-code -- ../src/bookfriend/local/web`）；`e2e`（Chromium：`pnpm exec playwright install --with-deps chromium`，`PLAYWRIGHT_CHANNEL=chromium pnpm e2e`，`if: always()` 上传 `frontend/playwright-report`/`frontend/test-results`）。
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
