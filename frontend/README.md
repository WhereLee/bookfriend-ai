# Local Harness Web 前端

本地单用户 Agent harness 的浏览器工作台。它是仓库内的独立前端工程（React 19 + TypeScript 5.9 + Vite 8 + Tailwind CSS 4），构建产物写入 `src/bookfriend/local/web/` 并由 FastAPI 直接托管；不依赖 Node 运行时、CDN、外部字体或旧 `bookfriend-web` 代码。

> 产品与 API 边界见仓库根 [README](../README.md)；数字与策略标准见 [harness-standards.md](../docs/harness-standards.md)；自动测试与真实模型/浏览器验收记录见 [harness-verification.md](../docs/harness-verification.md)。
>
> **2026-12-22 当前状态**：按 [解耦重构实施规范](../docs/解耦重构实施规范.md)（D0=B）完成拆分：`App.tsx` 只渲染 `features/novel/NovelApp`；通用壳在 `features/workspace/`（Sidebar/Topbar/Thread/Approval/Composer/Inspector/SubagentDialog/DeleteConfirm/Workspace），不 import novel/不硬编码书友模式与工具名；书友配置/模式选择器/旧会话入口/工具标题/ResearchActivity 在 `features/novel/`；产品形态仍是“书架 → 单本对话（常规/调研两模式）”，M2 的阅读器/overlay/`?view=novel` 不在当前树，相关旧辅助已清理。书架支持移除小说（菜单/确认/成功与失败反馈；会话不删，关联书已不存在时进入“旧会话”只读）。无 `bookId` 的旧会话归类到书架“旧会话”只读可查看/删除；有 `bookId` 的旧会话从裸 hash 自动定位；书库加载失败时保留深链并等待重试，不把有书会话降级只读。当前 Vitest **86 例/18 文件**、E2E **8 条/5 spec**（`interaction`、`novel-mode`、`quality`、`shell`、`tool-progress`；18 次 axe/轮；Chrome/Firefox/WebKit 各 8/8 通过）。详细当前状态与残余风险见 [harness-verification](../docs/harness-verification.md) 与 [审查与解耦准备](../docs/审查与解耦准备.md)。

## 快速开始

要求 Node >= 22.12、pnpm 11（`packageManager` 已锁定 `pnpm@11.28.5`）。后端仍按根 README 安装，模型运行在 Python 侧。

```bash
# 前端依赖
cd frontend
pnpm install

# 终端 A：本地后端（默认 127.0.0.1:8000）
cd ..
bookfriend --host 127.0.0.1 --port 8000

# 终端 B：Vite 开发服务器（默认 127.0.0.1:5173，/api 代理到后端）
cd frontend
pnpm dev
# 后端不在 8000 时：HARNESS_DEV_TARGET=http://127.0.0.1:8010 pnpm dev
```

开发服务器只用于迭代前端；交付形态始终是构建后的静态资源由 FastAPI 托管：

```bash
cd frontend
pnpm build        # tsc --noEmit && vite build → ../src/bookfriend/local/web/
pnpm preview      # 本地预览构建产物（只托管静态文件，API 需配合后端或代理）
```

常用检查：

```bash
pnpm lint         # ESLint 9 flat config + react-hooks + jsx-a11y，0 warning 门禁
pnpm typecheck    # tsc --noEmit（strict + noUncheckedIndexedAccess）
pnpm format:check # Prettier + tailwindcss 插件
pnpm test         # Vitest + jsdom + Testing Library（86 个测试 / 18 个文件，约 12s）
pnpm e2e          # Playwright 真实浏览器 E2E（8 条 / 5 spec；fixture server 用脚本化 LLM，不访问外网）
```

> **E2E 状态（2026-12-22 最终收口）**：`playwright.config.ts`、`frontend/e2e/`（5 个 spec / 8 条用例：`interaction.spec.ts`（审批/拒绝、中断续聊、发送失败保留草稿可重试+思考过程实时展开/折叠）、`novel-mode.spec.ts`（含 research 选择器/Inspector 子代理页签 axe）、`quality.spec.ts`（浅深主题/长标题/移动端/12 次 axe）、`shell.spec.ts`（2 例，含 4 次 axe 与旧会话/深链/移除确认框）、`tool-progress.spec.ts`）与 `fixture_server.py`；fixture 使用真实 FastAPI + `LocalRuntime` + SSE + `build_novel_feature` + 脚本化 `FixtureAdapter`（`PLAYWRIGHT_BROWSER=firefox|webkit|chromium|chrome` 可切浏览器，默认系统 Chrome，CI 用 `PLAYWRIGHT_CHANNEL=chromium` 与 Playwright Chromium），不访问外网/不调用真实付费 API；临时数据目录用后清理。旧通用聊天 `chat.spec.ts` 与阅读器/`novel.spec.ts` 历史已删除，发送失败/思考过程路径已在书友产品 E2E 恢复；当前覆盖书内审批允许/拒绝、中断续聊、模式切换/持久化、工具准备进度、书架自定义格式学习/复用/移除规则+axe+移动端（含移除小说 UI）、旧会话只读/删除与有书深链；本地最终树已在 **Chrome 40.1s、Firefox 54.6s、WebKit 48.8s** 各 8/8 通过（真实移动设备/更多视口仍为边界，见验证文档 §2.12/§4）。**自动测试不调用真实付费 API**。

## 工程结构

```text
frontend/
├─ index.html                  # 唯一入口；含首屏前主题引导脚本（防止主题闪烁）
├─ public/favicon.svg
├─ vite.config.ts              # base=/static/、outDir=../src/bookfriend/local/web、dev 代理、Vitest 配置
├─ playwright.config.ts        # E2E：单 worker、Chrome/Chromium、fixture server 生命周期、html/list 报告
├─ eslint.config.js            # TS/React Hooks/JSX a11y/Prettier
├─ src/
│  ├─ main.tsx                 # QueryClient + ToastProvider + ErrorBoundary + App
│  ├─ App.tsx                  # 薄组合入口：仅渲染 features/novel/NovelApp
│  ├─ api/
│  │  ├─ types.ts              # 通用 DTO（无必填 bookId/mode）与 SSE 帧类型
│  │  ├─ client.ts             # 共享 apiRequest/fetch 核心、错误归一（detail/error{code,message,retryable}）、Abort；createSession(title,{metadata})
│  │  └─ novel.ts              # 书友类型/API（复用共享请求核心），NovelSessionSummary/View 扩展类型
│  ├─ features/
│  │  ├─ workspace/            # 通用壳：Workspace + BootScreen；组装 Sidebar/Topbar/Thread/Approval/Composer/Inspector/SubagentDialog/DeleteConfirm，不 import novel
│  │  ├─ novel/                # 书友产品壳：NovelApp、novelConfig、NovelModeSelector、ResearchActivity、书架/上传/格式兜底/规则；?book 与旧会话/深链编排
│  │  ├─ thread/               # 线程视图、SSE 控制器、纯 reducer、流协议、消息、审批输入条、Composer
│  │  ├─ sessions/             # 侧栏、顶栏（模式标签/动态状态/停止/压缩菜单由 props 配置）
│  │  └─ runtime/              # 运行状态 Inspector（通用 showSubagents/subagentsEnabled）与子代理只读对话框
│  ├─ components/
│  │  ├─ ui/                   # Button/Badge/Dialog/AlertDialog/DropdownMenu/Tabs/Tooltip/Toast/Spinner/CopyButton…
│  │  ├─ markdown/             # 安全 Markdown、代码高亮与复制、思考过程（生成中展开/折叠）
│  │  ├─ tool/                 # ToolCard/ToolViews（generic/diff/read/search/terminal/web）、ApprovalTray
│  │  └─ ErrorBoundary.tsx
│  ├─ hooks/                   # useMediaQuery、useTheme、useDraft（逐会话 localStorage 草稿）
│  ├─ lib/                     # 纯工具：format、messages、labels、storage、clipboard、json、constants、novel、sessionState
│  └─ styles/index.css         # 设计 token、base、组件与 Markdown/工具/响应式样式
├─ tests/                      # Vitest：18 测试文件 / 86 例；setup + support/（factories/fixtures/app harness）+ lib/api/features
└─ e2e/                        # Playwright：interaction/novel-mode/quality/shell/tool-progress 5 spec（8 条）+ helpers.ts + fixture_server.py + global-teardown.ts
```

分层约束：

- `api/` 只做 HTTP 与类型；视图组件不直接 `fetch`。React Query 负责 `health`、`sessions`、`novel-books` 与子代理详情；线程状态由 `features/thread/useThread` 单一控制器拥有，避免两份会话快照互相覆盖。
- `threadReducer` 是纯函数；`stream.ts` 是不依赖 React 的协议解析/事件效果分类，便于单测和回放。
- `components/ui` 不感知业务；业务组件通过 props 接收数据和回调。`Inspector` 只读 props，不发起请求。
- 只有 `SubagentDialog` 在组件内用 `useQuery(["subagent", …])` 拉取打开时的只读快照（它按需、模态且与主线程状态解耦）。

## 书友（当前产品形态：书架 → 单本对话 + 上传/规则）

- **入口/路由（D1/D3）**：无 `?book=` 时渲染 `BookshelfPage`；打开书写入 `?book=<id>` 并进入该书会话（`NovelApp` 按 `bookId` 过滤侧栏）。草稿首条发送创建会话时使用 `metadata: {bookId, mode}`（后端兼容旧顶层字段）。裸 `#<sessionId>` 先查会话：有 `bookId` 自动定位书并写回 `?book`；无 `bookId` 打开“旧会话”只读视图；未知 hash toast 并安全回退。旧 `?view=novel`、overlay、阅读器、目录与章节切换不在当前树；无调用的章节/删书/选择持久化辅助已清理。
- **书架/上传/规则**：书架列出书（标题/作者/章节数/字数），可刷新、上传、查看/移除用户规则、行尾「小说操作」菜单移除小说（确认弹窗；失败保留原书并提示；成功后先剔除缓存行立即隐藏，再尝试刷新，刷新失败不复活旧行；不删会话）；有旧无书/关联书已删除会话时显示“旧会话”分组，只读浏览且可删除，不继续发送。上传两步弹窗（`.txt` ≤32 MiB；`NEEDS_CHAPTER_FORMAT` → “需要第一章标题写法”）；成功后刷新书架并提示已学习规则；规则写全局库。书架有 skip link 与焦点迁移；模式选择器只出现在书内草稿状态，radiogroup 支持方向键/Home/End/单一 Tab 停靠。
- **对话**：进入书后是可复用的 `Workspace` 壳（侧栏/顶栏/线程/审批/Inspector/Composer）；草稿态可选常规/调研；模式随会话固定并持久化；常规隐藏子代理/任务工具与 ResearchActivity，调研保留。只读旧会话禁用 Composer、隐藏模式选择器/ResearchActivity/审批/恢复输入与子代理页签，允许删除。导航 epoch + 3s 回退单飞防止创建中离开再进入同书被劫持。
- **已知边界**：E2E 8 条/5 spec 在 Chrome/Firefox/WebKit 已通过，覆盖书内审批/中断/发送失败与思考过程、浅深主题/长标题/移动端/18 次 axe（旧会话只读页/移除确认框/Inspector 子代理页签/research 选择器均覆盖）、移除小说 UI 的可观察路径；真实移动设备/更多视口与 `prefers-color-scheme` 初始浅色未逐项覆盖；旧通用聊天/阅读器 spec 历史已删除（对应路径在书友产品 E2E 覆盖）。旧侧栏/顶栏/通用组件已配置化，通用层 import novel 由 ESLint 阻止（含相对路径与 workspace）；通用层产品文案已移出（返回入口文案由 `backToShelfLabel` 传入，ResearchActivity 在 novel feature，状态用“后台运行/停止后台运行”）；删除唯一一本小说后刷新失败显示空书架与成功 toast，不再同时显示加载错误；无阅读进度/搜索/引用/证据；整文件上传无进度。设计见历史 [M2 前端接入设计](../docs/M2-前端接入设计.md)，当前审查与缺口见 [审查与解耦准备](../docs/审查与解耦准备.md) 与 [harness-verification](../docs/harness-verification.md) §2.12/§4。

## 数据流与状态模型

### 启动与路由

1. `GET /api/health`、`GET /api/sessions` 与 `GET /api/novel/books` 并发加载；引导页期间不渲染壳层。
2. 路由优先级：`#<sessionId>`（存在于列表）→ 有 `bookId` 自动定位书，无 `bookId` 打开旧会话只读视图；无 hash 时 `?book=` → 该书会话或空草稿；都没有 → 书架。失效 hash 会 toast 提示并安全回退；`hashchange` 支持前进/后退/手工修改 hash。
3. 选中会话时写入 `history.replaceState`（不污染历史栈），删除/新对话清空 hash；旧会话只读不发送。
4. 首次发送才 `POST /api/sessions`（懒创建草稿，body `metadata:{bookId,mode}`），避免旧 UI 一打开就产生空会话；欢迎页不会自动建会话。`fallbackTimerRef` + `navigationEpochRef` 在离开/卸载/导航时清理 3s 握手回退，避免重入同书劫持或重复发送。

### 线程控制器（`useThread`）

- 先 `GET /api/sessions/{id}` 得到初始视图，再打开 `EventSource /api/sessions/{id}/events`。
- SSE 协议：首帧 `snapshot`（带 `eventCount` 与 `streamSeq`）+ 后续 `seq` 单调帧：`live`（文本增量）、`event`（持久化事件）、`status`、`approval`/`approval_resolved`、`job_event`、`subagent_event`、`error`/`warning`、`closed`；慢订阅溢出会收到 `SSE_OVERFLOW` 并触发重连。
- 去抖刷新：持久化事件（`user/message`、`assistant/message`、`tool/call|result`、`turn/end`、压缩等）合流为一次 `GET` 刷新（60ms 窗口），不会为每个文本增量重新拉全量会话；`live` 增量只做 reducer 追加。
- 双水位与刷新守卫：后端 `snapshot.eventCount=P` 是已反映进 `messages`/`presentations`/`usage`/`interruptedDraft` 的事件前缀长度（提交与发布之间的窗口可暂时小于 `session.seq`，静止后相等），`snapshot.streamSeq` 是全局一致水位，SSE 只发送 `seq > snapshot.streamSeq` 的帧。前端 reducer 维护 `streamSeq`（已应用帧最高 seq）与 `viewSeq`（最近采纳视图的 `streamSeq`）：`refresh` 结果旧于 `viewSeq` 丢弃；领先于 `streamSeq` 时采用其 `liveText` 并抬升水位；本地帧领先时保留本地 live 文本，仅采纳视图字段并推进 `viewSeq`。`snapshot` 以 `liveText` 重置本地 live 缓冲并初始化两水位，避免断线重连重复文本/丢半成品/旧刷新覆盖新状态。
- 重连：手动退避 `1s → 8s`，`SSE_OVERFLOW` 直接重连；`closed` 停止并显示手动“重新连接”横幅。连接不是 `live` 时禁止发送（Composer 显示原因），防止错误事件在重连窗口丢失。
- 写入动作（发送、取消、恢复、压缩、审批、终止任务）带独立 busy 集合与错误 toast；`409 APPROVAL_NOT_PENDING` 视为陈旧并触发刷新。

### 首条消息握手（避免“太快而错过事件”）

草稿发送时先把文字清空并把消息暂存在 `pendingSend`：创建会话 → 激活会话并等待首个 snapshot + SSE `live` → 再 `POST /messages`。这样即使是立即失败的请求，其 `error` 帧也一定落在已订阅的 SSE 连接上，不会出现“用户消息已入会话、错误却丢失”的竞态；若 3s 内实时连接尚未就绪则回退直接发送，发送失败会把文本恢复到该会话草稿。`NovelApp` 用 `fallbackTimerRef` 单飞并用 `navigationEpochRef` 标记离开；Electron/单测通过 `captureFallbackTimers` 确定性触发 3s timer。旧 `chat.spec.ts` 已删除，当前 E2E 不覆盖发送失败/运行错误路径（Vitest `AppFlows`/`NovelApp` 覆盖）。

### 恢复、中断与长历史

- `needsResume` + `pendingInputs`：显示待恢复输入卡片和显式“恢复执行”按钮；**绝不自动 resume**。有新消息等待恢复时，发送被禁用（服务端也会拒绝）；运行中发送则进入服务端队列，Composer 显示“排队发送”，线程顶部有“已排队 N 条”提示。
- 中断：取消/关闭触发的 `assistant/message(interrupted=true)` 与 `interruptedDraft` 统一渲染为“已中断的回复（未完成）”，不伪装成正常完成消息；发送新消息开始新回合。
- 长历史：默认只挂载最近 200 条消息，“显示更早的 N 条消息（还有 M 条）”向上扩展并保持滚动锚点；避免旧会话首屏一次挂载全部 Markdown/工具卡。
- 滚动：默认贴底；用户上翻超过 96px 即取消贴底，新内容只累计“有新消息 · N”按钮，点击回到底部；发送/切换会话/显式回到底部会重新贴底。
- 空会话与错误：加载骨架、带错误码的加载失败页（重试/开始新对话）、连接横幅、SSE 错误 toast、健康检查失败横幅均区分处理。

## 信息架构与交互

- **侧栏（≥1024px 常驻，窄屏为左侧抽屉）**：文字品牌 `Local Harness`、次级“新对话”、搜索（标题或 ID；`Ctrl/Cmd+K` 聚焦，`Esc` 清空，无结果可清除）、按“今天/昨天/更早”分组、会话状态（仅运行中/待恢复 + 时间）、行内“更多”菜单（复制会话 ID、删除）；底部一行模型状态（未配置/未连接才显示警告点，点击打开运行状态）+ 浅/深色切换 + 刷新。不显示事件数、就绪徽章或安全口号。
- **顶栏**：会话标题；仅在非默认状态出现一行动态状态（生成中/等待审批/待恢复/压缩中/模型未配置/连接中断/排队 N），空闲时无状态行；运行/压缩中显示“停止”；运行状态开关（窄屏为右侧抽屉）、更多菜单（手动压缩及禁用原因、复制 ID、删除、新建对话）。不再常驻“空闲”徽章、事件计数或上下文占用条；`header.topbar` 暴露 `data-thread-state`/`data-approval-pending` 供 E2E 等待稳定状态。窄屏左侧为会话列表按钮。
- **线程**：用户消息右对齐纯文本气泡；助手消息左对齐，消息头只显示模型名（无头像/品牌重复/字符计数），按内容块顺序渲染思考过程（按钮“思考过程”，`aria-expanded`/`aria-controls`；最终消息默认折叠、可点击开合）、Markdown、工具调用卡；生成中的实时 reasoning 增量在回答出现前以**展开的思考过程**显示（可手动收起，收起后新 reasoning 不自动重开），可见回答（`liveText`）一出现即自动折叠为可手动开合的块；工具结果缺失时按 `presentations` 补“工具记录”；未识别的工具调用退化为小 chip。复制按钮常驻且可键盘聚焦；中断回复只保留“已中断的回复（未完成）”标签与一行原因/轮次，不重复整段解释。
- **审批区**：停靠在 Composer 上方、独立于消息流的平面面板；标题“需要审批”+ 数量，展示工具标题、参数摘要、`非只读 · 幂等` 纯文本副作用、可折叠原始参数、拒绝/允许一次；不再使用多色胶囊徽章和政策说明长句。等待期间隐藏“正在思考”指示，内联工具卡展开并显示“等待审批后执行。”。桌面端让审批靠近输入与视线；多审批逐项处理，`APPROVAL_NOT_PENDING` 自动收敛。
- **Composer**：最大化高度 220px；`Enter` 发送、`Shift+Enter` 换行、`Ctrl/Cmd+Enter` 强制发送；IME 组合输入（`isComposing`/`keyCode 229`）期间不提交；触屏（`pointer: coarse`）下 `Enter` 换行、使用按钮发送；逐会话 localStorage 草稿（切换/刷新不丢）；禁用时明确展示原因（模型未配置、加载中、连接未就绪等）。占位符保持“输入消息…”，队列/恢复/审批行为放在下方一行提示里；不再显示键帽芯片或底部隐私口号。
- **运行状态 Inspector**：桌面宽屏（≥1280px）为可折叠右侧面板，以下为右侧抽屉；平面定义列表 + 细微分隔线，三个下划线标签：
  - 概览：模型/路由/协议/审批模式/并行与请求上限、会话元信息、上下文用量与阈值/保留/摘要上限/headroom、usage 明细、provider 熔断快照与策略、指令文件元数据。
  - 子代理：容量（全局/本会话）、卡片状态/中断提示/诊断/结果预览、“查看只读记录”打开子代理对话框（打开时拉取快照、可刷新、不提供输入/继续）。
  - 任务：列表/状态/时间/进度详情；运行中任务通过确认对话框“终止任务”，错误保留可重试。
- **主题**：深色默认，浅色可切换并持久化到 `localStorage["local-harness:theme"]`；`index.html` 的内联主题引导在首帧前写入 `data-theme`，避免闪烁；跟随 `prefers-color-scheme` 初始化。代码块在两种主题下都保持深色底，保证语法高亮对比度。
- **响应式**：断点 1024px（侧栏抽屉）与 1280px（Inspector 常驻）；使用 `100dvh` 与 `env(safe-area-inset-bottom)`；移动端无横向溢出；触控目标在窄屏放大到 40–44px。

## 设计系统

界面基调：**安静、中性的本地开发工具**；不做营销着陆页，也不堆“AI 产品”装饰。相关调研与取舍见下一节。

- **配色**：石墨/近黑（深色 canvas `#111213`、surface `#18191b`）与纸白/暖灰（浅色 canvas `#fafaf9`、surface `#ffffff`）；深色为带轻微色调的近黑，浅色不是纯白底黑字。单一低饱和蓝强调色（`#7aa2f7` / `#2f66d0`）只用于焦点环、链接与进度；`success/warning/danger/info` 只表达状态语义。主操作（发送、允许一次）用单色反相（深色下浅底深字，浅色下深底浅字），不再有金色 CTA、渐变或发光。
- **Token**：CSS 自定义属性挂在 `:root`（深色）与 `[data-theme="light"]` 上；Tailwind v4 `@theme inline` 将其映射为 `bg-canvas`、`bg-surface`、`text-fg`、`text-fg-muted`、`text-fg-subtle`、`border-line`、`bg-accent`、`text-success/warning/danger/info` 等语义类；组件不写死十六进制色。两个主题的辅助文本均按 WCAG AA 对 canvas/surface/surface-strong 验证（axe 扫描 + 手工对比度计算）。
- **字体**：系统 CJK/UI 栈与等宽栈，不下载远程字体；正文 14–14.5px / 1.65–1.7，消息列最大 760px，侧栏 280px，Inspector 360px。辅助信息字号下限提高到 12px（移除了 10–11px 的微缩标签）；层级由字号、字重与颜色共同建立，而不是不断缩小文字。
- **层级与密度**：4px 基础栅格；控件 6–10px、卡片/面板 8–12px、对话框 12px 圆角，1px 细边；阴影只用于弹层、审批托盘与 toast。用留白、细分隔线和平面定义列表组织信息，减少嵌套圆角卡片；Inspector 用顶部细线分节 + 下划线 Tab，而非一摞带图标的“后台仪表盘”卡片。
- **状态与动效**：状态点/状态文字只在动态或异常时出现（生成中、等待审批、待恢复、压缩中、模型未配置、断线、排队）；空闲不显示常驻状态徽章、事件数或上下文占用。`focus-visible` 2px accent ring；`prefers-reduced-motion` 关闭脉冲/旋转/过渡；流式光标/输入中三点；`::selection` 与主题协调；滚动条细样式跨 WebKit/Firefox。
- **图标**：`lucide-react` 单色线性图标，只保留有功能含义的操作/状态图标；不把 `Sparkles`/`Brain` 等“AI 陈词”图标用于装饰；纯图标按钮必须有可访问名称与 tooltip。

## 界面基调：去 AI 味

本轮（2026-12-19）按“本轮界面 AI 味偏重”的反馈重做了视觉与文案。先查公开 UI smell 研究/实践，再落成可回归的约束与自动检查：

| 参考                                                                                                                                                                       | 关键结论（外部资料）                                                                                                                                                                                                                                                                          | 本项目采用                                                                                                                                                                                                                  |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [LLM UI Smells（BIREP；GIGAZINE 摘要）](https://gigazine.net/gsc_news/en/20261208-llm-ui-smells)（[Gist](https://gist.github.com/birep/bb865b2799d3f86d55fde62d7911afbb)） | 生成式 UI 因分布收敛、偏好“花哨精致”的 RLHF 偏向与上下文泄漏，倾向于紫渐变、圆角卡、三列功能卡、大写等宽 eyebrow、常驻假遥测、徽章泛滥与套话文案；检查表要求：装饰必须服务于状态/层级，徽章只用于动态/异常，文案用功能名词与动词，图标单色且有含义，容器靠留白与文字层级而非同构卡片          | 删除营销 hero/口号/功能卡/运行环境卡/品牌块；去掉金色 CTA 与发光/网格背景；顶栏只显示动态状态；模型、上下文、事件数收进 Inspector；空状态改成短标题 + 一行说明 + 3 条任务行；文案直接描述动作与结果                         |
| [The Tells（ai-design-tells）](https://pypi.org/project/ai-design-tells/)                                                                                                  | 27 条可测设计 tell，覆盖颜色、字体、布局、表面、动效、文案与“AI 自我指涉”：多色 pill 膨胀、卡中卡、低于 12px 的微缩字、`Sparkles`/`Brain` 图标、把模型名/AI 当卖点、空泛标题。实测设计站点主按钮圆角中位数约 8px，深色底为带色调的近黑；**强调色/某个字体本身不是 tell，缺层级与 craft 才是** | 主按钮 8px、面板 8–12px 圆角；近黑/纸白中性色；强调色只做焦点/链接/选中；清理装饰性图标（`BrandMark`、`Sparkles`、`Brain`）；所有 10–11px 微缩字提到 12px；用字重/颜色/细线建立层级；状态色只表达语义。未照搬其检测器或评分 |
| [Systra：vibe coding without AI slop](https://systra.tools/guides/vibe-coding-without-ai-slop)                                                                             | 没有约束的 agent 只会产出“平均设计”：渐变、居中最亮 hero、三个等宽功能卡、玻璃/发光、无意义的图标与编造数字；需要用显式设计 token、组件规则和检查约束                                                                                                                                         | 用 token + 固定布局规则 + E2E 断言约束；不用渐变/玻璃/发光；引导任务不做等宽卡片墙；不编造指标或装饰性数字                                                                                                                  |
| [Linear 设计刷新](https://linear.app/now/behind-the-latest-design-refresh)                                                                                                 | “不要争夺你还没挣到的注意力”：侧栏比主工作区更安静、标签更紧凑、图标更少更小、边框更轻、删掉视觉噪声；结构应该被感知而不是被看见                                                                                                                                                              | 侧栏/顶栏/消息头降对比、去装饰；图标只留操作与状态；细线 + 留白划分区域；诊断信息弱化并在需要时展开                                                                                                                         |

### 本轮删除/收敛的具体项

- **营销首屏 → 空状态**：移除 `LOCAL HARNESS` 等宽 eyebrow、金色 `H` 品牌块、30–38px 两行 slogan“把复杂任务，放进一个可恢复的本地会话。”、长副标题、3 张图标功能卡（工具审批/可恢复会话/本机私有）、“当前运行环境”统计卡；换成“开始对话”短标题、一句说明与 3 条可点击任务行（`Welcome.tsx`）。
- **金色/光晕视觉 → 中性工具色**：墨绿底 + 黄铜 `#d6b276`、径向光晕、网格背景、金色 CTA、选中金色竖条全部移除；改为近黑/纸白中性色 + 低饱和蓝强调，主按钮单色反相；favicon 改为无金色的中性字标。
- **常驻遥测与徽章 → 按需状态**：移除顶栏“空闲”绿点、事件计数、上下文占用条；侧栏每行“N 事件”、底部“仅本机运行 · 无账号 · 无配额 · 数据不离开这台机器”口号、健康卡“模型已就绪 · 点击查看运行状态”；Composer 底部隐私说明；助手消息的 `H` 头像/重复“Harness”品牌与“N 字符”计数；思考过程的“N 字符”；工具卡/审批区的多色 pill。现在状态只在动态/异常时显示，副作用改为 `非只读 · 幂等` 纯文本，模型名只在消息头与侧栏底部出现，诊断计数留在 Inspector。
- **卡片堆叠 → 平面诊断**：Inspector 从一摞带图标圆角卡改为细线分节 + 下划线 Tab + 平面定义列表；工具卡/审批项减少嵌套圆角容器；消息流不再为每条助手消息重复头像/品牌；审批 header 不再堆数量胶囊和默认策略长句。
- **文案**：清理“本地单用户工作台”“工程化/可恢复”式口号、对称排比和重复安全说明；按钮/提示直接写动作与结果（如“等待审批后执行。”），空态/错误态具体而短。文档仍保留必要的安全/边界事实，但不写成产品宣言。
- **功能不缩水**：Markdown/代码复制/思考过程（生成中展开、回答开始/结束折叠、可手动开合）、工具卡所有视图、审批逐项处理与参数展示、恢复/排队、Inspector 全部数据、窄屏抽屉、键盘与 axe 可访问性均保留。

### 反回归

- **历史自动化（已删除）**：旧 `e2e/quality.spec.ts`（界面基调 + axe 10 扫描）与旧 `e2e/shell.spec.ts`（移动端/浅色/Ctrl+K）已随 `9b06f57` 删除；当前由新 `e2e/shell.spec.ts` 恢复书架/欢迎页 axe 两项与移动端无溢出、旧会话/深链回归；`Sidebar`/`Topbar` 组件测试仍保留空闲无常驻状态/无事件计数断言。
- 真实 Chrome + MiMo 截图（2026-12-19）为早期界面重做阶段历史记录；`docs/screenshots/` 7 张保留作历史参照，非当前构建的逐像素截图；当前 axe 结果见 `e2e/shell.spec.ts`（书架、书内欢迎页 serious/critical=0）。

## 安全模型

- **Markdown**：`react-markdown` + `remark-gfm`，**不启用 `rehype-raw`**，`skipHtml` 丢弃内联 HTML；原始 `<script>`/`<img onerror>` 不进入 DOM。补充自有的 `a`、`img`、`pre`、`code`、`table` 渲染器。
- **URL 白名单**：只允许 `http:`、`https:`、`mailto:`、`tel:` 与 `#` 片段；`javascript:`/`data:` 等链接渲染为纯文本。外链统一 `target="_blank" rel="noopener noreferrer"`。
- **远程图片不自动加载**：Markdown 图片语法渲染为“图片：alt”链接 chip（仅用户点击才可能打开），避免消息内容触发外部请求/像素追踪；没有 `<img>` 自动加载。
- **代码高亮**：`rehype-highlight` 只做语法着色，输出经 React 文本节点转义，不注入 HTML；代码块复制使用 `navigator.clipboard` + 安全降级。
- **无 `dangerouslySetInnerHTML`、无 `eval`、无 `document.write`、无动态 HTML 拼接**；所有业务文本、工具参数、错误信息经 React 文本节点渲染。工具参数/结果用 `<pre>` 文本展示，不解析为 HTML。
- **主题引导脚本**是 `index.html` 中唯一内联脚本，只读取 `localStorage` 固定键并写入 `data-theme`，不读取 URL/消息数据；Python 测试断言其不含 `innerHTML`/`eval`/`fetch` 等。
- **本地边界**：前端只访问同源 `/api` 与 `/static`；FastAPI 侧 Host/Origin/`Sec-Fetch-Site`/body 限制仍生效，静态资源同样受保护。没有第三方分析、遥测、远程字体或 CDN。
- 回归：`Markdown.test.tsx`（XSS 语料、白名单、远程图片、代码复制）、`test_local_security.py`（静态资源 loopback/跨站防护、文档关闭）、`test_local_web_ui.py`（bundle 本地化/无 sourcemap/无旧资源）。

## 可访问性

- 地标：`aside` 侧栏、`header` 顶栏、`main#conversation-region`、`nav[aria-label="会话列表"]`、`role="log"` 对话记录；侧栏/Inspector 标题层级明确。
- 跳转链接：首个可聚焦元素为“跳到对话内容”，Enter 后聚焦 `main`（不改变 hash，避免与会话深链冲突）。
- 键盘：所有交互可 Tab 到达，`focus-visible` 清晰；`Ctrl/Cmd+K` 聚焦搜索；Composer 支持 IME 安全 Enter 与显式换行；Radix Dialog/AlertDialog/DropdownMenu/Tabs 提供焦点陷阱、Escape、方向键与恢复焦点；关闭按钮不自动弹出 tooltip 干扰。
- 语义与状态：动态状态行（生成中/等待审批/待恢复/压缩中/模型未配置/断线）使用 `role="status"`/`aria-live="polite"` 的文本标签；空闲时不渲染常驻 live 区域；审批区有隐藏 live 计数播报；Inspector 上下文进度条为 `role="progressbar"` 并带 `aria-valuenow`；工具卡使用 `aria-expanded`/`aria-controls`；纯图标按钮具备中文 `aria-label`。
- 对比度：正文/辅助文本 token 按 WCAG AA 设计；禁用态不依赖颜色单独表达；状态同时有图标/文字。
- 自动化：Testing Library 断言主要 `role`、3 类 aria 状态（`aria-current`/`aria-disabled`/`aria-valuenow`）、键盘焦点（Ctrl+K 搜索聚焦、模式 radiogroup 方向键/单一 Tab）与工具卡展开行为；当前 8 条 E2E（5 spec）覆盖书内审批/中断/发送失败与思考过程、模式切换/持久化、工具准备进度、浅深主题/长标题/移动端/18 次 axe、书架自定义格式规则/移除小说+axe、旧会话只读/删除与有书深链、旧会话只读页/移除确认框/Inspector 子代理页签/research 模式选择器 axe，并已在 Chrome/Firefox/WebKit 各通过。真实移动设备/更多视口仍为已知覆盖缺口。

## 测试策略

| 层       | 工具                                  | 覆盖重点                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| -------- | ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 纯逻辑   | Vitest                                | 流协议解析/事件分类、线程 reducer（snapshot/live/refresh 三态/seq/迟到帧/审批/状态）、API 客户端共享请求/错误归一（含 novel 错误 413/422/网络/abort/prompt）、`lib/novel` 文件校验/标题/格式化/URL、`messageWindow`（200 条尾部窗口）与 `visibleInterruptedDraft` 纯函数、会话状态/禁用原因矩阵                                                                                                                                                                                                                                                      |
| 组件     | Vitest + Testing Library + user-event | Markdown 安全与代码复制、ToolViews 各卡片/折叠/截断/安全链接、审批区、Composer（IME、Enter/Shift/Ctrl、排队、恢复、禁用原因）、侧栏/顶栏（配置化模式标签、动态状态/队列/菜单）、Inspector 通用开关、Thread（欢迎/错误/流式/草稿/思考过程）、AppFlows（审批失败、刷新隔离、失败发送恢复草稿、首条握手、3s 回退单飞、Ctrl+K）、`NovelImport`（上传/兜底/规则/旧会话/书架）、`NovelApp`（路由/深链/旧会话只读/导航 epoch/radiogroup）                                                                                                                   |
| 端到端   | Playwright（当前 8 条 / 5 spec）      | `interaction.spec.ts`：书内审批允许/拒绝+续答、慢流中断保留半成品并续聊、发送失败保留草稿重试、思考过程实时展开/折叠；`novel-mode.spec.ts`：常规/调研+刷新+research 选择器/Inspector 子代理页签 axe；`quality.spec.ts`：浅深主题、长标题、移动端、12 次稳定态 axe 与界面基调；`shell.spec.ts`：自定义格式学习/复用/规则移除、移除小说 UI+确认框 axe、旧会话只读/删除+axe、有书裸 hash 自动定位、书架/欢迎页 axe+移动端；`tool-progress.spec.ts`：准备中行→正式工具卡。fixture 使用真实 FastAPI/`LocalRuntime`/SSE/`build_novel_feature` + 脚本化 LLM |
| 后端集成 | pytest                                | `test_local_web_ui.py` 构建产物/契约标记；`test_local_security.py` 静态资源/跨站/导航仅 `/`/文档关闭；`test_local_http_sse.py` 真实 uvicorn SSE/snapshot/重连/水位；`test_local_features.py` feature 装配 fail-fast/单库共享/D3 兼容/错误信封/SSE 有界关停/删除竞态/子会话监听释放；`test_local_view_model.py` 视图字段/水位；`test_novel_data_safety.py` 坏书容错/规则锁/损坏章节/参数/清洗/原子清理                                                                                                                                                |

### 当前单元/组件测试栈

- 位置与规模：`frontend/tests/`（18 个测试文件 / **86 个用例**；含 `tests/setup.ts` 与 support 共 3,981 非空行）；E2E 8 条 / 5 spec / 1,043 非空行（含 fixture/helpers/teardown）。D2 预算：Vitest ≤86 例/≤18 文件/≤4,000 LOC；E2E ≤8 例/≤5 spec/≤1,100 LOC；当前均在预算内（Vitest 例数已满 86/86）。
- 运行：`pnpm test`（`vitest run`，jsdom + Testing Library + jest-dom）；当前 86 例全量通过（最终收口轮 12.67s）；CI 在 Typecheck 后执行 `pnpm test`，Build 与 `git diff --exit-code -- ../src/bookfriend/local/web` 新鲜度检查保留；Chromium `e2e` job 跑当前 8 条；本地可设 `PLAYWRIGHT_BROWSER=firefox|webkit|chromium` 切浏览器。
- 覆盖映射：通用层 — 流协议/reducer、API 共享核心与错误归一、Markdown 安全、ToolViews、审批、Composer、Sidebar/Topbar/Inspector/Thread、AppFlows（含 3s 回退与导航清理、活动行点击、发送中草稿保护、205 条窗口 DOM、实时思考过程）；novel feature — `api/novel.test.ts`、`lib/novel.test.ts`、`NovelImport.test.tsx`（`useNovelImport` 状态机、Bookshelf 空/错/加载/上传弹窗/旧会话/skip link/规则移除/移除小说确认与失败）、`NovelApp.test.tsx`（裸 hash 书内定位、旧会话只读与删除、旧会话分组、非法 hash 回退、书库失败保深链、移书后旧会话只读与刷新失败空书架、radiogroup 键盘/roving tabindex、导航 epoch 防劫持）、`ResearchActivity.test.tsx`（从 novel feature 导入）。
- 明确未覆盖（E2E/边界）：真实移动设备/更多视口、`prefers-color-scheme` 初始浅色未覆盖；3s 首帧回退与 205 条窗口仅在 Vitest 组件层断言；重连/刷新不重放实时 reasoning；无全局关闭自动展开偏好；真实浏览器 E2E 仅使用脚本化 fixture（思考过程使用 fixture reasoning 分支），不覆盖真实付费模型。
- 2026-12-20 真实模型有界验证（mimo 主路由 33.87s、deepseek 回退路由 1.05s、主路由传输失败自动回退 28.7s、P5 思考过程显示 2 次）为历史记录；**2026-12-22 最终收口轮已用最终树/构建 `index-Dj3vS07y.js` 复验**（书内聊天：主路由 2.05s、回退路由 1.01s、主路由传输失败自动回退 29.20s，熔断 closed/failures=1，0 console/page error），证据见 [harness-verification.md](../docs/harness-verification.md) §2.12/§3；全量自动测试已通过（Python 145、Vitest 86、E2E 8×Chrome/Firefox/WebKit）。

### E2E 现状

- `playwright.config.ts` + `e2e/fixture_server.py` + 5 个 spec（`interaction.spec.ts`、`novel-mode.spec.ts`、`quality.spec.ts`、`shell.spec.ts`、`tool-progress.spec.ts`），共 **8 条 / 5 spec / 1,043 非空行含 fixture/helpers/teardown**。fixture 使用真实 `LocalRuntime`/SSE + `build_novel_feature` 共享 `NovelLibrary` + 脚本化 `FixtureAdapter`（含 reasoning 分支），临时数据目录用后清。旧通用聊天/阅读器 specs 已删除；当前恢复审批/中断/发送失败与思考过程/浅深主题/长标题/移动端/12 次 axe 等核心回归；最终收口轮全量 `pnpm e2e` Chrome 40.1s / Firefox 54.6s / WebKit 48.8s 各 8 passed，详见验证文档 §2.12。
- 配置：单 worker、`retries` 本地 0 / CI 1、45s 超时、html+list 报告、失败 trace/screenshot、`E2E_PORT` 默认 8231、`reuseExistingServer: false`、固定 `E2E_DATA_DIR`（默认 `%TEMP%\bookfriend-e2e-data`；fixture 启动前清旧、正常退出清、`globalTeardown` 兜底；硬杀最多留单个固定空目录，下次运行启动清、不按轮累积；不写仓库/`.env`/`data`；CI Linux 清理未单独演练）；默认 `channel=chrome`，`PLAYWRIGHT_BROWSER=firefox|webkit|chromium|chrome` 切浏览器；CI 设 `PLAYWRIGHT_CHANNEL=chromium` 并使用 `pnpm exec playwright install --with-deps chromium`。
- 覆盖：见上方测试策略表；质量测试共 12 次稳定态 axe（另有 `shell.spec.ts` 4 次、`novel-mode.spec.ts` 2 次，18 次/轮），serious/critical=0；`shell.spec.ts` 对预期 `NEEDS_CHAPTER_FORMAT` 422 过滤对应浏览器资源日志，其余 console/page error 必须为 0。
- 验证：2026-12-22 最终收口轮最终构建 `pnpm e2e` Chrome/Firefox/WebKit 各 **8/8 通过**；CI 使用 Chromium + `--with-deps` + 始终上传 report/test-results（`if: always()`）；旧 P4/P6 10 连跑与 artifact 记录属于历史，见验证文档 §2.4/§4。

## 构建与交付

- Vite `base` 在生产为 `/static/`，开发为 `/`；`build.outDir = ../src/bookfriend/local/web`，`emptyOutDir: true`，生成 `index.html`、`favicon.svg`、`assets/index-<hash>.js` 与 `assets/index-<hash>.css`。**构建产物提交进仓库**（Python 测试直接托管它们，安装后无需 Node；E2E 直接复用提交产物）。
- `index.html` 中 favicon 经 `%BASE_URL%` 解析为 `/static/favicon.svg`；FastAPI 的 `/static` 挂载指向 `web/` 根，根路由 `/` 返回 `index.html`。
- 实测构建体积（2026-12-22 最终收口轮 后端/文档更新后仍同哈希）：JS `index-Dj3vS07y.js` 892.66 KB（gzip 271.31 KB）、CSS `index-B25fqabK.css` 48.83 KB（gzip 10.27 KB）、index.html 约 1.3 KB；repo web 与当前源码 build 一致。应用是本地单页工作台，React 19 + Radix + react-markdown/highlight.js 形成单个依赖较重的块；本地回环加载无网络延迟，暂不做路由级拆包。`vite.config.ts` 将 chunk 警告阈值设为 1 MB 并据此记录预算；若超过需拆分 Markdown/highlight 或改为按需加载，而不是静默忽略。**Tailwind 扫描边界**：`src/styles/index.css` 用 `@source not` 排除 tests/e2e 与 `frontend/README.md`；其它 frontend 顶层配置仍会被扫描，新增文档/配置词若引入 utility 需更新 `@source not` 并重新构建提交。
- `npm`/`pnpm` 锁文件为 `frontend/pnpm-lock.yaml`；CI 使用 `pnpm install --frozen-lockfile`，构建后 `git diff --exit-code -- ../src/bookfriend/local/web` 检查产物是否与源码同步。
- Python wheel 通过 `pyproject.toml` 的 `package-data = ["web/*", "web/assets/*"]` 打包静态资源；轮子实测包含 `index.html`、`favicon.svg`、JS 与 CSS。
- 后端 `create_app` 在 `web/` 缺失时返回安装提示 JSON（开发态无构建产物时不会崩溃）。

## 借鉴与取舍（成熟项目参考）

| 来源                                                                                           | 借鉴                                                                                                                 | 未照搬                                                                                  |
| ---------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| [Vercel chatbot](https://github.com/vercel/chatbot)                                            | 工具卡折叠/自动展开、侧栏会话分组与搜索、贴底滚动与“新消息”提示、Playwright 配置结构                                 | Next.js/AI SDK 依赖与云端模型网关；本地工具链与 FastAPI 契约不同                        |
| [assistant-ui](https://www.assistant-ui.com/docs)                                              | 审批卡片停在输入区上方、resumable stream 的快照+增量思路、滚动锚点与草稿恢复的交互模型                               | 其运行时/消息原语与 React Server Components 假设；本项目保留自己的纯 reducer/SSE 控制器 |
| [LibreChat](https://github.com/danny-avila/LibreChat)                                          | 审批/工具调用分级与风险徽章、设置与主题切换的可访问实现、Mock LLM 式 E2E 思路                                        | 多用户/账号/网关体系与本分支定位冲突；不引入其 Redux/Recoil 状态                        |
| [LobeHub DESIGN.md](https://github.com/lobehub/lobe-chat/blob/main/DESIGN.md)                  | 语义 token、4px 栅格、focus-visible、减少动效、明暗双主题的对比度纪律                                                | 设计 token 数值与本项目的中性石墨/纸白配色不同；不复制其品牌资产                        |
| [Open WebUI](https://github.com/open-webui/open-webui)                                         | Vite 构建 + FastAPI 托管静态资源的本地交付方式、Markdown 安全渲染的注意事项（图片/链接白名单）                       | Svelte 实现与多用户/插件生态；本项目用 React + 自有 sanitizer 策略                      |
| [Continue](https://github.com/continuedev/continue)                                            | 工具调用/结果的专用卡片（diff、终端、文件读取等）与可展开详情的信息密度                                              | IDE/编码代理功能（shell/PTY/apply_patch 等）不属于本分支通用内核                        |
| [LLM UI Smells（BIREP/GIGAZINE）](https://gigazine.net/gsc_news/en/20261208-llm-ui-smells)     | 装饰/遥测/文案的 checklist：动态才显示徽章、去掉 eyebrow、清理上下文泄漏、避免营销腔                                 | 不照搬其示例配色；本项目的“本地单用户/审批/恢复”事实仍按功能需要保留                    |
| [ai-design-tells](https://pypi.org/project/ai-design-tells/)                                   | 27 条 tell 作为设计审计提醒；主按钮圆角/近黑底色/字号下限等 measured norms；强调“低分只是没有机器默认，不等于好设计” | 不引入其检测器、评分或外部字体；按本地工具语境取舍，不把“避免 AI 味”本身变成新的模板    |
| [Linear 设计刷新](https://linear.app/now/behind-the-latest-design-refresh)                     | 侧栏更安静、紧凑 Tab、更少图标、更轻边框；不争夺未挣得的注意力                                                       | 不复制其品牌/产品布局；仅借鉴信息层级与克制原则                                         |
| [Systra：vibe coding without AI slop](https://systra.tools/guides/vibe-coding-without-ai-slop) | 无约束生成会收敛到“平均设计”；用显式 token、规则与检查防止渐变/hero/等宽卡片墙                                       | 不把规则写成泛化口号；以本项目 token、E2E 与截图验证落地                                |

核心判断：**交互模式学成熟产品，状态与传输自己实现**，以便与本地 FastAPI/SSE/审批/恢复语义严格对齐；不引入 TUI、IDE 或插件系统能力。

## 已知边界

- 后端暂无会话重命名/PATCH 接口，因此不提供改名；标题由首条用户消息派生。
- 会话快照是全量历史，没有后端分页；前端只做 200 条窗口渲染，长会话首帧/重连的 JSON 体积仍随历史线性增长（见验证文档的规模基线）。
- 子代理记录是打开时拉取的只读快照，不支持直接输入/继续；没有子代理实时流，只有里程碑刷新。
- 服务端未提供 job 输出/退出码读取接口；任务页展示状态、进度详情与终止，不展示完整输出。
- 实时 `reasoning` 增量在生成中显示于展开的“思考过程”：思考期（无 `liveText`）自动展开，用户可点击收起/展开；`liveText` 出现即自动折叠为回答期的可开合块；最终消息的思考过程默认折叠、可点击开合。重连/刷新快照不携带实时 reasoning（`liveReasoning` 清空；最终消息仍保留完整推理折叠块）；无全局“始终不自动展开”偏好，仅每块手动收起/展开；折叠时 reasoning 内容不挂载（与 ToolCard 一致）。“避免把未完成的推理碎片当结论”的边界保留：实时思考过程与回答分块展示，回答正文只取 `liveText`/最终文本块。
- 取消时若模型只产出了隐藏 reasoning、还没有任何可见文本，则没有可保留的半成品，会话回到 idle 且不产生中断消息；出现可见文本后取消才会得到“已中断的回复（未完成）”。真实模型也可能把冗长的分析文字写进可见内容或思考块，这是 provider 输出行为，前端只负责折叠/展示。
- Markdown 远程图片按链接呈现，不自动加载；若未来要支持内联图片，需要明确隐私选项与代理/白名单设计。
- SSE 断开期间 composer 禁用；这段时间服务端若发生快速错误，恢复连接后的 snapshot 不包含临时 error 帧（视图仍会显示用户消息与空闲状态）；这是有意选择“禁止在断线窗口发送”的剩余边界。
- 仅中文界面（`lang="zh-CN"`），未做多语言框架；未提供 PWA/离线缓存；不声明支持旧版浏览器（依赖现代 Chromium/Firefox/Safari）。
- E2E 当前 8 条/5 spec（`interaction`、`novel-mode`、`quality`、`shell`、`tool-progress`），仍只使用脚本化 fixture 模型；自动测试不访问外网/不调用真实付费 API。2026-12-20 有界真实模型验证与 2026-12-22 最终收口轮书内聊天复验见验证文档 §2.5/§2.12/§3；更完整真实验收矩阵（真实工具/审批、压缩、多 provider 等）仍需本地 `.env` 手工执行，不进入 CI 或自动测试。
- E2E fixture 数据目录固定为 `%TEMP%\bookfriend-e2e-data`（可由 `E2E_DATA_DIR` 覆盖）：启动前清旧、正常退出清、global teardown 兜底；硬杀最多留单个固定空目录，下次运行启动清、不按轮累积（不写仓库/`.env`/`data`，隔离成立、非产品/安全）。CI Linux 清理未单独演练；可安全手动删除 `%TEMP%\bookfriend-e2e-*`。
- 单包体积约 892.7 KB（gzip ~271 KB）；本地离线加载可接受，但若继续增加编辑器/Mermaid 等重依赖，应拆包。

## 截图

以下截图由真实 Chrome 对早期构建产物拍摄（2026-12-19 界面重做阶段；内容来自本地真实模型 MiMo `mimo-v2.6-flash` 验收会话）；R2/F2/F3/B1/B2 后的当前构建未重新截图，保留作历史参照（2026-12-20 P4 真实模型 smoke 截图在仓库外归档 `refactor-evidence-20261219/evidence/real-model-20261220/`；P5 思考过程展开/折叠截图在 `evidence/p5-verify-20261220/`）。`desktop-welcome-dark.png` 为空会话首屏；`desktop-chat-dark.png` / `desktop-light.png` / `mobile-chat.png` 为简短 Markdown 对话；`desktop-approval-dark.png` / `mobile-approval.png` 为真实 `save_note` 待审批状态；`desktop-inspector.png` 为该对话的运行状态面板。文件在 `docs/screenshots/`：

![空状态（深色）](../docs/screenshots/desktop-welcome-dark.png)

![桌面端深色对话](../docs/screenshots/desktop-chat-dark.png)

![审批区与工具卡](../docs/screenshots/desktop-approval-dark.png)

![运行状态 Inspector](../docs/screenshots/desktop-inspector.png)

![浅色主题](../docs/screenshots/desktop-light.png)

![移动端审批](../docs/screenshots/mobile-approval.png)

![移动端对话](../docs/screenshots/mobile-chat.png)

## 维护清单

- 新增 API 字段：先更新 `api/types.ts` 与 `tests/support/factories.ts`，再改 reducer/组件与测试；同步更新根 README 的 API 列表与验证文档。
- 新增工具结果视图：在 `components/tool/ToolViews.tsx` 添加解析与渲染，在 `ToolViews.test.tsx` 加正反例（含不安全 URL/截断），并更新 `lib/labels.ts` 的摘要；仍不得注入 HTML。
- 新增交互/组件：优先复用 `components/ui` 与语义 token；补 Vitest 交互测试（放 `tests/`，不新增 `src/**/*.test.tsx`；当前 86 例/18 文件、D2 上限 ≤86/≤18/≤4,000 非空 LOC，**例数已满，新增须先置换或扩预算**）；涉及真实流/审批/滚动/移动端/axe 时补/扩展 `frontend/e2e/` 用例（当前 5 spec/8 条/1,043 LOC、上限 ≤5/≤8/≤1,100 LOC；`PLAYWRIGHT_BROWSER=firefox|webkit` 可跑多浏览器）。改 `frontend/README.md` 等文档后须重跑 `pnpm build` 并提交 web 产物；README 已从 Tailwind 扫描排除，其它文档/配置若含 utility 词会影响产物。
- 改前端代码后：`pnpm format && pnpm lint && pnpm typecheck && pnpm test && pnpm build && pnpm e2e`；检查 `git diff` 中构建产物与源码一致。
- 改 SSE/视图字段：检查 `stream.ts`、`threadReducer.ts`、`useThread.ts` 与 `tests/test_local_http_sse.py` / `tests/test_local_view_model.py`；保持“快照 + 双水位刷新守卫 + seq 增量 + 合流刷新”模型，不要在每帧做全量 GET。
- 改主题/token：同时检查深浅两套主题、代码块、工具卡、审批卡；axe 当前由 `quality.spec.ts`（12 次：书架/欢迎/对话/审批/Inspector/移动端抽屉/允许后）、`shell.spec.ts`（4 次：书架/欢迎/移除确认框/旧会话只读页）与 `novel-mode.spec.ts`（2 次：research 选择器/Inspector 子代理页签）覆盖 18 次稳定态，Chrome/Firefox/WebKit 各通过；不要新增远程字体/CDN。
- 改思考过程/流式 reasoning：`live` 的 `reasoning` 累积到 `liveReasoning`，`liveText` 仍只收 `text`；`clearLive`/非 running 状态必须同时清空两者，`refresh` 对称处理；`StreamingMessage` 思考期展开（可手动收起，新 reasoning 不重开）、`liveText` 出现自动折叠（回答期可开合）；最终消息 `ReasoningBlock` 默认折叠；改 `Thread.tsx` 的 streamVersion 需同时含两者；补 `Thread`/`threadReducer` 测试并做真实 MiMo 浏览器验证（fixture 已含 reasoning 分支与 E2E 展开/折叠覆盖）。
