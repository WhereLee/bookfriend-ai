# 书友记忆系统开发里程碑

> **迁移提示（2026-12-29）**：本文件成文于 PostgreSQL + pgvector + 本地 ONNX 混合检索时期；现行实现已迁移为 **SQLite 单文件 + FTS5 关键词检索（Schema v4，无 PostgreSQL/pgvector/ONNX 依赖）**。存储、检索、依赖、环境变量与接口字段相关条款以 [memory-sqlite-migration.md](memory-sqlite-migration.md) 与当前代码为准；V3 业务语义（证据链、双作用域、explicit 保护、复习/休眠、管理员 7 写操作与审批）保持。

本文记录记忆系统的开发阶段、模块职责、验收策略与后续范围。当前实现契约见 [memory-coding-spec.md](memory-coding-spec.md)、[memory-architecture-v3.md](memory-architecture-v3.md)、[memory-admin-architecture.md](memory-admin-architecture.md)，设计背景见 [memory-system-design.md](memory-system-design.md)。

## 1. 当前状态

- **已完成**：Spec v2 第一/二/三层记忆闭环、V3 增补（证据链 / `search_wiki` / 复习与可恢复休眠）、独立记忆管理员 Agent（记忆管理 v1 / Schema v3）、Pythonic 模块解耦（DEC-025）。
- **存储与模型**：独立 PostgreSQL 库 `bookfriend_memory`（测试库 `bookfriend_memory_test`）+ pgvector `0.8.2`；本地 ONNX int8 向量/重排模型 + Python BM25；Schema 版本 `MEMORY_SCHEMA_VERSION=3`。
- **代码位置**：`src/bookfriend/novel_app/memory/` 21 个模块、`src/bookfriend/novel_app/memory_admin/` 7 个模块，共享纯 stdlib 叶子 `novel_app/shared_contracts.py`。
- **最近验证**：测试/构建计数与真实模型验收只维护在 [verification.md](verification.md) §0。

## 2. 里程碑

| 阶段 | 内容 | 结果 |
|---|---|---|
| M0：环境与契约基线 | 依赖（`psycopg[binary]`、`onnxruntime`、`tokenizers`、`jieba`、`rank_bm25`）、PostgreSQL/pgvector 独立库、CI `postgres-integration` job、错误码登记、契约文档与独立验收测试先行 | 完成 |
| M1：Spec v2 记忆闭环（P1.1–P1.5） | PG 仓储与二维作用域 wiki、JSONL 增量对账、B 抽取器与后台 worker、ONNX 向量/重排 + BM25/RRF 混合检索、3 个记忆工具、目录上下文、`/api/memory` 可观测接口 | 完成；后续 V3 追加 `search_wiki` 为第 4 个工具 |
| V3：可检索/可溯源/可复习 | 原话证据链、wiki 混合检索 `search_wiki`、重要度/访问强化/指数衰减/可恢复休眠、`MemoryReviewEngine` + 定时/手动复习、Schema v1→v2 迁移 | 完成（DEC-023） |
| 记忆管理 v1：独立记忆管理员 Agent | 独立入口 `/?memory=1`、独立会话 `agentKind="memory_admin"`、独立提示词与 15 工具白名单（13 专属 + 2 共享只读）、写前中文结构化审批预览、可恢复遗忘/回退、`memory_admin/` 与 `MemoryAdminApp` | 完成（DEC-024；Schema v8 扩记忆点工具，DEC-031） |
| Pythonic 解耦 | `shared_contracts.py` 纯 stdlib 叶子、包 PEP 562 懒加载、`memory/facade.py` 与 `lifecycle.py` 拆分、`memory_admin/ports.py` Protocol 端口与 `assembly.py`、依赖矩阵守卫 | 完成（DEC-025） |

## 3. 模块职责

### 3.1 `novel_app/memory/`（21 模块）

| 模块 | 职责 |
|---|---|
| `__init__.py` | PEP 562 懒加载导出 `build_memory_components` |
| `constants.py` | 基础/V3 常量与默认值（共 72 个）、错误文案、模型默认路径、prompt 版本 |
| `config.py` | `MemorySettings`、环境变量解析与 fail-fast 校验（`check_runtime_ready`） |
| `db.py` | PG DSN、连接/事务上下文、Schema v1→v2→v3 幂等迁移 |
| `repo.py` | 仓储数据类、`MemoryRepo` Protocol、异常族、`InMemoryMemoryRepo`（含 V3/admin 方法） |
| `pg_repo.py` | `PgMemoryRepo` 真实 PG SQL：事务/乐观锁/`FOR UPDATE`/pgvector/HNSW/证据/复习/7 个 `admin_*` |
| `wiki_store.py` | 候选页预筛、目录渲染、显式 `save_memory` upsert 与 explicit 保护 |
| `facade.py` | `MemoryServiceFacade` 聚合门面：页面/复习/检索与 `admin_*` 契约、校验与错误映射 |
| `lifecycle.py` | `MemoryRuntimeBox`、`MemoryFeatureLifecycle`（attach/close）、会话可见性过滤、`MemoryComponents` 装配；重导出 facade |
| `ingest.py` | `ConversationProjector`：JSONL 游标增量对账、`turn_index` 单调、跳过内部/子代理/管理员会话 |
| `prompts.py` | B 系统提示词与批次模板（`memory-b-v0.2`，含证据与重要度字段） |
| `validation.py` | `validate_batch_output` 严格纯函数校验（schema/作用域/证据 msg_id/重要度/长度） |
| `extractor.py` | 组批与 `MemoryExtractor`（独立 LLM 调用、重试反馈、冷却） |
| `worker.py` | 后台单线程 worker：对账、B 触发、向量补齐、wiki 向量、周期复习、状态快照 |
| `onnx_models.py` | `OnnxEmbedder`（1792 维）与 `OnnxReranker` 封装及自检 |
| `retrieval.py` | `tokenize_zh`、`Bm25Index`、`HybridSearchEngine`（对话 Tier-3 混合检索） |
| `wiki_search.py` | `WikiSearchEngine`（wiki 页混合检索，`search_wiki` 后端） |
| `review.py` | `page_strength`、`should_dormant`、`MemoryReviewEngine`（重要度/访问/休眠） |
| `tools.py` | 4 个书友记忆工具：`read_wiki_page` / `save_memory` / `search_conversation` / `search_wiki` |
| `context.py` | 尾部 wiki 目录 `PromptContext`（`channel="wiki-index"`，覆盖/失败显式文本） |
| `http.py` | `/api/memory` router（status/pages/extract/review 等可观测与操作端点） |

### 3.2 `novel_app/memory_admin/`（7 模块）

| 模块 | 职责 |
|---|---|
| `__init__.py` | PEP 562 懒加载导出构建函数与常量 |
| `constants.py` | 13 个管理员公开常量（9 个共享常量 re-export 自 `shared_contracts.py`） |
| `prompts.py` | `MEMORY_ADMIN_SYSTEM_PROMPT` 与提示词版本 `memory-admin-v0.1` |
| `context.py` | `memory-admin-domain` PromptContext（仅管理员会话渲染范围/状态） |
| `ports.py` | `MemoryAdminService` / `MemoryAdminBox` Protocols（解耦端口） |
| `tools.py` | 13 个管理员专属工具定义与渲染（wiki 页 7 + 记忆点 6）；写工具全部非只读、经本地审批 |
| `assembly.py` | `build_memory_admin_domain` DomainPack 组装（共享 box/lifecycle） |

## 4. 验收与测试策略

- **独立验收测试先行**：每项功能先从契约与用户场景写出可失败测试，再实现到绿；期望使用独立字面量，不 import 生产常量当 expected；禁止 skip/xfail/弱化断言；不修改验收断言来换绿。
- **分层**：
  - `tests/` 默认层不连真实 PG、不加载真实 ONNX 模型；业务逻辑使用 `InMemoryMemoryRepo` 与假 LLM/embedder/reranker。
  - `tests_pg/` 真实 PG 集成层对每测试建临时库/清理，覆盖 DDL/迁移/事务/乐观锁/向量 SQL；必须设置 `BOOKFRIEND_TEST_PG_DSN`，缺失即失败不 skip。
  - 真实模型烟雾与生产迁移证据不自动运行，结果记录在 `docs/verification.md`。
- **关键不变量**：
  - `MemoryAttr` 事务原子性（wiki 变更 + 证据 + 消息 `0/1` 翻转同事务）；失败整批回滚。
  - explicit 保护、跨书隔离、canon 不入记忆、故障显式 `MEMORY_UNAVAILABLE`。
  - 管理对话不进入 PG 记忆库与书友检索；管理员写入留 `actor=memory_admin` 修订。
  - `harness/` 零改动、零新增依赖；5 个批准依赖仅限 memory 包使用。

## 5. 后续范围

- **已完成**：记忆管理员 Agent（不做读者直接编辑 wiki/记忆表的页面/表单）；可恢复遗忘与回退；证据链与混合检索。
- **待评估/待做**：
  - 离线提示词反哺评测脚本（固定样例集对比不同 `MEMORY_PROMPT_VERSION` 的 canon 混入率、立场颠倒、user/book 误判、空批准确率与 JSON 一次通过率）。
  - 记忆管理体验与可观测性优化（只读审计/导出/用户引导等产品层改进；如需调整契约另立决策）。
- **明确不做**：物理删除记忆/证据；把管理对话写入 PG 记忆库；恢复已移除的旧 v2 记忆实现或旧 schema。
