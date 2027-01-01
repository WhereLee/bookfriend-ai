# 书友记忆系统 V3 架构增补：可检索、可溯源、可复习的长期记忆

> **迁移提示（2026-12-29）**：本文件成文于 PostgreSQL + pgvector + 本地 ONNX 混合检索时期；现行实现已迁移为 **SQLite 单文件 + FTS5 关键词检索（Schema v4，无 PostgreSQL/pgvector/ONNX 依赖）**。存储、检索、依赖、环境变量与接口字段相关条款以 [memory-sqlite-migration.md](memory-sqlite-migration.md) 与当前代码为准；V3 业务语义（证据链、双作用域、explicit 保护、复习/休眠、管理员 7 写操作与审批）保持。

> - 地位：`docs/memory-coding-spec.md`（Spec v2：第二层 wiki + 第三层对话 RAG）之上的**新增架构契约**；V3 不改写 Spec v2 的存储/对账/双作用域/explicit 保护/对话混合检索主体，只扩展长期记忆（wiki）层。两者冲突处以本文件为准。
> - 背景：围绕《射雕英雄传》完成 25 轮连续真实讨论后，根据对谈暴露的结构性空白设计并实现“可检索、可溯源、可复习的长期记忆”增补；验证结果见 `docs/verification.md` 与 [DEC-023](project/decisions.json)。
> - 25 轮观察到的结构性空白（不是修 bug）：
>   1. **wiki 页不可检索**：A 只能看尾部目录（20/30 条 + 6000 字符上限）并按 page_id 逐页读；25 轮已出现 10 页、A 在最后一轮连续 `read_wiki_page` 12 次；页数增长或目录截断后旧页将不可发现，而 `search_conversation` 搜的是原始对话不是 wiki。
>   2. **记忆没有来源证据链**：`memory_wiki_revisions` 只存版本快照（HTTP 也只暴露版本元信息），B 抽取出的判断无法追溯到读者哪句原话；页面上「读者立场」与书友推断的边界只能靠正文自觉，没有可审计的原话证据。
>   3. **记忆没有重要度与复习/休眠生命周期**：所有页等权、只按 `updated_at_ms` 排序，无访问强化、无长期未复习的软休眠与按需唤醒；记忆只增不减地占据目录与候选页预算。
> - 反降级红线：三项能力全部为显式、可观测、可回滚的架构状态变更；任何错误（模型/存储/嵌入/校验）必须显式抛错或写状态字段，不得静默跳过伪装成功；`explicit` 页在证据写入/检索/复习中永不被自动修改或休眠；第三层全量对话检索与原文检索永远不受 wiki 复习/休眠影响。
> - **现行契约补记（2026-12-28 后，记忆管理员 v1 / Schema v3）**：随后落地的独立记忆管理员 Agent 系统将 Schema 升至 v3（仅扩 `memory_wiki_revisions.actor` 允许 `memory_admin`，`v1→v3`/`v2→v3` 事务迁移）并新增 `novel_app/memory_admin/` 与 9 工具白名单，详见 [memory-admin-architecture.md](memory-admin-architecture.md)。本文件 §2 的“Schema v2 / `MEMORY_SCHEMA_VERSION = 2`”、迁移与验收锚点保留 V3 当时的契约语境；**现行 `MEMORY_SCHEMA_VERSION=8`（独立记忆点 + 反哺去时间门槛）、管理员白名单 15 工具（13 专属 + 2 共享只读），冲突处以 [memory-system-design.md](memory-system-design.md) / [memory-admin-architecture.md](memory-admin-architecture.md) 与当前代码为准**（另见 [verification.md](verification.md) §0）。

---

## 1. 总体架构增量

| 层 | V2 已有 | V3 新增 |
|---|---|---|
| 第二层 wiki 存储 | `memory_wiki_pages/revisions` | 页内向量列 + 重要度/访问统计列 + `dormant` 状态 + `memory_wiki_evidence` 证据表 |
| 第二层写入（B 抽取） | `create/update/retire` | 每操作增加 `evidence_message_ids` 与 `importance`；证据与页/修订/消息原子入库 |
| 第二层检索 | 目录快照 + `read_wiki_page` | **`search_wiki` 工具**：wiki 页向量 HNSW + BM25 + RRF(k=60) + rerank 混合检索（只允许 `user` + 当前书 `book` 页，`dormant` 可被检索并自动唤醒） |
| 第二层读取 | `read_wiki_page` 返回正文 | 返回正文 + 当前版本原话证据；读取命中触发访问强化（access telemetry） |
| 第二层生命周期 | 无 | `MemoryReviewEngine` 重要度/访问强化/指数衰减强度计算；长期低强度 auto 页可逆软休眠（`dormant`）；检索命中/读页自动唤醒或强化；`explicit` 页固定免疫 |
| 可观测 | `/api/memory/status`、`/pages` | 页面新增重要度/访问/强度字段；页详情新增证据与修订快照；新增 `POST /api/memory/review` |

**不变边界**：不存小说 canon；`user`/`book` 作用域隔离不变；`explicit` 页仍由 B 保护且不参与休眠；第三层 `search_conversation` 仍检索全量 `user`/`reply` 对话且不受衰减/休眠影响；`harness/` 仍零改动零依赖。

---

## 2. Schema v2（`MEMORY_SCHEMA_VERSION = 2`）

### 2.1 `memory_wiki_pages` 新增列/约束/索引

- 新增列：
  - `embedding vector(1792)`（可空；wiki 页 title+summary+body 的向量缓存）
  - `embedding_version INTEGER NOT NULL DEFAULT 0 CHECK (embedding_version >= 0)`（记录向量对应的 `version`；`version` 递增后旧向量自动待重算）
  - `importance SMALLINT NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5)`
  - `access_count INTEGER NOT NULL DEFAULT 0 CHECK (access_count >= 0)`
  - `last_accessed_at_ms BIGINT`（可空；为空时强度时间基准回退 `updated_at_ms`）
- `status` CHECK 更新为 `('active', 'dormant', 'retired')`。
- 新增索引：
  - `idx_memory_wiki_embedding_hnsw ON memory_wiki_pages USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 200)`
  - `idx_memory_wiki_embed_pending ON memory_wiki_pages (status, embedding_version, version, id)`
- `memory_wiki_revisions` CHECK 更新：
  - `action IN ('create','update','retire','dormant','revive')`
  - `actor IN ('b_auto','explicit_tool','system_review')`

### 2.2 新表 `memory_wiki_evidence`

```sql
CREATE TABLE IF NOT EXISTS memory_wiki_evidence (
    id BIGSERIAL PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES memory_wiki_pages(id) ON DELETE NO ACTION,
    version INTEGER NOT NULL CHECK (version >= 1),
    message_id BIGINT NOT NULL REFERENCES memory_conversations(id) ON DELETE NO ACTION,
    quote TEXT NOT NULL,
    created_at_ms BIGINT NOT NULL,
    UNIQUE (page_id, version, message_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_evidence_page_version
    ON memory_wiki_evidence (page_id, version DESC, message_id ASC);
```

- 证据表外键使用 `ON DELETE NO ACTION`（保留“被证据引用的页/消息不可物理删除”语义；PG 抛 `psycopg.errors.ForeignKeyViolation` 23503，而 RESTRICT 抛 `RestrictViolation` 23001 与冻结测试具体异常类不符；`memory_wiki_revisions` 仍用 RESTRICT）。
- `quote` 为写入时从 `memory_conversations.content` 复制的快照（去首尾空白后截断到 `MEMORY_EVIDENCE_QUOTE_MAX_CHARS=200` 字符，超长末尾加 `…`），不是事后重新拼接；`created_at_ms` 为写入该修订的 `now_ms`。
- 证据只由 B 自动抽取写入（`apply_extraction_result`），`explicit_upsert`/保存记忆工具不写证据（显式页本身即用户直接指令）；V2 遗留页无证据，`evidence=[]` 合法。

### 2.3 迁移（唯一规则，不删表重建）

`db.ensure_schema(conn)` 在**单个事务**内：
1. `CREATE EXTENSION IF NOT EXISTS vector`。
2. 仅当 `memory_meta` 不存在或没有 `schema_version` 行：按 v2 完整 DDL 建表并写 `schema_version='2'`。
3. 若当前 `schema_version == '1'`：幂等执行 v1→v2 迁移（`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`；按约束名 drop/re-add `status`/`importance`/`access_count`/`embedding_version` 与 revisions 的 `action`/`actor` 约束；`CREATE TABLE IF NOT EXISTS memory_wiki_evidence` 与索引；`UPDATE memory_meta SET value='2' WHERE key='schema_version'`）；**保留全部旧数据**（旧页 `importance=3/access_count=0/last_accessed_at_ms=NULL/embedding=NULL/embedding_version=0`）。
4. 若当前 `schema_version == '2'`：幂等 `CREATE TABLE/INDEX IF NOT EXISTS` 后直接通过。
5. 其他版本：抛 `MemoryConfigError("记忆库结构版本不受支持")`，不得改表或重建。

SQLite 不参与；内存仓储 `InMemoryMemoryRepo` 无需迁移，但数据类型/方法与 PG 语义一致。

---

## 3. 数据类与仓储接口扩展（`repo.py` / `pg_repo.py`）

### 3.1 数据类（追加在已有字段末尾并带默认值，兼容旧构造）

- `WikiPage` 追加：`importance: int = 3`、`access_count: int = 0`、`last_accessed_at_ms: int | None = None`。
- `MemoryOperationInput` 追加：`evidence_message_ids: tuple[int, ...] = ()`、`importance: int | None = None`。
- 新 frozen dataclass `MemoryEvidence`：`page_id: str`、`version: int`、`message_id: int`、`quote: str`、`created_at_ms: int`。

### 3.2 `MemoryRepo` Protocol 新增方法（PG 与 InMemory 完整实现，语义一致）

1. `fetch_pending_wiki_embeddings(*, limit: int) -> list[tuple[str, int, str]]`
   - 选择 `status='active' AND (embedding IS NULL OR embedding_version <> version)` 的页，按 `updated_at_ms DESC, id ASC` 取 limit；返回 `(page_id, version, f"{title}\n{summary}\n{body_markdown}")`。
2. `save_wiki_embeddings(*, items: list[tuple[str, int, list[float]]]) -> int`
   - 先全量校验每个向量长度 == `EMBEDDING_DIM`，任一不符抛 `ValueError` 且零写入。
   - 单事务逐项 `UPDATE memory_wiki_pages SET embedding=%s::vector, embedding_version=%s WHERE id=%s AND version=%s AND status='active' AND (embedding IS NULL OR embedding_version <> %s)`；返回实际更新行数（过期版本跳过，不报错）。
3. `search_vector_wiki_pages(*, query_vector: list[float], current_book_id: str | None, scope: str = "context", include_dormant: bool = True, limit: int) -> list[tuple[WikiPage, float]]`
   - 向量长度不符抛 `ValueError`；scope 只能是 `"context"` / `"user"`，否则抛 `MemoryInvalidInputError`。检索只要求 `embedding IS NOT NULL`，**不额外要求 `embedding_version == version`**（旧向量在重算前仍可被搜到，worker 负责版本化补齐；避免更新页瞬间从检索中消失）。
   - 事务内 `SET LOCAL hnsw.iterative_scan = strict_order`；过滤 `embedding IS NOT NULL`；
     - 状态：`include_dormant=True` → `status IN ('active','dormant')`，False → `status='active'`；
     - scope：`"context"` → `scope='user' OR (scope='book' AND book_id = %s)`（`current_book_id is None` 时仅 `scope='user'`）；`"user"` → `scope='user'`；**绝不返回其他书的 `book` 页**。
   - `ORDER BY embedding <=> %s::vector ASC, id ASC LIMIT %s`，返回 `(WikiPage, similarity)`，similarity=`(1-(embedding <=> %s::vector))::float8`。
4. `list_wiki_pages_for_scope(*, current_book_id: str | None, scope: str = "context", include_dormant: bool = False) -> list[WikiPage]`
   - 与上面相同的 scope/status 过滤规则（不含向量列条件），按 `updated_at_ms DESC, id ASC` 返回活跃（或含休眠）页；scope 非法抛 `MemoryInvalidInputError`。供 wiki BM25 与测试使用。
5. `touch_page_access(*, page_id: str, now_ms: int) -> bool`
   - 仅当页存在且 `status='active'` 时原子更新 `access_count = access_count + 1, last_accessed_at_ms = now_ms`；不增加 `version`、不写 revision、不改 `updated_at_ms`；返回是否更新。
6. `mark_page_dormant(*, page_id: str, expected_version: int, now_ms: int, reason: str) -> WikiPage`
   - 单事务：目标页不存在/非 active/version 不符 → `MemoryRepoConflictError`；`origin='explicit'` → `MemoryRepoProtectedError`（explicit 保护优先于版本校验：先判 explicit 再判版本）。
   - 更新 `status='dormant', version=version+1, updated_at_ms=now_ms`，写 revision `action='dormant', actor='system_review'`（快照更新前正文、reason、created_at_ms=now_ms），返回更新后的 `WikiPage`。
7. `revive_page(*, page_id: str, now_ms: int) -> WikiPage`
   - 单事务：页不存在 → `MemoryPageNotFoundError`；`status='retired'` 或（`origin='explicit'` 且 `status='dormant'`）→ `MemoryRepoConflictError`；`status='active'`（含 explicit）直接返回原页（幂等，不写 revision、不加 access）；`status='dormant'`（auto）→ `status='active', version=version+1, updated_at_ms=now_ms, access_count=access_count+1, last_accessed_at_ms=now_ms`，写 revision `action='revive', actor='system_review'`（快照当前正文、reason=`"检索命中自动唤醒"`、created_at_ms=now_ms），返回更新后页。
8. `list_page_evidence(*, page_id: str, version: int | None = None) -> list[MemoryEvidence]`
   - 返回指定页（可选指定 version）的证据，按 `version DESC, message_id ASC` 排序；页不存在返回 `[]`（不抛错，供读取已有页时查询）。

### 3.3 `apply_extraction_result` 扩展

- 仍单事务全有或全无，保留 V2 全部校验/乐观锁/消息翻转/冷却清理。
- 对每个成功写入的 `create`/`update`/`retire` 操作：若其 `evidence_message_ids` 非空，去重保序后在**同一事务**内校验这些 message id 全部存在于 `memory_conversations`（缺失抛 `MemoryRepoConflictError` 回滚整批），读取其 `content` 生成 `quote` 快照，向 `memory_wiki_evidence(page_id, version=新版本, message_id, quote, created_at_ms=now_ms)` 插入；重复证据按唯一约束不做静默覆盖（事务内去重后插入）。
- 操作的 `importance` 非空时设置新页 `importance`（create）或更新页 `importance`（update）；为空保持默认 3（create）或原值（update）；retire/dormant/revive 不改变 importance。
- `InMemoryMemoryRepo` 以内存 dict 保存证据与嵌入（key page_id → (version, vector)），同事务回滚语义一致。

---

## 4. 抽取/校验/提示词扩展

### 4.1 常量与版本

- `MEMORY_PROMPT_VERSION = "memory-b-v0.2"`；`B_MEMORY_SYSTEM_PROMPT` 同步加入证据与重要度要求（静态前缀仍不含动态批次变量）。
- `validate_batch_output(raw_text: str, *, current_book_id, allowed_update_targets, summary_max_chars, body_max_chars, title_max_chars, batch_message_ids: set[int] | None = None) -> list[MemoryOperationInput]`。

### 4.2 新字段严格规则

- `evidence_message_ids`（可选键，缺省 `[]`）：
  - 必须 list；元素必须 `type(x) is int` 且 `x > 0`（拒绝 bool/str/float/None）；重复元素报错（要求模型去重）；转成 tuple 保序写入 `MemoryOperationInput`。
  - 传入 `batch_message_ids`（生产 extractor 总是传当前批次消息 id 集合）时：`create`/`update` 必须**非空**且每个 id 都在集合内；`retire` 可为空，非空时也必须全在集合内；越界/缺失记入错误。
  - 未传 `batch_message_ids` 时（纯校验器单测兼容路径）只校验类型/正数/唯一，不校验归属。
- `importance`（可选键，缺省 `None`）：存在时必须 `type(x) is int` 且 `WIKI_IMPORTANCE_MIN(1) <= x <= WIKI_IMPORTANCE_MAX(5)`（拒绝 bool/str/float）；写入 `MemoryOperationInput.importance`；缺省由仓储默认 3。
- 其余 V2 规则（schema_version、scope/book_id、explicit 保护、重复目标页/重复 create、全有或全无、围栏剥离等）全部保持。
- `MemoryExtractor` 每次调用 `validate_batch_output` 必须传 `batch_message_ids={m.id for m in batch}`；重试反馈行为保持。
- B 提示词新增：
  - `evidence_message_ids`：create/update 必须列出 `<dialogue_batch>` 中直接支持该页当前正文的**读者原话** `msg_id`（1–5 个，不得编造/不得引用本批之外 id/不得引用书友消息；v0.7 起；retire 可空）。
  - `importance`：1–5 整数，5=读者核心长期偏好/明确强立场，4=稳定观点，3=一般（缺省），2=次要细节，1=一次性弱信息；用于复习/休眠排序，explicit 页固定免疫。

---

## 5. Wiki 混合检索（`wiki_search.py` + `search_wiki` 工具）

### 5.1 新常量

| 常量 | 值 | 说明 |
|---|---|---|
| `WIKI_RAG_VECTOR_TOP_K` | `12` | wiki 向量通道 Top K |
| `WIKI_RAG_BM25_TOP_K` | `12` | wiki BM25 通道 Top K |
| `WIKI_RAG_RRF_K` | `60` | wiki RRF 常数 k |
| `WIKI_RAG_RERANK_TOP_N` | `20` | 进入重排的 wiki 候选上限 |
| `WIKI_RAG_FINAL_LIMIT_DEFAULT` | `5` | `search_wiki` 默认返回数 |
| `WIKI_RAG_FINAL_LIMIT_MAX` | `10` | `search_wiki` limit 上限 |
| `WIKI_RAG_SNIPPET_MAX_CHARS` | `300` | 返回片段最大字符数 |
| `WIKI_RAG_TOOL_TIMEOUT_S` | `30.0` | `search_wiki` 工具 timeout_s |
| `MEMORY_EVIDENCE_QUOTE_MAX_CHARS` | `200` | 证据原话快照最大字符数 |

### 5.2 `WikiSearchOutcome` 与 `WikiSearchEngine`（新模块 `src/bookfriend/novel_app/memory/wiki_search.py`）

- `WikiSearchOutcome` frozen dataclass：`hits: list[dict[str, Any]]`、`vector_hits: int`、`bm25_hits: int`。
- `WikiSearchEngine(repo: MemoryRepo, embedder: Any, reranker: Any)`：
  - `search(*, query: str, current_book_id: str | None, scope: str = "context", limit: int = WIKI_RAG_FINAL_LIMIT_DEFAULT) -> WikiSearchOutcome`。
  - 参数校验（不 clamp）：query 必须 `type is str` 且 strip 非空；scope ∈ `{"context","user"}`；`type(limit) is int` 且 `1 <= limit <= 10`；非法抛 `MemoryInvalidInputError` 且不得调用 embedder/reranker/repo 搜索。
  - 向量路：`embedder.encode([query.strip()])[0]` → `repo.search_vector_wiki_pages(query_vector=..., current_book_id=..., scope=scope, include_dormant=True, limit=WIKI_RAG_VECTOR_TOP_K)`。
  - BM25 路：`repo.list_wiki_pages_for_scope(current_book_id=..., scope=scope, include_dormant=True)`；用 `tokenize_zh` 对 `title + " " + summary + " " + body_markdown` 分词，`BM25Okapi`（恒正 idf 变体，与 `retrieval.Bm25Index` 同款）建索引；查询分词后打分，过滤 `score > 0.0`，**先按 scope 过滤（列表已过滤）再按 score DESC, page_id ASC 取 Top 12**；索引按 `(page_id, version)` 排序元组签名缓存，签名变化即重建。
  - 两路全空返回 `WikiSearchOutcome([],0,0)`。
  - RRF 融合：两路 rank 从 1 起累加 `1/(WIKI_RAG_RRF_K + rank)`，按 `rrf DESC, page_id ASC` 取前 `min(候选数, WIKI_RAG_RERANK_TOP_N)`；不存在的页面不会出现（均来自已查列表）。
  - 重排：`reranker.score(query.strip(), [f"{p.title}\n{p.summary}\n{p.body_markdown}" for p in candidates])`，按 `(rerank DESC, updated_at_ms DESC, page_id ASC)` 取前 limit。
  - 每条 hit 为 10 键 dict：`pageId`(str)、`scope`(str)、`bookId`(str|null)、`title`(str)、`summary`(str)、`snippet`（将 body 中连续空白折叠为单个空格并去首尾后取前 300 字符，超长加 `…`）、`updatedAtMs`(int)、`importance`(int)、`rerankScore`(float 4 位小数)、`similarity`(float 4 位小数或 None，BM25-only 为 None)。
  - `vector_hits = len(vec_hits)`、`bm25_hits = len(bm_hits)` 为原始召回数。

### 5.3 工具 `search_wiki`（第 4 个记忆工具）

- 定义：`read_only=True, idempotent=True, timeout_s=WIKI_RAG_TOOL_TIMEOUT_S, concurrency_safe=lambda _a: True`；`build_memory_tools(box)` 返回固定顺序 4 元组 `(read_wiki_page, save_memory, search_conversation, search_wiki)`；`policy.NOVEL_TOOL_NAMES` 追加 `"search_wiki"`；DomainPack tools 同步包含。
- `description`：中文说明用于按主题检索长期记忆 wiki 页（向量语义 + 关键词 BM25 + 重排），适用于目录没有列出/条目太多/想按主题找读者偏好或本书观点时；默认搜索跨书 user 偏好 + 当前书 book 页，不跨其他书；结果是记忆摘要与片段，不是原著证据，小说事实仍用原著工具。
- `parameters`：`query` 必填 string 非空；`scope` 可选 string enum `["context","user"]` 默认 `"context"`；`limit` 可选 integer 默认 5（1..10）。`additionalProperties=False`；非法参数抛 `ToolRuntimeError(..., INVALID_ARGS)`。
- `execute`：子代理会话拒绝（INVALID_ARGS）；enabled false / service None / 存储模型异常分别按既有 `MEMORY_UNAVAILABLE` 规则（不返回假空成功）；成功返回 `{"query": str, "scope": str, "bookId": str|null, "count": int, "vectorHits": int, "bm25Hits": int, "hits": [...]}`（hits 10 键与 §5.2 完全一致，`additionalProperties: False`，nullable 用 oneOf）。
- `render`：命中时逐条 `[#序号] [{pageId}] {title}（{作用域标签}，重要度 {importance}，相关度 {rerankScore}）：{summary}\n{snippet}`；未命中明确写“在{当前书及跨书通用/跨书通用}记忆页中未检索到相关条目（向量命中 0 / 关键词命中 0）”；末尾提醒 `read_wiki_page` 读全文、原著事实仍以原著为准。
- Facade 新增 `search_wiki(*, query, current_book_id, scope="context", limit=5) -> WikiSearchOutcome`：
  - 调 `WikiSearchEngine.search`；对最终返回的每个 hit：若页面原 `status='dormant'` → `repo.revive_page(page_id, now_ms)`（检索命中自动唤醒），否则 `repo.touch_page_access(page_id, now_ms)`；`now_ms` 由可注入 `clock_ms` 取当前毫秒（facade 构造支持可选 `clock_ms`，缺省系统时钟）。
  - 返回 hits（列表）与计数；若唤醒/访问更新抛存储错误，显式上抛为 `MemoryServiceError`（工具层转 `MEMORY_UNAVAILABLE`/HTTP 503），不吞错。

### 5.4 目录上下文更新

- `WikiStore.render_index` 使用约定文案里增加工具名 `search_wiki`（与 `read_wiki_page`、`search_conversation` 并列），保持固定首行、`<user_wiki_index label=...>`/`<book_wiki_index label=...>` 标签成对、20/30 条与 6000 字符上限、不出现裸标签名。
- `PromptContext("memory-wiki-index")` 行为（空覆盖、异常宣告、subagent/disabled 空串）不变。

---

### 5.5 `MemoryServiceFacade` 公开签名扩展（`lifecycle.py`）

- 构造：`MemoryServiceFacade(settings, repo, wiki_store, extractor, worker, search_engine, projector, list_session_ids, *, wiki_search_engine=None, review_engine=None, clock_ms=None)`（保留 V2 已有参数名/位置；新参数为可选关键字，缺省 None 时相关方法显式抛 `MemoryConfigError`，不静默降级）。
- 方法：
  - `read_page(page_id, *, current_book_id) -> WikiPage`：`repo.get_page` 成功后调用 `repo.touch_page_access(page_id=page.id, now_ms=self._now_ms())`（touch 失败显式上抛；get_page 失败不 touch）。
  - `read_page_evidence(page_id, *, version: int | None = None) -> list[MemoryEvidence]`：委托 `repo.list_page_evidence`。
  - `search_wiki(*, query, current_book_id, scope="context", limit=WIKI_RAG_FINAL_LIMIT_DEFAULT) -> WikiSearchOutcome`：调用 `wiki_search_engine.search`，对最终返回 hits：页面原状态 dormant → `repo.revive_page(page_id, now_ms)`；否则 → `repo.touch_page_access(page_id, now_ms=now_ms)`；`now_ms=self._now_ms()`；存储错误显式上抛 `MemoryServiceError`。
  - `trigger_review() -> ReviewReport`：调用 `review_engine.run_once()`；`review_engine is None` 抛 `MemoryConfigError`。
  - `trigger_extract/trigger_vectorize/status_payload/pages_payload/page_payload/render_index/explicit_save` 保留并扩展：`pages_payload`/`page_payload` 页面 JSON 增加 `importance/accessCount/lastAccessedAtMs/strength`（strength 保留 4 位小数按 `now_ms` 计算）；`page_payload` 增加 `evidence` 全版本列表与 `revisions` 的 `snapshotTitle/snapshotSummary/snapshotBody`；`explicit_save` 默认 importance=3 无证据。

---

## 6. 记忆重要度、复习强化与可逆休眠（`review.py`）

### 6.1 常量

| 常量 | 值 | 说明 |
|---|---|---|
| `WIKI_IMPORTANCE_MIN` | `1` | 重要度下界 |
| `WIKI_IMPORTANCE_MAX` | `5` | 重要度上界 |
| `WIKI_IMPORTANCE_DEFAULT` | `3` | 默认重要度 |
| `MEMORY_MS_PER_DAY` | `86400000` | 毫秒/天换算 |
| `MEMORY_REVIEW_HALF_LIFE_DAYS` | `30.0` | 强度半衰期天数 |
| `MEMORY_REVIEW_DECAY_BASE` | `0.5` | 每个半衰期的衰减底数 |
| `MEMORY_REVIEW_ACCESS_BOOST_STEP` | `0.25` | 每次有效访问的强化系数增量 |
| `MEMORY_REVIEW_ACCESS_BOOST_MAX_STEPS` | `4` | 访问强化最多计 4 次（封顶） |
| `MEMORY_REVIEW_MIN_AGE_DAYS` | `45.0` | 进入休眠考察的最小未访问天数 |
| `MEMORY_REVIEW_DORMANCY_THRESHOLD` | `0.30` | 休眠强度阈值（严格小于才休眠） |
| `MEMORY_REVIEW_EXPLICIT_STRENGTH` | `1.0` | `explicit` 页固定强度（永不休眠） |
| `MEMORY_REVIEW_INTERVAL_S` | `3600.0` | 后台 worker 周期复习间隔秒数 |
| `MEMORY_REVIEW_MAX_PAGES_PER_RUN` | `200` | 单次复习扫描页数上限 |

### 6.2 强度公式（确定性、由最新页状态即时计算，不落冗余列）

`page_strength(page: WikiPage, now_ms: int) -> float`：
- 若 `page.origin == "explicit"` 返回 `MEMORY_REVIEW_EXPLICIT_STRENGTH`（1.0）。
- 基准时间 `base_ms = page.last_accessed_at_ms if not None else page.updated_at_ms`；
- `age_days = max(0.0, (now_ms - base_ms) / MEMORY_MS_PER_DAY)`；
- `importance_factor = page.importance / WIKI_IMPORTANCE_DEFAULT`；
- `boost = 1.0 + min(page.access_count, MEMORY_REVIEW_ACCESS_BOOST_MAX_STEPS) * MEMORY_REVIEW_ACCESS_BOOST_STEP`；
- `strength = importance_factor * boost * MEMORY_REVIEW_DECAY_BASE ** (age_days / MEMORY_REVIEW_HALF_LIFE_DAYS)`。
- `page_age_days(page, now_ms)` 使用同一基准时间（`max(0.0, ...)`）。
- 休眠条件（`should_dormant(page, now_ms)`）：`origin == "auto"` 且 `status == "active"` 且 `page_age_days >= MEMORY_REVIEW_MIN_AGE_DAYS` 且 `page_strength(page, now_ms) < MEMORY_REVIEW_DORMANCY_THRESHOLD`（严格 `<`）。

### 6.3 `MemoryReviewEngine`（新模块 `src/bookfriend/novel_app/memory/review.py`）

- frozen dataclass `ReviewReport(evaluated: int, dormant_ids: tuple[str, ...], skipped_explicit: int, skipped_conflicts: int)`。
- `MemoryReviewEngine(repo, *, clock_ms=None, max_pages=constants.MEMORY_REVIEW_MAX_PAGES_PER_RUN)`；`run_once() -> ReviewReport`：
  - `now_ms = clock_ms() if clock_ms else int(time.time()*1000)`。
  - 通过 `repo.list_wiki_pages(scope=None, status="active", limit=max_pages, offset=0)` 取活跃页（按 updated_at DESC；`evaluated` 统计扫描到的活跃页总数，包含随后被 `skipped_explicit` 跳过的 explicit 页）。
  - `origin=='explicit'`：`skipped_explicit += 1`，不调用任何写入。
  - `should_dormant` 为真：调用 `repo.mark_page_dormant(page_id=page.id, expected_version=page.version, now_ms=now_ms, reason=f"长期未复习自动休眠（重要度 {importance}，强度 {strength:.2f}）")`；成功把 id 加入 `dormant_ids`；遇 `MemoryRepoConflictError`（并发版本变化）记 `log.warning` 且 `skipped_conflicts += 1` 继续下一张页；其他异常上抛（不静默）。
  - 不做自动物理删除、不触碰 `retired`/`dormant` 页、不改 message/对话表；explicit 永不休眠。

### 6.4 访问强化与唤醒接线

- `read_wiki_page` 成功读取 active 页后：facade `read_page` 调用 `repo.get_page` 再调 `repo.touch_page_access(page_id=page.id, now_ms=self._now_ms())`（若 touch 抛错显式上抛；`get_page` 失败不 touch）。
- `search_wiki` 命中最终返回的页：active → `touch_page_access`；dormant → `revive_page`（见 §5.3）。
- `MemoryWorker` 可选构造参数 `review_engine=None`（追加在已有 keyword 参数后，默认 None）：主循环中当 `review_engine` 非空且 `self._now_ms() >= self._next_review_ms` 时调用 `review_engine.run_once()`；异常捕获记 `_last_worker_error` 与 `log.warning`（不崩线程），随后设置 `_next_review_ms = self._now_ms() + int(MEMORY_REVIEW_INTERVAL_S * 1000)`；首次 `start()` 后 `_next_review_ms = self._now_ms()`（启动即跑一次，便于长期页休眠）；未提供 review_engine 时行为与 V2 完全一致。
- `MemoryFeatureLifecycle.attach` 构造 `MemoryReviewEngine(repo)` 并传给 `MemoryWorker` 与 `MemoryServiceFacade`（facade 构造新增 `wiki_search_engine`、`review_engine`、`clock_ms=None` 关键字参数，默认 None 时相关方法显式抛 `MemoryConfigError` 不静默）。

### 6.5 HTTP 与页面可观测

- `POST /api/memory/review`：disabled/未就绪 → 503 `MEMORY_UNAVAILABLE`；否则同步调用 `service.trigger_review()`（facade 签名固定 `trigger_review() -> ReviewReport`）并返回 200 JSON：`{"evaluated": int, "dormantCount": int, "dormantPageIds": [str, ...], "skippedExplicit": int, "skippedConflicts": int}`；无参数。
- `GET /api/memory/pages` 每页与 `GET /api/memory/pages/{page_id}` 新增字段：`importance`、`accessCount`、`lastAccessedAtMs`、`strength`（float 保留 4 位小数，按当前时间计算；explicit 固定 1.0）；`status` 过滤参数允许 `active|dormant|retired`。
- `GET /api/memory/pages/{page_id}` 新增：
  - `evidence`: `[{"version": int, "messageId": int, "quote": str, "createdAtMs": int}, ...]`（全部版本，按 `version DESC, messageId ASC`）；
  - `revisions` 每项增加 `snapshotTitle`、`snapshotSummary`、`snapshotBody`（保留原 version/action/actor/createdAtMs/reason 字段）。
- `read_wiki_page` 工具 output schema 新增 `evidence` 字段：数组，元素为 `{"messageId": int, "quote": str, "createdAtMs": int}`（只含当前 `page.version` 的证据；无证据为 `[]`），`required` 包含 `evidence`；`render` 在正文后追加“依据原话”列表（逐条 `- {quote}`，无证据不渲染该段）。

---

## 7. 常量登记总表（V3 变更/新增）

- 变更：`MEMORY_SCHEMA_VERSION: 1 -> 2`；`MEMORY_PROMPT_VERSION: "memory-b-v0.1" -> "memory-b-v0.2"`。
- 新增：§5.1 的 9 个常量（8 个 wiki RAG + `MEMORY_EVIDENCE_QUOTE_MAX_CHARS`）与 §6.1 的 13 个常量；`constants.py` 共 **72** 个常量，全部在 `docs/harness-standards.md` §12 同步。

---

## 8. 测试与验收锚点（V3 独立先红）

新增 `tests/acceptance/test_memory_v3_lifecycle_contracts.py`（独立验收测试，期望全部独立字面量）：
1. **Schema/常量/数据类**：`MEMORY_SCHEMA_VERSION==2`、`MEMORY_PROMPT_VERSION=="memory-b-v0.2"`、72 常量全部存在且值/类型正确；`WikiPage`/`MemoryOperationInput` 新字段集合与默认值、`MemoryEvidence` 字段集合与 frozen。
2. **证据校验与写入**：`validate_batch_output(..., batch_message_ids={...})`：create/update 缺 `evidence_message_ids` 拒绝、空列表拒绝、含批次外 id 拒绝、含 bool/str/重复拒绝、retire 空允许；`importance` 1/5 允许、0/6/bool/str 拒绝；通过后 `MemoryOperationInput` 保留原顺序 tuple 与 importance；无 `batch_message_ids` 旧调用兼容。v0.7 起追加 `reader_message_ids`（本批 role=user 消息 id）：证据只能取读者原话，书友消息（含过程播报与正式回复）一律拒绝并作为重试反馈，四个校验节（wiki/记忆点/画像/提示词反哺）统一生效。v0.8（判据化改写）语义规则等价，仅措辞改为「条件 + 判据 + 理由」并删去代码已兜底的重复威慑；校验器与输出 schema 不变。`apply_extraction_result` 成功 create/update 后 `list_page_evidence` 返回对应版本证据、`quote` 为消息前 200 字符截断加 `…`、消息不存在整批回滚；evidence 单测覆盖缺 id 事务回滚、explicit 页无证据。
3. **Wiki 检索**：`InMemoryMemoryRepo`：save/fetch wiki embeddings 维度校验零写入、版本过期跳过、pending 按 updated_at DESC/id、search_vector scope 过滤（user+当前书，不返回他书，含/不含 dormant 开关）、cosine 排序同分 id ASC；`WikiSearchEngine`：参数校验非法 query/scope/limit 抛错不调 embedder；BM25 先 scope 过滤再 TopK；RRF 独立手算 + rerank 顺序覆盖；hits 10 键精确、BM25-only similarity None、snippet 300 截断；`search_wiki` 工具 schema/required/oneOf/description/render/空结果计数/非法参数/子代理拒绝/异常转 MEMORY_UNAVAILABLE；`policy.NOVEL_TOOL_NAMES` 与 DomainPack 含 4 工具且 build_memory_tools 顺序固定。
4. **复习/休眠**：`page_strength` 公式手算（explicit=1.0；auto importance=3/access=0/age=0→1.0；age=30d→0.5；access_count>=4 封顶；importance=5/1 比例）；`should_dormant` 边界（age 44.9 否、45 且 strength<0.3 是、strength==0.3 否、explicit 否、dormant/retired 否）；`MemoryReviewEngine.run_once` 只休眠 auto、explicit 跳过不写、版本冲突跳过并计数、reason/actor/action 正确；`mark_page_dormant`/`revive_page`/`touch_page_access` 语义与异常；`read_wiki_page`/`search_wiki` 访问强化与 dormant 检索唤醒；worker 传 fake review_engine 在 Due 时调用且异常写 lastWorkerError 不死线程；`POST /api/memory/review` 200 报告/503 信封；pages/detail 新字段、evidence、revisions 快照。
5. 既有记忆验收按 V3 契约同步（常量 72、数据类字段、工具 4 元组/read_wiki_page evidence、B 提示词 v0.2/证据字段、extractor 传 batch_message_ids 对应测试夹具、worker wiki embedding 等），并保持全绿（现行 schema v3 字面量与记忆管理员新增验收见 [memory-admin-architecture.md](memory-admin-architecture.md)，最近计数以 [verification.md](verification.md) §0 为准）。

真实 PG（新增 `tests_pg/test_pg_memory_v3_contracts.py`）：
- 新建 v2 schema：表/列/CHECK（importance 0/6 拒绝、access_count 负拒绝、status dormant 允许、revisions action dormant/revive 与 actor system_review 允许）、evidence 表 FK/唯一约束、HNSW 与 pending 索引存在。
- **v1→v2 迁移**：在临时库先按 V2 旧 DDL 建 v1 表并插入旧页/修订/消息/游标 + schema_version='1'，调用 `ensure_schema` 后版本变 '2'、旧数据保留且新列默认值正确、约束支持新状态/动作、二次调用幂等；schema_version='999' 仍抛 MemoryConfigError 且不改表。
- 真实 PG 新方法：wiki 向量写入/过期版本跳过/维度错误零写入；`search_vector_wiki_pages` scope 过滤（含 dormant、不返回他书、cosine 排序、`%s::vector`）；`list_wiki_pages_for_scope`；`apply_extraction_result` 证据入库/quote 截断/缺失消息回滚；`mark_page_dormant`/`revive_page`/`touch_page_access` 事务与 revision actor/action/乐观锁；`list_page_evidence` 排序过滤。

---

## 9. 兼容性与禁止降级核对表

- 不改变 `search_conversation` 行为与全量对话检索；不改变 `harness/`；不新增第三方依赖（复用已有 numpy/onnxruntime/tokenizers/jieba/rank_bm25/psycopg）。
- 所有新增能力在 `BOOKFRIEND_MEMORY_ENABLED=false`、`service=None`、`subagent` 会话仍有显式行为；禁用记忆时工具/路由仍按 §V2 报 `MEMORY_UNAVAILABLE` 或返回 disabled status。
- 任何新失败路径必须抛明确异常/返回错误信封/落可观测字段；禁止 `except Exception: pass`、禁止空数组伪装成功、禁止跳过坏数据推进状态、禁止对 explicit 页做自动变更、禁止跨书读/搜他书 `book` 页。
- 迁移必须事务化、保留数据、版本不支持 fail-fast；禁止自动删表重建。
