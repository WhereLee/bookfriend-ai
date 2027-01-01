# 书友记忆系统设计说明（现行基线）

> 状态：现行实现说明（2026-12-29 更新，Schema v8 / SQLite / 独立记忆点）。历史 PostgreSQL + pgvector + 本地 ONNX 方案已废止，仅在 git 历史与归档说明中可查。存储与迁移细节见 [memory-sqlite-migration.md](memory-sqlite-migration.md)；V3 业务语义见 [memory-architecture-v3.md](memory-architecture-v3.md)；管理员见 [memory-admin-architecture.md](memory-admin-architecture.md)。

## 1. 设计目标与红线

- **少而有意义**：不是每个回合都抽取；后台按批次整理值得长期保留的读者侧信息。
- **四类产物各自独立**：用户画像（跨书交流方式/阅读审美/思维习惯/通用约定）、wiki 主题页、独立记忆点（原子要点 + 重要度 + 证据原话）、书本提示词反哺；记忆点不是 wiki 页的附属字段。
- **用户视角自然**：wiki 以主题陈述，不写第三人称档案腔或交互流水账；记忆点每条自包含、一两句话说清一件事。
- **写入即可用**：新写入/更新的记忆与书本提示词进入后续对话上下文（书本提示词、画像、记忆点摘要、wiki 目录注入），并可按客观字段翻阅。
- **不记小说 canon**：记忆只记录读者与书友对话产生的信息；原著事实仍走 `search_text` / `read_chapter`。
- **显式保护与可恢复**：`origin='explicit'` wiki 页不被后台自动改写/废止；遗忘只做可恢复软状态（wiki 页、画像、记忆点均可恢复）。
- **无静默降级**：空结果带计数、错误/损坏显式暴露，禁止以“本地单用户/数据小/毫秒级”等理由降低工程标准；每条抽取任务结果（wiki 操作/画像/记忆点/是否更新提示词及原因）落库可查。
- **反哺不靠时间门槛**：是否更新书本提示词由 B 每次整理时自行判断，默认不改；只有当前提示词缺失/过时/可能误导且本批有长期价值的新认识才改；改与不改都要给出非空原因。不存在 6 小时之类的机械间隔。
- **回忆不靠预索引/预标签/向量**：不保留 FTS5 关键词索引、不使用 embedding/向量检索、不预打语义分类标签。写库只存客观结构化事实；回忆 = 模型理解问题后按客观字段翻阅记录并判断（DEC-028）。

## 2. 分层与结构

| 层级 | 定位 | 内容 | 使用方式 |
|---|---|---|---|
| 第一层：短期记忆 | 当前会话上下文 | 未压缩上下文 + 压缩摘要（JSONL `compaction/summary`） | 每轮直接可见；压缩事件同时触发后台记忆整理任务 |
| 第二层：长期记忆 | 跨会话沉淀 | `book`/`user` wiki 页、独立记忆点（`memory_points`）、用户画像条目、书本提示词、证据链与修订 | 每轮书本提示词/画像/记忆点摘要/wiki 目录注入；按需 `read_wiki_page`/`search_wiki`/`search_memory_points` |
| 第三层：对话记录 | 回忆兜底 | `memory_conversations` 客观结构化行 | 模型理解问题后按 scope/会话/时间/角色/kind 等客观条件翻阅 |

## 3. 数据流与 A/B 分工

- **会话 JSONL 是唯一权威对话源**。`ConversationProjector` 由 runtime 的 `turn/end` 事件监听唤醒（启动时一次 catch-up），按游标 `(last_seq, byte_offset, turn_counter)` 增量投影闭合回合；文件截断回退全量重扫保持幂等；子代理与 `memory_admin` 会话不入库。
- **A（书友对话）**：上下文注入本书提示词（`book-prompt` order 22）、跨书用户画像（`user-profile` 23）、独立记忆点摘要（`memory-points` 24：活跃 user+当前书 book 按重要度/更新时间取前 20 条/3000 字，超限显式标注未展示数，读取失败显式提示）、wiki 目录（`wiki-index` 25）；工具 `read_wiki_page` / `save_memory` / `search_conversation` / `search_wiki` / `search_memory_points`（结构化翻阅记忆点，返回重要度、版本与当前版本证据原话；命中休眠记忆点会唤醒）；`save_memory` 同步写 `explicit` wiki 页并走审批。
- **B（后台整理）**：`MemoryWorker` 启动一次对账后，由 `turn/end` 事件驱动增量投影，由 `compaction/summary` 事件入队持久任务（`memory_extract_jobs`，去重键 `compaction:<session>:<seq>`）并立即整理；保留 `turn_threshold`（默认 10 回合）与手动 `POST /api/memory/extract` 兜底。抽取输出包括 wiki `operations`、`profile_updates`、`memory_points`、`prompt_feedback`，在同一次 SQLite 事务内落库；任务落库 `applied_operations/profile_updates_applied/memory_points_applied/prompt_updated/prompt_decision_reason`，失败进入可观测冷却。
- **删除清理**：删会话写墓碑并删除未被任何证据引用的消息（wiki/画像/记忆点证据均保留引用消息）；删书清理该书 book 作用域 wiki 页、记忆点（含修订/证据）、对话/游标、书本提示词/修订与任务，保留 user 记忆。

## 4. 提示词与产物

- B 提示词 `memory-b-v0.8`（静态 system + 动态 user 分离以利前缀缓存；v0.7 收紧证据口径：evidence 只能引用读者原话 msg_id、书友消息拒收；v0.8 判据化改写：把堆叠的「必须/严禁」改成「条件 + 判据 + 理由」，删去代码已强校验的重复威慑，9,617→6,896 字符）：输出 `schema_version=1` JSON，含 `operations`（wiki create/update/retire）、`profile_updates`（四类画像 upsert/retire）、`memory_points`（独立记忆点 create/update/retire，每条 content≤600 字、importance 1–5、必带本批证据；输入 `<existing_memory_points>` 供去重合并，最多 20 条/批、目录上限 200 条/12000 字）、`prompt_feedback`（`should_update` 默认 false，由模型判断；`reason` 无论真假必填且≤300 字，true 时 new_prompt 非空≤4000 字且与当前有实质变化、evidence 非空）。
- 候选页选择：独立模型调用基于结构化活跃页目录选择要 update/retire 的 wiki 页，再读取所选页全文；未选页不塞正文；explicit 页在目录中标注且禁止选择；不使用词重叠启发式。
- 证据链：每个 wiki 页/记忆点/画像更新带本批 `evidence_message_ids`（只取读者原话、原话快照 ≤200 字；校验器按 role=user 硬约束）；书本提示词修订记录证据 id；页与记忆点各自保留修订历史快照。
- 注入预算：画像最多 20 条/4000 字；记忆点最多 20 条/3000 字；wiki 目录 20 user/30 book/6000 字；书本提示词 ≤4000 字；超限均显式标注省略数量；管理员与子代理不注入。

## 5. 检索、复习与存储

- **回忆工具**：`search_conversation`（客观过滤：scope/session_id/role/kind/after_ms/before_ms/cursor/limit）、`search_wiki`（scope/status/cursor/limit）、`search_memory_points`（scope=context|user、status=active|dormant、cursor、limit，默认 10 上限 20；返回 pointId/scope/bookId/content/importance/status/version/updatedAtMs/evidence）。均无 query 关键词参数；跨书隔离。
- **重要度与复习**：wiki 页与记忆点共用 `strength = importance/3 * (1 + 0.25 * min(access_count,4)) * 0.5^(age_days/30)`；explicit wiki 页恒 1.0；auto+active 且 ≥45 天未访问且强度 <0.30 软休眠（可唤醒）；`search_wiki`/`search_memory_points` 命中休眠项会唤醒并记访问；worker 每小时复习，`POST /api/memory/review` 手动触发（返回含 `dormantPageIds` 与 `dormantPointIds`）。
- **管理员**：记忆管理员固定 15 工具白名单（13 管理员专属 = wiki 页 7 工具 + 记忆点 6 工具（list/read/update/retire/restore/revert_memory_point）+ 共享只读 `search_conversation`/`search_wiki`）；记忆点写入同样走本地审批、乐观锁版本、修订与证据保留、遗忘可恢复、无物理删除。
- **存储**：`<data_dir>/memory.sqlite3`，Schema v8（`MEMORY_SCHEMA_VERSION=8`），表：`memory_meta`、`memory_conversations`、`memory_ingest_cursors`、`memory_batches_state`、`memory_wiki_pages`、`memory_wiki_revisions`、`memory_wiki_evidence`、`memory_points`、`memory_point_revisions`、`memory_point_evidence`、`memory_book_prompts`、`memory_book_prompt_revisions`、`memory_user_profile_items`、`memory_user_profile_revisions`、`memory_user_profile_evidence`、`memory_extract_jobs`（含 5 个结果列）、`memory_deleted_sessions`；无 FTS5 虚表；`ensure_schema` 单事务迁移 v4/v5/v6/v7→v8，未知版本 fail-fast。
- **依赖**：仅标准库 `sqlite3`（`harness/` 纯 stdlib）；无 jieba/psycopg/onnxruntime/tokenizers/rank_bm25。
