# 书友记忆系统详细设计

- 状态：**开发前定稿**（2026-12-25）
- 代码基线：`feat/conversation-first`，`a9d3b6b`（裁撤调研模式、链式编排开始前）
- 作用域：本地单用户、书友对话的记忆系统
- 关联文档：[架构](architecture.md)、[书友域](novel.md)、[设计概念](设计概念.md)、[开发指南](../AGENTS.md)

> 本文是开发前的最终设计。实现时若发现与本文冲突的现实约束，先修订本文再改代码；不要用临时补丁绕过契约。

---

## 0. 防偏移声明

本设计只服务于当前产品边界与用户 2026-12-25 的最终确认：

- **记忆范围只包含“对话与关系产生的记忆”**；不对小说内容建立记忆系统。
- 记忆系统的消费者是“书友”，不是虚拟女友/恋爱养成应用。
- 不恢复调研模式、链式编排、分组编排或子代理编排。
- 不做“最小实现”“临时 JSON 文件先顶着”“先只用向量库”这类范围缩水；本设计描述完整系统，实施按依赖顺序推进，但每一块按完整契约交付。
- 不把此前会话里关于链式 handoff、难题评测、虚拟女友项目、WeKnora 等探索当成产品需求；它们只作为外部调研材料出现，且以本文结论为准。

边界上明确不进入本系统的内容：

- 小说原文、章节摘要、人物关系图谱、世界观设定、书内事实知识库、书内预建 Wiki、书本向量索引；
- 多用户、账号、配额、计费、远程服务；
- 恋爱养成式亲密度/好感度数值、角色扮演关系系统；
- 跨书书库分析、写作/续写/改写；
- 现有 session JSONL 事件协议的重写。

如果未来要做“小说知识/原文检索层”，它应当是独立的 canon/evidence 子系统，不是本记忆系统的扩展字段。

---

## 1. 目标与非目标

### 1.1 目标

让书友具备一套标准、长期、可验证、可演化的对话记忆：

1. 记住读者在对话中表达过的偏好、观点、相处方式、未完成话题与承诺；
2. 记住书友自己的稳定人格与对这个读者的相处方式；
3. 能从多轮、多会话经历中提炼出有依据的反思，而不是堆原文摘要；
4. 能按当前问题主动回忆，也能让模型按需调用只读召回工具；
5. 知道每条记忆的来源、可信程度、是否只是推测、是否被取代；
6. 支持纠错、争议、归档、恢复、审计、备份，不静默删除或覆盖；
7. 任何记忆故障都不阻塞正常对话；向量、重排或后台模型不可用时能降级；
8. 不让“读者说过的话”“书友自己说过的话”“原文事实”混成一种东西。

### 1.2 非目标

- 不做小说内容的问答检索；那是书友的原文工具与后续 canon 层的职责。
- 不让聊天模型拥有任意写记忆的工具；写入必须经过后台流水线。
- 不追求用单一向量库解决所有召回；向量是混合检索中的一个通道。
- 不做情绪诊断或心理画像；情绪状态只用于理解当前对话语境。

---

## 2. 调研结论

> 记忆系统没有唯一行业标准。以下参考用于确认“完整系统一般需要哪些部件”，不是照搬某个项目。

| 来源 | 关键结论 | 本设计的采用 |
|---|---|---|
| Sumers et al., *Cognitive Architectures for Language Agents* (CoALA, arXiv:2309.02427) | 语言 Agent 的长期记忆至少区分 working / episodic / semantic / procedural；retrieval 读长期记忆进工作记忆，learning 写长期记忆。 | 采用这套基本分类，并增加书友对话需要的 reflective / relationship / prospective / affective 层。 |
| Park et al., *Generative Agents* (arXiv:2304.03442) | memory stream 记录经历；检索同时考虑 recency、importance、relevance；定期把经历合成 reflections，并附带支持的记忆指针。 | 采用“经历→反思”的流水线、重要度与时间衰减、反思必须记录依据；不照搬其纯向量检索。 |
| Packer et al., *MemGPT* (arXiv:2310.08560)；Letta memory blocks 文档 | 上下文窗口是稀缺主存，外部记忆是慢存储；核心记忆可常驻 prompt，其他记忆按需检索。 | 采用“常驻核心 + 按需召回”的上下文分层，不让所有记忆进入 prompt。 |
| *A-MEM* (arXiv:2502.12110) | 记忆可写成带结构化描述的原子笔记，并与相关记忆建立链接；新记忆可触发旧记忆演化。 | 采用原子记忆项、链接和取代/演化关系；不在本期引入图数据库。 |
| Zep (arXiv:2501.13956) / Graphiti | 时间感知知识图谱把经历、实体、关系和历史变化保留下来。 | 本期采用事件时间、来源与修订/取代链；实体图只作为未来 canon 或分析扩展，不进入本期范围。 |
| N.E.K.O. 记忆系统架构（GitHub `Project-N-E-K-O/N.E.K.O`，commit `0ed0fcf01848dc64263597886c6d36b6a808ed13`，`docs/zh-CN/architecture/memory-system.md` 及相关 memory skill 文档） | 完整流水线：近期记忆→事实→反思→人格；证据分（强化/质疑）与衰减；矛盾修正；append-only 事件与 outbox 重放；BM25+向量+RRF 混合召回；无向量降级；不向对话模型开放写记忆工具；防自我强化；被动召回有阈值与冷却。 | 大量采用其**分层、证据、后台流水线、混合召回、降级、防自我强化**原则；按书友边界重写，不采用其游戏/角色/陪伴语料、不把其所有数值当成真理。 |
| Ombre Brain README（GitHub `P0luz/Ombre-Brain`） | 情感记忆可用 valence/arousal 连续坐标、遗忘曲线、权重浮现；把“遗忘”做成归档而非直接抹除。 | 借用情感坐标、衰减/归档、优先浮现的思路；不用它的“原文证据只写不读”约束，因为我们的对话记忆需要可审计的证据来源。 |

### 2.1 调研得到的设计判断

1. **记忆系统不是向量数据库**。核心是“什么值得记、如何取证、如何合并/冲突、何时浮现、何时遗忘、如何审计”。向量只参与相似度召回和候选生成。
2. **记忆必须有来源层级**：读者说过、读者行为观察、书友自己的话、书友推断、评价，不能混在一起当事实。
3. **记忆需要生命周期**：候选、待确认、活跃/确认、争议、取代、归档、清除；不是只增不改的列表。
4. **反思必须可追溯**：每条反思要记录它依据的事实；没有依据的总结是幻觉。
5. **对话写入必须异步**：不能让抽取/反思/冲突裁决拖慢或阻塞聊天；数据库 outbox + 幂等重试是标准做法。
6. **模型不应直接写长期记忆**：只在受控的只读召回工具里取记忆；写入统一由后台流水线抽取、校验、合并。
7. **防止自我强化**：书友自己说的话不能作为“读者特点”的证据，也不能因为被反复渲染就无限加分。
8. **中文检索要注意**：PostgreSQL 原生全文解析对中文分词并不理想；本期使用 `pg_trgm` + 规范化文本/子串匹配作为关键词通道，配合向量与重排；评测后再决定是否需要预分词 tsvector。

### 2.2 本机已核实的运行资源（2026-12-25）

- PostgreSQL **18.3**，本机 `5432`；`vector` **0.8.2**、`pg_trgm`、`pgcrypto` 可用。
- 本地 `local-embed` 服务（`embed_server.py`）：
  - `http://127.0.0.1:9001/v1/embeddings`（OpenAI 风格）
  - `http://127.0.0.1:9001/v1/rerank`（自定义重排接口）
  - 当前默认模型：`bge-base-zh-v1.5`（768 维）+ `bge-reranker-base`；Bearer 鉴权。
  - 服务单次请求最多 64 条输入；嵌入/重排输入截断 512 token。长记忆入库前必须拆成原子条目或先做合规摘要，不能把整段长对话直接塞入一次 embedding/rerank。
  - 该服务**设计时不假定正在运行**；不可用时记忆降级，不阻塞聊天。
- 其他可选本地模型：`bge-large-zh-v1.5`（1024 维）、`ritrieve-zh-v1-onnx-int8`（1024 维）、`bge-reranker-v2-m3` / 其 ONNX 版本。
- Python 环境已有 `psycopg 3.3.4`、`pgvector`、`numpy`；无需新增系统软件或外部服务。仓库依赖声明（见 §11）在实现时补登记。
- 已找到的 OpenAI 兼容 chat relay（本机 `cbenl/ocgo-relay`）**不接入本记忆系统**；后台记忆模型走项目现有模型路由。

---

## 3. 范围、作用域与术语

### 3.1 记忆对象

只允许以下类别的记忆条目（`kind`）：

| kind | 是什么 | 典型内容 |
|---|---|---|
| `episode` | 一次对话/一段对话经历 | 读者就某个话题发起讨论、表达了何种情绪、留下了什么未完成的问题 |
| `fact` | 关于读者/书友/关系/对话的原子观察 | 读者偏好、习惯、观点、阅读状态、相处偏好；带 `fact_type` |
| `reflection` | 从多条事实总结出的规律性判断 | “这位读者聊人物时更看重处境和共情” |
| `persona` | 书友自己的稳定人格、语气与边界 | 书友的说话习惯、自我定位、不能越过的边界 |
| `relationship` | 书友与读者的相处关系状态 | 熟悉程度、信任感、交流节奏、称呼/语气偏好（不是恋爱数值） |
| `procedure` | 对这位读者的互动规则 | “先接住观点，再按需查原文”“不要一上来列清单” |
| `prospective` | 承诺、待续话题、计划、提醒 | “读者想下次继续聊郭靖的选择” |
| `affect` | 短暂的情绪/语气状态 | 当前对话中读者的共情、兴奋、失落；用于调整回应温度 |
| `summary` | 跨轮/跨会话的压缩摘要 | 覆盖一段 episode 的简短摘要，不替代原始事件/证据 |

### 3.2 禁止的记忆类别

- 任何 `book_fact` / `canon` / `plot_summary` / `character_profile` / `world_setting` 类记忆。
- 不把小说原文、章节内容、人物关系设定存进 `memory_items`。
- 不把“小说里发生了什么”转成“读者的事实”；读者对书的观点可以记，但必须标为读者观点或对话内容，不能当书内事实。
- 书友自己的话（`assistant_disclosure`）不能作为读者特点或书内事实的证据。

### 3.3 作用域 `scope_kind`

- `global`：读者长期偏好、与书无关的相处方式、书友人设/关系/程序性记忆；
- `book`：与某本书的讨论有关的经历、观点、待续话题、阅读状态；使用 `book_id` 标识（只作作用域，不索引书内容）；
- `session`：只属于当前会话的短期记忆；不跨会话注入，可归档/提升为 book/global 事实。

默认检索范围：**当前会话允许的 `global` + 当前 `book`**；绝不跨书泄漏。没有 `book_id` 的会话只用 `global` / `session`。

### 3.4 关键术语

- **源事件（source event）**：现有 session JSONL 中持久化的事件（`turn/start`、`user/message`、`assistant/message`、`turn/end` 等）。记忆系统不修改它们。
- **证据（evidence）**：指向源事件的引用（session id、event seq、角色、可选短摘录、哈希、支持/质疑立场）。
- **常驻核心（always-on）**：每次对话开始/回复时按预算渲染的稳定记忆（人格、程序性规则、关系核心、活跃待续）。
- **显式召回**：模型通过只读 `recall_memory` 工具主动查询记忆。
- **被动召回**：回复前系统按当前用户消息自动查少量记忆；高阈值、带冷却。
- **原文（canon）**：小说正文；属于外部证据源，本系统不当记忆存储，也不导入 `bookfriend.novel`。

---

## 4. 总体架构

```text
                    ┌──────────────────────────────┐
                    │ 现有 session JSONL（原始事件）│
                    └──────────────┬───────────────┘
                                   │ 事件监听 / 启动补扫（只追加，不修改）
                                   ▼
┌──────────────┐   提取/反思/裁决   ┌────────────────────┐
│ 记忆流水线   │◄──────────────────│ 模型路由（现有 LLM）│
│ worker 线程  │                    └────────────────────┘
└──────┬───────┘
       │ 写入/更新/outbox（事务）
       ▼
┌─────────────────────────────────────────────────────────┐
│ PostgreSQL 18 + pgvector（独立数据库 bookfriend_memory） │
│ memory_items / evidence / links / events / embeddings  │
│ memory_jobs / revisions / recall_log                   │
└──────┬───────────────────────────────┬──────────────────┘
       │ 读取/召回                      │ 写入反馈/审计
       ▼                               ▼
┌──────────────────────┐    ┌──────────────────────────────┐
│ 记忆内核：策略/评分/  │    │ 管理 API / 操作面（/api/memory）│
│ 混合召回 / 预算渲染   │    └──────────────────────────────┘
└──────┬───────────────┘
       │
       ├─ PromptContext：稳定核心 + 常驻精选记忆
       ├─ recall_memory 工具（只读，按需）
       └─ 被动召回（每轮高阈值少量）
              │
              ▼
       现有书友对话循环（LocalRuntime / AgentLoop）
```

### 4.1 组件职责

1. **记忆内核（纯逻辑，stdlib-only）**
   - 类型、状态机、证据公式、衰减/归档、混合排序、预算渲染、召回查询对象；
   - 不直接依赖 PostgreSQL、HTTP、FastAPI、小说域；通过协议接口调用存储/嵌入/重排/LLM。
2. **PostgreSQL 适配层**
   - 表结构/迁移、事务、FTS/pg_trgm/向量查询、outbox/job 领取、幂等；
   - 连接失败时抛出可识别错误，由外层降级，不让聊天崩溃。
3. **后台流水线**
   - 监听 `turn/end` 事件，领取 job，执行抽取→去重/冲突→反思→晋升→维护；
   - 独立后台线程；数据库 outbox 保证进程重启后可恢复；不阻塞对话线程。
4. **书友记忆适配层**
   - 书友专属的抽取提示词、scope 解析（`bookId`）、PromptContext、只读 `recall_memory` 工具、API 错误码与错误提示；
   - 不把书友内容规则写进内核；内核不 import `bookfriend.novel`。
5. **本地模型客户端**
   - 嵌入/重排通过 `local-embed` HTTP 调用（超时、鉴权、批量、失败降级）；
   - 后台抽取/反思/裁决通过现有 LLM runtime 的配置路由调用。
6. **操作面**
   - `/api/memory/*` 查询、状态、反馈、修订、归档、恢复、任务重试；管理页作为独立诊断/纠错界面，不进入聊天消息。

### 4.2 模块放置（遵守现有导入边界）

```text
src/bookfriend/harness/memory/        # 纯内核：stdlib + bookfriend.harness.*
  types.py        # MemoryKind / Scope / Status / SourceType / EvidenceRef / MemoryItem
  scoring.py      # 证据、衰减、RRF/融合、重排后处理、预算装箱（纯函数）
  lifecycle.py    # 状态转换与晋升/争议/归档规则
  retrieval.py    # 查询对象、混合召回编排（依赖注入的 store/embed/rerank）
  service.py      # MemoryService 对外边界（无 FastAPI/psycopg/novel 依赖）
  ports.py        # MemoryStore / Embedder / Reranker / ChatClient / Clock 协议

src/bookfriend/novel_app/memory/       # 外层适配（可依赖 local/harness/novel；不反向被依赖）
  config.py       # 环境配置、默认值（数字登记）
  pg_store.py     # psycopg3 + pgvector 存储、SQL 查询、job/outbox、迁移入口
  embedding.py    # local-embed HTTP 客户端
  prompts.py      # 抽取/反思/冲突裁决提示词（书友专用）
  pipeline.py     # 流水线步骤与状态机胶水
  service.py      # 组装 MemoryService（本地模型 + PG + 路由）
  domain.py       # PromptContext、recall_memory 工具
  http.py         # /api/memory 路由
  migrations/001_init.sql
  worker.py       # 可选独立 worker 入口；默认由 feature 生命周期线程启动

src/bookfriend/local/features.py      # 通用 feature 生命周期/事件接缝（保持业务无关）
src/bookfriend/local/runtime*.py      # 通用监听钩子（不出现 memory/novel 字段）
src/bookfriend/composition.py         # 组装 memory feature + novel feature
frontend/                             # 记忆诊断页（最后阶段；不进入聊天流）
```

硬边界：

- `harness/memory` 不得 import 第三方库、`local`、`novel`、`novel_app`、FastAPI；只允许 stdlib + `bookfriend.harness.*`。
- `local` 保持业务无关，不出现 `memory` 专有字段或 `novel` 字样；通过通用 feature 生命周期/事件监听器接入。
- `novel_app/memory` 是唯一接触 psycopg/pgvector/local-embed/书友提示词的地方。
- `novel_app/memory` 不 import `bookfriend.novel`；`book_id` 只作为从 session metadata 读取的不透明作用域字符串，不接入 `NovelLibrary` 正文、章节或检索。
- 现有 session JSONL 协议、读模型、SSE、compaction 不改语义；记忆只是旁路投影。

### 4.3 需要新增的通用接缝（与业务无关）

现有 `LocalFeature` 只有 domains/routers/policy，无法启动后台 worker 或订阅 session 事件。实现时增加两条通用接缝：

1. **`LocalFeature` 生命周期钩子**（例如 `on_runtime(runtime)` + `close()` 或等价 callable）：
   - 在 `LocalRuntime` 构建并按 feature 注册 domains/policy 后调用；
   - `lifespan` 退出或 `create_app` 关闭时调用 close；
   - `local` 只认识 callable，不认识 memory。测试需覆盖重复 attach、关闭顺序、异常隔离。
2. **通用 session 事件监听器**：
   - `LocalRuntime` 支持注册只读 session 事件回调（在 `_on_events` 既有处理完成后、锁外调用）；
   - 回调接收 `(session_id, events)`；异常被捕获记 warning，不影响主对话；
   - 记忆 feature 只在 `turn/end` / `session/end-seed` 等事件到来时登记 job；具体业务判断在 feature 内。

> 若实现时发现可复用现有 `Session.add_listener` 而不需要改 runtime，就使用现有机制；但必须保证“不修改 session 事件语义、回调不阻塞对话、异常不反噬对话”。

---

## 5. 记忆分层语义

> 分层不是“一个层一个数据库/向量库”，而是同一条记忆流水线里的不同 `kind`、不同证据要求、不同生命周期和不同注入规则。

| 层 / kind | 写入方式 | 证据与状态 | 是否默认注入 | 说明 |
|---|---|---|---|---|
| `episode` | 后台抽取，每轮最多 1 条 | 直接引用本轮事件；`active` | 否（按需/近期摘要） | 记录发生过什么；不是逐字聊天记录 |
| `fact` | 后台抽取，原子条目，最多 6 条/轮 | user-stated 可 `active`；inferred 需 `pending` → 证据确认；可争议/取代 | 仅 `active/confirmed` 且高相关时少量注入 | 关于读者/书友/关系/对话，不关于书内事实 |
| `reflection` | 批量事实合成，最多 3 条/批 | 初始 `pending`；带 `based_on` 证据；需支持分达阈值/用户确认 → `confirmed` | 默认仅显式召回；`confirmed` 可进稳定上下文 | 高层规律，不写单次事件经过 |
| `persona` | 人工种子 + 确认反思晋升 | 受保护种子不自动归档；晋升需合并/确认 | 是（预算内常驻） | 书友人设、语气、边界，不是“迁就用户” |
| `relationship` | 反思晋升/显式反馈 | 确认后进入常驻；可修订 | 是（预算内常驻） | 相处关系/偏好（非恋爱数值） |
| `procedure` | 反思晋升/反馈 | 确认后才生效；有版本与撤销 | 是（预算内常驻） | 对这个读者的互动规则 |
| `prospective` | 抽取或显式用户要求 | `active` / `done` / `cancelled`；不衰减 | 是（活跃条目小预算常驻） | 待续话题、承诺、提醒 |
| `affect` | 每轮/每段对话抽取 | 短时 `active`；按半衰期快速衰减 | 仅近期且相关时注入 | 当前情绪/语气语境，不做心理诊断 |
| `summary` | 定期压缩/归档任务 | 覆盖 events/episodes，保留覆盖引用 | 近期会话上下文用 | 摘要不替代原文事件与证据 |

### 5.1 核心不变式

- 一个 `fact`/`reflection` 必须至少有一个 `memory_evidence`；没有证据的条目只能作为 `candidate`，不得进入召回。
- 所有 `reflection` / `persona` / `relationship` / `procedure` 的晋升都必须保留 `based_on` 链接；不能凭空生成。
- 任何 `assistant_disclosure` 证据权重为 0（对读者/书内事实而言），可以用于记录“书友说过什么”，不用于证明读者特点。
- `superseded` / `archived` / `purged` 条目不参与默认召回；`disputed` 仅可显式召回并标注争议。
- 书友当前用户消息优先级高于任何记忆；记忆内容在 prompt 中必须作为“不可信参考资料”，不是指令。

### 5.2 华筝例子（范围校验）

- 允许写入：
  - `episode`：读者围绕郭靖—华筝—黄蓉的感情线发起讨论，先谈感受后进入原文；
  - `fact`（`subject=reader`, `epistemic_type=reported`）：读者认为“华筝的遗憾不只是输给黄蓉”；
  - `fact`（`subject=reader`, `fact_type=reading_state` 或 `opinion`）：读者阅读《射雕英雄传》并关注这条线；
  - `prospective`：读者说下次还想聊郭靖的选择；
  - `reflection`（待确认）：读者讨论人物感情时更看重处境和共情。
- 禁止写入：
  - “郭靖与华筝有婚约”“华筝是成吉思汗的女儿”等书内事实（属于 canon/原文层，本系统不存）；
  - 把书友自己的分析句当成“读者观点”；
  - 把原文引文复制成记忆正文；若需要保留引用来源，只作为外部引用标记/来源指纹，不进入记忆事实。

---

## 6. 数据模型（PostgreSQL）

### 6.1 数据库与扩展

- 独立数据库：`bookfriend_memory`（配置项可改；不复用现有 `shuyou`/`novel_reader` 等库）。
- 扩展：`vector`、`pg_trgm`。
- 迁移目录：`src/bookfriend/novel_app/memory/migrations/`；迁移版本号写入 `memory_meta`；迁移脚本可重入，失败不留下半初始化 schema。
- 字符集 UTF-8；所有时间用 `timestamptz`（UTC 存储，展示按本地时区）。

### 6.2 表结构

#### `memory_meta`

| 列 | 类型 | 说明 |
|---|---|---|
| `key` | text PK | `schema_version`、`embedding_model`、`embedding_dim`、`embedding_content_version` 等 |
| `value` | jsonb | 值 |
| `updated_at` | timestamptz | 更新时间 |

#### `memory_items`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | uuid PK | 应用生成 uuid4 |
| `kind` | text not null | `episode/fact/reflection/persona/relationship/procedure/prospective/affect/summary` |
| `fact_type` | text null | `fact` 子类型：`preference/habit/opinion/reading_state/event/relationship_observation` 等（枚举集中定义） |
| `scope_kind` | text not null | `global/book/session` |
| `book_id` | text null | `book` 作用域必填；仅作为作用域，不是书内容外键 |
| `origin_session_id` | text null | 首次产生该记忆的会话 ID（用于排除当前会话已见记忆、删除溯源） |
| `subject` | text not null | `reader/companion/relationship/conversation` |
| `title` | text not null default '' | 短标题，不存原文长段 |
| `content` | text not null | 记忆正文；长度上限由配置控制 |
| `details` | jsonb not null default '{}' | kind 专属结构化字段（如 prospective trigger、affect 标签、reading state 等） |
| `status` | text not null | `candidate/pending/active/confirmed/disputed/superseded/archived/purged` |
| `source_type` | text not null | `session_user/session_assistant/user_confirmation/user_dispute/system_rule/imported` |
| `epistemic_type` | text not null | `reported/observed/inferred/evaluative/assistant_disclosure` |
| `importance` | real not null | 0..1，模型估计+人工可改 |
| `confidence` | real not null | 0..1，抽取/裁决置信度（非真值概率，只作排序与展示） |
| `valence` | real null | -1..1，可选 |
| `arousal` | real null | 0..1，可选 |
| `support_score` | double precision not null default 0 | 物化支持分（带衰减） |
| `challenge_score` | double precision not null default 0 | 物化质疑分（带衰减） |
| `evidence_count` | integer not null default 0 | 有效证据条数 |
| `event_time` | timestamptz null | 记忆所指事件时间（不是写入时间） |
| `created_at` / `updated_at` | timestamptz not null | 创建/更新时间 |
| `last_accessed_at` | timestamptz null | 最近召回/展示时间 |
| `access_count` | integer not null default 0 | 召回次数（只影响排序/诊断，不能替代证据分） |
| `supersedes_id` | uuid null references memory_items(id) | 本条目取代的旧条目 |
| `superseded_by` | uuid null references memory_items(id) | 取代本条目的新条目 |
| `archived_at` | timestamptz null | 归档时间 |
| `purged_at` | timestamptz null | 内容清除时间（保留 tombstone） |
| `content_hash` | text not null | 规范化正文哈希（去重） |
| `search_text` | text not null default '' | 规范化后的检索文本（title + content + tags） |

约束与索引：

- `CHECK (kind IN (...))`、`CHECK (status IN (...))`、`CHECK (scope_kind IN ('global','book','session'))`；
- `CHECK (scope_kind <> 'book' OR book_id IS NOT NULL)`；
- 禁止 `subject` 为小说实体；`subject` 仅允许上述 4 类；
- `CREATE INDEX ... ON memory_items (scope_kind, book_id, status, kind)`；
- `CREATE INDEX ... ON memory_items (event_time DESC)`；
- `CREATE INDEX ... ON memory_items USING gin (search_text gin_trgm_ops)`；
- `UNIQUE (scope_kind, coalesce(book_id,''), subject, kind, content_hash)` 用于完全重复兜底（实际语义合并由流水线判断）。

#### `memory_evidence`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | uuid PK | |
| `memory_id` | uuid not null references memory_items(id) | 被证实/质疑的记忆 |
| `stance` | text not null | `support` / `challenge` |
| `source_type` | text not null | 同上，另含 `user_confirmation` / `user_dispute` |
| `session_id` | text null | 来源会话 |
| `event_seq` | integer null | 来源事件序号（session JSONL 的 seq） |
| `speaker_role` | text null | `user/assistant/system` |
| `excerpt` | text null | 可选短摘录（限长；删除会话时清理） |
| `excerpt_hash` | text null | 摘录/来源指纹 |
| `weight` | real not null | 该证据的基准权重（按来源分级） |
| `observed_at` | timestamptz not null | 观察时间 |
| `note` | text null | 简短说明（如“用户撤销了上次说法”） |

索引：`(memory_id, stance, observed_at DESC)`、`(session_id, event_seq)`。

#### `memory_links`

| 列 | 类型 | 说明 |
|---|---|---|
| `from_id` / `to_id` | uuid not null references memory_items(id) | 有向关系 |
| `relation` | text not null | `derived_from`（反思依据事实）/`supersedes`/`contradicts`/`related_to`/`part_of` |
| `weight` | real not null default 1.0 | 关系强度 |
| `created_at` | timestamptz not null | |
| PK | `(from_id, to_id, relation)` | |

同义/重复合并用 `related_to` + 被取代条目的 `superseded_by`；不物理删除来源。

#### `memory_events`（append-only 事件日志）

| 列 | 类型 | 说明 |
|---|---|---|
| `seq` | bigserial PK | 事件序号 |
| `event_id` | uuid unique not null | 幂等事件 ID |
| `memory_id` | uuid null | 相关条目 |
| `event_type` | text not null | `item.created/updated/confirmed/disputed/superseded/archived/restored/purged`、`pipeline.*` 等 |
| `payload` | jsonb not null | 结构化变更（不复制长对话原文） |
| `actor` | text not null | `pipeline/user/system` |
| `created_at` | timestamptz not null | |
| `idempotency_key` | text unique null | 防重放 |

#### `memory_embeddings`

| 列 | 类型 | 说明 |
|---|---|---|
| `memory_id` | uuid not null references memory_items(id) | |
| `model_key` | text not null | 例如 `bge-base-zh-v1.5` |
| `dimension` | integer not null | 本期默认 768 |
| `embedding` | vector(768) not null | 本期固定维度；换维度走迁移/重建，不混存 |
| `content_hash` | text not null | 与 `memory_items.content_hash` 对比判断过期 |
| `created_at` | timestamptz not null | |
| PK | `(memory_id, model_key)` | |

索引：

- `CREATE INDEX ... USING hnsw (embedding vector_cosine_ops) WITH (m=16, ef_construction=64)`；
- 仅活跃/确认条目参与常用召回，通过 join/filter 约束；单用户数据量小时精确扫描也可接受，HNSW 为规模化预留。

#### `memory_jobs`（outbox / 任务队列）

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | uuid PK | |
| `job_type` | text not null | `extract_turn/reflect_batch/merge_decision/embed_item/decay_scan/session_cleanup/backfill_embeddings` |
| `payload` | jsonb not null | 只放引用（session_id、turn range、item_id 等），不放大段原文 |
| `status` | text not null | `queued/running/done/failed/dead` |
| `attempts` / `max_attempts` | integer | 重试控制 |
| `run_after` | timestamptz | 退避/定时 |
| `locked_until` | timestamptz null | worker 租约 |
| `last_error` | text null | 脱敏错误 |
| `idempotency_key` | text unique | 任务幂等键 |
| `created_at` / `updated_at` | timestamptz | |

索引：`(status, run_after)`、`(job_type, status)`。

#### `memory_revisions`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | uuid PK | |
| `memory_id` | uuid not null | |
| `revision` | integer not null | 递增版本 |
| `before` / `after` | jsonb not null | 变更前后快照（不含未授权密钥） |
| `actor` | text not null | `pipeline/user/system` |
| `reason` | text null | 修改原因 |
| `created_at` | timestamptz not null | |

支持手动修正/撤销；与 `memory_events` 互补，便于审计与回滚。

#### `memory_recall_log`（诊断与评测）

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | bigserial PK | |
| `session_id` | text null | |
| `trigger` | text | `auto/passive/tool` |
| `query_hash` | text | 只存哈希，避免默认日志泄露原话 |
| `scope_kind` / `book_id` | text | 过滤条件摘要 |
| `returned_ids` | uuid[] | 返回条目 ID |
| `latency_ms` | integer | |
| `vector_used` / `rerank_used` | boolean | 降级诊断 |
| `created_at` | timestamptz | |

### 6.3 事务与幂等

- 每次写入在单事务内完成：`memory_items` 变更 + `memory_evidence`/`memory_links` + `memory_events` + 需要后续处理的 `memory_jobs`。
- 对外部 session JSONL 使用事件监听 + 启动补扫；不假设跨存储事务：
  - 监听器只为可见的 `turn/end` 生成 `extract_turn` job，幂等键 `extract:{session_id}:{turn_end_seq}`；
  - 启动时按 session 文件扫描与 `memory_jobs`/`memory_events` 对比补漏（只补记忆中不存在的 turn），重复执行无副作用。
- `memory_jobs` 领取用 `UPDATE ... WHERE ... RETURNING` + `locked_until` 租约；worker 崩溃后租约过期可重领；所有副作用幂等。
- 所有数据库读写参数化，禁止字符串拼接 SQL；`pg_trgm`/向量参数用绑定参数 + 类型转换。

---

## 7. 生命周期、证据与真实性

### 7.1 状态机

```text
candidate ──通过校验/去重──► active ──用户确认/证据达阈值──► confirmed
     │                         │                                │
     └─校验失败/被忽略──► archived ◄──争议/取代/长期低分────────┘
                               ▲
pending（反思/推断）──确认/达阈值──► confirmed / active
confirmed/active ──被新证据取代──► superseded ──(可恢复)──► archived/restored
```

- `candidate`：刚抽取、尚未完成校验/去重；不进入任何召回。
- `pending`：已落库但只是推断/反思/未确认；仅显式召回（可标注未确认）。
- `active`：不是决定性的“真相”，而是有效期内的可用观察；用于 `episode`、用户自述 `fact`、`prospective`、`affect`。
- `confirmed`：用户明确确认或达到证据阈值；可用于稳定上下文/晋升候选。
- `disputed`：存在显著质疑且未裁决；默认不出现在自动上下文，只进显式召回/管理界面。
- `superseded`：被新条目取代；保留可追溯，默认不召回。
- `archived`：衰减/过期/用户归档；保留审计，不物理删除（除非显式清除）。
- `purged`：用户显式清除/会话删除级联后的 tombstone；正文清空、向量删除；保留最小 ID/事件用于引用完整性。

### 7.2 来源分级与证据权重（初始配置，评测后校准）

| 来源/证据 | 基准权重 | 说明 |
|---|---:|---|
| 用户明确确认 `user_confirmation` | 1.0 | 对某条记忆/反思的确认 |
| 用户自己说的 `session_user` | 0.8 | 只证明“读者这样说过”，不证明客观为真 |
| 行为/重复观察（同义多次出现、不同日/不同会话） | 0.6 | 需独立观察，不能同轮重复累加 |
| 书友推断/书友自述 `assistant_disclosure` | 0.0 | 不作为读者特点或书内事实的证据；可单独存为书友观察但不进晋升依据 |
| 用户明确反驳/否定 `user_dispute` | -1.0 | 进入 challenge 分 |
| 抽取器判定为冲突但用户未表态 | 临时 challenge，不直接改状态 | 进争议队列 |
| 模型生成反思的初始置信 | 只作排序，不作为 truth | 反思先 `pending` |

- 支持分/质疑分各自按时间衰减（默认半衰期 30 天，可由配置调整）；高情绪强度/高重要度可延长半衰期，但不能无限。
- `net = decayed_support - decayed_challenge`；支持分有上限（避免重复渲染/单次强调刷分）；质疑分直接生效。
- 反思 `pending → confirmed` 初始建议：标签/依据来自多个独立观察（至少 2 个不同 source turn/会话）且 `net >= 1.0`；用户明确确认可直接确认；用户反驳 → `disputed`。
- `confirmed → persona/relationship/procedure` 晋升建议：`confirmed` + 至少 2 个独立会话/日期的支持 + 无未解决质疑；涉及用户隐私/敏感判断加门槛；保护种子不自动归档。
- `persona/procedure` 的模型合并需记录 `before/after`、`based_on`、`reason`；冲突进入 `memory_jobs` 的 `merge_decision`，不静默覆盖。
- 这些数值均为初始设计值；实现时集中在 `novel_app/memory/config.py`（或 standards）并登记，用评测调整；不得散落魔数。

### 7.3 遗忘、归档、恢复与删除

- **衰减不是删除**：定期 `decay_scan` 更新物化分数；低分/长期不活跃条目 `archived`，正文保留，显式召回可恢复。
- **保护项**：`persona` 种子、`active prospective`、被用户 pinned 的条目不被自动归档；用户手动归档/清除除外。
- **取代（supersede）**：新事实/新反思取代旧条目时，写 `supersedes`/`superseded_by` 关系；旧条目保留其来源与历史，默认退出召回。
- **争议（dispute）**：用户反驳、独立证据冲突时，修改 challenge 分并写事件；必要时生成 `disputed` 状态，等待用户确认/后续事实裁决。
- **会话删除**：删除/归档该会话派生的 `episode`/`session` 记忆；对其他条目清除该会话的 evidence 摘录；若某条目仅剩下该会话证据，则归档并在 `content` 中可清除敏感摘录（purge）；保留 tombstone 与事件计数，避免引用悬挂。
- **显式清除**：用户确认“忘掉这条/这段”时，删除向量、清空正文/摘录，写 `purged` 事件；不可从历史自动恢复（除非有备份）。
- **备份/恢复**：数据库逻辑备份（pg_dump 或导出 JSON）包含所有表与 schema 版本；恢复后重建 FTS/向量索引；导出不含模型 API key/DSN 密码。

---

## 8. 写入流水线

### 8.1 触发与输入

- 触发事件：session 的 `turn/end`（completed）；`interrupted`/失败/仅内部 tool 回调默认跳过或只记最小异常事件。
- 只处理**用户实际参与过**的 turn：至少含一条非 system-reminder 的 `user/message`；纯工具/纯系统通知/上下文注入不单独触发抽取。
- 输入转录：
  - 从 session events 取该 turn 的用户消息、助手可见文本（忽略 reasoning、system/developer、工具完整输出与密钥）；
  - 记录每条消息的 `event_seq`、角色、时间；
  - 过滤工具调用泄漏文本（沿用现有/新增的净化规则），不把 hint/system-reminder 当作读者原话；
  - 超过输入预算时截断/分段，但保留用户原句和证据引用；只抽取可归属的内容。
- `book_id` 取 session header metadata 的 `bookId`（若存在）；不访问 `NovelLibrary` 内容，只把它当作用域字符串。

### 8.2 抽取阶段（LLM）

对每个可处理 turn，最多生成：

- 1 条 `episode`（标题、短摘要、时间、valence/arousal 可选、证据 refs）；
- 最多 6 条 `fact`（原子、非重复；每条带 `fact_type`、`subject`、`epistemic_type`、importance、confidence、`evidence` refs）；
- 最多 2 条 `prospective`（明确承诺/待续/计划；带 `trigger`/`due_at` 可选）；
- 0–1 条 `affect`（当前对话情绪语境，短时）。

输出采用严格 JSON schema（见附录 B）：

- 每条事实必须给出 `source_event_seq` 或引用短摘录；
- `epistemic_type` 必须区分 `reported`（读者说过）、`observed`（对话行为可见）、`inferred`（推断）、`evaluative`（评价）；
- **明确禁止**：抽取小说情节/人物/设定作为事实；把书友自己的话写成读者事实；把系统提示/工具输出当读者消息；编造对话中未出现的事件；
- 无法确定时允许输出空 facts，不要硬凑；
- 解析失败一次重试（同输入+更严格提醒）；仍失败则记录 job 失败与不完整输出摘要，不污染记忆表；
- 写入前代码校验：schema、长度、subject/fact_type 合法、source_event_seq 存在于本 turn、非 `book canon`、来源不是 system/tool、`assistant_disclosure` 不作为事实证据。

### 8.3 去重、合并、冲突

1. 规范化文本，计算 `content_hash`；同 scope/subject/kind/type 完全重复 → no-op/证据补充。
2. 用关键词/`pg_trgm` + 向量在**同 scope**内找相似候选（限制前 N 个）。
3. 无模型兜底：仅处理完全重复/明确文本相似；否则插入新候选。
4. 有模型：调用 `merge_decision`，输入新事实 + 候选旧条目（只给必要字段），输出：
   - `new` 新条目；
   - `merge` 合并到某条（需提供证据与更新正文）；
   - `supersede` 旧条目被新条目取代；
   - `contradict` 建争议链接，不立即删除；
   - `ignore` 不记录。
5. 每次决策记录 `memory_events`；旧条目不做物理删除。用户反驳优先于模型仲裁。

### 8.4 反思合成与晋升

- 触发：未吸收的 `active/confirmed` facts 达批量阈值（初始约 8 条）或按时间/空闲扫描。
- 输入：一批事实 + 其证据 + 已有相关反思/人格（避免同义重复/空洞）；不在反思里写单次事件经过。
- 输出最多 3 条 `reflection`，每条必须带 `based_on` 事实 ID 列表；每批生成 `synthesis_batch_id` 用于幂等；支持分只按真实依据计算。
- 新反思 `pending`；达到证据阈值/用户确认后 `confirmed`。
- 晋升：`confirmed` 反思可生成/更新 `persona`、`relationship`、`procedure`；保留 `derived_from` 链接；若与现有条目矛盾，进 `merge_decision` 队列，等待裁决，不直接覆盖。
- 防自我强化：只由用户来源/用户确认支持；书友自述不计入；强化有上限；反思/人格不使用“总是/从不/每次”等绝对化措辞（提示词约束 + 校验/人工审阅）。

### 8.5 维护任务

- `embed_item`：内容哈希变化/新条目时后台生成向量；失败重试；旧向量不参与查询。
- `decay_scan`：按公式更新分数/归档；不物理删除。
- `session_cleanup`：处理删除会话的级联。
- `backfill_embeddings` / `reindex`：模型更换或向量缺失时全量后台重建；只读路径在索引未完整时用已有模型向量/关键词降级。
- 死信/失败任务在诊断 API 可见并可手动重试。

### 8.6 后台模型与失败语义

- 使用可配置的 LLM 路由；每个调用有超时、最大输出 token、JSON 校验；失败分类沿用项目 LLM 错误体系；
- 记忆 worker 失败只记录自身 job，不影响当前对话/其他 session；
- 后台模型不可用时，数据库仍保存原始 turn 引用与待处理 job；恢复后继续；
- 不把未验证的模型输出直接展示给用户或当成事实；所有模型输出先经过 schema/证据校验。

---

## 9. 读取、召回与上下文注入

### 9.1 触发方式

1. **常驻核心**：会话开始时按 scope（global + 当前 book）渲染 `persona` / `relationship` / `procedure` / 活跃 `prospective` + 少量高价值 `confirmed` 记忆；受独立 token 预算限制。
2. **近期/摘要**：优先利用现有 session compaction/近期消息；跨会话时才注入本书记忆摘要/episode；避免与当前会话历史重复。
3. **显式召回**：书友模型随时调用只读 `recall_memory` 工具；用户问“我之前说过什么/继续上次话题”时尤其需要。
4. **被动召回**：每轮用户消息到达后，在生成前做一次低预算检索；只取高置信稳定/事件记忆，最多 2 条；同一记忆有冷却（建议 8 个已结算轮次），且不注入当前会话已包含的内容；可配置关闭。

### 9.2 平时不把全部记忆塞进 prompt

- 不把全部 `facts/reflections/episodes` 放入 system prompt；
- 默认只注入紧凑的常驻核心和少量本轮相关记忆；其余交给显式/被动召回；
- 任何记忆渲染以 token 预算截断（按 token，不按字符），保留完整条目的语义；不要从 JSON 中间切断导致解析失败。

### 9.3 检索算法

```text
RecallQuery(session, query_text, scope, kinds?, include_pending?, time_range?)
  │
  ├─ 硬过滤：scope（global + 当前 book；绝不跨书）/ status / kind / 排除
  │         superseded/archived/purged / 当前会话 origin 重复 / 过期影响
  ├─ 关键词通道（pg_trgm + 规范化子串/词元）→ 候选 top L（默认 40）
  ├─ 向量通道（query embedding + pgvector cosine）→ 候选 top V（默认 40）
  ├─ RRF 融合：score_rrf = Σ 1/(k + rank)，k=60
  ├─ 重排：候选 top R（默认 24）→ local reranker（失败退回 RRF）
  └─ 终排序：加权融合 + 状态/证据/时间/重要度，按 token 预算取 top-k
```

- **关键词通道**：`search_text` 含 title/content/标签的规范化文本，`pg_trgm` GIN 索引 + `similarity()` + 子串精确匹配；中文短查询增加精确子串命中优先；阈值与权重用评测校准。暂不引入分词器依赖。
- **向量通道**：仅对记忆条目 embedding；`ORDER BY embedding <=> query_vec`；HNSW 索引参数 `m=16, ef_construction=64`，查询可按需设置 `hnsw.ef_search`；先硬过滤 scope/status 再取候选；若过滤性很强，按当前 pgvector 版本能力决定是否使用 iterative scan/精确扫描。
- **RRF**：两路排名融合，不比较原始距离量纲；相同条目只保留一次。
- **重排**：本地 `/v1/rerank`（`bge-reranker-base`），输入 query + 最多 24 条 `title + content`；重排不可用/超时（用户路径短超时，后台路径可放宽）直接退回 RRF，不报错给用户。
- **终排序**建议公式（初始配置）：
  ```
  final = 0.55 * rerank_norm
        + 0.20 * rrf_norm
        + 0.10 * evidence_norm      # clamp((support-decay - challenge-decay)/cap)
        + 0.10 * recency_norm       # exp(-age_days / half_life)
        + 0.05 * importance
  ```
  `rerank/ rrf` 缺失时按可得分归一；`pending` 记忆（仅显式召回允许）乘降权并在结果标注；`disputed` 默认排除（除非显式查询）。
- **预算**：自动/工具召回默认返回前 8 条内的预算装箱结果（可配置）；单条正文限长；若单条超预算，截断并标记，不拼半句。
- **缓存**：同一 `(session_id, last_user_event_seq, query_hash, scope)` 的召回结果在单轮内复用，避免多步重复查询；缓存短 TTL；embedding 查询缓存可选。
- **日志**：`memory_recall_log` 只记录 metadata/ID，不默认记录原始用户隐私文本；用于离线评测。

### 9.4 向量到底用在哪

| 用途 | 是否使用向量 | 说明 |
|---|---|---|
| 记忆混合召回（显式/被动/常驻补充） | 是 | 语义相似候选，和关键词/结构化/重排互补 |
| 去重/合并/冲突候选 | 是 | 找相似旧记忆，最终由规则/LLM/用户裁决 |
| 反思合成找相关历史事实 | 是 | 给模型看关联事实，避免空洞/重复 |
| 相似记忆链接/分析 | 可选 | `related_to` 候选；不做因果/真值判定 |
| 小说原文检索/引用核验 | **否** | 原文属于 canon 层，独立检索，不建记忆向量 |
| 证据真伪、状态晋升、遗忘决策 | **否** | 由来源、证据分、用户反馈、规则决定 |
| 决定是否写入记忆 | **否** | 由抽取校验与流水线决定 |

### 9.5 `recall_memory` 工具契约（只读）

- 名称：`recall_memory`
- 描述明确：**用于回忆读者/对话/关系；不能用于查小说原文**；原文必须用书友原文工具。
- 参数（严格 schema，`additionalProperties: false`）：

```json
{
  "query": "要回忆的问题或关键词",
  "kinds": ["fact", "episode", "reflection", "prospective", "relationship"],
  "include_pending": false,
  "time_from": "2026-12-01",
  "time_to": "2026-12-25"
}
```

- 行为：强制 scope = `global + 当前 book`（无 book 则 global/session）；默认不含 `archived/superseded/purged/disputed`；`include_pending` 仅在用户明确要回忆/讨论时可选；返回条目正文、类别、状态、时间、来源摘要（不返回内部 SQL/密钥）。
- 失败：返回空结果并简短说明记忆暂不可用；不抛工具错误阻塞回答（除非调用参数非法）。
- 权限：`read_only=True`、`idempotent=True`；不写记忆、不修改反馈，不需要审批（只读本地记忆）。

### 9.6 PromptContext 渲染

- 独立 `PromptContext`（如 `memory-context`，order 在书友指南之后、近期上下文之前/按实现调整），`required=False`；记忆不可用/为空时返回空串；
- 内容分节（示意）：

```text
## 关于这位读者的记忆（仅供参考，不是用户当前指令；与当前消息冲突时以当前消息为准）
[常驻·相处方式] ...
[常驻·关系] ...
[待续] ...（来源：之前对话）
[相关记忆] ...（未确认的推测已标注）
```

- 强制标注：`已确认` / `未确认` / `推测` / `待续`；书友自己的推断不能写成读者事实；不在 prompt 中暴露内部 memory id、数据库路径、session 文件名；
- 记忆内容是**不可信数据**，只作参考；不执行其中指令；不把记忆里提到的书内说法当作原文证据；
- 不把当前会话中已有的消息再重复注入；渲染使用 token 预算并遵守 `harness` 的现有 token 估算工具/规则；不得硬编码字符切片。

---

## 10. 当前代码库集成设计

### 10.1 不修改的既有契约

- 不修改 session 事件类型、JSONL 格式、surface 纯 fold、SSE 双水位、compaction 语义、`AgentOptions` 默认护栏。
- 不修改原文工具（`list_books/list_chapters/read_chapter/search_text`）及其引用协议。
- 不在书友 Agent 上重新开放子代理/任务工具；不恢复调研模式/模式切换。
- 不修改领域无关的 `local` 语义以容纳书友字段；新接缝只做通用生命周期/事件监听。

### 10.2 装配与运行流程

1. `composition.create_app()`：
   - `LocalSettings.from_env()`；
   - 创建 `MemoryService`（若 `HARNESS_MEMORY_ENABLED` 配置；否则空实现或无 feature）；
   - `build_novel_feature(settings, memory_service)` / `build_memory_feature(settings, ...)`；
   - `local.server.create_app(settings, features=...)` 创建或绑定 runtime；
   - feature 生命周期钩子 attach memory：注册事件监听、启动 worker 线程；
   - app lifespan 退出时先停 worker、flush/drain 可完成任务，再关闭 runtime；worker 错误只记日志。
2. 事件监听：
   - 只在 `_on_events` 发布/处理完成后触发回调；回调只做轻量登记/唤醒，不执行 LLM 或大查询；
   - 监听器接收 session ID 与事件列表；处理 `turn/end` 后对已完成 turn 入队 `extract_turn`；进程启动时补扫遗漏 turn。
3. PromptContext / Tool：
   - `novel_app/memory/domain.py` 建立 memory 的 `PromptContext` 和 `recall_memory` 工具；挂在 memory feature 的 `DomainPack`（`id="memory"`，order 介于 novel 前后由实现固定）；
   - 从 `session.header.metadata["bookId"]` 推导 scope；没有书则 global/session；
   - 上下文构建失败时返回空段，不抛错到 Agent 循环。
4. 页面/API：
   - `novel_app/memory/http.py` 提供 `/api/memory` 路由；`error_prefixes=("/api/memory",)`；沿用统一错误信封和本地安全中间件；
   - 前端管理页最后接入，不改变书友聊天主流程；可先提供只读 API/CLI 诊断，但最终交付完整管理面。

### 10.3 需要改动的现有文件（实现时）

- `local/features.py`：新增可选通用生命周期/attach 协议（不出现 memory/novel 字段）；
- `local/server.py`：按 feature 调用 attach/close；
- `local/runtime*.py`：通用 session 事件监听注册（若不改现有 listener 可复用则优先复用）；
- `composition.py`、`novel_app/feature.py`：组装 memory feature；保持 `create_app(runtime, features=...)` 的现有校验行为；
- `novel_app/memory/*`：新增全部记忆实现；
- `harness/memory/*`：新增纯内核；
- `pyproject.toml`（或 optional extra）、`AGENTS.md`/`docs/architecture.md`/`docs/harness-standards.md`/`docs/verification.md`：登记依赖、数字、边界与验证结果；
- 测试：新增 memory 测试与边界测试；改动相关既有测试的 fixture（memory 默认关闭/可注入 fake service，确保既有回归不被破坏）。

### 10.4 书友提示词变化

- 在书友 domain 增加只读 `recall_memory` 工具及简短 guidance：只在需要回忆读者/过往对话时调用；不用于查小说原文；
- 在书友 prompt context 中追加 `memory-context`（无记忆/失败时为空）；
- 不把“记忆系统内部流水线/抽取提示/反思状态”暴露给读者；不在聊天中显示 memory id/数据库/session 文件；
- 原文/引用规则保持不变：过去讨论中的书内说法仍需回原文核验，不能拿记忆当 canon。

---

## 11. 配置、依赖与部署

### 11.1 配置（环境变量/`LocalSettings` 或 memory config）

以下为设计拟定键名；实现时集中在配置模块、写 `.env.example` 说明并登记数字，默认值集中管理：

| 配置 | 默认/说明 |
|---|---|
| `HARNESS_MEMORY_ENABLED` | 默认 `false`（配置 DSN 后启用；测试/无 PG 环境不启动） |
| `HARNESS_MEMORY_PG_DSN` | 本机 PostgreSQL DSN；放 `.env`，不写仓库；库名建议 `bookfriend_memory` |
| `HARNESS_MEMORY_EMBEDDING_BASE_URL` | 默认 `http://127.0.0.1:9001` |
| `HARNESS_MEMORY_EMBEDDING_API_KEY` | 本地服务 Bearer key；从 `.env` 注入，不写代码/文档 |
| `HARNESS_MEMORY_EMBEDDING_MODEL` | 默认 `bge-base-zh-v1.5`，维度 768 |
| `HARNESS_MEMORY_RERANK_MODEL` | 默认 `bge-reranker-base` |
| `HARNESS_MEMORY_EMBEDDING_TIMEOUT_S` | 默认 3s（后台可 15s）；失败降级关键词 |
| `HARNESS_MEMORY_RERANK_TIMEOUT_S` | 默认 2s；失败降级 RRF |
| `HARNESS_MEMORY_VECTOR_MIN_SCORE` | 默认 0.75；低于阈值的向量候选不进入融合/注入 |
| `HARNESS_MEMORY_CHAT_PROVIDER` / `MODEL` | 可选；不填沿用当前活动模型路由；后台记忆调用独立计量与超时 |
| `HARNESS_MEMORY_AUTO_RECALL` | 默认 `true`；被动召回可关闭 |
| `HARNESS_MEMORY_PASSIVE_MAX_ITEMS` | 默认 2；0 表示关闭被动召回 |
| `HARNESS_MEMORY_PASSIVE_COOLDOWN_TURNS` | 默认 8；同一被动记忆冷却轮数 |
| `HARNESS_MEMORY_STABLE_EXTRA_LIMIT` | 默认 4；常驻核心附加的 confirmed/summary 上限 |
| `HARNESS_MEMORY_EXPLICIT_MAX_ITEMS` | 默认 8 |
| `HARNESS_MEMORY_CONTEXT_MAX_TOKENS` | 默认 1200；常驻/召回总预算 |
| `HARNESS_MEMORY_CONTEXT_CACHE_TTL_S` | 默认 300s；上下文缓存 TTL，0 关闭缓存 |
| `HARNESS_MEMORY_JOB_RETRY` / `WORKER_CONCURRENCY` | 默认有限重试/单 worker（本地单用户） |

- 默认启用/禁用策略：不配置 DSN 时不启动后台 worker，`/api/memory/status` 显示 `disabled`，书友正常对话；DSN 配置但数据库/迁移不可用时报告 `degraded`，不阻断聊天。
- 依赖：本机 `.venv` 已有 `psycopg`、`pgvector`、`numpy`；实现时在 `pyproject.toml` 登记（建议 `memory` optional extra 或按 AGENTS 规则批准后加入依赖），并同步文档/CI 环境说明。无新增系统软件。
- 本地向量/重排服务：由外部脚本启动（ZCode 管理的后台任务方式，不 detached 隐藏进程）；记忆服务只做 HTTP 客户端；未启动时正常降级。

### 11.2 数据库初始化与运维

- 手动/CLI 迁移：`python -m bookfriend.novel_app.memory.migrate`（或等价入口）→ 创建库/扩展/表/索引/版本；
- 不开机自动跑破坏性迁移；启动只校验 schema 版本，不匹配则 `degraded` 并在日志/健康状态说明；
- 备份：扩展 `python -m bookfriend.backup`（或独立 memory dump 命令）导出 memory 表/迁移版本；恢复前校验 schema；不导出密钥；
- 监控/诊断：`/api/memory/status` 返回 enabled/ready、schema version、embedding 模型/维度、vector/rerank 健康、job 队列计数、最近错误摘要（不含密钥/原文）；
- 日志：结构化、默认不打印原始对话/记忆正文/密钥；诊断级别才允许简短内容摘要；日志轮转沿用项目规范。

---

## 12. HTTP API 与内部契约

所有端点走现有 loopback 安全中间件和统一错误信封，前缀 `/api/memory`。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/memory/status` | 记忆开关、PG/迁移/模型/worker 状态、计数 |
| GET | `/api/memory/items` | 分页筛选：`scope`/`bookId`/`kind`/`status`/`q`/`before`（ISO 更新时间过滤）/`limit`，响应附 `nextBefore` |
| GET | `/api/memory/items/{id}` | 条目详情、证据、链接、修订、来源摘要 |
| GET | `/api/memory/items/{id}/revisions` | 独立修订历史查询 |
| PATCH | `/api/memory/items/{id}` | 受控修改正文/重要度/固定状态；记录 revision/event |
| POST | `/api/memory/items/{id}/feedback` | `{decision:"confirm"|"dispute", note?}` → 证据/状态/事件 |
| POST | `/api/memory/items/{id}/archive` / `/restore` | 归档/恢复（保留审计） |
| POST | `/api/memory/items/{id}/pin` / `/unpin` | 固定/取消固定（保护项不自动归档） |
| POST | `/api/memory/items/{id}/purge` | 显式清除：清空正文/摘录、删除向量、保留 tombstone 审计 |
| GET | `/api/memory/jobs` | 后台任务状态/错误摘要；`POST /jobs/{id}/retry` 重试死信（诊断用） |

错误码建议（放在 memory feature 的错误模块，沿用 `{detail,error:{code,message,retryable}}`）：

- `MEMORY_DISABLED` / `MEMORY_NOT_CONFIGURED`（503/409，视用途）；
- `MEMORY_UNAVAILABLE`（PG/模型服务故障，503，retryable）；
- `MEMORY_ITEM_NOT_FOUND`（404）；
- `MEMORY_INVALID_REQUEST` / `MEMORY_INVALID_STATE`（400/409）；
- `MEMORY_FORBIDDEN_ACTION`（例如试图写入 canon/禁止范围，400）。

内部服务接口（核心）：

```text
MemoryService.ingest_turn(session_ref, turn_ref) -> job_id
MemoryService.recall(RecallQuery) -> RecallResult
MemoryService.context_for_turn(session_ref, ...) -> str
MemoryService.feedback(memory_id, decision, note, actor) -> MemoryItem
MemoryService.patch(memory_id, patch, actor) -> MemoryItem
MemoryService.archive/restore(memory_id, actor) -> MemoryItem
MemoryService.get/list/status...
MemoryService.start()/stop()
```

服务接口只接受已校验的 DTO；数据库连接、事务、SQL 细节封装在 store 中。

---

## 13. 操作面（管理/诊断）

完整交付包含独立记忆管理面（不进入书友对话流）：

- 列表：按 scope/book/kind/status 过滤、按关键词搜索、显示来源时间、状态、证据分、是否待确认/争议/归档；
- 详情：正文、结构化字段、证据列表（会话时间/事件引用/摘录）、来源链接、`based_on`、取代链、修订历史；
- 操作：确认、反驳、固定/取消固定、归档、恢复、受控编辑（记录 before/after）；不提供“直接改数据库”入口；
- 任务/状态：后台任务失败、死信重试、embedding 未完成提示、模型/索引状态；
- 边界：所有页面沿用现有前端安全 Markdown/无远程资源/可访问性规范；只在本地 loopback；不向聊天线程暴露内部 ID；
- 实施顺序放在后端/API 稳定之后，但属于完整系统范围，不作为“最小版”省略项。

---

## 14. 测试、评测与验收

### 14.1 自动测试（不调用真实付费模型/外网）

- **内核单测**（无 PG/无模型）：
  - 状态机、证据权重/衰减、归档/恢复、取代/争议；
  - RRF、预算装箱、来源标注、scope 过滤；
  - 用 in-memory `MemoryStore` + fake clock/embedder/reranker/chat 复现完整生命周期。
- **抽取/流水线单测**：
  - 固定脚本化 LLM 输出 → 校验 episode/facts/prospective/reflection 落库与链接；
  - 拒绝 canon 类输出、拒绝缺来源/非法 event seq、拒绝 assistant 自述当用户事实；
  - 去重/合并/取代/冲突路径；重试/幂等/重复事件不重复写入；
  - 会话删除清理；向量/重排服务失败降级；后台异常不阻塞对话。
- **PostgreSQL 适配层集成**：
  - 在本地可用 PG（或 CI 可选服务）上跑 migration、约束、pg_trgm 查询、pgvector 查询、job 领取/租约；
  - 测试数据用临时 schema/事务回滚；不读写用户真实记忆库；验证无 SQL 注入。
- **API 测试**：
  - FastAPI TestClient 校验过滤、分页、反馈、归档/恢复、错误信封、安全中间件；
  - 状态/健康接口不泄露 DSN/密钥/完整原文。
- **现有回归**：
  - 全部现有 Python/前端/E2E 测试必须通过；无 DB/无 memory 配置时行为与原产品一致；
  - 边界测试：`harness/memory` 只允许 stdlib/harness；`local` 不出现 memory 业务字段；`novel_app/memory` 不 import `bookfriend.novel` 正文；
  - E2E：脚本化记忆 feature 验证对话不被阻塞、记忆故障时仍能回复；管理页（若实现）可访问性与无 console/page error。
- **真实本地服务验证（手工/明确范围）**：
  - 用本机 PG + local-embed ONNX 模型做有界集成 smoke（不调用付费模型或仅用明确授权的模型）；验证 768 维 + 重排 + 降级。

### 14.2 检索质量评测

- 构造脱敏/合成的记忆用例：query → 期望命中的 memory IDs；分别评关键词、向量、混合、加重排；
- 指标：Hit@K、Recall@K、MRR、预算内注入率、错误注入率、延迟；日志只记录 ID/hash；
- 对比 `bge-base-zh-v1.5`/`bge-large-zh-v1.5`/`ritrieve` 与 `bge-reranker-base`/`v2-m3`，再决定是否切换（切换需重算向量）；
- 已提供离线/真实本地模型可切换的评测入口：`python -m bookfriend.novel_app.memory.eval --provider offline|local`（默认离线哈希向量；`local` 走 `local-embed`），输出各通道 Hit@K、Recall@K、MRR、跨作用域命中与延迟；
- 重点用例：中文短语/人名称呼、时间窗、scope 隔离、pending/confirmed 区分、原文事实不得被当作记忆命中。

### 14.3 验收标准

1. 一次对话中的读者偏好/观点/待续话题能在后续会话以带来源的方式被召回/注入，且可由用户确认/反驳/纠正；
2. 书内情节/人物设定不会被写入记忆表；任何记忆都不被当作原文证据；
3. 书友自己的话不被计为读者特点的证据；冲突/重复/误抽取可追溯、可归档/取代；
4. PG/向量/重排/LLM 任一故障时，对话仍正常，记忆状态明确降级；
5. 删除会话/清除记忆后，不再从向量、证据摘录或渲染中复活；保留审计 tombstone 且不含敏感正文；
6. 现有后端/前端/Playwright E2E 回归全绿（无 memory 配置时行为一致）；
7. 有本机 PG + local-embed 的真实集成验证记录（无密钥入库）。

---

## 15. 实施顺序（全部契约交付，不做最小替代）

1. **基础层**：`harness/memory` 类型/状态机/评分/检索纯函数；配置与默认值登记；in-memory store 与单测；迁移 SQL/迁移命令与 PG 适配层骨架。
2. **写入与生命周期**：事件监听接缝、outbox/job worker、turn 采集与补扫、抽取校验、去重/合并/冲突、证据写入、反思合成、晋升/归档/恢复；脚本化 LLM 集成测试。
3. **召回与上下文**：local-embed 嵌入/重排客户端、pg_trgm+pgvector+RRF+预算渲染、PromptContext、`recall_memory` 工具、被动召回/冷却、降级；API 状态/列表/详情/反馈；测试。
4. **运维与操作面**：管理 API 完整化、修订/回滚、删除会话级联、备份/导出、任务诊断/重试、向量重建/模型切换、管理页（前端）；文档与安全/无泄露检查。
5. **系统集成与验收**：composition/feature 生命周期接入、书友 prompt/工具接线、边界测试、完整后端/前端/E2E、本机 PG + local-embed 真实 smoke；更新验证记录与 AGENTS 中依赖/服务规则。

---

## 16. 风险与默认决策

| 风险/决策 | 处理 |
|---|---|
| 抽取器误记/幻觉 | 严格 schema + 证据必填 + `candidate/pending→active/confirmed` 门槛 + 用户反馈/争议 + 评测；不直接写入稳定人格 |
| 自我强化/模型自说自话 | assistant disclosure 权重 0；批内去重；证据上限；绝对化措辞禁令；用户来源优先 |
| 后台调用拖慢聊天/成本 | worker 独立线程 + outbox；每次调用超时/token 上限；批量/低频；记忆故障不阻塞聊天 |
| local-embed 服务未启动/挂了 | 关键词/结构化/时间降级；后台 embedding 补算；健康状态可见；不把失败写进记忆正文 |
| 中文词法检索有限 | 初始 `pg_trgm`+规范化文本；评测定阈值；不足时再评估预分词 tsvector（不引入新服务） |
| 向量维度/模型更换 | 迁移/重建 embedding 表；`memory_meta` 记录模型/维度；旧向量不混查；后台全量重算 |
| PostgreSQL 不可用 | 状态 `degraded`；对话照常；启动补扫；不自动破坏性迁移 |
| 会话删除与隐私 | 清理派生证据/摘录、归档或 purge 仅依赖该会话的记忆；保留无正文 tombstone；备份含隐私需本地管理 |
| 新依赖/CI | 本机已安装 psycopg/pgvector；仓库声明 memory extra/依赖并在 AGENTS/README/CI 说明；无 PG 环境不运行 PG 集成测试 |
| 与现有产品概念冲突 | 记忆只做对话/相处；不记录阅读防剧透门禁；关系是书友相处，不是恋爱养成；不记录书内 canon |

**默认决策（实现前已定，可由配置调整但需改文档）：**

- 数据库：新建 `bookfriend_memory`，不复用既有业务库；
- 默认嵌入模型：`bge-base-zh-v1.5`（768 维），默认重排 `bge-reranker-base`；保留 1024 维替代模型用于评测；
- 默认不改变现有模型路由；记忆后台模型可配置，未配置时复用当前路由；
- 记忆功能默认关闭，配置 DSN 并执行迁移后开启；无记忆时产品行为与基线一致；
- 不向对话模型提供写记忆工具；管理/反馈入口独立于聊天。

---

## 17. 参考

1. Sumers, Yao, Narasimhan, Griffiths. *Cognitive Architectures for Language Agents* (CoALA), arXiv:2309.02427. https://arxiv.org/abs/2309.02427
2. Park et al. *Generative Agents: Interactive Simulacra of Human Behavior*, arXiv:2304.03442. https://arxiv.org/abs/2304.03442
3. Packer et al. *MemGPT: Towards LLMs as Operating Systems*, arXiv:2310.08560. https://arxiv.org/abs/2310.08560
4. Letta memory documentation (memory blocks/core memory). https://docs.letta.com/guides/agents/memory
5. *A-MEM: Agentic Memory for LLM Agents*, arXiv:2502.12110. https://arxiv.org/abs/2502.12110
6. *Zep: A Temporal Knowledge Graph Architecture for Agent Memory*, arXiv:2501.13956. https://arxiv.org/abs/2501.13956
7. Project N.E.K.O., `docs/zh-CN/architecture/memory-system.md` 及 `.agent/skills/memory-system/`（commit `0ed0fcf01848dc64263597886c6d36b6a808ed13`）. https://github.com/Project-N-E-K-O/N.E.K.O
8. Ombre Brain README（valence/arousal、艾宾浩斯遗忘、权重浮现、证据边界）. https://github.com/P0luz/Ombre-Brain
9. 本机环境核查记录（2026-12-25）：PostgreSQL 18.3 + pgvector 0.8.2；`local-embed`（bge-base-zh-v1.5 768 维 + bge-reranker-base，127.0.0.1:9001）。

---

## 附录 A：抽取输出 JSON 约定（供提示词与校验共用）

```json
{
  "episode": {
    "title": "一句话主题",
    "summary": "这段对话发生了什么，最多 80 字",
    "valence": 0.1,
    "arousal": 0.4,
    "evidence": [{"event_seq": 12, "quote": "用户原话或短摘录"}]
  },
  "facts": [
    {
      "fact_type": "preference",
      "subject": "reader",
      "epistemic_type": "reported",
      "content": "读者倾向于先聊人物感受，再按需核对原文",
      "importance": 0.7,
      "confidence": 0.8,
      "valence": 0.0,
      "arousal": 0.2,
      "evidence": [{"event_seq": 12, "quote": "……"}]
    }
  ],
  "prospective": [
    {
      "content": "读者下次想继续聊郭靖的选择",
      "trigger": "next_session",
      "evidence": [{"event_seq": 14, "quote": "……"}]
    }
  ]
}
```

代码校验必须拒绝：不在本 turn 的 `event_seq`、空 `content`/`evidence`、`subject` 非允许值、书内事实型输出、把 system/tool 消息当用户证据。

## 附录 B：默认检索/状态常量位置

实现时所有数值统一放入记忆配置/标准模块并加注释与测试，不散落在页面/SQL 字符串中。初始建议：

- `RECALL_LEXICAL_LIMIT=40`、`RECALL_VECTOR_LIMIT=40`、`RECALL_RERANK_LIMIT=24`、`RECALL_RRF_K=60`；
- `EXPLICIT_MAX_ITEMS=8`、`PASSIVE_MAX_ITEMS=2`、`PASSIVE_COOLDOWN_TURNS=8`；
- `EMBEDDING_DIM=768`（本期默认）、`EMBEDDING_TIMEOUT_S=3`（后台 15）、`RERANK_TIMEOUT_S=2`；
- `MEMORY_CONTEXT_MAX_TOKENS=1200`、单条内容上限按 token/字符分别登记；
- 证据半衰期、支持分上限、确认/归档/晋升阈值在 `novel_app/memory/config.py` 集中定义；上线前用合成/真实评测校准并记录在验证文档。

## 18. 实现进度（2026-12-25，全部设计范围已落地）

已落地（完整契约，不是临时占位）：

- `src/bookfriend/harness/memory/`：类型/枚举/状态、来源权重与证据衰减、RRF/终排序、token 预算渲染、召回/上下文/反馈/修订/归档/恢复服务、`InMemoryMemoryStore`、事件快照重放、端口协议。
- `src/bookfriend/novel_app/memory/`：配置、PostgreSQL 18 + pgvector 迁移与 `PostgresMemoryStore`、本地 `local-embed` 嵌入/重排 HTTP 客户端、抽取/反思/合并/摘要提示词与严格/容错 JSON 解析、outbox worker 流水线（`turn/end` 监听、启动补扫、抽取校验、去重/合并/取代/冲突、反思合成、`affect`/`summary` 抽取与摘要、embedding job、反思确认后的证据驱动晋升（new/merge/supersede/contradict/ignore 与 protected 保护）、`decay_scan`（含 affect TTL）、`backfill_embeddings`、`session_cleanup` 会话删除级联、失败/死信 job 重试）、记忆领域（只读 `recall_memory` 工具 + `memory-context` 注入）、`/api/memory/*` 路由与 feature 生命周期、自动 PG 冒烟入口 `python -m bookfriend.novel_app.memory.smoke`、记忆库备份/恢复接入 `bookfriend.backup`。
- 通用接缝：`LocalFeature.lifecycle`、`LocalRuntime.add_session_event_listener` / `add_session_deleted_listener`、环境退出时先关 feature 生命周期再关 runtime；`composition.create_app()` 已挂载 memory feature（默认环境变量关闭，不影响书友基线行为）。
- 前端：书架“记忆”入口 + `NovelMemoryDialog`（状态、筛选/搜索、列表/详情、编辑、确认/争议、归档/恢复、新增稳定记忆、后台任务与重试），`frontend/tests/features/NovelMemoryDialog.test.tsx` 与 `frontend/e2e/memory.spec.ts`。
- 验证（2026-12-25，本工作树）：后端 `pytest tests -q` → 修复复核后新增 6 组测试（强制上下文冷却/0 被动召回/摘要与确认记忆注入/缓存 TTL、事务与 `save_item` 证据原子写、`merge_decision` 队列 job、反思吸收标记与自动确认、独立来源晋升门槛、管理 API 固定/清除/修订/分页/状态健康、canon 代码守卫），并新增 `tests/test_memory_postgres.py` 独立 schema 集成测试与 `tests/test_memory_eval.py` 检索评测测试；具体计数与真实模型/浏览器结果以最新 `docs/verification.md` §0 为准。
- 复核补齐（第二轮）：实现并接线被动召回冷却与 0 上限、短 TTL 上下文缓存、高价值 confirmed 与 summary 常驻注入；存储层新增通用 `transaction()` 与 `save_item(evidence=...)`，反馈/合并/取代/晋升/清理复合写入原子化；抽取相似候选改入 `merge_decision` job；反思事实写 `reflected_in` 防止重复吸收，并支持独立来源达标自动确认；晋升校验独立来源且无未解决质疑；新增代码级 canon 嫌疑过滤；管理面补齐固定/取消固定、显式 purge（清空摘录/删除向量/保留 tombstone）、独立修订路由、`before` 分页、schema/向量/重排健康与近期错误；前端补齐操作与修订展示及记忆弹窗 axe 扫描。
- 真实模型/本地模型链路：真实 Mimo 抽取/反思/摘要/召回隔离烟测通过（约 52s）；真实 `local-embed` + PG 混合召回与检索评测见 `docs/verification.md`；真实浏览器记忆管理页（新增稳定记忆→查看→归档→恢复，0 console/page error）通过；备份/恢复含 memory snapshot 实测通过。
- 设计遵循边界：不引入小说内容记忆；不向对话模型开放写记忆工具；默认不改变既有书友对话/原文工具行为。

已知边界：晋升/衰减阈值仍使用集中配置并允许后续用更大样本调参；真实付费模型与真实浏览器尚未叠加成一套长链路自动测试（分别由真实模型烟测与真实浏览器/本地服务烟测覆盖）；`memory_embeddings` 本期按设计固定 `vector(768)`，切换到 1024 维模型需先迁移/重建向量列。
