# Local Harness

`bookfriend-ai` 的 `feat/local-single-user` 分支：**本地单用户通用 Agent harness + 本地网页工作台**。当前网页产品形态是“书友”：本地导入单本 TXT 小说，在书架上打开单本，与书友以**边说边查、持续反馈**的方式对话；阅读模式统一为这一种连续体验。

- 不依赖 Java 平台、配额/网关、多用户账号或旧 `bookfriend-web`；不做计费、多租户、并发准入。
- 通用内核保持业务无关；书友长文本域在 `src/bookfriend/novel/`，装配在 `src/bookfriend/novel_app/`。
- 旧 M2 阅读器/目录/overlay/`?view=novel` 已删除；旧无 `bookId` 会话保留为只读“旧会话”，有 `bookId` 的旧会话可从裸 `#<sessionId>` 自动定位。

> 技术细节：[架构与工程地图](docs/architecture.md) · [书友域契约](docs/novel.md) · [记忆系统讨论记录（未实现）](docs/memory-system-design.md) · [数字与策略标准](docs/harness-standards.md) · [最近验证快照](docs/verification.md) · [设计概念](docs/设计概念.md) · [小说侧评测计划（已归档）](docs/novel-eval-plan.md) · [前端开发说明](frontend/README.md) · [开发指南/AGENTS](AGENTS.md)

## 快速开始

要求 Python >= 3.10（本机验证 3.13）；修改前端另需 Node >= 22.12 与 pnpm 11。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# 编辑 .env：填写模型凭证，并填写与实际模型一致的 HARNESS_CONTEXT_WINDOW 与 HARNESS_MAX_OUTPUT_TOKENS
bookfriend --host 127.0.0.1 --port 8000
# 或：PYTHONPATH=src python -m bookfriend --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000>。只允许绑定 loopback（`127.0.0.1`/`localhost`/`::1`）；`--host 0.0.0.0` 等会启动失败（退出码 2）。模型窗口/输出上限或压缩配置缺失/非法同样启动失败，不会用隐藏默认值假装可用。没有配置模型 key 时服务仍可启动，页面提示配置模型，发送/压缩返回 `503 MODEL_NOT_CONFIGURED`。

网页使用仓库中已提交的构建产物 `src/bookfriend/local/web/`，**运行时不需要 Node**。只有修改前端源码时才需要 pnpm：

```bash
cd frontend
pnpm install
pnpm dev          # http://127.0.0.1:5173，/api 代理到 127.0.0.1:8000（可用 HARNESS_DEV_TARGET 改目标）
pnpm build        # 重新生成 ../src/bookfriend/local/web/（产物需与源码一起提交，禁止手改产物）
```

默认入口 `bookfriend.composition:create_app` 显式组合 `LocalSettings.from_env()` + `build_novel_feature(settings)` + `local.server.create_app(features=(...))`。`local.server.create_app(features=())` 是无 novel 的通用 app；测试/嵌入注入 runtime 时必须显式绑定 feature，否则 fail-fast。

## 目录

| 路径 | 职责 |
|---|---|
| `src/bookfriend/harness/` | 通用 Agent 内核：`agent/`（Agent/AgentLoop、inbox、turn/step/attempt、流式阶段）、`session/`（append-only JSONL、事件校验/修复与尾部快路径、surface/增量 `read_model`、views/payloads、标题）、`llm/`（适配器、路由/回退/重试/熔断、usage）、`tools/`（注册、pipeline、审批、`ArtifactStore` 输出预算落盘、presentation）、`compaction/`、`context/`、`meter/`、`domain/`、`jobs/`、`subagent/`、`standards.py` |
| `src/bookfriend/local/` | 本地通用运行壳：`config.py`（`LocalSettings`/env/模型能力校验）、`features.py`（`SessionPolicy`/`LocalFeature` 接缝）、`runtime.py`（`LocalRuntime` 核心：状态构建/会话生命周期/关闭；组合 `runtime_{support,events,routing,views,index}.py` mixin）、`session_runtime.py`（`SessionSlot`/`SessionRegistry`/lease/空闲卸载）、`session_index.py`（版本化摘要索引）、`sse.py`（订阅缓冲与唤醒）、`approval.py`、`instructions.py`、`errors.py`、`server.py`（FastAPI/SSE/安全中间件/feature 校验/静态托管）、`web/`（前端构建产物）；不 import `novel`/`novel_app` |
| `src/bookfriend/novel/` | 书友纯域（仅 stdlib/novel）：TXT 编码/解码、详细正则章节识别、用户样例学习与全局规则库、章节存储/读取/检索与有界搜索缓存（`cache.py`）、坏书容错、共享读/独占写锁、CLI（`python -m bookfriend.novel`） |
| `src/bookfriend/novel_app/` | 书友显式 feature：`feature.py`（唯一 `NovelLibrary` 共享）、`policy.py`（metadata/书籍校验/工具过滤/视图字段）、`domain.py`（4 个只读 Agent 工具 + prompt context）、`http.py`（`/api/novel/*`）、`errors.py`、`eval.py`（小说侧评测器）、`acceptance.py`（真实路由/浏览器有界验收 CLI） |
| `src/bookfriend/composition.py`、`__main__.py`、`backup.py`、`benchmark.py` | 生产组合根与 `bookfriend` CLI（uvicorn factory `bookfriend.composition:create_app`）；本地数据备份/恢复 CLI；合成会话与可选只读 TXT 基准 CLI（不调用真实模型） |
| `frontend/` | React 19 + TypeScript + Vite 8 + Tailwind CSS 4；`App.tsx` 只渲染 `features/novel/NovelApp`，通用壳 `features/workspace/`，线程/SSE 在 `features/thread/` |
| `tests/` | pytest：内核、本地运行时/HTTP/SSE/安全/恢复/编排、书友域/API/阅读流程、导入边界；当前规模与结果见 `docs/verification.md` |
| `docs/` | `architecture.md`、`novel.md`、`memory-system-design.md`（讨论记录，未实现）、`harness-standards.md`、`verification.md`、`设计概念.md` 与历史截图 |
| `.env.example`、`.github/workflows/python-ci.yml` | 配置示例；CI（后端 ruff/pytest/compileall、前端 lint/typecheck/test/build 产物新鲜度、Chromium E2E） |

## 本地运行模型

- **会话**：事件以 append-only JSONL 存在 `<HARNESS_DATA_DIR>/sessions/`；标题取显式标题或第一条非 context 用户消息（80 字符上限）；启动时修复未闭合 turn（`SESSION_REPAIR_TAIL_BYTES=65536` 尾部快速判定已闭合会话，任何不确定回退全量修复）；读模型是事件纯 fold（`views.py` 作为 oracle），运行时以 `SessionProjection` 按事件前缀增量维护。列表/视图派生 `messages`、`presentations`、`usage`、`interruptedDraft`、`pendingInputs`、`needsResume`、`jobs`、`subagents`、`pendingApprovals`、`circuit`、`instructions` 等，并附 feature policy 的 `view_fields`；`GET /api/sessions/{id}` 返回尾部消息窗口（`anchorSeq`、`messagesTotal`、`hasEarlierMessages`、`nextBefore`、`messageWindow`），`GET /api/sessions/{id}/messages?before=&limit=` 分页读取更早历史。`<HARNESS_DATA_DIR>/session-index/` 持久化版本化摘要索引（`version=2`，签名 `[mtime_ns,size,tailDigest]`；旧版/未命中/坏索引回退扫描）。
- **会话运行时资源**：`SessionRegistry`/`SessionSlot` 以每会话 lease 协调加载/操作/删除/卸载；大 JSONL 解析不占全局锁；空闲会话按 `HARNESS_SESSION_MAX_LOADED`（默认 16）和 `HARNESS_SESSION_IDLE_UNLOAD_S`（默认 1800s）LRU 卸载，订阅/审批/待恢复输入/活跃子代理与任务/在途操作期间不卸载；重载视图一致。工具输出落盘 `artifacts/<session_id>/` 由 `ArtifactStore` 管理，按 `HARNESS_ARTIFACTS_MAX_BYTES`（默认 512 MiB，0 关闭裁剪）清理最旧文件，删除会话（含子代理归属）回收，启动清理孤儿目录。
- **恢复**：关闭/崩溃保留未完成/排队输入；`needsResume` 时必须显式 `POST /api/sessions/{id}/resume`；空闲且有 pending 时新消息返回 `409 PENDING_INPUTS`；运行中发送进入 follow-up 队列。取消/关闭的半成品写 `assistant/message(interrupted=true)`；硬崩溃后的 `assistant/stream` 由 repair 重建为 `interruptedDraft`；UI 统一显示“已中断的回复（未完成）”。
- **SSE 双水位**：`GET /api/sessions/{id}/events` 首帧 `snapshot` 带 `eventCount=P`（已反映进视图的事件前缀长度）与 `streamSeq`（全局帧水位），以及 `liveText`/`pendingApprovals` 等完整视图；之后只推 `seq > snapshot.streamSeq` 的 `live`/`event`/`status`/`error`/`warning`/`approval`/`approval_resolved`/`job_event`/`subagent_event`/`closed` 帧。订阅缓冲 `SubscriptionBuffer` 有界（默认 1024），发布/溢出/关闭通过线程安全唤醒立即送达；溢出返回 `SSE_OVERFLOW` 并断开重连；`HARNESS_SSE_POLL_S`（默认 0.5s）仅作最大空转等待/心跳与关停兜底检查。前端 reducer 用 `streamSeq`/`viewSeq` 做刷新守卫并用 `anchorSeq` 合并分页历史。关停见 `docs/architecture.md` 与 `docs/harness-standards.md`。
- **模型与压缩**：每条启用路由（主路由 `HARNESS_*`、备用 `HARNESS_FALLBACK_*`、可选第三路由 `HARNESS_THIRD_*`，按此顺序形成回退链）必须显式声明 context window / max output tokens；启用多条时取保守包络推导压缩阈值/保留量/摘要上限/剪枝预算。阈值触发自动压缩，也可 `POST .../compact`；结构化暖前缀摘要、证据保留、pinned user brief、pending 输入预压缩、工具结果 token 预算裁剪与落盘均在标准文档登记。
- **手动模型切换**：已配置的主/备用/第三路由可从输入框底部的模型选择器或 `PUT /api/model`（`{provider,model,protocol}`）切换：所选路由置首、其余按原顺序保留为失败回退；`GET /api/health` 顶层 `provider/model/protocol` 反映活动路由（`routes` 列出全部配置路由）。选择原子持久化到 `<HARNESS_DATA_DIR>/model-selection.json`（仅 provider/model/protocol，无密钥），重启匹配时恢复；运行中回合/子代理保持当前路由到结束，空闲后/交付前自动同步。未知路由 `400 INVALID_REQUEST`，未配置模型 `503 MODEL_NOT_CONFIGURED`。
- **Hy4 flash 接入（Tencent Cloud TokenHub）**：`.env` 中 `HARNESS_PROVIDER=hy4`（别名 `hunyuan`/`tokenhub`）、`HARNESS_MODEL=hy4-flash`、`HARNESS_BASE_URL=https://tokenhub.tencentmaas.com/v1`（新加坡 `https://tokenhub-intl.tencentmaas.com/v1`；备用 `.cn` 域名，API Key 不跨站点）、`HARNESS_PROTOCOL=chat_completions`（也支持 `responses`、`anthropic_messages`）、`HARNESS_CONTEXT_WINDOW=1048576`、`HARNESS_MAX_OUTPUT_TOKENS=65536`；在根目录 `.env` 的 `HARNESS_API_KEY` 填 TokenHub API Key（不是 CAM SecretId/SecretKey；也可用 `TOKENHUB_API_KEY` 回退）。当前 `.env` 同时保留 DeepSeek 备用路由与 Mimo 第三路由，三条路由都出现在模型选择器里；请求失败日志包含 provider/model/code/status/request_id 与重试/回退原因。
- **LLM 自保**：只有瞬态错误（`RATE_LIMIT/SERVER/TIMEOUT/TRANSPORT/EMPTY_RESPONSE/STREAM_CLOSED`）默认自动回退；终态错误（AUTH/QUOTA/INVALID_REQUEST/CONTENT_REFUSED/CONTEXT_WINDOW_EXCEEDED 等）不自动换路由。请求/流超时、重试退避、熔断（默认 3 次/30s）、工具超时、取消均为运行时自保，不是配额。
- **工具与审批**：`ToolDefinition` 声明 `read_only/idempotent/destructive/open_world/requires_approval`；默认放行只读工具与本地编排/控制工具（`subagent` 控制组、`job_*`），其余非只读工具走网页审批区（允许一次/拒绝），未注入 approval provider 时 pipeline fail-closed。`cancel`/`delete_session`/`close` 清理 pending；审批经 `pendingApprovals`/`approval`/`approval_resolved` 重连恢复。工具输出超预算并落盘 `<HARNESS_DATA_DIR>/artifacts/`，事件记录 `truncated/originalTokens/omittedChars/spillPath`；工具 `callView/resultView/meta` 供前端卡片消费。
- **instructions**：启动时加载 `HARNESS_INSTRUCTIONS_FILES` 到 system prompt 的 `local-instructions` section；空=自动发现启动目录 `AGENTS.md`（缺失跳过），`off` 禁用，显式列表相对启动目录；显式缺失/非 UTF-8/超 `HARNESS_INSTRUCTIONS_MAX_BYTES`（默认 65536 字节）启动失败；health 只返回元数据；修改需重启。
- **本地编排**：`jobs`/`subagent` 默认启用，资源上限由 `HARNESS_JOB_GLOBAL_LIMIT`/`HARNESS_JOB_MAX_CONCURRENT_PER_OWNER`/`HARNESS_SUBAGENT_MAX_ACTIVE`/`HARNESS_SUBAGENT_MAX_DEPTH`/`HARNESS_MAX_ACTIVE_SUBAGENTS` 配置；子代理会话 `origin=subagent` 不进主列表，只读记录经父会话 API 查看；父快照子代理结果只给预览（约 400 字符），完整结果查详情接口；关闭/删除父会话清理子代理树、任务、监听。
- **运行时护栏默认关闭**：`HARNESS_MAX_STEPS`、`HARNESS_MAX_TOOL_CALLS`、`HARNESS_TURN_TIME_BUDGET_S` 默认为空；无 24M/单轮 token 预算、无账号/多用户并发配额。

## 本地 API 摘要

统一错误体 `{"detail": "...", "error": {"code","message","retryable"}}`；`RequestValidationError` 统一 400 `INVALID_REQUEST`；`/api/novel/*` 使用同一信封（仅 `NEEDS_CHAPTER_FORMAT` 带 `error.prompt`，`STORAGE_ERROR` 的 `retryable=true`）。完整字段/错误码见 `docs/architecture.md` 与 `docs/novel.md`。

- `GET /api/health`：模式、当前活动路由、全部路由能力、压缩生效值、instructions 元数据、熔断快照、审批模式、编排容量；不返回数据目录/密钥/指令正文。
- `PUT /api/model`：切换活动模型路由并返回最新 health。
- `GET /api/sessions`、`POST /api/sessions`（`{title, metadata}`；兼容旧顶层 `bookId` 合并进 metadata，同键类型/值冲突 400）、`GET /api/sessions/{id}`、`GET /api/sessions/{id}/messages?before=<anchorSeq>&limit=<n>`（更早消息页）、`DELETE /api/sessions/{id}`。
- `POST /api/sessions/{id}/messages`（202；运行中入队）、`POST .../cancel`、`POST .../resume`、`POST .../retry`（重试最近失败回合；`CONTENT_REFUSED` 默认自动重试 2 次并前端显示进度，耗尽后提示切换模型，手动重试再开启 2 次周期；复用原用户消息、不新增可见气泡）、`POST .../compact`。
- `POST /api/sessions/{id}/approvals/{approval_id}`（`{"decision":"allow"|"reject"}`；非 pending `409 APPROVAL_NOT_PENDING`）。
- `GET /api/sessions/{id}/subagents`、`GET .../subagents/{child_id}`；直接 GET 子代理会话 `409 SUBAGENT_SESSION_READ_ONLY`。
- `GET /api/sessions/{id}/jobs`、`POST .../jobs/{job_id}/kill`。
- `GET /api/sessions/{id}/events`（SSE）。
- `/api/novel/*`：`POST /api/novel/import?filename=&title=&author=&encoding=&sample=...`（原始 TXT 字节，32 MiB 上限）、`GET /api/novel/books`、`GET /api/novel/books/{id}/chapters[/{seq}?startLine=&endLine=]`、`GET /api/novel/rules`、`DELETE /api/novel/rules/{id}`（仅用户规则）、`DELETE /api/novel/books/{id}`。

安全边界：仅监听 loopback；校验 Host、Origin、`Sec-Fetch-Site` 与请求体大小（默认 8 MiB，novel 上传 32 MiB）；跨站顶层导航只豁免 `/` 的 GET/HEAD 文档导航；默认关闭 `/docs`、`/redoc`、`/openapi.json`；静态资源同样受保护。不要通过反向代理暴露。

## 书友（当前网页产品）

- **书架 → 单本对话**：书架列出本地小说（标题/作者/章节数/字数），支持上传 TXT、查看/移除用户规则、行尾「小说操作」移除小说（确认弹窗；失败保留原书并提示；成功后先剔除缓存再刷新）、无 `bookId` 旧会话“旧会话”分组只读查看/删除。章节识别失败时在弹窗内提示粘贴“第一章标题行原文”，学习成功才全局入库并建书；规则在后续同格式书自动复用。
- **单一阅读体验**：书友会话统一采用“边说边查、回答一点做一点”的连续反馈；主 Agent 直接使用 `search_text`/`list_chapters`/`read_chapter` 查证，不再提供常规/调研模式切换。书友会话始终隐藏子代理与任务工具（通用 harness 仍保留 subagent 能力，但暂不接入书友 Agent）；旧会话若带有历史 `mode` 元数据按普通书友会话处理，无 `bookId` 的旧会话仍只读。
- **书友 Agent 工具**：`list_books`、`list_chapters`、`read_chapter`、`search_text`（只读/幂等；省略 `book_id` 默认绑定书；`read_chapter` 默认整章+1-based 闭区间行范围、无固定截断；分页/上限见 `docs/novel.md`）。
- **数据**：`<data_dir>/novel/library/<book_id>/book.json` + `chapters/NNNN.txt`、全局 `<data_dir>/novel/rules.json`；坏书单本容错（列表响应带 `errors`）、坏章统一 `BOOK_CORRUPT`、读写锁为同进程读写 + 跨进程共享/独占文件锁（跨进程探针见 `tests/test_novel_cross_process_lock.py`）；`list_books` 稳定态共享读锁、仅检测到残留 artifact 时先独占清理；`NovelLibrary` 内建有界 `BookTextCache`（行缓存 + 查询匹配行号缓存，书籍/章节文件指纹失效）显著减少翻页搜索重复读盘；`load_book`/指纹用目录扫描一次校验章文件，规范章节路径避免逐章 `Path.resolve()`；标题/作者清洗并限长 200/120；用户规则不得占用内置 ID。完整契约见 `docs/novel.md`。
- **CLI 与本地运维**：
  - `python -m bookfriend.novel --help`（`import`、`books`、`chapters`、`read`、`rules list|remove`；`--json` stdout 统一 UTF-8，`--json --help` 仍为人类帮助）。与网页共用同一数据目录/全局规则库。
  - `python -m bookfriend.backup export --data-dir DIR --output ZIP [--no-artifacts]` / `restore ARCHIVE --target DIR [--force]`：归档 `sessions/`、`session-index/`、`novel/library/`、`novel/rules.json`、`model-selection.json` 与可选 `artifacts/`；带 manifest 文件大小/SHA-256 校验、路径穿越/未列出文件/符号链接拒绝；不导出 `.env` 或无关文件；`--force` 覆盖非空目录前自动改名备份。恢复前请停服。
  - `python -m bookfriend.benchmark [--book-file TXT] [--search-query Q]...`：合成会话/分页/索引/artifact + 可选只读导入外部 TXT 的基准，只使用临时数据目录；不调用真实模型。
  - `python -m bookfriend.novel_app.acceptance --book-id ID --cases BANK --case-id SD-01 --browser`：临时数据目录/端口启动本地服务，逐条探测已配置真实路由并跑真实 Chrome 有界问答；不修改源 `data/`，不写证据到仓库。

网页前端：中性石墨/纸白 + 单一低饱和蓝强调（深色默认，可切浅色并持久化）；安静、按需显示动态状态，空闲不显示徽章/事件计数/上下文遥测；辅助字号 ≥12px。顶栏菜单可导出当前会话 Markdown（含可读章节/行号引用、工具摘要、思考过程折叠）或 JSON（按游标自动加载全部历史，只读不修改会话）；错误提示统一附带可操作建议（错误码、可重试、HTTP 状态）。界面安全与可访问性约束（Markdown 无 `rehype-raw`、URL 白名单、远程图片仅链接、Radix 焦点、skip link、18 次稳定态 axe/轮等）见 `frontend/README.md` 与 `docs/verification.md`。

## 测试与检查

```bash
python -m pytest tests -q
python -m coverage run -m pytest tests -q && python -m coverage report
ruff check src/bookfriend tests
python -m compileall -q src tests

# 小说侧评测（真实模型；题库/报告在 data/ 本地，不入库）
python -m bookfriend.novel_app.eval --cases data/novel/eval/shediao-10.jsonl --book-id <book_id> --route provider/model

# 手工有界验收 / 合成基准 / 备份恢复
python -m bookfriend.novel_app.acceptance --book-id <book_id> --cases <bank.jsonl> --case-id SD-01 --browser
python -m bookfriend.benchmark --book-file <external.txt> --search-query <term>
python -m bookfriend.backup export --data-dir data --output <outside.zip>

cd frontend
pnpm lint && pnpm typecheck && pnpm test && pnpm format:check && pnpm build
pnpm e2e        # 默认系统 Chrome；PLAYWRIGHT_BROWSER=firefox|webkit|chromium 可切；CI 用 PLAYWRIGHT_CHANNEL=chromium
```

- 自动测试使用 scripted/fake adapter、本机回环假 provider 或 `frontend/e2e/fixture_server.py`，**不调用真实付费 LLM、不访问外网**；真实模型/浏览器验收需本地 `.env` 手工执行，结果记录在 `docs/verification.md`（不记录密钥）。
- 最近一次测试/构建规模与结果只维护在 `docs/verification.md`（避免多文档计数漂移）；修改测试或构建后更新该文件。
- CI：`.github/workflows/python-ci.yml` 的 `backend`（Ubuntu 3.12；ruff、覆盖率门禁 `fail_under=70`、compileall）、`backend-windows`（Windows + Python 3.13；ruff/pytest/compileall）、`frontend`（含 `git diff --exit-code -- ../src/bookfriend/local/web` 构建产物新鲜度检查）、`e2e`（Chromium + 报告/结果始终上传）。

## 筛选边界（借鉴/排除）

保留对长文本处理有用的通用机制：Agent turn/step/attempt 与恢复、append-only 事件与视图 fold、LLM 流式/工具调用/usage/重试回退熔断、工具 schema/审批/有界输出、上下文压缩/证据/暖前缀、SSE 水位/显式 resume、安全边界、本地 jobs/subagent 编排。

明确不做：shell/PTY/代码执行与编辑、sandbox/LSP/git、IDE/桌面/TUI/插件市场、skills/connectors 市场、遥测/云同步/账号/多人协作/配额计费、防剧透/阅读进度/跨本比较/写作续写（读者已通读、单本小说）；不恢复旧小说/书库/知识库/旧前端/旧接口。引用/证据体系与理解/讨论能力仍属后续（设计概念见 `docs/设计概念.md`）。
