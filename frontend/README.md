# Local Harness Web 前端

本地单用户 Agent harness 的浏览器工作台。它是仓库内的独立前端工程（React 19 + TypeScript 5.9 + Vite 8 + Tailwind CSS 4），构建产物写入 `src/bookfriend/local/web/` 并由 FastAPI 直接托管；不依赖 Node 运行时、CDN、外部字体或旧 `bookfriend-web` 代码。

> 产品与 API 边界见仓库根 [README](../README.md)；数字与策略标准见 [harness-standards.md](../docs/harness-standards.md)；自动测试与真实模型/浏览器验收记录见 [harness-verification.md](../docs/harness-verification.md)。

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
pnpm test         # Vitest + jsdom + Testing Library（67 个测试）
pnpm e2e          # Playwright + 真实 Chromium/Chrome + fixture server（12 个测试）
```

E2E 默认使用本机 Chrome（`channel: "chrome"`）。没有 Chrome 时：

```bash
pnpm exec playwright install chromium
PLAYWRIGHT_CHANNEL=chromium pnpm e2e
```

E2E 的 fixture server 是 `e2e/fixture_server.py`：它启动真实 FastAPI/`LocalRuntime`/SSE 栈，只把 LLM adapter 换成确定性的脚本模型。**自动测试不调用真实付费 API**；真实模型验收另见验证文档。

## 工程结构

```text
frontend/
├─ index.html                  # 唯一入口；含首屏前主题引导脚本（防止主题闪烁）
├─ public/favicon.svg
├─ vite.config.ts              # base=/static/、outDir=../src/bookfriend/local/web、dev 代理、Vitest 配置
├─ playwright.config.ts        # webServer 启 fixture server、单 worker、Chromium/Chrome
├─ eslint.config.js            # TS/React Hooks/JSX a11y/Prettier
├─ src/
│  ├─ main.tsx                 # QueryClient + ToastProvider + ErrorBoundary + App
│  ├─ App.tsx                  # 组合根：路由/会话生命周期/待发送握手/删除确认/快捷键
│  ├─ api/
│  │  ├─ types.ts              # 与 FastAPI 对齐的 DTO 与 SSE 帧类型
│  │  └─ client.ts             # fetch 封装、错误归一（detail/error{code,message,retryable}）、Abort 处理
│  ├─ features/
│  │  ├─ thread/               # 线程视图、SSE 控制器、纯 reducer、流协议、消息、审批输入条、Composer
│  │  ├─ sessions/             # 侧栏（搜索/分组/会话操作）、顶栏（状态/上下文/停止/压缩菜单）
│  │  └─ runtime/              # 运行状态 Inspector（概览/子代理/任务）与子代理只读对话框
│  ├─ components/
│  │  ├─ ui/                   # Button/Badge/Dialog/AlertDialog/DropdownMenu/Tabs/Tooltip/Toast/Spinner/CopyButton…
│  │  ├─ markdown/             # 安全 Markdown、代码高亮与复制、思考过程折叠
│  │  ├─ tool/                 # ToolCard/ToolViews（generic/diff/read/search/terminal/web）、ApprovalTray
│  │  └─ ErrorBoundary.tsx / BrandMark.tsx
│  ├─ hooks/                   # useMediaQuery、useTheme、useDraft（逐会话 localStorage 草稿）
│  ├─ lib/                     # 纯工具：format、messages、labels、storage、clipboard、json、constants
│  ├─ styles/index.css         # 设计 token、base、组件与 Markdown/工具/响应式样式
│  └─ test/                    # Vitest setup（matchMedia/ResizeObserver/scroll/pointer capture polyfill）与 factories
└─ e2e/                        # Playwright specs + fixture_server.py + helpers
```

分层约束：

- `api/` 只做 HTTP 与类型；视图组件不直接 `fetch`。React Query 只负责 `health`、`sessions` 与子代理详情，线程状态由 `features/thread/useThread` 单一控制器拥有，避免两份会话快照互相覆盖。
- `threadReducer` 是纯函数；`stream.ts` 是不依赖 React 的协议解析/事件效果分类，便于单测和回放。
- `components/ui` 不感知业务；业务组件通过 props 接收数据和回调。`Inspector` 只读 props，不发起请求。
- 只有 `SubagentDialog` 在组件内用 `useQuery(["subagent", …])` 拉取打开时的只读快照（它按需、模态且与主线程状态解耦）。

## 数据流与状态模型

### 启动与路由

1. `GET /api/health` 与 `GET /api/sessions` 并发加载；引导页期间不渲染壳层。
2. 路由优先级：`#<sessionId>`（存在于列表）→ 最近更新的会话 → 空草稿（欢迎页）。失效 hash 会 toast 提示并回退到最近会话；`hashchange` 支持前进/后退/手工修改 hash。
3. 选中会话时写入 `history.replaceState`（不污染历史栈），删除/新对话清空 hash。
4. 首次发送才 `POST /api/sessions`（懒创建草稿），避免旧 UI 一打开就产生空会话；欢迎页不会自动建会话。

### 线程控制器（`useThread`）

- 先 `GET /api/sessions/{id}` 得到初始视图，再打开 `EventSource /api/sessions/{id}/events`。
- SSE 协议：首帧 `snapshot`（带 `streamSeq`）+ 后续 `seq` 单调帧：`live`（文本增量）、`event`（持久化事件）、`status`、`approval`/`approval_resolved`、`job_event`、`subagent_event`、`error`/`warning`、`closed`；慢订阅溢出会收到 `SSE_OVERFLOW` 并触发重连。
- 去抖刷新：持久化事件（`user/message`、`assistant/message`、`tool/call|result`、`turn/end`、压缩等）合流为一次 `GET` 刷新（60ms 窗口），不会为每个文本增量重新拉全量会话；`live` 增量只做 reducer 追加。
- `streamSeq` 去重：断线重连到同一会话时丢弃旧 `seq` 帧；`snapshot` 以 `liveText` 重置本地 live 缓冲，避免重连重复文本。
- 重连：手动退避 `1s → 8s`，`SSE_OVERFLOW` 直接重连；`closed` 停止并显示手动“重新连接”横幅。连接不是 `live` 时禁止发送（Composer 显示原因），防止错误事件在重连窗口丢失。
- 写入动作（发送、取消、恢复、压缩、审批、终止任务）带独立 busy 集合与错误 toast；`409 APPROVAL_NOT_PENDING` 视为陈旧并触发刷新。

### 首条消息握手（避免“太快而错过事件”）

草稿发送时先把文字清空并把消息暂存在 `pendingSend`：创建会话 → 激活会话并等待首个 snapshot + SSE `live` → 再 `POST /messages`。这样即使是立即失败的请求，其 `error` 帧也一定落在已订阅的 SSE 连接上，不会出现“用户消息已入会话、错误却丢失”的竞态；若 3s 内实时连接尚未就绪则回退直接发送，发送失败会把文本恢复到该会话草稿。真实模型/夹具的“先报错、再继续对话”E2E 覆盖了这条路径。

### 恢复、中断与长历史

- `needsResume` + `pendingInputs`：显示待恢复输入卡片和显式“恢复执行”按钮；**绝不自动 resume**。有新消息等待恢复时，发送被禁用（服务端也会拒绝）；运行中发送则进入服务端队列，Composer 显示“排队发送”，线程顶部有“已排队 N 条”提示。
- 中断：取消/关闭触发的 `assistant/message(interrupted=true)` 与 `interruptedDraft` 统一渲染为“已中断的回复（未完成）”，不伪装成正常完成消息；发送新消息开始新回合。
- 长历史：默认只挂载最近 200 条消息，“显示更早的 N 条消息（还有 M 条）”向上扩展并保持滚动锚点；避免旧会话首屏一次挂载全部 Markdown/工具卡。
- 滚动：默认贴底；用户上翻超过 96px 即取消贴底，新内容只累计“有新消息 · N”按钮，点击回到底部；发送/切换会话/显式回到底部会重新贴底。
- 空会话与错误：加载骨架、带错误码的加载失败页（重试/开始新对话）、连接横幅、SSE 错误 toast、健康检查失败横幅均区分处理。

## 信息架构与交互

- **侧栏（≥1024px 常驻，窄屏为左侧抽屉）**：品牌、主操作“新对话”、搜索（标题或 ID；`Ctrl/Cmd+K` 聚焦，`Esc` 清空，无结果可清除）、按“今天/昨天/更早”分组、会话状态（生成中/待恢复/时间/事件数）、行内“更多”菜单（复制会话 ID、删除）、健康卡（模型/就绪状态，点击打开运行状态）、浅/深色切换、刷新列表、本地运行说明。
- **顶栏**：会话标题、状态（空闲/生成中/等待审批/待恢复/压缩中/模型未配置，附事件数/排队数/重连提示）、上下文占用按钮（阈值告警，点击打开概览）、停止按钮（运行/压缩中；“停止生成/停止压缩”）、运行状态开关（窄屏为右侧抽屉）、更多菜单（手动压缩及禁用原因、复制 ID、删除、新建对话）。窄屏左侧为会话列表按钮。
- **线程**：用户消息右对齐纯文本；助手消息左对齐，按内容块顺序渲染思考过程（可折叠）、Markdown、工具调用卡；工具结果缺失时按 `presentations` 补“工具记录”；未识别的工具调用退化为小 chip。头部/底部保留复制、字符数、模型标签、中断说明。
- **审批区**：停靠在 Composer 上方，独立于消息流；显示待审批数量、工具标题、参数摘要、风险/幂等徽章、可折叠原始参数、拒绝/允许一次。等待期间隐藏“正在思考”指示，内联工具卡高亮为“等待审批”。桌面端让审批始终靠近输入与视线；多审批逐项处理，`APPROVAL_NOT_PENDING` 自动收敛。
- **Composer**：自适应高度（48–220px）；`Enter` 发送、`Shift+Enter` 换行、`Ctrl/Cmd+Enter` 强制发送；IME 组合输入（`isComposing`/`keyCode 229`）期间不提交；触屏（`pointer: coarse`）下 `Enter` 换行、使用按钮发送；逐会话 localStorage 草稿（切换/刷新不丢）；禁用时明确展示原因（模型未配置、加载中、连接未就绪等）。
- **运行状态 Inspector**：桌面宽屏（≥1280px）为可折叠右侧面板，以下为右侧抽屉；三个标签：
  - 概览：模型/路由/协议/审批模式/并行与请求上限、会话元信息、上下文用量与阈值/保留/摘要上限/headroom、usage 明细、provider 熔断快照与策略、指令文件元数据。
  - 子代理：容量（全局/本会话）、卡片状态/中断提示/诊断/结果预览、“查看只读记录”打开子代理对话框（打开时拉取快照、可刷新、不提供输入/继续）。
  - 任务：列表/状态/时间/进度详情；运行中任务通过确认对话框“终止任务”，错误保留可重试。
- **主题**：深色默认，浅色可切换并持久化到 `localStorage["local-harness:theme"]`；`index.html` 的内联主题引导在首帧前写入 `data-theme`，避免闪烁；跟随 `prefers-color-scheme` 初始化。代码块在两种主题下都保持深色底，保证语法高亮对比度。
- **响应式**：断点 1024px（侧栏抽屉）与 1280px（Inspector 常驻）；使用 `100dvh` 与 `env(safe-area-inset-bottom)`；移动端无横向溢出；触控目标在窄屏放大到 40–44px。

## 设计系统

- **设计语言**：暖纸/墨绿底 + 黄铜强调色（“ink & paper”）；状态色固定语义：success（鼠尾草绿）、warning（琥珀）、danger（陶土红）、info（雾蓝）。深色不是纯黑，浅色不是纯白，长时间阅读更稳。
- **Token**：CSS 自定义属性挂在 `:root`（深色）与 `[data-theme="light"]` 上；Tailwind v4 `@theme inline` 将其映射为 `bg-canvas`、`bg-surface`、`text-fg`、`text-fg-muted`、`text-fg-subtle`、`border-line`、`bg-accent`、`text-success/warning/danger/info` 等语义类；组件不写死十六进制色。
- **字体**：系统 CJK/UI 栈与等宽栈，不下载远程字体；正文 14.5px/24px，消息列最大 820px，侧栏 280px，Inspector 360px；小号元信息 10.5–11.5px，但只用于辅助信息，重要操作/正文保持 ≥12.5px。
- **层级与密度**：4px 基础栅格；卡片 12–16px 圆角、1px 描边；阴影仅用于浮层与 toast；主要操作（新对话、允许一次、发送）用黄铜实心，危险操作（拒绝、删除、终止）用 danger 语义但默认不抢焦点。
- **状态与动效**：`focus-visible` 2px accent ring；`prefers-reduced-motion` 关闭脉冲/旋转/过渡（`motion-reduce:*` 与 CSS 媒体查询）；流式光标/输入中三点/生成中脉冲；`::selection` 与主题协调；滚动条细样式跨 WebKit/Firefox。
- **图标**：`lucide-react` 单色线性图标，装饰图标 `aria-hidden`，仅图标按钮必须有可访问名称和 tooltip。

## 安全模型

- **Markdown**：`react-markdown` + `remark-gfm`，**不启用 `rehype-raw`**，`skipHtml` 丢弃内联 HTML；原始 `<script>`/`<img onerror>` 不进入 DOM。补充自有的 `a`、`img`、`pre`、`code`、`table` 渲染器。
- **URL 白名单**：只允许 `http:`、`https:`、`mailto:`、`tel:` 与 `#` 片段；`javascript:`/`data:` 等链接渲染为纯文本。外链统一 `target="_blank" rel="noopener noreferrer"`。
- **远程图片不自动加载**：Markdown 图片语法渲染为“图片：alt”链接 chip（仅用户点击才可能打开），避免消息内容触发外部请求/像素追踪；没有 `<img>` 自动加载。
- **代码高亮**：`rehype-highlight` 只做语法着色，输出经 React 文本节点转义，不注入 HTML；代码块复制使用 `navigator.clipboard` + 安全降级。
- **无 `dangerouslySetInnerHTML`、无 `eval`、无 `document.write`、无动态 HTML 拼接**；所有业务文本、工具参数、错误信息经 React 文本节点渲染。工具参数/结果用 `<pre>` 文本展示，不解析为 HTML。
- **主题引导脚本**是 `index.html` 中唯一内联脚本，只读取 `localStorage` 固定键并写入 `data-theme`，不读取 URL/消息数据；Python 测试断言其不含 `innerHTML`/`eval`/`fetch` 等。
- **本地边界**：前端只访问同源 `/api` 与 `/static`；FastAPI 侧 Host/Origin/`Sec-Fetch-Site`/body 限制仍生效，静态资源同样受保护。没有第三方分析、遥测、远程字体或 CDN。
- 回归：`Markdown.test.tsx`（XSS 语料、白名单、远程图片、代码复制）、`test_local_security.py`（静态资源 loopback 防护）、`test_local_web_ui.py`（bundle 本地化/无 sourcemap/无旧资源）。

## 可访问性

- 地标：`aside` 侧栏、`header` 顶栏、`main#conversation-region`、`nav[aria-label="会话列表"]`、`role="log"` 对话记录；侧栏/Inspector 标题层级明确。
- 跳转链接：首个可聚焦元素为“跳到对话内容”，Enter 后聚焦 `main`（不改变 hash，避免与会话深链冲突）。
- 键盘：所有交互可 Tab 到达，`focus-visible` 清晰；`Ctrl/Cmd+K` 聚焦搜索；Composer 支持 IME 安全 Enter 与显式换行；Radix Dialog/AlertDialog/DropdownMenu/Tabs 提供焦点陷阱、Escape、方向键与恢复焦点；关闭按钮不自动弹出 tooltip 干扰。
- 语义与状态：状态点带 `role="status"`/`aria-live="polite"` 的文本标签；审批区有隐藏 live 计数播报；上下文进度条与 Inspector 进度条为 `role="progressbar"` 并带 `aria-valuenow`；工具卡使用 `aria-expanded`/`aria-controls`；纯图标按钮具备中文 `aria-label`。
- 对比度：正文/辅助文本 token 按 WCAG AA 设计；禁用态不依赖颜色单独表达；状态同时有图标/文字。
- 自动化：`e2e/a11y.spec.ts` 对欢迎页、对话页、审批等待、Inspector 执行 `@axe-core/playwright`（WCAG 2 A/AA）扫描，过滤 `serious`/`critical` 为 0；移动端与浅色主题通过 E2E 检查无横向溢出与主题切换可读性。

## 测试策略

| 层       | 工具                                          | 覆盖重点                                                                                                                                                                                                                                                                                                                                              |
| -------- | --------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 纯逻辑   | Vitest                                        | 流协议解析/事件分类、线程 reducer（snapshot/live/refresh/审批/状态）、API 客户端错误归一/网络/取消/204、格式化/消息块/键稳定/分组                                                                                                                                                                                                                     |
| 组件     | Vitest + Testing Library + user-event         | Markdown 安全与代码复制、工具卡 5 种视图与折叠/自动展开/截断/安全链接、审批区（多审批、busy、禁用、去重标题）、Composer（IME、Enter/Shift/Ctrl、排队、恢复、禁用原因）、PendingInputsBar、侧栏搜索/分组/菜单/空态/错误态、顶栏状态/上下文/菜单、Inspector 概览/标签/终止确认/禁用态/健康错误、子代理只读对话框、Thread 欢迎/错误/流式/中断/长历史窗口 |
| 端到端   | Playwright + Chrome/Chromium + fixture server | 草稿→换行→首条消息→GFM/代码复制→刷新恢复；流式取消→中断保留→继续；错误 toast→继续对话；审批允许（等待态/无流式指示/参数/结果/完成）/拒绝（错误卡/不执行）；搜索/复制 ID/删除确认/失效深链；超长会话标题不撑破侧栏；移动端抽屉/审批/Inspector/无溢出；浅色主题持久化与代码块；axe 扫描、跳转链接、建议填充不自动发送                                   |
| 后端集成 | pytest                                        | `test_local_web_ui.py`：构建产物完整性/本地资源/旧资源 404/关键契约标记；`test_local_security.py`：静态资源仍受 loopback/跨站防护；`test_local_server.py`：真实 FastAPI 托管构建产物                                                                                                                                                                  |

测试运行：

```bash
pnpm test            # 67 passed（15 文件）
pnpm e2e             # 12 passed；自动启动 fixture server 并等待 /api/health
```

E2E fixture 的设计：

- `e2e/fixture_server.py` 使用真实 `LocalRuntime`/`create_app`/JSONL/SSE/审批 broker，只替换 `LlmAdapter` 为脚本化 `FixtureAdapter`；`save_note` 是真实注册的非只读 domain 工具，审批/执行/展示卡全部走真实链路。
- 脚本按最后一条消息决定行为：默认返回含标题/列表/表格/代码块/引用的 GFM；包含“保存/笔记/tool”返回 `save_note` 调用；包含“慢/slow”输出一段后等待取消；包含“错误/error”返回 `FINISH(Error(...))`；工具结果后回复“已保存。/已拒绝保存。”。因此 E2E 不依赖外网、密钥或随机模型输出。
- 每个 Playwright 测试用独立 browser context（独立 localStorage）；fixture 数据在测试进程生命周期内共享，所以测试用唯一提示词/会话标题避免互相依赖。

真实模型/Chrome 验收不使用这套夹具模型，结果与原始观察记录在 [harness-verification.md](../docs/harness-verification.md)；自动测试不调用付费 API。

## 构建与交付

- Vite `base` 在生产为 `/static/`，开发为 `/`；`build.outDir = ../src/bookfriend/local/web`，`emptyOutDir: true`，生成 `index.html`、`favicon.svg`、`assets/index-<hash>.js` 与 `assets/index-<hash>.css`。**构建产物提交进仓库**（Playwright 与 Python 测试直接托管它们，安装后无需 Node）。
- `index.html` 中 favicon 经 `%BASE_URL%` 解析为 `/static/favicon.svg`；FastAPI 的 `/static` 挂载指向 `web/` 根，根路由 `/` 返回 `index.html`。
- 实测构建体积（2026-12-19）：JS 865.92 KB（gzip 262.93 KB）、CSS 54.92 KB（gzip 11.23 KB）。应用是本地单页工作台，React 19 + Radix + react-markdown/highlight.js 形成单个依赖较重的块；本地回环加载无网络延迟，暂不做路由级拆包。`vite.config.ts` 将 chunk 警告阈值设为 1 MB 并据此记录预算；若超过需拆分 Markdown/highlight 或改为按需加载，而不是静默忽略。
- `npm`/`pnpm` 锁文件为 `frontend/pnpm-lock.yaml`；CI 使用 `pnpm install --frozen-lockfile`，构建后 `git diff --exit-code -- ../src/bookfriend/local/web` 检查产物是否与源码同步。
- Python wheel 通过 `pyproject.toml` 的 `package-data = ["web/*", "web/assets/*"]` 打包静态资源；轮子实测包含 `index.html`、`favicon.svg`、JS 与 CSS。
- 后端 `create_app` 在 `web/` 缺失时返回安装提示 JSON（开发态无构建产物时不会崩溃）。

## 借鉴与取舍（成熟项目参考）

| 来源                                                                          | 借鉴                                                                                           | 未照搬                                                                                  |
| ----------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| [Vercel chatbot](https://github.com/vercel/chatbot)                           | 工具卡折叠/自动展开、侧栏会话分组与搜索、贴底滚动与“新消息”提示、Playwright 配置结构           | Next.js/AI SDK 依赖与云端模型网关；本地工具链与 FastAPI 契约不同                        |
| [assistant-ui](https://www.assistant-ui.com/docs)                             | 审批卡片停在输入区上方、resumable stream 的快照+增量思路、滚动锚点与草稿恢复的交互模型         | 其运行时/消息原语与 React Server Components 假设；本项目保留自己的纯 reducer/SSE 控制器 |
| [LibreChat](https://github.com/danny-avila/LibreChat)                         | 审批/工具调用分级与风险徽章、设置与主题切换的可访问实现、Mock LLM 式 E2E 思路                  | 多用户/账号/网关体系与本分支定位冲突；不引入其 Redux/Recoil 状态                        |
| [LobeHub DESIGN.md](https://github.com/lobehub/lobe-chat/blob/main/DESIGN.md) | 语义 token、4px 栅格、focus-visible、减少动效、明暗双主题的对比度纪律                          | 设计 token 数值与本项目“ink & paper”配色不同；不复制其品牌资产                          |
| [Open WebUI](https://github.com/open-webui/open-webui)                        | Vite 构建 + FastAPI 托管静态资源的本地交付方式、Markdown 安全渲染的注意事项（图片/链接白名单） | Svelte 实现与多用户/插件生态；本项目用 React + 自有 sanitizer 策略                      |
| [Continue](https://github.com/continuedev/continue)                           | 工具调用/结果的专用卡片（diff、终端、文件读取等）与可展开详情的信息密度                        | IDE/编码代理功能（shell/PTY/apply_patch 等）不属于本分支通用内核                        |

核心判断：**交互模式学成熟产品，状态与传输自己实现**，以便与本地 FastAPI/SSE/审批/恢复语义严格对齐；不引入 TUI、IDE 或插件系统能力。

## 已知边界

- 后端暂无会话重命名/PATCH 接口，因此不提供改名；标题由首条用户消息派生。
- 会话快照是全量历史，没有后端分页；前端只做 200 条窗口渲染，长会话首帧/重连的 JSON 体积仍随历史线性增长（见验证文档的规模基线）。
- 子代理记录是打开时拉取的只读快照，不支持直接输入/继续；没有子代理实时流，只有里程碑刷新。
- 服务端未提供 job 输出/退出码读取接口；任务页展示状态、进度详情与终止，不展示完整输出。
- 实时 `reasoning` 增量不显示，只在落盘的 assistant 消息中显示完成的思考过程（避免把未完成的推理碎片当结论）。
- 取消时若模型只产出了隐藏 reasoning、还没有任何可见文本，则没有可保留的半成品，会话回到 idle 且不产生中断消息；出现可见文本后取消才会得到“已中断的回复（未完成）”。真实模型也可能把冗长的分析文字写进可见内容或思考块，这是 provider 输出行为，前端只负责折叠/展示。
- Markdown 远程图片按链接呈现，不自动加载；若未来要支持内联图片，需要明确隐私选项与代理/白名单设计。
- SSE 断开期间 composer 禁用；这段时间服务端若发生快速错误，恢复连接后的 snapshot 不包含临时 error 帧（视图仍会显示用户消息与空闲状态）；这是有意选择“禁止在断线窗口发送”的剩余边界。
- 仅中文界面（`lang="zh-CN"`），未做多语言框架；未提供 PWA/离线缓存；不声明支持旧版浏览器（依赖现代 Chromium/Firefox/Safari）。
- 自动 E2E 只使用脚本化 fixture 模型；真实 MiMo/DeepSeek 验收需要本地 `.env` 并手工执行（记录见验证文档），不进入 CI 或自动测试。
- 单包体积 ~866 KB（gzip ~263 KB）；本地离线加载可接受，但若继续增加编辑器/Mermaid 等重依赖，应拆包。

## 截图

截图由真实 Chrome 对构建产物拍摄，内容来自本地真实模型（MiMo）验收会话；未使用设计稿或合成图。文件在 `docs/screenshots/`：

![桌面端深色对话与工具审批](../docs/screenshots/desktop-chat-dark.png)

![审批区与工具卡](../docs/screenshots/desktop-approval-dark.png)

![运行状态 Inspector](../docs/screenshots/desktop-inspector.png)

![浅色主题](../docs/screenshots/desktop-light.png)

![移动端审批](../docs/screenshots/mobile-approval.png)

![移动端对话](../docs/screenshots/mobile-chat.png)

## 维护清单

- 新增 API 字段：先更新 `api/types.ts` 与 `test/factories.ts`，再改 reducer/组件与测试；同步更新根 README 的 API 列表与验证文档。
- 新增工具结果视图：在 `components/tool/ToolViews.tsx` 添加解析与渲染，在 `ToolCard.test.tsx` 加正反例（含不安全 URL/截断），并更新 `lib/labels.ts` 的摘要；仍不得注入 HTML。
- 新增交互/组件：优先复用 `components/ui` 与语义 token；补 Vitest 交互测试；涉及真实流/审批/滚动/移动端时补 Playwright。
- 改前端代码后：`pnpm format && pnpm lint && pnpm typecheck && pnpm test && pnpm build`；运行 `pnpm e2e`；检查 `git diff` 中构建产物与源码一致。
- 改 SSE/视图字段：检查 `stream.ts`、`threadReducer.ts`、`useThread.ts` 与 `test_local_sse.py` / `test_local_presentation.py`；保持“快照 + seq 增量 + 合流刷新”模型，不要在每帧做全量 GET。
- 改主题/token：同时检查深浅两套主题、代码块、工具卡、审批卡与 `a11y.spec.ts` 的 axe 扫描；不要新增远程字体/CDN。
