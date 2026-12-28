# 前端开发说明（`frontend/`）

`bookfriend-ai` 本地单用户 harness 的网页工作台；当前产品形态是**书友**（书架 → 单本对话，统一“边说边查”的连续阅读体验）。独立 React 19 + TypeScript + Vite 8 + Tailwind CSS 4 工程，构建产物写入 `src/bookfriend/local/web/` 并由 FastAPI 托管；运行时不依赖 Node、CDN、远程字体或旧 `bookfriend-web` 代码。产品/API 边界见根 [README](../README.md) 和 [docs/architecture.md](../docs/architecture.md)，数字策略见 [docs/harness-standards.md](../docs/harness-standards.md)，测试/构建规模与最近结果见 [docs/verification.md](../docs/verification.md)。

## 快速开始

要求 Node >= 22.12、pnpm 11（`packageManager` 锁定 `pnpm@11.28.5`）。后端按根 README 安装并配置 `.env`。

```bash
cd frontend
pnpm install

# 终端 A：本地后端（默认 http://127.0.0.1:8000）
cd .. && bookfriend --host 127.0.0.1 --port 8000

# 终端 B：Vite 开发服务器（http://127.0.0.1:5173，/api 代理到后端）
cd frontend && pnpm dev
# 后端不在 8000：HARNESS_DEV_TARGET=http://127.0.0.1:8010 pnpm dev
```

交付形态始终是 `pnpm build` 生成的静态资源（`tsc --noEmit && vite build` → `../src/bookfriend/local/web/`）。**不要手改 `src/bookfriend/local/web/`**；改前端后必须重新构建并保持产物与源码同步（CI 会 `git diff --exit-code` 检查）。

常用检查：

```bash
pnpm lint         # ESLint 9 + react-hooks + jsx-a11y，--max-warnings=0；含 no-restricted-imports 分层守卫
pnpm typecheck    # tsc --noEmit（strict + noUncheckedIndexedAccess）
pnpm test         # Vitest + jsdom + Testing Library（frontend/tests/）
pnpm test:coverage # 同上 + @vitest/coverage-v8（text/text-summary；无阈值；不写覆盖率文件）
pnpm format:check # Prettier + tailwindcss 插件
pnpm build        # 类型检查 -> 构建到 ../src/bookfriend/local/web/
pnpm e2e          # Playwright（frontend/e2e/；默认系统 Chrome）
```

`PLAYWRIGHT_BROWSER=firefox|webkit|chromium|chrome` 可切浏览器；CI 使用 `PLAYWRIGHT_CHANNEL=chromium` 与 Playwright Chromium。自动测试不调用真实付费 LLM、不访问外网。

## 工程结构

```text
frontend/
├─ index.html                 # 唯一入口；data-theme 首屏前引导脚本仅读固定 localStorage key
├─ vite.config.ts             # base=/static/；outDir=../src/bookfriend/local/web；dev 代理 /api；Vitest 配置
├─ playwright.config.ts       # E2E：单 worker、fixture_server.py 生命周期、报告/失败轨迹
├─ eslint.config.js           # TS/React Hooks/JSX a11y/Prettier；通用层禁止 import novel
├─ src/
│  ├─ main.tsx                # QueryClient + ErrorBoundary + ToastProvider + App
│  ├─ App.tsx                 # 薄入口：?memory=1 → <MemoryAdminApp />，否则 <NovelApp />
│  ├─ api/
│  │  ├─ types.ts             # 通用 DTO（不要求 bookId/mode；可选 agentKind/memoryScope、MemoryStatusPayload）与 SSE 帧类型
│  │  ├─ client.ts            # 共享 apiRequest/fetch 核心、ApiError 归一、全部通用端点（含 api.memoryStatus）
│  │  └─ novel.ts             # 书友类型与 API（复用 apiRequest；上传/书籍/规则）
│  ├─ features/
│  │  ├─ novel/               # 书友产品壳：NovelApp、novelConfig、novelUtils、NovelCitation、
│  │  │                       # BookshelfPage、NovelUploadDialog、useNovelImport、NovelRulesDialog
│  │  ├─ memoryAdmin/         # 记忆管理员独立工作区：MemoryAdminApp、memoryAdminConfig、approvalPreview
│  │  ├─ workspace/           # 通用壳：Workspace + BootScreen；不 import novel，不硬编码书友文案
│  │  ├─ thread/              # useThread、stream、threadReducer、Thread、StreamingMessage、MessageItem、
│  │  │                       # InterruptedDraft、Composer、PendingInputsBar、Welcome、useStickToBottom、sessionExport
│  │  ├─ sessions/            # Sidebar（含 MobileSidebar）、Topbar（由 props 配置标签/操作）
│  │  └─ runtime/             # Inspector（通用 showSubagents/subagentsEnabled）、SubagentDialog、ContextUsage、ModelSelect
│  ├─ components/
│  │  ├─ ErrorBoundary.tsx    # 应用级错误兜底与重新加载
│  │  ├─ ui/                  # Radix 原语与通用 UI：Button/Badge/Dialog/AlertDialog(ConfirmDialog)/
│  │  │                       # DropdownMenu/Tabs/Tooltip/Toast/Spinner/CopyButton/IconButton
│  │  ├─ markdown/            # Markdown、CodeBlock、ReasoningBlock、CitationLink、CitationContext（安全渲染）
│  │  └─ tool/                # ToolCard、ToolViews（diff/read/search/terminal/web/generic）、ApprovalTray、SideEffectBadges
│  ├─ hooks/                  # useDraft、useTheme、useMediaQuery 等
│  ├─ lib/                    # 纯工具（feature 无关）：constants、sessionState、threadView、messages、labels、
│  │                          # format、storage、clipboard、json、cn、citations、download、errorGuidance、markdown、toolPresentation
│  └─ styles/index.css        # Tailwind 4、token/双主题、组件/Markdown/工具/响应式样式
├─ tests/                     # Vitest 测试 + setup/support（factories/fixtures/app harness）
└─ e2e/                       # Playwright：spec + helpers.ts + fixture_server.py + global-teardown.ts + fixtures/
```

分层约束（ESLint `no-restricted-imports` 拦截含相对/别名路径）：`components/`、`hooks/`、`lib/`、`features/{thread,sessions,runtime,workspace}/`、`api/{client,types}.ts` 不得 import `api/novel`、`features/novel` 或任何 novel 模块（含 `**/novel`）；novel 专用辅助函数放 `features/novel/`。`api/` 只做 HTTP/类型与错误归一；视图组件不直接 `fetch`。React Query 管 `health`/`sessions`/`novel-books`/章节标题与引用原文（按范围 5 分钟缓存）/子代理详情；线程状态由 `useThread` 单一控制器拥有；`threadReducer`、`stream`、`sessionState`、`threadView` 为纯函数。`Inspector` 只读 props；仅 `SubagentDialog` 在模态打开时用 `useQuery(["subagent", …])` 拉取只读快照。

## 书友产品壳（`features/novel/`）

- **路由**（`NovelApp.tsx`）：启动并行加载 `health`、`sessions`、`novel-books`；无路由参数时渲染 `BookshelfPage`。`?book=<id>` 打开该书及最近会话（无会话则草稿）。裸 `#<sessionId>`：有 `bookId` 且书存在 → 自动定位书并写入 `?book`；无 `bookId` 或关联书已移除 → 作为“旧会话”只读打开；未知会话 toast“未找到该会话”并安全回退。`hashchange` 监听浏览器前进/后退/手工修改；URL 用 `history.replaceState` 写入。
- **旧会话只读**：书架“旧会话”分组列出无 `bookId`/关联书不存在的会话；可打开只读视图（禁用 Composer、隐藏审批/恢复输入、无子代理页签）并可删除。不删会话本身。
- **书架/上传/规则**（`BookshelfPage`、`NovelUploadDialog`、`useNovelImport`、`NovelRulesDialog`）：上传 `.txt`（≤32 MiB）→ 若 `422 NEEDS_CHAPTER_FORMAT` 进入第二步“需要第一章标题写法”样例输入（成功才学习规则、入库、刷新书架）；规则弹窗展示内置规则与用户规则（仅用户规则可移除，失败保留并提示）；行尾「小说操作」可移除小说（确认弹窗；成功先自动剔除缓存行再刷新，刷新失败不复活旧行；不删会话）；书架有 skip link 与焦点迁移。`listNovelBooks()` 返回 `{books, errors}`（缺失/非数组 errors→`[]`，无效 book/issue 项丢弃）；`errors` 非空时书架顶部显示 `role="status"` 非阻塞警告（标题/数量 + 每条后端消毒后的 `message`，不展示路径/堆栈/JSON；errors 为空不渲染），全部坏书时仍保留警告、空状态与上传入口，合法书可正常打开/移除。
- **会话列表坏数据与模型选择告警（非阻塞、显式可见）**：`GET /api/sessions` 返回 `{sessions, errors}`；`api.listSessions` 返回 `SessionsPayload = {sessions: SessionSummary[], errors: SessionListIssue[]}`（`SessionListIssue = {id, code, message}`；`errors` 缺失/非数组归一为 `[]`，非对象或 `message` 非字符串/trim 后为空白（保留原 `message` 文本）的项丢弃，`id/code` 非字符串归一为 `""`；`sessions` 缺失/非数组归一为 `[]`）。`NovelApp` 从 `sessionsQuery.data` 同时派生 `sessions` 与 `sessionErrors`；`sessionErrors` 非空时在书架（`BookshelfPage` 新增可选 prop `sessionErrors`，紧邻坏书警告）和书内工作区（`Workspace` 新增可选 prop `sessionErrors`，渲染在线程上方）显示共享的非阻塞警告条组件（`role="status"`，`aria-label` 含数量，如“部分会话无法显示（N 个）”，只渲染消毒后的 `message` 与 `code`，不显示文件路径/堆栈）。另外 `health.modelSelectionWarning`（`{code,message}|null|undefined`）非空时，`NovelApp` 弹一次去重 warning toast（告知已回退默认模型、可在模型选择器重选），`Workspace` 直接读取现有 `health` prop 在线程上方显示 `role="status"` 警告条；用户成功 `PUT /api/model` 后 health 返回 `modelSelectionWarning=null` 自动消除。
- **对话体验**：进入书后复用通用 `Workspace` 壳，统一为“边说边查、持续反馈”的单一阅读体验，不再提供常规/调研模式选择；新建会话只写入 `metadata:{bookId}`。书友会话固定 `subagentsEnabled=false`/`showSubagents=false`，隐藏子代理/任务工具与子代理页签（通用 harness 仍保留 subagent 能力与通用 UI 组件，但暂不接入书友 Agent）。`NovelApp` 通过 props 向通用壳提供欢迎文案、工具准备标题与建议（`novelConfig.ts`）。
- **首条消息与导航守卫**：首次发送才 `POST /api/sessions`（懒创建，草稿保存在 `local-harness:draft:novel-new:<bookId>`）。创建成功后立即以客户端 `messageId` `POST /messages`（不等待 SSE `live`/snapshot，也没有 3s 回退定时器）；SSE 连接独立建立，连接后的 snapshot/刷新补齐状态。`navigationEpochRef` 在离开/返回书架/切换会话时递增：创建中导航离开不劫持新导航、不发送，文本写回目标会话草稿（若原草稿仍是刚发文本才清空）；发送失败同样恢复原草稿并显示错误 toast。
- **模型切换**：输入框底部 `ModelSelect`（参考 dsh composer 模型 seat / opencode 可搜索模型列表）展示当前模型并打开按供应商分组的菜单（路由 >3 时搜索，当前项选中标记，运行中/切换中禁用）；点击调用 `api.selectModel` 后更新 `["health"]` 并 toast，失败显示错误码/可重试/HTTP 状态与操作建议。Inspector「模型与路由」只读展示路由与能力，不再作为切换入口。
- **上下文用量入口**：输入框底部模型选择旁显示紧凑环形进度与百分比（`features/runtime/ContextUsage.tsx`，`Composer` 的 `contextControl` 插槽）；点击/键盘打开「上下文容量」Popover，显示已用 / 窗口与百分比、带自动压缩阈值刻度的进度条，以及自动压缩/压缩阈值/保留预算/摘要上限；不重复消息/工具分类明细，完整诊断仍在 Inspector「上下文与压缩」。达到阈值/超过窗口时切换 warning/danger 语义色；上下文数据未就绪时不显示。
- **导出与错误指引**：顶栏更多菜单提供「导出会话 Markdown / JSON」，由 `features/thread/sessionExport.ts` 按 `nextBefore` 游标加载全部历史（去重合并 presentations，最多 10000 页），Markdown 复用 `projectThreadMessages` 过滤全部 9 种内部来源消息（含 `tool-jobs`）并输出用户/助手消息、工具摘要、思考过程 `<details>`、中断草稿与可读引用（`NovelApp` 注入章标题+行号标签，失败/旧会话回退 `第 N 节 · 第 X–Y 行`），文件通过 `lib/download.ts` 本地下载；不修改会话。工具状态中 `APPROVAL_REJECTED`（共享 `lib/toolPresentation.ts::isApprovalRejected`）显示“已拒绝”，普通工具错误仍“失败”；原始 JSON 导出保留完整协议字段（含内部错误码）。所有错误详情统一走 `lib/errorGuidance.ts`（错误码/可重试/HTTP 状态/具体处理建议，如 `.env` 模型键、上传上限、恢复输入、审批失效、`AGENT_BUSY` 的等待/停止后再试）。

## 记忆管理员工作区（`features/memoryAdmin/`，独立于书友对话系统的 AI Agent）

- **路由与入口**：`App.tsx` 读取 `?memory=1` 渲染独立的 `MemoryAdminApp`（不渲染 `NovelApp`）；书架头部“记忆”按钮跳转 `/?memory=1`。`NovelApp` 的会话列表/书内会话/旧会话/深链与 hash 恢复全部过滤 `agentKind="memory_admin"` 的管理员会话，管理员会话只在记忆管理员工作区展示（侧栏/落地页“记忆对话”列表）。
- **显式不可用状态**：工作区查询 `GET /api/memory/status`；`enabled=false` 显示“记忆系统未启用”阻断屏，状态请求失败显示“记忆状态读取失败”+重试按钮；均提供返回书架与主题切换，不渲染会话列表/输入框、不创建会话、不伪装可用。
- **落地页与工作区**：未选会话时显示标题“记忆管理员”、说明与“管理范围”选择（跨书通用或每本已导入书），主按钮“开始新的记忆对话”按选择创建 `metadata:{agentKind:"memory_admin"}` 或 `{agentKind:"memory_admin", bookId}` 会话；下方列出已有管理员会话。进入会话后复用 `Workspace`（`brandTitle="记忆管理员"`、侧栏仅管理员会话、输入区上方显示 `data-testid="memory-admin-scope"` 的当前范围），工具准备态使用 `MEMORY_ADMIN_TOOL_LABELS`（9 个白名单工具的中文标签），欢迎文案明确“独立于书友对话、只处理记忆与对话证据、不读原著正文”。不提供 wiki 编辑表单或直接改库入口。
- **写操作审批预览**：`ApprovalTray` 对 5 个管理写工具（`update_memory_page`/`merge_memory_pages`/`retire_memory_page`/`restore_memory_page`/`revert_memory_page`）渲染中文结构化预览（`data-testid="memory-approval-preview"`：标题、记忆页/版本、新字段、原因、影响提示），原始 JSON 收进默认折叠的“调用参数”`details.approval-args`；`.approval-tool` 显示中文标题、`.tool-name` 显示原始工具名。`save_note`/`save_memory` 等非管理工具保持原有审批展示不变。
- **边界**：管理对话与书友会话共用本地 JSONL 会话存储/SSE/审批基础设施（不写 PostgreSQL、不被 B 摄入、不进入书友 `search_conversation`）；所有写入必须经本地审批，拒绝/取消零改动；遗忘只做可恢复遗忘；契约与后端语义见 [docs/memory-admin-architecture.md](../docs/memory-admin-architecture.md)。

## 线程控制器与 SSE 协议（`features/thread/`）

- `useThread(sessionId)`：先 `GET /api/sessions/{id}` 得初始视图（含尾部消息窗口、`messagesTotal`、`hasEarlierMessages`、`nextBefore`、`messageWindow`、消息 `anchorSeq`），再打开 `EventSource /api/sessions/{id}/events`（`snapshot` 也可触发切换 live）。`loadEarlier()` 调用 `GET /api/sessions/{id}/messages?before=` 取更早一页并合并；`stream.ts` 解析并过滤帧类型：`snapshot`、`live`、`event`、`status`、`approval`、`approval_resolved`、`job_event`、`subagent_event`、`error`、`warning`、`closed`（`parseStreamMessage` 对非法 JSON 或未知 `type` 返回 `null`）。**异常帧不得静默丢弃**：`onmessage` 收到 `null` 解析结果时，必须弹出消毒后的 warning toast（`dedupeKey` 去抖防刷屏）并调用既有 `scheduleRefresh()` 从 `GET /api/sessions/{id}` 重新同步权威状态（复用串行/epoch 守卫，不因此关闭或重连 EventSource，避免重连风暴）。`loadEarlier()` 收到响应 `cursorStale === true` 时，不把空页当作“没有更早历史”：重新拉取 `GET /api/sessions/{id}` 并以 `snapshot` 重置到最新服务端窗口（替换可能含 shadow 旧页的本地列表、重置分页游标与 `loadingEarlier=false`），弹安静 info toast（`dedupeKey` 去重）告知“会话历史已压缩更新，已同步最新窗口”，返回 `true`；`cursorStale` 为假时保持原有 `earlier` 合并语义。
- 帧效果：`live` 增量交给 reducer（`kind:"text"` 累积 `liveText`、`kind:"reasoning"` 累积 `liveReasoning`、`kind:"tool"` 更新 `liveTools`）；持久化事件（`REFRESH_EVENT_TYPES`，含 `agent/inbox/spliced` 以刷新 queued/pendingInputs，以及 `llm/fallback`）合流 60ms 后触发一次 `GET` 刷新（`performRefresh` 串行/合并，切换会话用 epoch 丢弃过期响应）；`subagent_event` 仅在摘要相关事件（`session`、`subagent/start|end`、`assistant/message`、`turn/end`）时刷新父快照；`status`/`approval`/`approval_resolved`/`job_event` 按各自防抖刷新并失效 `sessions` 查询。断线重连退避 `1s → 8s`；`SSE_OVERFLOW` 转 warning toast 并 250ms 重连；`closed` 停止并显示“连接已关闭/重新连接”；`error`/`warning` 显示 toast（approval `409 APPROVAL_NOT_PENDING` 自动收敛本地 pending 并提示“审批已失效”）。
- **双水位与分页 reducer**（`threadReducer.ts`）：状态 `{view, liveText, liveReasoning, liveTools, loading, loadError, streamSeq, viewSeq, loadingEarlier, earlierHasMore, earlierBefore, earlierVersion}`。`initial`/`snapshot` 用 snapshot 重置 live 缓冲并重置分页元数据；带 `seq` 的帧若 `seq <= streamSeq` 丢弃；`refresh` 结果若 `streamSeq < viewSeq` 丢弃，若领先于本地 `streamSeq` 则采纳其 `liveText` 并抬升两水位，若本地帧领先则保留本地 `status/busy/pendingApprovals` 与 live 文本、其余字段采纳并推进 `viewSeq`；有 `anchorSeq` 时 `refresh` 保留已加载旧页、按 `messagesTotal`/新尾部首锚点填补间隙并在 compaction 使旧前缀失效时丢弃旧页；`earlier_start`/`earlier`/`earlier_error` 以锚点去重前插旧页、合并 presentations 并更新游标/`earlierVersion`；`status` 非 running 清理 live；`liveTools` 按 `index` 合并，`presentations` 已含同 `callId`、非 running 或 `clear` 时清理。
- **写入动作**：写入操作使用独立 busy 状态（approval/cancel/resume/compact/retry/job），加载更早消息使用 `loadingEarlier`；`409 APPROVAL_NOT_PENDING` 视为陈旧并刷新；写失败 toast + 刷新。`Approve` 调 `POST .../approvals/{id}`；`resume` 返回 `resumed:false` 时 info 提示；`compact` 成功 toast；kill job 成功 toast。 发送时生成客户端 `messageId` 并立即追加本地乐观用户气泡（真实 `user/message` 落盘后按 id 去重，失败/放弃时撤回；服务端 `pendingInputs` 与 `agent/inbox/spliced` 刷新使排队/停止后待恢复消息保持可见并可 resume）；失败回合在对话末尾显示 `lastTurnError` 持久提示条；**跨模型回退显式可见（禁止静默换模型）**：后端把跨路由切换与熔断跳路由落为持久化事件 `llm/fallback`（非 surface、不产生消息气泡），SSE 经 `event` 帧下发并在 `SessionView.lastFallback`（`{kind,fromProvider,fromModel,toProvider,toModel,code,turn,step}`，新 `turn/start` 清空、回合结束保留至下轮开始）中暴露；`useThread` 在 `case "event"` 收到 `llm/fallback` 时**立即**弹 warning toast（标题明确“已切换备用模型”或“模型线路熔断跳过”；`switch` 内容含来源与目标模型标识，`circuit-skip` 内容含被跳过来源标识、有下一候选时含目标标识、无后续候选时明确“已跳过该线路”；按事件 `seq` 作 `dedupeKey` 去重），且 `eventEffects("llm/fallback").refresh === true` 触发 60ms 合流刷新；`Thread` 在 `view.lastFallback` 非空时于消息尾部（`retryState` 进度条之前）渲染 `role="status"` 安静警告条（`border-warning/30 bg-warning-soft`、辅助字号 ≥12px；`switch` 标题“本次回复已切换备用模型”、文案含 from/to `provider/model` 标识与 `code`；`circuit-skip` 标题“模型线路熔断跳过”、文案含被跳过 `from` 的 `provider/model` 标识与 `code`，`toModel` 非空时说明“继续尝试”下一候选目标、为空时明确“已无后续候选线路”）。`CONTENT_REFUSED` 由后端自动在当前模型重试 2 次（视图 `retryState` 驱动“模型拒绝回答，正在进行第 N 次重试”进度条），2 次仍失败时提示“建议切换模型”并显示“重试”按钮，手动点击 `useThread.retryTurn` → `POST .../retry` 再开启最多 2 次重试周期；重试均复用原用户消息、不新增可见用户气泡。Markdown 渲染前由 `lib/markdown.ts` 修复“中文标点后的 `**加粗**` 紧跟中文”导致的原始星号泄漏（代码块/行内代码不改）。
- **首条消息/草稿/恢复**：`useDraft` 按会话 key 持久化草稿；`Composer` 最大高度 220px，`Enter` 发送、`Shift+Enter` 换行、`Ctrl/Cmd+Enter` 强制发送、IME 组合输入（`isComposing`/`keyCode 229`）不提交，触屏（`pointer:coarse`）Enter 换行；禁用原因由 `lib/sessionState.ts` 计算（模型未配置、加载/失败、连接非 live、发送中、只读等）。`needsResume` 时 `PendingInputsBar` 显示待恢复输入与显式“恢复执行”，不自动 resume；运行中发送进入队列并提示“排队发送/已排队 N 条”。`interrupted` 消息与 `interruptedDraft` 统一标为“已中断的回复（未完成）”。
- **长历史与滚动**：服务端默认返回尾部 `HARNESS_SESSION_MESSAGE_WINDOW=200` 条窗口；`MESSAGE_WINDOW = 200` 同时用于本地渲染窗口——已加载消息多于窗口时先本地展开，否则通过 `loadEarlier()` 按游标加载更早页，保持滚动锚点；`useStickToBottom` 以 `historyVersion` 区分旧页前插（不记为“新消息”）与新尾部消息。用户上翻超过 96px 取消贴底，新内容累计“有新消息 · N”/“回到底部”按钮；发送/切换会话/显式回到底部重新贴底。取消贴底后只在读者实际向下滚到近底才重新贴底，流式内容结算/高度收缩不会重新吸附。
- **思考过程**：流式期无 `liveText` 时 `ReasoningBlock` 自动展开（可手动收起，后续 reasoning 不重开）；`liveText` 出现即自动折叠到回答期（可手动开合）；最终消息的 reasoning 块默认折叠。重连/刷新不重放实时 reasoning（最终消息保留完整折叠块）；折叠内容不挂载。
- **工具调用行**：`ToolCard` 采用参考 dsh 的安静无边框单行 disclosure（状态图标 + 标题 + 参数摘要 + 非被动副作用提示），不再使用整块外框；仅审批/真实错误自动展开，完成后以 `grid-template-rows` 过渡折叠；详情首次展开才挂载，折叠后保留挂载以平滑收起（`aria-expanded`/`aria-controls`、`inert` 隐藏）。`APPROVAL_REJECTED` 是用户拒绝的正常决定：与 aborted 共用安静样式，默认折叠、`data-status="rejected"`/`tool-rejected`（非 `tool-error`/danger），状态“已拒绝”，展开仅显示“已拒绝本次工具调用，未执行。”，不展示失败区、内部码或英文错误；普通 `TOOL_ERROR`/`INVALID_ARGS`/`APPROVAL_UNAVAILABLE`/`TIMEOUT` 仍自动展开失败详情并保留 code/message；已停止（`TOOL_ABORTED`/cancelled）仍为安静“已停止”。
- **引用悬浮**：正文中的 `[显示文本](cite:章序号:行号[-结束行])` 由通用 `Markdown` 白名单识别并通过 `CitationLink`/`CitationContext` 渲染；书友层 `NovelCitationProvider` 懒加载并缓存章节列表，`NovelCitation` 在 hover/键盘聚焦/点击/Enter/Space 时用 Radix Popover（`Anchor`）显示《书名》、章节标题、行号或行范围；长引用使用可参与行内排版的 `span[role=button]`，可拖选原文、不把后随标点挤到下一行，拖选期间不误弹卡（小标记仍为紧凑按钮）；模型输出数字占位标签（如 `（[40:239](cite:40:239)）`）时归一为紧凑 marker 并去掉外层括号，复制/导出同步去掉占位数字；来源卡展开时才通过 `readNovelChapter(bookId, seq, {startLine,endLine})` 懒加载对应原文并显示在书名/章节/行号下方（多行保留换行、去除首尾空白、超长 `max-h-48` 可滚动，加载失败显示提示；React Query 按范围缓存 5 分钟，未展开的引用不创建查询）；无效/缺失章节降级为“引用出处无法定位”。`MessageItem`/`InterruptedDraft` 的复制先经 `stripCitationLinks` 去掉 marker；旧消息的纯文本括号引用保持原样。

## 界面基调与设计系统（去 AI 味）

界面是安静、中性的本地工具，不是营销页或“AI 产品”。已移除/禁止重新引入：hero 营销首屏、口号、功能卡/运行环境卡、金色 CTA、渐变/光晕/网格背景、玻璃态、徽章泛滥、常驻“空闲/事件数/安全口号”等遥测。状态只在动态或异常时出现（生成中/等待审批/待恢复/压缩中/模型未配置/断线/排队）；上下文占用保留输入框底部的紧凑环形 + 百分比入口，不常驻消息/工具分类明细。

- **配色 token**（`src/styles/index.css`，Tailwind 4 `@theme inline`）：深色默认 canvas `#111213`/surface `#18191b`，浅色 canvas `#fafaf9`/surface `#ffffff`；单一低饱和蓝强调（深 `#7aa2f7` / 浅 `#2f66d0`）仅用于焦点、链接、进度；`success/warning/danger/info` 只表达语义；主操作使用单色反相；禁止渐变/发光/金色 CTA。代码块在两种主题保持深色底。
- **字体/层级**：系统 CJK/UI 栈与等宽栈，无远程字体；正文 14–14.5px，辅助字号 **不低于 12px**；消息列最大 760px、侧栏 280px、Inspector 360px；4px 栅格、细线分隔 + 平面定义列表，阴影只用于弹层/审批托盘/toast；圆角 6–12px。
- **图标**：`lucide-react` 单色线性图标，只用于有功能含义的操作/状态；纯图标按钮必须有 `aria-label` 与 tooltip；不用 `Sparkles`/`Brain` 等装饰性“AI”图标。
- **文案**：功能名词 + 动词，直接描述动作/结果；副作用只写纯文本 `非只读 · 幂等`（`SideEffectBadges`/`labels.ts`），不用多色胶囊。
- **布局**：`100dvh` + safe-area；断点 1024px（侧栏抽屉）与 1280px（Inspector 常驻/右侧抽屉）；移动端 390×844 无横向溢出；触控目标 40–44px。

## 安全模型

- **Markdown**：`react-markdown` + `remark-gfm` + `rehype-highlight`（仅语法着色）；**不启用 `rehype-raw`**，`skipHtml` 丢弃 HTML；不解析原始 HTML。
- **URL 白名单**（`Markdown.tsx` 的 `urlTransform`/`safeUrl`）：仅 `http:`、`https:`、`mailto:`、`tel:`、`#` 片段，以及严格匹配 `cite:<seq>:<line>[-<end>]` 的受控引用协议；`cite:` 只交给引用组件解析/展示，不产生导航；`javascript:`/`data:` 等链接渲染为纯文本；允许的外链统一 `target="_blank" rel="noopener noreferrer"`。
- **远程图片不自动加载**：Markdown/工具视图中的图片只渲染为“图片：alt”链接 chip；工具视图 `safeExternalUrl` 仅允许 `http(s)://`。
- **无 `dangerouslySetInnerHTML`、`eval`、`document.write`、`innerHTML` 或动态 HTML 拼接**；工具参数/结果/错误用 `<pre>` 文本节点渲染；`index.html` 唯一内联脚本仅读取固定 `localStorage` 主题 key。
- **无远程字体/CDN/分析/遥测**；只访问同源 `/api` 与 `/static`；FastAPI 侧 Host/Origin/`Sec-Fetch-Site`/body 限制同样覆盖静态资源。
- 回归：`tests/components/Markdown.test.tsx`、`tests/components/tool/ToolViews.test.tsx`、`tests/api/novel.test.ts`、`test_local_security.py`、`test_local_web_ui.py`。

## 可访问性

- 地标：`aside` 侧栏、`header.topbar`、`main#conversation-region` / `main#bookshelf-main`、`nav[aria-label="会话列表"]`、`role="log"` 消息区；对话与书架首元素为 skip link（“跳到对话内容/跳到书架内容”，不改 hash）。
- 键盘：`Ctrl/Cmd+K` 聚焦会话搜索（Esc 清空；移动端打开唯一搜索）；`Composer` IME 安全 Enter；Radix 对话框/AlertDialog/DropdownMenu/Tabs 提供焦点陷阱、Escape、方向键与焦点恢复；所有交互可 Tab 到达，`focus-visible` 清晰。
- 语义：动态状态（待恢复/等待审批/生成中/后台运行/压缩中/模型未配置/断线）使用 `role="status"`/live 区域，空闲不渲染常驻 live；审批区有 sr-only 计数播报；上下文进度条 `role="progressbar"` + `aria-valuenow`；输入区上下文入口按钮有包含百分比与已用/窗口的 `aria-label`，Popover 以 `aria-label="上下文容量"` 暴露为对话框；ToolCard/ReasoningBlock/路由按钮使用 `aria-expanded`/`aria-controls`/`aria-pressed`。
- 对比度：两套主题按 WCAG AA 验证；状态不依赖颜色单独表达；`prefers-reduced-motion` 关闭脉冲/旋转/过渡。
- E2E axe：`@axe-core/playwright` 扫 `wcag2a` + `wcag2aa`，要求 serious/critical = 0；覆盖 `quality.spec.ts`（含浅深主题/移动端/Inspector/审批/长标题等）、`shell.spec.ts`（书架/欢迎/移除确认框/旧会话只读）、`novel-reading.spec.ts`（单一阅读体验/无模式切换/刷新持久化）。最近一次完整记录以系统 Chrome 通过；Firefox/WebKit 结果为历史记录（见 `docs/verification.md`）；真实移动设备、更多视口与 `prefers-color-scheme` 初始浅色未逐项覆盖。扫描次数与最近结果见 `docs/verification.md`。

## 测试策略

- **Vitest**（`frontend/tests/`，`*.test.{ts,tsx}` 测试文件 + `setup.ts` + `support/{app.tsx,factories.ts,fixtures.ts}`）：流协议/事件效果、reducer 双水位/迟到帧/审批/live reasoning/live tools、历史分页合并/刷新保留旧页/compaction 重置/`loadEarlier` 成功与失败/重试（`threadPagingReducer.test.ts`、`ThreadPaging.test.tsx`）、SSE `SSE_OVERFLOW`/`closed`/`onerror` 重连与恢复（`ThreadConnection.test.tsx`）、API 共享核心与错误归一（含模型切换、novel 413/422/网络/abort/prompt）、`errorGuidance` 的 `AGENT_BUSY` 与错误详情、`features/novel/novelUtils` 校验/标题/格式化/URL、`messageWindow`/`visibleInterruptedDraft`、会话状态/禁用原因矩阵、Markdown 安全、ToolViews/ToolCard（审批拒绝安静态与普通错误对照）、审批区、Composer、Sidebar/Topbar/Inspector/Thread、AppFlows（首条消息立即发送、导航清理、草稿保护、乐观消息按 id 去重、inbox/spliced 刷新排队条、停止/恢复保持待恢复消息等）、`WorkspaceExport.test.tsx`（导出历史/下载失败 toast、busy 复位与重试）、`NovelImport`（上传/兜底/规则/移除小说/旧会话/书架）、`NovelApp`（路由/深链/旧会话只读/删除/旧会话分组/书库失败深链/坏书 errors 警告/单一阅读欢迎/导航 epoch/模型切换 + 管理员会话不出现在书架/旧会话/侧栏及 hash 不恢复）、`NovelCitation`（章节/原文失败、空结果与重试）、`NovelMemoryToolLabels`（4 个记忆工具准备态中文标签映射 + `StreamingMessage` 渲染不回落“正在准备调用”）、`MemoryAdminApp`（未启用/状态失败阻断与重试、落地页范围选择、user/book 会话 metadata 与范围提示、已有管理员会话打开、创建失败 toast）、`MemoryAdminApprovalPreview`（5 个管理写工具中文结构化预览/原始参数折叠/允许拒绝回调 + `save_note`/`save_memory` 回归）、`MemoryAdminToolLabels`（9 个管理员白名单工具准备态中文标签映射与渲染）。
- **Playwright E2E**（`frontend/e2e/`，`*.spec.ts`）：`integrity.spec.ts`（坏书目录→书架非阻塞警告且不影响正常书/上传；`tool-jobs` 通知经真实后端事件流注入后不进入线程/Markdown 导出）、`interaction.spec.ts`（审批允许/拒绝安静态+续答、慢流中断保留并续聊、发送失败保留草稿重试+思考过程展开/折叠）、`memory-admin.spec.ts`（`/?memory=1` 落地页范围选择→创建书内管理员会话→只读 `list_memory_pages` 工具卡与回复；`update_memory_page` 中文审批预览→允许→工具卡与回复→返回书架验证管理员会话不出现在旧会话、服务端存在 `agentKind/memoryScope`）、`memory-tools.spec.ts`（`search_wiki` 准备态中文标题/只读免审批/结果卡与记忆文本；`save_memory` 本地审批卡片/允许一次/写入结果卡与后续回复）、`novel-reading.spec.ts`（单一阅读体验、无模式切换、刷新持久化）、`quality.spec.ts`（浅深主题、长标题、移动端、界面基调、模型路由切换、多处 axe）、`shell.spec.ts`（自定义格式学习/复用/规则移除/移除小说确认框 axe/旧会话只读/有书深链/移动端）、`tool-progress.spec.ts`（工具参数生成中准备行→正式工具卡）。
- **fixture**（`e2e/fixture_server.py`）：真实 FastAPI + `LocalRuntime` + SSE + `build_novel_feature`（共享 `NovelLibrary`）+ 脚本化 `FixtureAdapter`（providers `fixture`/`fixture-alt`）与 `save_note` 非只读 fixture 工具；真实书友工具集共 8 个（原著只读 `list_books/list_chapters/read_chapter/search_text`、记忆只读 `read_wiki_page/search_conversation/search_wiki`、显式写入 `save_memory` 非只读需审批）。E2E 另以 fixture-only `_FakeMemoryService`（固定 `mem_fixture_001` 页、`search_wiki` 固定 2 条命中、`explicit_save` 返回 explicit 页、7 个管理员 `admin_*` 方法，不依赖 PG/ONNX）和 `build_runtime` 内 memory box 注入启用记忆工具，触发词 `请检索长期记忆`/`请记住我的偏好`/`请看看你记得我什么`/`请改掉那条偏好` 分别驱动 `search_wiki`（慢速参数分片）/`save_memory`/`list_memory_pages`/`update_memory_page`（慢速参数分片）脚本分支（不改生产代码）。触发词还覆盖 Markdown/思考过程/慢流取消/慢速 `search_text` 参数/审批（`TOOL_TRIGGER`）等；`FailFirstSend` 包装首个含“请模拟发送失败”的 `POST .../messages` 返回 500 信封；`install_test_hooks` 仅注册 test-only 路由 `POST /__e2e/sessions/{id}/tool-jobs-notice`（经真实 `Session.append("user/message")` 写入 `tool-jobs` notice，供完整性 E2E 验证隐藏；不进生产 app）。`integrity.spec.ts` 在 `E2E_DATA_DIR/novel/library/bad-e2e-book/book.json` 写入坏书并在 `finally` 清理。`playwright.config.ts` 单 worker、`retries` CI=1、45s 超时、`E2E_PORT` 默认 8231、`reuseExistingServer:false`、固定 `E2E_DATA_DIR`（默认 `%TEMP%\bookfriend-e2e-data`，basename 以 `bookfriend-e2e-` 开头时启动前清旧/正常退出/global-teardown 兜底清理；不写仓库/`.env`/`data/`）。注意 fixture 的 `save_note` 是通用 harness 验收工具；`save_memory` 走真实书友工具定义与审批边界，管理员工具走真实 `memory_admin` DomainPack 工具但服务端仅注入固定假数据。

当前测试数/运行时间/构建产物大小只在 [docs/verification.md](../docs/verification.md) 记录。新增用例后请更新该快照；不要在其他文档重复硬编码计数。

## 构建、产物与 Tailwind 扫描

- Vite 生产 `base=/static/`，开发 `base=/`；`outDir=../src/bookfriend/local/web`、`emptyOutDir:true`、`assetsDir:"assets"`、`sourcemap:false`、`chunkSizeWarningLimit:1000`（单包目前接近/小于 1MB，本地回环可接受；继续增重再拆分）。产物：`index.html`（引用 `/static/assets/index-<hash>.js|css` 与 `/static/favicon.svg`）、`favicon.svg`、`assets/index-<hash>.js|css`。CI 构建后检查 `git diff --exit-code -- ../src/bookfriend/local/web`；wheel 通过 `pyproject.toml` 的 `web/*`、`web/assets/*` 打包。
- `src/styles/index.css` 使用 `@source not` 排除 `src/**/*.test.{ts,tsx}`、`tests/**`、`e2e/**`、`README.md`。**其它 `frontend/` 顶层配置/未来新增文档仍会被 Tailwind 扫描**：文本中若出现恰好像 utility 的词会改变生成的 CSS 甚至 JS 哈希；改文档/配置后必须重新 `pnpm build` 并提交新产物，必要时补 `@source not`。
- Tailwind 文档文本引发 utility 是已知坑（历史 README 曾生成 `.table`/`.transition`）：不是产品 bug，保持 `@source not` 排除或避免在顶层扫描文件写伪 utility 词。

## 维护清单

- 新增 API 字段/端点：先改 `api/types.ts` 与测试 factories，再改 reducer/组件/测试；同步 `docs/architecture.md` 的 API 说明与 `docs/verification.md` 的测试覆盖。
- 新增工具结果视图：在 `components/tool/ToolViews.tsx` 增加解析与渲染，在 `ToolViews.test.tsx` 加正反例（含不安全 URL/截断），更新 `lib/labels.ts` 摘要；不得注入 HTML。
- 新增交互/组件：优先复用 `components/ui` 与语义 token；组件测试放 `frontend/tests/`（不要放到 `src/`）；涉及真实流/审批/滚动/移动端/axe 时扩展 `e2e/`（E2E 预算/数量变化同步 `docs/verification.md`）。
- 改 SSE/视图字段：同时检查 `stream.ts`、`threadReducer.ts`、`useThread.ts` 与 `tests/test_local_http_sse.py`/`tests/test_local_view_model.py`/`tests/test_local_read_model.py`；保持“快照 + 双水位刷新守卫 + seq 增量 + 合流刷新 + `anchorSeq` 历史合并”，不要在每帧做全量 GET。
- 改主题/token：检查深浅两套主题、代码块、工具卡、审批卡与 axe 扫描；不要引入远程字体/CDN。
- 改思考过程/流式 reasoning：`live` 的 `reasoning` 累积到 `liveReasoning`，`liveText` 只收 `text`；`clearLive`/非 running 必须同时清空两者；`refresh` 对称处理；`StreamingMessage`/`ReasoningBlock` 展开/折叠状态与 `Thread` 的 `streamVersion` 同步；补 reducer/Thread 测试并跑 E2E。
- 改前端后命令：`pnpm format && pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm build && pnpm e2e`，确认 `git diff` 中 `src/bookfriend/local/web/` 已同步。覆盖率 provider/脚本/CI 已接入（`@vitest/coverage-v8`，text 摘要、无阈值；最近基线见 `docs/verification.md`）。
- 项目认知：在前端源码/测试改动后，除上述命令外，在仓库根运行 `python -m tools.project_knowledge update` 与 `python -m tools.project_knowledge check`，同步 `docs/project/contracts.json`/`decisions.json` 中受影响契约、决策与测试锚点；前端符号/导入/测试映射由纯 Python 静态提取（词法级，非 TS 类型检查器），边界见 [docs/project/README.md](../docs/project/README.md)。

## 已知边界

- 无会话重命名/PATCH API（标题由后端从首条用户消息派生）；历史消息经服务端尾部窗口 + `before` 游标分页加载，首帧/重连 JSON 与窗口大小相关但仍包含全局摘要字段；浏览器内 `Ctrl+F` 仅能搜索已加载页（更早消息需加载）。
- 记忆管理员工作区仅处理记忆与对话证据，不提供 wiki 编辑器/直接改库表单、不读原著正文、遗忘为可恢复语义（无物理删除）；管理员会话元数据 `agentKind="memory_admin"` 与 `?memory=1` 路由由前端与后端 `NovelSessionPolicy` 双重校验；会话列表仍由 `GET /api/sessions` 返回全部会话后前端过滤，未新增专用列表端点。
- 子代理记录是打开时拉取的只读快照，不支持输入/继续，无实时子代理流；任务页无完整输出/退出码读取接口。
- SSE 断线期间禁用 Composer；断线窗口内服务端快速错误帧不会在重连快照中重放；`closed` 需手动重连。
- 实时 reasoning 仅生成中显示；重连/刷新不重放；折叠内容不挂载；无全局“始终不自动展开/折叠”偏好。
- 取消/关闭时若已有非空 text 或 reasoning 块则写 `assistant/message(interrupted=true)`（不含 tool-call）；text 与 reasoning 均为空/仅空白时才不产生中断消息。
- Markdown 远程图片只渲染链接；仅中文界面（`lang="zh-CN"`）；无多语言框架/PWA/离线缓存/旧浏览器保证。
- 超过 200 条的窗口扩展只在 Vitest 组件层断言；E2E 使用脚本化 fixture，不覆盖真实付费模型/外网/真实移动设备/多视口/`prefers-color-scheme` 初始浅色；fixture 目录硬杀最多留单个固定空目录，下次运行清理。
- 已知边界：E2E 审批覆盖 fixture `save_note`（通用 harness）与记忆 `save_memory`（真实工具定义 + fixture-only 假记忆服务；其余书友工具只读）；`tool-jobs` E2E 依赖 fixture-only 注入路由（非生产 API；Vitest 另有 9 种内部来源隐藏断言）；坏书 E2E 直写/清理隔离 `E2E_DATA_DIR` 下的损坏书目录，不覆盖真实导入损坏文件；审批拒绝在 ToolCard 与 Markdown 导出为安静“已拒绝”，但 `TOOL_ABORTED`/aborted 在 Markdown 导出仍按 error 显示“失败”、原始 JSON 导出仍保留通知/`APPROVAL_REJECTED` 等协议字段（设计如此）。覆盖率无阈值门禁、仅 text/text-summary 报告，未生成 lcov/html；E2E 仍只跑系统 Chrome。详见 `docs/verification.md` 已知边界。
