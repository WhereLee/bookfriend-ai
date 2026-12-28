# 书友记忆系统编码文档（实现契约 Spec v2：第二层 wiki + 第三层 RAG 一起做）

> - 地位：供编码实现者（Codex / DeepSeek 或人类工程师）与独立验收出题人使用的**实现契约**。本版（Spec v2，2026-12-28）取代此前仅含第二层且基于 SQLite 的 Spec v1 全文；**文中任何地方不得再出现 SQLite 存储实现**。
> - 用户拍板来源：
>   - 三份文档与 Codex 提示词授权：“回到记忆系统本身……写编码文档和开发文档，然后写一段合适的提示词。记得要让 codex 自己读 agent.md”。
>   - 存储与第三层一起做授权：“本地的数据库是 pgsql 及其向量插件，账号是 p 打头的默认账号，密码是 root；向量模型本地有，还有重排模型，bm25 等。我倒是觉得第三层没有那么难，属于很经典的内容，我倒是觉得一起做比较合适。”
> - 与讨论记录的关系：架构方向来源见 [memory-system-design.md](memory-system-design.md)（双作用域 §2.5、提示词骨架 §2.6、第三层设计 §2.8）；讨论前的基线备份在 `.workbuddy/backups/memory-system-design.原始备份.md`（只读对照，严禁修改）。开发流程与任务包顺序见 [memory-development-plan.md](memory-development-plan.md)，给 Codex 的提示词见 [memory-codex-prompt.md](memory-codex-prompt.md)。
> - 开工前提：**必须等用户明确下达“开始实现记忆系统”指令后才动 `src/` 代码**。在此之前本文件仅为契约文档。
> - 反跑偏总纲：严格遵守 [architecture.md](architecture.md) §9 第 12 条「禁止静默降级与静默状态替换」、根 [AGENTS.md](../AGENTS.md) 与 `harness/AGENTS.md`（本方案**不改 `harness/` 任何文件**）。禁止恢复旧 v2 记忆代码/表/公式；禁止实现记忆曲线公式。

---

## 1. 本机环境只读实测事实（均已由 Lead 在 2026-12-28 实测验证）

以下事实不是推测，全部在 Lead 会话中真实执行验证过；编码文档里的模型张量名、维度、SQL 写法均据此给出：

### 1.1 PostgreSQL 与 pgvector

- 本机服务：Windows 服务 `postgresql-x64-18` 正在运行，`PostgreSQL 18.3 on x86_64-windows`。
- 连接地址：`127.0.0.1:5432`；默认超级用户：`postgres`（`p` 打头默认账号）；密码由用户在会话中提供（`root`）。
- 已验证 `postgres` 账号连接成功；`vector` 扩展可用且版本为 **`0.8.2`**（实测 `SELECT name, default_version FROM pg_available_extensions WHERE name='vector'` 返回 `vector|0.8.2`）。
- 本机 Postgres 内**没有安装 BM25 扩展**（没有 `pg_search` / `zhparser` / `pgroonga`），因此 BM25 走 Python 侧 `rank_bm25` 实现，PG 内不做 BM25 插件假设。
- 本机已有其他项目的数据库共 26 个非模板库（含 `shuyou`、`novelwiki`、`novel_rag`、`novels`、`rag_kb` 等）。**记忆系统绝不连接、绝不读写这些库**，必须新建并使用独立数据库 **`bookfriend_memory`**（默认库名，可由环境变量覆盖）。
- 密码安全红线：**密码 `root` 只允许出现在本地 `.env`（被 `.gitignore` 忽略）或环境变量中，严禁写入任何源码默认值、测试文件、git 跟踪文档或日志输出。**

### 1.2 本地向量模型（Embedding）

- 本地同时有 PyTorch 模型（`D:\Models\BAAI\...`）和 **ONNX int8 量化模型**（`D:\Models\onnx-int8\...`）。本方案选 **ONNX int8**，理由：无需安装 PyTorch（数 GB 依赖）、CPU 直接推理、bookfriend 进程内自包含运行，不需要用户额外启动任何本地模型 HTTP 服务。
- 默认向量模型目录：`D:\Models\onnx-int8\ritrieve-zh-v1-onnx-int8`（含 `model.onnx`、`tokenizer.json`、`config.json`）。
- **Lead 用 `onnxruntime` 实测的真实张量签名**：
  - 输入只有 2 个：`input_ids`（`int64`，shape `[batch, seq]`）、`attention_mask`（`int64`，shape `[batch, seq]`）。**没有 `token_type_ids` 输入，传了会直接报错**。
  - 输出只有 1 个：`embedding`，shape 为 **`[batch, 1792]`**（不是 `config.json` 里的 `hidden_size=1024`！该 ONNX 图内部已包含池化与最终投影，输出 1792 维；这也与机主旧库 `shuyou` 的 `vector(1792)` 吻合）。
  - 输出向量**已做 L2 归一化**：实测单条输出 L2 范数为 `1.00000036`；余弦点积可直接用（代码里仍做一次幂等 L2 归一化防御零向量）。
  - `max_position_embeddings = 512`：编码输入 token 超过 512 时**只对送入模型的 token 截断到 512**，PG 里保存的对话正文与返回给 A 的原话**完整保留、不因向量截断而截断**。
- 备选模型（不启用，仅供知悉）：`D:\Models\onnx-int8\bge-base-zh-v1.5-onnx-int8` 输出 `last_hidden_state` `[batch, seq, 768]`，需自行 CLS 池化；本期**固定用 `ritrieve-zh-v1-onnx-int8`**，不做多模型动态切换配置矩阵。

### 1.3 本地重排模型（Reranker）

- 默认重排模型目录：`D:\Models\onnx-int8\bge-reranker-v2-m3-onnx-int8`（含 `model.onnx`、`tokenizer.json`）。
- **Lead 实测的真实张量签名**：
  - 输入：`input_ids`（`int64`，`[batch, seq]`）、`attention_mask`（`int64`，`[batch, seq]`），**同样无 `token_type_ids`**。
  - 输出：`logits`，shape **`[batch, 1]`**，直接取 `logits[:, 0]` 浮点数作为相关性分数（越高越相关，不需要 sigmoid 变换，单调性一致）。
- **分词与 padding 关键坑（已实测踩出并验证解法）**：`tokenizers` 库的 `Tokenizer.enable_padding()` 对单条 `encode()` **不生效**（不会补齐），直接构造 `np.array` 会抛 `ValueError: setting an array element with a sequence`。
  - 正确做法：调用 `tokenizer.encode_batch([(query, passage), ...])` 传入 **(query, passage) 二元组列表**（不是先 `encode(query)` 再 `encode(passage)` 拼接！），`tokenizers` 会自动做 pair 编码并在批次内按最长序列补齐；调用前先执行 `tokenizer.enable_truncation(max_length=512)` 和 `tokenizer.enable_padding()`。
  - 实测效果（query=`周伯通为什么离开大理`）：正例 `周伯通因与瑛姑私情...` logit = `5.458`，次相关王重阳句 = `-7.540`，无关散步句 = `-11.004`，排序准确、区分度极高。

### 1.4 BM25 与本地 Python 推理包

- 本机系统 Python（`C:\Users\lrs\AppData\Local\Programs\Python\Python313\python.exe`）已安装 `rank_bm25`（实测 `import rank_bm25` 成功）、`jieba`、`onnxruntime`、`tokenizers`、`psycopg`。
- bookfriend 项目自身的 `.venv` 是 **Python 3.13.7**，当前 `pyproject.toml` 主依赖只有 `fastapi>=0.110`、`uvicorn>=0.29`。
- 本项目统一在 bookfriend `.venv` 中使用 **`psycopg` v3 + `psycopg[binary]` wheel**，配套 5 个轻量依赖（见 §4.1），**不安装 PyTorch、不安装 transformers、不安装 `pgvector` Python 包**（向量用字符串参数 + SQL `%s::vector` 强转，实测在 pgvector 0.8.2 上直接可用，例如 `('[1,2,3]'::vector <=> '[1,2,4]'::vector)::float8` 正常返回浮点数）。

---

## 2. 初步架构与三层数据流（第二层 + 第三层一起做）

### 2.1 三层全景与本架构落点

1. **第一层：短期记忆（不动）**
   - 沿用现有会话上下文与项目既有的压缩机制（0.8 压缩阈值归项目原压缩器管）。
   - **本期架构依然不把 B 挂到 A 的压缩流程上**（用户对 A/B 同时挂载在 0.8 压缩点的疑虑属于**继续后置的议题②**，用户本轮拍板“一起做”指的是**第二层与第三层一起做**，并未解封 0.8 挂载疑虑）。B 的触发方式为：未处理闭合回合数达到 `turn_threshold`（默认常量 `MEMORY_DEFAULT_TURN_THRESHOLD = 10`）或手动 HTTP 接口触发。
2. **第二层：长期 wiki 记忆**
   - 干净对话从会话 `.jsonl` **按游标增量对账**写入 PostgreSQL `memory_conversations` 表（带 `memory_processed` **0/1** 字段，写入默认 `0`）。
   - 后台 B 按 `0` 标记增量组批（只圈同一 `book_id`、已完整闭合的回合），调主路由 LLM（独立非流式请求，不走 `AgentLoop`、不携带工具、不写会话 JSONL）产出 `create / update / retire` 操作，严格校验后**在同一 PG 事务内**写入 `memory_wiki_pages` 并把本批精确消息 id 的 `memory_processed` 翻为 `1`。
   - A 通过尾部 `channel="wiki-index"` 的目录快照（`<user_wiki_index>` 与 `<book_wiki_index>` 两组）看到有哪些页，按需用 `read_wiki_page` 工具读正文；用户明确说“记住……”时 A 调 `save_memory` 工具同步写入 `origin="explicit"` 的页（后台 B **永不修改或废止** `explicit` 页）。
   - 双作用域沿用讨论记录 §2.5：`user`（跨书通用，`book_id IS NULL`）与 `book`（当前书，`book_id = 当前 bookId`）；A 优先级：**用户当轮原话 > 当前书 `book` 页 > 跨书 `user` 默认**。
3. **第三层：RAG 层（兜底第二层，本轮一起做）**
   - **向量库选型**：PostgreSQL + `pgvector`（`embedding vector(1792)` 直接放在 `memory_conversations` 行内，HNSW 索引）。
   - **全量语料范围**（对齐设计文档 §2.8）：全部可见用户消息与 assistant 可见正文——即落库表里的 `kind='user'`（真人用户原话）与 `kind='reply'`（正式回复正文）两类；`kind='progress'`（工具调用前的翻书过程播报）**落库存档但不进入第三层检索与 B 组批目标，仅在 B 组批内作相邻上下文一并翻 1**。`reasoning`、工具参数与工具结果（小说原文）、`runtime-context`/`local-instructions` 等系统注入消息**一律不入库**。
   - **向量补齐**：`memory_conversations.embedding` 初始为 `NULL`；后台 worker 周期性（默认每 `EMBEDDING_POLL_INTERVAL_S` 秒）领取 `WHERE kind IN ('user','reply') AND embedding IS NULL` 的未向量行，批量调本地 `OnnxEmbedder` 计算向量并原子写回 `embedding` 列。进程崩溃后重启，`embedding IS NULL` 天然就是未完成任务清单，**绝不漏向量、无需跨库对账**。
   - **A 的使用方式**：第三层**平时不进上下文**（不往目录或 system prompt 里塞 RAG 片段），只暴露一个只读工具 **`search_conversation`**。当用户表达回忆意图（“我之前说过……”“上次聊到……”“你记得吗”）或 A 查 wiki 后仍需要核对历史原话细节时，由 A 调用它。
   - **检索流水线（经典混合检索）**：
     1. 查询预处理：`query` 非空校验（要求 A 在工具描述指导下先把代词/省略补全成具体检索词，V1 不额外发起 LLM query rewrite 调用，避免每次检索多一次模型延迟与费用）；
     2. 向量召回：query 经 `OnnxEmbedder` 算向量 → pgvector 余弦距离 `<=>` 升序，在作用域过滤（默认当前书）与 `kind IN ('user','reply')` 下取 Top `RAG_VECTOR_TOP_K`（20）；
     3. 关键词召回：`Bm25Index`（`jieba` 分词 + `rank_bm25.BM25Okapi`）对同一作用域语料打分，剔除分数 `<= RAG_BM25_MIN_SCORE`（0.0）的零相关项后取 Top `RAG_BM25_TOP_K`（20）；
     4. RRF 名次融合：对两通道结果按 `RRF score = Σ 1 / (RAG_RRF_K + rank)`（`RAG_RRF_K = 60`，rank 从 1 起算）求和，降序取前 `RAG_RERANK_TOP_N`（30）名候选（按 `conversation_id` 去重）；
     5. 重排精排：对这 ≤30 个候选调 `OnnxReranker.score(query, passages)` 得到 logit 分数，按分数降序、同分按 `created_at_ms DESC, id ASC` 稳定决胜，取前 `limit`（默认 `RAG_FINAL_LIMIT_DEFAULT=5`，最大 `RAG_FINAL_LIMIT_MAX=10`）条；
     6. 输出：每条返回 `id`、`roleLabel`（`"读者"` 或 `"书友"`）、`bookId`、`createdAtMs`、`score`（rerank 分数，浮点保留 4 位小数）、`text`（原话正文，超过 `RAG_ITEM_MAX_CHARS`（1200）时截断并标 `truncated: true`）。检索结果**明确标注为历史对话原话，不是小说原著证据**（A 讨论小说事实仍须以 `read_chapter` 查证）。

### 2.2 为什么第二层与第三层统一放在同一个 PostgreSQL 库（不再用 SQLite）

- 避免双库双写分裂：如果对话台账在 SQLite、向量在 PG，就会出现“SQLite 已落行但向量库漏写”或“向量写了但 SQLite 回滚”的跨库不一致。
- 统一 PG 后：wiki 变更 + 对话 `0→1` 翻转是**同一个 PG 事务**；向量与对话原文在**同一行**，外键/去重/幂等天然成立；BM25 索引只是从 PG 全量语料派生的内存只读缓存（见 §9.2），**PG 是唯一权威持久层**。

### 2.3 本期明确不偷跑的两件事（用户未拍板项保持隔离）

| 待定事项 | 本阶段处理 |
|---|---|
| **记忆曲线（§2.9）** | **完全不实现**。无 `importance`/`half_life`/衰减字段、无遗忘清理任务。目录排序固定 `updated_at_ms DESC, id ASC`。 |
| **A/B 在 0.8 压缩边界同时挂载（后置议题②）** | 不注册任何压缩钩子，不改 `harness/compaction/`。B 仅响应 `"turn_threshold"` 与 `"manual"` 触发；枚举值 `"compaction_boundary"` 仅作未来预留，收到该触发直接忽略（不写库、不算错）。 |

---

## 3. 代码位置、文件清单与严格白名单

### 3.1 放置与依赖方向

- 新子包：`src/bookfriend/novel_app/memory/`。
- 本包属于 `novel_app` 组合层，允许 import stdlib、`bookfriend.harness.*`（仅用公开接口）、`bookfriend.local.*`（仅公开类型/错误）以及 §4.1 声明的 5 个第三方包；**禁止修改 `src/bookfriend/harness/**`**，因此 `harness/` 零新增依赖、零代码改动、无需触碰 `harness/standards.py`（所有记忆域数字在 `novel_app/memory/constants.py` 集中登记，符合根 `AGENTS.md`“数字须登记在 standards 或域模块”规则）。
- `local` 层只允许在 `src/bookfriend/local/errors.py` 的 `ERROR_CATALOG` 增加通用错误码键（键名与文案**不得出现 `novel` 字样**）以及同步 `tests/test_local_errors_parity.py` 的字面量期望目录。
- `novel_app/memory/` 内的代码**允许写简短注释和 docstring**（`harness/` 禁注释规则仅限 `harness/`），但禁止冗长注释和死代码注释。

### 3.2 新增文件清单（18 个文件，全部在 `src/bookfriend/novel_app/memory/`）

| 文件 | 职责（单一内聚） | 负责包 |
|---|---|---|
| `__init__.py` | 仅导出 `build_memory_components` 与 `__all__` | P1.5 |
| `constants.py` | 所有域常量、默认值、上限、错误文案常量、prompt 版本、模型默认路径 | P1.1 |
| `config.py` | `MemorySettings` dataclass、`from_env` 环境变量加载与 fail-fast 校验 | P1.1 |
| `db.py` | PG DSN 组装、`psycopg` 连接/事务上下文管理器、`ensure_schema` 幂等 DDL、`schema_version` 校验 | P1.1 |
| `repo.py` | 数据类（`DialogueMessage`/`WikiPage`/`WikiRevision`/`CandidateHit`）、`MemoryRepo` Protocol（接口契约）、`MemoryServiceError` 异常族全部类、`InMemoryMemoryRepo`（纯内存参考实现，供单测） | P1.1 |
| `ingest.py` | `ConversationProjector`：按游标从会话 JSONL 增量对账写入 `memory_conversations` 并推进游标、`data_version` 维护 | P1.1 |
| `pg_repo.py` | `PgMemoryRepo(MemoryRepo)`：真实 `psycopg` SQL 实现（含事务内 wiki 写入+翻 0/1、pgvector KNN、未向量行查询与写回） | P1.2 |
| `wiki_store.py` | `WikiStore` 领域门面：候选页预筛、目录文本渲染、显式 `save_memory` upsert（`explicit` 保护） | P1.2 |
| `prompts.py` | 常量 `B_MEMORY_SYSTEM_PROMPT`（逐字对齐讨论记录 §2.6（3））与 `render_batch_user_prompt(...)` | P1.3 |
| `validation.py` | `validate_batch_output(raw_text, *, current_book_id, allowed_update_targets, summary_max_chars, body_max_chars, title_max_chars)` 严格纯函数校验（`MemoryOperationInput` 定义在 `repo.py`） | P1.3 |
| `extractor.py` | `ExtractOutcome` / `MemoryExtractError`、组批（同 `book_id` + 完整闭合回合）、`MemoryExtractor`（照 `LlmSummarizer` 公开范式调 LLM） | P1.3 |
| `worker.py` | `MemoryWorker`：单后台守护线程、任务队列（抽取/向量补齐/手动触发）、冷却防烧钱保护、`status_snapshot()` | P1.3 |
| `onnx_models.py` | `OnnxEmbedder`（`ritrieve` 1792 维封装）与 `OnnxReranker`（pair 打分封装），内部锁保护分词器与 session 调用 | P1.4 |
| `retrieval.py` | `Bm25Index`（`jieba` + `rank_bm25` 内存索引与版本一致重建）与 `HybridSearchEngine`（向量+BM25+RRF+rerank） | P1.4 |
| `tools.py` | 3 个 `ToolDefinition`：`read_wiki_page`、`save_memory`、`search_conversation` | P1.5 |
| `context.py` | `build_wiki_index_prompt_context(...)` 返回 `PromptContext`（`channel="wiki-index"`） | P1.5 |
| `http.py` | `create_memory_router(box: MemoryRuntimeBox) -> APIRouter`（`/api/memory/...`；业务异常类全部从 `repo.py` 导入，不在此重复定义） | P1.5 |
| `lifecycle.py` | `MemoryFeatureLifecycle`（`FeatureLifecycle`：`attach(runtime)` 启动 PG 自检/对账/worker，`close()` 停线程关资源）；`build_memory_components(...)` 组合入口也放本文件并由 `__init__.py` 导出（避免循环 import） | P1.5 |

**文件归属硬规则**：上表“负责包”一列即该文件在 P1.1～P1.5 中的**唯一允许写入者**。后续任务包若需要调用前序包的接口，**只能按 Spec 已定义签名调用**；确需给前序文件加辅助内部函数时，必须在自己包内新建辅助模块（已在各包白名单列出）或向 Lead 申请扩大本包白名单，**严禁越界改别人的包文件**。

### 3.3 Codex 允许改动的现有文件（仅限对应包授权的条目）

1. `src/bookfriend/novel_app/feature.py`（**仅 P1.5**）：在 `build_novel_feature(settings)` 中把记忆 `DomainPack`、`create_memory_router` 生成的 router、`MemoryFeatureLifecycle` 加入 `LocalFeature` 的 `domains`、`routers`、`lifecycle`（`body_limit_overrides` 原样保留；复用已创建的 `library` 实例解析书名，不另建 `NovelLibrary`）。
2. `src/bookfriend/novel_app/policy.py`（**仅 P1.5**）：`NOVEL_TOOL_NAMES` 元组追加 `"read_wiki_page"`、`"save_memory"`、`"search_conversation"` 三个字符串，其余逻辑不动。
3. **（P1.5 不改任何其他现有文件）**：`src/bookfriend/local/errors.py` 与 `tests/test_local_errors_parity.py` 中的 §12 五个错误码，由 **Lead 在 M0 预先统一登记**，Codex 任何任务包均**禁止修改**这两个文件。

**Lead 专属文件（Codex 一律禁止修改）**：`pyproject.toml`、`.env`、`.env.example`、`.github/workflows/python-ci.yml`、根 `AGENTS.md`、`docs/**`、`tools/**`、`docs/project/**`、`tests/acceptance/**`、`tests_pg/**`。
**Codex 绝对禁止**：`.env`、`data/` 目录、`.workbuddy/**`、`src/bookfriend/harness/**`、`src/bookfriend/novel/**`、`src/bookfriend/novel_app/domain.py`、`frontend/**`、任何验收测试文件（只许运行，不许改一个字）；禁止一切 git 写命令（`add`/`commit`/`push`/`reset`/`checkout`/`restore`/`clean`/`stash`）；禁止连接 `bookfriend_memory` 生产库做任何手动 `DROP`/`TRUNCATE`（PG 集成测试一律用 `tests_pg/` 下 Lead 提供的隔离测试库夹具）。

---

## 4. 依赖声明与数字登记

### 4.1 允许的 5 个第三方依赖（由 Lead 在 M0 写入 `pyproject.toml` 并安装）

Codex 执行任何任务包前，Lead 已完成 `pyproject.toml` 修改并在 `.venv` 中执行 `.venv/Scripts/python.exe -m pip install -e ".[dev]"`。Codex 在任务包内**禁止 pip install 任何新包**，若 import 失败必须如实报告并停止，不得自行安装。

| 依赖 | 版本约束（写入 `pyproject.toml`） | 用途 |
|---|---|---|
| `psycopg[binary]` | `>=3.2,<4` | PG 驱动（v3，自带预编译 libpq wheel，Windows/Linux Python 3.10–3.13 均可用） |
| `onnxruntime` | `>=1.20,<2` | 本地 ONNX int8 CPU 推理（`CPUExecutionProvider`） |
| `tokenizers` | `>=0.20,<1` | 读取模型目录 `tokenizer.json` 做分词、`encode_batch` pair 编码与 padding（纯 Rust wheel，不带 torch） |
| `jieba` | `>=0.42,<1` | BM25 中文分词 |
| `rank_bm25` | `>=0.2.2,<1` | `BM25Okapi` 关键词打分 |

**CI 说明（Lead 负责，Codex 不写）**：CI 的 `pip install -e ".[dev]"` 会自动安装上述 5 个包，纯 wheel 安装快。`.github/workflows/python-ci.yml` 新增 `postgres-integration` job（`ubuntu-latest` + `services: postgres` 使用镜像 `pgvector/pgvector:pg17`，环境变量配置测试库密码），在该 job 内额外运行 `pytest tests_pg -q` 执行真实 PG 集成测试。默认 `backend` / `backend-windows` 跑的 `pytest` 不触碰任何真实 PG 或真实 ONNX 模型文件（见 §13），因此**全 CI 零 skip**。

### 4.2 `constants.py` 常量登记表（全部数字在此登记，代码内禁止裸魔数）

所有值为本表规定的确定字面量；除注明可配置的环境变量外，不得在别处写不同数字：

| 常量名 | 值 | 说明 |
|---|---|---|
| `MEMORY_SCHEMA_VERSION` | `1` | PG `memory_meta` 中 `schema_version` 值 |
| `MEMORY_DEFAULT_PG_HOST` | `"127.0.0.1"` | 环境变量未配时的默认 PG host |
| `MEMORY_DEFAULT_PG_PORT` | `5432` | 默认 PG 端口 |
| `MEMORY_DEFAULT_PG_DB` | `"bookfriend_memory"` | 默认数据库名 |
| `MEMORY_DEFAULT_PG_USER` | `"postgres"` | 默认 PG 用户 |
| `MEMORY_PG_CONNECT_TIMEOUT_S` | `5` | `psycopg.connect` 连接超时秒数（int） |
| `MEMORY_PG_STATEMENT_TIMEOUT_MS` | `15000` | PG 连接 `options` 中 `-c statement_timeout=15000`，防止坏查询无限挂死 |
| `MEMORY_DEFAULT_TURN_THRESHOLD` | `10` | 未处理闭合回合达 10 触发 B（env 可覆盖） |
| `MEMORY_DEFAULT_ENABLED` | `True` | 默认开启记忆 feature（env `BOOKFRIEND_MEMORY_ENABLED` 可覆盖） |
| `B_BATCH_MAX_MESSAGES` | `80` | 单批送入 B 的最大消息条数（含作上下文一并翻 1 的 progress 条） |
| `B_BATCH_USER_PROMPT_MAX_CHARS` | `48000` | 组批后 `<dialogue_batch>` 内对话文本总字符硬上限（超出则按完整回合往前收小批次，绝不截断半句硬塞） |
| `B_SINGLE_MESSAGE_PROMPT_CHARS` | `6000` | 单条对话送入 B prompt 时的展示字符上限（入库原文永不截断） |
| `B_RETIRE_REASON_MAX_CHARS` | `300` | `retire` 操作 `reason` 最大字符数 |
| `B_MIN_CANDIDATE_FILL` | `3` | 候选页关键词零/少命中时的最小保底补足页数 |
| `MEMORY_INGEST_INTERVAL_S` | `5.0` | 后台自动从 JSONL 增量对账的时间间隔秒数（`float`） |
| `SAVE_MEMORY_AUTO_TITLE_CHARS` | `24` | `save_memory` 未传 `title` 时自动截取 `content` 前多少字符作标题 |
| `B_MAX_CANDIDATE_PAGES` | `12` | 预筛候选 wiki 页最大数量 |
| `B_CANDIDATE_FULL_MAX_CHARS` | `24000` | `<candidate_pages_full>` 中候选页正文总字符硬上限 |
| `B_SUMMARY_MAX_CHARS` | `120` | wiki `summary` 最大字符数（传给校验器） |
| `B_BODY_MAX_CHARS` | `6000` | wiki `body_markdown` 最大字符数 |
| `B_TITLE_MAX_CHARS` | `40` | wiki `title` 最大字符数 |
| `B_LLM_MAX_TOKENS` | `32768` | B 调用 `GenerateOptions.max_tokens`（需覆盖推理模型 reasoning + JSON 正文；4096 在真实 hy4-flash 54 消息批次上 reasoning 耗尽导致 `finish=length` 空正文） |
| `B_LLM_TIMEOUT_BUDGET_S` | `120.0` | B 单次 LLM 调用总时间预算秒数（`float`） |
| `B_MAX_ATTEMPTS_PER_RUN` | `2` | 单批次在一次执行周期内的最大尝试次数（首次 + 带修正提示的 1 次重试） |
| `B_FAILURE_COOLDOWN_S` | `300.0` | 同一批次达到最大尝试仍失败后，进入冷却期秒数（冷却期间不再自动重试该批，仅手动触发可清冷却重试，且落库 `last_error` 供状态接口查询） |
| `B_REQUEST_TIMEOUT_S` | `60.0` | `GenerateOptions.request_timeout_s` |
| `B_STREAM_IDLE_TIMEOUT_S` | `30.0` | `GenerateOptions.stream_idle_timeout_s` |
| `MEMORY_PROMPT_VERSION` | `"memory-b-v0.1"` | 写入 prompt 常量注释或 `memory_runs` 记录用版本标识（本表定字符串） |
| `WIKI_INDEX_MAX_USER_ITEMS` | `20` | 目录中 `user` 组最大条数 |
| `WIKI_INDEX_MAX_BOOK_ITEMS` | `30` | 目录中 `book` 组最大条数 |
| `WIKI_INDEX_MAX_CHARS` | `6000` | 目录快照最大总字符数（超限时优先截断尾部条目并在末尾加一行说明省略了 N 页，不截断单行 XML 标签） |
| `EMBEDDING_DIM` | `1792` | `ritrieve-zh-v1-onnx-int8` 实测输出维度，DDL `vector(1792)` 与此一致 |
| `EMBEDDING_MAX_TOKENS` | `512` | 向量输入 token 截断长度 |
| `EMBEDDING_BATCH_SIZE` | `16` | 单次批量算向量的行数上限 |
| `EMBEDDING_POLL_INTERVAL_S` | `2.0` | worker 检查待算向量行的空闲轮询间隔秒数（队列有信号时立即唤醒，不傻等） |
| `RERANK_MAX_TOKENS` | `512` | 重排 pair 编码最大 token 数 |
| `RERANK_BATCH_SIZE` | `16` | 单次重排 `session.run` 的最大 pair 数（30 个候选分两批跑，防内存峰值） |
| `RAG_VECTOR_TOP_K` | `20` | 向量通道召回 Top K |
| `RAG_BM25_TOP_K` | `20` | BM25 通道召回 Top K |
| `RAG_BM25_MIN_SCORE` | `0.0` | BM25 分数必须 `> 0.0` 才进入召回（`<= 0` 剔除） |
| `RAG_RRF_K` | `60` | RRF 常数 k（`1 / (k + rank)`） |
| `RAG_RERANK_TOP_N` | `30` | 进入重排的候选条数上限 |
| `RAG_FINAL_LIMIT_DEFAULT` | `5` | `search_conversation` 默认返回条数 |
| `RAG_FINAL_LIMIT_MAX` | `10` | `search_conversation` 入参 `limit` 上限 |
| `RAG_ITEM_MAX_CHARS` | `1200` | 单条返回片段最大字符数 |
| `RAG_TOOL_TIMEOUT_S` | `30.0` | `search_conversation` 工具 `timeout_s` |
| `MEMORY_HTTP_LIST_DEFAULT_LIMIT` | `50` | HTTP 列表接口默认分页条数 |
| `MEMORY_HTTP_LIST_MAX_LIMIT` | `200` | HTTP 列表接口最大分页条数 |
| `EMBEDDING_MODEL_DIR_DEFAULT` | `r"D:\Models\onnx-int8\ritrieve-zh-v1-onnx-int8"` | 默认向量模型目录（`BOOKFRIEND_MEMORY_EMBEDDING_MODEL_DIR` 可覆盖） |
| `RERANK_MODEL_DIR_DEFAULT` | `r"D:\Models\onnx-int8\bge-reranker-v2-m3-onnx-int8"` | 默认重排模型目录（`BOOKFRIEND_MEMORY_RERANK_MODEL_DIR` 可覆盖） |

---

## 5. PostgreSQL 存储契约（`db.py`）

### 5.1 连接与事务

- 使用 `psycopg` v3（`import psycopg`），连接参数显式使用 `psycopg.conninfo.make_conninfo(...)` 组装（host、port、dbname、user、password、`connect_timeout=MEMORY_PG_CONNECT_TIMEOUT_S`、`options=f"-c statement_timeout={MEMORY_PG_STATEMENT_TIMEOUT_MS}"`），**禁止用 f-string 把密码拼进 SQL 语句**（DSN 只用于 `psycopg.connect` 函数参数）。
- 日志与异常消息中**禁止输出 DSN 原文或 password**：记录连接失败时只记 `host`、`port`、`dbname`、异常类名，不记含密码的连接串。
- 连接上下文管理器 `db_connection(settings)`：每次获取新短连接（`with psycopg.connect(conninfo) as conn:`），默认 `autocommit=False`；`with db_transaction(settings) as conn:` 内部用 `with conn.transaction():` 包裹，**块内抛任何异常则整个事务回滚并向上抛出原异常，严禁 `try: ... except Exception: conn.rollback(); return None` 吞掉**。
- 行转换：`conn.row_factory` 使用 `psycopg.rows.dict_row`（`from psycopg.rows import dict_row`），仓储方法统一把返回 dict 映射为 `repo.py` 中的 dataclass，禁止把裸 dict 直接透出仓储层。
- **异常类层级（全部定义在 `repo.py`，由 P1.1 一次写全，其他模块一律从 `repo.py` import）**：统一基类 `MemoryServiceError(Exception)`（类属性 `code = "MEMORY_UNAVAILABLE"`、`default_message = "记忆服务暂不可用，请稍后重试"`，构造函数 `def __init__(self, message: str | None = None)` 设 `self.message = message or self.default_message` 并 `super().__init__(self.message)`）。子类：`MemoryRepoConflictError(MemoryServiceError)`（`code="MEMORY_CONFLICT"`）；`MemoryRepoProtectedError(MemoryRepoConflictError)`（`code="MEMORY_CONFLICT"`）；`MemoryPageNotFoundError(MemoryServiceError)`（`code="MEMORY_PAGE_NOT_FOUND"`）；`MemoryInvalidInputError(MemoryServiceError)`（`code="MEMORY_INVALID_INPUT"`）；`MemoryConfigError(MemoryServiceError)`（`code="MEMORY_CONFIG_INVALID"`）；`MemoryValidationError(MemoryServiceError)`（额外设 `self.reasons: list[str]`，构造函数 `def __init__(self, reasons: list[str])`，`super().__init__("；".join(reasons))`，`code="MEMORY_VALIDATION_FAILED"` 仅作后台重试分类）。
- `ensure_schema(conn)`：在**单个事务**中执行 `CREATE TABLE IF NOT EXISTS ...` 与 `CREATE INDEX IF NOT EXISTS ...`（全部幂等），随后读取 `memory_meta` 中 `key='schema_version'`：
  - 不存在则插入 `value=str(MEMORY_SCHEMA_VERSION)`；
  - 已存在且不等于 `str(MEMORY_SCHEMA_VERSION)`：抛 `MemoryConfigError("记忆库结构版本不受支持")`，**禁止自动删表重建**。
- `CREATE EXTENSION IF NOT EXISTS vector`：在 `ensure_schema` 开头执行（需要数据库属主或 superuser 权限，`postgres` 本机执行满足；若权限不足抛 PG 权限错误并向上传播，不静默跳过向量列）。

### 5.2 完整 DDL（表名统一在 `public` 下，带 `memory_` 前缀）

```sql
CREATE TABLE IF NOT EXISTS memory_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_conversations (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    seq BIGINT NOT NULL,
    book_id TEXT,
    turn_index BIGINT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    kind TEXT NOT NULL CHECK (kind IN ('user', 'reply', 'progress')),
    content TEXT NOT NULL,
    created_at_ms BIGINT NOT NULL,
    memory_processed SMALLINT NOT NULL DEFAULT 0
        CHECK (memory_processed IN (0, 1)),
    embedding vector(1792),
    UNIQUE (session_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_memory_conv_unprocessed
    ON memory_conversations (book_id, turn_index, id)
    WHERE memory_processed = 0;

CREATE INDEX IF NOT EXISTS idx_memory_conv_embed_pending
    ON memory_conversations (id)
    WHERE embedding IS NULL;

CREATE INDEX IF NOT EXISTS idx_memory_conv_book_created
    ON memory_conversations (book_id, created_at_ms DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_memory_conv_embedding_hnsw
    ON memory_conversations USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 200);

CREATE TABLE IF NOT EXISTS memory_wiki_pages (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL CHECK (scope IN ('user', 'book')),
    book_id TEXT,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    body_markdown TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'auto' CHECK (origin IN ('auto', 'explicit')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at_ms BIGINT NOT NULL,
    updated_at_ms BIGINT NOT NULL,
    CONSTRAINT memory_wiki_scope_book_check CHECK (
        (scope = 'user' AND book_id IS NULL)
        OR (scope = 'book' AND book_id IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_memory_wiki_active_scope
    ON memory_wiki_pages (scope, book_id, updated_at_ms DESC, id ASC)
    WHERE status = 'active';

CREATE TABLE IF NOT EXISTS memory_wiki_revisions (
    id BIGSERIAL PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES memory_wiki_pages(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('create', 'update', 'retire')),
    actor TEXT NOT NULL CHECK (actor IN ('b_auto', 'explicit_tool')),
    snapshot_title TEXT NOT NULL,
    snapshot_summary TEXT NOT NULL,
    snapshot_body TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at_ms BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memory_revisions_page
    ON memory_wiki_revisions (page_id, version DESC);

CREATE TABLE IF NOT EXISTS memory_ingest_cursors (
    session_id TEXT PRIMARY KEY,
    last_seq BIGINT NOT NULL DEFAULT -1,
    book_id TEXT,
    updated_at_ms BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_batches_state (
    state_key TEXT PRIMARY KEY,
    payload JSONB NOT NULL,
    updated_at_ms BIGINT NOT NULL
);
```

说明：
- `memory_batches_state` 存后台 worker 的跨批次冷却状态（例如 key = `"cooldown"`，payload = `{"until_ms": 1234567890000, "last_error": "..."}`）。冷却持久化在 PG 中，**重启后不会忘记冷却时间而立即无限重试烧钱**；手动触发 `POST /api/memory/extract` 时清除冷却并重试。
- `vector(1792)` 字面量在 DDL 中由 `constants.py` 的 `EMBEDDING_DIM` 用 f-string 注入模板生成（因为维度常量是代码可信常量而非用户输入，且这是 DDL 内唯一允许参数化替代字符串拼接的例外，注释标明已对应 `EMBEDDING_DIM`）。
- `pgvector` 写入方式：`conn.execute("UPDATE memory_conversations SET embedding = %s::vector WHERE id = %s", (vector_str, row_id))`，其中 `vector_str = "[" + ",".join(f"{float(v):.7f}" for v in vec) + "]"`；读取向量检索用 `%s::vector <=> %s::vector`（查询向量字符串复用同一参数两次或构造一次字符串传两个参数位 `%s::vector`），排序距离用 `ASC`（余弦距离越小越近），返回相似度时取 `(1 - (embedding <=> %s::vector))::float8 AS similarity`。已验证该 SQL 在 pgvector 0.8.2 正常执行，**无需 `register_vector` 或第三方 `pgvector` Python 包**。
- 带 `book_id` 过滤的向量查询：在同一事务/会话中执行 `SET LOCAL hnsw.iterative_scan = strict_order`（pgvector 0.8.x 官方参数，用于解决带 `WHERE book_id = ...` 过滤时 HNSW 索引扫描因提前终止导致召回不足 `LIMIT` 的问题；`SET LOCAL` 只在当前事务有效，不污染连接全局设置）。`InMemoryMemoryRepo` 与 PG 实现对外返回的向量命中顺序一致：相似度降序、`id ASC` 决胜。

---

## 6. 数据类与仓储接口（`repo.py`、`pg_repo.py`、`wiki_store.py`）

### 6.1 数据类（`repo.py`，全部 `@dataclass(frozen=True)`）

- `DialogueMessage`：
  - `id: int`（PG 自增主键；内存实现从 1 自增）
  - `session_id: str`
  - `seq: int`
  - `book_id: str | None`
  - `turn_index: int`（对账时计算的会话内单调递增回合序号，从 1 开始；由 `turn/start` 事件递增计数，未进入 `turn/start` 前的孤立消息归入当前回合序号）
  - `role: str`（`"user"` / `"assistant"`）
  - `kind: str`（`"user"` / `"reply"` / `"progress"`）
  - `content: str`
  - `created_at_ms: int`
  - `memory_processed: int`（`0` 或 `1`）
- `WikiPage`：
  - `id: str`、`scope: str`（`"user"` / `"book"`）、`book_id: str | None`、`title: str`、`summary: str`、`body_markdown: str`、`origin: str`（`"auto"` / `"explicit"`）、`status: str`（`"active"` / `"retired"`）、`version: int`、`created_at_ms: int`、`updated_at_ms: int`
- `WikiRevision`：`page_id: str, version: int, action: str, actor: str, snapshot_title: str, snapshot_summary: str, snapshot_body: str, reason: str, created_at_ms: int`
- `ConversationHit`（第三层召回候选与最终结果载体）：
  - `message: DialogueMessage`、`similarity: float | None = None`（向量余弦相似度）、`bm25_score: float | None = None`、`rrf_score: float = 0.0`、`rerank_score: float | None = None`

### 6.2 `MemoryRepo` Protocol 方法清单（`pg_repo.py` 必须逐一实现，`InMemoryMemoryRepo` 语义一致）

所有时间参数若省略，由调用方显式传入 `now_ms: int`（**存储层内部禁止散落调用 `time.time()`**，便于测试确定性）：

1. **对账与游标**
   - `get_ingest_cursor(session_id: str) -> int`：返回 `last_seq`（**无记录返回 `-1`**；真实 JSONL 事件 `seq` 从 `0` 开始，必须用 `seq > cursor_seq` 过滤未消费事件，严禁用 `0` 作初始值漏掉 `seq=0`）。
   - `insert_messages_and_advance_cursor(*, session_id: str, book_id: str | None, rows: list[DialogueMessageInput], next_last_seq: int, now_ms: int) -> int`：
     - `DialogueMessageInput` 为不含自增 `id` 和 `memory_processed` 的同字段 dataclass（在 `repo.py` 定义）；
     - 在**单个事务**内：对每行执行 `INSERT INTO memory_conversations (...) VALUES (...) ON CONFLICT (session_id, seq) DO NOTHING`；若实际插入了 ≥1 行，原子递增 `memory_meta` 中 `key='corpus_version'`（不存在则先插入 `'0'` 再递增，保证单调递增整数）；`UPSERT memory_ingest_cursors` 更新 `last_seq = GREATEST(COALESCE(memory_ingest_cursors.last_seq, -1), %s)`（游标**绝不倒退**）。
     - 返回本次实际新插入的行数。
   - `get_corpus_version() -> int`：读 `memory_meta` 的 `corpus_version`（无记录返回 `0`）。

2. **B 组批读取与原子提交**
   - `count_unprocessed_closed_turns() -> dict[str | None, int]`：按 `book_id` 分组统计**闭合回合**中 `memory_processed = 0` 且 `kind IN ('user', 'reply')` 消息所属的**不同 `(session_id, turn_index)` 回合个数**（闭合回合定义：该 `(session_id, turn_index)` 下已存在 `kind IN ('user','reply')` 且位于该回合末尾的消息——为简化且严格对齐 `turn/end` 边界，**`ingest.py` 只写入在 JSONL 里已出现对应 `turn/end` 的回合，或对当前未闭合回合暂不落库、等 `turn/end` 到了再落**！）。
     - **选定规则（简单严格，消除“半回合落库”复杂性）**：`ConversationProjector` 在内存缓冲当前 JSONL 文件末尾**最后一个尚未看到 `turn/end` 的回合**的消息，**只把已经闭合（见过 `turn/end`）的回合的消息写入 PG**（含游标 `last_seq` 记录到已落库的最后事件 `seq`）。这样 PG `memory_conversations` 里每一行天然都属于已闭合回合，`count_unprocessed_closed_turns` 直接就是 `COUNT(DISTINCT (session_id, turn_index)) WHERE memory_processed = 0 AND kind IN ('user', 'reply')`（按 `book_id` 分组）！零缓冲歧义，重启重读未闭合尾部几行代价极小且幂等。
   - `fetch_unprocessed_batch(*, book_id: str | None, max_messages: int, max_dialogue_chars: int, context_per_message_chars: int) -> list[DialogueMessage]`：
     - 取该 `book_id`（`NULL` 用 `book_id IS NULL` 匹配）下 `memory_processed = 0` 的消息，按 `(turn_index ASC, session_id ASC, seq ASC)` 排序；
     - **必须按完整 `(session_id, turn_index)` 回合成组切分**：贪心把连续回合整组加入批次，只要加入下一个完整回合后会超过 `max_messages` 条数或各消息正文加在一起超过 `max_dialogue_chars` 字符，就停止加入下一回合（第一个回合本身即使超大也单独成一批，避免死锁，但单条文本在渲染给 prompt 时按 `context_per_message_chars`（常量 `B_SINGLE_MESSAGE_PROMPT_CHARS = 6000`，加入 `constants.py`）截断展示并注明“原话过长，此处为前段”——**注意：入库 `content` 始终是完整原文，截断仅发生在 prompt 展示**）。
     - 批次内：所有 `kind IN ('user','reply')` 的消息为提取对象；夹在批次同回合中的 `kind='progress'` 消息**也一并包含在返回列表里**（由 extractor 打 `[过程播报]` 标签作上下文，提交时一并翻 `1`）。返回列表即为**提交时要翻成 `1` 的精确消息集合**。
   - `apply_extraction_result(*, operations: list[MemoryOperationInput], expected_versions: dict[str, int], message_ids_to_mark: list[int], prompt_version: str, now_ms: int) -> list[WikiPage]`：
     - `MemoryOperationInput`（在 `validation.py` 定义并在 `repo.py` TYPE_CHECKING 引用或直接定义在 `repo.py` 避免循环依赖——**统一定义在 `repo.py`**：`MemoryOperationInput(action: str, scope: str, book_id: str | None, target_page_id: str | None, title: str | None, summary: str | None, body_markdown: str | None, reason: str | None)`）；
     - **必须在单个 PG 事务（`conn.transaction()`）内顺序执行以下校验与写入，任何一步失败全部回滚**：
       a) 锁定检查：对每个 `target_page_id` 非空的 `update`/`retire` 操作，`SELECT ... FROM memory_wiki_pages WHERE id = %s FOR UPDATE` 读取当前行；若不存在或 `status != 'active'`，抛 `MemoryRepoConflictError`；若 `origin == 'explicit'`，抛 `MemoryRepoProtectedError`；若 `version != expected_versions[target_page_id]`，抛 `MemoryRepoConflictError`（乐观锁版本不符）；
       b) `create`：生成新 `page_id`（`uuid.uuid4().hex`），`INSERT`（`origin='auto'`, `status='active'`, `version=1`），插入一条 `memory_wiki_revisions`（`version=1, action='create', actor='b_auto', snapshot_*` 为新正文）；
       c) `update`：`UPDATE memory_wiki_pages SET title=%s, summary=%s, body_markdown=%s, version=version+1, updated_at_ms=%s WHERE id=%s`（`scope` 与 `book_id` **不允许在 update 中改变**——`validation.py` 已校验传入 `scope`/`book_id` 与目标页一致；若不一致抛 `MemoryRepoConflictError`），`memory_wiki_revisions` 记录 `version+1, action='update'` 的新正文快照；
       d) `retire`：`UPDATE memory_wiki_pages SET status='retired', version=version+1, updated_at_ms=%s WHERE id=%s`，`memory_wiki_revisions` 记录当前正文快照与 `reason`（软废止，不物理 `DELETE`，修订历史外键 `ON DELETE RESTRICT` 保证历史可追溯）；
       e) 消息标记翻转：**仅当 `message_ids_to_mark` 非空时**执行 `UPDATE memory_conversations SET memory_processed = 1 WHERE id = ANY(%s) AND memory_processed = 0`，并断言受影响行数（或本就已是 1 的差集）不出现异常——若 `len(message_ids_to_mark) > 0` 时因 id 不存在导致实际存在行数与传入去重后 id 数不符，抛 `MemoryRepoConflictError` 回滚整个事务（绝不出现 wiki 写了但消息没标、或消息标了但 wiki 没写）；
       f) 清理该批次已消除的冷却记录（`DELETE FROM memory_batches_state WHERE state_key = 'cooldown'`）。
   - 预筛候选页辅助查询：
     - `list_active_pages(*, scope: str, book_id: str | None) -> list[WikiPage]`：`status='active'`，`scope='user'` 时匹配 `book_id IS NULL`，`scope='book'` 时按传入 `book_id` 匹配；排序 `updated_at_ms DESC, id ASC`。
     - `list_pages_for_index(*, current_book_id: str | None, max_user: int, max_book: int) -> tuple[list[WikiPage], list[WikiPage]]`：返回 `(user 组列表, book 组列表)`；`current_book_id` 为 `None` 时 `book` 组为空列表。
     - `get_page(page_id: str, *, current_book_id: str | None) -> WikiPage`：读取指定页；**跨书越权防护**：若该页 `status != 'active'`，抛 `MemoryPageNotFoundError`；若 `page.scope == 'book'` 且 `page.book_id != current_book_id`（当前会话未绑书或与页的书不一致），同样抛 `MemoryPageNotFoundError`（A 不能读别的书的 `book` 页，工具返回“该记忆页不存在或不属于当前书籍作用域”）。

3. **显式工具写入（`save_memory` 与 upsert）**
   - `explicit_upsert(*, scope: str, book_id: str | None, target_page_id: str | None, title: str, summary: str, body_markdown: str, now_ms: int) -> tuple[WikiPage, bool]`：返回 `(页对象, 是否本次新建 created)`（新建返回 `True`，更新已有同名页或指定页返回 `False`）：
     - 单事务内：若 `target_page_id` 非空，按 `SELECT ... FOR UPDATE` 找到页（不存在或已废止抛 `MemoryPageNotFoundError`；`scope`/`book_id` 不一致抛 `MemoryRepoConflictError`），执行 `UPDATE ... SET title, summary, body_markdown, origin='explicit', version=version+1, updated_at_ms`（**无论原来是 `auto` 还是 `explicit`，被用户显式记忆工具写过都升级为 `origin='explicit'`**），写 `memory_wiki_revisions`（`actor='explicit_tool', action='update'`），返回 `(page, False)`；
     - 若 `target_page_id` 为空：新建页，`origin='explicit'`，`version=1`，写 revision（`action='create'`）。新建前按 `(scope, book_id, title)` 检查是否已有同名 `status='active'` 页：若有则**自动转为对该同名页执行上述 update**（合并覆盖内容并升级 `explicit`，避免目录里出现一堆同名重复页）；此规则与 B 的候选预筛互不冲突。

4. **第三层向量与 BM25 语料读取**
   - `fetch_pending_embeddings(*, limit: int) -> list[tuple[int, str]]`：`WHERE embedding IS NULL AND kind IN ('user', 'reply') ORDER BY id ASC LIMIT %s`，返回 `(id, content)`。
   - `save_embeddings(*, items: list[tuple[int, list[float]]]) -> int`：单事务内逐行 `UPDATE memory_conversations SET embedding = %s::vector WHERE id = %s AND embedding IS NULL`（带 `AND embedding IS NULL` 幂等防覆盖并发结果），返回更新行数；每个向量长度必须等于 `EMBEDDING_DIM`，不符直接抛 `ValueError` 不写库。
   - `search_vector_conversations(*, query_vector: list[float], book_id_filter: str | None, restrict_to_book: bool, limit: int) -> list[tuple[DialogueMessage, float]]`：在单事务内先 `SET LOCAL hnsw.iterative_scan = strict_order`，再执行 `WHERE embedding IS NOT NULL AND kind IN ('user', 'reply')` +（`restrict_to_book=True` 时附加 `AND (book_id = %s OR (%s::text IS NULL AND book_id IS NULL))` 条件——若 `restrict_to_book=True` 但当前会话 `book_id` 为 `None`，只匹配 `book_id IS NULL` 的行）+ `ORDER BY embedding <=> %s::vector ASC, id ASC LIMIT %s`，返回 `(DialogueMessage, similarity)`。
   - `fetch_bm25_corpus() -> list[tuple[int, str | None, str]]`：返回全库 `kind IN ('user', 'reply')` 所有行的 `(id, book_id, content)`（不带 `ORDER` 依赖，Python 侧按 `id` 排序稳定分词）；配合 `get_corpus_version()` 供 `Bm25Index` 重建校验。
   - `get_conversations_by_ids(ids: list[int]) -> list[DialogueMessage]`：按主键批量查询 `DialogueMessage`（不存在的 id 跳过），返回列表按传入 `ids` 中首次出现的顺序排列（便于上层按 RRF 候选顺序对应组装）；`ids` 为空返回 `[]`。

5. **HTTP 可观测只读方法**
   - `list_wiki_pages(*, scope: str | None, status: str | None, limit: int, offset: int) -> tuple[list[WikiPage], int]`：返回 `(页列表, 总数)`。
   - `list_recent_revisions(*, page_id: str | None, limit: int) -> list[WikiRevision]`。
   - `stats_snapshot() -> dict[str, int]`：返回 `{"total_conversations": ..., "unprocessed_messages": ..., "unembedded_messages": ..., "active_wiki_pages": ..., "user_wiki_pages": ..., "book_wiki_pages": ..., "explicit_wiki_pages": ...}` 精确计数（SQL `COUNT(*)` 实查，不靠内存估算）；其中 `unembedded_messages` 只统计可向量化的 `kind IN ('user','reply') AND embedding IS NULL` 行（`progress` 行按设计永不计算向量，不能计入待向量数导致状态接口长期显示积压）。

### 6.3 `InMemoryMemoryRepo` 要求

- 完整实现 `MemoryRepo` Protocol 全部方法，纯 Python 内存 dict/list 存储，带一把 `threading.RLock` 保证线程安全；
- 严格执行与 `pg_repo.py` **完全相同的业务校验与异常抛出**（`MemoryRepoConflictError`、`MemoryRepoProtectedError`、`MemoryPageNotFoundError` 三个仓储异常类定义在 `repo.py`）；
- 向量相似度用纯 stdlib `math.sqrt` + 点积计算余弦相似度（测试用小向量手算可验证），**不许返回固定假分数**；
- `InMemoryMemoryRepo` 是**仓储接口的独立内存实现**，用于对 `ingest`、`wiki_store`、`validation`、`extractor`、`worker`、`retrieval` 业务逻辑做零外部依赖测试；PG SQL 本身的正确性由 `tests_pg/` 对 `PgMemoryRepo` 的真实 PG 测试验证（见 §13）。两者实现相同接口，属于正常依赖倒置架构，不是跳过 SQL 测试的借口。

### 6.4 `WikiStore` 门面（`wiki_store.py`）

- `select_candidate_pages(*, book_id: str | None, batch_text: str, max_pages: int, max_total_chars: int) -> list[WikiPage]`（纯 Python + 一次 `repo.list_active_pages` 调用）：
  - 候选池 = 全部活跃 `user` 页 + 当前 `book_id` 的非 `None` 时的全部活跃 `book` 页（**绝不混入其他书的 `book` 页**）；
  - 打分排序：用 `jieba.lcut` 对页 `title + " " + summary` 分词得到词集合，与 `batch_text` 的分词结果（去掉长度 `<2` 的单字虚词和停用词常量集合 `CANDIDATE_STOPWORDS`）算交集命中数；命中数相同按 `updated_at_ms DESC, id ASC`；若命中数为 0，仅取最近更新的少量活跃页补足（用于避免完全重复新建主题——规则：**先按交集命中数降序取，若候选不足 `min(max_pages, 3)`（登记常量 `B_MIN_CANDIDATE_FILL = 3`）且总活跃页很少（不超过 `max_pages`），按最近更新补足到活跃页全量或 `max_pages`**）；
  - 累加 `len(body_markdown)`，超过 `max_total_chars` 的页跳过（不截断正文塞半个页），直到选满 `max_pages`；返回最终候选列表（**只有出现在这里的页才放进 `<candidate_pages_full>`，`allowed_page_ids` 也是它们的 id 集合**，确保 B 只能 update 自己见过全文的页）。

---

## 7. 干净对话增量对账（`ingest.py`）

### 7.1 数据源与公开接口使用

- 会话 JSONL 路径通过公开接口获取：在 `lifecycle.attach(runtime)` 时，将 `runtime.persistence` 对象（或它的 `path(session_id)` 方法）与 `runtime.persistence.list_ids()` 注入 `ConversationProjector`。**统一构造函数签名**：`ConversationProjector(repo: MemoryRepo, *, list_session_ids: Callable[[], list[str]], session_file_path: Callable[[str], Path], clock_ms: Callable[[], int] | None = None)`（直接从 JSONL 第一行 header 解析 `metadata` 和 `origin`，无需额外 resolver；`clock_ms` 缺省为 `lambda: int(time.time() * 1000)`，仅用于事件缺少 int `time` 时的回退）。`last_errors() -> list[dict]` 返回最近一次 `reconcile_all()` 中失败文件的消毒错误项列表，每项固定为 `{"sessionId": str, "code": str, "message": str}`：JSON 损坏/header 非法记 `code="INGEST_CORRUPT"`，其余读/IO 失败记 `code="INGEST_FAILED"`，`message` 为不含任何绝对路径/异常原文的中文短说明；成功对账的文件不进入该列表。
- JSONL 解析用公开函数 `from bookfriend.harness.session.jsonl import parse_event_record`（或用标准 `json.loads` 逐行解析后按字段读取；**优先直接 `json.loads` 行 dict 做轻量投影**，避免构造 harness 内部事件对象开销，但字段结构以实际落盘格式为准）：
  - 首行 JSON 含 `header` 键（若首行无 `header` 则首行本身是 header dict，实测格式见 `data/sessions/*.jsonl` 第 1 行）：取 `header.get("origin")` 和 `header.get("metadata", {}).get("bookId")`。
  - **`origin == "subagent"` 的会话文件直接跳过，不读取内容、不落库、不写入游标行**（子代理会话不产生读者记忆）。
- **跨轮次 `turn_index` 单调规则（重要）**：对账必须从文件头流式扫描全部行以维持会话内连续回合编号——每遇到 `type == "turn/start"` 就 `current_turn += 1`（**即使该事件 `seq <= last_seq` 已消费，也要计数**），只有 `seq > last_seq` 的事件才产生待落库消息；**严禁因跳过旧事件把新回合的 `turn_index` 重置为 1**（否则增量对账的第二批回合会与首批 `(session_id, turn_index)` 冲突，B 组批 DISTINCT 回合数失真）。`current_turn` 初始为 `0`。
- 事件类型过滤（每条后续行 `d`，`seq = d["seq"]`，`type = d["type"]`）：
  - 遇到 `type == "turn/start"`：**若当前内存暂存回合非空且尚未闭合，先按闭合规则把暂存回合批量落库并推进游标到该回合内最后一条已扫描事件的 `seq`**，随后 `current_turn += 1`（初始 `current_turn = 0`）。
  - `type == "user/message"`：
    - 先取 `data = d.get("data") or {}`，`content` 在 `data.get("content")`（文本块列表或字符串，提取所有 `type=="text"` 的 `text` 拼接）。
    - **内部消息过滤**：构造传给 `is_internal_user_message` 的消息 dict：`{"role": "user", "content": data.get("content"), "source": data.get("source")}`，调用 `from bookfriend.harness.session.events import is_internal_user_message`；返回 `True` 则跳过。此外防御性检查 `source` 为 dict 且 `source.get("kind")` 非 `None`（真人消息实测 `source` 为 `None`）则跳过。
    - 通过过滤后：若 `content.strip()` 非空，记录为暂存消息 `DialogueMessageInput(..., role="user", kind="user", turn_index=current_turn, ...)`。
  - `type == "assistant/message"`：
    - 正文位于 `data.get("message", {}).get("content")`（**不在 `data["content"]`**）。遍历 content 块列表：收集 `b.get("type") == "text"` 的 `b.get("text", "")`，以及是否存在 `b.get("type") == "tool-call"` 的块。
    - 拼接文本 `.strip()` 为空（纯工具调用、无可见文字）→ **跳过不落库**（工具调用参数本身不入库）。
    - 有可见文本：若伴随 `tool-call` → `kind = "progress"`；否则 → `kind = "reply"`，`role = "assistant"`，`turn_index = current_turn`。
    - `created_at_ms` **取 JSONL 事件行顶层 `d.get("time")` 字段**（Lead 已实测真实文件格式：每行顶层为 `{"seq": 0, "time": 1798220879290, "type": "...", "data": {...}}`，`time` 为毫秒整数）；仅当 `type(d.get("time")) is not int` 时回退用 `clock_ms()`（构造函数注入 `clock_ms: Callable[[], int]`，默认 `lambda: int(time.time() * 1000)`）。
  - 遇到 `type == "turn/end"`：当前回合（`current_turn`）闭合 → 将本回合暂存区累积的所有 `DialogueMessageInput` 一次性提交 `repo.insert_messages_and_advance_cursor(...)`，`next_last_seq` 设为**截至该 `turn/end` 事件的 `seq`**（中间跳过的工具调用/reasoning 事件 `seq` 已被扫描越过，不会漏掉任何尚未闭合的回合消息，因为游标只在回合闭合时推进）；清空本回合缓冲。
  - **文件末尾未闭合回合（还没看到 `turn/end`）**：其消息保留在内存待下次对账，游标 `last_seq` **不推进到未闭合区**，下次对账从游标处重读这几行即可。
- 幂等与故障处理：
  - 逐行 `json.loads` 解析失败（最后一行正在写入造成的半行）→ 若已是文件最后一行且末尾无换行符 `\n`，忽略该半行不推进游标（下次重写后重读）；若**非最后一行**出现 JSON 解析失败 → 抛 `MemoryIngestError`（记入日志 `log.warning(..., exc_info=True)`，游标停在出错前，**绝不跳过坏行静默继续推进**）。
  - 单文件对账在 `try/except Exception` 包装于 worker 外层：单个会话文件读取出错只记录该会话的对账错误状态供 `/api/memory/status` 查看，不影响其他会话对账和聊天主流程（注意：这是**后台旁路隔离且状态显式可查**，不是伪装成功；失败详情在 `status` 接口的 `ingest_errors` 列表里可见，文案消毒不含绝对路径，只含 `session_id` 与错误类型）。

### 7.2 对账触发方式

- `MemoryWorker` 后台循环按固定间隔 `MEMORY_INGEST_INTERVAL_S = 5.0`（加入 `constants.py` 登记）遍历 `list_session_ids()` 执行 `reconcile_all()`（增量读取从头按行流式读取（不全文件载入内存），**照常扫描全部事件的 `turn/start` 以保持 `turn_index` 连续计数**，仅对 `seq > last_seq` 的事件投影落库（`last_seq` 初值为 `-1`，因此 `seq=0` 不会被跳过），几千行 JSONL 遍历耗时毫秒级）。
- 每次 HTTP 手动触发 `POST /api/memory/extract`（`{"trigger": "manual"}`）前先同步执行一次 `reconcile_all()`，确保刚聊完的最新回合立即落库并进入抽取判断，不等下一个 5 秒周期。

---

## 8. B 抽取、提示词与严格校验（`prompts.py`、`validation.py`、`extractor.py`、`worker.py`）

### 8.1 提示词常量与批次模板（`prompts.py`）

- `B_MEMORY_SYSTEM_PROMPT`：将 [memory-system-design.md](memory-system-design.md) **§2.6（3）代码块全文**逐字复制为模块级字符串常量 `B_MEMORY_SYSTEM_PROMPT`（保留原模板的规则正文；模板里 schema 示例中的 `<current_book_id>` 保留占位说明，运行时由 `prompts.py` 的格式化函数或后端校验兜底）。
  - 放在 B 请求 `SystemMessage` 位置，**任何动态内容（书 id、目录、候选页、对话）严禁塞进 system prompt**，保证跨批次 system 前缀字节级稳定，吃到 B 自身的模型前缀缓存。
- `render_batch_user_prompt(*, current_book_id: str | None, book_display_name: str | None, batch: list[DialogueMessage], candidate_pages: list[WikiPage], user_index_pages: list[WikiPage], book_index_pages: list[WikiPage]) -> str`：按讨论记录 **§2.6（4）模板结构**纯 Python 字符串拼接（不引入任何模板引擎）：
  - `<batch_meta>` 写入 `current_book_id`（无则写 `null`）、`book_display_name`（无则写 `null`）、`summary_max_chars`、`batch_message_count`；
  - `<existing_wiki_index>` 分 `[user 通用记忆目录]` 与 `[book 本书记忆目录]（仅属于 current_book_id）`，空时写固定说明行；
  - `<candidate_pages_full>` 列出候选页完整 `page_id / scope / book_id / origin / title / summary / body_markdown`（`origin="explicit"` 的标注 `（用户显式锁定，禁止修改）`）；为空时写固定提示；
  - `<dialogue_batch>`：每条消息渲染为 `[#{idx} | msg_id={m.id} | turn={m.turn_index}] [标签] {speaker}：{content}`，其中标签：`kind=="user"` → `[读者原话]`、`kind=="reply"` → `[正式回复]`、`kind=="progress"` → `[过程播报]`（speaker 对应 `读者` / `书友` / `书友`）；单条 `content` 超过 `B_SINGLE_MESSAGE_PROMPT_CHARS`（6000，已在 §4.2 登记）时截取前 6000 字符并加后缀 `……（本条过长，仅展示前段）`；
  - 末尾**最后一行固定**（贴近生成位置）：
    `以上是本批全部输入。请严格按照 system 中的规则输出一个 JSON 对象（schema_version=1，含 operations 数组）；本批没有值得长期保留的读者信息时，直接输出空 operations 数组。`

### 8.2 严格输出校验器（`validation.py`）

- `validate_batch_output(raw_text: str, *, current_book_id: str | None, allowed_update_targets: dict[str, WikiPage], summary_max_chars: int, body_max_chars: int, title_max_chars: int) -> list[MemoryOperationInput]`：
  - 纯函数、**零网络、零文件 IO**；输入非法时抛 `MemoryValidationError(reasons: list[str])`（异常对象携带 `reasons` 列表，供 `extractor` 组装下一轮重试修正提示）。
  - 解析规则：
    1. 先用 `json.loads(raw_text)`；若失败，尝试剥除整段 ```json ... ``` 代码围栏后再 `json.loads`；仍失败抛 `MemoryValidationError(["输出不是合法 JSON"])`。**不拼接半截 JSON、不用正则硬抠字段**。
    2. 根对象必须是 `dict` 且 `obj.get("schema_version") == 1`（且 `type(obj["schema_version"]) is int`，防止 `True == 1` 通过——**注意 Python 里 `True == 1` 为真，所有布尔/整型字段都必须用 `type(x) is int` 严格判断**），`operations` 必须是 `list`。
    3. 每条 operation 必须是 `dict`，按 `action ∈ {"create", "update", "retire"}`、`scope ∈ {"user", "book"}` 逐字段严格校验：
       - `scope == "user"` 时 `book_id` 必须为 `None`；`scope == "book"` 时 `current_book_id` 必须非空且 `data["book_id"] == current_book_id`（严格字符串相等，否则记错——**B 想写别的书的 `book_id` 直接判整批非法**）。
       - `create`：`target_page_id` 必须为 `None`（或键不存在）；`title`/`summary`/`body_markdown` 均为 `str` 且 `.strip()` 非空、长度分别 `<= title_max_chars` / `summary_max_chars` / `body_max_chars`。
       - `update`：`target_page_id` 为非空字符串，**且必须存在于 `allowed_update_targets` 键中**（即本批给过全文的候选页）；该目标页 `origin == "explicit"` 时**直接记错拒绝**（双保险：提示词禁改 + 后端硬拒绝）；`scope`/`book_id` 必须与 `allowed_update_targets[target_page_id]` 中的值完全一致（不允许借 update 把 `book` 页改成 `user` 页或换书）；`title`/`summary`/`body_markdown` 长度与必填同 `create`。
       - `retire`：`target_page_id` 必须在 `allowed_update_targets` 中且非 `explicit`；`reason` 必须为非空 `str`（长度 ≤ 300，登记常量 `B_RETIRE_REASON_MAX_CHARS = 300`）；`title`/`summary`/`body_markdown` 忽略或允许缺省。
    4. **同一批次内不允许对同一个 `target_page_id` 出现两条及以上操作**（同批出现重复目标页直接判非法，要求 B 合并成一条完整 `update` 输出）。
    5. **同批次内不允许 `create` 出两条 `(scope, book_id, title)` 完全相同的页**（防重复建页）。
    6. 任意一条错误都收集进 `errors: list[str]`，最后统一抛 `MemoryValidationError(errors)`，**不允许部分通过就执行部分操作**（全有或全无，与 PG 单事务原子提交对齐）。

### 8.3 `MemoryExtractor` LLM 独立调用（`extractor.py`）

- **冷却存储读写约定（不改动 `repo.py` 接口）**：冷却记录持久化在 PG `memory_batches_state` 表（`state_key='cooldown'`，payload 含 `until_ms` 与 `last_error`）由 `extractor.py` 内部的 `PgCooldownStore(settings)` 通过 `db.py` 的 `db_transaction(settings)` 直接读写（方法 `get() -> dict | None`、`set(until_ms: int, last_error: str, now_ms: int) -> None`、`clear() -> None`），`apply_extraction_result` 成功后清除该行的 SQL 也可在 `extractor` 同事务外随后调用 `cooldown_store.clear()`——为保证“写 wiki + 翻 0/1 + 清冷却”严格同事务，规定 **`apply_extraction_result` 内部已包含 `DELETE FROM memory_batches_state WHERE state_key = 'cooldown'`**（已在 §6.2 步骤 f 写明）；extractor 在成功后仍调用一次 `self.cooldown_store.clear()`（对 PG 是幂等 DELETE，对单测注入的内存冷却对象用于清空其状态；可与事务提交后执行，或对注入对象执行）。`MemoryExtractor` 构造参数 `cooldown_store: Any = None`：默认 `None` 时创建 `PgCooldownStore(settings)` 读写 PG；单测传入内存 `InMemoryCooldownStore` 对象时完全用内存实现，不连 PG。**`self.cooldown_store` 必须是公开属性**（保存实际使用的冷却存储对象），供 `MemoryWorker.status_snapshot()` 与 P1.5 `/api/memory/status` 读取冷却状态。

- 完全照 `src/bookfriend/harness/compaction/summarizer.py` 的公开调用范式（**不 import summarizer 的私有方法，直接照其公开用法写**）：
  - 构造入参：`MemoryExtractor(repo, wiki_store, *, llm: LlmRuntime | None = None, route_plan: RoutePlan | None = None, book_title_resolver: Callable[[str], str | None] | None = None, prompt_version: str = MEMORY_PROMPT_VERSION, settings: MemorySettings, llm_runner: Callable[[str, str], str] | None = None, cooldown_store: Any = None, clock_ms: Callable[[], int] | None = None)`——`llm_runner` 为单测注入缝：非空时直接调 `llm_runner(B_MEMORY_SYSTEM_PROMPT, user_prompt)` 获取模型原始文本（跳过真实网络流式调用，此时允许 `llm`/`route_plan` 为 `None`），为 `None` 时走下方真实 `FallbackExecutor` 流程（此时 `llm`/`route_plan` 缺失抛 `MemoryConfigError`）；`clock_ms` 缺省为 `lambda: int(time.time() * 1000)`，内部统一通过 `self._now_ms()` 取当前毫秒。`run_once` 返回 `ExtractRunReport` dataclass，字段固定：`status: str`（`"ok"` / `"no_work"` / `"cooldown"` / `"cooldown_started"`）、`book_id: str | None = None`、`message_count: int = 0`、`applied_operations: int = 0`、`error: str | None = None`。
  - `llm` 与 `route_plan` 在 `lifecycle.attach(runtime)` 时从 `runtime.llm` 与 `runtime.route_plan` 取（从 `runtime.route_plan` 取当前生效路由计划并复制路由元组快照；若 `runtime` 缺少 `route_plan` 或 `llm` 为 `None`，抛 `MemoryConfigError` 显式报错）。
  - 每次执行构建 `RoutePlan(routes=tuple(plan.routes))`（沿用 `runtime.route_plan` 的路由列表与回退计划）；`circuit_breaker = ProviderCircuitBreaker()`（**B 使用独立的熔断器实例**，不要把 B 的失败算到 A 对话路由的熔断器里）。
  - 请求消息元组：
    ```python
    message_tuple = (
        SystemMessage(content=(TextBlock(text=B_MEMORY_SYSTEM_PROMPT),)),
        UserMessage(content=(TextBlock(text=user_prompt),)),
    )
    ```
  - `attempt_factory` 内部照 summarizer 写法：
    - `prepared = prepare_attempt_call(self.llm, route, cancel, max_tokens=B_LLM_MAX_TOKENS, temperature=0.2)`（已核实签名含 `temperature` 关键字参数，传 `0.2` 降低 JSON 输出随机性）；
    - `options = GenerateOptions(provider=route.provider, model=route.model, messages=message_tuple, tools=None, reasoning_effort=prepared.config.reasoning_effort, temperature=prepared.config.temperature, max_tokens=prepared.config.max_tokens, stop=prepared.config.stop, cancel=cancel, purpose="memory", request_timeout_s=B_REQUEST_TIMEOUT_S, stream_idle_timeout_s=B_STREAM_IDLE_TIMEOUT_S)`（已核实 `purpose` 为 `str | None`，仅校验非空字符串，`"memory"` 合法；**必须把 `prepared.config` 的 `reasoning_effort`/`temperature`/`max_tokens`/`stop` 原样带入 `GenerateOptions`**，否则 runtime 的 `call_config_equals` 校验会报 `INVALID_PREPARED_CALL`）；
    - 从 `FallbackExecutor().stream(plan, attempt_factory, default_policy, lambda _r, _p: RetryState(), cancel, circuit=self.circuit_breaker)` 迭代帧，记录最后一个 `AttemptEnd` 的 `outcome`（`finally` 中调用 `stream.close()`）。
  - 结果判定（不静默降级）：
    - `cancel.cancelled` 或 `AbortedOutcome` → 抛 `MemoryExtractError("cancelled")`；
    - `FailureOutcome` 或非 `SuccessOutcome` → 抛 `MemoryExtractError(outcome 失败 message 或 "B 抽取无成功结果")`；
    - `outcome.finish.kind` 为 `{"error", "aborted", "max-tokens"}` → 抛 `MemoryExtractError`（`max-tokens` 说明 JSON 被截断，不能解析，直接失败重试）；
    - 从 `outcome.message.content` 提取所有 `TextBlock`（`block.type == "text"` 或对应属性，照 summarizer 的 `block.to_record()` 判断 `get("type") == "text"`）拼成文本，空则抛 `MemoryExtractError`。
- 组批与执行完整流程 `run_once(*, manual: bool = False) -> ExtractRunReport`：
  1. 先检查冷却（非 manual 时读 `memory_batches_state` 的 `cooldown`，若 `now_ms < until_ms` 直接返回 `ExtractRunReport(status="cooldown", ...)` 不调用模型）；
  2. 按 `book_id` 分组查询未处理回合数（`count_unprocessed_closed_turns()`）；非 manual 时只对 `count >= settings.turn_threshold`（默认 `MEMORY_DEFAULT_TURN_THRESHOLD = 10`）的 `book_id` 组组批；manual 时只要 `count > 0` 就组批（不足阈值也处理，方便手动验证）；若无任何可处理批次返回 `status="no_work"`；
  3. 每次 `run_once` **只处理一个批次并返回单批报告**（便于精确单测）；HTTP `POST /api/memory/extract` 采用异步入队立即返回 202 `{"accepted": true, "message": "已触发后台记忆整理，可通过 /api/memory/status 查看进度"}`，后台 worker 收到触发信号后循环连续调用 `run_once` 处理后续批次，直到没有满足触发条件的批次或进入冷却为止。多书队列按各组最小未处理消息 `id` 升序选择下一个处理的 `book_id` 公平轮转。
  4. 单批次重试循环（最多 `B_MAX_ATTEMPTS_PER_RUN = 2` 次）：
     - 第 1 次：`user_prompt = render_batch_user_prompt(...)`；
     - 第 2 次（第 1 次抛 `MemoryValidationError` 或 LLM 临时失败）：重新渲染 `user_prompt`，在末尾**追加一段** `<retry_feedback>\n上一次输出未通过校验，错误如下：\n- {每条错误}\n请修正后重新输出完整 JSON，不要输出任何解释性前言。\n</retry_feedback>`（若第 1 次失败是网络/超时异常无校验错误，则追加固定说明“上一次请求未完成或未返回有效 JSON，请重新仅输出合法 JSON 结果”）；
     - **每次重试都基于同一批冻结的 `batch` 消息列表和同一组候选页版本快照**（不能因为期间新消息入库就换批次内容），重试前重新确认候选页版本未变（`wiki_store` 查询版本若变化，则重新拉候选页刷新 `expected_versions` 但 `batch` 消息列表不变）。
  5. 成功：`validate_batch_output` 通过后调 `repo.apply_extraction_result(operations=ops, expected_versions=expected_versions, message_ids_to_mark=[m.id for m in batch], prompt_version=MEMORY_PROMPT_VERSION, now_ms=now_ms())`，同事务提交。返回 `status="ok"`，附带 `applied_operations=len(ops)`（`0` 也是合法成功！`operations=[]` 正常把整批消息翻为 `1`）。
  6. 仍失败（2 次后）：写 `memory_batches_state` 的 `cooldown`（`until_ms = now_ms + int(B_FAILURE_COOLDOWN_S * 1000)`，`last_error` 为消毒后的简短原因不含敏感信息），**不翻 `0→1`**（本批消息保持 `0` 留待冷却或手动重试），记 `log.warning`（不含整段对话隐私原文，只记 message_ids 数量与错误原因摘要），返回 `status="cooldown_started"`。

### 8.4 `MemoryWorker` 后台线程职责（`worker.py`）

- 构造 `MemoryWorker(...)` 不自动启动线程；提供幂等 `start() -> None` 启动单后台 `threading.Thread(daemon=True, name="bookfriend-memory-worker")`（重复调用不再新建线程）；`status_snapshot()` 在未 `start()` 时 `alive=False`。后台线程配合 `queue.Queue` / `threading.Event` 唤醒：
  - 主循环内按顺序做 3 件非阻塞小事，每件之间检查 `stop_event.is_set()`：
    1. 到点（每 `MEMORY_INGEST_INTERVAL_S = 5.0` 秒）执行 `projector.reconcile_all()`（对账新闭合对话）；
    2. 向量补齐：若 `repo` 有未向量行，取 `EMBEDDING_BATCH_SIZE = 16` 条调 `embedder.encode(texts)` 后 `repo.save_embeddings(...)`；`OnnxEmbedder` 推理抛异常时**不吞掉当没发生**：记录到内存 `_last_embed_error` 与 `log.warning`，对该轮向量补齐设短冷却（30 秒）后继续后台其他任务（向量补齐在 PG 里本来就是 `embedding IS NULL` 自然重试，不会丢行），`status_snapshot()` 中显式暴露 `lastEmbeddingError`；
    3. B 抽取触发：检查是否有 `book_id` 组未处理闭合回合数 `>= settings.turn_threshold`（或收到手动触发事件 `manual_event.is_set()`），有则调用 `extractor.run_once(manual=manual_flag)`。
  - 线程内任何未预期异常（除主动停止外）捕获后：记 `log.warning("memory worker step failed: %s", type(exc).__name__, exc_info=True)`，写入 `_last_worker_error`（只存错误类型名与通用说明，不存可能含连接串的完整异常文本），`stop_event.wait(1.0)` 后进入下一轮，保证单个环节抖动不会让后台线程永久死掉而无人知晓（状态接口里 `worker_error` 非空即可被 Lead 和用户查到）。
- `status_snapshot() -> dict` 统一返回键：`{"alive": bool, "lastWorkerError": str | None, "lastEmbeddingError": str | None, "cooldown": dict | None}`；其中 `cooldown` 读取公开属性 `self._extractor.cooldown_store.get()`（缺失或异常时为 `None`，不崩溃）。`close(timeout_s: float = 5.0)`：置 `stop_event`、唤醒 `Event`、join 线程（超时未退出记 warning，不无限挂住进程退出）。
- 手动触发接口：`request_manual_extract() -> None` 置位手动触发事件并唤醒主循环（主循环收到后循环调用 `extractor.run_once(manual=True)` 直到返回 `no_work` 或 `cooldown_started`，随后清除手动事件）；`request_vectorize() -> None` 唤醒主循环立即执行一轮向量补齐（供 P1.5 `POST /api/memory/vectorize` 调用）；`close(timeout_s: float = 5.0) -> None`。

---

## 9. 第三层 RAG：ONNX 模型封装与混合检索（`onnx_models.py`、`retrieval.py`）

### 9.1 `onnx_models.py`（可直接照以下实测通过结构编写）

**导入纪律**：`import numpy as np`、`import onnxruntime as ort`、`from tokenizers import Tokenizer` 这三个第三方 import **放在模块顶部**（它们是 `pyproject.toml` 必装依赖，不需要 try/except 包裹伪装没装——缺依赖就该启动报错）。若 `session` 为测试注入则构造函数允许传 `session: Any = None, tokenizer: Any = None` 两个可选注入参数，**仅供单测传 fake session/tokenizer 用**；生产默认 `None` 时在构造函数内真实加载。

- `OnnxEmbedder`：
  - `__init__(self, model_dir: str | Path = EMBEDDING_MODEL_DIR_DEFAULT, *, session: Any = None, tokenizer: Any = None)`：
    - `model_dir = Path(model_dir)`；校验 `(model_dir / "model.onnx").is_file()` 与 `(model_dir / "tokenizer.json").is_file()`，不存在抛 `FileNotFoundError`（启动期 `MemoryFeatureLifecycle.attach` 捕获后包装为带明确配置提示的错误抛出，fail-fast 不静默关闭向量功能）；
    - `self._session = session or ort.InferenceSession(str(model_dir / "model.onnx"), providers=["CPUExecutionProvider"])`；
    - `self._tokenizer = tokenizer or Tokenizer.from_file(str(model_dir / "tokenizer.json"))`；
    - 配置分词器：`self._tokenizer.enable_truncation(max_length=EMBEDDING_MAX_TOKENS)`、`self._tokenizer.enable_padding()`；
    - `self._lock = threading.Lock()`。
  - `encode(self, texts: list[str]) -> list[list[float]]`：
    - `texts` 为空列表时直接返回 `[]`；任何元素不是非空字符串抛 `ValueError`（空白字符串在入仓储前已被清洗，到这里的空串属于调用 bug）。
    - 分批（每批 `EMBEDDING_BATCH_SIZE` 条）：在 `with self._lock:` 内执行 `encs = self._tokenizer.encode_batch(batch_texts)`，然后**严格按 session 输入名**组装（注意不能多传 `token_type_ids`）：
      ```python
      feed = {}
      input_names = {i.name for i in self._session.get_inputs()}
      for name in input_names:
          if name == "input_ids":
              feed[name] = np.array([e.ids for e in encs], dtype=np.int64)
          elif name == "attention_mask":
              feed[name] = np.array([e.attention_mask for e in encs], dtype=np.int64)
      ```
      若 `input_names` 包含除这两个以外的其他名字（未来换模型才可能发生），抛 `RuntimeError("unsupported ONNX input")` 显式失败，不乱猜张量。
    - `out = self._session.run(None, feed)[0]`：校验 `out.ndim == 2 and out.shape[1] == EMBEDDING_DIM`（`1792`），不符抛 `RuntimeError("embedding output dimension mismatch")`。
    - L2 归一化：对每行 `vec = np.asarray(row, dtype=np.float64)`，`norm = float(np.linalg.norm(vec))`；若 `norm <= 0` 或 `math.isnan(norm)` 抛 `RuntimeError("invalid embedding vector")`；否则存 `(vec / norm).tolist()`（用 `float` 列表返回）。
- `OnnxReranker`：
  - `__init__` 同样校验目录、`CPUExecutionProvider` 加载 session、`Tokenizer.from_file` 并设 `enable_truncation(max_length=RERANK_MAX_TOKENS)` 和 `enable_padding()`，持锁 `self._lock`。
  - `score(self, query: str, passages: list[str]) -> list[float]`：
    - `query` 非空字符串、`passages` 内元素非空；`passages` 空返回 `[]`；分批（每批 `RERANK_BATCH_SIZE = 16` 对）在 `with self._lock:` 内：
      ```python
      encs = self._tokenizer.encode_batch([(query, p) for p in batch_passages])
      feed = {
          "input_ids": np.array([e.ids for e in encs], dtype=np.int64),
          "attention_mask": np.array([e.attention_mask for e in encs], dtype=np.int64),
      }
      logits = self._session.run(None, feed)[0]
      ```
    - 校验 `logits.shape` 满足 `logits.ndim == 2 and logits.shape[0] == len(batch_passages) and logits.shape[1] == 1`，提取 `float(logits[i][0])` 汇总返回（长度严格等于 `len(passages)`）。

### 9.2 `Bm25Index`（`retrieval.py`）

- 无参构造 `Bm25Index()`（索引状态初始为空，首次 `search` 按 `repo.get_corpus_version()` 懒重建）。
- 内部结构：
  - `_lock = threading.Lock()`；`_version: int = -1`；`_ids: list[int]`；`_book_ids: list[str | None]`；`_bm25: BM25Okapi | None = None`。
  - 分词函数 `tokenize_zh(text: str) -> list[str]`（模块级纯函数，便于单测）：用 `jieba.lcut(text.lower())` 分词后过滤——保留长度 `>= 2` 的词，或长度 `== 1` 但属于中文字符（`'\u4e00' <= ch <= '\u9fff'`）/英文字母数字（`ch.isalnum()`）的词；剔除纯标点（`re.fullmatch(r"[\W_]+", tok)` 为真的丢弃，登记 `re` 编译正则常量）。空 token 列表替换为 `[""]` 避免 `rank_bm25` 除零问题（`BM25Okapi` 对空文档 avgdl 除零有内建保护，但传入非空 token 列表最稳）。
- 版本一致性保证（**绝不搜到过期索引**）：
  - `search(self, query: str, *, book_id_filter: str | None, restrict_to_book: bool, limit: int, repo: MemoryRepo) -> list[tuple[int, float]]`：
    - 先读 `current_version = repo.get_corpus_version()`；
    - 在 `with self._lock:` 内：若 `self._bm25 is None or self._version != current_version`，调 `rows = repo.fetch_bm25_corpus()`（`[(id, book_id, content)]` 按 `id` 升序排），构建 `corpus_tokens = [tokenize_zh(r[2]) for r in rows]`；若 `rows` 非空，创建 `bm25 = BM25Okapi(corpus_tokens)`，保存 `self._ids = [r[0] for r in rows]`、`self._book_ids = [r[1] for r in rows]`、`self._bm25 = bm25`、`self._version = current_version`；若 `rows` 为空则置 `_bm25 = None` 并直接返回 `[]`。
    - 重建后版本校验：上述从 `repo.fetch_bm25_corpus()` 拉取并构造完成后，再读一次 `version_after = repo.get_corpus_version()`；若 `version_after != current_version`，把 `self._version` 设为 `version_after - 1`（强制下次查询必定重建索引）。本次打分使用的 `self._ids`、`self._book_ids`、`_bm25` 均由同一份 `rows` 列表构造，内部顺序严格对齐不串位。
    - 打分：`scores = self._bm25.get_scores(tokenize_zh(query))`（numpy 数组），用 Python 遍历筛选：满足 `score > RAG_BM25_MIN_SCORE`（`0.0`）且（`not restrict_to_book` 或 `_book_matches(self._book_ids[i], book_id_filter)`，其中 `_book_matches` 规则为：`book_id_filter is None` 时要求 `row_book_id is None`，否则要求 `row_book_id == book_id_filter`）。
      - **先过滤再取 Top K**（在候选 `(index, score)` 列表上按 `score DESC, message_id ASC` 排序取前 `limit`），**绝不先全局 Top K 再按书过滤**（避免被别的书高分挤掉导致本书漏召回）。
    - 返回 `[(self._ids[idx], score), ...]`。

### 9.3 `HybridSearchEngine`（`retrieval.py`）

- `__init__(self, repo: MemoryRepo, embedder: Any, reranker: Any, bm25_index: Bm25Index | None = None)`。
- `search(self, *, query: str, current_book_id: str | None, scope: str = "book", limit: int = RAG_FINAL_LIMIT_DEFAULT) -> SearchOutcome`（`SearchOutcome` 为 frozen dataclass：`hits: list[dict[str, Any]]`、`vector_hits: int`、`bm25_hits: int`；`hits` 每项字段见 §9.3 第 8 条）：
  1. 参数校验：`query` 必须非空字符串且 `.strip()` 后非空（否则抛 `MemoryInvalidInputError`）；`scope` 必须属于 `{"book", "all"}`；`limit` 必须 `type(limit) is int` 且 `1 <= limit <= RAG_FINAL_LIMIT_MAX`（越界抛 `MemoryInvalidInputError`，**不静默 clamp 到范围内**——传非法参数就明确报错告知合法范围）。
  2. `restrict_to_book = (scope == "book")`；`book_id_filter = current_book_id if restrict_to_book else None`。
  3. 向量召回：`q_vec = self.embedder.encode([query.strip()])[0]` → `vec_hits = self.repo.search_vector_conversations(query_vector=q_vec, book_id_filter=book_id_filter, restrict_to_book=restrict_to_book, limit=RAG_VECTOR_TOP_K)`。
  4. BM25 召回：`bm_hits = self.bm25_index.search(query.strip(), book_id_filter=book_id_filter, restrict_to_book=restrict_to_book, limit=RAG_BM25_TOP_K, repo=self.repo)`。
  5. 两路全空：直接返回 `[]`（**真实无匹配，不是降级**；注意工具返回里带 `vectorHits: 0, bm25Hits: 0` 供 A 知道确实搜了双通道）。
  6. RRF 融合（rank 从 1 开始）：
     - 用 dict `merged: dict[int, ConversationHit]` 按消息 `id` 聚合；
     - 遍历 `vec_hits`（第 `r` 名，r 从 1 起）：累加 `rrf = 1.0 / (RAG_RRF_K + r)`，记录 `similarity`，存入 `ConversationHit.message`；
     - 遍历 `bm_hits`（返回 `[(id, score), ...]`，第 `r` 名 r 从 1 起）：对已在 `merged` 中的 id 累加 `1.0 / (RAG_RRF_K + r)` 并记录 `bm25_score`；不在 `merged` 中的 id 在候选暂存表中记录其 `bm25_score` 与 `rrf_score` 累加值。两路名次累加完毕后，按 `rrf_score DESC, id ASC` 排序取候选（最多取 `RAG_RERANK_TOP_N * 2` 个 id 调用 `repo.get_conversations_by_ids(ids)` 一次批量取回完整 `DialogueMessage` 过滤掉已不存在的行，按原顺序取前 `RAG_RERANK_TOP_N` 个有效 `ConversationHit` 进入下一步重排）。
     - 按 `rrf_score DESC, id ASC` 排序取前 `RAG_RERANK_TOP_N`（30）个。
  7. 重排精排：`scores = self.reranker.score(query.strip(), [hit.message.content for hit in top_candidates])`；给每个 `hit.rerank_score = scores[i]`；按 `(rerank_score DESC, message.created_at_ms DESC, message.id ASC)` 排序，取前 `limit` 个。
  8. 每条映射为返回 dict：
     ```python
     {
         "messageId": hit.message.id,
         "role": hit.message.role,
         "speaker": "读者" if hit.message.role == "user" else "书友",
         "bookId": hit.message.book_id,
         "sessionId": hit.message.session_id,
         "createdAtMs": hit.message.created_at_ms,
         "rerankScore": round(float(hit.rerank_score), 4),
         "similarity": round(float(hit.similarity), 4) if hit.similarity is not None else None,
         "text": text_value,
         "truncated": is_truncated,
     }
     ```
     其中 `text_value`：`content` 长度超过 `RAG_ITEM_MAX_CHARS`（1200）时取前 1200 字符，`truncated=True`（正文其他部分存在 PG，模型知道这只是片段；需要更多上下文可用 `read_wiki_page` 或换关键词再查）。

---

## 10. A 侧工具、目录上下文与 HTTP 接口

### 10.1 通用约定（对齐 `novel_app/domain.py` 真实代码风格）

- 工具 `execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]` 返回普通 `dict`，结构与 `ToolOutput.schema` 完全一致；
- 错误抛出：`from ..harness.tools import INVALID_ARGS, ToolDefinition, ToolOutput, ToolRuntimeError, GenericCallView, TextBlock` 等（注意 `TextBlock` 在 `domain.py` 中实际从 `..harness.llm` import：`from ..harness.llm import TextBlock`；`ToolDefinition, ToolOutput, ToolRuntimeError, INVALID_ARGS` 从 `...harness.tools` import——记忆包在 `src/bookfriend/novel_app/memory/tools.py` 深度为 3 级包，相对导入为 `from ...harness.tools import ...`、`from ...harness.llm import TextBlock`，或使用绝对导入 `from bookfriend.harness.tools import ...`，**推荐一律用绝对导入 `from bookfriend...`** 减少层级数错）：
  - 参数非法：抛 `ToolRuntimeError("中文明确错误原因", INVALID_ARGS)`；
  - 存储/后端异常：捕获 `MemoryRepoConflictError` → 抛 `ToolRuntimeError("记忆页已被其他操作更新，请重新读取后再试", "MEMORY_CONFLICT", name="MemoryServiceError")`；捕获 `MemoryPageNotFoundError` → 抛 `ToolRuntimeError("未找到该记忆页，或该页不属于当前作用域/已失效", "MEMORY_PAGE_NOT_FOUND", name="MemoryServiceError")`；其他 `MemoryServiceError` / `psycopg.Error` / 模型推理异常 → **不伪装成 `{"pages": []}` 成功空结果**！捕获后记 `log.warning`（不含敏感信息）并抛 `ToolRuntimeError("记忆服务暂时读取失败，请稍后重试或先用 read_chapter 查原著", "MEMORY_UNAVAILABLE", name="MemoryServiceError")`（让 A 明确知道记忆工具失败了，可以换路走或告知用户，绝不会把“存储故障”当成“没有记忆”而误答用户“你没跟我说过”！）。
- 当前会话 `book_id` 获取：照 `domain.py` 规则——`agent = getattr(context, "agent", None)`，`session = getattr(agent, "session", None)`，`header = getattr(session, "header", None)`，`meta = getattr(header, "metadata", None)`，`book_id = meta.get("bookId")`（`isinstance(book_id, str) and book_id.strip()` 否则视为 `None`）。当前 `session_id` 同理从 `getattr(session, "id", None)` 取（`str` 非空）。
- 子会话保护：若 `header.origin == "subagent"`（通用 harness 场景）→ 工具 `save_memory` 直接抛 `ToolRuntimeError("子代理会话不可写入长期记忆", INVALID_ARGS)`；`read_wiki_page` / `search_conversation` 在子会话同样拒绝（记忆只服务真人读者主会话）。

### 10.2 工具 1：`read_wiki_page`（`read_only=True, idempotent=True`）

- `description`：
  `读取一条长期记忆 wiki 页的完整正文。长期记忆分两类：user（这位读者跨书通用的阅读偏好、口味与约定）与 book（对当前这本书的人物看法、心结、理解或本书专属约定）。当上下文尾部的记忆目录中有与当前话题相关的条目时调用；它不是小说原著设定，讨论原著事实仍需用 read_chapter/search_text 核对。`
- `parameters`：`{"type": "object", "additionalProperties": False, "properties": {"page_id": {"type": "string", "description": "记忆目录方括号中的 page_id，例如 mem_... 或目录列出的 id。"}}, "required": ["page_id"]}`
- `output.schema`：`{"type": "object", "additionalProperties": False, "properties": {"id": {"type": "string"}, "scope": {"type": "string"}, "bookId": {"oneOf": [{"type": "string"}, {"type": "null"}]}, "title": {"type": "string"}, "summary": {"type": "string"}, "bodyMarkdown": {"type": "string"}, "origin": {"type": "string"}, "version": {"type": "integer"}, "updatedAtMs": {"type": "integer"}}, "required": ["id", "scope", "bookId", "title", "summary", "bodyMarkdown", "origin", "version", "updatedAtMs"]}`
- `render`：渲染简洁中文纯文本块（含标题、作用域标签、正文 markdown、来源标记 `用户明确要求记住` / `自动整理`，末尾一句固定提醒“以上是读者历史偏好/看法，若与读者本轮原话冲突以本轮原话为准；小说情节事实请以原著为准”）。

### 10.3 工具 2：`save_memory`（显式“记住……”同步写入，`read_only=False, destructive=False, requires_approval=False`）

- `description`：
  `当读者明确要求“记住……”“以后都按……来”“把这点记下来”时，把这条长期有效的偏好、看法或约定写入长期记忆页（wiki），立即生效。仅写读者侧信息，不要把小说情节原文或角色百科当记忆写入。若只是读者随口聊到的观点、未明确要求记住，不用本工具（后台会自动整理到本书记忆）。`
- `parameters`：
  - `content`（必填 string）：要长期记住的读者信息，整理成自包含、指代明确的自然陈述（不要带“读者说/你”指代不清的词）。
  - `scope`（可选 string，`enum: ["book", "user"]`，默认 `"book"`）：`"book"` 表示只针对当前这本书；`"user"` 表示读者明确表示跨书通用/一贯的偏好。
  - `title`（可选 string）：简短主题名（≤ `B_TITLE_MAX_CHARS`）；省略时后端取 `content` 前 24 字（`SAVE_MEMORY_AUTO_TITLE_CHARS = 24`，登记入 `constants.py`）作标题。
- 后端行为：
  - `scope="book"` 时若当前会话未绑定 `book_id` 且参数也未传合法 `book_id` → 抛 `INVALID_ARGS`“当前会话未绑定小说，无法保存本书记忆，请改用 scope='user' 或先绑定小说”；
  - `summary` 生成：本工具为同步快速写入**不调用 LLM**（避免 A 正回话时额外卡住等一次 B 模型调用），`summary` 取 `content.strip()` 前 `min(len, B_SUMMARY_MAX_CHARS)` 字符（超长截断加 `…`），`body_markdown = content.strip()`；
  - 调 `wiki_store` / `repo.explicit_upsert(scope=..., book_id=..., target_page_id=None, ...)`（同名同作用域页自动覆盖更新并升级 `origin="explicit"`，`version` +1）；
  - 写成功后，目录 `PromptContext` 下次组装时自然包含新页（无需手动改会话状态）。
- `output.schema`：`{"pageId": str, "scope": str, "bookId": str|null, "title": str, "version": int, "created": bool}`（`explicit_upsert` 返回新增/更新信息，`repo.explicit_upsert` 返回值扩展为 `(page: WikiPage, created: bool)`，写入 §6.2 对应签名约定）。`render` 输出中文确认一句话（含标题、作用域、已保存/已更新与“后续自动整理不会改动它”）。

### 10.4 工具 3：`search_conversation`（第三层 RAG 检索入口，`read_only=True, idempotent=True, timeout_s=RAG_TOOL_TIMEOUT_S, concurrency_safe=lambda _a: True`）

- `description`：
  `在历史对话原话中做混合检索（向量语义 + 关键词 BM25 + 重排），找回读者或书友过去具体说过的原话片段。用途：读者提到“我之前说过”“上次聊过”“你还记得吗”等回忆诉求，或第二层 wiki 目录里没有找到相关记忆但需核对原话细节时。query 请补全代词和省略（例如把“上次说的那个缺点”写成“周伯通 大理 缺点”或完整问题），不要只传单个代词。平时不需要每轮调用；结果来自历史对话，不是小说原文依据，引用小说情节仍须用原著工具核实。`
- `parameters`：
  - `query`（必填 string，非空）；
  - `scope`（可选 string，`enum: ["book", "all"]`，默认 `"book"`）：默认只搜当前这本书的对话；`"all"` 仅在读者明确要求跨书回忆时传入；
  - `limit`（可选 integer，默认 `5`，最小 `1` 最大 `10`）。
- `execute`：调 `HybridSearchEngine.search(query=..., current_book_id=bound_book_id, scope=..., limit=...)`（工具 handler 跑在 harness 工具执行器的 worker 线程里，本地 ONNX rerank 几十毫秒推理不会阻塞聊天事件循环）。
- `output.schema`：`{"query": str, "scope": str, "bookId": str|null, "count": int, "vectorHits": int, "bm25Hits": int, "hits": array_of({...§9.3 的 10 个键...})}`（`hits` 每个对象的 schema 键与类型写全、`additionalProperties: False`，所有可空字段**严禁使用 `"type": [...]` 数组写法**（已核实 `harness/tools/schema.py` 第 202 行强制 `type` 为单个字符串，`type` 数组会被 `ToolSchemaError` 直接拒绝注册！），必须写成 `{"oneOf": [{"type": "number"}, {"type": "null"}]}` 或 `{"oneOf": [{"type": "string"}, {"type": "null"}]}`；`oneOf` 分支内只写 `{"type": "..."}` 不带同级 `properties/enum`，`oneOf` 外层不带 `type`；`HybridSearchEngine.search` 同时返回 hits 列表和 `(vectorHits, bm25Hits)` 计数元组，由 `SearchOutcome` dataclass 承载）。
- `render`：命中时逐条渲染 `[#序号] {speaker}（{scope 提示}，相关度 {rerankScore}）：{text}`；未命中时明确渲染“在{当前书范围/全部对话范围}内未检索到相关历史对话原话（向量命中 0 / 关键词命中 0 的精确数字如实写出）。”

### 10.5 目录上下文（`context.py`）

- `build_wiki_index_prompt_context(box: MemoryRuntimeBox, *, book_title_resolver: Callable[[str], str | None] | None = None) -> PromptContext`：
  - 返回 `PromptContext(name="memory-wiki-index", order=25, text=render, interpolate=False, channel="wiki-index", required=False)`（`order=25` 排在现有 `novel-domain` 的 `order=20` 之后，互不冲突）。
  - `render(assemble_context: AssembleContext) -> str`：
    - `session = assemble_context.session`，`origin = getattr(session.header, "origin", None)`：若为 `"subagent"` 返回 `""`；
    - 若 `box.settings.enabled is False`（显式关闭记忆）：返回 `""`（不污染上下文）；
    - `book_id` 从 `session.header.metadata.get("bookId")` 取（无则 `None`）；`book_title` 用 `book_title_resolver(book_id)` 解析（失败或 None 用 `book_id`）；
    - 若 `box.service is None`（已启用但服务未就绪）：记 `log.warning` 并返回 §11.1 规定的固定非空读取失败/不可用提示文本（防旧目录残留）；
    - 调 `box.service.render_index(current_book_id=book_id, book_title=book_title)` 生成文本（结构严格按讨论记录 **§2.6（6）`A_WIKI_INDEX_SNAPSHOT` 模板**：固定首行“以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。” + `<user_wiki_index label="跨书通用：读者偏好与约定">` + 有 `book_id` 时的 `<book_wiki_index label="当前这本书：...（仅本书适用）">` + 固定使用约定 3 条——其中把模板里工具名占位统一写为真实工具名 **`read_wiki_page` 与 `search_conversation`**）；
    - **两组目录均为空时返回 `""` 空字符串**：`SystemPrompt` 会自动跳过空文本 context 不产生空 section（已核实 `system_prompt.py` 对 `text.strip()` 为空的 context 跳过），即**没有记忆时不污染上下文，有记忆或记忆从有变无时触发快照更新**（从有变无时 text 返回非空的固定“当前尚无已整理的记忆条目；若上下文中存在更早的记忆目录，一律忽略本句之前的旧目录”说明文本——避免 harness 因空文本跳过而保留旧目录快照！）。
    - **关键边界（防旧目录残留）**：`channel="wiki-index"` 的 `RuntimeContextProjection` 只按同一 channel 最近一次非空 section 文本判断变化；若上一轮渲染出 3 页，本轮全部废止后 `render` 返回 `""` 被跳过，旧 3 页目录会继续留在 A 的上下文里。因此契约强制规定：当两组都为空时，仅在该会话从未发出过非空快照时返回 `""`（`PromptContext` 闭包内用一个加锁保护的 `set[str]` 记录已发出过非空快照的 `session_id`）；若曾经发出过非空快照而本次为空，必须返回固定非空文本：
        `以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。\n（当前长期记忆目录暂无条目。）`
        这样目录清空时 A 也能收到“以本份为准”的新快照覆盖旧目录，**绝不残留过期记忆目录**。此逻辑写进单测必测锚点。

### 10.6 HTTP 可观测接口（`http.py`）

- `create_memory_router(service_box: MemoryRuntimeBox) -> APIRouter`（`APIRouter(prefix="/api/memory", tags=["memory"])`），并在 `feature.py` 的 `routers` 中注册。`feature.py` 的 `error_prefixes` 设为 `tuple(dict.fromkeys((*original_error_prefixes, "/api/memory")))`——已核实 `novel_app/http.py` 第 13 行 `API_PREFIX = "/api/novel"`（不是 `/api`），因此**必须把 `"/api/memory"` 显式加进 `error_prefixes`**，否则记忆接口抛出的 `LocalError` 不会进入统一 JSON 错误信封。
- 端点（全部 JSON 返回，读取失败走 `LocalError` 统一错误信封，**禁止吞异常返回假空态**）：
  - `GET /api/memory/status` → `{enabled, workerAlive, pendingIngestSessions, ingestErrors: [{sessionId, code, message}], stats: {7 个精确计数字段}, cooldown: {active: bool, untilMs: int|null, lastError: str|null}, lastEmbeddingError: str|null, lastWorkerError: str|null, embeddingModel, rerankModel}`（模型字段只返回目录末级文件夹名如 `"ritrieve-zh-v1-onnx-int8"`，**不返回完整盘符路径**，防止路径泄露且足够识别模型）。
  - `GET /api/memory/pages?scope=user|book&status=active|retired&limit=50&offset=0` → `{pages: [...], total: int, limit: int, offset: int}`。
  - `GET /api/memory/pages/{page_id}` → 完整页 JSON + 最近 `limit=20` 条修订列表（`revisions` 字段，含 `version/action/actor/createdAtMs/reason`）。
  - `POST /api/memory/extract`（body 可选 `{"book_id": str | null}`，默认全量立即触发）→ 先同步 `reconcile_all()`（若对账有未恢复错误，返回 500 `STATE_READ_FAILED` 不假装已处理），然后通知 worker 立即手动抽取，返回 **202** `{accepted: true, message: "已触发后台记忆整理，可通过 /api/memory/status 查看进度"}`（同时清除冷却使手动触发必定立即重试）。
  - `POST /api/memory/vectorize`：立即唤醒 worker 补齐全部 `embedding IS NULL` 的对话向量（不清空已有向量，避免重算期间检索召回量下降），返回 202 `{accepted: true}`。

---

## 11. 装配与启动行为（`lifecycle.py` 与 `feature.py`）

### 11.1 `MemoryFeatureLifecycle`（实现 `local.features.FeatureLifecycle`）

先核实 `FeatureLifecycle` 的方法名与签名（`src/bookfriend/local/features.py` 中协议定义：`attach(self, runtime)` 与 `close(self)`）。

- **`MemoryRuntimeBox`（`lifecycle.py` 导出）**：`@dataclass` 字段 `settings: MemorySettings`、`service: MemoryServiceFacade | None = None`、`lifecycle_attached: bool = False`、`lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)`；支持 `MemoryRuntimeBox(settings)` 与 `MemoryRuntimeBox(settings=..., service=...)` 构造。工具/context/router 闭包只捕获该 box。
- **`MemoryFeatureLifecycle.__init__(self, settings: MemorySettings, *, box: MemoryRuntimeBox, llm=None, route_plan=None, persistence=None, library=None)`**：允许依赖可选注入（单测传 fake/内存对象，不连真 PG、不加载真 ONNX！）；未注入的从 `attach(runtime)` 的 `runtime` 取（`runtime.llm`、`runtime.route_plan`、`runtime.persistence`、以及构造时传入的 `library` 用来 `book_meta(book_id)` 解析书名——核实 `NovelLibrary` 返回书名 `title` 的公开方法，若书已删除抛 `NovelError` 则捕获后 `book_title` 回退为 `book_id` 字符串，属于展示名兜底）。
- `MemoryServiceFacade`（`lifecycle.py` 导出）供 tools/context/http 调用的公开方法签名：
  - `read_page(page_id: str, *, current_book_id: str | None) -> WikiPage`
  - `explicit_save(*, scope: str, book_id: str | None, title: str, summary: str, body_markdown: str, target_page_id: str | None = None) -> tuple[WikiPage, bool]`
  - `search_conversation(*, query: str, current_book_id: str | None, scope: str = "book", limit: int = RAG_FINAL_LIMIT_DEFAULT) -> SearchOutcome`
  - `render_index(current_book_id: str | None, book_title: str | None = None) -> str`
  - `trigger_extract(book_id: str | None = None) -> None`
  - `trigger_vectorize() -> None`
  - `status_payload() -> dict[str, Any]`（含 `enabled: True` 与 §10.6 status 全部字段）
  - `pages_payload(*, scope: str | None, status: str | None, limit: int, offset: int) -> dict[str, Any]`
  - `page_payload(page_id: str) -> dict[str, Any]`（页字段 + `revisions` 列表）
- **`tools.py` 公开入口**：`build_memory_tools(box: MemoryRuntimeBox) -> tuple[ToolDefinition, ToolDefinition, ToolDefinition]`，顺序固定为 `(read_wiki_page, save_memory, search_conversation)`；`lifecycle.build_memory_components` 与验收测试均通过它构建工具。
- `attach(runtime)` 顺序（**启动 fail-fast 与显式可观测**）：
  1. 若 `settings.enabled is False`：记录 `log.info("memory feature disabled by config")`，置 `box.service = None` 并直接返回（工具与 context 均通过闭包检查 `box.settings.enabled`，未启用时工具抛 `ToolRuntimeError("记忆功能未启用", "MEMORY_UNAVAILABLE")`、目录返回 `""`、`GET /api/memory/status` 200 `enabled:false`、其余记忆 HTTP 端点 `503 MEMORY_UNAVAILABLE`）。
  2. 调用 `check_runtime_ready(settings)` 校验 `settings.pg_password` 非空且 `turn_threshold > 0`（不满足抛 `MemoryConfigError("未配置 BOOKFRIEND_MEMORY_PG_PASSWORD")` 或阈值错误——**默认开启状态下缺配置直接让启动报错，绝不悄悄禁用记忆**）。
  3. `ensure_schema`：连 PG 执行幂等 DDL 和 schema_version 校验（PG 连不上 / pgvector 扩展创建失败 / schema 版本不符 → **异常直接向上抛出，使 `create_app` 启动失败**，server.py 已有的 lifecycle attach 失败回滚逻辑会关闭已 attach 的 lifecycle 并终止启动，不会在半坏状态下对外服务）。
  4. 实例化 `OnnxEmbedder` 与 `OnnxReranker`（校验模型目录和模型文件存在、跑一次 1 句自检 `encode(["记忆系统启动自检"])` 确认输出 1792 维正常——确保不是运行到第一次检索才炸）：
     - 注：重排 `OnnxReranker` 自检 `score("自检", ["自检句子"])` 确认正常返回 1 个 float。自检失败抛异常 → 启动失败。
  5. 启动 `MemoryWorker` 后台线程并开始首轮 `reconcile_all()`（首轮对账在 worker 线程内异步跑，不阻塞 HTTP server 启动太久；PG 连不上在步骤 3 已 fail-fast，后续对账错误进 `ingestErrors` 显式展示）。
  6. 装配 `WikiStore`、`MemoryExtractor`、`HybridSearchEngine`、`tools` 与 `PromptContext` 供 `DomainPack` 使用。
- **构造时序注意（重要）**：`LocalFeature` 的 `domains` 和 `routers` 在 `server.py` 调用 `lifecycle.attach(runtime)` **之前**就已经拿去 mount 了（已核实 `server.py` 先构建 runtime 与 domain mount，第 539 行才调 `lifecycle.attach`）。
  - 因此 `tools.py` 的 3 个工具闭包、`context.py` 的 `PromptContext` 渲染闭包、router 闭包**都通过引用同一个可变的 `MemoryRuntimeBox`（一个简单的持有者对象，含 `.service: ... | None` 与 `.settings`）间接拿服务对象**：
    - 服务启动 attach 完成前，任何工具/HTTP 调用到达时 `box.service is None` → 显式报 `MEMORY_UNAVAILABLE`（503 retryable=true）；
    - `build_memory_components(settings, *, library)` 在 `feature.py` 中被调用时立即创建好 `box`、`lifecycle = MemoryFeatureLifecycle(settings, box=box, library=library)`、3 个工具（闭包引用 `box`）、`PromptContext`（闭包引用 `box`）、`router`（闭包引用 `box`），返回 `MemoryComponents(domain=DomainPack(id="novel-memory", name="记忆", order=15, tools=(read_wiki, save_mem, search_conv), prompt_contexts=(index_ctx,)), router=router, lifecycle=lifecycle)`；
    - 这样绕开“domains 先于 lifecycle 构建”的时序问题，且服务未就绪时工具与 HTTP 均显式返回 `MEMORY_UNAVAILABLE`，不返回空结果伪装正常。
  - **目录读取异常时的显式宣告规则（固定硬契约）**：`context.py` 的 `render` 闭包在 `box.service is None` 或查询目录时抛 `psycopg.Error` / `MemoryServiceError` / `RuntimeError`：记 `log.warning("wiki index read failed: %s", type(exc).__name__)`，并**返回非空固定提示文本**（绝不返回 `""` 以免保留旧目录，也不抛异常打断本轮对话组装）：
    `以下为最新记忆目录状态提示；若上下文中存在更早的记忆目录，一律以本份为准。\n（长期记忆目录本次读取失败，存储服务暂不可用；请勿依赖此前的记忆目录条目，可重试调用记忆工具确认。）`
    该文本显式告知 A 记忆目录本次不可用，属于可观测状态宣告，不打断用户聊天主流程。此行为列入单测必测锚点。

### 11.2 `feature.py` 目标改动形态（供 P1.5 照写）

- 在 `build_novel_feature(settings: LocalSettings) -> LocalFeature` 中：
  - 保留 `library = NovelLibrary(settings.data_dir)` 与 `policy = NovelSessionPolicy(library)`；
  - `memory_settings = MemorySettings.from_env()`（直接读 `os.environ`）。**已核实 `.env` 加载机制**（`src/bookfriend/local/config.py` 第 99–113 行）：`LocalSettings` 加载时会调用 `_load_dotenv` 把根目录 `.env` 逐行 `os.environ.setdefault(key, value)` 注入进程环境；由于 `build_novel_feature(settings)` 被调用时 `settings: LocalSettings` 已构造完毕，`.env` 已注入 `os.environ`，因此直接 `os.environ.get("BOOKFRIEND_MEMORY_...")` 即可正确读到 `.env` 中的 `BOOKFRIEND_MEMORY_PG_PASSWORD`。`MemorySettings` 同时提供 `from_mapping(mapping: Mapping[str, str])` 类方法供测试传入纯字典不污染全局环境：`from_mapping` 只做语法解析（`ENABLED` 非法值、`PG_PORT`/`TURN_THRESHOLD` 非正整数抛 `ValueError`；`pg_password` 允许为 `""`）；`from_env()` 先 `from_mapping(os.environ)`，再在 `settings.enabled` 为真时调用 `check_runtime_ready(settings)`（缺密码或 `turn_threshold <= 0` 抛 `MemoryConfigError`），`enabled=False` 时不要求密码。
  - `components = build_memory_components(memory_settings, library=library, data_dir=settings.data_dir)`；
  - 返回 `LocalFeature(name="novel", domains=(create_novel_domain(library), components.domain), routers=(create_novel_router(library), components.router), body_limit_overrides={UPLOAD_PATH: UPLOAD_BODY_LIMIT_BYTES}, session_policy=policy, lifecycle=components.lifecycle, error_prefixes=(API_PREFIX, "/api/memory"))`（若以后原 `error_prefixes` 扩展了其他前缀，使用 `tuple(dict.fromkeys((*原前缀元组, "/api/memory")))` 保留原有项）。

---

## 12. 错误码表（`local/errors.py` 新增 5 键，`tests/test_local_errors_parity.py` 同步字面量）

| code | http_status | retryable | 中文通用 message（固定文案，无路径/密码） | 触发场景 |
|---|---|---|---|---|
| `MEMORY_UNAVAILABLE` | `503` | `true` | `记忆服务暂不可用，请稍后重试。` | 记忆未启用、生命周期未就绪、后台存储或模型推理服务临时故障 |
| `MEMORY_PAGE_NOT_FOUND` | `404` | `false` | `未找到指定的记忆页，或该页已失效。` | HTTP 查询不存在/跨书/已废止页 |
| `MEMORY_CONFLICT` | `409` | `true` | `记忆内容已被更新，请刷新后重试。` | 乐观锁版本冲突 |
| `MEMORY_INVALID_INPUT` | `400` | `false` | `记忆请求参数不合法。` | HTTP 参数越界/非法枚举/空 query |
| `MEMORY_CONFIG_INVALID` | `500` | `false` | `记忆功能配置不正确，请检查配置。` | HTTP 查询到配置异常或管理端重配异常（正常启动期配置错误直接抛异常阻止启动） |

工具内部 `ToolRuntimeError` 使用自己的字符串 code（`INVALID_ARGS`、`MEMORY_CONFLICT`、`MEMORY_PAGE_NOT_FOUND`、`MEMORY_UNAVAILABLE`）由工具框架渲染为工具错误结果，与 HTTP `ERROR_CATALOG` 并行不悖。同步更新 `tests/test_local_errors_parity.py` 的 `EXPECTED_CATALOG` 字面量（仅追加 5 个元组键值）。

---

## 13. 测试策略与独立验收锚点（先红后绿、禁止 skip、实现者不改题）

### 13.1 两层测试目录（全部 0 skip / 0 xfail）

1. **默认测试层 `tests/`**（`pyproject.toml` `testpaths=["tests"]` 覆盖，CI `backend`、`backend-windows`、`e2e` 与本地每次 `pytest` 都会运行）：
   - **绝不连接真实 5432 PG、绝不加载 `D:\Models` 真实模型文件**（CI runner 上没有它们）。
   - 业务逻辑测试：全部基于 `InMemoryMemoryRepo`（真实的独立内存仓储实现，执行全部校验与乐观锁规则）+ 假的 `llm` 调用替身（注入 `MemoryExtractor` 的 `llm_runner: Callable[[str, str], str] | None = None` 双参依赖，生产为 `None` 走真实 `FallbackExecutor`，单测传入返回固定 JSON 字符串的函数，直接测组批、提示词拼装、校验、重试反馈拼接、2 次失败写冷却、成功同事务翻转 `0→1`）+ 假的 `embedder`/`reranker`（确定性手算映射向量与固定分数表，断言检索顺序精确符合独立计算）。
   - ONNX 封装单元测试：`OnnxEmbedder` / `OnnxReranker` 传 `session=FakeSession`（`get_inputs()` 返回命名对象列表，`run()` 返回测试手写的 numpy 数组）、`tokenizer=FakeTokenizer`（返回带 `.ids`、`.attention_mask` 的固定对象），**精确断言传给 session.run 的 `feed` 字典键集合恰好是 `{"input_ids", "attention_mask"}`（绝不包含 `token_type_ids`）**、张量 dtype 为 `int64`、shape 正确、L2 归一化数值等于独立手算值、维度不符时抛 `RuntimeError`。
2. **真实 PG 集成层 `tests_pg/`**（**不在 `testpaths=["tests"]` 内**，由 Lead 配置 CI 专用 job 与本地收尾命令显式运行 `pytest tests_pg -q`）：
   - 真实连接环境变量 `BOOKFRIEND_TEST_PG_DSN`（CI 由 `postgres-integration` job 注入 `pgvector/pgvector:pg17` 容器连接串；本地由 Lead 指向独立测试库 `bookfriend_memory_test`——**绝不拿生产库 `bookfriend_memory` 跑测试**）；
   - 每个测试函数在独立临时 schema 或每次运行独立新建数据库/schema（推荐：`CREATE SCHEMA test_<uuid hex>`，`SET search_path TO test_<uuid>`，`ensure_schema` 在该 search_path 下建表，测试结束 `DROP SCHEMA ... CASCADE` 清理），互不污染、可并行；
   - 覆盖：`PgMemoryRepo` 全部 SQL、`ON CONFLICT` 幂等、游标 `GREATEST` 不倒退、`apply_extraction_result` 中途抛错**整事务回滚**（wiki 没写一半、消息 `memory_processed` 仍是 `0`）、`origin='explicit'` 行级保护、乐观锁 `version` 冲突回滚、HNSW 索引存在且向量检索排序与余弦手算一致、`SET LOCAL hnsw.iterative_scan` 生效、跨书过滤召回充足、向量参数 `%s::vector` 类型正确、`stats_snapshot` 计数精确。

### 13.2 独立验收测试锚点（Lead 在开工 M0 组织 verifier 按本节先写 `tests/acceptance/test_memory_*_contracts.py` 跑出先红）

Codex **只许运行**这些验收文件，**严禁修改**它们。每组验收通过条件：该包新增验收全绿 + 之前已通过的所有验收与默认 `pytest` 回归全绿。最低覆盖以下断言锚点（期望值独立字面量）：

- **配置与 DDL（P1.1）**：`MemorySettings.from_mapping({"BOOKFRIEND_MEMORY_ENABLED": "true", "BOOKFRIEND_MEMORY_PG_PASSWORD": ""})` 构造成功（允许空密码待 attach 校验），且 `check_runtime_ready(settings)` 对空密码抛 `MemoryConfigError`；`enabled=true` 且缺 PG 密码 env 时 `MemorySettings.from_env` 抛 `MemoryConfigError`；`enabled=false` 时 `from_env` 不要求密码；`BOOKFRIEND_MEMORY_PG_PORT="abc"` / `BOOKFRIEND_MEMORY_TURN_THRESHOLD="0"` 抛 `ValueError`（不静默回默认）；`BOOKFRIEND_MEMORY_ENABLED="maybe"` 抛 `ValueError`；DDL 中 `memory_conversations` 含 `CHECK (memory_processed IN (0, 1))` 与 `UNIQUE (session_id, seq)`；`user` scope 带 `book_id` 写入 PG 抛完整性错误（PG 测试层）。
- **对账（P1.1）**：用临时目录写一份模拟 JSONL：含 `runtime-context` 注入消息、真人用户消息、带 `tool-call` 的播报（`kind` 必须为 `"progress"`）、纯工具调用无 text（不落库）、正式回复（`kind="reply"`）、未闭合末尾回合（**未见到 `turn/end` 前不得落库，游标也不推进过最后闭合 `turn/end` 的 seq**）、`origin="subagent"` 整个文件跳过。调用两次 `reconcile_all` 第二次新增行数为 `0`（幂等）。
- **事务与 wiki（P1.2）**：`explicit_upsert` 同 `(scope, book_id, title)` 两次调用返回同一 `id` 且第二次 `created=False`、`origin='explicit'`、`version=2`；`apply_extraction_result` 对 `explicit` 页执行 `update` 抛保护异常且**本批其他合法 `create` 也一起回滚、消息 `memory_processed` 仍为 `0`**；`expected_versions` 过期时抛冲突；`get_page` 跨 `book_id` 访问抛 `MemoryPageNotFoundError`。
- **校验器（P1.3）**：至少 12 个独立用例覆盖 `schema_version=True`（布尔）拒绝、`book_id` 偷换成别的书拒绝、`create` 超 `B_SUMMARY_MAX_CHARS` 拒绝、`update` 未提供全文的 `page_id` 拒绝、改 `explicit` 拒绝、同一 `page_id` 同批 2 次 `update` 拒绝、剥离 ```` ```json ```` 围栏成功、含解释性前言导致 `json.loads` 失败时（仅围栏外前言不剥离）拒绝并返回非空 `reasons` 列表（说明：只剥整段围栏，不接受前言闲聊，逼迫 B 只输出 JSON）。
- **组批与 worker（P1.3）**：不同 `book_id` 的消息绝不混进同一批；未达 `turn_threshold` 非 manual 不调用 `llm_runner`（调用计数器 `== 0`），manual 时调用并处理；`llm_runner` 第 1 次返回坏 JSON、第 2 次返回合法 JSON 时成功且第二次收到的 prompt 含 `<retry_feedback>` 和错误文本；2 次全失败写入 `cooldown`、消息仍为 `0`、紧接着非 manual 再跑 `llm_runner` 调用计数不再增加。
- **ONNX 封装（P1.4）**：断言 `feed.keys()` 严格为 `input_ids`/`attention_mask`；fake session 输出 shape `[2, 1792]` 非单位范数向量时归一化后手算内积断言接近 1（误差 `<1e-6`）；输出维度为 `1024` 时抛 `RuntimeError`；reranker 校验 `logits` shape 不符抛错。
- **BM25 与 RRF（P1.4）**：构造 4 条手写文本消息，其中 2 条属 `book-A`、2 条属 `book-B` 且 `book-B` 的 BM25 分数刻意更高，`restrict_to_book=True, book_id_filter="book-A"` 时**只返回 `book-A` 的 2 条**（验证先过滤后 Top K）；`corpus_version` 变化后下次检索立即能搜到新插入词；RRF 用 2 路固定名次独立按 `1/(60+rank)` 手算断言融合后排序；rerank 重排分数与 RRF 顺序相反时最终顺序**以 rerank 分为准**（用独立字面量分数断言精确排序）；`limit=0` 或 `limit=99` 抛 `MemoryInvalidInputError` 不静默截断。
- **工具与目录（P1.5）**：`build_memory_tools(box)` 返回 3 个工具且 `NOVEL_TOOL_NAMES`/书友 `tool_filter` 放行 `read_wiki_page`、`save_memory`、`search_conversation`；`read_wiki_page` 跨书读返回工具错误码 `MEMORY_PAGE_NOT_FOUND`；存储抛异常时工具返回 `MEMORY_UNAVAILABLE` 错误结果**而不是空 hits**；`save_memory` 成功后（用带状态的内存 fake service 或真实 `WikiStore`+`InMemoryMemoryRepo`）目录快照文本立即包含新页标题；目录从非空变空时 `render` 返回非空“以本份为准”快照（不残留旧目录）；`box.service is None` 且 enabled 时目录返回非空读取失败宣告文本；`enabled=false` 时目录返回空串；`POST /api/memory/extract` 非法 body/参数按 `MEMORY_INVALID_INPUT` 400；HTTP `/api/memory/status` disabled 200 含 `enabled:false`，enabled+fake service 200 字段齐全；其他端点在 disabled/未就绪时返回 503 `MEMORY_UNAVAILABLE` 统一错误信封。

---

## 14. 交付汇报格式（Codex 每包结束必须输出）

1. `## AGENTS 规范确认`（从磁盘根 `AGENTS.md` 复述 5 条具体规则，证明真读过）；
2. `## 改动文件清单`（逐个列出新建/修改文件路径，声明未触碰白名单外文件、未执行 git 写命令）；
3. `## 测试与验证结果`（贴真实运行的命令与 pytest 计数，失败未修的如实写明，绝不谎报全绿）；
4. `## 已知边界与问题`（写清楚接口确认结果如 `GenerateOptions.purpose` 允许值、`.env` 加载方式、`NovelLibrary` 书名方法名及任何实现中发现与 Spec 不一致的点；Spec 有错时停下来在报告中提出，**不擅自偏离契约也不偷偷简化实现**）。
