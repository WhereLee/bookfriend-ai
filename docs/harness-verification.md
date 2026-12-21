# 通用 Harness 验证记录（feat/local-single-user）

验证日期：2026-12-19（T3/P4 主体），2026-12-20 更新 P4 收口与 P5 思考过程显示（Asia/Shanghai），2026-12-22 更新 P6/解耦实施、独立复验、低风险修复轮、尾巴清理轮与最终收口轮（D0=B，见 §1/§2.8/§2.9/§2.10/§2.11/§2.12）。验证对象：本地单用户通用 Agent harness（`src/bookfriend/harness/` + `src/bookfriend/local/` + `src/bookfriend/novel_app/`）与网页前端（`frontend/` + 构建产物 `src/bookfriend/local/web/`）。标准与数字见 [harness-standards.md](harness-standards.md)。

这份记录回答三个问题：**当前自动测试覆盖了什么、真实模型/浏览器历史验收观察到什么、还有哪些明确边界**。它不是“零缺陷”或“生产可用”承诺；范围是本地单用户 harness。

> **2026-12-22 当前状态**：已完成 D0=B 解耦、审查 P1/P2 收口、独立复验、低风险修复轮、尾巴清理轮与最终收口轮（详见 §2.8/§2.9/§2.10/§2.11/§2.12）；本文件 §2.1–§2.7 与 §4.1 中大量 2026-12-20/19 的记录为历史基线，旧通用聊天 E2E 与 `novel.spec.ts` 已删除，相关发送失败/思考过程路径已在当前书友产品 E2E 恢复。当前自动基线为 **Python 145 例 / 24 个 `test_*.py` / 7,800 非空 LOC；Vitest 86 例 / 18 文件 / 3,981 非空 LOC；E2E 8 条 / 5 spec / 1,043 非空 LOC**；当前生产入口 `bookfriend.composition:create_app` + `novel_app.build_novel_feature`，`local` 不含 novel import；真实模型/浏览器已于 2026-12-22 做有界复验（主路由/回退路由/主路由故障回退三场景，见 §3 与 §2.12）。

## 1. 当前自动测试基线（2026-12-22 解耦后）

```bash
python -m pytest tests -q
ruff check src/bookfriend tests
python -m compileall -q src tests
cd frontend
pnpm lint && pnpm typecheck && pnpm test && pnpm format:check && pnpm build && pnpm e2e
```

| 套件 | 当前规模 | 本轮实测 | 说明 |
|---|---|---|---|
| Python | **145 例 / 24 个 `test_*.py`**（tests 全部 `.py` 含 support/conftest 7,800 非空 LOC；D2 上限 ≤145/≤24/≤7,800） | **145 passed, 2 warnings**（62.22s，最终收口轮全量）；`ruff check src/bookfriend tests`、`python -m compileall -q src tests` 通过 | 覆盖标准/配置、事件/修复/恢复、压缩、Agent 生命周期、LLM 韧性、工具/审批/预算、HTTP/SSE、安全、编排、feature 装配、删除/监听生命周期、视图、构建产物与边界；B1–B5 在 `test_harness_fixes.py`；C1/C2、读写锁并发、规则清理与章节预校验在 `test_novel_data_safety.py`；SSE 程序化/信号关停、feature 装配在 `test_local_features.py`；列表摘要缓存与恢复在 `test_local_sessions_recovery.py` |
| 前端 Vitest | **86 例 / 18 文件**；3,981 非空 LOC 含 support（D2 ≤86/≤18/≤4,000） | **86 passed**（12.67s，全量）；`pnpm lint`/`typecheck`/`format:check` 通过；`pnpm build` 通过 | jsdom + Testing Library；ResearchActivity 改由 `features/novel` 导入；移除小说后刷新失败不再同时显示书架加载失败；产品文案/状态标签从通用层移出 |
| E2E | **8 条 / 5 spec**；1,043 非空 LOC 含 fixture/helpers/teardown（D2 ≤8/≤5/≤1,100） | **8 passed × 3 浏览器**：系统 Chrome 40.1s、Firefox 54.6s、WebKit 48.8s；共 18 次 axe/轮×3 | `interaction.spec.ts` 书内审批允许/拒绝+续答、慢流中断保留、发送失败保留草稿并可重试+思考过程实时展开/折叠；`quality.spec.ts` 浅深主题/长标题/移动端/12 次 axe/界面基调；`shell.spec.ts` 自定义格式规则/移除小说确认（含 axe）+成功/axe/390×844、旧会话只读（含 axe）/删除/有书深链；`novel-mode`（含 research 模式选择器/Inspector 子代理 tab axe）/`tool-progress`；fixture `build_novel_feature` 共享 `NovelLibrary` |
| 构建/同步 | web 4 文件：`index.html`、`favicon.svg`、`index-Dj3vS07y.js`（892,663 B / gzip 271.31 KB）、`index-B25fqabK.css`（48,839 B / gzip 10.27 KB） | `pnpm build` 通过（最终收口轮最终源码）；repo web 与最终源码 build 一致 | 旧 `index-XbD8wVwq.js` 已被 `emptyOutDir` 清除；tests/e2e/teardown 不进入产物；CI `git diff --exit-code` 校验新鲜度 |

说明：以下 §2.1–§2.7、§3、§4 保留为历史验证记录（2026-12-19/20）；当前解耦完成状态与新增验证见 §2.8/§2.9/§2.10/§2.11/§2.12，当前残余风险/缺口以 §4“当前残余”为准。**自动测试仍不调用真实付费 LLM。**

说明：

- **P6 M2（书友前端接入）**改前端并重建 web；旧 50 Vitest 全量/旧 6 E2E 未重跑（只定向旧 13 Vitest + 新 3 E2E）；旧 90 Python 由 backend 全量 106 覆盖（§2.7）。
- **旧套件已淘汰**：历史全量套件（当时记录 684 Python + 67 Vitest + 13 Playwright E2E）不再保留在当前树；旧 oracle 归档（含被移除的测试）仅用于交叉回看，过滤 6 个依赖已移除 projection API 的模块后 **646 passed / 39.67s**（本轮确认，仅归档参考，**不是当前门禁**；被过滤的 6 模块共 38 例不在此 646 内）。
- **E2E 支持计与临时目录（P4 加固）**：`spec 401 LOC ≤ 450`，support 385 ≤ 400（fixture 298 + helpers 77 + global-teardown 10；config 51 另计）。config 固定 `E2E_DATA_DIR`（默认 `%TEMP%\bookfriend-e2e-data`）：fixture 启动前清旧目录、正常退出清理；`globalTeardown` 兜底移除；非 `bookfriend-e2e-` 前缀的自定义目录保持旧语义。演练：正常/失败 spec 后 temp **0**；硬杀（`taskkill /T /F`）时 JS globalTeardown 不执行，最多残留单个固定空目录 `bookfriend-e2e-data`，下次运行启动即清、不按轮累积；不写仓库/`.env`/`data`，隔离成立、非产品/安全；可安全手动删除 `%TEMP%\bookfriend-e2e-*`；CI Linux 清理未单独演练。
- **兼容性验证范围**：本地 10 连跑使用系统 Chrome；另安装 Playwright 1.66.1 对应的 Chromium（`chromium-1260`）并以 `PLAYWRIGHT_CHANNEL=chromium` 跑通 6/6（P4 一次 19.7s）。CI 配置同一通道并用 `--with-deps chromium`；远端 CI 在 P4 前已 3 次通过（见 §4）；P4 首跑 frontend freshness 失败及修复记录见 §2.4/§4。首次 `playwright install chromium` 需联网下载约 317 MB 浏览器；`channel=chromium` 使用完整 Chromium 可执行文件，CI 的 `install --with-deps chromium` 会按官方流程安装完整组件。
- **CI**：`.github/workflows/python-ci.yml` 保留 `backend`、`frontend` 原步骤，`e2e` job（Python 3.12 + Node 24 + pnpm 11.28.5 + pnpm 缓存 + Playwright 浏览器缓存 + `pnpm exec playwright install --with-deps chromium` + `PLAYWRIGHT_CHANNEL=chromium pnpm e2e` + 上传 `frontend/playwright-report`/`frontend/test-results`）。**P4 起上传步骤改为 `if: always()`（成功/失败均上传）**：P4 run 1（`50517507560`）e2e job 成功且 Upload Playwright report 成功（artifact `playwright-report` 216,560 B；下载 `index.html` 548,856 B），同轮 backend success、frontend freshness 失败（见 §4）；修复与新产物见 §2.4；run 2（`50519661352` @ `3fb39c4`）三 job 全绿且再次上传 artifact（216,731 B，下载见归档）。E2E job 直接使用提交的 web 产物（不重复 build），产物新鲜度由 `frontend` job 的 `git diff --exit-code` 保证。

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

- Python 90：原有 65 覆盖事件/修复/恢复、压缩不变量、Agent 生命周期、LLM 韧性/错误映射、工具审批/预算、本地 HTTP/SSE（真实 uvicorn/审批/重连/水位）、安全（loopback/跨站/静态资源/顶层导航）、编排（jobs/subagent）、视图字段、构建产物/契约标记、harness 边界、标准/配置；P6 M1 新增 25 例覆盖书友域（见 §2.6）。
- 旧 oracle 646（过滤 6 模块）通过，仅归档参考；`ruff`、`compileall` 通过。
- 前端 P4 49 例 10 连跑；P5 50 例 3 连跑、E2E 2 次 6/6、lint/typecheck/format/build 全绿；web 新产物（见 §2.5）两次构建一致；E2E/测试/teardown 未改变构建产物。
- 后端 P4：`job_settled_data(extra=...)` 保留未知 settlement 键（已知 5 字段优先、`detail` 语义不变；当前合法路径输出与 pre-P4 逐字一致）；删除无引用 `local/presentation.py` shim 后 65/646 不变（见 §2.4）。

### 2.4 P4 缺口收口（2026-12-20）

- **Vitest +3 例**（46→49；13 文件；2,070 测试 LOC；support 518）：① 首条消息 3s 未收到 live 时回退发送且只发一次（捕获 3000ms timer 手动触发，不等 3s）；② 3s 前切走时清除 timer、不发送、文本留在已创建会话 C 草稿且 `new` 草稿清空；③ `Thread` 205 条消息默认挂载 200 条（隐藏 5、按钮“显示更早的 5 条消息/还有 5 条”），点击后 205 全显且按钮消失。
- **E2E 加固（仍 6 例/5 spec/401 LOC/support 385）**：skip link 首 Tab→Enter 聚焦 `main#conversation-region`；desktop/移动抽屉 `nav[aria-label="会话列表"]` 与 main 断言；`bypass`/`landmark-one-main`/`page-has-heading-one` 在 welcome 常驻 0 violations（探针 6 状态 0）。axe 稳定态 **10 扫描/轮**：dark 欢迎/对话/审批/Inspector（原 4）+ light 欢迎/对话/审批 + 390×844 dark 审批/抽屉/对话；全部 serious/critical=0。
- **axe 口径/瞬态记录**：扫描前等待有限 CSS animation/transition 完成（`getAnimations()`，不 sleep）并等目标内容出现；一次早期运行在浅色切换后报 `color-contrast` serious（活动行时间 fg `#5f6368`/bg `#dbdbd9` = 4.36:1），探针证实发生在 150ms color transition 中（32 个 running transition），稳定态 bg `rgb(240,240,238)` 通过；**过渡瞬间不作稳态违规，但已记录**。
- **teardown 演练**：正常/失败 spec 后 temp 0；硬杀后仅单个固定空目录（globalTeardown 被跳过），下次启动清旧；不按轮累积；`reuseExistingServer: false`、端口 8231 不残留；固定目录不适用并发运行（当前单 worker、本地/CI 单 run）。
- **真实模型 smoke**：见 §3；**Batch E/大模块**：`_plain_json` 不合并（loop 仅 `dict`、tools 处理任意 `Mapping`，合并必改一侧语义）；`ToolResult.to_record` 保留（公开 API/duck-typing，无调用）；`local/presentation.py` 删除（当前/归档 oracle 0 引用）；server/runtime 可选抽取与大模块拆分不做（见 §4/归档报告）。`job_settled_data(extra=...)` 仅仓库外探针（仓库 65 例不直接断言 extra）；当前合法路径输出不变。
- **CI 首跑失败与构建修复**：P4 run 1（`50517507560` @ `cc2d5e9`）`backend` success、`e2e` success + artifact 上传成功，但 `frontend` 的 `Verify committed web assets are fresh` 失败：clean build 生成 `index-BAFJYfcc.css`/`index-ctf9OCYq.js`。根因：`frontend/README.md` P4 新增文字“CSS transition”被 Tailwind v4 自动扫描当作候选，生成 `.transition`（+477 B，规则级 diff 仅此一条），CSS 文件名进入 JS 哈希链；同时旧 README 的 `table` 曾生成 `.table`（21 B）。修复：`frontend/src/styles/index.css` 新增 `@source not "../../README.md";`（不改 README 措辞、不为凑旧哈希保留 utility）；新产物 `index-Dpgv8NQh.css`（46,298 B，相对 baseline-v9 仅少 `.table` 21 B）与 `index-r3eq5Rei.js`（850,190 B，与 baseline-v9 JS 字节相同）；`.table`/`.transition` 无生产 markup 使用，Markdown 表格由自有 `.markdown table` 样式覆盖；两次独立/无缓存 build 4/4 SHA256 一致，`pytest` 65/`test_local_web_ui`/Vitest 49/本地 E2E 6/6（22.3s）通过。修复推送后 run 2（`50519661352` @ `3fb39c4`）`backend`/`frontend`/`e2e` 三 job 全部 success（e2e 60s、含 Chromium 6/6 与 artifact 上传 216,731 B）；本地/CI 一致。残余扫描边界：`frontend/` 其它顶层配置/未来新增 markdown 仍可能被 Tailwind 扫描；改动后须重跑 build 并提交产物（README 维护清单已记）。

### 2.5 思考过程实时展开/折叠（P5，2026-12-20）

- **用户要求与调研**：用户反馈“思考过程先展开然后关闭，或者说可以关闭这种状态”。调研：后端已通过 SSE 发送 `kind:"reasoning"` 实时增量（`loop._flush_stream_progress` → `runtime._on_live` 转发），但前端 `threadReducer` 丢弃该 kind，`ReasoningBlock` 仅以 `<details>` 始终折叠显示最终消息，无生成中展示/自动开合。
- **实现**：`ThreadState.liveReasoning`（必填 string；`initial/snapshot/adoptView` 清空，`refresh` 对 liveText 双水位对称，`status` 非 running 清空，`clearLive` 同时清空两者）；`live` kind=reasoning 累积、text/undefined 仍走 `liveText`；`ReasoningBlock` 改为可访问按钮（`aria-expanded`/`aria-controls`；默认折叠的最终消息可点击开合；受控 `open/onOpenChange` + 非受控 `defaultOpen`；折叠时内容不挂载）；`StreamingMessage` 思考期（无 liveText）以展开块显示实时 reasoning，用户手动收起后后续 reasoning 不重开；`liveText` 出现即切到回答期折叠块（可手动展开/收起，文本增长不重置）；`Thread` 把 liveReasoning 纳入 `useStickToBottom` 的 `streamVersion`；`App`/`sessionState` 的 running/streaming 判断纳入 liveReasoning。**无 Python/后端改动**。
- **自动测试**：Vitest +1 例（49→50；13 文件；2,098 测试 LOC；support 518；≤50/≤2,100/≤520）；新增 `Thread` 用例覆盖“思考期展开→手动收起→新 reasoning 不重开→liveText 出现自动折叠→回答阶段手动开合”；reducer 既有用例补 reasoning 累积（R→RS）、liveText 不变、clearLive 同清、seq 水位；3 连跑 50 passed（wall 10.85–11.54s）；E2E 仍 6/5/401/385（2 次 6/6，axe/teardown 回归通过）；`pytest` 65；clean build 与 coder 新产物 4/4 一致。
- **真实浏览器验证**（临时 App 8334 + 临时 `--data-dir`，不触碰 8000 用户实例/用户 `data/`；真实 MiMo **2 次**，prompt 要求先简短思考再回复/三行较长回复）：思考期出现“正在生成”+“思考过程”且 `aria-expanded="true"`、思考正文可见（截图 `p5-thinking.png`、`p5b-thinking.png`）；完成后 `aria-expanded="false"`、最终消息思考块默认折叠（`p5-done.png`、`p5b-done.png`）；最终回复“思考过程显示测试成功。”/三行回复正确；最终块手动开合正常（`p5-final-expanded.png`）；console/page/requestfailed 均 0；耗时约 1.8–2.4s 出现思考、3.4–4.6s 完成。
- **观测边界**：两次真实短回复的 35ms 轮询均未抓到“`streaming && liveText>0`”的回答流式中间帧（直接由思考期到完成折叠），故无 answer 阶段截图；`liveText` 触发自动折叠的精确转换由新增 Vitest 用例覆盖。真实浏览器已证“思考期自动展开→完成自动折叠（全程无点击）→最终默认折叠→回复正确→0 error”。证据：归档 `evidence/p5-verify-20261220/`、`reports/TASK43-REPORT.md`；临时数据/服务已清理。
- **边界/残余**：重连/刷新快照不重放实时 reasoning 增量（最终消息仍保留完整推理折叠块）；无全局“始终不自动展开”偏好，仅每个思考块手动收起/展开；折叠时 reasoning 内容不挂载（与 ToolCard 一致）；真实浏览器验证为仓库外证据，不进入 CI/E2E 自动；`status idle`/`refresh` 清空 liveReasoning 由实现保证、未单列 reducer 断言（预算余 2 LOC）。

### 2.6 书友 M1：章节处理、全局规则库与用户补格式反哺（P6，2026-12-20）

- **范围**：新建 harness 外的 `src/bookfriend/novel/`（7 文件 2,364 LOC：`rules.py`/`learning.py`/`store.py`/`cli.py`/`errors.py`/`__init__.py`/`__main__.py`）+ CLI `python -m bookfriend.novel`；不改 harness 代码、`local/`、`frontend/`、`pyproject.toml`、旧测试与旧数据（仅同步 `src/bookfriend/harness/AGENTS.md` 测试计数）；未 commit。设计与已确认决策见 [设计文档 §0/§3–§6](设计文档.md)。
- **行为**：TXT 导入（UTF-8/GB18030/BOM/显式 encoding；坏编码报错不静默替换）；**详细内置正则**（中文章节/特殊篇目/卷不切片/英文/Markdown；数字与分隔变体；`第一节课上`/长句/句号守卫；中文标题 ≤60、总长 ≤100）；**无 9000 字片段保底**；**无固定读取截断/`truncated`**；前置非空→`序`（extra），卷首/卷间文字→下一章开头、不并入上一章；全局 `<data-dir>/novel/rules.json` 用户规则（内置+用户合并、用户优先/新→旧），匹配失败提示用户粘贴第一章标题行→生成候选规则→全书校验→成功才写库/建书→对后续所有书生效；`rules list/remove`；书籍原子写/重导入覆盖/路径安全；`read` 默认整章/1-based 闭区间/无上限；**`--json` stdout（成功/错误）统一 UTF-8（Windows 非 TTY 管道同样可 `json.loads`）**，`--json --help` 仍为 argparse 人类帮助。
- **修复轮次**：FIX1（Lead 审 diff 发现）前置内容被丢弃、卷首误并入上一章 → 新增前置“序”、卷首归下一章（`rules.py`）；FIX2（Lead 端到端复核发现）Windows 非 TTY 管道 `--json` 输出 GBK → `_emit_json` 统一 UTF-8（`cli.py`）；两轮均在冻结前完成并重新独立验证。测试因此 +1 例（90 例）、+77 行（4,642→4,719；`test_novel_rules.py` +54、`test_novel_cli.py` +23；新测试共 1,483 行）。
- **验证**（verifier-tester 独立，FIX2 后最终冻结；哈希前后一致）：
  - 定向 `pytest tests/test_novel_{rules,import,cli}.py -q`：**25 passed / 38.52s**（wall 40.50s）；全量 **90 passed, 2 warnings / 53.49s**（wall 55.61s；旧 65 + 新 25）；`ruff check src/bookfriend tests` All checks passed；`compileall -q src tests` exit 0；旧 15 个 tests py 哈希未变、`git diff -- tests` 空。
  - 冻结哈希（最终）：`cli.py 7581D2BDCC27`、`rules.py AD6CBD4BB9E0`、`store.py D17A80AF0061`、`learning.py 68C47A2C94CC`、`errors.py 82E3F12E9A18`、`__init__.py 42A48EAFCC47`、`__main__.py 50FD328DFE5B`；测试 `test_novel_cli.py E754D1235297`、`test_novel_rules.py 6AD4DC345799`、`test_novel_import.py 0F81642584C5`。
  - Lead 复核：**90 passed / 39.17s**（FIX1 树）；FIX2 后 raw-env 探针 `--json import` UTF-8 decode+`json.loads` 成功、`--json read` 错误 JSON exit 2/UTF-8/stderr 0B；**最终文档同步后 Lead 再跑：90 passed / 51.52s**；ruff/compileall 通过；`git diff -- tests`、`harness/local/frontend` 代码与 `pyproject.toml` 均空（仅同步 `src/bookfriend/harness/AGENTS.md` 计数）；8000 运行实例 PID 18300 未变。
  - 覆盖：内置中文章节 13 变体（全角/大写/001/无分隔 `第一章初遇`/节话集幕/回）、`第一节课上`/长句/`。` 结尾/叙述防误判、`？!` 标题、17 特殊篇目、卷不切片+中英 volume 归属、英文/Markdown、用户>内置/新>旧优先级；UTF-8/GB18030/UTF-8 BOM/UTF-16 LE/BE、`--encoding big5`、坏字节/空文件/坏 codec；无保底（9,500 字单章/无标题/自定义无样例/失败样例→无书/无库/无规则/无“片段”）；自定义 `【第一话】初遇`→全局规则→第二本自动切→remove 后失效；损坏 rules 不覆盖；**1,050 行/75,600 字**章完整读回+范围读无 `truncated`；1-based/首尾空行/内部空行/卷/前置“序”/卷首/卷间/卷尾；重导入覆盖；book_id/路径穿越/sourceName/源哈希；CLI JSON、`--json` 不读 stdin、交互重试/取消、错误码/越界/`--data-dir` 隔离；**raw-env（去 `PYTHONUTF8`/`PYTHONIOENCODING`）`--json` 中文 title/标题/正文 UTF-8 + `json.loads`**。
- **已接受的实现口径**：中文标题 60 硬上限；卷标题需空白/标点分隔（`第一卷风起` 不匹配）；样例含章类标记时忽略卷类标记（纯卷样例按卷类学），候选并列取更早；`createdAt` UTC `Z`；`flags` 仅 `""`/`"i"`；提示走 stderr；前置非空+单章可成功（序+1 章=2 sections）；连续卷标记 pending 累积；前置与真实“序”可双“序”；混合多格式一次最多学一条规则；`--json --help` 仍为 argparse 人类帮助（非 JSON）。已记录，不要求返工。
- **残余/未覆盖**（PASS WITH RISKS 理由，均非阻断）：CRLF/CR→LF 未直接测试（实现做规范化）；原子回滚/`BOOK_CORRUPT`、多样例/更多自定义格式（`◆`/`1.`/`Ch.1`/内联卷等仅临时探针，其中 5 种成功）、rules 坏字段/重复 id、argparse JSON 错误、长度 100/101/60 边界、`Part/Book/Volume` 作可学章节标记未落冻结测试；**错误 JSON 的 raw-env 断言未入永久测试（独立探针在最终树验证）；`PYTHONIOENCODING=gbk` 下 `--json`、StringIO/capsys/ASCII fallback 由 backend 自测覆盖，tester 未独立重跑；人类模式未用 raw-env 重测（未改）**；预算贴顶（4,719/4,720、90/90、17/17，余 1 行）；全量约 53s（旧约 15.6s，新例子进程较多）；Windows 本地环境；未跑真实 LLM/网络/E2E（M1 不涉及）；后端自测 12.3M 字导入约 7.15s（含写后校验；未独立复测、非门禁）；书友尚未接 Agent 工具/本地 API/前端（M2）。
- **证据**：TASK51 报告 `%TEMP%\bookfriend-task51-20261220-075352\TASK51-REPORT.md`（`%TEMP%\task51-verify-20261220\`）；TASK54 报告 `%TEMP%\bookfriend-task54-20261220-081414\TASK54-REPORT.md`（`%TEMP%\task54-verify-20261220\`；含修复前 GBK 复现/修复后 raw-env 探针）；未入仓库；未 commit，归档待提交阶段处理。Backend 自测 `%TEMP%\bookfriend-novel-selftest\`（368/91/79 checks 等，非独立验证）。

### 2.7 书友 M2：前端接入与解耦（2026-12-20）

- **架构/解耦**（详见 [M2-前端接入设计](M2-前端接入设计.md) §1/§8）：`novel/service.py` 为唯一业务门面（纯标准库）；`local/novel_api.py` 仅 HTTP 适配（raw 上传、错误映射、线程池、32MiB 头像上限）；`local/server.py` 仅挂载 router + 通用 `body_limit_overrides`（其他端点仍 8MiB）；前端独立 `features/novel/` + `api/novel.ts` + `lib/novel.ts`，App/Sidebar/Topbar 只加可选入口/模式/焦点/inert/URL 接线；**`harness/**` 代码零改动、未重审**（仅同步 `harness/AGENTS.md` 文档计数）。
- **验证（定向，PASS WITH RISKS；`%TEMP%\task57-verify-20261220\`、`TASK57-REPORT.md`）**：新 Python 16 passed/2.76s；新 E2E 3 passed/17.0s；`pnpm typecheck`/`lint`/`build` 通过；旧定向 Vitest 13 passed；web 与源码逐字节一致。测试侧仅做入口选择器（`[data-novel-entry] button`）、移动端从抽屉上传、预期 422 资源日志三项适配，未弱化断言。未跑：旧 50 Vitest 全量、旧 6 E2E（旧文件哈希未变）；未新增 novel Vitest 文件。
- **真实部署（8000）**：原 PID `18300` → 新监听 PID `9612`；保留原数据目录；重启前后 `/api/sessions` 均 1；`modelConfigured=True`、`routes=2`；根页面引用新 JS/CSS。真实 Chrome 在 8000 走通：书友入口→空态→上传弹窗→上传临时 `验收上传测试.txt`（内置格式）→“序”阅读（含前置正文）→切“第二回 重逢”；0 console/page error；随后 API 删除测试书（books=0、rules=6）；返回对话后 URL 恢复 `/#<session>`、Composer 可见、0 error。截图 `%TEMP%\bookfriend-m2-deploy-20261220-095932\`（空态/上传弹窗/阅读器）。
- **预算（实测）**：Python 106 例/19 个 `test_*.py`/tests 全部 `.py` 5,526 LOC（上限 ≤110/19/5,800）；Vitest 50 例/13 文件/2,098 LOC/support 518（未新增）；E2E 9 例/6 spec/598 spec LOC/support 385（上限 ≤9/6/800/450）；config 51 另计。
- **已知边界/残余**：移除小说的 API 已实现并有测试，**前端暂未给书架移除菜单**（仅规则移除；UI 仅 `DELETE /api/novel/rules/{id}`）；`--json --help` 仍为人类帮助（M1）；M2 未新增 novel Vitest/未重跑旧全量 Vitest+旧 6 E2E；上传整文件内存+线程池无进度百分比；章节解析/目录/单章等 M1 边界沿用；阅读器全章一次渲染；无跨标签同步/阅读进度；真实模型/移动真机未验（Chrome headless 390px 已验）；不 commit/push。

### 2.8 解耦重构与 P1/P2 收口（2026-12-22）

> 本节为实施当轮记录（Vitest 77 / E2E 4 / Python 139）；独立复验、后续修复与最终基线见 §2.9 与 §1。

- **后端解耦**：新增 `local/features.py`（`SessionPolicy`/`LocalFeature`）、`novel_app/`（`mode`/`policy`/`domain`/`http`/`errors`/`feature`）、`composition.py`；删除 `local/novel_api.py`/`novel_domain.py`/`novel_mode.py`。`build_novel_feature` 只建一次 `NovelLibrary` 共享 HTTP/agent/policy；`create_app(runtime=..., features=...)` 对未绑定 domain/policy、重复 feature/domain、路由/body-limit 冲突、settings 不一致 fail-fast `ValueError`；`local` 零 `bookfriend.novel*` 与 `novel_app` import（`test_architecture_boundaries.py`、`test_novel_service.py`）。`POST /api/sessions` 支持 `metadata` 与旧顶层 `bookId/mode` 兼容/冲突 400；响应顶层 `bookId/mode` 由 policy `view_fields` 提供；`/api/novel/*` 统一 `{detail,error:{code,message,retryable,prompt?}}`。
- **A3 生命周期/安全**：SSE lifespan shutdown 事件 + `DEFAULT_SHUTDOWN_GRACE_S=5.0` 有界 graceful shutdown（真实 uvicorn 开着 SSE 关停测试：限时退出、runtime closed、subscribers 空）；`delete_session` 锁内 `_deleting` 标记 + 删除中禁止重开 + handle 关闭后 unlink，并发 delete/submit/get 无 500/幽灵状态，unlink 失败报统一 500 且文件可重新打开；`list_sessions` 未加载 `needsResume` 由事件前缀推导并缓存（崩溃/优雅关闭排队测试）；子代理 listener settle/父删除/close 释放；`/docs`/`/redoc`/`/openapi.json` 关闭，跨站顶层导航豁免收紧到仅 `/`。
- **B1–B5**：pre-step reject/空 messages 归还 claim 且不无限唤醒；subagent interrupt 保留队列并自动续跑、不忙转；TokenMeter anchor 单次 fold 修正高估；FallbackExecutor probe 早退释放 + summarizer 取消显式 close；pipeline/wait_agent 取消异常归 `TOOL_ABORTED`；prune 保留 presentation/truncation 元数据；OutputRing 偏移裁剪；`interruptedDraft` 新 turn 清空。回归在 `tests/test_harness_fixes.py` 及原有 harness/local 测试。
- **C1/C2 书友数据层**：坏书列表容错（`BookList.errors`/`list_books_report`，API 有错时附 `errors`）、合法 ID 损坏书删除、按 data_dir 规则锁/条件回滚、坏章/空章 `BOOK_CORRUPT`（read+search）、`chapters_page` 空页/越界、`NovelLibrary.read`/search 参数拒绝 bool/非整数并统一工具侧 `INVALID_ARGS`、用户规则禁占内置 ID、title/author 单行清洗与 200/120 上限、原子覆盖/删除清理与失败报告；测试在 `tests/test_novel_data_safety.py`。
- **F1–F3 前端**：`App.tsx` 薄入口 → `features/novel/NovelApp` + 通用 `features/workspace/Workspace`；Welcome/Sidebar/Topbar/Inspector/StreamingMessage 配置化（模式标签、欢迎 slot、工具准备标题、`showSubagents`）；`api/client` 共享请求核心与 `createSession(title,{metadata})`；D1 旧无书会话书架“旧会话”分组、只读查看/删除、有书深链自动定位；导航 epoch + `fallbackTimerRef`；模式 radiogroup 方向键/单一 Tab；书架 skip link/焦点/移动端无溢出。Vitest 77 例（新增 novel lib/api/NovelImport/NovelApp）；E2E 4 条/3 spec（新增 `shell.spec.ts` 两项，含书架/欢迎页 axe）。
- **验证（当轮）**：`python -m pytest tests -q` 139 passed；`ruff check` / `compileall` 通过；`pnpm lint`/`typecheck`/`test`(77)/`format:check`/`build`/`e2e`(4) 通过；构建产物已更新。**当轮残余**：3s 回退用例偶发 `pending.size=2`、旧审批/中断/浅色/长标题/完整 axe E2E 未恢复、真实模型/浏览器矩阵未复验、书架移除小说 UI 未做；这些均已在 §2.9 复验轮处理或记录。

### 2.9 独立复验与残余风险处理（2026-12-22）

本节记录对 §2.8 实施结果的独立复核（verifier-frontend / verifier-backend / verifier-harness）与后续修复；最终基线见 §1。

- **测试缺陷修复（B3/B4 非空转）**：独立审查发现 `tests/test_harness_fixes.py` 中 TokenMeter 与 circuit probe 两整块位于 `return` 之后（不可达），此前 139 例未执行 B3/B4 断言。已修复为 `_assert_token_meter_regressions` / `_assert_circuit_probe_regressions` 并由单个 `test_token_meter_and_circuit_probe_regressions` 调用（保持 D2 例数 ≤140）；verifier 用 `sys.settrace` 与 3 组变异确认断言真实执行并能抓回归。
- **3s 回退偶发根因与修复**：根因是 `captureFallbackTimers` 捕获所有 3000ms `setTimeout`，而 React Query 的 `staleTime: 3_000` 也经 timeoutManager 调度 3000ms 定时器；全量并行时偶发进入 `pending`，表现为 `pending.size=2`。已让 helper 只捕获调用栈来自 `NovelApp.tsx` 的 3000ms 定时器；修复后连续 8 次全量 + 终验 2 次 + verifier 多轮全量均通过。产品逻辑未为该问题改动。
- **前端独立验证与修复**：修复活动会话行点击导致 3s 回退被清而卡死；books 加载失败时不再把有书会话降级“旧会话”/拆 `?book` 深链，改为保留 URL 并在重试成功后继续路由；ESLint `no-restricted-imports` 扩展到 `features/workspace` 与相对路径（8 类绕过 stdin 探针全部拦截）；修复首条消息发送中返回草稿并改写时被清空（`originDraftKey` + `draftHoldsSentText`，active-session 成功路径同源守卫），并修正 AppFlows 旧 key 弱断言。
- **书架移除小说 UI**：行尾「小说操作」→「移除小说」→确认弹窗；`deleteNovelBook` 走共享请求核心；失败保留原书并提示，成功后刷新；不删会话，关联书已不存在时进入“旧会话”只读；删当前书/打开已删书深链/书库失败保深链均有 Vitest；已重建 bundle。
- **后端独立验证与修复**：A1–A3/C1–C2 主体通过；另发现 2 个并发数据层 P2：`cleanup_library`/`list_books`/`remove_book`/`save_book` 未持 `_data_dir_lock`（import 并发时可删 `.tmp`/恢复 `.bak` 导致 500），以及规则读者无锁（Windows 写替换竞争误报 `RULES_CORRUPT`/`STORAGE_ERROR`）。已为 `load_user_rules`、`cleanup_library`、`list_books`、`remove_book`、`save_book` 加锁（RLock/进程锁重入），扩展 `test_novel_data_safety.py` 并发测试（gate `_verify_book_dir`、并发 `list_books`/`list_rules` 阻塞断言）；verifier 复验 probe1/1b/1c/10/10b/13/14/15 均通过、P2 关闭，红绿测试有效。
- **E2E 恢复**：新增 `interaction.spec.ts`（审批允许/拒绝+续答、中断续聊）、`quality.spec.ts`（浅深主题、长标题、移动端、12 次稳定态 axe、界面基调），覆盖旧会话/深链/移除小说 UI，并保留既有 4 条；最终 7 条/5 spec/989 LOC，14 次 axe/轮，`pnpm e2e` 与独立 verifier 均 7/7 通过。
- **真实模型/真实浏览器复验**：2026-12-22 用当日构建（`index-CI-ScHie.js`，低风险修复轮前）、临时数据目录与真实 Chrome（headless）做书内聊天三场景：主路由 `mimo-v2.6-flash` 3.03s、回退路由 `deepseek-flash` 1.00s、主路由传输失败→自动回退 27.19s（`deepseek-flash`，熔断 `mimo-chat` closed/failures=1），三场景均匹配预期文本且 0 console/page error；证据在仓库外 `refactor-evidence-20261219/evidence/real-model-20261222/`（脚本/结果/截图，不记录密钥）。范围仅限有界 chat smoke，不包含真实工具/审批/压缩/多 provider 矩阵；低风险修复轮未重跑（§2.10）。
- **其他独立复核**：harness B1–B5 独立探针全部通过（含 reject/空 messages、interrupt+queue、TokenMeter anchor、probe 早退/取消、工具取消/prune/ring/interruptedDraft）；后端架构边界独立 AST 0 违规、单库/create_app fail-fast/删除竞态/关停/安全等通过；前端无 novel import 实际越界、旧会话只读/深链/焦点/radiogroup/安全符合。
- **复验时新增、已在低风险修复轮处理**（详见 §2.10）：B1 自定义 pre-step 替换消息+同回合 abort 重复归还原 claim、B2 parent cancel/watcher 窄竞态、`contextTokens` 未含工具 schema、store 直读未锁窗口、边界守卫相对 import 解析洞、`/api/novel/*` 404/405 默认信封、metadata 严格类型、Origin path/userinfo、前端删除后刷新失败旧行；仍存残余（SSE timeout 依赖、锁错误边角、B1 崩溃窗口等）见 §2.10/§4。

### 2.10 低风险修复轮（2026-12-22 后续；按用户要求仅定向验证）

用户要求继续清理 §2.9/§4 记录的低风险项，并明确**后续不跑全量测试**；本轮只做受影响文件/用例的定向验证与构建，不重跑全量 pytest/Vitest/E2E，也不重跑真实模型。

- **Harness B1/B2/contextTokens**：
  - B1：`AgentInbox.return_claims(force=False)` 恢复 `claim_discarded` 门控；reject/空 messages 强制归还，已持久化后 abort/error 不再重复归还原 claim；新增 `_superseded` 记录被 hook 改写替换的原 claim，覆盖“改写+持久化→下一步 error/abort”的多步重复路径。回归 `test_pre_step_transform_discards_original_claim_on_abort_and_error`。
  - B2：`_watch` 改为在 `act.lock` 内置 `closing`、锁外 `_settle`，`resume_pending()` 后锁内复检 `closing/status/stop_requested/pending`；`_cancel_for_parent`/`cancel_descendants` 锁内设 `stop_requested` 并清 pending；修复了 parent cancel 与 watcher `_settle` 的锁顺序死锁（仓库外探针修复前确定性死锁、修复后 OK）。回归 `test_parent_cancel_during_watcher_resume_settles_aborted`。
  - contextTokens：`LocalRuntime._context_tokens` 改用按可见工具签名缓存的 `TokenMeter`（`ToolStep.capture(registry, tool_filter).tool_schemas()`，与压缩 pre-step 同口径）；运行中仍返回上次缓存值。回归 `test_context_tokens_follow_visible_tool_schemas`。
  - 剩余：B1 的 `_superseded` 仅在内存，进程在“消息已持久化、turn/end 之前”硬崩溃时 repair 仍可能把原 claim 转 interrupted（既有崩溃边界）；B2 在 watcher 已决定 settle 的窗口内 `send_message` 可能返回 `ACTIVATION_CLOSING`，父取消与子正常完成同时发生时子仍可 settle completed（此时无输入被清）；contextTokens 仍不含 pending 消息的 `extra_tokens`。
- **后端低风险**：
  - `load_book`/`read`/`search` 纳入 `_data_dir_lock`（`chapters_payload`/`list_chapters`/`book_meta` 经 `load_book` 继承）；并发 import/remove 的 backup→target/目录移动窗口内直读改为等待，不再瞬时 `BOOK_NOT_FOUND`/`BOOK_CORRUPT`；读锁为独占，200 章书 `load_book`≈86–100ms、全量 `search`≈200–250ms（探针，锁本身开销可忽略）。
  - 边界守卫：`test_novel_service.py`/`test_harness_boundaries.py` 正确解析相对 import（含 alias），`test_architecture_boundaries.py` 补 `from .. import X` alias 解析；当前树 0 违规，临时树探针 5 类相对依赖全部被抓到。
  - metadata 冲突改 canonical JSON 严格类型比较（`1` 与 `true`/`1.0` 不同，键序不同仍等价）；`/api/novel/*` 未知路径/方法 404/405 统一 `{detail,error:{code,message,retryable}}`（`NOT_FOUND`/`METHOD_NOT_ALLOWED`，405 保留 `Allow`）；Origin 带 path/query/fragment/userinfo 拒绝。均扩展既有测试，无新增 test 函数。
- **前端**：删除小说成功后立即 `queryClient.setQueryData(["novel-books"], ...)` 剔除（`NovelApp.handleBookRemoved` → `BookshelfPage.onBookRemoved`），再异步刷新；刷新失败不复活旧行，成功 toast 保留；新增 1 个 Vitest（`NovelApp` "hides a removed book immediately and keeps it gone when the shelf refresh fails"）；Vitest 86 例/18 文件/3,980 LOC；构建 `index-XbD8wVwq.js`（892,555 B / gzip 271.27 KB）、CSS 不变。
- **本轮定向验证**：Python 受影响 10 文件 **65 passed**（16.35s；`test_harness_fixes` 12、`test_novel_*`/`test_local_*`/边界等），`collect-only` **143 例**；各实现子代理另做定向（B1/B2 探针、后端 64 项、前端 18 项）；`ruff` 改动范围通过；前端定向 `NovelImport`+`NovelApp` **18 passed**、lint/typecheck/format 通过；E2E 定向 `shell.spec.ts` **2 passed**（最终构建）；`pnpm build` 通过。
- **本轮未做/未复跑**：全量 pytest/Vitest/E2E（按用户要求）；真实模型/浏览器 smoke（仍在 §3.1 的上一构建 `index-CI-ScHie.js`；本轮仅前端移除缓存、后端读锁/校验与 harness 取消/计量变化，未重跑）；其他 E2E spec、旧通用聊天/多浏览器矩阵、axe 扩展边界。
- **D2 预算调整（Lead 批准）**：Python ≤145 例/≤24 文件/≤7,800 LOC；Vitest ≤86 例/≤18 文件/≤4,000 LOC；E2E 不变 ≤8/≤5/≤1,100。实测 143/24/7,775、86/18/3,980、7/5/989。

### 2.11 尾巴清理轮（2026-12-22 后续；全量自动测试复跑）

按用户要求处理 §2.10/§4 留存的窄边界/未验证项；本轮重跑全部自动测试（仍不调用真实付费 LLM）。

- **Harness**：
  - B1：`agent/inbox/spliced` 增加可选 `discardedClaimIds`；`Agent._persist_user_messages` 将改写后仍被 claim 的原始消息丢弃标记与 `user/message` 放在同一 `append_events` 批次持久化，`InboxProjection` 按事件 fold 移除 pending/interrupted claim；进程在消息已持久化、`turn/end` 前硬崩溃并由 repair 写入 `turn/end(interrupted)` 后，重启/重新投影不再把原 claim 恢复（`test_pre_step_transform...` 用中断重建前缀验证）。
  - B2：`send_message` 遇到 watcher 已置 `closing` 时释放子锁等待 settle 完成再恢复/投递，不再在该窗口直接返回 `ACTIVATION_CLOSING`（避免持有 `act.lock` 等待自身的死锁）；`_cancel_for_parent` 在 `closing`（尚未 `closed`）窗口也记录 `stop_requested`/`suppress_notify` 并清 pending，`_capture` 将 `stop_requested` 计入停止原因；新增 `test_subagent_closing_window_send_and_parent_cancel`。
  - contextTokens：`LocalRuntime._context_tokens` 按压缩 pre-step 同口径计入 `next_step` 全部与 `next_turn` 首条 pending 的 `extra_tokens`；扩展 `test_context_tokens_follow_visible_tool_schemas`。
- **SSE/生命周期**：
  - app lifespan 在主线程且已有可调用信号处理器时链式接管 `SIGINT`/`SIGTERM`（退出时恢复），收到信号先置 shutdown 事件；SSE 生成器在 shutdown 时发出 `closed` 帧后退出，CLI/fixture/直接 `uvicorn --factory` 的信号关停不再依赖 `timeout_graceful_shutdown` 兜底，客户端可收到 `closed` 而非仅断开。
  - 仓库外临时脚本探针（`uvicorn.Server` 不传 timeout，主线程收到 SIGINT）：0.94s 完成关停，客户端收到 snapshot 与 `closed` 帧，`runtime.closed=True`。
  - 仅程序化设置 `server.should_exit`（无信号、如测试/嵌入）且未传 timeout 时仍无法在 lifespan shutdown 前唤醒 SSE，保留 `timeout_graceful_shutdown` 依赖；`test_local_features.py` 仍只断言 `<8s`，信号/`closed` 帧未新增自动断言。
- **Store/契约**：
  - `_data_dir_lock` 获取锁的 `OSError` 统一转为 `NovelError("STORAGE_ERROR")`（API 走统一信封）；`cleanup_library` 清理 `.rules.json.*.tmp` 崩溃残留；`remove_rule` 写规则前清理各书 `rulesUsed` 中的已移除规则 ID；扩展 `test_novel_data_safety.py`。
  - `ERROR_CATALOG` 登记 `NOT_FOUND`(404)/`METHOD_NOT_ALLOWED`(405)，与 `/api/novel/*` 路由层 404/405 信封一致；更新 `test_local_errors_parity.py` 期望表。
- **前端**：
  - `ResearchActivity` 移入 `features/novel/`；`Sidebar` 返回入口文案改由 `backToShelfLabel` 传入；`Topbar`/`sessionState` 的“停止查证/查证中/子代理正在查证”改为“停止后台运行/后台运行/子代理正在运行”；通用层不再含书友产品文案。
  - `NovelApp` 仅在书库无已加载数据时显示整页“书架加载失败”；删除唯一一本小说后刷新持续失败显示空书架与成功 toast，不再同时出现错误态（更新既有 NovelApp Vitest）。
  - E2E 增加 axe：旧会话只读页、移除确认框、research 模式选择器、Inspector 子代理页签；恢复发送失败保留草稿可重试与思考过程实时展开/折叠用例（fixture 增加 reasoning 分支）；当前 8 条/5 spec、18 次 axe/轮。
- **验证结果**：`python -m pytest tests -q` **144 passed**（53.92s，2 warnings）；`ruff check`/`compileall` 通过；`pnpm lint`/`typecheck`/`format:check`/`test` **86 passed**（12.65s）/`build` 通过；`pnpm e2e` **8 passed**（38.2s）。构建更新为 `index-Dj3vS07y.js`（892,663 B / gzip 271.31 KB），CSS 不变；D2 实测 Python 144/24/7,784、Vitest 86/18/3,981、E2E 8/5/1,039，均在预算内。
- **未重跑**：真实模型/浏览器 smoke（证据仍对应 `index-CI-ScHie.js`）；真实工具/审批/压缩/429/5xx/timeout/流中断/熔断恢复/Anthropic/Responses 矩阵；多浏览器/多视口矩阵。

### 2.12 最终收口轮：SSE/Store/列表/多浏览器与真实模型（2026-12-22 后续）

按用户确认“都做”继续收口上一轮列出的剩余边界与真实模型有界验证；不改旧接口契约，保持 `harness`/`local`/`novel`/`novel_app` 边界。

- **SSE/生命周期（程序化与信号关停 + 自动断言）**：
  - `create_app` 在 `app.state.shutdown_event` 暴露 shutdown 事件；新增 `LocalServer(uvicorn.Server)` 在 `shutdown()` 等待连接前调用 `request_shutdown(app)`（兼容 `FailFirstSend` 等 ASGI wrapper 链）；CLI 非 reload 与 E2E fixture 改用 `LocalServer`，CLI reload 仍保留 `uvicorn.run` + timeout 兜底。
  - 自动测试：`test_local_features.py` 原 SSE 关停段改用 `LocalServer` 且**不传 `timeout_graceful_shutdown`**，断言程序化 `should_exit` 在 2s 内结束、收 `snapshot` + `closed` 帧且 `runtime.closed`；新增 `test_signal_shutdown_closes_sse_without_timeout`，用子进程主线程收到 SIGINT 显式走信号路径并断言 `<5s`、收到 `closed` 帧、runtime 关闭。
  - 仓库外临时探针（无 timeout、`uvicorn.Server` + SIGINT）：0.94s 完成关停并收到 snapshot + `closed` 帧。
  - 仍保留：直接以原生 `uvicorn bookfriend.composition:create_app --factory` 启动且**仅程序化改 `server.should_exit`、无信号、无 timeout** 时，标准 uvicorn 不暴露关闭钩子，应用层无法提前唤醒 SSE；信号关停与 timeout 路径可用，嵌入方可用 `LocalServer` 或显式调用 `app.state.shutdown_event.set()`。
- **Store 读写锁（跨进程共享/独占）**：
  - `_data_dir_lock(data_dir, shared=False)` 升级为进程内读写锁（`Condition` + 读者计数 + 写者等待防饿死，支持写者嵌套读/写重入、禁止读→写升级）+ 跨进程锁：Windows 用 `ctypes` `LockFileEx`/`UnlockFileEx`（共享无 `LOCKFILE_EXCLUSIVE_LOCK`、独占带该标志），Unix 用 `fcntl.flock(LOCK_SH/LOCK_EX)`；锁获取 `OSError` 仍统一 `STORAGE_ERROR`。
  - 共享读：`load_user_rules`、`load_book`（及继承的 `book_meta`/`list_chapters`/`chapters_payload`/`chapters_page`）、`read`、`search`；写操作（`save_*`/`remove_*`/`cleanup_library`/`list_books`/`import_bytes`）保持独占；`list_books` 因包含 artifact 清理仍为写锁。
  - 测试：`test_novel_data_safety.py` 并发 import 后新增双向验证（首个 `load_book` 持共享锁时第二个 `load_book` 可并发完成，`save_user_rules` 写锁被阻塞直到读释放）；仓库外跨进程探针 Windows：持共享锁进程运行 1.5s 时，第二进程共享读 0.004s 完成，写进程等待 1.246s。
- **bookId 正文章节预校验**：
  - 新增 `store.validate_book` / `NovelLibrary.validate_book`（共享锁下逐个 `_chapter_lines` 校验行数/字数/可读性）；`NovelSessionPolicy.prepare_metadata` 绑定 bookId 时改用 `validate_book`，空章/截断章/缺失章在创建会话即返回 400 `INVALID_REQUEST`（不再等到 read/search）。扩展 `test_novel_modes`/`test_local_features`/`test_novel_data_safety`。
- **会话列表首次读取索引**：
  - `LocalRuntime` 新增 `<data_dir>/session-index/<session_id>.json` 摘要缓存（signature = 文件 `mtime_ns,size`、title、needsResume、eventCount、updatedAt），通过已有 `persistence.file_signature`/`read_header`/`list_ids` 读取；`list_sessions` 不再调用全量 `persistence.list()`，命中索引时只读 header 行 + 小 JSON，不打开/解析完整 JSONL；未命中/legacy/索引损坏时回退一次只读扫描并原子写索引，文件变化后签名失配自动重扫。
  - 索引在创建会话、`turn/end`/`session/end-seed` 事件与 runtime `close` 时更新；`delete_session` 同步删除索引文件；`repair_all_open_turns` 启动期仍按原语义全量修复未闭合 turn（未改 harness 持久化语义）。
  - 测试：`test_local_sessions_recovery.py` 在重启后把 `persistence.open` 置为失败仍能列出 title/needsResume/eventCount，证明索引命中路径不读事件。
- **多浏览器 E2E 矩阵**：
  - `playwright.config.ts` 支持 `PLAYWRIGHT_BROWSER=firefox|webkit|chromium|chrome`（默认 chrome，CI `PLAYWRIGHT_CHANNEL` 路径保持；clipboard 权限仅在 Chromium 系设置）；本地安装 Playwright Firefox 1589/WebKit 2413 二进制后，最终树 8 条/5 spec 在 **Chrome 40.1s、Firefox 54.6s、WebKit 48.8s** 全部通过（每浏览器 18 次 axe/轮）；修复第一次运行中 Chrome 思考过程 E2E 与上一轮刷新竞态导致的瞬态失败（测试在首条回复 idle 后等待 250ms 并延长 fixture reasoning 窗口）。
- **真实模型/浏览器有界复验（最终树）**：
  - 证据目录：仓库外 `refactor-evidence-20261219/evidence/real-model-20261222-final/`（本轮新增 `run_real_model.py`、`summary.json`、各场景 result JSON/截图/console；`check.cjs`/`fallback_server.py`/`failover_server.py` 复用上一轮无密钥脚本；不记录密钥；临时数据目录/临时端口，用后停止并删除；未触碰 8000/`data/`）。
  - 三场景全通过且 `ok=true`、`matched=true`、0 console/page error：主路由 `mimo-v2.6-flash` **2.05s**（会话 `59109f443a534958a003b3721979b8b0`）；回退路由 `deepseek-flash` **1.01s**（`db929c613dfc439297476f877b58ea27`）；主路由故障→自动回退 **29.20s**（`b6ea4670ee614c4181a6ab2ae14613f3`，`mimo-chat` 熔断 `closed`/`failures=1`）。
  - 仍仅为**有界 chat smoke + 一次传输失败回退**；真实工具/审批/压缩、429/5xx/timeout/流中断/熔断打开后恢复/多次切换、Anthropic Messages/OpenAI Responses 真实矩阵因凭据/故障注入条件未纳入（继续以 fake transport/回环测试与历史记录为准）。
- **验证结果**：`python -m pytest tests -q` **145 passed**（62.22s，2 warnings）；`ruff`/`compileall` 通过；`pnpm lint`/`typecheck`/`format:check`/`test` **86 passed**（12.67s）/`build` 通过（产物仍 `index-Dj3vS07y.js` 892,663 B / gzip 271.31 KB）；`pnpm e2e` Chrome/Firefox/WebKit 各 **8 passed**。D2 实测 Python 145/24/7,800（例数与 LOC 均触顶）、Vitest 86/18/3,981、E2E 8/5/1,043（均在预算内）。

## 3. 真实模型/浏览器验收状态（当前）

### 3.1 2026-12-22 当日最终树复验（低风险修复轮前）

用当日最终构建（`index-CI-ScHie.js`/`index-B25fqabK.css`；低风险修复轮前构建）、真实 Chrome（Playwright `channel=chrome`，headless）与 `.env` 配置，在书友产品形态下做**有界书内聊天 smoke**；以当前源码（`PYTHONPATH=src python -m bookfriend`）启动临时服务；临时数据目录、临时端口 8334/8335/8336（不触碰 8000 用户实例与 `data/`），用后停服并删除；不输出/记录密钥。注意：本机 PATH 上的 `bookfriend` 命令指向旧 `btxt/v2` 安装，本轮未重装/未重启 8000 实例。证据（脚本、result JSON、截图）在仓库外 `refactor-evidence-20261219/evidence/real-model-20261222/`。

- **主路由 `mimo` / `mimo-v2.6-flash`**：书内发送“请只回复这一行字：真实模型连通测试成功。不要调用任何工具。”；收到“真实模型连通测试成功。”（界面含思考过程折叠），端到端 **3.03s**（含导入/浏览器），0 console/page error，无工具/审批调用。
- **回退路由 `deepseek` / `deepseek-flash`**：用 `.env` 回退端点作为唯一路由启动临时 App（临时 wrapper 不打印凭据）；收到“回退模型连通测试成功。”，**1.00s**；0 console/page error。
- **主路由故障→自动回退**：保留 `.env` 主/回退配置，把主路由 base URL 指向关闭的 loopback 端口 `http://127.0.0.1:9/v1`；书内发送“请只回复这一行字：主路由故障自动回退测试成功。不要调用任何工具。”；回复来自 `deepseek-flash`（“主路由故障自动回退测试成功。”），**27.19s**；健康检查 `mimo-chat` failures=1、circuit 仍 `closed`；0 console/page error。仅验证“传输失败→自动回退一次”。
- **范围**：有界 chat smoke + 一次传输失败回退；不含真实工具/审批、压缩、429/5xx/timeout/流中断/熔断打开恢复/多次切换、Anthropic/Responses 等真实矩阵。这些仍以历史记录与 fake transport/回环测试为准。
- **低风险修复轮（§2.10）**：构建更新为 `index-XbD8wVwq.js`；按用户效率要求未重跑真实模型/浏览器；本轮改动仅前端移除缓存、后端读锁/校验与 harness 取消/计量，真实模型证据仍对应 `index-CI-ScHie.js`。
- **尾巴清理轮（§2.11）**：构建更新为 `index-Dj3vS07y.js`；同样未重跑真实模型/浏览器，证据仍对应 `index-CI-ScHie.js`；本轮前端改动含文案归属/错误态/axe 与恢复发送失败/思考过程 E2E，后端含 harness/SSE/store 边界修复。
- **最终收口轮（§2.12）**：当前最终树与 `index-Dj3vS07y.js` 构建、`.env` 配置下重跑真实模型三场景（主路由 2.05s、回退 1.01s、故障回退 29.20s），0 console/page error；证据在 `refactor-evidence-20261219/evidence/real-model-20261222-final/`。仅限有界 chat smoke；完整真实矩阵仍未覆盖。

### 3.2 2026-12-20 历史验收

2026-12-20 P4 用本地 `.env` 做了**有界真实模型验证**（三次脚本运行、3 次成功真实回复；P5 另做 2 次真实 MiMo 思考过程显示验证，见 §2.5；不输出/记录密钥；证据归档在仓库外 `refactor-evidence-20261219/evidence/real-model-20261220/`、`evidence/real-model-failover-20261220/` 与 `evidence/p5-verify-20261220/`，即与仓库同级的 `bookfriend/` 目录下，或 `refactor-evidence-20261219.zip` 内）：

- **主路由 `mimo` / `mimo-v2.6-flash`**：`bookfriend --host 127.0.0.1 --port 8331 --data-dir <temp>` 启动本地 App，真实 Chrome（Playwright `channel=chrome`，headless）新建对话并发送“请只回复这一行字：真实模型连通测试成功。不要调用任何工具。”；收到真实回复“真实模型连通测试成功。”（界面含思考过程折叠），端到端 **33.87s**；0 console/page error；无工具/审批调用；数据目录用后删除、服务已停。
- **回退路由 `deepseek` / `deepseek-flash`**：以 `.env` 的回退端点作为唯一路由启动临时 App（临时 wrapper 读取 `fallback` 端点并断言凭据/URL 非空，不打印；临时数据目录；**不触发故障切换**），同方式浏览器请求收到“回退模型连通测试成功。”，**1.05s**；0 console/page error；结束已停服删除数据。
- **主路由故障→自动回退（真实，残项复核）**：临时 App 保留 `.env` 主/回退端点与凭据，仅把主路由 base URL 指向关闭的 loopback 端口（`http://127.0.0.1:9/v1`）；浏览器发“请只回复这一行字：主路由故障自动回退测试成功。不要调用任何工具。”；会话轨迹显示主路由 `TRANSPORT` 重试失败后自动切到 `deepseek`，收到回复“主路由故障自动回退测试成功。”（消息头 `deepseek-flash`），总耗时 **28.7s**（含主路由多次 transport 重试/退避 + 回退回复；正常主路由 33.9s）、0 console/page error；健康检查前后 `mimo-chat` failures=1、circuit 仍 closed；数据用后删、服务已停。仅验证“传输失败→自动回退一次”，未覆盖 429/5xx/timeout/流中断/熔断打开恢复/多次切换；证据 `evidence/real-model-failover-20261220/`。
- **未重跑的真实矩阵**：真实工具调用/审批、压缩、Anthropic Messages/OpenAI Responses（无对应凭据）；主路由 429/5xx/timeout/流中断/熔断/恢复/多次切换未覆盖；真实 provider 偶发失败仍可能发生。2026-12-19 早期界面“去 AI 味”重做阶段（R2/F2/F3/B1/B2 及当前构建之前）的真实 MiMo/DeepSeek + Chrome 逐项验收记录完整保留在**附录 A：早期真实模型 / 真实浏览器验收（历史，非当前构建）**；其中旧 684/67/13、旧测试名与旧 e2e 用例属于当时状态，已淘汰，不作为当前基线。7 张截图保留在 `docs/screenshots/`（历史）。
- **证据口径**：`primary-result.json`/`fallback-result.json`/`failover-result.json` 的 `ok` 字段只是“文本非空且前 20 字无 error/失败”的宽松检查；成功以回复正文（真实模型回复）、“思考过程”折叠展示、截图、会话轨迹（`failover-session.jsonl`）与 0 console/page error 人工确认，不是自动化强断言；本次是**有界 chat smoke + 传输失败回退验证**，不是完整真实工具/审批/压缩验收。

## 4. 明确未覆盖 / 边界与风险

- **远端 CI（P4 后）**：P4 前 3 次全绿：run `50506504000` @ `6b312f3`、`50506827521` @ `ab4677c`、`50507314587` @ `e47ffb4`（`backend`/`frontend`/`e2e` 均 success；成功时 report 上传步骤跳过）。**P4 起 `if: always()`**：run `50517507560` @ `cc2d5e9`（2026-12-20）`backend` success、`e2e` success（Chromium 6/6）且 **Upload Playwright report success**（artifact `playwright-report` 216,560 B；下载报告 `index.html` 548,856 B；成功时无 `test-results`）；`frontend` 仅 `Verify committed web assets are fresh` 失败（原因/修复见 §2.4），非测试失败。**修复后 run `50519661352` @ `3fb39c4` 三 job 全绿**：`backend` 15s、`frontend` 44s、`e2e` 60s（Chromium 6/6）；**Upload Playwright report success**，artifact `playwright-report` 216,731 B；下载报告 `index.html` 可读（仓库外归档 `evidence/ci-p4-run2-50519661352/`，run1 下载在 `evidence/ci-p4-run1-50517507560/`）。**E2E 失败 run 的失败上传路径**未单独制造；`if: always()` 已在成功 run 实跑上传/下载（成功时无 `test-results`，`if-no-files-found: ignore`）。最终文档提交触发的 run 见归档 `ci/` 与 INDEX。
- **Chromium 通道**：本地 10 连跑使用系统 Chrome；另以 Playwright Chromium（`chromium-1260`）跑通 6/6 一次（P4 19.7s，wall 20.99s）。远端 `e2e` job 在 Ubuntu 上完成 `--with-deps chromium` 安装、启动与 6/6 E2E（run `50519661352` e2e success；run 50506504000/50517507560 亦通过）；远端运行同一 E2E 套件（含稳定态 axe 扫描）；本地 Windows/系统 Chrome 与远端 Linux/Chromium 的字体/布局差异未做逐像素比对。2026-12-22 最终收口轮补跑本地 Chrome/Firefox/WebKit 各 8/8（见 §2.12）；真实移动设备与多视口逐像素仍不覆盖。
- **2026-12-22 复验后已关闭/已处理**：E2E 恢复至 7 条/5 spec（审批、中断、浅深主题、长标题、移动端、12 次 axe、移除小说 UI）；书架移除小说 UI 已实现；3s 回退用例偶发已定位并修复（React Query 3000ms stale timer 被测试 helper 误捕获）；B3/B4 不可达测试已修复；前端活动行点击/书库失败深链/草稿竞态/ESLint 相对路径守卫已修；后端 store 并发清理与规则读锁 P2 已修并独立复验关闭；真实模型/浏览器已做 2026-12-22 有界复验（§3.1）。
- **2026-12-22 低风险修复轮已关闭/已处理（§2.10）**：B1 hook 改写+abort 原 claim 重复（含多步）、B2 parent cancel/watcher 窄竞态（并修复锁顺序死锁）、contextTokens 工具 schema 口径；store 直读锁窗口；`test_novel_service`/`test_harness_boundaries`/`test_architecture_boundaries` 相对 import 与 alias 漏报；metadata 严格类型冲突；`/api/novel/*` 404/405 信封；Origin path/userinfo；前端移除成功但刷新失败残留旧行。
- **2026-12-22 尾巴清理轮已关闭/已处理（§2.11）**：B1 跨重启 claim 丢弃（持久化 `discardedClaimIds`）、B2 closing 窗口 `send_message`/parent cancel、contextTokens 计入 pending `extra_tokens`；SSE 信号关停先发 `closed` 帧；store 锁 IO 错误统一为 `STORAGE_ERROR`、`remove_rule` 清理历史 `rulesUsed`、`.rules.json.*.tmp` 清理；`NOT_FOUND`/`METHOD_NOT_ALLOWED` 登记 `ERROR_CATALOG`；通用层产品文案移出、`ResearchActivity` 归入 novel feature；删除唯一一本后刷新失败不再同时显示加载错误；补齐旧会话只读/移除确认框/Inspector 子代理页签/research 选择器 axe；恢复发送失败保留草稿与思考过程实时展开/折叠 E2E。
- **2026-12-22 最终收口轮已关闭/已处理（§2.12）**：SSE 程序化 `LocalServer` 关停 + 无 timeout 自动测试（programmatic 与子进程 SIGINT）；跨进程共享读/独占写锁（Windows `LockFileEx`/Unix `flock`）与并发读测试；`bookId` 绑定正文章节预校验；持久化会话列表摘要索引（重启后列表不读事件）；Chrome/Firefox/WebKit 三浏览器 E2E 8/8；真实模型三场景最终树有界复验。
- **当前残余（低风险/未覆盖，2026-12-22 最终收口轮后）**：
  - **SSE/生命周期**：CLI/fixture/嵌入方用 `LocalServer`（或显式 `app.state.shutdown_event.set()`）时程序化关停在无 timeout 下会先发 `closed` 帧；信号关停自动测试与 timeout 兜底均在。直接以原生 `uvicorn bookfriend.composition:create_app --factory` 启动且仅程序化设置 `server.should_exit`、无信号、无 timeout 时，标准 uvicorn 仍可能在 lifespan 前等待活跃 SSE；超时路径客户端仍可能直接断开。`repair_all_open_turns` 启动期仍按原语义全量读取未闭合修复（未改 harness 持久化协议）。
  - **Store/列表**：读写锁已支持共享读/独占写并跨进程探针验证（Windows；Unix 仅代码路径未在 Linux 实测）；`list_books` 仍因 artifact 清理持写锁；200 章 `load_book`≈86–100ms、全量 `search`≈200–250ms 历史探针未复测；列表摘要索引对 legacy/索引损坏/首次新文件仍会回退一次全量扫描并写索引，`repair_all_open_turns` 启动期不受索引影响。
  - **契约/边界**：合成 claim-pending 无 open-turn 时 list/view `needsResume` 不一致（线上不可达）；`local/server.py` 用 `_NOVEL_API_PREFIX` 判断 novel 路径（无 novel import；未来多 feature 可抽 `LocalFeature.error_prefixes`）；`test_novel_service`/`test_harness_boundaries`/`test_architecture_boundaries` 已补相对/alias 解析。
  - **前端**：`captureFallbackTimers` 依赖 `delay===3000` 且 stack 含 `NovelApp.tsx`（重构会显式失败而非静默）；Chrome/Firefox/WebKit 桌面/390×844 视口 E2E 已跑，真实移动设备、更多视口、`prefers-color-scheme` 初始浅色未逐项覆盖；实测发现上一轮刷新可能清掉新回合 live reasoning 导致思考过程 E2E 瞬态失败，测试以等刷新 settle + 延长 fixture reasoning 窗口稳定化，未改 reducer 语义；旧 `chat.spec.ts` 未按旧名恢复，但发送失败/思考过程路径已在书友产品 E2E 覆盖。
  - **书友数据/内容边界（历史 M1 沿用）**：TOC 说明文字、无前置单章、双“序”、连续卷 pending、混合多格式一次学一条、中文标题 60 硬上限；`--json --help` 仍为 argparse 人类帮助；单次读取上下文边界暂不处理；整文件上传内存+线程池无进度百分比；symlink 删除未在 Windows 实测。
- **E2E 临时目录（P4 加固）**：固定 `E2E_DATA_DIR`（默认 `%TEMP%\bookfriend-e2e-data`）；fixture 启动前清旧、正常退出清；`globalTeardown` 兜底；正常/失败 spec 后 temp 0；硬杀时 JS teardown 被跳过，最多残留单个固定空目录，下次运行启动清，不按轮累积；不写仓库/`.env`/`data`、隔离成立、非产品/安全；固定目录不适用并发运行；CI Linux 未单独演练；可安全手动删除 `%TEMP%\bookfriend-e2e-*`。
- **真实模型未覆盖**：2026-12-20、2026-12-22（含最终收口轮 §2.12）均只做有界 chat smoke + 一次主路由传输失败自动回退（§3.1）；主路由 429/5xx/timeout/流中断/熔断打开恢复/多次切换、真实工具/审批、压缩、Anthropic Messages/OpenAI Responses、P5 思考过程 2 次历史验证以外的推理流仍未重跑；这些路径仍以历史记录（附录 A）与 fake transport/回环测试为准；真实 provider 偶发失败仍可能发生。
- **测试预算（D2，2026-12-22 最终收口轮后实测）**：Python **145 例**/24 个 `test_*.py`/tests 全部 `.py` **7,800** 非空 LOC（上限 ≤145/≤24/≤7,800；满足，例数与 LOC 均触顶）；Vitest **86 例**/18 文件/**3,981** 非空 LOC 含 support（上限 ≤86/≤18/≤4,000；满足）；E2E **8 条**/5 spec/**1,043** 非空 LOC 含 fixture/helpers/teardown（上限 ≤8/≤5/≤1,100；满足）。旧预算（Python 106/19/5,800、Vitest 50/13/2,100、E2E 9/6/800）已作废；D2 低风险轮调整见 §2.10。**已重跑全部自动测试**：Python 145、Vitest 86、E2E 8×Chrome/Firefox/WebKit 全通过（结果见 §2.12）。
- **旧套件归档**：旧 oracle 位于仓库外临时目录，包含 646 过滤后通过例（P4 删除 `local/presentation.py` 后仍 646）与 6 个因移除 projection API 无法收集的模块；不作为当前门禁，不随仓库提交。
- **前端/产品边界**：无会话重命名/PATCH、无 job 输出/退出码读取、子代理只读快照无实时流、实时 reasoning 在生成中显示（回答开始/结束折叠；重连/刷新不重放实时 reasoning，无全局关闭自动展开偏好）、Markdown 远程图片仅链接、SSE 断线窗口快速错误帧不重放、仅中文、单包约 892.7 KB；详见 `frontend/README.md`。
- **`request/context` 非 None / 审批 cancelled·unavailable**：由 Batch B/既有测试与归档探针覆盖（见 V7 报告）；当前 145 例中审批错误路径由 `test_tools_approval_budget.py`/`test_local_http_sse.py` 覆盖。

### 4.1 残余风险的用户影响审计（2026-12-20，按“明显使用不适才处理，否则记录”）

> 本节保留 2026-12-20 时点审计；2026-12-22 复验、低风险修复轮、尾巴清理轮与最终收口轮后的当前残余以 §4 顶部“当前残余”与 §2.9/§2.10/§2.11/§2.12 为准。以下“未做/未恢复”的项（如 3s 回退偶发、axe 覆盖、移除小说 UI）后续状态见 §2.9/§2.10/§2.11/§2.12。

P4 复核结论：当时未发现会造成明显使用不适的残余项，因此 P4 未新增产品代码/行为改动；主路由故障自动回退已补真实浏览器验证（§3）并通过。随后用户补充要求“思考过程先展开然后关闭，或者可以关闭这种状态”，P5 已实现生成中展开→回答开始/完成折叠、可手动收起并验证（§2.5）；P6 M1 实现书友章节处理域/CLI（§2.6），现有 8000 前端/接口未接书友、无用户可见变化，章节边界按“记录+接受”处理。其余仍按覆盖边界/工程卫生/可维护性记录如下：

| 残余项 | 用户可见影响判断 | 处置与依据 |
|---|---|---|
| 主路由故障→回退 | 传输失败时自动回退成功；本次等待 28.7s 后收到 `deepseek` 回复（正常主路由 33.9s），无错误提示/console 错误 | **已补真实验证并记录**；仅传输失败一次；429/5xx/timeout/流中断/熔断恢复/多次切换未验（见 §3/§4）。等待不超过正常主路由耗时，不构成明显不适 |
| 真实工具/审批/压缩/多 provider | 默认本地工具集只有只读 + 编排 allowlist（无默认非只读业务工具，真实审批面板默认不触发）；真实子代理/任务编排、压缩、Anthropic/Responses 无当前默认使用路径或未复测；fake/集成测试与历史真实验收通过，无已知用户缺陷 | 记录；后续真实矩阵另批（成本/密钥/长上下文），无证据表明当前明显不适 |
| 3s 回退/导航清理/205 窗口仅 Vitest | 只是测试层级边界：组件层直接断言 3000ms timer 与 205 条 DOM；E2E 未重复；未观察到产品缺陷 | 记录（测试覆盖边界）；不为此扩 E2E 预算 |
| axe 稳定态 10 扫描/过渡 4.36:1 | 仅浅色切换 150ms 过渡期间活动行时间瞬时 4.36:1；稳定态全部通过；无多浏览器数据 | 记录；150ms 单行瞬态不构成明显不适，未改样式/动效 |
| 多浏览器/视口、单 worker、`FailFirstSend`×retry | 未验证 Firefox/Safari/多视口；本地/CI 10 连跑稳定 Chrome/Chromium 通过，无已知兼容缺陷；`FailFirstSend` 为 E2E 脚本化测试标志，产品侧失败/重试由现有测试覆盖 | 记录为验证边界；不引入多浏览器矩阵/改测试夹具 |
| E2E 临时目录/硬杀、CI Linux 清理 | 仅测试/CI 卫生；硬杀最多留单个固定空目录，下次运行清；不影响产品/用户数据 | 记录；CI Linux 未演练 |
| CI 失败上传分支 | 仅 CI/测试报告路径；成功 run 实际上传/下载已验，失败 run 未制造 | 记录；不为验证故意制造远端失败 |
| 思考过程显示（P5） | 生成中自动展开→回答开始/完成自动折叠、可手动收起；真实浏览器与测试验证通过。无全局“始终不自动展开”偏好；重连/刷新不重放实时 reasoning（最终消息保留折叠推理） | **按用户要求实现并验证**（§2.5）；“可以关闭”按每块手动收起实现；如要全局关闭自动展开，另加设置项（本轮未加） |
| 书友 M1 章节处理边界（P6） | 仅新增 CLI；现有 App/前端未接书友，无当前用户可见变化。已知边界：TOC 说明文字、无前置单章/仅 1 标题不支持、前置+单章可成功、双“序”、连续卷 pending、混合多格式一次学一条；CRLF/回滚等未落冻结测试；`--json --help` 仍为人类帮助；Windows `--json` UTF-8 已修复（FIX2），人类模式按终端 locale | 记录并接受（§2.6、设计文档 §3.3/§6.1）；M2 接工具/API/前端时再评估补齐；不返工冻结实现 |
| 书友 M2 前端接入（P6） | 2026-12-20 时点：用户可直接在网页上传/阅读/规则；移除小说仅 API（UI 未做菜单）；novel Vitest 未新增、旧全量 Vitest/E2E 未重跑；上传无进度百分比。**2026-12-22 已补**：移除小说 UI、novel Vitest 86 例、E2E 8 条/5 spec 在 Chrome/Firefox/WebKit 各通过（审批/中断/发送失败与思考过程/浅深主题/长标题/18 次 axe）、书库失败深链与草稿竞态、移除后刷新失败旧行不残留且唯一书不再显示加载错误；真实模型有界复验见 §3.1 | 记录（§2.7）；2026-12-22 复验、低风险轮、尾巴清理轮与最终收口轮状态见 §2.9/§2.10/§2.11/§2.12；上传无进度百分比等历史边界保留 |
| Tailwind 扫描边界 | 运维/构建：README 已排除，其它 `frontend/` 顶层文档/配置未来可能改变构建哈希；不影响运行时产物 | 记录（维护清单）；改动后重跑 build/CI |
| 测试预算/耗时余量 | 开发工程：Python 106/106 例、tests 全部 `.py` 5,526/5,800 LOC（19/19 `test_*.py`）；Vitest 50/50 例、2,098/2,100 LOC、support 518/520；E2E 598/800、385/450；E2E 旧 6 条未重跑 | 记录；后续补测置换或扩预算 |
| `_plain_json`/`ToolResult.to_record`/job extra/可选抽取/大模块拆分 | 内部语义/API 兼容/可维护性；当前合法路径行为不变（65/646/探针），无用户可见变化 | 记录；大模块拆分明确非目标（高风险状态机/锁区） |
| 导航清理用例未断言 composer enabled | 测试断言微瑕；组件/现有流程覆盖 composer 状态，无产品缺陷证据 | 记录；不为此改生产/扩预算 |

处理结果：P4 未新增产品代码，仅补主路由故障自动回退证据与审计记录；P5 按用户补充要求新增思考过程显示/折叠（§2.5），并记录重连/无全局开关边界。后续若出现用户反馈或启动真实矩阵批次，优先处理“真实故障切换的非传输类失败”“真实工具链/压缩”和“多浏览器兼容”。

## 5. 性能基线（历史本机观测）

环境：Windows 本机、Python 3.13、本地磁盘、单次观测；用于发现数量级问题，不是严格 benchmark。旧 `test_local_scale.py` 已淘汰，以下 10k/50k 事件数据为历史观测，当前未作为门禁复测：

| 规模 | 文件 | 启动 | 首次 list | 缓存 list | 首次 session 视图 | 缓存视图 | 追加 1 事件后重算 | 初始 SSE snapshot |
|---|---|---|---|---|---|---|---|---|
| 10,000 事件 / 1 会话 | 1.8 MiB | 0.16s | 0.18s | <0.001s | 0.42s | 0.001s | 0.010s | 0.93 MiB |
| 50,000 事件 / 1 会话 | 9.1 MiB | 0.97s | 0.88s | <0.001s | 1.98s | 0.003s | 0.075s | 4.70 MiB |

结论：**snapshot 是全量历史视图，没有分页**；事件继续增长时首次连接/重连的 JSON 与重算成本线性上升，这是当前本地单用户实现的规模边界，长文本 domain 应通过压缩/工具输出落盘/按需读取控制事件与上下文规模。当前前端构建体积（2026-12-22 低风险轮后）：JS 892.55 KB（gzip 271.27 KB）、CSS 48.83 KB（gzip 10.27 KB）；无远程字体/CDN/分析脚本；未测 LCP/INP。

P6 M1 书友章节导入为独立 CLI，不改变现有 App 启动/SSE 性能；backend 自测 12.3M 字文本导入约 7.15s（含写后校验回读；未独立复测、非门禁）。章节读取不设固定字数/行数截断；单次读取上下文边界按用户要求暂不处理。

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

E2E 本地默认使用系统 Chrome；如使用 Playwright Chromium/CI 等价方式：`pnpm exec playwright install --with-deps chromium` 后 `PLAYWRIGHT_CHANNEL=chromium pnpm e2e`（Windows 本地 `--with-deps` 不适用，仅 `playwright install chromium`）。`pnpm e2e` 会启动 `e2e/fixture_server.py`（真实 `LocalRuntime`/SSE/审批 broker + 脚本化 LLM），数据目录由 config 固定为 `%TEMP%\bookfriend-e2e-data`（启动清旧、正常退出清、global teardown 兜底；硬杀最多留单固定目录，下次清），端口由 `E2E_PORT` 控制（默认 8231），失败时在 `frontend/playwright-report`、`frontend/test-results` 留下报告/轨迹（已 gitignore）。CI 的 e2e job 始终上传 report/test-results（`if: always()`）。

真实模型/浏览器验收需要本地配置 `.env`（模型能力、密钥与真实窗口/输出上限），手工运行；本项目按约定**不在自动测试/CI 中调用真实付费 API**，也不提交 `.env`、密钥或 `data/`。P4 的 smoke 方式：起本地 App（`--data-dir <temp>`）后用真实 Chrome 发一条纯聊天消息；回退路由用 `.env` 的回退端点作为唯一路由另起临时 App（不写回 `.env`），不触发真实故障切换；结果只记延迟/文本/错误数，不记录密钥；用后停服并删临时数据。证据在仓库外归档 `evidence/real-model-20261220/`。

---

## 附录 A：早期真实模型 / 真实浏览器验收（历史，非当前构建）

> **历史说明**：本附录恢复自 baseline-v8（2026-12-19 早期界面“去 AI 味”重做阶段）的验证记录，对应 **R2/F2/F3/B1/B2 及当前构建之前**的构建与旧测试套件；**不是当前验收**，也不并入当前 106/50/9 门禁。以下旧数据、日期、截图引用与观察按当时原文保留；当时的旧套件规模（684 Python / 67 Vitest / 13 E2E）、旧测试名与旧 e2e 用例（如 `e2e/sessions.spec.ts`）均已随旧套件淘汰。当前自动基线见 §1，当前真实模型状态见 §3，当前缺口见 §4。真实密钥/`.env` 未打印、未提交；以下临时脚本不进入自动测试。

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


### A.4 工具调用准备进度（方案 A）与可回退委派提示（方案 B）验证（2026-12-21）

- **方案 A 真实浏览器**：新增 `frontend/e2e/fixtures/shediao-excerpt.txt` 与 `frontend/e2e/tool-progress.spec.ts`；fixture 模型慢速流式生成 `search_text` 工具参数（约 2.2s）。Playwright Chrome 实测：发送后约 `0.43s` 出现“正在准备搜索原文”；约 `1.76s` 已显示部分摘要“郭靖得到”，此时正式 assistant 消息与正式工具卡均为 0；约 `2.67s` 结算后准备行消失并替换为工具卡“搜索正文 / search_text / 只读 / 完成”。命令：`cd frontend && pnpm exec playwright test e2e/tool-progress.spec.ts --reporter=list`（1 passed）。旧 E2E 用例已删除，当前 E2E 仅保留该条。
- **方案 B（无运行时开关，回退通过 git 历史）**：书友编排提示与 `subagent` 工具描述固定使用精简委派版本；自动测试覆盖 `tests/test_local_orchestration.py::test_brief_delegation_prompt_and_subagent_tool_are_enabled`。
- **方案 B 真实模型单轮 A/B（隔离临时数据副本，`.env` 的 MiMo，首个 `assistant/message` 后立即取消，只比较首轮委派行为）**：
  - 问题：郭靖在这本书中能够取得的成就，终究来说，谁的帮助最大？请回到原文，结合具体情节说明你的判断依据。
  - B 关闭：首个文本 `13.82s`，首个工具 live 帧 `14.91s`，首个 `assistant/message` `58.48s`；先输出计划句“这个问题需要跨章节比较多个候选人物的贡献，我先分几个方向派子代理并行查证原文。”；4 个 `subagent` 参数长度 `434/413/427/485`（共 `1759` 字符）。
  - B 开启：首个工具 live 帧 `4.85s`，首个 `assistant/message` `35.97s`；工具调用前无正文；先 `list_chapters`（`{}`）再 4 个 `subagent`，`subagent` 参数长度 `335/331/344/333`（共 `1345` 字符）。
  - 边界：单次结果，模型输出有随机性；未等待完整子代理调查，不评价最终答案质量。
- **方案 B 完整一轮试跑（真实 MiMo，隔离副本）**：试跑 1（5 个子代理）`7.51s` 首个工具 live 帧、`51.94s` 首个 `assistant/message`（参数 318/296/353/300/350，共 1617），540s 时仍有 2 路运行；试跑 2（4 个子代理）`46.9s` 首个 `assistant/message`（347/357/328/371，共 1403），600s 时仍有 2 路运行（各 30+ 次工具调用）。两次都无工具调用前计划句。判断：保留 B；完整一轮瓶颈在子代理调查深度，后续单独优化。
- **方案 B 完整质量 A/B 对比（真实 MiMo，同一问题，隔离副本，A=`9b06f57` vs B=`62c23d0`）**：问题为“江南七怪和洪七公分别给郭靖带来什么帮助、哪方更关键”。A：571.86s、`subagent` 参数 524/529、父会话 14 次调用/usage 475553、最终 3682 字、46 处行号引用覆盖 19 章；B：866.33s、参数 367/368、父会话 7 次调用/usage 143739、最终 4312 字、47 处引用覆盖 14 章；两版子代理均 2 路完成、0 工具错误，结论一致（武功成长看洪七公、成人成侠看七怪，总体倾向七怪，均标注马钰内功）。质量上未见 B 下降：B 结论先行、对比表与纠偏更好；A 独立 `read_chapter` 抽查更多、章节覆盖更广；整体持平，保留 B。单题单次非盲评；B 总耗时更长来自洪七公子代理（729.7s，输出 24124 tokens、推理 17849 tokens，单轮调用间隔 79/85/171s），A 的两个子代理为 373.3s/414.7s（推理 6581/5942 tokens），父会话本身 B 更快更省。


### A.5 方案 C：子代理摘要缓存与快照瘦身验证（2026-12-22）

- 实现：`LocalRuntime` 增加子代理摘要缓存（按 child 失效，`tool/call`/`tool/result` 等非摘要事件不失效）；列表快照 `resultText` 截断为 `SUBAGENT_RESULT_PREVIEW_CHARS=400` 预览，详情接口返回完整 `run.resultText`；`get_subagent` 复用已打开 child session 事件；前端 `subagent_event` 仅摘要相关事件触发父快照刷新。
- 自动测试：`tests/test_local_orchestration.py::test_subagent_summary_cache_preview_and_full_detail`（预览长度/省略号、详情完整、缓存命中 0 次 child open、摘要事件失效后 1 次 open）；`frontend/tests/lib/stream.test.ts` 覆盖 `subagentSummaryChanged` 的摘要/非摘要事件分类；后端全量与前端 lint/typecheck/format/E2E 回归通过。
- 实测数据：基于真实质量对比持久化数据（父会话 + 2 个子代理、子会话约 1MB/2200 事件），子代理结果文本由 `12754` 字符降为预览合计 `800` 字符；预热后连续 `get_session` 耗时 `0.05–0.15ms`，对子代理 JSONL 打开次数 `0`；完整结果通过 `GET /api/sessions/{id}/subagents/{child_id}` 仍完整可取。


### A.6 书友常规/调研模式验证（2026-12-22）

- 实现：`local/novel_mode.py`、`local/runtime.py`（metadata mode、view/list mode、regular tool_filter）、`local/server.py`（创建会话 mode 校验）、`local/novel_domain.py`（`NOVEL_REGULAR_GUIDANCE`、`NOVEL_RESEARCH_MODE_INTRO`，常规不含编排/委派指引，调研保留 B；无字数等硬限制）；前端 `Welcome` 草稿模式选择、`App` 创建会话带 mode、`ResearchActivity`/`SubagentDialog`/Inspector 子代理页签按模式隐藏、Sidebar/Topbar 模式标签。
- 自动测试：后端 `tests/test_novel_modes.py`（mode 规范化/旧数据、API 默认 regular/持久化/非法 400、prompt 与工具暴露、regular 文本+直接工具交替流程无子代理）；现有编排测试显示 `mode="research"`；前端 Vitest 模式选择器/API/sessionState/Topbar/Inspector；后端全量 `113 passed`，ruff/compileall 通过。
- 浏览器 E2E：`frontend/e2e/novel-mode.spec.ts` 真实浏览器 + fixture：首屏草稿默认常规，发送后 view.mode=regular、无 `research-activity`、刷新与模式标签保持；新对话选择调研后 `POST /api/sessions` 带 mode=research、fixture 子代理产生 `research-activity`，页面与侧栏显示调研；`tool-progress.spec.ts` 回归通过。
- 说明：旧无 mode 会话读取为 research；常规模式隐藏 subagent/job 工具，调研模式保持现有 A/B/C 行为。
