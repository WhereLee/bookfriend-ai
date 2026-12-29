# 书友记忆管理员独立 Agent 系统架构契约（记忆管理 v1 / Schema v3）

> **迁移提示（2026-12-29，Schema v8）**：本文件成文于 PostgreSQL + pgvector + 本地 ONNX 混合检索时期；现行实现为 **SQLite 单文件（无 FTS5/向量，无 PostgreSQL/pgvector/ONNX 依赖，Schema v8）**，并新增**独立记忆点**一类长期记忆与 6 个记忆点管理工具。现行管理员白名单为 **15 工具 = 13 个管理员专属工具（wiki 页 list/read/update/merge/retire/restore/revert 7 个 + 记忆点 list/read/update/retire/restore/revert 6 个）+ 共享只读 `search_conversation`/`search_wiki`**；书友侧不暴露 13 个专属工具。本文件其余关于 PostgreSQL/9 工具/7 工具/旧检索/旧 Schema 的细节均属历史叙述，以 [memory-system-design.md](memory-system-design.md)、[memory-sqlite-migration.md](memory-sqlite-migration.md) 与当前代码为准；V3 业务语义（证据链、双作用域、explicit 保护、复习/休眠、审批、可恢复遗忘）保持。

> - 地位：在 [memory-coding-spec.md](memory-coding-spec.md)（Spec v2）与 [memory-architecture-v3.md](memory-architecture-v3.md)（V3 增补）之上的**新增架构契约**；Spec v2 / V3 继续管辖书友会话 A、后台整理 B、第三层对话检索与 wiki 存储/检索主体。记忆管理员是**独立于书友对话系统的第三套 Agent 系统**，只共享记忆底座、LLM 运行时与审批基础设施。冲突处以本文件为准。
> - 设计决定：记忆管理**不做**“读者直接编辑 wiki/记忆页”的页面或表单；它是独立的 AI Agent 系统，与书友对话系统（A 主对话 + B 后台整理）并列，有独立入口、独立会话、独立系统提示词与工具集。核心约束：①遗忘只做**可恢复遗忘**（不提供物理删除）；②入口为独立一级“记忆”工作区，作用域可选跨书通用或某一本书；③写操作前展示具体改动预览并由读者确认（复用本地审批）；④复用当前已配置的对话模型与路由；⑤记忆管理员只处理“记忆与对话证据”，**不读取原著正文**；⑥会话/记忆存储边界（§2.1）：管理对话走本地 JSONL 会话存储，不写入 PostgreSQL 记忆库；记忆内容与修订审计在 PostgreSQL，Schema v3 仅扩修订 actor。
> - 反降级红线：记忆管理员所有读写必须显式、可观测、可回滚；记忆系统未启用、服务未就绪、页面越界/不存在、版本冲突、参数非法、存储/模型异常必须显式报错（工具错误码或 HTTP `MEMORY_*` 信封），禁止静默兜底、伪造成功、把管理对话混入书友记忆或检索素材；不改 `harness/`，不新增运行时依赖。

---

## 1. 总体架构增量

| 维度 | 书友对话系统（A + B，不变） | 记忆管理员 Agent 系统（新增） |
|---|---|---|
| 面向 | 读者聊小说、边聊边翻原文 | 读者通过自然语言查看、解释、校正、合并、遗忘与恢复长期记忆 |
| 会话 | `agentKind` 缺省；`?book=` / 无书旧会话 | `agentKind="memory_admin"`；独立入口 `/?memory=1`；独立会话列表 |
| 提示词 | `novel-domain` 书友准则 + `memory-wiki-index` 目录快照 | `memory-admin-domain` 管理员准则 + 动态管理范围；**不注入**书友准则和 A 的目录快照 |
| 工具 | 4 原著只读 + 5 记忆工具（`read_wiki_page/save_memory/search_conversation/search_wiki/search_memory_points`） | 13 个管理员专属工具（wiki 页 7 + 记忆点 6）+ 共享只读 `search_conversation/search_wiki`（共 15 个白名单）；**不暴露**原著工具与 `read_wiki_page/save_memory/search_memory_points` |
| 写入 | `save_memory` 显式保存 / B 后台自动整理 | 5 个管理写工具：改页、合并、遗忘、恢复、回退；全部非只读、写入前走本地审批确认 |
| 作用域 | 书内会话绑定一本书（可含 user 页） | user 作用域会话只管理 `user` 页；book 作用域会话管理该 `book` 页 + `user` 页 |
| 对话存储 | `data/sessions/*.jsonl`，B 对账摄入 `memory_conversations` | `data/sessions/*.jsonl` 同一运行时持久化（SSE/审批复用），**不写入 PG、不被 B 摄入、不进入 A 的 `search_conversation`** |
| 记忆存储 | PostgreSQL `bookfriend_memory`（Schema v2） | 同一 PG 库 Schema v3：仅扩 `memory_wiki_revisions.actor` 允许 `memory_admin`，不新增表/列 |

**不变边界**：不记小说 canon；`user`/`book` 作用域隔离不变；`explicit` 页仍受 B 自动修改保护（但读者可通过管理员明确指令修改/遗忘，经审批）；B 的自动抽取、`search_wiki` 语义、复习/休眠公式不变；第三层 `search_conversation` 仍只检索书友对话原话，绝不被记忆管理员对话污染；原著工具保持现状，不把小说原文索引进记忆。

---

## 2. 会话、路由、提示词与隔离契约

### 2.1 存储决定（“接不接数据库”）

- **管理对话不接 PG**：记忆管理员会话复用 `LocalRuntime` 的 JSONL 会话持久化（`data/sessions/<id>.jsonl`），从而复用事件 append-only、SSE、审批、压缩、模型路由；不新建 PG 会话表，不写入 `memory_conversations`。
- **记忆内容与修订接 PG**：管理员的所有页面变更走记忆域 PostgreSQL 仓储与 `memory_wiki_revisions` 审计（actor=`memory_admin`）；Schema v3 只扩 actor 约束（§3）。
- **隔离**：`ConversationProjector` 对 `agentKind="memory_admin"` 的会话直接返回 0（不落消息、不推进游标、不产生错误），且生命周期传给 `ConversationProjector`/`MemoryServiceFacade` 的会话 ID 列表过滤掉管理会话，使 `pendingIngestSessions` 不把管理会话计为待摄入。因此 A 的 `search_conversation` 与 B 批次天然看不到管理对话。

### 2.2 元数据与 `NovelSessionPolicy`

- 元数据键：`AGENT_KIND_METADATA_KEY = "agentKind"`，唯一合法值 `MEMORY_ADMIN_AGENT_KIND = "memory_admin"`；共享元数据键/管理员工具名/共享上限的规范定义位于叶子模块 `novel_app/shared_contracts.py`（仅依赖 stdlib，不导入任何 `bookfriend` 模块），`memory_admin/constants.py` 与 `policy.py` 重导出同一属性；`memory`/`memory_admin`/`domain`/`policy` 均依赖该叶子而不是互相反向导入。书友会话不带该键（或历史数据无该键）。
- `prepare_metadata(metadata)`：
  - `agentKind` 缺省 → 维持既有行为（校验 `bookId`、丢弃旧 `mode`、保留其他键）。
  - `agentKind` 存在但非字符串 → `LocalValidationError("agentKind 必须是字符串")`；字符串但不是 `"memory_admin"` → `LocalValidationError("agentKind 只能是 memory_admin")`；绝不静默丢弃或改写。
  - `bookId` 沿用既有校验：必须是字符串；非空则必须经 `NovelLibrary.validate_book` 存在（`BOOK_NOT_FOUND` 映射 `LocalError(code="BOOK_NOT_FOUND")`，其他 `NovelError` 映射 `LocalValidationError`）；空串视为未绑定。
  - 管理员会话：有合法 `bookId` → book 作用域；无 `bookId` → user 作用域。不设其他 `memoryScope` 元数据键（避免双写不一致）。
- `is_memory_admin_header(header)`（定义在 `shared_contracts.py`，`policy.py` 重导出）：接受会话 header 对象或 JSON dict（映射），判断其 `metadata["agentKind"] == "memory_admin"`；无法识别/缺失时返回 `False`。
- `view_fields(header)`：
  - 非管理员：保持 `{"bookId": book_id}`（缺失为 `None`），不新增字段。
  - 管理员：`{"bookId": book_id, "agentKind": "memory_admin", "memoryScope": "book" | "user"}`，其中 `memoryScope="book"` 当且仅当 `bookId` 为非空字符串。
- `tool_filter(header)`：
  - 管理员：固定返回 15 个白名单（顺序固定）`MEMORY_ADMIN_TOOL_NAMES`；13 个专属工具 = wiki 页（list/read/update/merge/retire/restore/revert_memory_page）+ 记忆点（list/read/update/retire/restore/revert_memory_point），另含共享只读 `search_conversation`/`search_wiki`。
  - 非管理员：维持“除 `NOVEL_HIDDEN_TOOL_NAMES` 之外的全部已绑定工具”，并**额外排除** `ADMIN_ONLY_TOOL_NAMES`（13 个 wiki 页/记忆点专属工具）；共享只读 `search_conversation/search_wiki` 与书友工具 `search_memory_points` 仍保留。无论 `bind_tools` 是否已调用，非管理员都不得看到管理员专属工具。
- 会话创建（HTTP 复用 `POST /api/sessions`）：`{"metadata": {"agentKind": "memory_admin"}}` 创建 user 作用域管理员会话；加 `"bookId": "<已存在书 id>"` 创建 book 作用域管理员会话。`GET /api/sessions` 列表项与 `GET /api/sessions/{id}` 视图通过 `view_fields` 带出 `agentKind` 与 `memoryScope`（管理员会话）；非管理员不出现这两个键。

### 2.3 提示词上下文

- 新增 `memory_admin/context.py::build_memory_admin_prompt_context(box, *, book_title_resolver=None) -> PromptContext`：`name="memory-admin-domain"`、`order=20`、`interpolate=False`、`channel="memory-admin"`。渲染规则：
  - 非管理员会话（`is_memory_admin_header` 为假）或子代理 origin → 返回 `""`；不抛异常。
  - 管理员会话返回 `MEMORY_ADMIN_SYSTEM_PROMPT`（`memory_admin/prompts.py` 的静态中文常量，`MEMORY_ADMIN_PROMPT_VERSION="memory-admin-v0.1"`）+ 空行 + 作用域/状态行：
    - book 作用域：`当前管理范围：《{书名}》（book_id={book_id}）这本书的记忆页，以及与这本书一起生效的跨书通用（user）记忆页。作用域调整只能在这本书与跨书通用之间进行。`（书名解析失败或为空时用 `book_id` 代替，不抛异常）
    - user 作用域：`当前管理范围：跨书通用（user）记忆页。只能查看、修改、合并、遗忘、恢复或回退 user 作用域记忆页。`
    - 若 `box.settings.enabled is False`：在作用域行后追加 `记忆系统当前未启用：你暂时无法读取或修改任何记忆页；如读者询问，请如实说明记忆功能未启用，不要编造记忆内容。`
- `MEMORY_ADMIN_SYSTEM_PROMPT` 必须明确（中文）：
  1. 身份：你是书友产品里的“记忆管理员”，独立于书友对话；只和读者一起查看、解释、校正长期记忆；你不与读者聊小说内容、不读原著正文、不判断原著事实，只依据记忆页、原话证据与管理对话。
  2. 解释优先：解释记忆时引用页面证据原话（`read_memory_page` 的 `evidence`）与修订历史，不编造依据；用户问“为什么记了这条”时说明来源原话与版本变化。
  3. 修改纪律：只有读者明确要求才修改；调用任何写工具前，必须先在正文说明要改哪一页、改什么、为什么（中文），再调用工具；写工具都会弹出确认卡片，读者同意才生效；工具失败/被拒绝时如实告知，不得声称已改。
  4. 严格按 `page_id` 操作，必须先用 `list_memory_pages`/`read_memory_page` 查明目标与最新 `version`；写工具的 `base_version` 必须来自刚读取的版本；版本冲突（`MEMORY_CONFLICT`）时重新读取再试，不覆盖。
  5. 工具使用：列页/读页用 `list_memory_pages`/`read_memory_page`；找历史原话用 `search_conversation`（book 作用域默认搜当前书，user 作用域或跨书请用 `scope:"all"`）；按主题找记忆页可用 `search_wiki`（仅检索启用/休眠页，不检索已遗忘页）；改标题/摘要/正文/重要度/作用域用 `update_memory_page`；去重合并用 `merge_memory_pages`（必须先读齐所有页并给出 `versions`）；遗忘用 `retire_memory_page`（可恢复，无物理删除）；恢复休眠或已遗忘页用 `restore_memory_page`；把内容改回旧版本用 `revert_memory_page`（仅恢复标题/摘要/正文，作用域与重要度不变）。
  6. 作用域红线：user 作用域会话不能操作任何 `book` 页；book 作用域会话只能操作本书与 `user` 页，作用域只能在本书与 `user` 之间调整；绝不跨书迁移；不记原著设定，不把小说 canon 写进记忆。
  7. 遗忘语义：`retire_memory_page` 后该页不再出现在目录/检索/推荐中但数据、证据与修订保留，可 `restore_memory_page` 恢复；不提供物理删除；读者坚持要“彻底删除”时如实说明只能先遗忘并保留可恢复记录。
  8. 输出风格：简洁、自然、面向读者，中文；不输出开发者术语堆砌或 JSON；涉及修改时先复述读者意图与影响。
- 书友侧抑制：`novel_app/domain.py::_novel_context` 对管理员会话返回 `""`；`memory/context.py` 的 `memory-wiki-index` 对管理员会话返回 `""`（不调用 `render_index`）。书友会话仍按原规则返回书友准则与目录快照。
- 管理员工具不声明 `ToolGuidance`/静态 `PromptSection`（避免污染书友会话系统提示词）；工具说明只在管理员 PromptContext 与工具 schema `description`。
- 模型复用：管理员会话使用 `LocalRuntime` 现有 `route_plan`/当前模型选择与压缩/审批机制，不新增模型配置、不新增依赖。
- `memory_admin/prompts.py` 导出 `MEMORY_ADMIN_SYSTEM_PROMPT`（静态字符串常量）与 `MEMORY_ADMIN_PROMPT_VERSION`（从 constants 引用/同值）；`memory_admin/context.py` 导出 `build_memory_admin_prompt_context`；`memory_admin/tools.py` 导出 `build_memory_admin_tools`。

### 2.4 前端路由与会话隔离

- 顶层路由：`App.tsx` 检查 `window.location.search` 的 `memory=1`；命中时渲染独立的 `MemoryAdminApp`（不再渲染 `NovelApp`），否则渲染 `NovelApp`。书架页头部提供“记忆”按钮（`BookshelfPage` 新可选 prop `onOpenMemory`，`NovelApp` 传入 `window.location.assign("/?memory=1")`）。
- `NovelApp` 的会话分组必须排除管理员会话：`bookSessions` 与 `legacySessions` 均过滤 `agentKind !== "memory_admin"`；`routeNeedsBooks`、hash 恢复与未知会话处理同样忽略管理员会话（管理员会话 hash 只在 `?memory=1` 工作区内解析）。
- `SessionSummary`/`SessionView` 类型追加可选 `agentKind?: string | null` 与 `memoryScope?: "user" | "book" | null`（仅管理员由后端返回）。
- 独立工作区 `MemoryAdminApp`：
  - 入口 `/?memory=1`；先查 `GET /api/health`、`GET /api/sessions`、`GET /api/novel/books`、`GET /api/memory/status`。
  - **未启用显式阻断**：`GET /api/memory/status` 返回 `enabled !== true`（或请求失败）时显示明确中文阻断屏（`data-testid="memory-admin-unavailable"`）：`enabled=false` 时标题“记忆系统未启用”，说明“记忆管理员暂时不可用；书友对话仍可使用，但记忆页的查看与修改已关闭。”；请求失败时标题“记忆状态读取失败”，显示错误说明与“重试”按钮；均有“返回书架”按钮与主题切换；不显示会话列表、不创建会话、不发送消息、不伪装可用。
  - **空态/新对话落地页**：未选会话时显示记忆管理员落地页（`data-testid="memory-admin-landing"`）：标题“记忆管理员”、说明（先看记忆与依据、再给改动预览、确认后才写入、可恢复遗忘）、`select` 可访问名“管理范围”（选项 `跨书通用` + 每本已导入书的 `《书名》`）、主按钮“开始新的记忆对话”；下方“记忆对话”区列出已有管理员会话按钮（可访问名 `打开记忆对话：{title || "新对话"}`，无会话时显示“还没有记忆对话。”）。点击“开始新的记忆对话”后调用 `api.createSession("", { metadata: { agentKind: "memory_admin", ...(选书时带 bookId) } })`，成功后打开该会话并写入 hash（`#<sessionId>`）；创建失败显式 toast，不进入工作区。
  - **会话工作区**：复用 `Workspace` 组件（`brandTitle="记忆管理员"`、`backToShelfLabel="返回书架"`、返回跳转 `/`），侧栏仅列 `agentKind==="memory_admin"` 的会话；新对话按钮返回落地页；会话 hash 仅匹配管理员会话；删除会话走既有确认框。
  - 欢迎语：`welcomeHeading="和记忆管理员聊聊你的记忆"`，说明文字明确“独立于书友对话、只处理记忆与对话证据、不读原著正文”，欢迎建议为 3 条中文示例（如“帮我看看你记得我哪些偏好”“为什么你会记下这一条”“有一条记忆我想忘掉”）。
  - 活动会话上方（`beforeComposer`）显示 `data-testid="memory-admin-scope"`：`当前管理范围：跨书通用` 或 `当前管理范围：《书名》`（书已不在时用 bookId）。
  - 工具准备态中文标签：新增 `MEMORY_ADMIN_TOOL_LABELS` 覆盖 15 个白名单工具（如 `list_memory_pages`→“正在准备查看记忆列表”、`read_memory_page`→“正在准备读取记忆页”、`update_memory_page`→“正在准备修改记忆页”、`merge_memory_pages`→“正在准备合并记忆页”、`retire_memory_page`→“正在准备遗忘记忆页”、`restore_memory_page`→“正在准备恢复记忆页”、`revert_memory_page`→“正在准备回退记忆页”、共享 `search_conversation`→“正在准备检索历史对话”、`search_wiki`→“正在准备检索长期记忆”）；不得回落“正在准备调用”。
  - **写操作审批预览**：`ApprovalTray` 对 5 个管理写工具显示中文结构化预览（`data-testid="memory-approval-preview"`，字段标签+值，不直接把原始 JSON 当主内容）：标题（如“修改记忆页/合并记忆页/遗忘记忆页/恢复记忆页/回退记忆页”）、目标记忆页/版本/新字段/原因/影响提示（遗忘可恢复；回退仅恢复标题摘要正文；合并原页会进入已遗忘可恢复），原始参数放折叠的 `.approval-args`（默认收起）；其他工具（`save_note`、`save_memory`）保持现有审批卡片行为不变。
  - 记忆管理员会话可正常显示工具卡片与结果文本（后端中文 render）；不新增记忆页编辑器或页面内直接改库表单。
  - **E2E fixture 约定（E2E-only，不改生产代码）**：`frontend/e2e/fixture_server.py` 的 `_FakeMemoryService` 实现 `admin_list_pages/admin_read_page/admin_update_page/admin_merge_pages/admin_retire_page/admin_restore_page/admin_revert_page`（固定 fixture 页 `mem_fixture_001`：user/explicit/active/v1/title“阅读偏好”/summary“读武侠最看重人物动机自洽”/正文“读武侠最看重人物前后自洽。”/importance 3）；`FixtureAdapter` 新增触发词：`请看看你记得我什么` → 调用 `list_memory_pages` 参数 `{}`，工具后回复“这是我现在记得的内容。”；`请改掉那条偏好` → 调用 `update_memory_page` 参数 `{"page_id":"mem_fixture_001","base_version":1,"title":"阅读偏好（修订）","summary":"读武侠最看重人物动机前后自洽","reason":"读者说这条记偏了"}`（可慢速分片发送参数以覆盖准备态中文标签），工具后回复“已更新那条记忆。”；假服务 `admin_update_page` 返回 `mem_fixture_001` version=2 的 `WikiPage`（title/summary 应用参数、scope user、bookId None、origin explicit、status active、importance 3）。

---

## 3. Schema v3 与迁移（`MEMORY_SCHEMA_VERSION = 3`）

### 3.1 变更

- `memory_wiki_revisions.actor` CHECK 扩为 `('b_auto', 'explicit_tool', 'system_review', 'memory_admin')`；`action` 仍为 `('create', 'update', 'retire', 'dormant', 'revive')`，不新增 action。
- 不新增表、列、索引；管理对话不进入 PG。`WikiPage`/`WikiRevision`/`MemoryEvidence`/`MemoryOperationInput` 数据类字段不变（仍为现有字段集合）。
- 管理员写入的修订：`update_memory_page` → `action="update", actor="memory_admin"`；`merge_memory_pages` 目标页 → `action="update", actor="memory_admin"`，被合并源页 → `action="retire", actor="memory_admin"`；`retire_memory_page` → `action="retire", actor="memory_admin"`；`restore_memory_page` → `action="revive", actor="memory_admin"`；`revert_memory_page` → `action="update", actor="memory_admin"`。
- B 的 `retire` 对 explicit 保护、`mark_page_dormant`/`revive_page` 的 `system_review` 语义保持不变；管理员可以把 explicit 页作为目标（经审批）。

### 3.2 迁移规则（单事务幂等）

`db.ensure_schema(conn)`：
1. 支持版本集合 `None`、`'1'`、`'2'`、`'3'`；其他版本（如 `'999'`）抛 `MemoryConfigError("记忆库结构版本不受支持")` 且事务回滚、零改表/零数据改动。
2. 全新库（无 `schema_version` 行）：按 v3 完整 DDL 建表（revisions actor 含 `memory_admin`）与全部索引，写 `schema_version='3'`。
3. 当前 `'1'`：依次执行 v1→v2 幂等迁移语句与 v2→v3 迁移语句（drop/re-add `memory_wiki_revisions_actor_check` 含 `memory_admin`），再幂等建表/索引，最后更新为 `'3'`；旧页/修订/证据/消息/游标全部保留。
4. 当前 `'2'`：执行 v2→v3 迁移语句，再幂等建表/索引，更新为 `'3'`；旧数据保留（只放宽 actor 约束）。
5. 当前 `'3'`：幂等建表/索引后直接通过；重复调用无任何数据/约束漂移。

> 本契约已落地：既有 V2/V3 验收测试中的 `schema_version=="2"` 与 `MEMORY_SCHEMA_VERSION==2` 字面量已同步为 `3`，并新增 v1→v3、v2→v3 迁移测试（V2/V3 的功能语义不变）。

---

## 4. 常量登记（`memory_admin/constants.py`）

| 常量 | 值 | 说明 |
|---|---|---|
| `MEMORY_ADMIN_AGENT_KIND` | `"memory_admin"` | 会话元数据 `agentKind` 唯一值 |
| `MEMORY_ADMIN_PROMPT_VERSION` | `"memory-admin-v0.1"` | 管理员提示词版本 |
| `MEMORY_ADMIN_DOMAIN_ID` | `"novel-memory-admin"` | DomainPack id |
| `MEMORY_ADMIN_CONTEXT_NAME` | `"memory-admin-domain"` | PromptContext name |
| `ADMIN_LIST_PAGES_DEFAULT_LIMIT` | `20` | `list_memory_pages` 默认 limit |
| `ADMIN_LIST_PAGES_MAX_LIMIT` | `50` | `list_memory_pages` 最大 limit |
| `ADMIN_PAGE_REVISIONS_LIMIT` | `20` | `read_memory_page` 最近修订条数 |
| `ADMIN_REASON_MAX_CHARS` | `500` | 写操作 `reason` 最大字符数 |
| `ADMIN_QUERY_MAX_CHARS` | `100` | `list_memory_pages.query` 最大字符数 |
| `ADMIN_MERGE_MAX_PAGES` | `8` | `merge_memory_pages` 单次最多合并页数 |
| `ADMIN_TOOL_TIMEOUT_S` | `30.0` | 管理员工具超时秒数 |
| `ADMIN_ONLY_TOOL_NAMES` | 7 元组 | 仅管理员可见的专属工具（见 §2.2） |
| `MEMORY_ADMIN_TOOL_NAMES` | 15 元组 | 管理员白名单（13 专属 = wiki 页 7 + 记忆点 6；+ 2 共享只读） |

管理员工具复用 `memory/constants.py` 的 `B_TITLE_MAX_CHARS=40`、`B_SUMMARY_MAX_CHARS=120`、`B_BODY_MAX_CHARS=6000`、`WIKI_IMPORTANCE_MIN=1`、`WIKI_IMPORTANCE_MAX=5`、`WIKI_IMPORTANCE_DEFAULT=3`、`MEMORY_MS_PER_DAY` 等既有登记；不另写魔数。上述 13 个常量同步登记到 `docs/harness-standards.md` §12。

共享常量归属：`MEMORY_ADMIN_AGENT_KIND`、`ADMIN_ONLY_TOOL_NAMES`、`MEMORY_ADMIN_TOOL_NAMES` 以及被记忆底座校验复用的 `ADMIN_LIST_PAGES_DEFAULT_LIMIT`/`ADMIN_LIST_PAGES_MAX_LIMIT`/`ADMIN_PAGE_REVISIONS_LIMIT`/`ADMIN_REASON_MAX_CHARS`/`ADMIN_QUERY_MAX_CHARS`/`ADMIN_MERGE_MAX_PAGES` 的规范定义在 `novel_app/shared_contracts.py`；`memory_admin/constants.py` 统一重导出（13 个属性值与类型保持本节契约），`memory/repo.py`、`memory/facade.py` 只导入叶子模块，不反向导入 `memory_admin` 包。管理员专属的 `MEMORY_ADMIN_PROMPT_VERSION`/`MEMORY_ADMIN_DOMAIN_ID`/`MEMORY_ADMIN_CONTEXT_NAME`/`ADMIN_TOOL_TIMEOUT_S` 仍直接定义在 `memory_admin/constants.py`。

`memory_admin/__init__.py` 采用 PEP 562 懒加载导出 `build_memory_admin_tools(box)`、`build_memory_admin_prompt_context(box, *, book_title_resolver=None)`、`build_memory_admin_domain(box, *, book_title_resolver=None) -> DomainPack`（`id="novel-memory-admin"`, `name="记忆管理员"`, `order=16`, `tools=...`, `prompt_contexts=(admin_context,)`）；具体 DomainPack 装配在 `memory_admin/assembly.py`（`feature.py` 的 `build_novel_feature` 在 `components.domain` 之后加入 `domains` 元组，共享同一 `box`/lifecycle/router）。导入 `memory_admin` 包或 `memory_admin.constants` 不加载 `tools/context/assembly` 或记忆系统实现。

---

## 5. 仓储 / 门面契约（`memory/repo.py`、`memory/pg_repo.py`、`memory_admin/`、`memory/facade.py`、`memory/lifecycle.py`）

> 模块边界（Pythonic 解耦，不照搬 Java 分层目录）：`MemoryServiceFacade` 定义在 `memory/facade.py`，`memory/lifecycle.py` 只负责装配/启停/组件构建并重导出 `MemoryServiceFacade` 兼容既有导入；`memory_admin/ports.py` 定义 `MemoryAdminService` 与 `MemoryAdminBox` 两个 `typing.Protocol` 端口，管理员工具与提示词上下文只依赖端口，不依赖具体门面或 `memory.lifecycle`；`memory_admin/__init__.py`、`memory/__init__.py`、`novel_app/__init__.py` 均采用 PEP 562 懒加载公共入口，避免为常量或子模块导入而连带加载生命周期/ONNX/工具装配。

### 5.1 访问规则（统一由 `MemoryServiceFacade.admin_*` 校验）

- 令 `bound_book_id` 为管理员会话的绑定书（无则 `None`）。
- 单页可访问当且仅当：`page.scope == "user"`，或（`bound_book_id is not None` 且 `page.scope == "book"` 且 `page.book_id == bound_book_id`）。越界/不存在统一 `MemoryPageNotFoundError`（不泄露存在性）。
- 列表 scope 过滤：
  - `context`：user 页 +（若有绑定书）该书 book 页；无绑定书时等同 `user`。
  - `user`：仅 user 页。
  - `book`：仅绑定书的 book 页；无绑定书时 `MemoryInvalidInputError`。
- 作用域调整（`update_memory_page`）：若提供 `scope`：
  - `scope="user"`：`book_id` 必须缺省或 `None`（否则 `MemoryInvalidInputError`）；目标 `book_id=None`；任何可访问页可移入 user。
  - `scope="book"`：必须提供非空 `book_id` 且必须等于 `bound_book_id`（会话未绑定书或指向其他书 → `MemoryInvalidInputError`）；目标 `book_id=bound_book_id`。
  - 只传 `book_id` 不传 `scope` → `MemoryInvalidInputError`。
- 合并作用域：所有被合并页必须具有相同 `(scope, book_id)`，否则仓储抛 `MemoryRepoConflictError`（工具映射 `MEMORY_CONFLICT`）；合并不会改变作用域。
- 写操作对象状态：`update`/`merge`/`revert` 仅允许 `status=="active"` 的页（休眠或已遗忘需先 `restore`，否则 `MemoryRepoConflictError`）；`retire` 允许 `active` 或 `dormant`（已 `retired` 报冲突）；`restore` 允许 `dormant` 或 `retired`（已 `active` 报冲突）。所有写操作不做物理删除。

### 5.2 新增 `MemoryRepo` Protocol 方法（PG 与 InMemory 同语义）

1. `admin_get_page(*, page_id: str) -> WikiPage`
   - 按 id 返回任意作用域/状态的页（含 `dormant`/`retired`）；不存在抛 `MemoryPageNotFoundError`。
2. `admin_list_pages(*, scope: str, bound_book_id: str | None, status: str | None, query: str | None, limit: int, offset: int) -> tuple[list[WikiPage], int]`
   - `scope` ∈ `("context","user","book")`（非法 `MemoryInvalidInputError`；`"book"` 且 `bound_book_id is None` → `MemoryInvalidInputError`）；`status` 为 `None`（全部）或 `"active"|"dormant"|"retired"`；`query` 为 `None` 或非空字符串，按 `title/summary/body_markdown` 合并文本做**大小写不敏感子串匹配**（Python `casefold()` 包含 / PG `POSITION(lower(%s) IN lower(title || ' ' || summary || ' ' || body_markdown)) > 0`，不把用户输入当 LIKE 通配符解释）；`limit`/`offset` 为整数（负数 `MemoryInvalidInputError`）。
   - 返回 `(pages, total)`：`pages` 按 `updated_at_ms DESC, id ASC` 排序的当前页，`total` 为过滤后的总数（不受 limit/offset 影响）。
3. `admin_update_page(*, page_id: str, expected_version: int, title: str, summary: str, body_markdown: str, importance: int, scope: str, book_id: str | None, reason: str, now_ms: int) -> WikiPage`
   - 单事务（PG：`SELECT ... FOR UPDATE`）：页不存在 → `MemoryPageNotFoundError`；`status != "active"` 或 `version != expected_version` → `MemoryRepoConflictError`；`scope/book_id` 约束不合法 → `MemoryInvalidInputError`；更新 `title/summary/body_markdown/importance/scope/book_id/version=version+1/updated_at_ms=now_ms`（保持 `origin/status/access_count/last_accessed_at_ms/created_at_ms` 不变）；写 revision `action="update", actor="memory_admin"`（快照为**更新后**的标题/摘要/正文，`reason` 原样，`created_at_ms=now_ms`）；把该页 `expected_version` 的全部证据行复制到新版本（`message_id/quote/created_at_ms` 原样，`UNIQUE(page_id,version,message_id)` 去重）；返回更新后页。
4. `admin_merge_pages(*, target_page_id: str, page_versions: list[tuple[str, int]], title: str, summary: str, body_markdown: str, importance: int, reason: str, now_ms: int) -> tuple[WikiPage, list[WikiPage]]`
   - 参数校验：`page_versions` 至少 2 项且不超过 `ADMIN_MERGE_MAX_PAGES`（视为仓储输入合法性由服务层保证；仓储仍须拒绝重复/缺失 target/数量不足 → `MemoryInvalidInputError`）；`target_page_id` 必须出现一次。
   - 单事务锁全部目标页：任一不存在 → `MemoryPageNotFoundError`；任一 `status != "active"`、任一 `(scope,book_id)` 与其他页不同、任一 `version != 给定版本` → `MemoryRepoConflictError`（全有或全无回滚）。
   - 目标页新状态：`title/summary/body_markdown/importance` 取参数；`origin` = 若任一被合并页（含目标）为 `"explicit"` 则 `"explicit"`，否则保持目标原 `origin`；`version=target.version+1`、`updated_at_ms=now_ms`、`status="active"`、作用域不变；写 revision `action="update", actor="memory_admin"` 快照新内容、`reason` 原样。
   - 源页（除 target 外，按 `page_versions` 顺序）：`status="retired"`、`version=src.version+1`、`updated_at_ms=now_ms`；写 revision `action="retire", actor="memory_admin"` 快照为源页当前内容、`reason = f"合并至 {target_page_id}：{reason}"`。
   - 证据：目标新版本接收**所有被合并页当前版本**证据的并集（按 `page_versions` 顺序、每页按 `message_id ASC`，按 `message_id` 去重保留首次出现，`quote/created_at_ms` 原样）；每个源页的新版本复制自己原版本的证据（保持其历史可读）。
   - 返回 `(更新后的目标页, 按 page_versions 顺序去掉 target 后的已更新源页列表)`。
5. `admin_retire_page(*, page_id: str, expected_version: int, reason: str, now_ms: int) -> WikiPage`
   - 页不存在 → `MemoryPageNotFoundError`；`status not in ("active","dormant")` 或 `expected_version` 不匹配 → `MemoryRepoConflictError`；更新 `status="retired", version=version+1, updated_at_ms=now_ms`（其他字段不变）；写 revision `action="retire", actor="memory_admin"` 快照当前内容、`reason` 原样；复制旧版本证据到新版本；返回更新后页。
6. `admin_restore_page(*, page_id: str, expected_version: int, reason: str, now_ms: int) -> WikiPage`
   - 页不存在 → `MemoryPageNotFoundError`；`status not in ("dormant","retired")` 或版本不匹配 → `MemoryRepoConflictError`；更新 `status="active", version=version+1, updated_at_ms=now_ms`（不改 `access_count`/`last_accessed_at_ms`）；写 revision `action="revive", actor="memory_admin"` 快照当前内容、`reason` 原样；复制旧版本证据到新版本；返回更新后页（explicit 页亦可恢复）。
7. `admin_revert_page(*, page_id: str, expected_version: int, target_version: int, reason: str, now_ms: int) -> WikiPage`
   - 页不存在 → `MemoryPageNotFoundError`；`status != "active"`、版本不匹配、`target_version` 非正整数或 `target_version >= expected_version`、或该页不存在 `version=target_version` 的修订 → `MemoryRepoConflictError`。
   - 从目标修订的 `snapshot_title/snapshot_summary/snapshot_body` 恢复页面的 `title/summary/body_markdown`（**只恢复这三项；`scope/book_id/importance/status/origin` 保持不变**）；`version=version+1`、`updated_at_ms=now_ms`；写 revision `action="update", actor="memory_admin"` 快照恢复后内容、`reason = f"回退至 v{target_version}：{reason}"`；复制当前版本证据到新版本；返回更新后页。
8. 现有 `list_wiki_pages`/`list_recent_revisions`/`list_page_evidence`/`touch_page_access`/`mark_page_dormant`/`revive_page`/`apply_extraction_result`/`explicit_upsert` 语义不变；`admin_*` 方法不改变 `embedding`/`embedding_version`（`version` 递增后由 worker 按版本差自动重算向量）。

### 5.3 `MemoryServiceFacade` 新增公开方法

所有方法以 `bound_book_id` 为会话可见性边界，做 §5.1 访问/业务参数校验（`MemoryInvalidInputError` / `MemoryPageNotFoundError` / `MemoryRepoConflictError`），然后用 `self._now_ms()` 调仓储；不触碰 `access_count`（管理读取/修改不算书友检索访问强化）。

- `admin_list_pages(*, bound_book_id, scope="context", status="all", query=None, limit=ADMIN_LIST_PAGES_DEFAULT_LIMIT, offset=0) -> tuple[list[WikiPage], int]`
  - 校验 scope/status/query（空白 query 拒绝）/limit(1..ADMIN_LIST_PAGES_MAX_LIMIT)/offset(>=0) 类型；`status="all"` 映射仓储 `None`；调用 `admin_list_pages`。
- `admin_read_page(*, bound_book_id, page_id) -> tuple[WikiPage, list[MemoryEvidence], list[WikiRevision]]`
  - `admin_get_page` + 访问校验；返回 `(page, repo.list_page_evidence(page_id=page.id), repo.list_recent_revisions(page_id=page.id, limit=ADMIN_PAGE_REVISIONS_LIMIT))`。
- `admin_update_page(*, bound_book_id, page_id, base_version, title=None, summary=None, body_markdown=None, importance=None, scope=None, book_id=None, reason) -> WikiPage`
  - 校验 base_version 正整数、reason 非空 ≤`ADMIN_REASON_MAX_CHARS`；读取当前页并做访问校验；至少一个可选字段（title/summary/body/importance/scope）存在，否则 `MemoryInvalidInputError("没有需要修改的内容")`；对提供的 title/summary/body 做非空与长度（40/120/6000）校验并 `strip()`；importance 必须 `type is int` 且 1..5；作用域按 §5.1 规则；保持未提供字段当前值；若最终字段与当前页完全一致（无实际变化）→ `MemoryInvalidInputError("没有需要修改的内容")`；要求当前 `status=="active"`（否则 `MemoryRepoConflictError`）；调用 `admin_update_page(expected_version=base_version, ...)`。
- `admin_merge_pages(*, bound_book_id, page_ids, versions, target_page_id, title, summary, body_markdown, importance=None, reason) -> tuple[WikiPage, list[WikiPage]]`
  - 校验：`page_ids` 长度 2..`ADMIN_MERGE_MAX_PAGES`、均为非空字符串且互不重复、`target_page_id` 在其中；`versions` 为 `(page_id, version)` 序列，其 page_id 集合与 `page_ids` 完全一致且无重复、version 均为 `type is int` 且 ≥1；title/summary/body 非空且不超限并 `strip()`；importance 缺省为 `None`；reason 校验。读取所有页（任一不存在或越界 → `MemoryPageNotFoundError`），做访问校验；若 `importance is None` 解析为所有页 `max(p.importance)`；调用 `admin_merge_pages(target_page_id=..., page_versions=[(pid, v) for pid in page_ids], ..., now_ms=...)`。
- `admin_retire_page(*, bound_book_id, page_id, base_version, reason) -> WikiPage`：校验参数+访问，调 `admin_retire_page(expected_version=base_version, ...)`。
- `admin_restore_page(*, bound_book_id, page_id, base_version, reason) -> WikiPage`：同上调 `admin_restore_page`。
- `admin_revert_page(*, bound_book_id, page_id, base_version, target_version, reason) -> WikiPage`：校验参数+访问，调 `admin_revert_page(expected_version=base_version, target_version=..., ...)`。

### 5.4 管理员工具（`memory_admin/tools.py`，`build_memory_admin_tools(box)`）

公共约束：所有工具先校验会话 `agentKind=="memory_admin"` 且非子代理（否则 `ToolRuntimeError(..., INVALID_ARGS)`），再经 `_require_service(box)` 检查 `box.settings.enabled is False` → code `MEMORY_UNAVAILABLE`、“记忆功能未启用”；`box.service is None` → `MEMORY_UNAVAILABLE`（“记忆服务尚未就绪，请稍后重试”）；服务异常映射：`MemoryPageNotFoundError`→`MEMORY_PAGE_NOT_FOUND`、`MemoryRepoConflictError`→`MEMORY_CONFLICT`、`MemoryInvalidInputError`→`INVALID_ARGS`、其他异常→`MEMORY_UNAVAILABLE`（记录日志，不伪装空成功）。参数错误/缺失/类型不符/越界/额外字段→`INVALID_ARGS`（字符串中文说明）。所有输出严格匹配声明的 JSON schema（`additionalProperties: false`、nullable 用 `oneOf`、嵌套对象 required 等于 properties 键集）；输出与中文 `render` 同步实现。7 个工具均 `timeout_s=ADMIN_TOOL_TIMEOUT_S`、`guidance=None`、`concurrency_safe({}) is True`、`present_call` 返回 `GenericCallView(title, kind, raw_input=dict(args))`。除共享只读的两个工具外，以下 7 个工具由 `memory_admin` 定义并注册到 DomainPack `novel-memory-admin`（`order=16`）：

**通用页面摘要字段（`PAGE_SUMMARY`）**：`id:str, scope:str, bookId:str|null, title:str, summary:str, origin:str, status:str, version:int, importance:int, accessCount:int, lastAccessedAtMs:int|null, createdAtMs:int, updatedAtMs:int, strength:number`（`strength` 为 `round(page_strength(page, now_ms), 4)`）。

1. `list_memory_pages`（read_only=True, idempotent=True, concurrency_safe 恒 True, timeout_s=`ADMIN_TOOL_TIMEOUT_S`，present_call 标题“查看记忆列表” kind `read`）
   - 参数：`scope` 可选枚举 `context|user|book`（默认 `context`）；`status` 可选枚举 `all|active|dormant|retired`（默认 `all`）；`query` 可选字符串（去空白后非空且 ≤100 字符，空白拒绝）；`limit` 可选整数 1..50（默认 20）；`offset` 可选整数 ≥0（默认 0）。
   - 输出：`{scope, bookId, status, query, total, limit, offset, pages:[PAGE_SUMMARY...]}`（`bookId` 为会话绑定书 id 或 null；`query` 为去空白后的字符串或 null；`pages` 按服务返回顺序）。
   - Render：首行含范围标签（跨书通用/当前书及跨书通用）、状态、`共 {total} 页`；每条 `- [{id}] 《{title}》（{状态中文}，{来源中文}，重要度 {importance}，v{version}）：{summary}`；空列表输出“没有符合条件的记忆页。”。
2. `read_memory_page`（read_only=True, idempotent=True, concurrency_safe True, timeout_s=ADMIN_TOOL_TIMEOUT_S，标题“读取记忆页” kind `read`）
   - 参数：`page_id` 必填非空字符串。
   - 输出：`PAGE_SUMMARY` + `bodyMarkdown:str` + `evidence:[{version:int,messageId:int,quote:str,createdAtMs:int}...]` + `revisions:[{version:int,action:str,actor:str,reason:str,createdAtMs:int,snapshotTitle:str,snapshotSummary:str,snapshotBody:str}...]`。
   - Render：标题/范围/状态/来源/版本/重要度/正文；证据区有则逐条 `- v{version} [msg {messageId}] {quote}`，无则“（暂无原话证据）”；修订区逐条 `- v{version} {action}（{actor}）：{reason}`。读取不做访问强化、不改任何状态。
3. `update_memory_page`（read_only=False, idempotent=False, destructive=False, 无 guidance，标题“修改记忆页” kind `edit`）
   - 参数：`page_id` 必填非空字符串；`base_version` 必填 `type int` 且 ≥1；`title`/`summary`/`body_markdown` 可选字符串；`importance` 可选 `type int` 1..5；`scope` 可选枚举 `user|book`；`book_id` 可选字符串或 null；`reason` 必填非空 ≤500 字符。拒绝额外字段。
   - 校验：至少提供 title/summary/body/importance/scope 之一；只传 `book_id` 不传 `scope` 拒绝；字符串字段非空且不超 40/120/6000 上限；scope=book 时 `book_id` 必填且等于会话绑定书；scope=user 时 `book_id` 必须缺省/null；服务按最终值校验是否有实际变化。
   - 输出：`{pageId, title, summary, scope, bookId, origin, status, importance, version, previousVersion}`（`previousVersion=base_version`）。
   - Render：`已更新记忆页《{title}》（{范围中文}，v{previousVersion}→v{version}）。`（作用域变化时可附“已调整作用域”句）。
4. `merge_memory_pages`（read_only=False, idempotent=False, destructive=True，标题“合并记忆页” kind `edit`）
   - 参数：`target_page_id` 必填字符串；`page_ids` 必填字符串数组（2..8，无重复，含 target）；`versions` 必填数组，元素 `{pageId:str, version:int≥1}`（与 page_ids 一一对应、无重复）；`title`/`summary`/`body_markdown` 必填非空字符串（≤40/120/6000）；`importance` 可选 1..5；`reason` 必填非空 ≤500。
   - 输出：`{targetPageId, targetVersion, previousVersion, retiredPageIds, title, scope, bookId, origin, importance}`（`retiredPageIds` 为除 target 外按输入顺序的源页 id；`previousVersion` 为 target 原版本）。
   - Render：`已合并 {n} 页到《{title}》（{范围中文}，v{previousVersion}→v{targetVersion}），原页已进入可恢复的已遗忘状态：{retiredPageIds 逗号分隔}。`
5. `retire_memory_page`（read_only=False, idempotent=False, destructive=True，标题“遗忘记忆页” kind `edit`）
   - 参数：`page_id` 必填非空；`base_version` 必填 int≥1；`reason` 必填非空 ≤500。
   - 输出：`{pageId, title, status:"retired" 的 string, version, previousVersion}`。
   - Render：`已遗忘记忆页《{title}》（v{previousVersion}→v{version}）。之后书友不会再检索到它；需要时可以恢复。`
6. `restore_memory_page`（read_only=False, idempotent=False, destructive=False，标题“恢复记忆页” kind `edit`）
   - 参数：同 `retire_memory_page`。
   - 输出：`{pageId, title, status:"active" 的 string, version, previousVersion}`。
   - Render：`已恢复记忆页《{title}》（v{previousVersion}→v{version}）。`
7. `revert_memory_page`（read_only=False, idempotent=False, destructive=False，标题“回退记忆页” kind `edit`）
   - 参数：`page_id` 必填非空；`base_version` 必填 int≥1；`target_version` 必填 int≥1 且须小于 base_version；`reason` 必填非空 ≤500。
   - 输出：`{pageId, title, version, previousVersion, restoredFromVersion}`。
   - Render：`已将记忆页《{title}》的标题/摘要/正文改回 v{restoredFromVersion}（当前 v{version}）；作用域与重要度保持不变。`
- 共享只读工具：管理员白名单中的 `search_conversation`、`search_wiki` 复用 `novel-memory` DomainPack 已有工具定义，不重复注册；它们对管理员会话保持既有只读/免审批行为与错误语义。
- 审批：5 个写工具 `read_only=False` → `LocalRuntime` 默认 pre_execute 返回 `ask` → 审批卡片（`pendingApprovals`）阻塞执行；拒绝 → 工具进入 `APPROVAL_REJECTED` 安静拒绝态，页面无任何改动；允许一次后才真正调用服务写入。写操作必须幂等? `idempotent=False`、`destructive` 仅 merge/retire 为 True。

---

## 6. 前端实现契约（`frontend/`）

- 新目录 `frontend/src/features/memoryAdmin/`：`MemoryAdminApp.tsx`、`MemoryAdminLanding.tsx`（可合并）、`memoryAdminConfig.ts`（`MEMORY_ADMIN_TOOL_LABELS`、工具中文标题、范围文案、欢迎建议）、`approvalPreview.ts`（结构化中文预览生成）；`api/types.ts` 扩展 `agentKind?: string | null`、`memoryScope?: "user" | "book" | null`、`MemoryStatusPayload { enabled: boolean; ... }`；`api/client.ts` 的 `api` 对象新增 `memoryStatus(signal?) => apiRequest<MemoryStatusPayload>("/api/memory/status", { signal })`（`MemoryAdminApp` 通过它查状态）。
- `App.tsx`：`memory=1` → `MemoryAdminApp`，否则 `NovelApp`；`NovelApp` 透传 `onOpenMemory` 给 `BookshelfPage`，书架头部按钮“记忆”可点击进入 `/?memory=1`；`NovelApp` 过滤管理员会话（book/legacy/hash/routeNeedsBooks 均不处理 `agentKind==="memory_admin"`）。
- `MemoryAdminApp` 行为：见 §2.4（状态查询与未启用阻断、落地页范围选择、创建会话 metadata、Workspace 复用、侧栏仅管理员会话、hash 仅管理员会话、范围提示、删除/审批/工具渲染、错误 toast）；只读/无记忆页编辑表单；不调用 `save_memory` 或原著工具；不向 `/api/sessions` 发送非管理员 metadata。
- `Workspace` 现有行为保持；如需新增可选 props 必须向后兼容（现有测试不改期望）。`StreamingMessage` 已支持 `toolLabels`，记忆管理员传 `MEMORY_ADMIN_TOOL_LABELS`。
- `ApprovalTray`：新增对 5 个管理写工具的中文结构化预览（`memory-approval-preview`），字段标签与值来自 `approval.arguments`，不显示原始 JSON 为主视图；其他工具审批行为与现有测试完全保持。`toolName` 与中文标题同时可辨（`.approval-tool` 显示中文标题，`.tool-name` 显示原始工具名；现有 `save_note/save_memory` 的 `.approval-tool` 保持原文不变）。
- 测试（契约验收，实现后必须补齐）：
  - Vitest：`MemoryAdminApp`（未启用显式阻断、落地页范围选择并创建 user/book 会话 metadata、管理员会话 sidebar 与普通 NovelApp 过滤、发送消息/错误路径、范围提示）、`memoryAdminConfig` 标签、`ApprovalTray` 预览（5 工具关键字段/无原始 JSON 主视图/`save_note` 回归）、`NovelApp` 管理员会话不出现在书架/旧会话。
  - Playwright E2E（`frontend/e2e/memory-admin.spec.ts`）：通过 `/?memory=1` 进入 → 落地页选择范围 → 开始对话 → 发送触发 `list_memory_pages`（只读无审批、工具卡中文结果、准备态标签）→ 发送触发 `update_memory_page` 或 `retire_memory_page`（审批卡片中文结构化预览、拒绝不改/允许改、工具卡中文结果、最终助手回复）→ 返回书架确认管理员会话不出现在旧会话/书内会话；`fixture_server.py` 需扩展 E2E-only 假记忆服务的 `admin_*` 方法与触发分支（不连 PG/ONNX、不改生产代码）。

---

## 7. 反降级与不变边界核对表

1. 任何记忆未启用/未就绪/存储或模型异常：管理员工具返回 `MEMORY_UNAVAILABLE`，UI 显示明确不可用/错误 toast/阻断屏；不返回空成功、不伪造“已修改”。
2. 访问越界与不存在：统一 `MemoryPageNotFoundError`/`MEMORY_PAGE_NOT_FOUND`，不区分“无权/不存在”泄露信息。
3. 版本冲突/状态不允许/作用域不一致/合并部分失败：显式 `MemoryRepoConflictError`/`MEMORY_CONFLICT`，单事务回滚零副作用。
4. 写操作未经审批绝不执行；拒绝/取消不写任何修订/证据/页面状态。
5. 管理会话绝不进入 `memory_conversations`、B 抽取、A 的 `search_conversation`；书友会话工具集不含管理员专属工具；管理员会话工具集不含原著工具与 A 的记忆工具。
6. 所有管理员写入保留审计（actor=`memory_admin`、action、reason、快照），不物理删除任何页/修订/证据；遗忘可恢复；回退生成新修订不抹历史。
7. Schema 版本不支持 fail-fast；迁移保留旧数据；迁移失败整体回滚。
8. 无新增运行时依赖；`harness/` 零改动；无未登记魔数；所有新增常量/错误码/路由/工具/测试同步认知注册表与文档。

---

## 8. 验收锚点

- **后端验收**（`tests/acceptance/test_memory_admin_contracts.py` 等）：管理员常量 13 项值与类型；policy 元数据校验/非法 agentKind 拒绝/管理员与书友 `view_fields`/`tool_filter` 白名单与排除（含绑定工具注册表）；prompt context 管理员注入/书友返回空/书名解析/user 与 book 作用域文案/disabled 追加文案，且书友 `novel-domain` 与 `memory-wiki-index` 对管理员返回空；`ConversationProjector` 跳过管理员会话不落库/不推进游标、生命周期待摄入计数排除管理会话；InMemory 仓储 7 个 admin 方法成功/失败/回滚/证据复制/合并并集去重/回退仅恢复内容/显式源提升 explicit/版本冲突/状态约束/查询过滤与分页；facade 访问规则、作用域调整限制、校验与异常；13 个管理员专属工具参数校验/会话守卫/disabled/错误码/输出 schema 与 render/写工具非只读标志/审批路径；feature 装配 domain id/name/order/tools/prompt_contexts/router 不变、真实 HTTP 创建管理员会话与 view fields、管理员会话不被摄入；旧 V2/V3 记忆验收与 p15 表面契约按 schema v3/新增常量与策略改动同步且全绿；`tests/test_architecture_boundaries.py` 额外守卫 `shared_contracts.py` 为纯 stdlib 叶子、`memory` 不得导入 `memory_admin/policy/domain`、`memory_admin` 不得导入 `policy/domain/feature/memory.lifecycle/memory.facade`、`policy/domain` 不依赖记忆上下文、管理员工具依赖 `memory_admin.ports`，以及 policy/memory.context/memory.facade/admin.constants/memory 包的懒加载子进程导入断言。
- **真实 PG 验收**（`tests_pg/test_pg_memory_admin_contracts.py` + 旧 PG 测试同步）：fresh schema_version='3' 且 revisions actor 允许 `memory_admin` 拒绝非法 actor；v2→v3 迁移保留全部旧表/数据/约束并允许 memory_admin；v1→v3 迁移；非法版本 999 回滚零改动；`PgMemoryRepo` 7 个 admin 方法逐项与 InMemory 同语义（事务回滚、`FOR UPDATE`、证据复制/并集去重、合并原子性、过滤分页与大小写不敏感子串、scope 可见性、回退 target_version 校验）；期望独立字面量，不 import 生产常量作 expected。
- **前端验收**：上述 Vitest 与 E2E 用例；`pnpm lint/typecheck/test:coverage/format:check/build` 与 `BOOKFRIEND_MEMORY_ENABLED=false pnpm e2e` 全绿（新增计数回填 `docs/verification.md`）。
- **真实模型烟雾（手动验证、仓库外证据）**：隔离数据目录 + 独立 PG 库（如 `bookfriend_memory_admin_smoke`）+ 真实模型，验证管理员真实对话：解释记忆依据、触发审批改/遗忘/恢复、管理会话不污染书友检索与旧会话；完成后清理烟雾库并在 `docs/verification.md` 记录。
