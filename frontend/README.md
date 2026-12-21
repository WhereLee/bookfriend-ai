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
pnpm test         # Vitest + jsdom + Testing Library（50 个测试 / 13 个文件，约 10–12s）
pnpm e2e          # Playwright 真实浏览器 E2E（9 条 / 6 spec；含书友 novel.spec；fixture server 用脚本化 LLM，不访问外网）
```

> **E2E 状态（M2 后）**：`playwright.config.ts`、`frontend/e2e/`（6 个 spec / 9 条用例；M2 新增 `novel.spec.ts` 3 条）与 `fixture_server.py`；`pnpm e2e` 使用真实 FastAPI + `LocalRuntime` + SSE + 脚本化 `FixtureAdapter`（默认系统 Chrome，CI 用 `PLAYWRIGHT_CHANNEL=chromium` 与 Playwright Chromium），不访问外网/不调用真实付费 API；fixture 已自动挂载 `/api/novel`，临时数据目录用后清理。固定 `E2E_DATA_DIR` + global teardown；旧 axe 稳定态 10 扫描、skip link/landmark 与界面基调/审批/中断/草稿重试由旧 E2E 回归（M2 未重跑旧 6 条）；`novel.spec.ts` 覆盖上传/序/切章/刷新恢复/axe、移动端 390×844 抽屉/切章/无横向溢出、自定义样例失败重试/学习/全局复用/移除后再需样例。**自动测试不调用真实付费 API**。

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
│  ├─ App.tsx                  # 组合根：路由/会话生命周期/待发送握手/删除确认/快捷键
│  ├─ api/
│  │  ├─ types.ts              # 与 FastAPI 对齐的 DTO 与 SSE 帧类型
│  │  └─ client.ts             # fetch 封装、错误归一（detail/error{code,message,retryable}）、Abort 处理
│  ├─ features/
│  │  ├─ thread/               # 线程视图、SSE 控制器、纯 reducer、流协议、消息、审批输入条、Composer
│  │  ├─ sessions/             # 侧栏（搜索/分组/会话操作/模型状态）、顶栏（动态状态/停止/压缩菜单）
│  │  └─ runtime/              # 运行状态 Inspector（概览/子代理/任务）与子代理只读对话框
│  ├─ components/
│  │  ├─ ui/                   # Button/Badge/Dialog/AlertDialog/DropdownMenu/Tabs/Tooltip/Toast/Spinner/CopyButton…
│  │  ├─ markdown/             # 安全 Markdown、代码高亮与复制、思考过程（生成中展开/折叠）
│  │  ├─ tool/                 # ToolCard/ToolViews（generic/diff/read/search/terminal/web）、ApprovalTray
│  │  └─ ErrorBoundary.tsx
│  ├─ hooks/                   # useMediaQuery、useTheme、useDraft（逐会话 localStorage 草稿）
│  ├─ lib/                     # 纯工具：format、messages、labels、storage、clipboard、json、constants
│  └─ styles/index.css         # 设计 token、base、组件与 Markdown/工具/响应式样式
├─ tests/                      # Vitest 测试：setup + support/（factories/fixtures/app harness）+ lib/api/components/features
└─ e2e/                        # Playwright：chat/interrupt/approval/shell/quality 5 spec（6 条）+ helpers.ts + fixture_server.py
```

分层约束：

- `api/` 只做 HTTP 与类型；视图组件不直接 `fetch`。React Query 只负责 `health`、`sessions` 与子代理详情，线程状态由 `features/thread/useThread` 单一控制器拥有，避免两份会话快照互相覆盖。
- `threadReducer` 是纯函数；`stream.ts` 是不依赖 React 的协议解析/事件效果分类，便于单测和回放。
- `components/ui` 不感知业务；业务组件通过 props 接收数据和回调。`Inspector` 只读 props，不发起请求。
- 只有 `SubagentDialog` 在组件内用 `useQuery(["subagent", …])` 拉取打开时的只读快照（它按需、模态且与主线程状态解耦）。

## 书友（M2，小说上传/书架/阅读/规则）

- **入口/模式**：聊天侧栏“新对话”下“书友”按钮（`aria-label="书友：小说阅读"`、`[data-novel-entry]`）；移动端顶栏“打开书友”图标。`App` 用 `?view=novel` + 全屏 overlay 打开；聊天壳 `inert` 保持挂载（SSE/草稿不中断）；关闭回聊天保留 hash/状态；书友打开时 Ctrl/Cmd+K 不触发聊天搜索；焦点进入工作区/关闭后回入口。
- **工作区**：桌面左栏 280px（书友/返回对话/上传小说/规则库/书架/按卷目录/主题）+ 阅读器；窄屏左栏入“书架与目录”抽屉、阅读区全宽；正文保留行空白、连续空行合并、纯文本段落（无 HTML 注入），无固定截断；选择 `{bookId, seq}` 存 `local-harness:novel:selection`，`?view=novel` 用于刷新恢复。
- **上传/格式兜底**：两步弹窗（`.txt` ≤32 MiB、书名/作者/编码；`NEEDS_CHAPTER_FORMAT` → “需要第一章标题写法”输入样例；失败内联可重试/上一步，busy 禁关；成功 toast、选中新书第一章、规则写全局库）。规则库分“已学习/内置”，仅用户规则可移除（确认弹窗）。
- **已知边界**：书架移除菜单未做（`DELETE /api/novel/books/{id}` 已有 API 测试）；无阅读进度/书签/字号/搜索/检索；整文件上传无进度百分比；章节识别边界沿用 M1；全章一次渲染；无 novel Vitest 文件（E2E + 定向 API + lint/typecheck 覆盖）；旧 50 Vitest 全量与旧 6 E2E 未重跑（旧 13 相关例通过）。设计见 [M2-前端接入设计](../docs/M2-前端接入设计.md)，验证见验证文档 §2.7。

## 数据流与状态模型

### 启动与路由

1. `GET /api/health` 与 `GET /api/sessions` 并发加载；引导页期间不渲染壳层。
2. 路由优先级：`#<sessionId>`（存在于列表）→ 最近更新的会话 → 空草稿（欢迎页）。失效 hash 会 toast 提示并回退到最近会话；`hashchange` 支持前进/后退/手工修改 hash。
3. 选中会话时写入 `history.replaceState`（不污染历史栈），删除/新对话清空 hash。
4. 首次发送才 `POST /api/sessions`（懒创建草稿），避免旧 UI 一打开就产生空会话；欢迎页不会自动建会话。

### 线程控制器（`useThread`）

- 先 `GET /api/sessions/{id}` 得到初始视图，再打开 `EventSource /api/sessions/{id}/events`。
- SSE 协议：首帧 `snapshot`（带 `eventCount` 与 `streamSeq`）+ 后续 `seq` 单调帧：`live`（文本增量）、`event`（持久化事件）、`status`、`approval`/`approval_resolved`、`job_event`、`subagent_event`、`error`/`warning`、`closed`；慢订阅溢出会收到 `SSE_OVERFLOW` 并触发重连。
- 去抖刷新：持久化事件（`user/message`、`assistant/message`、`tool/call|result`、`turn/end`、压缩等）合流为一次 `GET` 刷新（60ms 窗口），不会为每个文本增量重新拉全量会话；`live` 增量只做 reducer 追加。
- 双水位与刷新守卫：后端 `snapshot.eventCount=P` 是已反映进 `messages`/`presentations`/`usage`/`interruptedDraft` 的事件前缀长度（提交与发布之间的窗口可暂时小于 `session.seq`，静止后相等），`snapshot.streamSeq` 是全局一致水位，SSE 只发送 `seq > snapshot.streamSeq` 的帧。前端 reducer 维护 `streamSeq`（已应用帧最高 seq）与 `viewSeq`（最近采纳视图的 `streamSeq`）：`refresh` 结果旧于 `viewSeq` 丢弃；领先于 `streamSeq` 时采用其 `liveText` 并抬升水位；本地帧领先时保留本地 live 文本，仅采纳视图字段并推进 `viewSeq`。`snapshot` 以 `liveText` 重置本地 live 缓冲并初始化两水位，避免断线重连重复文本/丢半成品/旧刷新覆盖新状态。
- 重连：手动退避 `1s → 8s`，`SSE_OVERFLOW` 直接重连；`closed` 停止并显示手动“重新连接”横幅。连接不是 `live` 时禁止发送（Composer 显示原因），防止错误事件在重连窗口丢失。
- 写入动作（发送、取消、恢复、压缩、审批、终止任务）带独立 busy 集合与错误 toast；`409 APPROVAL_NOT_PENDING` 视为陈旧并触发刷新。

### 首条消息握手（避免“太快而错过事件”）

草稿发送时先把文字清空并把消息暂存在 `pendingSend`：创建会话 → 激活会话并等待首个 snapshot + SSE `live` → 再 `POST /messages`。这样即使是立即失败的请求，其 `error` 帧也一定落在已订阅的 SSE 连接上，不会出现“用户消息已入会话、错误却丢失”的竞态；若 3s 内实时连接尚未就绪则回退直接发送，发送失败会把文本恢复到该会话草稿。E2E `chat.spec.ts` 覆盖脚本化发送失败→toast→草稿保留→重试成功，以及运行错误 toast 后继续对话；3s 回退与导航取消清理当前无直接自动化断言，见下“明确未覆盖”。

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

- **当前自动化（T3-P3 已恢复）**：`e2e/quality.spec.ts` 在真实浏览器中回归界面基调（非营销首屏、无渐变/旧金色、空闲无遥测/口号、无 `.brand-mark`/`.welcome-grid`、消息头仅模型名、无字符计数、`.composer-dock` 无审批）与欢迎/对话/审批/运行状态四态 axe（serious/critical=0）；`Sidebar`/`Topbar` 组件测试保留空闲无常驻状态/无事件计数断言；`shell.spec.ts` 覆盖移动端抽屉/审批/Inspector 无横向溢出、长标题、浅色持久化与 Ctrl+K。跳转链接/地标等旧 `a11y.spec.ts` 细项未单列进 6 条 E2E，属已知覆盖缺口。
- 真实 Chrome + MiMo 截图（2026-12-19）为早期界面重做阶段历史记录；`docs/screenshots/` 7 张保留作历史参照，非当前 R2/F2/F3/B1/B2 后构建的逐像素截图；当前 axe 结果以 `quality.spec.ts` 为准。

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
- 语义与状态：动态状态行（生成中/等待审批/待恢复/压缩中/模型未配置/断线）使用 `role="status"`/`aria-live="polite"` 的文本标签；空闲时不渲染常驻 live 区域；审批区有隐藏 live 计数播报；Inspector 上下文进度条为 `role="progressbar"` 并带 `aria-valuenow`；工具卡使用 `aria-expanded`/`aria-controls`；纯图标按钮具备中文 `aria-label`。
- 对比度：正文/辅助文本 token 按 WCAG AA 设计；禁用态不依赖颜色单独表达；状态同时有图标/文字。
- 自动化：Testing Library 断言主要 `role`、3 类 aria 状态（`aria-current`/`aria-disabled`/`aria-valuenow`）、键盘焦点（Ctrl+K 搜索聚焦）与工具卡展开行为；`e2e/quality.spec.ts` 覆盖欢迎/对话/审批/运行状态四态 axe（serious/critical=0）与界面基调；`shell.spec.ts` 覆盖移动端抽屉/审批/Inspector 无横向溢出、长标题、浅色主题持久化与 Ctrl+K。跳转链接/地标等旧 a11y 细项未纳入当前 6 条 E2E，记为已知缺口。

## 测试策略

| 层       | 工具                                  | 覆盖重点                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| -------- | ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 纯逻辑   | Vitest                                | 流协议解析/事件分类、线程 reducer（snapshot/live/refresh 三态/seq/迟到帧/审批/状态）、API 客户端错误归一/网络/取消/204、共享消息投影（投影 key 间接断言）、`messageWindow`（200 条尾部窗口/隐藏计数）与 `visibleInterruptedDraft`（流式隐藏/非流式显示）纯函数断言、格式化/标签/审批摘要/副作用徽章、会话状态与禁用原因矩阵                                                                                                                                                                                                                                                   |
| 组件     | Vitest + Testing Library + user-event | Markdown 安全与代码复制、ToolViews 各卡片/折叠/自动展开/截断/安全链接/无 raw HTML、审批区（参数、忙态、允许/拒绝、空态）、Composer（IME、Enter/Shift/Ctrl、排队、恢复、禁用原因）、侧栏搜索/分组/菜单/空态/错误态/缺失事件计数、顶栏动态状态/队列/菜单、Inspector 概览/标签/终止确认/禁用态/健康错误、子代理只读对话框、Thread 欢迎/错误/流式文本/流式中隐藏草稿/工具审批占位/空 running 占位唯一、**实时思考过程展开/手动收起/回答开始自动折叠**、AppFlows（审批失败保留与 `APPROVAL_NOT_PENDING`、会话级刷新与 busy 隔离、失败发送恢复原草稿、首条握手、Ctrl+K 移动端抽屉） |
| 端到端   | Playwright（已恢复：6 条 / 5 spec）   | 首条消息/Markdown/代码复制/刷新恢复；脚本失败草稿保留→重试与运行错误 toast→继续；慢流停止→中断→继续；审批允许一次/拒绝（`APPROVAL_REJECTED`+续答）；深链/非法 hash、Ctrl+K、长标题、移动端抽屉/审批/Inspector、浅色持久化；欢迎/对话/审批/运行状态四态 axe serious/critical=0 与界面基调反回归。fixture 用真实 FastAPI/`LocalRuntime`/SSE + 脚本化 LLM，不访问外网；`pnpm e2e` 默认系统 Chrome，CI 用 `PLAYWRIGHT_CHANNEL=chromium`                                                                                                                                           |
| 后端集成 | pytest                                | `test_local_web_ui.py`：构建产物完整性/本地资源/旧资源 404/关键契约标记；`test_local_security.py`：静态资源/顶层导航仍受 loopback/跨站防护；`test_local_http_sse.py`：真实 uvicorn SSE、snapshot 重连与审批流；`test_local_view_model.py`：视图字段/`eventCount` 前缀与水位一致性                                                                                                                                                                                                                                                                                             |

### 当前单元/组件测试栈（T3-P2）

- 位置与规模：`frontend/tests/`（13 个测试文件 / **50 个用例**；**2,098 测试 LOC**；`tests/setup.ts` + `tests/support/` 共 **518 行**；M2 未新增；批准上限 ≤50 例/13 文件/≤2,100 测试 LOC/support ≤520）；E2E 9 条/6 spec/598 LOC/support 385（M2 新增 `novel.spec.ts` 3 条/197 LOC）；不保留 `src/**/*.test.tsx` 或旧 `src/test/`。
- 运行：`pnpm test`（`vitest run`，jsdom + Testing Library + jest-dom）；P4 时 49 例 10 连跑 10/10（wall 10.65–11.78s）；P5 后 50 例 **3 连跑 3/3**（wall 10.85–11.54s；≤12s 目标；无 flake）；CI 在 Typecheck 后执行 `pnpm test`，Build 与 `git diff --exit-code -- ../src/bookfriend/local/web` 新鲜度检查保留；另有 Chromium `e2e` job。
- 覆盖映射（对旧 164 例精选/合并/重写，不逐条复制）：F1 状态/禁用原因/tone/连接/压缩/健康 → `sessionState` + 组件 wiring；F2 共享消息投影、隐藏 tool-result、孤儿工具、ToolViews 各卡片/安全 URL/无 raw HTML → `helpers` + `ToolViews` + `Markdown`；F3 审批失败保留/`APPROVAL_NOT_PENDING`、会话级刷新与 busy、发送/草稿目标、首条握手、**3s 回退与导航清理**、桌面/移动 Ctrl+K 唯一搜索 → `AppFlows` + `Topbar` + `Composer` + `sessionState`；R2-A/B/D：`streamSeq`/`viewSeq` 双水位刷新守卫、seq 去重、迟到帧、snapshot 重置、本地无 seq 审批、持久化标题唯一与空 running 占位 → `threadReducer` + `Thread`；长历史窗口/中断草稿显示纯函数 + **205 条窗口/“显示更早消息”DOM** → `helpers` + `Thread`；P5 **实时思考过程**：`liveReasoning` 累积/clearLive/status/refresh、Thread 思考期展开→手动收起→回答开始自动折叠→回答期开合 → `threadReducer` + `Thread`。
- 不复刻/未纳入：旧组件状态穷举与快照式断言、部分适配器内部分支、旧 `src/test/` factories、旧独立 `a11y.spec.ts` 细项；跳转链接/地标已并入 `shell.spec.ts`/`quality.spec.ts` 断言，不再单列 spec。
- 明确未覆盖（E2E/边界）：3s 首帧回退/导航清理与 205 条窗口/“显示更早消息”DOM 仅在 Vitest/组件层断言（未在真实浏览器 E2E 重测；3s 用 3000ms timer 捕获手动触发，不真等 3s；导航用例未显式再断言 composer enabled）；P5 思考过程实时展开/自动折叠由 Vitest + 2 次真实 MiMo 浏览器验证，fixture 无 reasoning、未进 E2E；两次真实短回复的 35ms 轮询未抓到 `liveText` 流式中间帧，回答期自动折叠精确转换由 Vitest 覆盖；重连/刷新不重放实时 reasoning 增量（最终消息保留折叠推理）；无全局“始终不自动展开”偏好（仅每块手动收起）；axe 仅扫描稳定态（10 扫描；扫描前等待有限 CSS transition 完成；一次早期运行在 150ms 主题过渡瞬间看到活动行时间 4.36:1，稳定态通过，记录为过渡观察非稳态违规）；best-practice 三规则在 E2E welcome 常驻 + 仓库外 6 状态探针 0；未测多浏览器/多视口矩阵；真实工具/审批/压缩/故障切换未重跑；E2E 不覆盖真实付费模型；真实模型证据的 `ok` 是宽松非空检查，成功以回复/截图/0 error 人工确认。
- B1 已删除的死导出（`isTextDeltaKind`/`truncateMiddle` 等）不做断言；`ToolViews` 内部适配器只经 `ResultViewBody`/`CallViewBody`/`ToolCard` 行为覆盖。
- E2E 6 条、axe/基调/landmark 回归已恢复/加固（`pnpm e2e`）；2026-12-20 真实模型有界验证（mimo 主路由 33.87s、deepseek 回退路由 1.05s、主路由传输失败自动回退 28.7s、P5 思考过程显示 2 次）与历史验收、未覆盖边界见 [harness-verification.md](../docs/harness-verification.md)；自动测试不调用付费 API。

### E2E 现状（P4 加固）

- `playwright.config.ts` + `e2e/fixture_server.py` + 6 个 spec（旧 5：`chat` 2、`interrupt` 1、`approval` 1、`shell` 1、`quality` 1；M2 新 `novel.spec.ts` 3），共 **9 条 / 6 spec / 598 spec LOC**；support **385 行**（`fixture_server.py` 298 + `helpers.ts` 77 + `global-teardown.ts` 10；config 51 另计；M2 预算 ≤9/6/800/450）。fixture 使用真实 `LocalRuntime`/SSE/审批 broker + 脚本化 `FixtureAdapter`，已挂载 `/api/novel`（临时数据目录用后清）；首次匹配“请模拟发送失败”的 `POST /messages` 由 ASGI 包装返回 500。
- 配置：单 worker、`retries` 本地 0 / CI 1、45s 超时、html+list 报告、失败 trace/screenshot、`E2E_PORT` 默认 8231、`reuseExistingServer: false`、固定 `E2E_DATA_DIR`（默认 `%TEMP%\bookfriend-e2e-data`；fixture 启动前清旧、正常退出清、`globalTeardown` 兜底；硬杀最多留单个固定空目录，下次运行启动清、不按轮累积；非 `bookfriend-e2e-` 前缀自定义目录保持旧语义；隔离成立、不入仓库/`.env`/`data`，非产品/安全；可安全手动删除 `%TEMP%\bookfriend-e2e-*`；CI Linux 未单独演练）；默认 `channel=chrome`，CI 设 `PLAYWRIGHT_CHANNEL=chromium` 并使用 `pnpm exec playwright install --with-deps chromium`。
- 覆盖：首条消息/Markdown/代码复制/刷新恢复；发送失败草稿保留→重试与运行错误 toast→继续；慢流停止→中断→继续；审批允许一次/拒绝（结果卡片、`APPROVAL_REJECTED`、模型续答）；深链/非法 hash、Ctrl+K、长标题、移动端抽屉/审批/Inspector/无横向溢出、浅色主题持久化；skip link（首 Tab→Enter 聚焦 main）、desktop/移动抽屉 `nav[aria-label="会话列表"]` 与 main 断言、`bypass`/`landmark-one-main`/`page-has-heading-one` welcome 0；axe 稳定态 **10 扫描**（dark 欢迎/对话/审批/Inspector + light 欢迎/对话/审批 + 390×844 dark 审批/抽屉/对话）serious/critical=0 与界面基调反回归。手开移动抽屉焦点按 V3 现状断言为 Radix 关闭按钮，Ctrl+K 才聚焦搜索。
- 验证：`pnpm e2e` **10 连跑 6/6 通过**（每轮 6/6；测试 20.5–22.2s、wall 21.77–23.60s，≤25s 目标；无 flake、无残留端口/进程）；`PLAYWRIGHT_CHANNEL=chromium` 跑通 6/6 一次（19.7s，wall 20.99s）；teardown 演练：正常/失败 spec 后 temp 0，硬杀最多单个固定空目录、下次清；CI `e2e` job 使用 Chromium + `--with-deps` + 始终上传 report/test-results（`if: always()`；P4 run `50517507560` e2e job success 且 artifact `playwright-report` 216,560 B 上传/下载成功，同轮 frontend freshness 失败已修；修复后 run `50519661352` @ `3fb39c4` 三 job 全绿、artifact 216,731 B 上传/下载成功；记录见验证文档 §2.4/§4；固定目录不适用并发运行）。自动测试不调用付费 API。

## 构建与交付

- Vite `base` 在生产为 `/static/`，开发为 `/`；`build.outDir = ../src/bookfriend/local/web`，`emptyOutDir: true`，生成 `index.html`、`favicon.svg`、`assets/index-<hash>.js` 与 `assets/index-<hash>.css`。**构建产物提交进仓库**（Python 测试直接托管它们，安装后无需 Node；E2E 直接复用提交产物）。
- `index.html` 中 favicon 经 `%BASE_URL%` 解析为 `/static/favicon.svg`；FastAPI 的 `/static` 挂载指向 `web/` 根，根路由 `/` 返回 `index.html`。
- 实测构建体积（2026-12-20 M2 后）：JS `index-D7eDezgB.js` 886.87 KB（gzip 269.06 KB）、CSS `index-D0evK4px.css` 48.24 KB（gzip 10.22 KB）、index.html 1,287 B、favicon 326 B；repo web 与当前源码临时 build 逐字节一致（`1C1041FE28F2`/`6D8C1AF26F58`/`E041645D0F69`）。应用是本地单页工作台，React 19 + Radix + react-markdown/highlight.js 形成单个依赖较重的块；本地回环加载无网络延迟，暂不做路由级拆包。`vite.config.ts` 将 chunk 警告阈值设为 1 MB 并据此记录预算；若超过需拆分 Markdown/highlight 或改为按需加载，而不是静默忽略。**Tailwind 扫描边界**：`src/styles/index.css` 用 `@source not` 排除 tests/e2e 与 `frontend/README.md`；P4 曾因 README 中 “transition” 生成 `.transition` 导致 CSS 哈希漂移/CI freshness 失败，排除后 P4/P5 干净构建均 4/4 一致；其它 frontend 顶层配置仍会被扫描，新增文档/配置词若引入 utility 需更新 `@source not` 并重新构建提交。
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
- E2E 已恢复并加固（6 条/5 spec），仍只使用脚本化 fixture 模型；自动测试不访问外网/不调用真实付费 API。2026-12-20 已做有界真实模型验证（mimo/deepseek chat 各一次 + 主路由传输失败自动回退一次 + P5 思考过程显示 2 次，见验证文档 §2.5/§3）；更完整真实验收矩阵仍需本地 `.env` 手工执行，不进入 CI 或自动测试。
- E2E fixture 数据目录固定为 `%TEMP%\bookfriend-e2e-data`（可由 `E2E_DATA_DIR` 覆盖）：启动前清旧、正常退出清、global teardown 兜底；硬杀最多留单个固定空目录，下次运行启动清、不按轮累积（不写仓库/`.env`/`data`，隔离成立、非产品/安全）。CI Linux 清理未单独演练；可安全手动删除 `%TEMP%\bookfriend-e2e-*`。
- 单包体积 ~851 KB（gzip ~259 KB）；本地离线加载可接受，但若继续增加编辑器/Mermaid 等重依赖，应拆包。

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
- 新增交互/组件：优先复用 `components/ui` 与语义 token；补 Vitest 交互测试（放 `tests/`，不新增 `src/**/*.test.tsx`；当前 50 例/2,098 LOC，新增需置换或扩预算并同步文档/上限）；涉及真实流/审批/滚动/移动端/axe 时补/扩展 `frontend/e2e/` 用例（保持 5 spec/6 用例，当前 401 spec LOC/support 385，上限 450/400，优先置换）。改 `frontend/README.md` 等文档后须重跑 `pnpm build` 并提交 web 产物；README 已从 Tailwind 扫描排除，其它文档/配置若含 utility 词会影响产物。
- 改前端代码后：`pnpm format && pnpm lint && pnpm typecheck && pnpm test && pnpm build && pnpm e2e`；检查 `git diff` 中构建产物与源码一致。
- 改 SSE/视图字段：检查 `stream.ts`、`threadReducer.ts`、`useThread.ts` 与 `tests/test_local_http_sse.py` / `tests/test_local_view_model.py`；保持“快照 + 双水位刷新守卫 + seq 增量 + 合流刷新”模型，不要在每帧做全量 GET。
- 改主题/token：同时检查深浅两套主题、代码块、工具卡、审批卡；`e2e/quality.spec.ts` 的 axe 与基调回归、`e2e/shell.spec.ts` 的浅色持久化/移动端布局需重跑；不要新增远程字体/CDN。
- 改思考过程/流式 reasoning：`live` 的 `reasoning` 累积到 `liveReasoning`，`liveText` 仍只收 `text`；`clearLive`/非 running 状态必须同时清空两者，`refresh` 对称处理；`StreamingMessage` 思考期展开（可手动收起，新 reasoning 不重开）、`liveText` 出现自动折叠（回答期可开合）；最终消息 `ReasoningBlock` 默认折叠；改 `Thread.tsx` 的 streamVersion 需同时含两者；补 `Thread`/`threadReducer` 测试并做真实 MiMo 浏览器验证（fixture 无 reasoning）。
