# Local Harness 开发指南

作用域：`bookfriend-ai` 仓库的 `feat/local-single-user` 分支。开始修改前先读本文件，再按需读：架构 [docs/architecture.md](docs/architecture.md)、书友域 [docs/novel.md](docs/novel.md)、记忆系统 [docs/memory-system-design.md](docs/memory-system-design.md)、数字/策略 [docs/harness-standards.md](docs/harness-standards.md)、最近验证 [docs/verification.md](docs/verification.md)、前端 [frontend/README.md](frontend/README.md)。

## 当前进行中任务（上下文压缩后先读）

- 当前方向：**书友记忆系统实现已拆除，处于方向讨论记录阶段，未定稿、实现等待**。当前讨论记录见 [docs/memory-system-design.md](docs/memory-system-design.md)（2026-12-26；非最终设计，顶部说明了已记录设想与待讨论项）；当前工作树已删除旧 v2 记忆实现（`novel_app/memory`、后端/前端/测试/备份/配置项均已移除），运行时无记忆 feature。等用户提供更多真实对话数据后，再讨论记忆触发如何挂载/调用、记忆最终形态与层次、读取/展示及实现方案。已记录的设想包括：约 800K 附近按比例（暂选 0.75）触发压缩、压缩触发时并行异步整理会话内 `memory_processed=0` 的可见对话、成功事务置 1、用户明确“记住……”由 Agent 调用记忆工具同步完成并回复确认；对话历史 RAG 检索（混合检索 + query 改写，检索原始可见对话）方向已认可；记忆打分/遗忘曲线仅记录了建议，触发方式待定。讨论定稿前不要按未定稿内容改代码/数据。v1 的 `harness/memory`、旧 PG store/旧表概念/旧测试已删除；不得恢复或为兼容旧行为打补丁（历史查 git）。
- 当前代码状态：旧 v2 记忆系统已拆除；保留 `CONTENT_REFUSED` 当前模型自动重试 2 次 + 耗尽提示/手动重试周期、CJK 加粗兜底、长引用内联可选中排版、数字占位引用降级（`[40:239](cite:40:239)` → 紧凑 citation marker 并去掉包裹括号）、引用来源卡懒加载并显示对应原文、一级页输入区上下文用量环 + 「上下文容量」Popover（`features/runtime/ContextUsage.tsx`，不显示消息/工具明细）、客户端 `messageId` 乐观对账、首条消息立即发送、取消保留 accepted 消息与 `agent/inbox/spliced` 刷新等既有修复。最新验证见 `docs/verification.md` §0；记忆系统讨论定稿前不要按 `docs/memory-system-design.md` 的未定稿内容实现。
- 记忆系统当前未实现，旧 v2 已拆除；后续若按讨论结果重新实现，边界约定仍是：只记读者对话产生的信息，不对小说原文/章节/人物设定/书内事实（canon）做记忆，不把原文检索改成向量记忆；`bookId` 只作不透明作用域字符串。
- 书友是读书讨论伙伴，不是虚拟女友/恋爱养成；不做亲密度/好感度/角色扮演，也不做自动 persona/relationship/affect/反思晋升。
- 设计核心契约：旧 v2 的 `fact`/`prospective`/`summary`、`turn/end` 抽取、`novel_app/memory` 实现、PostgreSQL `bookfriend_memory` 表与前端记忆管理页均已随拆除移除；未来记忆方案以 `docs/memory-system-design.md` 讨论定稿为准，未定稿前不得擅自恢复或实现。
- 分支 `feat/conversation-first`。不恢复调研模式、链式编排、分组 handoff、旧难题链式评测；`docs/开发讨论.md` 已删除（含“书内事实记忆/调研模式/Wiki”等废弃方向），旧记忆设计与 v2 实现已拆除，后续记忆讨论记录见 docs/memory-system-design.md（未定稿），历史都在 git。`docs/novel-eval-plan.md` 仅为已归档评测历史，不是当前设计/需求。
- 本机资源：项目 `.env`/现有模型路由；PostgreSQL/local-embed 为本机可用资源，但当前运行时不依赖它们（旧记忆系统已拆除）；不新增系统软件，数字登记按本文件规则处理。
- 验证进度同步到 `docs/verification.md`（§0 为最新快照，§1 为上一基线快照）与本文件；改代码后按下方“本地服务收尾”用 ZCode 后台任务重启并验证。

## 项目定位

- **本地单用户通用 Agent harness + 本地网页工作台**。不是多用户在线服务，不接 Java 平台/网关/配额，不复用旧 `bookfriend-web`、旧小说/书库业务或旧 `V1-06` 契约。
- **当前网页产品形态是“书友”**：书架 → 单本对话；书友统一采用“边说边查、持续反馈”的连续阅读体验，不再有常规/调研模式切换。书友 Agent 暂不接入子代理/任务工具（通用 harness 保留 subagent 能力）。旧无 `bookId` 会话只读保留，有 `bookId` 的旧会话由裸 `#<sessionId>` 自动定位。M2 的阅读器/overlay/`?view=novel` 已删除，不要加回。
- **通用内核保持业务无关**：长文本能力放 `novel/`，装配放 `novel_app/`；能放外层就不要写进 `harness/`。
- Python >= 3.10（本机 3.13），运行时依赖仅 FastAPI/Uvicorn，开发依赖 pytest/httpx/ruff/coverage（见 `pyproject.toml`）。前端 React 19 + TypeScript + Vite 8 + Tailwind CSS 4，Node >= 22.12、pnpm 11。

## 目录与职责

| 路径 | 职责 |
|---|---|
| `src/bookfriend/harness/` | 通用内核：`agent/`（turn/step/attempt、inbox、流式阶段）、`session/`（append-only JSONL、surface/views/payloads、增量 `read_model.py`、修复与尾部快路径、标题）、`llm/`（适配器、路由/回退/重试/熔断、usage）、`tools/`（注册、pipeline、审批、`artifacts.py` 输出预算/落盘、presentation）、`compaction/`、`context/`、`meter/`、`domain/`、`jobs/`、`subagent/`、`standards.py` |
| `src/bookfriend/local/` | 本地通用壳：`config.py`（`LocalSettings`/env 校验）、`features.py`（`SessionPolicy`/`LocalFeature` 接缝）、`runtime.py`（`LocalRuntime` 核心：状态构建/会话生命周期/关闭；组合 `runtime_support.py` 类型与构造辅助 + `runtime_events.py` 事件/SSE/编排监听 + `runtime_routing.py` 模型路由与元信息 + `runtime_views.py` 视图/分页/子代理与任务摘要 + `runtime_index.py` 列表摘要索引 mixin）、`session_runtime.py`（`SessionSlot`/`SessionRegistry`/lease/空闲卸载）、`session_index.py`（版本化摘要索引）、`sse.py`（`SubscriptionBuffer` 唤醒）、`approval.py`、`instructions.py`、`errors.py`、`server.py`（HTTP/SSE/安全边界/feature 校验/静态托管）、`web/`（构建产物） |
| `src/bookfriend/novel/` | 书友纯域（仅 stdlib/novel）：TXT 编码/导入、详细正则章节识别与切片、用户样例学习、全局规则库、章节存储/读取/检索（`cache.py` 有界搜索缓存）、坏书/坏章容错、共享读/独占写锁、CLI（`python -m bookfriend.novel`） |
| `src/bookfriend/novel_app/` | 书友显式 feature 装配：`feature.py`（`build_novel_feature` 只建一次 `NovelLibrary` 并共享）、`policy.py`（metadata/书籍校验/tool_filter/view_fields）、`domain.py`（4 个只读 Agent 工具 + prompt context）、`http.py`（`/api/novel/*`）、`errors.py`、`eval.py`（本地评测器）、`acceptance.py`（手工真实模型/真实浏览器有界验收） |
| `src/bookfriend/composition.py`、`__main__.py`、`backup.py`、`benchmark.py` | 生产组合根 `create_app()`：`LocalSettings.from_env()` + `build_novel_feature` + `local.server.create_app`；`bookfriend` CLI / uvicorn factory；本地数据备份/恢复 CLI；本地合成/只读书籍基准 CLI（手工，不调用真实模型） |
| `frontend/` | 独立前端工程：`src/App.tsx` 仅渲染 `features/novel/NovelApp`；通用壳 `features/workspace/`；线程/SSE 在 `features/thread/`；构建产物输出到 `src/bookfriend/local/web/` |
| `tests/` | pytest：内核、本地运行时/HTTP/SSE/安全/恢复/编排、书友域/API/阅读流程、静态架构边界；support/conftest 共用 |
| `frontend/tests/`、`frontend/e2e/` | Vitest 组件/逻辑测试；Playwright 真实浏览器 E2E + 脚本化 fixture server |
| `docs/` | 架构、标准、书友域契约、记忆系统讨论记录（未定稿）、验证快照与设计概念；不要恢复已删除的过程文档 |
| `.env.example`、`.github/workflows/python-ci.yml` | 本地配置示例；CI（Ubuntu 3.12 backend 覆盖率门禁、Windows 3.13 backend、前端测试/构建产物新鲜度、Chromium E2E） |

## 硬边界与不变量

- **导入方向**（静态测试守卫，必须保持）：
  - `harness` 只导入 stdlib + `bookfriend.harness.*`；不得导入 `local`/`novel`/`novel_app`。
  - `novel` 只导入 stdlib + `bookfriend.novel.*`；不得导入 `local`/`harness`/`novel_app`。
  - `local` 只导入 stdlib + FastAPI/Uvicorn/Pydantic/Starlette + `harness`/`local`；不得导入 `novel`/`novel_app`（包括已删除的 `local/novel_*`）。
  - `novel_app` 可导入 `local`/`harness`/`novel`，不得被反向导入。
  - 前端通用层（`components/`、`hooks/`、`lib/`、`features/{thread,sessions,runtime,workspace}/`、`api/{client,types}.ts`）不得 import `features/novel`/`api/novel` 或任何 novel 模块（含 `**/novel`）；由 `frontend/eslint.config.js` 禁止；novel 专用辅助函数放 `features/novel/`。
- **单一库**：`NovelLibrary` 只能由 `build_novel_feature` 创建一次，供 HTTP、Agent domain、SessionPolicy 共用；`create_app(runtime, features=...)` 遇到 domain/policy 未绑定、重复 feature/domain/路由/body-limit、settings 不一致会 fail-fast。`create_app(features=())` 是无 novel 的通用 app。
- **产品/配额**：没有账号/JWT/租户/多用户/quota/计费/单轮 token 预算；`AgentOptions.max_steps/max_tool_calls/turn_time_budget_s` 默认 `None`，需要时由本地 env 显式开启。保留运行时自保（LLM 超时/重试/回退/熔断、工具超时、取消、压缩、恢复）。
- **数字登记**：新增/修改限制数字先在 `harness/standards.py` 或 `local/config.py`（或所属域模块）登记默认值/来源/校验，再更新 `docs/harness-standards.md` 与测试；不要留未登记魔数。详细公式以标准文档和代码为准。
- **会话/恢复**：事件 append-only、seq 单调；读模型是事件纯 fold（`views.py` oracle），运行时以 `SessionProjection` 增量维护；启动修复未闭合 turn 采用尾部快路径（`SESSION_REPAIR_TAIL_BYTES=65536`），不确定回退全量；关闭/崩溃保留 pending 输入，必须显式 `POST /api/sessions/{id}/resume`（空闲且有 pending 时新消息 `409 PENDING_INPUTS`）；运行中发送进入 follow-up 队列；半成品以 `interrupted` 消息/`interruptedDraft` 呈现，不伪装完成。会话生命周期由 `SessionRegistry`/`SessionSlot` lease 协调：长操作持有 lease，删除/关闭置 closing 并等待 lease 归零，大 JSONL 解析不在全局锁内；空闲会话按 `HARNESS_SESSION_MAX_LOADED`(16)/`HARNESS_SESSION_IDLE_UNLOAD_S`(1800s) LRU 卸载，订阅/审批/待恢复/活跃子代理任务/在途 lease 期间不卸载。
- **消息窗口/分页**：`GET /api/sessions/{id}` 返回尾部窗口 `messages`（附 `anchorSeq`、`messagesTotal`、`hasEarlierMessages`、`nextBefore`、`messageWindow`，`HARNESS_SESSION_MESSAGE_WINDOW=200`）；`GET /api/sessions/{id}/messages?before=&limit=` 返回更早一页；前端 `threadReducer` 按锚点合并历史、保留旧页并在 compaction 失效时重置；`MESSAGE_WINDOW=200` 同时是本地渲染窗口。
- **SSE 双水位**：`snapshot.eventCount=P` 是已反映进视图的事件前缀长度；`snapshot.streamSeq` 是全局帧水位；SSE 只推送 `seq > snapshot.streamSeq` 的帧；前端 reducer 用 `streamSeq`/`viewSeq` 做刷新守卫。`SubscriptionBuffer` 有界（默认 1024），发布/溢出/关闭通过线程安全唤醒立即送达，溢出 `SSE_OVERFLOW` 后重连；`HARNESS_SSE_POLL_S`（默认 0.5s）仅作最大空转/心跳/关停兜底检查；关停时发 `closed` 帧。`create_app` 暴露 `app.state.shutdown_event`，`LocalServer` 在等待连接前触发；信号关停由 app lifespan 链式接管；原生 `uvicorn bookfriend.composition:create_app --factory` 仅程序化 `should_exit` 且无 timeout 仍可能等待。
- **本地安全**：只监听 loopback（`127.0.0.1`/`localhost`/`::1`）；校验 Host、Origin、`Sec-Fetch-Site`；跨站顶层导航只豁免 `/` 的 GET/HEAD document navigate；请求体默认 8 MiB（`/api/novel/import` 32 MiB override）；关闭 `/docs`、`/redoc`、`/openapi.json`；不泄露数据目录/密钥/指令正文。错误体统一 `{"detail","error":{"code","message","retryable"}}`（novel 的 `NEEDS_CHAPTER_FORMAT` 额外带 `error.prompt`）；请求校验失败统一 400 `INVALID_REQUEST`；路径命中 feature 通过 `error_prefixes` 声明的前缀（novel 为 `/api/novel`）时，框架级 404/405 也使用信封（`NOT_FOUND`/`METHOD_NOT_ALLOWED`，405 保留 `Allow`）；`local` 不得出现 novel 字样（静态守卫）。
- **模型路由**：每条启用路由必须显式给 `HARNESS_CONTEXT_WINDOW` 与 `HARNESS_MAX_OUTPUT_TOKENS`（缺失/非法启动失败）；主/备用路由都可配置，有效压缩参数取保守包络。默认只在瞬态错误上回退；手动切换 `PUT /api/model`（`{provider,model,protocol}`），所选路由置首、其余保留回退，持久化到 `<HARNESS_DATA_DIR>/model-selection.json`（不含密钥）；运行中回合/子代理保持当前路由到结束，随后自动同步。`GET /api/health` 的顶层 `provider/model/protocol` 是当前活动路由。
- **工具/审批**：`ToolDefinition` 声明 `read_only/idempotent/destructive/open_world/requires_approval`；默认放行只读工具与本地编排/控制工具 allowlist，其余非只读工具走网页审批（`LocalApprovalBroker` ↔ `pendingApprovals`/`approval`/`approval_resolved`）；未注入 approval 时 pipeline fail-closed；工具输出超预算经 `ArtifactStore` 落盘到 `<data_dir>/artifacts/<session_id>/` 并在历史中截断，按 `HARNESS_ARTIFACTS_MAX_BYTES`（默认 512 MiB，0 关闭裁剪）清理最旧文件，会话删除（含子代理归属）回收、启动清理孤儿目录；`callView/resultView/meta` 必须被前端消费。非 pending 解决返回 `409 APPROVAL_NOT_PENDING`。
- **instructions**：`HARNESS_INSTRUCTIONS_FILES` 空时自动发现启动目录的 `AGENTS.md`（缺失跳过），`off` 禁用，显式列表按相对启动目录解析；显式文件缺失/非 UTF-8/超 `HARNESS_INSTRUCTIONS_MAX_BYTES`（默认 65536 字节）启动失败；内容只进 system prompt 的 `local-instructions` section，`/api/health` 只暴露元数据；运行中修改需重启。
- **本地编排**：`HARNESS_JOBS_ENABLED`、`HARNESS_JOB_GLOBAL_LIMIT`、`HARNESS_JOB_MAX_CONCURRENT_PER_OWNER`、`HARNESS_SUBAGENTS_ENABLED`、`HARNESS_SUBAGENT_MAX_ACTIVE`、`HARNESS_SUBAGENT_MAX_DEPTH`、`HARNESS_MAX_ACTIVE_SUBAGENTS` 由 `LocalSettings` 校验；这些是本地资源护栏，不是多用户配额。子代理会话 `origin=subagent` 不进主列表；父会话只读查看；关闭/删除父会话清理子代理树、job owner、监听和注册。
- **书友数据**：数据在 `<data_dir>/novel/`（`library/<book_id>/book.json` + `chapters/NNNN.txt`、全局 `rules.json`）；只靠详细正则识别章节，没有固定字数片段保底，也没有固定字数/行数读取截断；用户样例学习成功才写全局规则库并建书，失败回滚不建书；坏书单本容错（列表附 `errors`，可按合法 ID 删除），坏章/空章/元数据不一致为 `BOOK_CORRUPT`；读写锁为同进程读写 + 跨进程共享/独占文件锁（测试含跨进程探针）；`list_books` 稳定态共享读、仅检测到残留 artifact 时先独占清理；`NovelLibrary` 持有有界 `BookTextCache`（行 + 查询缓存缓存匹配行号，书籍/章节文件指纹失效）；`load_book`/指纹用目录扫描一次校验章文件，规范章节路径走不调用 `Path.resolve()` 的快速路径（非规范/符号链接仍严格校验）；标题/作者清洗并限长 200/120；用户规则不得占用内置 ID。细节见 [docs/novel.md](docs/novel.md)。
- **前端**：`src/bookfriend/local/web/` 是构建产物，**不要手改**；改 `frontend/` 后必须 `pnpm build` 并提交产物同步。Markdown 用 `react-markdown` + `remark-gfm`，禁用 `rehype-raw`/`skipHtml`/`dangerouslySetInnerHTML`；URL 白名单 `http/https/mailto/tel/#` 与受控引用协议 `cite:<seq>:<line>[-<end>]`（仅由引用组件消费，不导航），远程图片只渲染为链接；不引入远程字体/CDN/遥测；保持中性安静的工具界面、12px 最小辅助字号、零 console/page error；E2E axe 扫描 serious/critical=0。顶栏支持导出会话 Markdown/JSON（按游标拉全历史，只读），错误提示统一经 `lib/errorGuidance.ts` 附可操作建议与可重试/状态信息。手动真实浏览器脚本 `frontend/e2e/real-smoke.mjs` 不被自动 E2E glob 匹配，需本地 `.env` 手工执行。Tailwind `@source not` 已排除 README/tests/e2e，新增顶层文档/配置可能改变 utility 扫描，改后重跑 build。

## 常用命令

```bash
python -m pytest tests -q
python -m coverage run -m pytest tests -q && python -m coverage report
ruff check src/bookfriend tests
python -m compileall -q src tests

cd frontend
pnpm lint && pnpm typecheck && pnpm test && pnpm format:check && pnpm build
pnpm e2e        # 默认系统 Chrome；PLAYWRIGHT_BROWSER=firefox|webkit|chromium 可切换；CI 用 PLAYWRIGHT_CHANNEL=chromium

bookfriend --host 127.0.0.1 --port 8000
python -m bookfriend.novel --help
python -m bookfriend.backup --help       # 导出/恢复 sessions、novel、rules、model-selection（不含 .env）
python -m bookfriend.benchmark --help    # 合成会话 + 可选只读 TXT 导入基准；不调用真实模型
python -m bookfriend.novel_app.acceptance --help  # 手工真实路由/浏览器验收（需本机 .env）
```

- 自动测试不调用真实付费 LLM、不联网；使用 fake/scripted adapter、本机回环假 provider 或 `frontend/e2e/fixture_server.py`。
- 真实模型/真实浏览器验证需本地 `.env` 手工执行，结果写入 `docs/verification.md`（不记录密钥）。
- E2E fixture 使用固定 `E2E_DATA_DIR`（默认 `%TEMP%\bookfriend-e2e-data`），启动前清理、正常退出和 global teardown 兜底；不写仓库/`.env`/`data/`。
- **测试分层（按改动面选，默认不跑全量）**：
  - 文档、题库、评测口径/核验器、提示词文案等局部改动：只跑受影响子集，例如 `python -m pytest tests/test_novel_eval.py tests/test_novel_reading.py tests/test_architecture_boundaries.py tests/test_local_features.py -q`，配 `ruff`、`compileall` 与（若改了评测器）离线 `--rescore-run`。**不跑全量 `pytest tests`、不重跑整套覆盖率**；`docs/verification.md` 如未重跑全量，应注明“本轮未重跑全量”，不要改写整套快照计数。
  - 前端改动：只跑相关 Vitest 文件 + `pnpm lint/typecheck/test/format:check/build`（改 `frontend/` 必须 `pnpm build`）；只在相关交互涉及 E2E 时跑对应 spec，不默认整套 Playwright。
  - 全量 `coverage run -m pytest tests -q`、全套前端/Playwright：仅在改动 `harness/`、`local/runtime*`、`local/server.py`、feature 装配/安全边界、共享依赖/构建配置，或 CI、发版前、用户明确要求时运行。真实模型整轮评测同样需明确范围，不因局部改动整轮重跑。
  - **阶段性整理/收口**（用户明确要求时）：跑全量后端 coverage、全量前端 lint/typecheck/test/format:check/build、全套 Playwright E2E，整理 `docs/verification.md` 最新快照、核对过时测试/文档后提交并推 `origin` 当前分支，盯 CI 结果；日常局部改动仍按下述测试分层执行，不默认跑全量。

## 本地服务收尾（强约束）

- **每次完成编码修改结束前，必须重新拉起本地服务进程**：停止当前监听 `HARNESS_PORT`（默认 8000）的 bookfriend 进程，再用 `.venv` 的 Python 启动 `python -m bookfriend --host 127.0.0.1 --port 8000`，日志写入 `logs/server.out.log` / `logs/server.err.log`。
- 启动后必须确认 `GET http://127.0.0.1:8000/api/health` 返回 `ok: true` 且 `GET /` 返回 200；最终回复必须写明新进程 PID、监听地址/端口和健康检查结果。
- 只有用户明确要求“不要重启服务”时才可跳过；不要因为“怕影响当前会话”自行跳过。

## 协作与排查经验

- **提示词修改先核对、要克制**：先检查实际下发的 prompt（会话 JSONL / 域模块），区分提示词约束与模型自行理解；用户要求删除某条约束时直接删除，不擅自替换成新的约束；避免加入会鼓励过早停止查证的措辞。
- **模型答错先查会话证据链**：直接看 `data/sessions/<id>.jsonl` 的 `user/message`、`assistant/message`、`tool/call`、`tool/result`、reasoning stream 与 usage，区分工具缺陷（分页/编号/返回）和模型行为（跳过 offset、忽略 hasMore/read_chapter、先验补全）。真实模型复测使用隔离临时数据目录 + 新会话，不写网页原会话；token 统计以 usage 字段为准。
- **面向用户的工具反馈不要裸露内部技术细节**：`TOOL_ABORTED`、英文异常等底层信息只留在日志/诊断；手动取消映射为安静的“已停止”状态且不自动展开；真实错误避免重复“失败/结果”和双层边框，展开详情保持轻量。
- **引用展示保持正文干净**：正文只显示原文或判断，出处通过 `[显示文本](cite:章序号:行号[-结束行])` 的悬浮/聚焦/点击来源卡展示；提示词禁止重复引文与裸露 `[cite:...]`，前端对旧消息/无效引用/重复引文做降级；复制回复去掉引用 marker。
- **书友语气**：像和读过同一本书的朋友聊天，优先给明确回答和取舍；用户没有要求比较时，不默认输出“主推 / 备选一 / 备选二”或任务汇报模板。

## 修改约定

1. 先定位入口、调用链、相邻测试与文档；不要凭旧报告猜代码。文档以当前工作树为准，过时文档已删除，历史在 git 中。
2. `harness/` 代码保持无注释/docstring；靠命名、类型与测试表达。不要改 `AgentOptions` 默认护栏、事件协议或 surface 纯 fold 语义来绕问题。
3. 先写/改最小测试再修行为；不 skip/xfail/弱化断言/放宽超时换绿；测试失败必须复现并说明。
4. 不修改未授权范围；不新增运行时依赖（dev 工具依赖仅在明确需要时添加并登记）；不动 `main`/其他分支/外部项目/生产；不提交 `.env`、密钥、`data/`、临时日志/报告。
5. 除用户明确要求外不 commit/push；若被授权只推 `origin` 的当前分支。
6. 文档维护：架构/契约变化更新 `README.md`、`docs/architecture.md`、`docs/novel.md`、`docs/harness-standards.md` 或 `frontend/README.md`；测试/构建数字只在 `docs/verification.md` 记录为一次"最近验证快照"（写明树状态/日期），其他文档不重复硬编码计数，避免漂移。
