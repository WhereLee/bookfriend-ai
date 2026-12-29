# 记忆系统编码规范（现行契约索引）

> 本文旧版（Spec v2，PostgreSQL/pgvector/ONNX/BM25/RRF 时期）已于 2026-12-29 明确归档并从现行基线移除；旧条款不再生效，不作为实现或验收依据。当前实现契约以以下文档与代码为准。

- 存储、迁移、依赖与接口： [memory-sqlite-migration.md](memory-sqlite-migration.md)（现行 Schema v8；§10 T0-1 冷却存储、§11 T1-1 事件驱动摄入、§12 T2-1 Schema v6 去 FTS5/结构化翻阅、§13 书本提示词/用户画像/压缩任务/删除清理、§14 Schema v8 独立记忆点与反哺去时间门槛）。
- 系统设计与数据流： [memory-system-design.md](memory-system-design.md)。
- V3 证据链、双作用域、explicit 保护、复习与可逆休眠： [memory-architecture-v3.md](memory-architecture-v3.md)。
- 记忆管理员： [memory-admin-architecture.md](memory-admin-architecture.md)。
- 实现代码：`src/bookfriend/novel_app/memory/` 与 `src/bookfriend/novel_app/memory_admin/`。
- 常量登记：`src/bookfriend/novel_app/memory/constants.py` 与 [harness-standards.md](harness-standards.md)。

## 现行要点（快速核对）

1. 模块边界：`harness` 只依赖 stdlib；`memory` 不 import `memory_admin`/`policy`/`domain`；`memory_admin` 通过门面访问记忆域。
2. 存储：SQLite 单文件 `<data_dir>/memory.sqlite3`，WAL + `BEGIN IMMEDIATE`；无 FTS5/embedding/预标签；回忆由模型理解问题 + 客观字段翻阅结构化记录。
3. 摄入：runtime `turn/end` 事件驱动 + 启动一次 catch-up；游标 `(last_seq, byte_offset, turn_counter)`；不轮询、不从头全量扫描。
4. 抽取：`MemoryExtractor.run_once(manual, book_id, trigger)`；模型选择候选页（结构化目录）+ 单次静态前缀输出 `operations` / `profile_updates` / `prompt_feedback`；严格校验、原子落库、SQLite 冷却存储。
5. 后台：`MemoryWorker` 由事件/手动触发，不周期轮询；压缩事件经持久任务表 `memory_extract_jobs` 去重执行；默认路径必须有真实 SQLite 集成测试覆盖。
6. 删除：会话删除写墓碑并保留被证据引用消息；删书事务清理 book 作用域派生数据并保留 user 记忆。
7. 工具：`read_wiki_page` / `save_memory` / `search_conversation` / `search_wiki` 仅结构化翻阅，不接受 query 关键词参数；显式保护与跨书隔离不变。
