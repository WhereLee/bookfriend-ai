# 通用 Harness 验证记录（feat/local-single-user）

验证日期：2026-12-18 / 2026-12-19（Asia/Shanghai）。验证对象：本地单用户通用 Agent harness（`src/bookfriend/harness/` + `src/bookfriend/local/`）与网页前端工作台（`frontend/` + 构建产物 `src/bookfriend/local/web/`）；本轮为提交 `4f33818` 之后的界面“去 AI 味”重做与复验，并包含手动试用时发现的跨站顶层链接导航修复（后端安全中间件）。标准与数字见 [harness-standards.md](harness-standards.md)。

这份记录回答三个问题：**自动测试覆盖了什么、真实模型/浏览器实际跑通了什么、还有哪些明确边界**。它不是“零缺陷”或“生产可用”承诺；范围是本地单用户 harness。

## 1. 自动测试

```bash
python -m pytest tests -q
cd frontend
pnpm lint && pnpm typecheck && pnpm test && pnpm format:check && pnpm build && pnpm e2e
```

本轮（界面重做 + 跨站导航修复）结果：**684 passed**（40.07s，2 个第三方 `websockets` DeprecationWarning）；前端 **67 个 Vitest + 13 个 Playwright E2E** 全部通过（全新 fixture server 下 E2E 29.7s，含 axe 扫描、移动端/浅色/长标题布局回归与新增 `tone.spec.ts` 界面基调回归）；`eslint --max-warnings=0`、`tsc --noEmit`、`prettier --check`、`vite build` 全部通过；`ruff check src/bookfriend tests`（All checks passed）与 `compileall` 通过。界面重做未改后端，Python 测试原为 683；随后手动试用发现“从外部页面点击工作台链接被 `CROSS_SITE_BLOCKED` 拦截”，修复安全中间件并新增 1 个回归测试，Python 测试增至 684（前端无改动）。前端测试文件仍为 15 个 / 67 个 Vitest，E2E 由上轮 12 个增至 13 个（新增界面基调反 AI 味用例，并把 Topbar/Sidebar/Thread/Composer/Approval/Inspector 断言改为新界面文案与动态状态语义）。

稳定性观察：上一轮一次全量 Python 运行中 `tests/test_local_http_provider.py::test_local_http_truncated_stream_with_partial_does_not_fall_back_or_duplicate` 曾偶发失败（682 passed / 1 failed），单跑通过、随后全量通过；本轮多次全量运行均为全绿（最终 684 passed，40.07s）。该用例属于已有本机回环 HTTP 时序用例的偶发不稳定；记录在此，不宣称零偶发。后续可为 `_wait`/事件排空增加确定性同步条件。另：本轮手工调试时有一个长驻 fixture server 跨多次运行累积了同名会话，导致一次 `chat.spec.ts` 的“标题匹配会话行”严格模式歧义；已停掉长驻进程并用全新 fixture server 重跑 13/13 通过，同时把该断言收窄为 `[aria-current="page"]` 行。正常 `pnpm e2e`/CI 每次启动新 fixture server，不共享旧数据。

上一轮（harness 基线 670）新增的 Python 测试仍保留：

- `tests/test_local_http_provider.py`（11 个）：本机回环起一个真实 HTTP/SSE 的 OpenAI Chat Completions 假 provider，经 `LocalRuntime` 走真实的 `OpenAIChatAdapter`、`HttpTransport`、HTTP/重试/回退/审批/工具链路，不访问外网、不调用付费 API。
- `tests/test_local_scale.py`（1 个）：10,000 事件会话的启动、列表、首读、缓存读与增量重算预算。

新增故障矩阵（`tests/test_local_http_provider.py`）：

| 场景 | 验证行为 |
|---|---|
| SSE 工具调用 + 审批 | 真实 HTTP 请求带 `Authorization`/`model`/`stream`/工具 schema；`pendingApprovals` → `allow_once` → 工具执行 → 第二次请求带 tool message → 最终回答/展示卡/usage |
| HTTP 500 后重试成功 | 同路由重试（`max_retries=1`），出现 `llm/retry`，最终成功 |
| 瞬态 500 耗尽重试 → 回退 | 主路由失败后真实请求备用 provider，回答与 usage 来自备用路由 |
| HTTP 401 终态错误 | 不触发回退；SSE `error` 为 `AUTH`、`retryable=false`；无 assistant 消息 |
| 流已产生部分内容后断开 | 不回退（避免重复内容）；`STREAM_CLOSED`、`retryable=true`；保留 `interruptedDraft`；无 assistant 消息 |
| 空流/无内容响应 | 判定为瞬态错误并回退成功 |
| 流空闲超时 | 0.3s idle timeout → `TIMEOUT`、`retryable=true`；保留已输出片段，不挂起 |
| 慢流运行中取消 | `cancel` 后 5s 内回到 idle；无 pending approval；保留中断片段；不泄漏后台 turn |
| 上下文超限 | 400 context length → `CONTEXT_WINDOW_EXCEEDED`、`retryable=false`；无 assistant、无挂起 |
| 输出上限 `length` | 保留部分回答；`turn/end` 为 `max-tokens`；下一轮可继续 |
| `max_steps=1` | 工具执行后硬停：`turn/end` 为 `aborted`、不再发模型请求；用户可继续下一轮 |

顺带修复：本地 `_error_payload` 的 `retryable` 原先漏了 `STREAM_CLOSED`，与重试/回退语义不一致；现统一使用 `DEFAULT_RETRYABLE_CODES`（`src/bookfriend/local/runtime.py`），并由上述断开测试断言。

既有套件仍覆盖：压缩公式/触发/pending 预压缩/失败 warn 且 turn 继续、pinned brief/暖前缀/证据预算、工具输出预算/spill/超时/拒批、审批生命周期/取消/删除/关闭、SSE 有界队列/重放/snapshot、Host/Origin/body 安全、崩溃修复/中断草稿/坏文件/标题、子代理与 jobs、instructions 加载、配置 fail-fast。

前端测试覆盖（界面重做后）：`frontend/src/**/*.test.{ts,tsx}` 共 15 个文件 67 个测试——流协议/reducer、API 错误归一、格式化/消息辅助、Markdown 安全（XSS 语料、URL 白名单、远程图片不加载、代码复制）、工具卡 5 种视图/截断/自动展开折叠、审批区（busy/去重/多审批/空态）、Composer（IME/Enter/Shift/Ctrl/排队/恢复/禁用原因）、PendingInputsBar、Sidebar（搜索/分组/菜单/空错态/无事件计数）、Topbar（仅动态状态/排队/菜单/禁用压缩，空闲无状态行）、Inspector（概览/标签/终止确认/子代理/健康错误）、子代理对话框、Thread（新欢迎页/错误/流式抑制/中断/200 条窗口）。`frontend/e2e/*.spec.ts` 共 13 个 Playwright 测试：迟到草稿→GFM/代码复制→刷新恢复、错误后继续、流式取消→中断→继续、审批允许/拒绝、搜索/复制 ID/删除/失效深链、超长标题侧栏布局、移动端抽屉/审批/Inspector/无横向溢出、浅色主题、axe 扫描（欢迎/对话/审批/Inspector）与跳转链接/建议填充、以及新增 `tone.spec.ts`（首屏非营销页、无渐变/旧金色、空闲无常驻遥测/口号、消息头无品牌/字符计数）。E2E fixture 使用真实 FastAPI + `LocalRuntime` + SSE + 审批 broker，仅替换脚本化 LLM；不使用真实付费 API。

## 2. 真实模型与真实浏览器验收

环境：用户提供的真实 MiMo/DeepSeek 密钥写入本地 `.env`（`.gitignore`，未打印、未提交）；真实聊天模型为 `mimo-v2.6-flash`（Chat Completions，窗口 1,048,576，输出上限 65,536），备用为 `deepseek-flash`（`https://api.deepseek.com`）。验收用临时脚本，不进自动测试；自动测试仍只用 scripted/fake 与本机假 HTTP provider。以下为实际观察结果。

下表中 harness/API 结果仍然有效；其中“真实浏览器审批（Chrome CDP）”一行记录的是**前端重构前的手写网页壳**。新前端工作台的真实 Chrome/真实模型验收见 2.1。

| 场景 | 实际结果 |
|---|---|
| 基础对话 | MiMo 回复“收到”，真实 usage 入事件（calls=1） |
| 真实多轮上下文 | 第 1 轮“第一轮收到”；第 2 轮问上一轮回复，答“第一轮收到” |
| 运行中 follow-up 排队 | 长任务运行中提交“排队收到”；结束后 4 条 assistant 消息，`pendingInputs=[]`、`needsResume=false` |
| 真实流式取消 + 恢复 | 散文生成中收到 12 字后取消：`cancel=true`，assistant 消息 `interrupted=true`，无 `interruptedDraft`，status=idle；随后“恢复成功”正常回答；取消轮 usage `calls=5, estimatedCalls=1`，恢复后 `calls=6` |
| 真实工具调用 + 审批允许（API/SSE） | `save_note` → `pendingApprovals` → `allow_once` → 执行 → 模型答“已保存。”；SSE 收到 `approval`/`approval_resolved`/`live`/`status`/`event`；usage `calls=2, input=2534, output=83, cacheRead=3200, reasoning=68` |
| 真实审批拒绝 | `reject` 后工具未执行（calls=0）；tool result `isError=true, code=APPROVAL_REJECTED`；presentation 为 error；模型答“被拒绝”；pending 清空 |
| 真实子代理 | 父模型调用 `subagent`，子代理 `simple-child` 完成并返回“子代理完成”；catalog 为 completed；父最终回答“主代理收到”；child 记录可读；usage `calls=5`（含规划/推理/汇总） |
| 真实自动压缩（调小窗口） | `W=10000, O=4096, retain=600, summary cap=2048, T=5904`；第 1/2 轮 ctx 4323/5297，第 3 轮 pending 使总量 6217 越过阈值；产生 `compaction/start` → `compaction/summary`（provider `mimo-chat`，shadowed 2224 tokens，usage input=59/output=794/reasoning=375）→ `compaction/end`；压缩后 ctx 4576，第 3 轮正常回答“收到”；同配置复跑成功 |
| 真实压缩失败路径（刻意收紧摘要上限） | `summary cap=1024` 对带推理的 MiMo 过紧：`compaction/end` 记录 `summarizer finished with max-tokens`，无 summary 应用；turn 继续并正常回答“收到”，无数据丢失（该失败按 warning 语义处理，见 `test_pre_step_compaction_failure_warns_and_turn_continues`） |
| 真实 fallback（主路由不可达） | 主路由改为 `http://127.0.0.1:1`，备用为真实 DeepSeek；2.14s 回答“回退成功”；消息 source 为路由 `deepseek-chat` / model `deepseek-flash`；usage `calls=1, input=3167, output=57`；无错误 |
| 真实浏览器审批（Chrome CDP） | 真实 MiMo 调用 `save_note`；页面出现审批卡（含 `save_note` 与 `real-browser-check`）；点击允许后工具执行 1 次；工具卡 `Save note`/`save_note`/`Saved`；最终回答“已保存”；usage `calls=2, input=102, total=5801, cacheRead=5632`；`window.__errors=[]`、无 JS 日志错误 |

补充观察：

- 上述“真实自动压缩”第一次调参尝试（窗口 12000、摘要上限 1024）因 summary max-tokens 失败而只记录错误并继续；把摘要上限调到 2048 后成功。**推理模型的摘要上限要给推理 token 留余量**；默认值取 `O_eff`（真实 `.env` 下是 65536）是安全选择。
- 同配置自动压缩有一次运行在 120s 内以 `idle` 结束但未产出回复；当时未捕获到错误事件，随后同配置复跑 2 次均成功（上述记录是成功轮次）。这是一次**未归因的真实 provider 偶发失败**，不应当作 harness 可复现缺陷，也不能据此宣称真实 provider 永不失败；本地 HTTP 故障矩阵覆盖了错误分类/回退/中断路径。
- 真实压缩还观察到：若首条用户消息本身就远大于声明窗口，没有可压缩的既有历史，预压缩不会截断该消息；请求仍会发出，是否报错取决于 provider 的真实窗口。这是边界，不是自动截断。
- 消息 `source.provider` 记录的是带协议的内部路由 id（如 `mimo-chat`、`deepseek-chat`），不是 `.env` 里的裸 provider 名；这是路由隔离（provider+protocol）的实现结果。

### 2.1 界面“去 AI 味”重做后的真实模型 / Chrome 复验（2026-12-19）

环境与方式：同一份本地 `.env`（MiMo `mimo-v2.6-flash` 为主路由、DeepSeek `deepseek-flash` 备用，密钥未打印/提交）；临时脚本用 `LocalSettings.from_env()` 构建真实 `LocalRuntime`，只附加一个临时的 `save_note` 非只读 domain 工具（进程内记录；调用参数/结果遵循仓库工具契约），由 FastAPI 托管本轮最终构建产物（`frontend` 重做并重建后），Chrome 由 Playwright 驱动（桌面 1440×900、移动 390×844），使用全新临时数据目录。脚本、临时数据与 `.env` 均不进入仓库或自动测试。本轮验证针对上面的界面重做，**上一版（墨绿/金色界面）2.1 记录与截图已由本节替换**；此前发现并修复的长标题侧栏溢出仍由 `e2e/sessions.spec.ts` 回归覆盖。以下为实际观察：

| 场景 | 实际结果 |
|---|---|
| 空状态首屏 | 全新数据目录下首屏为“开始对话”短标题、一行说明与 3 条任务行；无 hero、功能卡、环境卡、品牌块或口号；空闲顶栏 `[role=status]` 元素数 0；侧栏无事件计数/“无账号”等文案，底部仅模型名 `mimo-v2.6-flash` + 主题/刷新图标。 |
| 真实流式 Markdown（桌面 + 移动） | 提示词要求 180 字以内、代码 ≤6 行的简短 Markdown；`streamingSeen=true`（流式起始可见“正在生成”），**19.16s** 完成。最终回答为二级标题“本地 Agent 优势” + 3 项无序列表 + 1 个 Python 代码块；折叠的“思考过程”里另含代码/列表，因此脚本 DOM 计数 `.code-block=5`、`li=9` 包含折叠内容。桌面滚动容器 `scrollHeight=clientHeight=750`（无需滚动、无“回到底部”按钮）；移动端 `691/691`、横向溢出 0；浅色主题 `bodyBg=rgb(250,250,249)`、代码块保持深色 `rgb(23,25,27)`。usage `calls=1, input=104, output=1225, cacheRead=2048, reasoning=1155, total=3377`。控制台/页面错误 0。 |
| 真实审批允许（桌面 + 移动） | 提示词要求调用 `save_note` 保存“真实模型验收-2026-12-19”；**3.10s** 出现“需要审批 1”，展示 `save_note`、`非只读 · 幂等` 纯文本副作用、摘要与原始参数 `{"text": "真实模型验收-2026-12-19"}`，顶栏状态为“等待审批”；移动端加载同一待审批会话，横向溢出 0、无错误。点击“允许一次”后 **1.73s** 回到 idle（全程 6.69s）；`presentations[0]={name:"save_note",status:"done",resultText:"已保存：真实模型验收-2026-12-19"}`，`pendingApprovals=0`，工具卡为“保存笔记 save_note 非只读 · 幂等 完成”；完成后活动侧栏行只剩时间、不再残留“生成中”。usage `calls=2, input=291, output=142, cacheRead=4096, reasoning=121, total=4529`。控制台/页面错误 0。 |
| 真实取消 + 中断 + 继续（桌面） | 约 500 字散文请求；模型先消耗大量 reasoning，**55.62s** 后出现可见流式文本；点击“停止生成”后 **138ms** 出现“已中断的回复（未完成）”，折叠思考过程并保留已输出正文；`assistant.interrupted=[false,false,true]`、`pendingApprovals=0`、`interruptedDraft=null`、`status=idle`。随后发送“请用一句话总结你刚才写的内容。”正常完成，中断消息仍保留（`interruptedStillShown=1`）；累计 usage `calls=2, total=13213`。控制台/页面错误 0。 |
| 全局控制台/布局 | 桌面与移动 context 的 console/page error 均为 0（`consoleErrors=[]`、`mobileConsoleErrors=[]`）；移动端审批与对话横向溢出均为 0；Inspector 完整显示模型/路由、会话、上下文与压缩设置、usage、熔断与指令文件；深浅主题与代码块对比度正常；axe 扫描 serious/critical = 0。 |

截图（真实 Chrome + 上述真实模型会话，存于 `docs/screenshots/`，均为本轮最终构建产物）：

- `desktop-welcome-dark.png`：全新数据目录的空状态首屏。
- `desktop-chat-dark.png` / `desktop-light.png` / `mobile-chat.png`：同一真实短 Markdown 会话的深色、浅色与移动端视图。
- `desktop-approval-dark.png` / `mobile-approval.png`：同一真实 `save_note` 待审批会话的桌面与移动端视图（拍于允许之前）。
- `desktop-inspector.png`：该 Markdown 会话的运行状态面板。

观察：MiMo 在真实调用中会把较长的分析性文字输出到 reasoning 块和/或可见文本里（本轮短 Markdown 请求的折叠思考过程含额外代码；审批后最终可见文本末尾为“已保存”并夹带模型自己的分析句）。UI 将 `reasoning` 块折叠为“思考过程”（不再显示字符数），对正常文本按 Markdown 渲染；折叠区的代码块/列表仍在 DOM 中，自动测试与统计时需区分可见回答与折叠内容。长 reasoning 会显著延迟可见正文出现（取消场景 55.62s 才看到流式正文）；这是 provider 输出行为，不是前端丢弃消息。取消/关闭时若尚无任何可见内容，仍不产生中断消息（见已知边界）。自动测试继续使用确定性 fixture，不把随机模型输出纳入断言。

### 2.2 手动试用发现并修复：跨站顶层链接被拦截（2026-12-19）

启动默认配置服务供网页试用后，从外部页面点击 `http://127.0.0.1:8000` 链接时浏览器收到 `403 CROSS_SITE_BLOCKED`（JSON：`cross-site requests are not allowed`）。原因是安全中间件原先对所有带 `Sec-Fetch-Site: same-site/cross-site` 的请求一律拒绝，没有区分“跨站 API/表单/子资源”与“用户点击链接打开的顶层页面导航”：链接点击会带 `Sec-Fetch-Site: cross-site`（或同站不同端口的 `same-site`）+ `Sec-Fetch-Mode: navigate` + `Sec-Fetch-Dest: document`，而直接粘贴地址/刷新带 `none`，所以此前自动 E2E 与手工直连没有暴露。

修复与验证：

- 中间件仅对 **非 `/api` 路径的 `GET`/`HEAD` 顶层文档导航**（`Sec-Fetch-Mode: navigate` + `Sec-Fetch-Dest: document`）放行；`/` 的 HTML 响应增加 `X-Frame-Options: DENY` 与 `Content-Security-Policy: frame-ancestors 'none'`。跨站 API、跨站表单 POST、iframe 嵌套（`Sec-Fetch-Dest: iframe`）与子资源加载（`script`/`no-cors` 等）仍返回 403；`Origin`/Host 检查不变。
- 新增回归测试 `tests/test_local_security.py::test_cross_site_top_level_navigation_is_allowed_but_actions_remain_blocked`（覆盖放行、API、表单、iframe、子资源、非法 Origin 与安全响应头）；`tests/test_local_security.py` 7 passed，Python 全量 `684 passed`（40.07s），`ruff check`、`compileall` 通过。
- 对运行中的默认服务用 `curl` 复验：跨站顶层导航请求 `/` 返回 `200 text/html`（带 `x-frame-options: DENY`、`content-security-policy: frame-ancestors 'none'`），同一组导航头请求 `/api/sessions` 仍返回 `403 CROSS_SITE_BLOCKED`，普通 `/api/health` 返回 200。修复后重启服务，默认入口仍为 `http://127.0.0.1:8000`。

## 3. 性能基线

环境：Windows 本机、Python 3.13、本地磁盘、单次观测；用于发现数量级问题，不是严格 benchmark。合成会话事件由 `test_local_scale.py` 同款结构生成（每轮 user/assistant/tool call/tool result）。

| 规模 | 文件 | 启动 | 首次 list | 缓存 list | 首次 session 视图 | 缓存视图 | 追加 1 事件后重算 | 初始 SSE snapshot |
|---|---|---|---|---|---|---|---|---|
| 10,000 事件 / 1 会话 | 1.8 MiB | 0.16s | 0.18s | <0.001s | 0.42s | 0.001s | 0.010s | 0.93 MiB |
| 50,000 事件 / 1 会话 | 9.1 MiB | 0.97s | 0.88s | <0.001s | 1.98s | 0.003s | 0.075s | 4.70 MiB |
| 100 会话 × 100 事件 | 1.8 MiB 总 | 0.23s | 0.195s | <0.001s | 0.003s（单会话） | — | — | — |
| 200 会话 × 50 事件 | 1.8 MiB 总 | 0.23s | 0.205s | <0.001s | 0.004s | — | — | — |
| 1000 会话 × 10 事件 | 2.3 MiB 总 | 0.56s | 0.509s | <0.001s | 0.001s | — | — | — |

结论：10k 事件在本地“首次读毫秒级到亚秒级、缓存读亚毫秒级”；50k 事件首读约 2s、snapshot 约 4.7MiB。**snapshot 是全量历史视图，没有分页**；事件继续增长时首次连接/重连的 JSON 与重算成本会线性上升，这是当前本地单用户实现的规模边界，长文本 domain 应通过压缩/工具输出落盘/按需读取控制事件与上下文规模。`tests/test_local_scale.py` 对 10k 事件设了宽松预算（启动/列表/首读/重算均 <5s，缓存读 <0.1s，snapshot <4MiB）。

前端构建体积（2026-12-19 界面重做后实测）：JS 844.83 KB（gzip 257.04 KB），CSS 46.54 KB（gzip 10.04 KB）；无远程字体、CDN 或分析脚本。未单独测 LCP/INP 等浏览器性能指标，不作数值宣称；长会话通过 200 条消息窗口、`memo` 消息项与合流刷新控制渲染与请求成本。

## 4. 明确未覆盖 / 边界

- **真实 Anthropic Messages / OpenAI Responses 未联网验证**：没有对应真实密钥。两套 adapter 有 fake transport 测试，本地配置与路由支持这两种协议；真实联网证据只在 MiMo/DeepSeek 的 Chat Completions 上取得。
- **长文本 domain 未做**：文本源、切块、检索、引用/证据、阅读器视图不在本轮；本轮只交付通用机制（工具契约、输出预算/spill、证据/暖前缀、压缩、恢复、SSE、安全）。
- **声明窗口不是本地硬拦截**：`W_eff`/`T` 驱动压缩与视图，但不会在发送前拒绝一条超过窗口的单个消息；provider 真实窗口更大时可能成功，更小时返回 `CONTEXT_WINDOW_EXCEEDED`。超限错误路径已测，但单条超大消息不会自动截断。
- **真实 provider 偶发失败**：见第 2 节；错误分类、重试、回退、中断与保留草稿由脚本/本机 HTTP 测试覆盖，但不保证外部 provider 永远可用。失败轮不自动重放；排队输入保留为 pending，需显式 resume。
- **摘要失败是 warning，不是 turn 失败**：默认摘要上限是模型输出上限；调得过小（对推理模型）会在 `compaction/end` 记录错误并继续当前 turn，不自动换更小预算重试。
- **`max_steps`** 是硬护栏：到点直接中止 turn（`turn/end` 为 `aborted`），不会给模型最后一次无工具收尾机会；已执行的工具结果保留，用户可继续下一轮。**`max-tokens`** 会保留部分 assistant 消息并结束该 turn，不自动续写。两者均有测试。
- **编排边界**：本地不内置后台任务生产者；`jobs` 需 domain/上层经 `runtime.jobs.start` 启动。网页里子代理记录是只读快照，不支持对子会话直接输入或继续。
- **规模边界**：见第 3 节；全量 snapshot 无分页，事件无上限清理（应通过压缩工具输出落盘等保持在合理量级）。
- **前端边界**（详见 [frontend/README.md](../frontend/README.md)）：后端无会话重命名/PATCH、job 输出/退出码读取接口，因此前端不提供改名与完整任务输出；只读子代理记录为打开时快照、无子代理实时流；实时 `reasoning` 增量不显示，只显示落盘后的思考过程；Markdown 远程图片只渲染为链接、不自动加载；SSE 断开期间禁止发送，但断线窗口内服务端快速错误帧不会在重连快照中重放；仅中文界面；单一依赖包约 845 KB（gzip ~257 KB），未做路由拆包；界面为本地工具语境的中性配色/单强调色，未做多语言/主题扩展（仅深/浅两套）。
- **真实模型输出边界**：MiMo 可能输出冗长分析性文字或 reasoning 块（UI 会折叠 reasoning 块），且长 reasoning 会显著延迟可见文本出现；取消时若尚无可见内容则不产生中断消息（见 2.1）。这些属于 provider 行为与“只保留可展示半成品”的语义，不是前端丢消息。

## 5. 复现方式

自动检查（不需要密钥）：

```bash
python -m pytest tests -q
ruff check src/bookfriend tests
python -m compileall -q src tests

cd frontend
pnpm lint
pnpm typecheck
pnpm test
pnpm format:check
pnpm build
pnpm e2e
```

真实模型/浏览器验收需要本地配置 `.env`（模型能力、密钥与真实窗口/输出上限），手工运行；本项目按约定**不在自动测试中调用真实付费 API**，也不提交 `.env`、密钥或 `data/`。本轮真实验收使用临时脚本（真实模型/Chrome）完成，结果记录在第 2 节与 2.1；真实失败路径的确定性回归由 `tests/test_local_http_provider.py` 与前端 fixture E2E 承担。
