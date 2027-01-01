# 记忆系统 SQLite + FTS5 迁移（2026-12-29 已实施）

> 目标：面向普通读者的桌面应用，移除 PostgreSQL + pgvector + 本地 ONNX（embedder/reranker）依赖，
> 改为 **SQLite 单文件 + FTS5 关键词检索（jieba 预分词）**。
> 去重：`psycopg[binary]`、`onnxruntime`、`tokenizers`、`rank_bm25`；保留 `jieba`；新增依赖：无（`sqlite3` 标准库）。
> 保留：A/B 抽取事务、wiki 三层语义、证据链、管理员 7 操作、复习休眠、`MemoryRepo` Protocol 形态。

## 0. 影响面结论

- 除 `memory/` 内部外，全仓只有 `novel_app/feature.py:16-44` 引用记忆装配（`MemorySettings.from_env` /
  `build_memory_components(..., data_dir=settings.data_dir)` / `error_prefixes`）。
- 前端只读 `/api/memory/status`（`frontend/src/api/client.ts:204`），`MemoryStatusPayload` 是宽松类型
  `[key: string]: unknown`；前端源码无需因字段删减改动。
- `memory_admin/*` 零改动（依赖 `facade` 的 Protocol 端口，不碰 repo/PG）。

## 1. 新增 / 改名文件

| 文件 | 说明 |
|---|---|
| `memory/db.py`（原地重写） | 改为 `sqlite3`：按调用开连接（`WAL`、`busy_timeout`、`foreign_keys=ON`）、`BEGIN IMMEDIATE` 事务、`ensure_schema`（7 表 + FTS5，去 vector/HNSW/JSONB，`schema_version=4`） |
| `memory/sqlite_repo.py`（`pg_repo.py` 改名重写） | 实现 `MemoryRepo`：25 个保留方法照搬，SQL 换 SQLite 方言；删 8 个向量方法；新增 FTS 查询与复查候选查询 |
| `memory/retrieval.py`（重写） | 保留 `tokenize_zh`；删 `Bm25Index/_PositiveIdfBM25/HybridSearchEngine`，改 `ConversationFtsEngine` |
| `memory/wiki_search.py`（重写） | `WikiSearchEngine` 改 FTS 版，删 `_WikiBm25Cache` |
| `memory/onnx_models.py` | 删除 |
| `tools/migrate_memory_pg_to_sqlite.py`（可选，后续） | 一次性导旧 PG 数据，不进入桌面运行依赖 |

## 2. `memory/` 内部逐文件

- **`repo.py`**
  - Protocol 删除：`get_corpus_version / fetch_pending_embeddings / save_embeddings / search_vector_conversations /
    fetch_bm25_corpus / fetch_pending_wiki_embeddings / save_wiki_embeddings / search_vector_wiki_pages`。
  - Protocol 新增：`search_conversations_fts(...)`、`search_wiki_fts(...)`、`list_review_candidates(limit)`。
  - 文件内 `InMemoryMemoryRepo`（测试主实现）同步删改，其它逻辑（`apply_extraction_result`、显式保护、
    admin_*、证据复制）不动。
- **`config.py`**：`MemorySettings` 删 `pg_*`、`embedding_model_dir`、`rerank_model_dir`，加 `db_path`
  （默认 `{data_dir}/memory.sqlite3`，可用 `BOOKFRIEND_MEMORY_DB_PATH` 覆盖）；`check_runtime_ready` 改为
  “数据目录可写”；删 `BOOKFRIEND_MEMORY_PG_* / EMBEDDING_MODEL_DIR / RERANK_MODEL_DIR` 环境变量。
- **`constants.py`**：删 `EMBEDDING_* / RERANK_* / RAG_VECTOR_TOP_K / RAG_BM25_* / RAG_RRF_K /
  RAG_RERANK_TOP_N / WIKI_RAG_VECTOR_* / WIKI_RAG_RRF_* / WIKI_RAG_RERANK_TOP_N / *_MODEL_DIR_DEFAULT /
  MEMORY_DEFAULT_PG_*`；加 `RAG_FTS_TOP_K / WIKI_FTS_TOP_K / SQLITE_BUSY_TIMEOUT_MS`；保留
  `RAG_FINAL_LIMIT_* / RAG_ITEM_MAX_CHARS / WIKI_RAG_FINAL_LIMIT_* / WIKI_RAG_SNIPPET_MAX_CHARS /
  CANDIDATE_STOPWORDS / review 与 WIKI_INDEX 常量`。
- **`lifecycle.py`**：删 `_load_models` 与 embedder/reranker/Bm25Index/Hybrid/WikiSearch 构造；改用
  `SqliteMemoryRepo(settings)`；`build_memory_components` 的 `data_dir` 正式使用；不再有模型/PG fail-fast。
- **`worker.py`**：删 `embedder` 参数、`_vectorize_due/_embed_pending_dialogues/_embed_pending_wiki_pages/
  request_vectorize`、`_last_embed_error`；`status_snapshot` 去掉 `lastEmbeddingError`；保留 review →
  reconcile → 抽取循环。
- **`facade.py`**：`search_wiki/search_conversation` 调新引擎（签名不变）；`trigger_vectorize` 删；
  `status_payload` 删 `embeddingModel/rerankModel/lastEmbeddingError`。
- **`http.py`**：删 `POST /api/memory/vectorize`、`_model_dir_name` 与 disabled payload 里三个模型/向量字段；
  其余路由（`/status /pages /pages/{id} /extract /review`）保持。
- **`tools.py`**：删 `import psycopg`（`_call_service` 改捕 `sqlite3.Error`）；`search_conversation/search_wiki`
  的 output schema 与 render 去掉 `vectorHits/bm25Hits/similarity/rerankScore`；工具描述里“向量语义 + 关键词
  BM25 + 重排”改“关键词”；`_build_*` 返回 dict 同步。`save_memory` 的 `content` 长度校验一并补（≤ 6000）。
- **`review.py`**：`run_once` 改调 `repo.list_review_candidates(limit)`（`COALESCE(last_accessed_at_ms,
  updated_at_ms) ASC`、仅 `origin='auto' AND status='active'`），修复“只扫描最近 200 页”的窗口缺陷。
- **`wiki_store.py`**：`render_index` 改用 `list_pages_for_index`（带 LIMIT）；其余不动。
- **`extractor.py` / `ingest.py` / `context.py`**：主体不改（仅随 repo 接口走）。
- **`memory_admin/*`**：不改。

## 3. SQLite / FTS5 实现要点

- FTS 由 Python 写入时预分词（jieba `lcut_for_search` 结果空格拼接），不用 SQL 触发器；
  `memory_conversations` 仅 `kind IN ('user','reply')` 进 FTS；wiki 页同理并在写时同步。
- 查询对 query 分词后加引号/`OR` 拼接，防 FTS 语法注入；`bm25()` 为负分需转正；scope/book 过滤在 SQL 中做。
- 写事务统一 `BEGIN IMMEDIATE` 串行化替代 `SELECT ... FOR UPDATE`；乐观锁 `version`、显式页保护、
  evidence 复制、`ON DELETE` 语义照旧。

## 4. 装配 / 依赖 / 配置

- `novel_app/feature.py`：已传 `data_dir`，无需改。
- `pyproject.toml`：dependencies 删 `psycopg[binary]`、`onnxruntime`、`tokenizers`、`rank_bm25`，保留 `jieba`。
- `.env.example`：删 `BOOKFRIEND_MEMORY_PG_*`、`*_MODEL_DIR` 两组；保留 `BOOKFRIEND_MEMORY_ENABLED/TURN_THRESHOLD`。
- `frontend/e2e/fixture_server.py`：`_FakeMemoryService` 改 `search_conversation/search_wiki` 返回字段，删
  `trigger_vectorize`，去掉 `rerankScore/similarity`。
- CI `.github/workflows/python-ci.yml`：删 `postgres-integration` job；SQLite 契约并入普通 `pytest`。

## 5. 测试面（先红后绿）

- `tests_pg/` 6 文件 / 92 用例：PG 专属实现随 PG 移除；新增 SQLite 契约测试（临时库文件，不依赖外部服务），
  覆盖 schema/约束/FTS/事务回滚/乐观锁/explicit 保护/admin 全方法。
- `tests/acceptance/test_memory_p14_retrieval_contracts.py`（72 用例）：ONNX/BM25/RRF/rerank 契约重写为 FTS 契约。
- 需随字段/设置变化的验收：`test_memory_p11_foundation_contracts.py`、`test_memory_p13_extract_worker_contracts.py`、
  `test_memory_p15_surface_contracts.py`、`test_memory_v3_lifecycle_contracts.py`、`test_memory_admin_contracts.py`、
  `tests/test_memory_runtime_regressions.py`。
- `tests/test_architecture_boundaries.py`：更新 `memory/` 允许依赖集合与导入断言。

## 6. 文档与项目认知

- 更新：`docs/architecture.md`、`docs/harness-standards.md`、`docs/memory-coding-spec.md`、
  `docs/memory-architecture-v3.md`、`docs/memory-admin-architecture.md`、`docs/verification.md` §0、
  `README.md`、`AGENTS.md`（依赖行）。
- 更新 `docs/project/{contracts,decisions,benchmark-cases}.json` 后运行
  `python -m tools.project_knowledge update` 与 `check`。
- 涉及 PG/psycopg/pgvector/向量/BM25/RRF/rerank/embedding 的契约锚点随文档标题一起改。

## 7. 契约决定

1. 检索返回字段：删除 `vectorHits/bm25Hits/similarity/rerankScore`（同步 tools schema/render/fixture）。
2. `POST /api/memory/vectorize`：删除。
3. 旧 PG 数据迁移脚本：后续单列，本次不做。
4. “抽取产出主题+关键词索引”的增强：拆到下一轮，本轮先保证 SQLite+FTS 等价替代。

## 8. 实施顺序

1. 落本文件 → 2. `repo.py` Protocol 去向量 + `InMemoryMemoryRepo` 同步 → 3. `db.py`/`sqlite_repo.py` + FTS 引擎 →
4. 切 `config/constants/lifecycle/worker/facade/http/tools/review/feature` → 5. 依赖/环境/CI → 6. 测试重写与
全量后端 → 7. fixture/前端/E2E → 8. 文档/项目认知/全量验证。

## 9. 实施结果（2026-12-29）

- 存储：`memory/db.py` 改为 SQLite（WAL、`BEGIN IMMEDIATE`、`foreign_keys=ON`、`busy_timeout=5000ms`）；`memory/sqlite_repo.py` 实现 `MemoryRepo` 全部方法并维护 `memory_conversations_fts`（rowid=消息 id，仅 user/reply）与 `memory_wiki_pages_fts`（按 page_id，写入/更新/退役/合并/回退/休眠/恢复同步）；`memory/pg_repo.py`、`memory/onnx_models.py` 已删除。
- 检索：`memory/text_index.py`（jieba `lcut_for_search` 分词、查询去重上限 16、MATCH 加引号/转义）→ `ConversationFtsEngine`（`retrieval.py`）/`WikiSearchEngine`（`wiki_search.py`）→ 仓储 FTS5；命中项删除 `similarity/rerankScore`，结果删除 `vectorHits/bm25Hits`。
- 接口：删除 `POST /api/memory/vectorize`；`/api/memory/status` 删除 `embeddingModel/rerankModel/lastEmbeddingError` 与 `stats.unembeddedMessages`；`save_memory` 补 `content ≤ B_BODY_MAX_CHARS(6000)` 校验，`summary` 截断改为 ≤120（119+…）。
- 复习：`review.py` 改调 `list_review_candidates`（仅 `origin='auto' AND status='active'`，按 `COALESCE(last_accessed_at_ms, updated_at_ms) ASC`），修复旧窗口只看最新 200 页的问题。
- 配置/依赖：`MemorySettings` 仅 `enabled/turn_threshold/db_path`（`BOOKFRIEND_MEMORY_DB_PATH`，默认 `<data_dir>/memory.sqlite3`）；`pyproject.toml` 依赖仅保留 `fastapi/uvicorn/jieba`；`.env.example` 删除 PG/模型变量；CI 删除 `postgres-integration` job。
- 测试：`tests_pg/` 删除，新增 `tests/acceptance/test_memory_sqlite_contracts.py`（SQLite schema/约束/FK/事务/显式保护/管理员/复习/FTS 同步）；`test_memory_p14_retrieval_contracts.py` 重写为 FTS 契约（InMemory 与 SQLite 双实现参数化）；p11/p13/p15/v3 与 `test_memory_runtime_regressions.py` 随契约更新。

## 10. 后续修复记录（2026-12-29）

- **T0-1 冷却存储 SQLite 化**：`memory/extractor.py::SqliteCooldownStore`（替换残留 PG 写法的 `PgCooldownStore`）使用 `?` 参数与 TEXT 存 JSON，损坏 payload 显式抛 `MemoryConfigError`；`MemoryExtractor` 默认使用它；`MemoryWorker.status_snapshot()` 与 `GET /api/memory/status` 新增 `cooldownError` 字段暴露冷却读取失败（不再静默吞为 `None`）。新增 `tests/acceptance/test_memory_production_path_contracts.py` 覆盖真实 SQLite 默认生产路径（失败冷却持久化/窗口跳过/过期重试/损坏 payload/状态可观测）。

## 11. T1-1 事件驱动摄入与 Schema v5（2026-12-29 实施）

- **Schema v5**：`memory_ingest_cursors` 新增 `byte_offset INTEGER NOT NULL DEFAULT 0 CHECK (byte_offset >= 0)`、`turn_counter INTEGER NOT NULL DEFAULT 0 CHECK (turn_counter >= 0)`；`ensure_schema` 在单事务内支持 `v4 -> v5` 迁移（`ALTER TABLE ADD COLUMN` + `memory_meta.schema_version='5'`，旧数据保留、二次幂等、未知版本仍 `MemoryConfigError`）；`MEMORY_SCHEMA_VERSION=5`；删除 `MEMORY_INGEST_INTERVAL_S`。
- **仓储**：新增 `IngestCursorState(last_seq, byte_offset, turn_counter, book_id)` 与 `get_ingest_cursor_state(session_id)`；新增标准写入接口 `commit_ingest_batch(...)`：单事务插入消息 + FTS（`ON CONFLICT(session_id, seq) DO NOTHING`）+ 语义推进游标（`last_seq = MAX(old, next)`，`byte_offset/turn_counter/book_id` 写入本次提交；即使 `inserted=0` 也推进游标状态）；`get_ingest_cursor` 保留为 `last_seq` 只读访问器；删除旧 `insert_messages_and_advance_cursor`。
- **Projector**：`project_session(session_id)` 从 `byte_offset` 起以二进制 `seek` 增量读取（不再从头 `json.loads` 全文件）；`turn/start` 关闭上一缓冲时提交于本行起始偏移，`turn/end` 提交于本行结束偏移；`turn_counter` 跨增量持久化保证 `turn_index` 连续；未闭合尾部不落库不推进；扫描结束且无未提交缓冲时持久化安全偏移；文件大小 `< byte_offset` 判定截断/重建 → 回退 `offset=0` 全量重扫并保留 `last_seq` 保持幂等；子代理与 `memory_admin` 会话跳过；`INGEST_CORRUPT`/`INGEST_FAILED` 仍按会话显式记录；`reconcile_all()` 保留为启动/手动 catch-up（逐会话 `project_session` 汇总）。
- **Worker**：删除 5 秒周期轮询；启动执行一次 `reconcile_all()` catch-up；新增线程安全 `notify_session(session_id)`（去重队列 + `_wake_event`，不阻塞调用方），消费 `project_session`，失败写 `lastWorkerError` 并继续其他会话；投影后立即按 `turn_threshold`/手动触发抽取；等待仅基于 `_wake_event` 与 `_next_review_ms` 到期时间；`status_snapshot()` 键为 `{alive, lastWorkerError, cooldown, cooldownError}`。
- **Lifecycle**：`attach` 在 `worker.start()` 之前注册 `runtime.add_session_event_listener`，仅 `turn/end` 调 `notify_session`；保存 disposer 并在 `close()` 注销；测试假 runtime 无监听 API 时安全跳过。
- **测试与验证**：新增 `tests/acceptance/test_memory_event_driven_ingest_contracts.py`（9 例，先红后绿）；`tests/acceptance/test_memory_production_path_contracts.py` 为默认生产路径基线；p13 周期轮询用例改为“启动 catch-up 一次、无周期轮询”；游标语义测试随 `commit_ingest_batch` 更新；记忆域 536 passed，ruff / compileall 通过。

## 12. T2-1 检索路线纠正：Schema v6 + 结构化翻阅（2026-12-29 实施）

- **Schema v6**：`ensure_schema` 支持 v4/v5→v6 单事务迁移：补齐游标列后 `DROP TABLE IF EXISTS memory_conversations_fts` / `memory_wiki_pages_fts`，业务数据保留，`memory_meta.schema_version='6'`，`MEMORY_SCHEMA_VERSION=6`。
- **删除 FTS5/jieba**：删除 `memory/text_index.py` 与全部 FTS 写入同步/查询；`pyproject.toml` 移除 `jieba`；常量表删除 `RAG_FTS_*`/`WIKI_FTS_TOP_K`/`RAG_FINAL_LIMIT_*`/`WIKI_RAG_FINAL_LIMIT_*`/`WIKI_RAG_SNIPPET_MAX_CHARS`/`CANDIDATE_STOPWORDS`，新增 `RECALL_CONVERSATION_LIMIT_DEFAULT=10/MAX=20`、`RECALL_WIKI_LIMIT_DEFAULT=10/MAX=20`、`RECALL_ITEM_MAX_CHARS=1200`、`RECALL_TOOL_TIMEOUT_S=30.0`。
- **仓储**：删除 `search_conversations_fts`/`search_wiki_fts`；新增 `browse_conversations(book_id_filter, restrict_to_book, session_id, role, kind, after_ms, before_ms, offset, limit) -> (rows, total)`（按 `created_at_ms, id` 升序）与 `browse_wiki_pages(current_book_id, scope, status, offset, limit) -> (pages, total)`（按 `updated_at_ms DESC, id ASC`；status 仅 active/dormant）；InMemory 与 SQLite 语义一致。
- **结构化回忆引擎**：`retrieval.py` 改 `ConversationRecallEngine.browse`（scope/session/role/kind/after_ms/before_ms/cursor/limit；无 query 关键词参数；`ConversationRecallOutcome(hits,total,next_cursor)`）；`wiki_search.py` 改 `WikiBrowseEngine.browse`（scope/status/cursor/limit；`WikiBrowseOutcome`）；结果字段为客观结构化字段，不依赖词面匹配/向量/预标签。
- **工具**：`search_conversation` / `search_wiki` 参数改结构化翻阅（无 query 参数，拒绝未知参数），输出含 `count/totalCount/nextCursor/hits`，渲染提示读记录判断/用 read_wiki_page 读正文；`facade.search_wiki` 对 dormant 命中唤醒、active 命中强化访问。
- **候选页**：`WikiStore.select_candidate_pages` 暂改为按结构化活跃页更新时间倒序取候选（已去 jieba），待 T2-2 完整实现“模型基于结构化页面清单选择候选”。
- **测试**：重写 `tests/acceptance/test_memory_p14_retrieval_contracts.py`（结构化翻阅契约，InMemory+SQLite 参数化）；删除各文件中的 FTS 旧契约；记忆域 446 passed；ruff/compileall 通过。

## 13. T2-2/T2-3/T3-1–T3-7/T4-1 实施记录（2026-12-29）

- **Schema v7**：新增 `memory_book_prompts`、`memory_book_prompt_revisions`、`memory_user_profile_items`、`memory_user_profile_revisions`、`memory_user_profile_evidence`、`memory_extract_jobs`、`memory_deleted_sessions`；`ensure_schema` 支持 v4/v5/v6→v7 单事务迁移（先 v6 才做的游标补齐/FTS5 删除，再建新表并写 schema_version=7）。`MEMORY_SCHEMA_VERSION=7`。
- **T2-2 候选页交模型选择**：`MemoryExtractor` 先从结构化活跃页目录（page_id/scope/book_id/title/summary/importance/origin，按预算截断并显式报告 omitted 数量）调用静态 system 的页面选择模型输出 `page_ids`，校验目录内/非 explicit/数量上限后才读取所选页全文进入 `<candidate_pages_full>`；`WikiStore.select_candidate_pages` 改为按更新时间取活跃页的占位实现（已不再使用 jieba/词重叠）。
- **T2-3**：`MemoryExtractor.run_once(manual, book_id, trigger)` 支持按书作用域；`MemoryServiceFacade.trigger_extract(book_id)` 校验书存在（`book_exists` 由 lifecycle 注入；不存在报 `BOOK_NOT_FOUND`）并只请求该书作用域；worker 手动队列按 scope 消费；HTTP 202 增加 `scope` 与 `bookId` 字段。
- **T3-3 书本提示词闭环**：`book-prompt` PromptContext（order 22，仅绑定 bookId 的书友会话注入，管理员/子代理不注入）；抽取输出 `prompt_feedback`，校验长度/证据本批/仅实质变更；仓储单事务写 `memory_book_prompts` + 修订（证据 id JSON）；自动反哺最小间隔 `BOOK_PROMPT_AUTO_MIN_INTERVAL_S=21600` 秒（超期前显式跳过并记入报告 `prompt_skipped_reason`）；支持 `revert_book_prompt` 生成新版本修订；HTTP `GET /api/memory/book-prompts/{book_id}`、`POST /api/memory/book-prompts/{book_id}/revert`。
- **T3-4 用户画像**：`memory_user_profile_items`（四类 communication_style/reading_taste/thinking_habits/general_convention，importance 1–5，origin auto/explicit、status active/dormant/retired，version 乐观锁）+ 修订 + 证据表；抽取输出 `profile_updates`（upsert/retire）严格校验；`user-profile` PromptContext（order 23，跨书注入，20 条/4000 字预算，超出显式提示）；`GET /api/memory/profile`。
- **T3-5 压缩边界触发 + 四产物管线**：runtime 事件监听识别 `compaction/summary`/`compaction/end` → `worker.notify_compaction(session_id, seq)` → 投影后创建持久 `memory_extract_jobs`（`dedupe_key=compaction:<session>:<seq>` 唯一，重复事件不重复建任务）→ 立即按书整理；任务状态 pending/running/applied/partial/failed 可查（`GET /api/memory/extract/jobs`）；手动/阈值兜底继续保留并同样记录任务；抽取单次调用输出 wiki 操作 + 画像更新 + 书本提示词反哺（静态 system 前缀，动态 user 末尾，利于缓存命中），单事务原子落库；仍保留 turn_threshold 兜底（GATE-6 决策）。
- **T3-6**：`search_conversation`/`search_wiki` 结构化翻阅契约与提示词已统一（无 query 参数）；新增工具渲染与跨书隔离回归见 p14/redesign 测试。
- **T3-7 删除清理**：`MemoryFeatureLifecycle` 注册 runtime `add_session_deleted_listener` → `worker.cleanup_deleted_session`（墓碑 `memory_deleted_sessions` + 删除未被证据引用消息 + 保留被引用证据不可检索 + 清游标/任务）；`NovelLibrary.add_book_removed_listener` 注册删书回调 → `worker.cleanup_deleted_book`（事务清理 book 页/修订/证据、book 对话/游标、书本提示词/修订、任务；删除证据引用 book 消息的行；user 页/画像保留）。`fetch_unprocessed`/`browse_conversations` 均排除墓碑会话。
- **T3-1/T3-2**：`PATCH /api/novel/books/{book_id}`（`NovelLibrary.update_book_meta` 原子写 book.json，保持 book_id 与章节；严格校验 title≤200/author≤120 清洗拒绝控制字符）与前端书籍编辑弹窗；`PATCH /api/sessions/{session_id}`（`LocalRuntime.rename_session` 持久化 `session-titles.json`，去空白后非空且 ≤80，拒绝子代理）与前端侧栏/顶栏重命名对话框。
- **T4-1 轮询事件化**：移除 `batch_poll_s`/`body_poll_s` 固定短轮询；transport 连接等待用 cancel 回调 + 完成事件；子代理 `_await` 用 `_Activation` waiter 列表事件唤醒；工具 pipeline 用 future done callback + cancel callback 事件；batch 用完成回调 + 动态 cancel grace deadline；jobs `JobOutputSource` 增加必填 `wait()` 通知端口，Pump 以事件等待 + 显式重试 deadline 取代固定 150ms 轮询。
- **验证**：新增 `tests/acceptance/test_redesign_v3_contracts.py`（23 例，覆盖 A–F），更新旧测试的 schema/常量/提示词/抽取契约；全量后端与前端见 `docs/verification.md` §0。


## 14. 后续收口：Schema v8 独立记忆点 + 书本提示词反哺去时间门槛（2026-12-29）

- **Schema v8**：新增 `memory_points`、`memory_point_revisions`、`memory_point_evidence` 三表与索引；`memory_extract_jobs` 新增结果列 `applied_operations`、`profile_updates_applied`、`memory_points_applied`、`prompt_updated`、`prompt_decision_reason`。`ensure_schema` 支持 v4/v5/v6/v7→v8 单事务迁移（游标列补齐、FTS 旧表删除、任务结果列 ALTER、新表/索引幂等建表），未知版本仍 fail-fast；`MEMORY_SCHEMA_VERSION=8`。
- **独立记忆点**：B 输出新增 `memory_points`（create/update/retire；content≤600 字、importance 1–5、evidence 必须来自本批，retire 必填 reason；按 `<existing_memory_points>` 目录去重合并，目录上限 200 条/12000 字，单批最多 20 条）；与 wiki 操作/画像更新/反哺同事务落库并写修订/证据。书友上下文新增 `memory-points` PromptContext（order 24，仅书友会话、user+当前书活跃点，20 条/3000 字预算，超额显式标注未展示数，读取失败显式提示）；工具 `search_memory_points`（scope=context|user、status=active|dormant、cursor、limit；返回当前版本 evidence 原话，dormant 命中唤醒并强化访问）。复习引擎同时休眠 wiki 页与记忆点（同一强度公式与阈值）；删会话保留被记忆点证据引用的消息，删书清理 book 作用域记忆点与证据并保留 user 记忆。HTTP `/api/memory/review` 报告新增 `dormantPointIds`。
- **书本提示词反哺去时间门槛**：删除 `BOOK_PROMPT_AUTO_MIN_INTERVAL_S` 与 `prompt_skipped_reason` 节流逻辑；是否更新完全由 B 在每次整理时判断，默认 `should_update=false`，只有确需改变才 true；`prompt_feedback.reason` 无论真假必填（≤300 字）并由任务结果 `prompt_decision_reason` 落库（缺失 feedback 时记录“模型未返回书本提示词判断”）；`/api/memory/extract/jobs` 返回 `appliedOperations/profileUpdatesApplied/memoryPointsApplied/promptUpdated/promptDecisionReason`。
- **提示词版本**：`memory-b-v0.6` 时新增独立记忆点规则与输出、反哺原因必填/默认不更新（保留 v0.4 画像同步与反哺边界规则）；`memory-b-v0.7` 收紧证据口径（只引用读者原话、禁引书友消息）并配确定性校验；现行 `memory-b-v0.8` 为判据化改写（条件+判据+理由，9,617→6,896 字符），Schema 仍为 v8。B 提示词章节：新增“八、记忆点”，原反哺/输出格式顺延为九/十；user 模板新增 `<existing_memory_points>` 与 `memory_point_content_max_chars`。
- **管理员**：白名单扩为 15 工具（13 专属 = wiki 页 7 + 记忆点 list/read/update/retire/restore/revert 6；共享只读 2）；新增 `MemoryPointNotFoundError`（工具错误码 `MEMORY_POINT_NOT_FOUND`）；记忆点管理同样走本地审批、乐观锁、修订 actor=`memory_admin`、证据复制与可恢复遗忘；前端标签与审批预览同步 6 个新工具。
