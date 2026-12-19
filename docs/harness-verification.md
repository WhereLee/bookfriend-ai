# 通用 Harness 验证记录（feat/local-single-user）

验证日期：2026-12-19（Asia/Shanghai）。验证对象：本地单用户通用 Agent harness（`src/bookfriend/harness/` + `src/bookfriend/local/`）与网页前端工作台（`frontend/` + 构建产物 `src/bookfriend/local/web/`）。标准与数字见 [harness-standards.md](harness-standards.md)。

这份记录回答三个问题：**当前自动测试覆盖了什么、真实模型/浏览器历史验收观察到什么、还有哪些明确边界**。它不是“零缺陷”或“生产可用”承诺；范围是本地单用户 harness。

## 1. 当前自动测试基线（T3-P3 后）

```bash
python -m pytest tests -q
ruff check src/bookfriend tests
python -m compileall -q src tests
cd frontend
pnpm lint && pnpm typecheck && pnpm test && pnpm format:check && pnpm build && pnpm e2e
```

| 套件 | 当前规模 | 本轮实测 | 说明 |
|---|---|---|---|
| Python | **65 例 / 14 测试文件**（测试+support+conftest 3,236 LOC） | **65 passed**，2 个第三方 `websockets` DeprecationWarning，**14.40s**；`ruff` All checks passed；`compileall` exit 0 | 覆盖标准/配置、事件/修复/恢复、压缩、Agent 生命周期、LLM 韧性、工具/审批/预算、HTTP/SSE、安全、编排、视图 `eventCount`/`streamSeq`、构建产物与边界 |
| 前端 Vitest | **46 例 / 13 文件**；1,985 测试 LOC；support 498 行 | **10 连跑 10/10**，每次 46 passed / 13 files；首跑冷启动 **10.10s**，其余 **8.83–9.22s**（无 flake）；lint/typecheck/format exit 0；build 2.26s | jsdom + Testing Library + jest-dom；流协议/reducer/API/Markdown 安全/工具卡/审批/Composer/Sidebar/Topbar/Inspector/Thread/AppFlows |
| E2E | **6 例 / 5 spec**；spec 365 LOC；support：`helpers.ts` 58 行 + `fixture_server.py` 293 行 | **10 连跑 10/10**；每轮测试 **17.3–18.2s**、含启动 **18.95–19.75s**（目标 ≤25s）；无 flake；无残留 8231 端口/Playwright/fixture 进程；axe 四态 serious/critical=0。另以 `PLAYWRIGHT_CHANNEL=chromium` **6/6 通过一次**（20.6s，wall 22.22s） | Playwright 1.66.1 + `@axe-core/playwright` 4.14.1；本地默认系统 Chrome；`PLAYWRIGHT_CHANNEL=chromium` 使用 Playwright Chromium（需先 `pnpm exec playwright install chromium`）；fixture 为真实 FastAPI + `LocalRuntime` + SSE + 审批 broker + 脚本化 LLM，不访问外网/不调用付费 API |
| 构建/同步 | web 4 文件：`index.html`、`favicon.svg`、`index-CjLxh6Jy.js`（850,190 B）、`index-B6qrOtOw.css`（46,319 B） | `pnpm build` 后与 baseline-v8 **逐字节一致**（4/4 SHA256 相等）；E2E 文件未进入 CSS/JS（`@source not "../../e2e/**"` 生效） | JS gzip 258.71 KB；CSS gzip 9.99 KB；CI 用 `git diff --exit-code` 校验产物新鲜度 |

说明：

- **旧套件已淘汰**：历史全量套件（当时记录 684 Python + 67 Vitest + 13 Playwright E2E）不再保留在当前树；旧 oracle 归档（含被移除的测试）仅用于交叉回看，过滤 6 个依赖已移除 projection API 的模块后 **646 passed / 39.67s**（本轮确认，仅归档参考，**不是当前门禁**；被过滤的 6 模块共 38 例不在此 646 内）。
- **E2E 支持计与临时目录**：`spec 365 LOC ≤ 450`；fixture/helpers 351 行单独报告；fixture 使用独立临时数据目录（`bookfriend-e2e-*`）：**正常退出尽力清理；异常/强杀/超时可能残留 OS temp**（V8 在 Windows 10 连跑 + Chromium 后观察到 11 个残留、约 6 文件≈49 KB/个，已清理；隔离仍成立、不写仓库/`.env`/`data`，属测试卫生非产品/安全）；`reuseExistingServer: false` 保证每轮全新服务；本地解锁端口 8231；CI Linux 的清理行为未单独验证。
- **兼容性验证范围**：本地 10 连跑使用系统 Chrome；另安装 Playwright 1.66.1 对应的 Chromium（`chromium-1260`）并以 `PLAYWRIGHT_CHANNEL=chromium` 跑通 6/6 一次（20.6s）。CI 配置同一通道并用 `--with-deps chromium`；重构后远端 CI 已首跑通过（run 50506504000，见 §4）。首次 `playwright install chromium` 需联网下载约 317 MB 浏览器；本地安装中未等待 headless-shell 下载完成（`channel=chromium` 使用完整 Chromium 可执行文件），CI 的 `install --with-deps chromium` 会按官方流程安装完整组件。
- **CI**：`.github/workflows/python-ci.yml` 保留 `backend`、`frontend` 原步骤不变，新增 `e2e` job（Python 3.12 + Node 24 + pnpm 11.28.5 + pnpm 缓存 + Playwright 浏览器缓存 + `pnpm exec playwright install --with-deps chromium` + `PLAYWRIGHT_CHANNEL=chromium pnpm e2e` + 失败上传 `frontend/playwright-report`/`frontend/test-results`）；YAML 解析通过。重构后推送 `6b312f3` 的远端首跑 run `50506504000`（2026-12-19）三 job 全部 success：backend 19s、frontend 43s、e2e 1m10s（含 Chromium `--with-deps` 安装与 6/6 E2E；成功时 report 上传步骤跳过）。E2E job 直接使用提交的 web 产物（不重复 build），产物新鲜度由 `frontend` job 的 `git diff --exit-code` 保证。

## 2. 本轮新增/恢复的验证重点

### 2.1 E2E 6 条（5 spec）

| 文件（用例数） | 覆盖 |
|---|---|
| `e2e/chat.spec.ts`（2） | ① 草稿换行/首条消息创建会话、GFM 表格/引用/Python 代码块高亮、代码复制（按钮状态 + 剪贴板）、侧栏标题、hash 刷新恢复、无 `img/script` 注入；② 脚本化首次 `POST /messages` 500 → toast“发送消息失败”/`E2E_SEND_FAILED`/可重试 → 草稿保留（无用户消息）→ 重试成功；随后运行错误 → toast“运行出错”/`fixture 模拟服务错误`/`SERVER` → 继续发送正常完成（期望 assistant 数递增） |
| `e2e/interrupt.spec.ts`（1） | 慢流可见 → 停止生成 → 先等 `streaming-message` 消失 + 顶栏 idle（R2 严格模式竞态防护）→ 断言 `aria-label="已中断的回复（未完成）"` 与已输出文本 → 继续对话后中断回复仍保留 |
| `e2e/approval.spec.ts`（1） | 同一会话内顺序覆盖：等待审批区（`save_note`、`非只读`、`幂等`、原始参数、等待审批状态、工具卡等待态）→ 允许一次 → “已保存。”→ 完成卡片展开（调用/结果/元数据/`saved: E2E 笔记`）；再次发起 → 拒绝 → “已拒绝保存。”→ `失败`/`APPROVAL_REJECTED`/`approval was rejected`，新卡片不出现 `saved: E2E 笔记` |
| `e2e/shell.spec.ts`（1） | 深链 `#<sessionId>` 恢复；非法 hash → toast“未找到该会话”并安全回退；Ctrl+K 搜索焦点；超长标题侧栏边界；浅色主题切换、body 背景、代码块对比度与刷新持久化；390×844 下无横向溢出、手开抽屉焦点为 Radix 关闭按钮（V3 现状）且搜索未聚焦、Ctrl+K 打开抽屉并聚焦唯一搜索、移动端审批允许、Inspector 抽屉/任务 Tab/无溢出 |
| `e2e/quality.spec.ts`（1） | 欢迎/对话/审批/运行状态四态 axe（`wcag2a`+`wcag2aa`，serious/critical=0）；欢迎页 3 条任务行/标题 <24px/无营销口号；无 `.brand-mark`/`.welcome-grid`、无渐变/旧金色 accent；空闲顶栏无 `role=status`/“空闲”/“事件”/“上下文”；`.composer-dock` 无“审批”；侧栏无“事件”/“无账号”；正常完成后顶栏仍安静、消息头无 Harness/“字符”计数；最后允许审批完成 |

手开移动抽屉的焦点按 Lead 裁决保持现状（Radix 关闭按钮；只有 Ctrl+K 才聚焦搜索），E2E 按现状断言，未改生产。

### 2.2 R2 `eventCount=P` / 双水位 / 刷新守卫

- 后端 snapshot：`eventCount=P` 是已发布并反映进 `messages`/`presentations`/`usage`/`interruptedDraft`/`updatedAt`/`title` 的事件前缀长度；提交与 runtime listener 之间的窗口可暂时小于 `session.seq`，静止后相等；视图不把未发布事件混入消息。`streamSeq=V` 是事件/帧/状态/`liveText` 同锁发布的一致水位；SSE 仅发送 `seq > snapshot.streamSeq` 的帧；不新增 `eventSeq` 字段（旧 v1 的 `eventCount + eventSeq` 双字段方案放弃）。
- 前端 `threadReducer`：维护 `streamSeq`（已应用帧最高 seq）与 `viewSeq`（最近采纳视图的 `streamSeq`）两水位做刷新守卫——`refresh` 旧于 `viewSeq` 丢弃；领先于 `streamSeq` 时采用其 `liveText` 并抬升两水位；本地帧领先时保留本地 live 文本、仅采纳视图字段并推进 `viewSeq`；`snapshot` 重置 `liveText` 并初始化两水位。覆盖：`tests/test_local_view_model.py`（前缀/重复读取/静态视图/`eventCount`）、`tests/test_local_http_sse.py`（真实 SSE/snapshot/重连）、`frontend/tests/lib/threadReducer.test.ts`、`AppFlows.test.tsx`、`e2e/chat.spec.ts` / `interrupt.spec.ts` 的刷新与中断续聊。
- 旧 `projection` 模块与相关测试已移除；读模型改为 `SessionSurface` + `session/views.py`，事件载荷在 `session/payloads.py`。

### 2.3 其他回归（本轮确认）

- Python 65：事件/修复/恢复、压缩不变量、Agent 生命周期、LLM 韧性/错误映射、工具审批/预算、本地 HTTP/SSE（真实 uvicorn/审批/重连/水位）、安全（loopback/跨站/静态资源/顶层导航）、编排（jobs/subagent）、视图字段、构建产物/契约标记、harness 边界、标准/配置。
- 旧 oracle 646（过滤 6 模块）通过，仅归档参考；`ruff`、`compileall` 通过。
- 前端 46 例 10 连跑、E2E 10 连跑、lint/typecheck/format/build 全绿；web 与 baseline-v8 逐字节一致；E2E 未改变构建产物。

## 3. 真实模型/浏览器验收状态（当前）

当前构建（T3-P3/V8 基线，Python 65 / Vitest 46 / E2E 6）**未重跑真实付费模型验收**；自动 E2E 使用脚本化 fixture LLM + 真实 Chrome/Chromium。2026-12-19 早期界面“去 AI 味”重做阶段（R2/F2/F3/B1/B2 及当前构建之前）的真实 MiMo/DeepSeek + Chrome 逐项验收记录完整保留在**附录 A：早期真实模型 / 真实浏览器验收（历史，非当前构建）**；其中旧 684/67/13、旧测试名与旧 e2e 用例属于当时状态，已淘汰，不作为当前基线。7 张截图保留在 `docs/screenshots/`（历史）。

## 4. 明确未覆盖 / 边界与风险

- **远端 CI 首跑已通过（2026-12-19，run [50506504000](https://github.com/WhereLee/bookfriend-ai/actions/runs/50506504000) @ `6b312f3`）**：`backend`/`frontend`/`e2e` 三 job 全部 success；`e2e` 在 Ubuntu 上完成 `--with-deps chromium` 安装并以 Chromium 6/6 通过（1m10s）；`frontend` 完成 lint/typecheck/Vitest/format/build 与 committed web 新鲜度校验。成功时 report 上传步骤跳过，**失败上传/失败路径未在远端触发**；后续改动仍以每次 run 为准。
- **Chromium 通道**：本地 10 连跑使用系统 Chrome；另以 Playwright Chromium（`chromium-1260`）跑通 6/6 一次（20.6s）。重构后远端 `e2e` job 已在 Ubuntu 完成 `--with-deps chromium` 安装、启动与 6/6 E2E（run 50506504000）；本地 Windows/系统 Chrome 与远端 Linux/Chromium 的字体/布局差异在远端 axe 四态与 E2E 断言中通过；多浏览器/多视口矩阵仍未覆盖。
- **已知缺口**：3s 首帧回退与导航取消/清理分支（当前无直接 Vitest 断言，E2E 也未断言；E2E 断言的是失败草稿保留/重试与运行错误继续）；200 条历史窗口渲染与“显示更早消息”DOM 交互；跳转链接/地标等旧 `a11y.spec.ts` 细项；浅色/移动端 axe 未扫描（axe 仅 4 个深色状态）；未测多浏览器/多视口矩阵；单 worker、顺序执行。
- **E2E fixture 临时目录清理为尽力而为（非阻断）**：独立临时目录（`bookfriend-e2e-*`）；正常退出尽力清理，异常/强杀/超时可能残留 OS temp。V8 在 Windows 10 连跑/Chromium 后观察到 11 个残留（约 6 文件≈49 KB/个），已清理；不写仓库/`.env`/`data`、隔离成立、非产品/安全；CI Linux 清理行为未验证；可安全手动删除 `%TEMP%\bookfriend-e2e-*`。
- **真实模型路径未在本轮重跑**：真实 MiMo/DeepSeek、Anthropic/OpenAI Responses 联网、真实压缩/failure/fallback 等以早期历史记录（附录 A）与 fake transport/本机回环测试为准；真实 provider 偶发失败仍可能发生。
- **测试预算**：E2E spec 365/450 LOC；fixture/helpers 351 行单独报告；前端 Vitest 46 例/1,985 LOC（余 15）、support 498/500（余 2）；后续补测需置换或申请预算。
- **旧套件归档**：旧 oracle 位于仓库外临时目录，包含 646 过滤后通过例与 6 个因移除 projection API 无法收集的模块；不作为当前门禁，不随仓库提交。
- **前端/产品边界**：无会话重命名/PATCH、无 job 输出/退出码读取、子代理只读快照无实时流、实时 reasoning 增量不显示、Markdown 远程图片仅链接、SSE 断线窗口快速错误帧不重放、仅中文、单包约 850 KB；详见 `frontend/README.md`。
- **`request/context` 非 None / 审批 cancelled·unavailable**：由 Batch B/既有测试与归档探针覆盖（见 V7 报告）；当前 65 例中审批错误路径由 `test_tools_approval_budget.py`/`test_local_http_sse.py` 覆盖。

## 5. 性能基线（历史本机观测）

环境：Windows 本机、Python 3.13、本地磁盘、单次观测；用于发现数量级问题，不是严格 benchmark。旧 `test_local_scale.py` 已淘汰，以下 10k/50k 事件数据为历史观测，当前未作为门禁复测：

| 规模 | 文件 | 启动 | 首次 list | 缓存 list | 首次 session 视图 | 缓存视图 | 追加 1 事件后重算 | 初始 SSE snapshot |
|---|---|---|---|---|---|---|---|---|
| 10,000 事件 / 1 会话 | 1.8 MiB | 0.16s | 0.18s | <0.001s | 0.42s | 0.001s | 0.010s | 0.93 MiB |
| 50,000 事件 / 1 会话 | 9.1 MiB | 0.97s | 0.88s | <0.001s | 1.98s | 0.003s | 0.075s | 4.70 MiB |

结论：**snapshot 是全量历史视图，没有分页**；事件继续增长时首次连接/重连的 JSON 与重算成本线性上升，这是当前本地单用户实现的规模边界，长文本 domain 应通过压缩/工具输出落盘/按需读取控制事件与上下文规模。当前前端构建体积：JS 850.19 KB（gzip 258.71 KB）、CSS 46.31 KB（gzip 9.99 KB）；无远程字体/CDN/分析脚本；未测 LCP/INP。

## 6. 复现方式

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

E2E 本地默认使用系统 Chrome；如使用 Playwright Chromium/CI 等价方式：`pnpm exec playwright install --with-deps chromium` 后 `PLAYWRIGHT_CHANNEL=chromium pnpm e2e`（Windows 本地 `--with-deps` 不适用，仅 `playwright install chromium`）。`pnpm e2e` 会启动 `e2e/fixture_server.py`（真实 `LocalRuntime`/SSE/审批 broker + 脚本化 LLM，独立临时数据目录；正常退出尽力清理，异常/强杀/超时可能残留 OS temp `bookfriend-e2e-*`），端口由 `E2E_PORT` 控制（默认 8231），失败时在 `frontend/playwright-report`、`frontend/test-results` 留下报告/轨迹（已 gitignore）。

真实模型/浏览器验收需要本地配置 `.env`（模型能力、密钥与真实窗口/输出上限），手工运行；本项目按约定**不在自动测试中调用真实付费 API**，也不提交 `.env`、密钥或 `data/`。

---

## 附录 A：早期真实模型 / 真实浏览器验收（历史，非当前构建）

> **历史说明**：本附录恢复自 baseline-v8（2026-12-19 早期界面“去 AI 味”重做阶段）的验证记录，对应 **R2/F2/F3/B1/B2 及当前构建之前**的构建与旧测试套件；**不是当前验收**，也不并入当前 65/46/6 门禁。以下旧数据、日期、截图引用与观察按当时原文保留；当时的旧套件规模（684 Python / 67 Vitest / 13 E2E）、旧测试名与旧 e2e 用例（如 `e2e/sessions.spec.ts`）均已随旧套件淘汰。当前自动基线见 §1，当前真实模型状态见 §3，当前缺口见 §4。真实密钥/`.env` 未打印、未提交；以下临时脚本不进入自动测试。

### A.1 真实模型与真实浏览器验收（早期）

环境：用户提供的真实 MiMo/DeepSeek 密钥写入本地 `.env`（`.gitignore`，未打印、未提交）；真实聊天模型为 `mimo-v2.6-flash`（Chat Completions，窗口 1,048,576，输出上限 65,536），备用为 `deepseek-flash`（`https://api.deepseek.com`）。验收用临时脚本，不进自动测试；自动测试仍只用 scripted/fake 与本机假 HTTP provider。以下为实际观察结果。

下表中 harness/API 结果为当时记录；其中“真实浏览器审批（Chrome CDP）”一行记录的是**前端重构前的手写网页壳**。新前端工作台的真实 Chrome/真实模型验收见 A.2。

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

### A.2 界面“去 AI 味”重做后的真实模型 / Chrome 复验（2026-12-19）

环境与方式：同一份本地 `.env`（MiMo `mimo-v2.6-flash` 为主路由、DeepSeek `deepseek-flash` 备用，密钥未打印/提交）；临时脚本用 `LocalSettings.from_env()` 构建真实 `LocalRuntime`，只附加一个临时的 `save_note` 非只读 domain 工具（进程内记录；调用参数/结果遵循仓库工具契约），由 FastAPI 托管**当时**最终构建产物（`frontend` 重做并重建后；非当前构建），Chrome 由 Playwright 驱动（桌面 1440×900、移动 390×844），使用全新临时数据目录。脚本、临时数据与 `.env` 均不进入仓库或自动测试。当时验证针对上面的界面重做，**上一版（墨绿/金色界面）的 2.1 记录与截图已由本节替换**；此前发现并修复的长标题侧栏溢出在当时由旧 `e2e/sessions.spec.ts` 回归覆盖（该旧用例已随旧套件淘汰；当前长标题/移动布局由 `e2e/shell.spec.ts` 与组件测试覆盖）。以下为当时实际观察：

| 场景 | 实际结果 |
|---|---|
| 空状态首屏 | 全新数据目录下首屏为“开始对话”短标题、一行说明与 3 条任务行；无 hero、功能卡、环境卡、品牌块或口号；空闲顶栏 `[role=status]` 元素数 0；侧栏无事件计数/“无账号”等文案，底部仅模型名 `mimo-v2.6-flash` + 主题/刷新图标。 |
| 真实流式 Markdown（桌面 + 移动） | 提示词要求 180 字以内、代码 ≤6 行的简短 Markdown；`streamingSeen=true`（流式起始可见“正在生成”），**19.16s** 完成。最终回答为二级标题“本地 Agent 优势” + 3 项无序列表 + 1 个 Python 代码块；折叠的“思考过程”里另含代码/列表，因此脚本 DOM 计数 `.code-block=5`、`li=9` 包含折叠内容。桌面滚动容器 `scrollHeight=clientHeight=750`（无需滚动、无“回到底部”按钮）；移动端 `691/691`、横向溢出 0；浅色主题 `bodyBg=rgb(250,250,249)`、代码块保持深色 `rgb(23,25,27)`。usage `calls=1, input=104, output=1225, cacheRead=2048, reasoning=1155, total=3377`。控制台/页面错误 0。 |
| 真实审批允许（桌面 + 移动） | 提示词要求调用 `save_note` 保存“真实模型验收-2026-12-19”；**3.10s** 出现“需要审批 1”，展示 `save_note`、`非只读 · 幂等` 纯文本副作用、摘要与原始参数 `{"text": "真实模型验收-2026-12-19"}`，顶栏状态为“等待审批”；移动端加载同一待审批会话，横向溢出 0、无错误。点击“允许一次”后 **1.73s** 回到 idle（全程 6.69s）；`presentations[0]={name:"save_note",status:"done",resultText:"已保存：真实模型验收-2026-12-19"}`，`pendingApprovals=0`，工具卡为“保存笔记 save_note 非只读 · 幂等 完成”；完成后活动侧栏行只剩时间、不再残留“生成中”。usage `calls=2, input=291, output=142, cacheRead=4096, reasoning=121, total=4529`。控制台/页面错误 0。 |
| 真实取消 + 中断 + 继续（桌面） | 约 500 字散文请求；模型先消耗大量 reasoning，**55.62s** 后出现可见流式文本；点击“停止生成”后 **138ms** 出现“已中断的回复（未完成）”，折叠思考过程并保留已输出正文；`assistant.interrupted=[false,false,true]`、`pendingApprovals=0`、`interruptedDraft=null`、`status=idle`。随后发送“请用一句话总结你刚才写的内容。”正常完成，中断消息仍保留（`interruptedStillShown=1`）；累计 usage `calls=2, total=13213`。控制台/页面错误 0。 |
| 全局控制台/布局 | 桌面与移动 context 的 console/page error 均为 0（`consoleErrors=[]`、`mobileConsoleErrors=[]`）；移动端审批与对话横向溢出均为 0；Inspector 完整显示模型/路由、会话、上下文与压缩设置、usage、熔断与指令文件；深浅主题与代码块对比度正常；axe 扫描 serious/critical = 0。 |

截图（真实 Chrome + 上述真实模型会话，存于 `docs/screenshots/`，均为当时（2026-12-19 早期重做阶段）构建产物；非当前构建逐像素截图）：

- `desktop-welcome-dark.png`：全新数据目录的空状态首屏。
- `desktop-chat-dark.png` / `desktop-light.png` / `mobile-chat.png`：同一真实短 Markdown 会话的深色、浅色与移动端视图。
- `desktop-approval-dark.png` / `mobile-approval.png`：同一真实 `save_note` 待审批会话的桌面与移动端视图（拍于允许之前）。
- `desktop-inspector.png`：该 Markdown 会话的运行状态面板。

观察：MiMo 在真实调用中会把较长的分析性文字输出到 reasoning 块和/或可见文本里（本次短 Markdown 请求的折叠思考过程含额外代码；审批后最终可见文本末尾为“已保存”并夹带模型自己的分析句）。UI 将 `reasoning` 块折叠为“思考过程”（不再显示字符数），对正常文本按 Markdown 渲染；折叠区的代码块/列表仍在 DOM 中，自动测试与统计时需区分可见回答与折叠内容。长 reasoning 会显著延迟可见正文出现（取消场景 55.62s 才看到流式正文）；这是 provider 输出行为，不是前端丢弃消息。取消/关闭时若尚无任何可见内容，仍不产生中断消息（见已知边界）。自动测试继续使用确定性 fixture，不把随机模型输出纳入断言。

### A.3 手动试用发现并修复：跨站顶层链接被拦截（2026-12-19）

启动默认配置服务供网页试用后，从外部页面点击 `http://127.0.0.1:8000` 链接时浏览器收到 `403 CROSS_SITE_BLOCKED`（JSON：`cross-site requests are not allowed`）。原因是安全中间件原先对所有带 `Sec-Fetch-Site: same-site/cross-site` 的请求一律拒绝，没有区分“跨站 API/表单/子资源”与“用户点击链接打开的顶层页面导航”：链接点击会带 `Sec-Fetch-Site: cross-site`（或同站不同端口的 `same-site`）+ `Sec-Fetch-Mode: navigate` + `Sec-Fetch-Dest: document`，而直接粘贴地址/刷新带 `none`，所以此前自动 E2E 与手工直连没有暴露。

修复与验证：

- 中间件仅对 **非 `/api` 路径的 `GET`/`HEAD` 顶层文档导航**（`Sec-Fetch-Mode: navigate` + `Sec-Fetch-Dest: document`）放行；`/` 的 HTML 响应增加 `X-Frame-Options: DENY` 与 `Content-Security-Policy: frame-ancestors 'none'`。跨站 API、跨站表单 POST、iframe 嵌套（`Sec-Fetch-Dest: iframe`）与子资源加载（`script`/`no-cors` 等）仍返回 403；`Origin`/Host 检查不变。
- 新增回归测试 `tests/test_local_security.py::test_cross_site_top_level_navigation_is_allowed_but_actions_remain_blocked`（覆盖放行、API、表单、iframe、子资源、非法 Origin 与安全响应头；该覆盖仍在当前 `tests/test_local_security.py` 中，当前用例名为 `test_cross_site_top_level_navigation_allowed_but_actions_remain_blocked`）；当时 `tests/test_local_security.py` 7 passed、Python 全量 `684 passed`（40.07s；**当时旧套件**，已淘汰），`ruff check`、`compileall` 通过。
- 对运行中的默认服务用 `curl` 复验：跨站顶层导航请求 `/` 返回 `200 text/html`（带 `x-frame-options: DENY`、`content-security-policy: frame-ancestors 'none'`），同一组导航头请求 `/api/sessions` 仍返回 `403 CROSS_SITE_BLOCKED`，普通 `/api/health` 返回 200。修复后重启服务，默认入口仍为 `http://127.0.0.1:8000`。
