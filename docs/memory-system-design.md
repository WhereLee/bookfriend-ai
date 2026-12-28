# 书友记忆系统设计说明

本文说明书友长期记忆系统的设计目标、分层结构、数据流与关键边界。实现细节与接口契约见 [memory-coding-spec.md](memory-coding-spec.md)、[memory-architecture-v3.md](memory-architecture-v3.md) 与 [memory-admin-architecture.md](memory-admin-architecture.md)。

## 1. 设计目标与约束

- **少而有意义**：不为每个回合机械抽取记忆，避免条目膨胀和无意义摘要。
- **用户视角自然**：不用第三人称档案口吻描述读者，不写“用户主动提问”这类低价值碎片。
- **写入即可用**：新写入/更新的记忆能在后续对话中被检索和使用。
- **复杂度匹配规模**：面向单用户本地阅读场景，不引入超出实际数据规模的重型组件。
- **不存小说 canon**：记忆只记录读者与书友对话产生的信息（偏好、观点、讨论约定、理解变化），不索引小说原文、章节、人物设定；原著事实仍走 `search_text` / `read_chapter`。
- **显式保护与可恢复**：读者明确要求记住的 `explicit` 页永不被后台自动改写或废止；休眠/遗忘只做软状态，可恢复，不做物理删除（管理对话本身按会话规则可删除）。
- **无静默降级**：无匹配返回空结果并带计数；存储/模型/校验故障显式抛错或返回可观测状态，绝不能伪装成“没有记忆”或空结果。

## 2. 三层结构

| 层级 | 定位 | 内容 | 使用方式 |
|---|---|---|---|
| 第一层：短期记忆 | 当前会话上下文 | 未压缩上下文 + 压缩摘要 | 每轮直接可见，由通用上下文/压缩机制管理 |
| 第二层：长期 wiki 记忆 | 跨会话/跨轮次的长期沉淀 | 结构化 wiki 页（`user` 跨书通用 / `book` 当前书）+ 目录快照 | 书友先看尾部目录摘要，需要时调用 `read_wiki_page` / `search_wiki` 查正文 |
| 第三层：对话 RAG | 兜底第二层 | 全量干净对话原话 + 向量 | 需要回忆原话细节时调用 `search_conversation` 混合检索 |

第一层压缩摘要只负责当前会话续聊；第二层 wiki 页负责长期沉淀；第三层始终保留全量对话检索能力，不受 wiki 休眠/衰减影响。

## 3. 数据流与 A/B 分工

- **会话 JSONL 是唯一权威对话源**。`ConversationProjector` 按游标（初始 `-1`，只处理 `seq > last_seq`）增量对账写入 `memory_conversations`：只落已闭合回合，跳过子代理会话、内部注入消息、工具参数与 reasoning；`turn_index` 跨轮次单调，重启可续传且幂等。
- **A（书友对话）**：通过 `read_wiki_page` / `search_conversation` / `search_wiki` 按需查询记忆；读者明确要求“记住……”时用 `save_memory` 同步写入 `explicit` 页，不调用 LLM；目录快照放在上下文尾部（`channel="wiki-index"`），不进入 system 开头、不修改工具列表。
- **B（后台记忆整理）**：独立后台 worker 按 `turn_threshold`（默认 10 个未处理闭合回合）或手动 `POST /api/memory/extract` 触发；读取干净对话批次，调用当前配置模型输出结构化操作（create/update/retire + evidence + importance），经严格校验后在**单个 PG 事务**中写入 wiki 变更、证据、修订与消息 `0/1` 翻转；失败/版本冲突/校验失败整批回滚并进入可观测冷却，不阻塞 A 对话。
- **显式页保护**：`origin='explicit'` 页的 update/retire 被 B 拒绝；只有读者通过 `save_memory` 或记忆管理员审批操作才能修改/遗忘/恢复。
- **管理对话隔离**：`agentKind="memory_admin"` 的会话走本地 JSONL，不被 `ConversationProjector` 摄入、不进入 `memory_conversations`、不被 B 整理、不进入 A 的 `search_conversation`。
- **记忆管理员**：与书友对话并列的独立 Agent 系统（见 [memory-admin-architecture.md](memory-admin-architecture.md)），有独立入口 `/?memory=1`、独立会话、独立提示词与 9 工具白名单；所有写操作经本地审批与中文结构化预览，遗忘可恢复、回退生成新修订且保留证据。

## 4. 双作用域与目录

- `user` 页（`book_id IS NULL`）：读者跨书通用偏好、阅读标准、长期约定。
- `book` 页（绑定当前 `bookId`）：读者对本书人物/情节/主题的看法、分歧、心结与阅读理解变化。
- 作用域判定从严：一次性要求、纯夸奖、书友单方面观点不自动升格为 `user` 偏好；仅当读者明确陈述跨书标准或明确要求跨书记住时才写 `user`；拿不准默认归 `book`，避免单本书污染全局。
- 目录快照硬上限：`user` 最多 20 条、`book` 最多 30 条、总字符 6000；固定“以本份为准”首行；目录从有变空或读取失败时必须返回非空覆盖/告警文本，绝不返回空串导致旧目录残留；子代理与记忆管理员会话不渲染。
- `read_wiki_page` / `search_wiki` 只允许访问 `user` 与当前书 `book` 页，绝不跨书；页面读取与检索命中会强化访问统计（不改内容）。

## 5. 提示词与质量原则

- B 抽取提示词版本化（当前 `memory-b-v0.2`），输出严格 JSON；校验器逐字段检查 schema、作用域、长度、`evidence_message_ids` 必须属于当前批次、`importance` 范围等，拒绝解释性前言/非法字段。
- 提示词明确区分**文本明示 / 合理推断 / 评价**，区分**读者立场与书友观点**；证据优先引用读者原话，书友单方面结论不能当作用户立场证据。
- 页面正文自包含：补全指代与省略，不写只有当前对话才懂的碎片；不抄录小说原文或角色百科。
- 证据链：每个 B 操作写入 `evidence_message_ids` 与 `importance(1..5)`，同事务写入 `memory_wiki_evidence`（原话快照最长 200 字符）；`read_wiki_page` 与页面详情返回当前/全部版本证据，修订保留 title/summary/body 快照，便于审计“为什么记下这条”。
- `explicit` 页无 B 证据，其来源即读者显式写入。

## 6. 混合检索、复习与可逆休眠

- **第三层对话检索 `search_conversation`**：pgvector HNSW 向量 Top 20 + BM25 Top 20 → RRF（k=60）取前 30 → 本地 ONNX rerank 精排取前 `limit`（默认 5、上限 10）；BM25 索引是 PG 权威语料的只读派生缓存；空结果与故障严格区分。
- **wiki 检索 `search_wiki`**：wiki 页向量 Top 12 + BM25 Top 12（先按 scope 过滤再取 TopK）→ RRF → rerank 取前 `limit`（默认 5、上限 10）；默认 `context` 范围 = 跨书 `user` + 当前书 `book` 页，绝不返回其他书页；命中 `dormant` 的 auto 页自动唤醒并强化访问。
- **重要度与复习**（V3）：`page_strength = importance/3 * (1 + 0.25 * min(access_count, 4)) * 0.5^(age_days / 30)`；`explicit` 页固定强度 1.0、永不衰减/休眠。
- **可逆休眠**：`MemoryReviewEngine` 仅对 `auto` 且 `active`、超过 45 天未访问且强度 `< 0.30` 的页执行软休眠（`status='dormant'`、版本 +1、修订 `action='dormant'`/`actor='system_review'`），不删除数据、不碰对话；worker 每小时自动复习，`POST /api/memory/review` 可手动触发并返回统计；旧页无证据/默认重要度 3 与数据迁移见 V3 契约。
- **一致性**：wiki 变更、修订、证据与消息 `0→1` 翻转同事务；乐观锁 `version` 冲突整批回滚；`ensure_schema` 单事务幂等迁移（`v1→v2→v3` / `v2→v3`），版本不支持 fail-fast，禁止自动删表重建。

## 7. 实现与文档索引

- 当前实现：`src/bookfriend/novel_app/memory/`（21 模块）与 `src/bookfriend/novel_app/memory_admin/`（7 模块），使用独立 PostgreSQL `bookfriend_memory` + pgvector 与本地 ONNX 模型；存储 Schema 版本 `MEMORY_SCHEMA_VERSION=3`。
- 实现契约：[memory-coding-spec.md](memory-coding-spec.md)（Spec v2）、[memory-architecture-v3.md](memory-architecture-v3.md)（V3 增补）、[memory-admin-architecture.md](memory-admin-architecture.md)（记忆管理员）。
- 开发里程碑：[memory-development-plan.md](memory-development-plan.md)。
- 验证与测试地图：[verification.md](verification.md)。
- 项目架构与数字标准：[architecture.md](architecture.md)、[harness-standards.md](harness-standards.md)。
