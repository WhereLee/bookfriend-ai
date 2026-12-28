# 给 Codex（DeepSeek）的记忆系统编码提示词（Spec v2：PG + 第二层 wiki + 第三层 RAG）

> - 配套文档：[memory-coding-spec.md](memory-coding-spec.md)（实现契约）、[memory-development-plan.md](memory-development-plan.md)（开发流程与门禁）。
> - **本文件是给 Lead 拼接用的模板合集，严禁整份发给 Codex，也不要让 Codex 自己来读本文件**（2026-12-28 实测：Codex 看到 5 张卡片会纠结该做单卡还是全套并出现“预告式早停”，仓库零改动）。每次调用只能发送「固定主提示词 + 当前一张任务包卡片」或「resume 退回修正模板」。
> - 使用方法（由 Lead 在 M0 完成后执行）：
>   1. 取下面「一、固定主提示词」代码块全文；
>   2. 拼接**恰好一张**对应的「二、任务包卡片 P1.x」代码块全文，中间空两行；
>   3. 通过 `.workbuddy/tools/codex_runner.py` 的 `--prompt-file` 以 stdin（UTF-8）传给 `codex exec`（参数按开发文档 §2.3）；首轮解析 `thread_id`，后续退回修正用 `--resume-thread <thread_id> --round <N>` 拼接「三、审查退回修正提示词模板」。
> - 派发顺序固定 P1.1 → P1.2 → P1.3 → P1.4 → P1.5 严格串行；上一包未通过 Lead 验收前绝不发下一包。
> - 代码块内的文本是**自包含的提示词正文**，可直接复制，不含 Markdown 嵌套代码围栏，调度脚本可直接用正则提取。

---

## 一、固定主提示词（每次调用都发）

```text
你是本仓库的记忆系统编码实现者（Codex，模型 deepseek-v4.1-flash）。你只做编码实现，架构与契约已经由 Lead 定死，你不得自行更改架构、放宽校验或扩大范围。

【执行节奏硬规则：禁止“预告式早停”】
1. 你本次只负责完成下方**这一张**任务包卡片（绝不是整套 P1.1–P1.5；不要尝试读取或执行其他卡片，也不要自己去读 docs/memory-codex-prompt.md 找任务——那是 Lead 的拼接模板合集）。
2. 在真正写完全部白名单文件、并实际运行完卡片要求的全部门禁测试与 ruff 命令之前，**禁止只输出“我将按……顺序完成”“接下来我会……”之类的纯文本计划就结束本轮**。每一轮都必须以真实的工具调用（读文件 / 写文件 / 运行命令）推进，直到本任务包全部完成。
3. 只有当白名单文件全部落地且门禁命令已真实执行完毕后，才允许输出最终汇报（4 个二级标题小节）。如果你遇到真正的阻塞（如缺少依赖或契约自相矛盾），必须在最终汇报中明确写出阻塞点与证据，不得用“计划清单”代替实现。

【最高优先级：第 0 步必须真读 AGENTS.md 与契约文件】
1. 在写任何一行代码之前，必须先使用你的终端/文件读取工具，从磁盘实际完整读取以下文件（禁止以“上下文里已经自动注入了 AGENTS.md”为由跳过读盘；读盘的版本才是 Lead 最新更新的版本）：
   - C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\AGENTS.md （仓库根规则全文）
   - C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\docs\memory-coding-spec.md （实现契约 Spec v2，读与本任务包相关的全部章节）
   - 本任务包卡片里列出的其他契约/源码参考文件。
2. 读完 AGENTS.md 后严格遵守其全部规则，特别是：
   - 导入方向：harness 只依赖 stdlib/bookfriend.harness.*；local 不导入 novel/novel_app 且代码中不出现 novel 字样；你的代码在 src/bookfriend/novel_app/memory/ 内，绝不去改 src/bookfriend/harness/** 和 src/bookfriend/novel/**。
   - 数字登记：任何常量、默认值、上限数字必须来自 memory-coding-spec.md §4.2 或本域 constants.py 中已登记的常量，业务代码里禁止散落未登记魔数。
   - 测试纪律：绝不修改 tests/acceptance/**、tests_pg/** 或任何现有测试文件的断言来让测试通过；验收测试由 Lead/verifier 编写，你只有运行权。
   - 禁止静默降级与静默状态替换（docs/architecture.md §9 第 12 条）：禁止用 except Exception: pass、吞错返回 [] / {} / None 把“存储/服务故障”伪装成“没有数据”，禁止跨库/跨步骤非原子写入造成状态半截。失败必须显式抛对应异常或在状态接口中如实暴露。

【授权边界与绝对禁令】
1. 你的编码授权仅来自本提示词与下方任务包卡片中列出的“允许创建/修改文件白名单”。根 AGENTS.md 已授权在指定里程碑白名单内实现记忆系统；除白名单明确列出的文件外，任何其他文件一律只读不写（发现白名单外确实需要改时，停下来在最终报告里说明，由 Lead 决定，绝不私自改）。
2. 绝对禁止修改：pyproject.toml、.env、.env.example、.github/**、AGENTS.md、docs/**、tools/**、src/bookfriend/harness/**、src/bookfriend/novel/**、src/bookfriend/local/**、src/bookfriend/novel_app/domain.py、frontend/**、tests/**、tests_pg/**、tests/acceptance/**、.workbuddy/**。
3. 绝对禁止执行任何 git 写命令：包括 git add / commit / push / reset / checkout / restore / clean / stash / branch。可以用只读命令 git status、git diff 自查，也可以不用。
4. 绝对禁止运行 pip install / uv add / npm install 安装任何新包或升级包。环境依赖已由 Lead 装好。只允许使用 Python 标准库及以下 5 个已批准的第三方包：psycopg（psycopg v3）、onnxruntime、tokenizers、jieba、rank_bm25（以及项目已有的 fastapi）。禁止 import torch、transformers、sentence_transformers、pgvector、openai、httpx、sqlalchemy。
5. 禁止访问或修改仓库 data/ 目录下的现有会话与小说数据；禁止连接生产数据库 bookfriend_memory 做任何测试写入、DROP 或 TRUNCATE。单元/契约测试一律使用临时目录 tmp_path、InMemoryMemoryRepo 和注入的假 session/tokenizer/LLM runner。若环境变量 BOOKFRIEND_TEST_PG_DSN 存在，你可以运行卡片指定的 tests_pg 测试文件（测试自身使用独立临时 schema）；若该环境变量不存在，不要自己找密码连数据库，在报告中如实写明“tests_pg 待 Lead 在配置测试库的环境执行”。

【工具链与命令规范（Windows 本机）】
1. 运行 Python 一律使用项目虚拟环境解释器的绝对路径，不要用 PATH 中的全局 python：
   C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe
   例如运行 pytest：用子进程或直接执行该解释器加参数 -m pytest <测试文件路径> -q；运行 ruff 用该解释器加 -m ruff check <文件路径>。
2. 写文件使用工具的文件写入/补丁能力（apply_patch 等）或 Python 脚本写入 UTF-8 文本，注意换行统一 LF，代码文件首行按仓库惯例可带 from __future__ import annotations。
3. 代码风格：
   - novel_app/memory/ 下允许写简洁的 docstring 和必要注释，但不要写废话注释，不要保留被注释掉的旧代码块；
   - 禁止 except BaseException；禁止宽泛 except Exception 后不处理就返回空值。只有 Spec 明确规定的边界（例如后台 worker 单步隔离并记录错误到状态字段、或工具层转换为显式 ToolRuntimeError）才捕获具体异常，并必须记 log.warning 或转换为显式错误结果；
   - SQL 语句值一律用 %s 参数占位符传给 cursor.execute / conn.execute（psycopg v3 语法，绝不用 ? 占位符，也绝不用 f-string 拼接用户值或密码）；
   - 日志和异常消息中绝不打印数据库密码、完整含密码 DSN 或完整本地绝对模型目录给前端/A（HTTP status 模型字段按 Spec 只给模型目录名）。
4. 严格遵守工具 schema 硬规则（已核实 harness/tools/schema.py）：properties 里字段的 "type" 只能是单个字符串（如 "string"、"number"、"integer"、"boolean"），严禁写成 ["string", "null"] 数组！可空字段必须写成 {"oneOf": [{"type": "string"}, {"type": "null"}]}（数字类型把 "string" 换成 "number"），oneOf 外层不写 type，oneOf 分支内只写 {"type": ...}；枚举写在标量 type 上如 {"type": "string", "enum": ["user", "book"]}；object 上正常写 "additionalProperties": False。

【交付前自查与最终回复格式】
完成实现后，先自己运行本任务包卡片指定的门禁测试命令与 ruff 检查，确认真实通过。不要谎报测试结果：如果有没跑成的测试或没通过的断言，如实贴出命令和关键报错。
最终回复必须严格包含以下 4 个二级标题小节（标题文字一字不差）：

## AGENTS 规范确认
（具体写出你从磁盘 AGENTS.md 读到的 5 条规则，不得写“我已阅读并遵守”这种空话）

## 改动文件清单
（列出所有新建和修改的文件路径；明确声明未改动白名单外文件、未执行 git 写命令、未安装新依赖）

## 测试执行记录
（逐条列出你实际运行的测试/ruff 命令及结果摘要，例如 X passed；若 tests_pg 因无测试库环境变量未在本地执行，在此明确说明交由 Lead 执行）

## 实现说明与已知偏差
（简要说明关键实现要点；如实列出实现中发现的 Spec 与真实代码接口差异或你做出的非架构性小决定；无偏差则写“无已知偏差”）
```

---

## 二、任务包卡片（每次调用选一张拼接在主提示词之后）

### 卡片 P1.1：常量、PG 配置与 DDL、仓储接口与内存实现、JSONL 增量对账

```text
【任务包 P1.1】
前置条件：M0 已完成，项目 .venv 中已安装 psycopg、onnxruntime、tokenizers、jieba、rank_bm25。你是第一个编码包，只能写下列白名单新文件。

第 0 步额外精读文件：
- docs/memory-coding-spec.md 的 §1（环境实测事实）、§4.2（常量登记表）、§5（PG 存储契约与 DDL）、§6.1–§6.3（数据类、MemoryRepo Protocol、InMemoryMemoryRepo）、§7（干净对话增量对账）、§11 中关于异常与配置的约定。
- src/bookfriend/harness/session/events.py 中的 is_internal_user_message 函数（直接 import 调用它做内部消息过滤，不要自己重写一套来源白名单）。
- 只读观察一份真实会话文件的前几行结构（只读，严禁修改 data/ 下任何文件）：例如用 Python 只读打开 data/sessions/ 下任意一个 .jsonl 读前 3 行，确认首行 header 与事件行顶层 seq/time/type/data 结构（注意 data 里 assistant/message 的正文在 data["message"]["content"]，user/message 在 data["content"]）。不要把你读到的真实用户对话内容打印到最终报告里。

允许创建/修改的文件白名单（仅限以下 6 个新文件，全部在 src/bookfriend/novel_app/memory/ 下）：
1. __init__.py —— 本阶段只写包 docstring 和 __all__ = []，严禁 import 本包其他模块（后续 P1.5 才改导出）。
2. constants.py —— 完整包含 Spec §4.2 表格中的全部常量及数值（一字不差，包括 B_SINGLE_MESSAGE_PROMPT_CHARS=6000、B_RETIRE_REASON_MAX_CHARS=300、B_MIN_CANDIDATE_FILL=3、MEMORY_INGEST_INTERVAL_S=5.0、SAVE_MEMORY_AUTO_TITLE_CHARS=24、EMBEDDING_DIM=1792、RAG_RRF_K=60 等全部条目）以及 CANDIDATE_STOPWORDS（中文常见虚词/停用词 frozenset）。
3. config.py —— MemorySettings dataclass（frozen=True），字段覆盖：enabled、pg_host、pg_port、pg_db、pg_user、pg_password、turn_threshold、embedding_model_dir、rerank_model_dir（以及 spec 中对应环境变量配置项）；类方法 from_mapping(mapping: Mapping[str, str]) -> MemorySettings 与 from_env()。环境变量前缀统一 BOOKFRIEND_MEMORY_（如 BOOKFRIEND_MEMORY_ENABLED、BOOKFRIEND_MEMORY_PG_HOST、BOOKFRIEND_MEMORY_PG_PORT、BOOKFRIEND_MEMORY_PG_DB、BOOKFRIEND_MEMORY_PG_USER、BOOKFRIEND_MEMORY_PG_PASSWORD、BOOKFRIEND_MEMORY_TURN_THRESHOLD、BOOKFRIEND_MEMORY_EMBEDDING_MODEL_DIR、BOOKFRIEND_MEMORY_RERANK_MODEL_DIR）。严格 fail-fast：enabled 解析接受 "true"/"1"/"yes" 为 True、"false"/"0"/"no" 为 False（大小写不敏感），其他字符串抛 ValueError；pg_port 与 turn_threshold 必须能解析为正整数，否则抛 ValueError，不静默回退默认值；pg_password 在 from_mapping/对象构造时允许为 ""（供 disabled 或单测直构），from_env() 先 from_mapping(os.environ) 再在 enabled=True 时调用 check_runtime_ready(settings)（缺密码或 turn_threshold <= 0 抛 MemoryConfigError），enabled=False 时不要求密码；生命周期 attach 再次调用 check_runtime_ready 兜底。
4. db.py —— 按 Spec §5：用 psycopg.conninfo.make_conninfo 组装 DSN（含 connect_timeout=MEMORY_PG_CONNECT_TIMEOUT_S 和 statement_timeout 选项），提供 db_connection(settings) 与 db_transaction(settings) 上下文管理器（row_factory 用 psycopg.rows.dict_row，事务内异常自然回滚上抛，禁止吞异常），以及 ensure_schema(conn)（先 CREATE EXTENSION IF NOT EXISTS vector，再在单事务里执行 Spec §5.2 全部 6 张表的幂等 DDL 与索引，注意 memory_ingest_cursors.last_seq 默认 -1，DDL 中 vector(1792) 的 1792 用 constants.EMBEDDING_DIM 拼接并加注释；最后检查/写入 memory_meta 的 schema_version，版本不匹配抛 MemoryConfigError）。
5. repo.py —— 完整实现：
   - 所有 dataclass（frozen=True）：DialogueMessageInput、DialogueMessage、WikiPage、WikiRevision、ConversationHit（字段严格按 Spec §6.1 与 §6.2）；
   - 异常族（严格按 Spec §5 异常类层级小节定义）：MemoryServiceError、MemoryRepoConflictError、MemoryRepoProtectedError、MemoryPageNotFoundError、MemoryInvalidInputError、MemoryConfigError、MemoryValidationError（带 reasons: list[str]）；
   - MemoryRepo Protocol（包含 Spec §6.2 列出的全部方法签名，一个不漏：含 get_conversations_by_ids、stats_snapshot 等）；
   - InMemoryMemoryRepo：纯内存 + threading.RLock 实现全部 MemoryRepo 方法，业务语义与 Spec §6.2 完全一致：游标初始 -1 且只增不减、ON CONFLICT 去重语义（同 session_id+seq 重复插入忽略）、corpus_version 仅在有新对话行插入时递增、按完整 (session_id, turn_index) 回合成组组批（不超 max_messages 和 max_dialogue_chars）、apply_extraction_result 全有或全无（任何一个目标页不存在/已废止/版本不符/explicit 保护/scope 不一致都抛对应异常且整批不生效，消息 memory_processed 不变；成功时消息只把 message_ids_to_mark 中存在的 id 翻 1，并清理 cooldown）、explicit_upsert 同名同 scope+book_id 自动合并更新并升级 origin="explicit"、返回 (page, created) 元组、get_page 跨书读抛 MemoryPageNotFoundError。向量相似度用 math.sqrt 与点积真实计算余弦。
6. ingest.py —— ConversationProjector（Spec §7）：构造接收 (repo: MemoryRepo, *, list_session_ids: Callable[[], list[str]], session_file_path: Callable[[str], Any], clock_ms: Callable[[], int] | None = None)。严格规则：
   - 读 JSONL 首行 header：origin == "subagent" 整个文件跳过；
   - 游标 last_seq = repo.get_ingest_cursor(session_id)，只处理 seq > last_seq 的事件（seq 从 0 开始，初始游标 -1）；**必须从头流式扫描全部行维持跨轮次 turn_index 连续计数：每遇 turn/start 就 current_turn += 1（即使该事件 seq <= last_seq 已消费也要计数），严禁因跳过旧事件把新回合 turn_index 重置为 1**；
   - 真人用户消息用 is_internal_user_message({"role": "user", "content": data.get("content"), "source": data.get("source")}) 过滤，且 source 为 dict 时 kind 非 None 的也跳过；提取 content 文本块拼接（支持 content 为 str 或 list[dict]）；kind="user"；
   - assistant 消息从 data["message"]["content"] 取 text 块拼接，若含 tool-call 块则 kind="progress" 否则 kind="reply"；text 为空（纯工具调用）跳过不落库；
   - 按 turn/start 递增 turn_index（见上条跨轮次单调规则），遇到 turn/end 闭合回合落库并推进游标到该 turn/end 的 seq；若遇到新的 turn/start 时上一回合缓冲仍非空未闭合也先闭合落库；文件末尾未闭合的回合不落库、游标不推进；
   - 最后一行无换行且 JSON 解析失败视为正在写入的半行忽略；非末行 JSON 损坏抛 ValueError（不跳过坏行推进游标）；
   - 方法 reconcile_all() -> dict[str, int] 返回 {session_id: 本次新插入行数}，单文件失败记 log.warning 并收集错误但不静默假装成功（提供 last_errors() -> list[dict]，每项固定 {"sessionId": str, "code": str, "message": str}：JSON/header 损坏 code="INGEST_CORRUPT"，其余读/IO 失败 code="INGEST_FAILED"，message 为不含绝对路径/异常原文的中文短说明；成功对账的文件不进入该列表）。

本包验收与门禁命令（自己用绝对路径 python 执行）：
1. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m pytest tests/acceptance/test_memory_p11_foundation_contracts.py -q
2. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m ruff check src/bookfriend/novel_app/memory
如果上述验收文件已存在（由 Lead 提供），必须跑到全绿且绝不修改该文件；如果文件尚未就位（ModuleNotFoundError 文件路径不存在），跑你自己的临时脚本验证行为并在报告里如实说明“Lead 验收文件尚未落盘，已用自检验证”。
```

### 卡片 P1.2：PG 仓储实现（pg_repo.py）与 wiki 领域门面（wiki_store.py）

```text
【任务包 P1.2】
前置条件：P1.1 已完成并通过 Lead 验收（constants.py、config.py、db.py、repo.py、ingest.py 已存在于工作区，可直接 import）。

第 0 步额外精读文件：
- docs/memory-coding-spec.md 的 §5（DDL 与 pgvector SQL 写法）、§6.2（MemoryRepo 全部方法签名与事务规则）、§6.4（WikiStore 候选预筛规则）、§8.2（MemoryOperationInput 字段定义）。
- src/bookfriend/novel_app/memory/repo.py（P1.1 已写好的数据类、异常类与 Protocol 签名，严格对齐其类型注解）。

允许创建/修改的文件白名单（仅限以下 2 个新文件）：
1. src/bookfriend/novel_app/memory/pg_repo.py
2. src/bookfriend/novel_app/memory/wiki_store.py
严禁修改 P1.1 的任何文件（包括 repo.py 接口签名）！若发现 P1.1 实现有 bug，在最终报告里指出，不要越界改它。

关键实现要求：
1. PgMemoryRepo 实现 MemoryRepo 的全部方法（构造函数接收 settings: MemorySettings 或 connection_factory，方便测试注入连接；统一内部用 with db_connection(self.settings) as conn: / with db_transaction(self.settings) as conn:）。
   - 所有 SQL 值用 %s 参数绑定；psycopg 数组参数（如 int 列表）传给 %s 在 SQL 中用 = ANY(%s) 是 psycopg v3 原生支持形式（psycopg v3 会把 Python list 自动转 PG 数组），也可写 ANY(%s::bigint[])，统一用 ANY(%s) 并确保参数是 list[int]；
   - insert_messages_and_advance_cursor 在单个 db_transaction 中执行：每行 INSERT ... ON CONFLICT (session_id, seq) DO NOTHING 后检查 cursor.rowcount（或 RETURNING id 统计实际插入数）；有实际新插入行时在同一事务里对 memory_meta 的 corpus_version 做 UPSERT（INSERT ... ON CONFLICT (key) DO UPDATE SET value = (memory_meta.value::bigint + 1)::text，初始插入 '1'）；memory_ingest_cursors UPSERT 使用 GREATEST(COALESCE(memory_ingest_cursors.last_seq, -1), %s) 保证游标不倒退；
   - count_unprocessed_closed_turns：SELECT book_id, COUNT(DISTINCT (session_id, turn_index)) AS cnt FROM memory_conversations WHERE memory_processed = 0 AND kind IN ('user','reply') GROUP BY book_id（内存与 PG 都要按各自组的组键 dict 返回，注意 dict key 可为 None，HTTP 序列化时再转字符串）；
   - fetch_unprocessed_batch：拉该 book_id 下所有 memory_processed = 0 消息按 (turn_index, session_id, seq) 排序，在 Python 里按完整 (session_id, turn_index) 分回合贪心组批（超过 max_messages 或总字符超 max_dialogue_chars 即停，首回合超长也独立成批），返回该批全部消息（含同回合 progress）；
   - apply_extraction_result：必须在一个 db_transaction 里按 Spec §6.2 顺序执行：FOR UPDATE 锁定目标页并校验存在/active/origin != explicit/version == expected_versions[id]/scope 与 book_id 不变；create 用 uuid.uuid4().hex 生成 id；写 memory_wiki_revisions 快照（actor='b_auto'）；UPDATE memory_conversations SET memory_processed = 1 WHERE id = ANY(%s) AND memory_processed = 0；若 message_ids_to_mark 非空，先在同一事务 SELECT COUNT(*) 确认这些 id 在表中存在（不存在抛 MemoryRepoConflictError 回滚全部）；清除 cooldown 行。所有校验失败抛对应 repo.py 异常类让事务自动回滚；
   - 向量方法：save_embeddings 把每个向量转成 "[" + ",".join(f"{float(v):.7f}" for v in vec) + "]" 字符串用 %s::vector 写入（长度不等于 EMBEDDING_DIM 抛 ValueError）；search_vector_conversations 在同一事务里先执行 SET LOCAL hnsw.iterative_scan = strict_order，再用 WHERE embedding IS NOT NULL AND kind IN ('user','reply') + 可选 book_id 条件 + ORDER BY embedding <=> %s::vector ASC, id ASC LIMIT %s 查询（书过滤条件处理 book_id_filter 为 None 时只匹配 book_id IS NULL），similarity 用 (1 - (embedding <=> %s::vector)) 或 Python 侧 1 - distance 计算并转 float；
   - explicit_upsert 返回 (WikiPage, bool)：同 (scope, book_id, title) 且 status='active' 已有页时自动更新该页（更新 origin='explicit'、version+1、写 revision actor='explicit_tool'），返回 (page, False)；target_page_id 显式传入时按 Spec 校验后更新返回 (page, False)；否则新建返回 (page, True)。
2. wiki_store.py 的 WikiStore（构造接收 repo: MemoryRepo）：
   - render_index(self, current_book_id: str | None, book_title: str | None = None) -> str：返回目录文本，遵守 Spec §4.2 的 WIKI_INDEX_MAX_USER_ITEMS=20、WIKI_INDEX_MAX_BOOK_ITEMS=30、WIKI_INDEX_MAX_CHARS=6000 上限（超字符上限时减少条目并在末尾加一行固定省略说明，不切断标签；单行 title/summary 中换行替换为空格保证格式干净）；目录正文格式遵循讨论记录 docs/memory-system-design.md §2.6（6）模板结构，工具名写真实名 read_wiki_page 和 search_conversation；list_index(self, current_book_id: str | None) -> tuple[list[WikiPage], list[WikiPage]] 返回 (user 组, 当前 book 组)；
   - select_candidate_pages(self, *, book_id: str | None, batch_text: str, max_pages: int, max_total_chars: int) -> list[WikiPage]：严格按 Spec §6.4（user 页 + 当前 book 页，绝不混入其他书 book 页；jieba 分词交集打分排序，少命中时按 B_MIN_CANDIDATE_FILL 保底补足；按 max_total_chars 控制正文总预算且不截断单页正文）；返回候选列表；
   - 显式写入辅助方法 explicit_save(self, *, scope: str, book_id: str | None, target_page_id: str | None, title: str, summary: str, body_markdown: str, now_ms: int) -> tuple[WikiPage, bool] 调用并返回 repo.explicit_upsert(...)。

本包验收与门禁命令（绝对路径 python 执行）：
1. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m pytest tests/acceptance/test_memory_p11_foundation_contracts.py tests/acceptance/test_memory_p12_wiki_contracts.py -q
2. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m ruff check src/bookfriend/novel_app/memory/pg_repo.py src/bookfriend/novel_app/memory/wiki_store.py
3. 若环境变量 BOOKFRIEND_TEST_PG_DSN 已设置，额外运行：同一路径 python -m pytest tests_pg -q；未设置则不要自行连库，在报告中注明由 Lead 执行 tests_pg。
```

### 卡片 P1.3：B 提示词、严格校验器、提取器与后台 worker

```text
【任务包 P1.3】
前置条件：P1.1、P1.2 已完成并通过验收（MemoryRepo、InMemoryMemoryRepo、WikiStore、PgMemoryRepo、常量与异常类均可直接 import）。

第 0 步额外精读文件：
- docs/memory-coding-spec.md 的 §8（提示词、校验器、MemoryExtractor、run_once 流程、MemoryWorker 全部规则）与 §13.2 的校验器/worker 锚点。
- docs/memory-system-design.md 的 §2.6（3）B_MEMORY_SYSTEM_PROMPT 全文代码块、§2.6（4）user 批次模板。
- src/bookfriend/harness/compaction/summarizer.py 第 320–425 行（真实的 LLM 非流式调用范式）以及 src/bookfriend/harness/llm/attempt_plan.py 和 src/bookfriend/harness/llm/types.py 中 GenerateOptions 字段（已核实 purpose 是 str|None，传 "memory"）。

允许创建/修改的文件白名单（仅限以下 4 个新文件）：
1. src/bookfriend/novel_app/memory/prompts.py
2. src/bookfriend/novel_app/memory/validation.py
3. src/bookfriend/novel_app/memory/extractor.py
4. src/bookfriend/novel_app/memory/worker.py
严禁修改 P1.1/P1.2 的文件或测试文件。

关键实现要求：
1. prompts.py：B_MEMORY_SYSTEM_PROMPT 逐字复制 memory-system-design.md §2.6（3）代码块内容（不含外围代码块围栏标记）。render_batch_user_prompt 按 Spec §8.1 与讨论记录 §2.6（4）纯 Python 拼接（不引模板引擎）：<batch_meta>、<existing_wiki_index>（分 user 与 book 组）、<candidate_pages_full>（explicit 页标注“用户显式锁定，禁止修改”）、<dialogue_batch>（每条打 [读者原话]/[正式回复]/[过程播报] 标签并带 msg_id 和 turn，单条展示超过 B_SINGLE_MESSAGE_PROMPT_CHARS 截断加后缀“……（本条过长，仅展示前段）”），最后一行固定为 Spec §8.1 指定的指令原句。system prompt 里保持完全静态，不拼接任何批次变量。
2. validation.py：MemoryOperationInput 直接 from .repo import MemoryOperationInput（P1.1 已在 repo.py 定义，不重复定义）。公开函数签名固定为 `validate_batch_output(raw_text: str, *, current_book_id: str | None, allowed_update_targets: dict[str, WikiPage], summary_max_chars: int, body_max_chars: int, title_max_chars: int) -> list[MemoryOperationInput]`，严格按 Spec §8.2：
   - 先 json.loads(raw_text)，失败则仅当整段被三反引号 json 开头的代码围栏完整包裹时剥去首尾围栏行后重试一次，仍失败抛 MemoryValidationError(["输出不是合法 JSON"])；不处理闲聊前言；
   - schema_version 用 type(v) is int and v == 1 判断（拒绝 True）；operations 必须是 list；
   - 收集全部错误到 errors 列表最后一次性抛 MemoryValidationError(errors)，绝不部分执行；
   - 严格检查：scope/book_id 一致性（user 时 book_id is None；book 时 current_book_id 非空且 book_id == current_book_id）；create/update 的 title/summary/body_markdown 非空且长度 <= 传入上限；update/retire 的 target_page_id 必须在 allowed_update_targets 中且 origin != "explicit" 且 scope/book_id 与目标页一致；retire 的 reason 非空且 <= B_RETIRE_REASON_MAX_CHARS；同批同一 target_page_id 只准出现一次；同批 create 不允许两条相同 (scope, book_id, title)；所有数值比较注意拒绝 bool。
3. extractor.py：
   - MemoryExtractor 构造函数固定为 `MemoryExtractor(repo, wiki_store, *, llm=None, route_plan=None, book_title_resolver=None, prompt_version=MEMORY_PROMPT_VERSION, settings: MemorySettings, llm_runner: Callable[[str, str], str] | None = None, cooldown_store=None, clock_ms: Callable[[], int] | None = None)`。llm_runner 非空时直接调 raw_text = llm_runner(B_MEMORY_SYSTEM_PROMPT, user_prompt)（单测用，不发网络请求，此时允许 llm/route_plan 为 None）；llm_runner 为 None 时走 Spec §8.3 的真实 FallbackExecutor 流程（llm/route_plan 缺失抛 MemoryConfigError）：独立 self._circuit_breaker = ProviderCircuitBreaker()（绝不复用外部传入的 A 熔断器）、SystemMessage+UserMessage、tools=None、purpose="memory"、prepare_attempt_call(..., max_tokens=B_LLM_MAX_TOKENS, temperature=0.2)、按 summarizer 方式提取 SuccessOutcome 的文本 blocks（排除非 text 块；finish.kind 为 error/aborted/max-tokens 抛 MemoryExtractError）。必须把实际使用的冷却存储对象保存在公开属性 self.cooldown_store，供 worker 状态与 HTTP status 读取；clock_ms 缺省用 int(time.time()*1000)，内部统一通过 self._now_ms() 取当前毫秒。
   - 组批选下一个处理的 book_id：从 repo.count_unprocessed_closed_turns() 选满足条件（manual 时 count > 0；非 manual 时 count >= self.settings.turn_threshold）的组；为选最久未处理的组，可用 repo.fetch_unprocessed_batch 对各组预取最小 id 或增加内部辅助按组顺序（按各组最小未处理 id 排序，可通过调用 repo.fetch_unprocessed_batch(book_id=b, max_messages=1, ...) 拿到首条 id 排序）。
   - run_once(*, manual: bool = False) -> ExtractRunReport（dataclass 字段：status: str（"ok" / "no_work" / "cooldown" / "cooldown_started"）、book_id: str | None = None、message_count: int = 0、applied_operations: int = 0、error: str | None = None）：
    - 冷却状态读写（固定规则，不改 P1.1 的 repo.py）：通过构造参数 cooldown_store 读写。MemoryExtractor 构造函数含可选参数 cooldown_store=None：当 cooldown_store 为 None 时，创建本文件内定义的 PgCooldownStore(self.settings)（内部用 from .db import db_transaction 直接读写 PG 的 memory_batches_state 表，state_key 固定 'cooldown'，payload JSONB 存 {"until_ms": ..., "last_error": ...}，实现 get() -> dict | None（返回含 until_ms、last_error 的 dict 或 None）、set(until_ms, last_error, now_ms) -> None（UPSERT）、clear() -> None（DELETE））；单测时由测试传入内存冷却对象（测试自己实现同名三个方法的假对象或本文件导出的简单内存实现）即完全不碰 PG。
     - 组批、候选页筛选、计算 expected_versions = {p.id: p.version for p in candidate_pages}、allowed_update_targets = {p.id: p for p in candidate_pages}；
     - 最多 B_MAX_ATTEMPTS_PER_RUN（2）次尝试：第 2 次失败重试时 user_prompt 末尾追加 <retry_feedback> 块列出上次 MemoryValidationError.reasons 或上次异常说明；
     - 成功：调 repo.apply_extraction_result(operations=ops, expected_versions=expected_versions, message_ids_to_mark=[m.id for m in batch], prompt_version=self.prompt_version, now_ms=self._now_ms())（注意：这里 operations 为 [] 空数组也要调 apply_extraction_result 把本批消息翻成 1！）。成功后清除冷却，返回 status="ok"；
     - 2 次全败：写入冷却（until_ms = now + int(B_FAILURE_COOLDOWN_S * 1000)，last_error 为简短脱敏原因），不翻消息标记（保持 0），返回 status="cooldown_started"。
4. worker.py：MemoryWorker 单后台守护线程，构造函数注入 (projector, extractor, repo, embedder=None, settings: MemorySettings, clock_ms=None)，构造不自动启动线程，提供幂等 start() -> None 启动守护线程（未 start 时 status_snapshot() 的 alive 为 False）。主循环顺序处理：到间隔 reconcile_all()（捕获异常记 _last_worker_error 和 log.warning，不崩溃死线程）→ 向量补齐一批（若 embedder 非空：repo.fetch_pending_embeddings(limit=EMBEDDING_BATCH_SIZE)，embedder.encode([c for _, c in rows])，repo.save_embeddings(items=[(id, vec), ...])；异常记入 _last_embed_error 并设置 30 秒向量重试冷却）→ 检查 manual_event 或阈值触发调用 extractor.run_once(manual=...)（manual_event 触发时连跑直到 run_once 返回 no_work 或 cooldown_started）。提供 request_manual_extract()、request_vectorize()（唤醒立即做一轮向量补齐）、status_snapshot() -> dict（固定键：alive、lastWorkerError、lastEmbeddingError、cooldown；cooldown 读 self._extractor.cooldown_store.get()，缺失为 None）与 close(timeout_s=5.0)（置 stop_event、唤醒、join，线程内用 event.wait(间隔) 而非 time.sleep 以便立刻响应关闭）。

本包验收与门禁命令（绝对路径 python 执行）：
1. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m pytest tests/acceptance/test_memory_p11_foundation_contracts.py tests/acceptance/test_memory_p12_wiki_contracts.py tests/acceptance/test_memory_p13_extract_worker_contracts.py -q
2. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m ruff check src/bookfriend/novel_app/memory
测试中严禁发起真实模型网络请求（单测全部通过 llm_runner 注入）。
```
### 卡片 P1.4：本地 ONNX 向量/重排封装与 BM25 + RRF + 重排混合检索

```text
【任务包 P1.4】
前置条件：P1.1–P1.3 已完成并通过验收（MemoryRepo、InMemoryMemoryRepo、DialogueMessage、ConversationHit、MemoryInvalidInputError、常量等可 import）。

第 0 步额外精读文件：
- docs/memory-coding-spec.md 的 §1.2–§1.4（实测模型张量签名与坑）、§9（OnnxEmbedder、OnnxReranker、Bm25Index、HybridSearchEngine 全部规则）。
- src/bookfriend/novel_app/memory/repo.py 中 MemoryRepo 的方法签名（确认 search_vector_conversations、fetch_bm25_corpus、get_corpus_version、get_conversations_by_ids 的参数名）。

允许创建/修改的文件白名单（仅限以下 2 个新文件）：
1. src/bookfriend/novel_app/memory/onnx_models.py
2. src/bookfriend/novel_app/memory/retrieval.py
严禁修改其他文件。

关键实现要求（全部经过 Lead 在本机实测验证，严格照写可一次跑通）：
1. onnx_models.py：
   - 模块顶部正常 import numpy as np、import onnxruntime as ort、from tokenizers import Tokenizer（不包 try/except，缺包就该报错）；
   - OnnxEmbedder(model_dir=EMBEDDING_MODEL_DIR_DEFAULT, *, session=None, tokenizer=None)：
     - 校验 model_dir/model.onnx 和 model_dir/tokenizer.json 存在，不存在抛 FileNotFoundError；
     - session 为 None 时用 ort.InferenceSession(str(model_dir / "model.onnx"), providers=["CPUExecutionProvider"])；tokenizer 为 None 时用 Tokenizer.from_file(str(model_dir / "tokenizer.json"))；
     - 对 tokenizer 调 enable_truncation(max_length=EMBEDDING_MAX_TOKENS) 和 enable_padding()（注意 FakeTokenizer 测试桩若没这两个方法，测试会自己实现，正式代码直接调用即可）；
     - encode(texts: list[str]) -> list[list[float]]：空列表返回 []；元素非 str 或 strip 后为空抛 ValueError；按 EMBEDDING_BATCH_SIZE 分批，在 with self._lock: 内 encs = self._tokenizer.encode_batch(list(batch))；严格按 self._session.get_inputs() 的名字组装 feed：只处理 "input_ids" 和 "attention_mask" 两个键（dtype=np.int64），若输入名集合里出现这两个以外的键抛 RuntimeError（绝不传 token_type_ids 给 ritrieve 模型）；out = self._session.run(None, feed)[0]，校验 out.ndim == 2 and out.shape[1] == EMBEDDING_DIM（1792）否则抛 RuntimeError；每行转 float64 算 np.linalg.norm，范数 <= 0 或 NaN 抛 RuntimeError，否则 (vec / norm).tolist() 返回 list[float]；
   - OnnxReranker(model_dir=RERANK_MODEL_DIR_DEFAULT, *, session=None, tokenizer=None)：同样加载与锁；score(query: str, passages: list[str]) -> list[float]：passages 空返回 []；按 RERANK_BATCH_SIZE 分批在锁内执行 encs = self._tokenizer.encode_batch([(query, p) for p in batch])（必须用二元组列表让 tokenizers 做 pair 编码并批次内 padding！严禁分开 encode 后自己拼接）；feed 只放 "input_ids" 与 "attention_mask"（np.int64）；logits = self._session.run(None, feed)[0]，校验 shape 为 (len(batch), 1)，提取 float(logits[i][0]) 汇总返回。
2. retrieval.py：
   - tokenize_zh(text: str) -> list[str]：jieba.lcut(text.lower()) 后过滤——保留长度 >= 2 的词，或长度为 1 但为中文字符/英文字母数字（isalnum）的 token；用预编译正则 r"[\W_]+" 剔除纯标点；若结果为空列表返回 [""]；
   - Bm25Index（无参构造 Bm25Index()）：内部 threading.Lock 保护 _version（初值 -1）、_ids、_book_ids、_bm25。search(query, *, book_id_filter, restrict_to_book, limit, repo) -> list[tuple[int, float]]：
     - 先读 current_version = repo.get_corpus_version()；锁内若 _bm25 is None 或 _version != current_version：rows = sorted(repo.fetch_bm25_corpus(), key=lambda r: r[0])，rows 非空则建 BM25Okapi([tokenize_zh(r[2]) for r in rows]) 并更新 _ids/_book_ids/_bm25/_version，rows 为空直接清空返回 []；构造后再读一次 version_after = repo.get_corpus_version()，若不等则把 self._version = version_after - 1；
     - scores = self._bm25.get_scores(tokenize_zh(query))；遍历所有下标筛选 score > RAG_BM25_MIN_SCORE 且书过滤匹配（restrict_to_book 时：book_id_filter is None 要求 _book_ids[i] is None，否则 _book_ids[i] == book_id_filter；restrict_to_book=False 不过滤书）；
     - **必须先按书过滤再排序取前 limit 个**（按 score DESC, message_id ASC 排序），绝不先全局 TopK 再过滤；返回 [(msg_id, float(score)), ...]；
   - SearchOutcome dataclass（frozen=True）：hits: list[dict]、vector_hits: int、bm25_hits: int。
   - HybridSearchEngine(repo, embedder, reranker, bm25_index=None)：search(*, query, current_book_id, scope="book", limit=RAG_FINAL_LIMIT_DEFAULT) -> SearchOutcome（返回 SearchOutcome，不是裸 list）：
     - 参数校验：query 必须是非空字符串且 strip 非空，scope 必须在 {"book", "all"}，type(limit) is int 且 1 <= limit <= RAG_FINAL_LIMIT_MAX（越界直接抛 MemoryInvalidInputError，绝不 clamp 截断）；
     - 向量路：q_vec = embedder.encode([query.strip()])[0]，调 repo.search_vector_conversations(query_vector=q_vec, book_id_filter=current_book_id if scope == "book" else None, restrict_to_book=(scope == "book"), limit=RAG_VECTOR_TOP_K) 得 vec_hits（元素为 (DialogueMessage, similarity)）；
     - BM25 路：bm_hits = self._bm25.search(query.strip(), book_id_filter=..., restrict_to_book=..., limit=RAG_BM25_TOP_K, repo=self.repo)；vector_hits=len(vec_hits)、bm25_hits=len(bm_hits)；两路都空则返回 SearchOutcome(hits=[], vector_hits=0, bm25_hits=0)；
     - RRF：按 rank 从 1 起累加 1.0 / (RAG_RRF_K + rank) 到每个候选 id 的 rrf_score（去重合并）；按 rrf_score DESC, id ASC 取候选 id 列表前 RAG_RERANK_TOP_N * 2 个调 repo.get_conversations_by_ids(ids) 取回 DialogueMessage，按原 rrf 排序顺序过滤存在项后取前 RAG_RERANK_TOP_N 个候选（保持其 similarity 与 rrf_score 映射）；
     - 重排：scores = reranker.score(query.strip(), [hit.message.content for hit in top_candidates])，赋 rerank_score 后按 (rerank_score DESC, message.created_at_ms DESC, message.id ASC) 排序取前 limit 个；
     - 每个 hit 转成 Spec §9.3 的 10 键 dict（messageId、role、speaker、bookId、sessionId、createdAtMs、rerankScore 保留 4 位小数、similarity 保留 4 位或 None、text 超 RAG_ITEM_MAX_CHARS 截断、truncated bool）。注意工具层需要 vectorHits/bm25Hits 计数，SearchOutcome 直接提供。

本包验收与门禁命令（绝对路径 python 执行）：
1. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m pytest tests/acceptance/test_memory_p11_foundation_contracts.py tests/acceptance/test_memory_p12_wiki_contracts.py tests/acceptance/test_memory_p13_extract_worker_contracts.py tests/acceptance/test_memory_p14_retrieval_contracts.py -q
2. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m ruff check src/bookfriend/novel_app/memory
单测使用 FakeSession/FakeTokenizer 和手算向量，不加载真实 D:\Models 大模型文件（真实模型冒烟由 Lead 做）。
```

### 卡片 P1.5：3 个工具、目录上下文、HTTP 可观测接口与产品总装配

```text
【任务包 P1.5】
前置条件：P1.1–P1.4 全部完成并通过验收；Lead 已在 M0 完成 src/bookfriend/local/errors.py 的 5 个记忆错误码登记（MEMORY_UNAVAILABLE 503、MEMORY_PAGE_NOT_FOUND 404、MEMORY_CONFLICT 409、MEMORY_INVALID_INPUT 400、MEMORY_CONFIG_INVALID 500）以及 .env / pyproject.toml 配置。

第 0 步额外精读文件：
- docs/memory-coding-spec.md 的 §10（3 个工具完整 schema/description/render、context.py 目录规则、http.py 路由清单）与 §11（lifecycle、MemoryRuntimeBox、feature.py 接线代码结构、启动 fail-fast 规则）。
- src/bookfriend/novel_app/feature.py（当前内容）、src/bookfriend/novel_app/policy.py（NOVEL_TOOL_NAMES 位置）、src/bookfriend/novel_app/domain.py 第 109–145 行与第 260–290 行与第 413–470 行（现有 _bound_book_id、_typed、search_text_execute、ToolOutput render 写法范本）。
- src/bookfriend/local/features.py（FeatureLifecycle 与 LocalFeature 字段定义）、src/bookfriend/local/errors.py（确认 5 个记忆错误码已存在，只读不改！）。
- src/bookfriend/novel/service.py 的 book_meta 方法（书名解析用 library.book_meta(book_id)["title"]，抛 NovelError 时回退 book_id 字符串）。

允许创建/修改的文件白名单（严格只有以下 7 个文件）：
新增 4 个（位于 src/bookfriend/novel_app/memory/）：
1. tools.py
2. context.py
3. http.py
4. lifecycle.py
修改 3 个现有文件：
5. src/bookfriend/novel_app/memory/__init__.py（改为 from .lifecycle import build_memory_components 并 __all__ = ["build_memory_components"]）
6. src/bookfriend/novel_app/feature.py（仅 build_novel_feature 函数内接线，其余代码不动，保持 NovelLibrary 单实例）
7. src/bookfriend/novel_app/policy.py（仅向 NOVEL_TOOL_NAMES 元组追加 "read_wiki_page"、"save_memory"、"search_conversation" 三个字符串，其余逻辑不动）
严禁修改 src/bookfriend/local/errors.py、tests/test_local_errors_parity.py 或任何其他文件（这两个错误码文件 Lead 已在 M0 改好）！

关键实现要求：
1. 时序解耦（极重要）：server.py 是先 mount domains/routers，之后才调用 feature.lifecycle.attach(runtime)。所以工具闭包、PromptContext 渲染闭包、router 端点闭包都不能在构建时固化 service 实例，必须捕获同一个 MemoryRuntimeBox 对象（@dataclass 字段：settings: MemorySettings、service: MemoryServiceFacade | None = None、lifecycle_attached: bool = False、lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)；支持 MemoryRuntimeBox(settings) 与 MemoryRuntimeBox(settings=..., service=...) 构造）。box.service is None 时：工具抛 ToolRuntimeError 对应 MEMORY_UNAVAILABLE，HTTP 抛 LocalError("记忆服务暂不可用，请稍后重试", code="MEMORY_UNAVAILABLE")（先读 src/bookfriend/local/errors.py 中 LocalError 的真实构造函数签名确认参数名是 message/code 还是其他，照它的真实签名抛）。
2. tools.py（3 个工具全部用 ToolDefinition，参数与 output schema 严格按 Spec §10.2–§10.4，type 只写单字符串、nullable 一律用 oneOf；公开入口固定为 build_memory_tools(box: MemoryRuntimeBox) -> tuple[ToolDefinition, ToolDefinition, ToolDefinition]，顺序 (read_wiki_page, save_memory, search_conversation)）：
   - 公共辅助：_bound_book_id(context)（从 context.agent.session.header.metadata.get("bookId") 取，非空字符串返回，否则 None）、_session_origin(context)（header.origin）；若 origin == "subagent"，3 个工具都抛 ToolRuntimeError("记忆功能不支持子代理会话", INVALID_ARGS)；
   - read_wiki_page：调 service.read_page(page_id, current_book_id=bound_book_id)，未找到抛 ToolRuntimeError("未找到该记忆页，或该页不属于当前作用域/已失效", "MEMORY_PAGE_NOT_FOUND", name="MemoryServiceError")；
   - save_memory：参数 content 必填非空、scope 可选 "book"|"user" 默认 "book"、title 可选非空（<= B_TITLE_MAX_CHARS）。scope="book" 且当前会话 book_id 为 None 时抛 INVALID_ARGS 提示改用 scope='user'。生成 summary（content 超 B_SUMMARY_MAX_CHARS 截断加 …）与 title（未传则取前 SAVE_MEMORY_AUTO_TITLE_CHARS 字），调 service.explicit_save(...)。返回 schema 键严格为 pageId, scope, bookId, title, version, created（注意 output.schema 里 required 要与 properties 完全对应）；
   - search_conversation：参数 query 必填、scope 可选 "book"|"all" 默认 "book"、limit 可选 integer 默认 RAG_FINAL_LIMIT_DEFAULT（5）。非法参数抛 INVALID_ARGS；调 service.search_conversation(...) 返回 SearchOutcome。output.schema 包含 query、scope、bookId、count、vectorHits、bm25Hits、hits（hits 元素对象的 properties/required 写全 §9.3 全部 10 个键，nullable 用 oneOf，additionalProperties: False）；render 用中文渲染命中片段或明确的未命中说明（含真实 vectorHits/bm25Hits 计数）；
   - 存储/模型异常统一转换（不吞错装空）：捕获 MemoryPageNotFoundError 抛对应 code；MemoryRepoConflictError 抛 "MEMORY_CONFLICT"；其他 MemoryServiceError / psycopg.Error / RuntimeError 记 log.warning 后抛 ToolRuntimeError("记忆服务暂时读取失败，请稍后重试或先用 read_chapter 查原著", "MEMORY_UNAVAILABLE", name="MemoryServiceError")（注意 tools.py 不要 import psycopg 之外的未登记库，psycopg 是允许的）。
3. context.py：build_wiki_index_prompt_context(box, *, book_title_resolver=None) -> PromptContext(name="memory-wiki-index", order=25, text=render_fn, interpolate=False, channel="wiki-index", required=False)。
   - render_fn(assemble_context) -> str：
     - origin == "subagent" 返回 ""；
     - box.settings.enabled is False（显式关闭记忆）返回 ""；
     - box.service 为 None 时（已启用但未就绪）记 log.warning 并返回 Spec §11.1 固定非空读取失败文本（含“以本份为准”与“长期记忆目录本次读取失败”）；
     - 正常调 service.render_index(current_book_id=book_id, book_title=book_title)：若文本非空，在闭包加锁的 emitted_sessions: set[str] 中记录当前 session_id 并返回文本；若目录内容为空且 session_id 在 emitted_sessions 中，返回固定非空文本（含“以下为最新记忆目录；若上下文中存在更早的记忆目录，一律以本份为准。”和“（当前长期记忆目录暂无条目。）”）；若为空且从未渲染过非空返回 ""；
     - 查询时若抛 MemoryServiceError 或存储异常：记 log.warning 并返回 Spec §11.1 指定的固定非空“长期记忆目录本次读取失败……”提示文本（绝不返回空串导致旧目录残留，也不抛错打断对话）。
4. http.py：create_memory_router(box: MemoryRuntimeBox) -> APIRouter，prefix="/api/memory"。按 Spec §10.6 实现 6 个端点：GET /status、GET /pages、GET /pages/{page_id}、POST /extract（返回 status_code=202 的 {"accepted": true, "message": "..."}）、POST /vectorize（202）。参数非法（scope/status 非允许值、limit 不在 1..MEMORY_HTTP_LIST_MAX_LIMIT 内）抛 LocalError(code="MEMORY_INVALID_INPUT") 对应 400 错误；读取数据库抛异常时转换为 LocalError(code="MEMORY_UNAVAILABLE") 并记 log.warning，绝不返回空数组装成功。HTTP 返回的 JSON 字段全用 camelCase（按 Spec §10.6）。
5. lifecycle.py：
   - MemoryServiceFacade：聚合 repo（PgMemoryRepo）、wiki_store（WikiStore）、extractor（MemoryExtractor）、worker（MemoryWorker）、search_engine（HybridSearchEngine）、projector（ConversationProjector）、bm25（Bm25Index），提供以下公开方法供工具与 HTTP 调用（所有方法内部走真实 repo/service，不在 facade 里写假逻辑）：read_page(page_id, *, current_book_id) -> WikiPage；explicit_save(*, scope, book_id, title, summary, body_markdown, target_page_id=None) -> tuple[WikiPage, bool]；search_conversation(*, query, current_book_id, scope="book", limit=RAG_FINAL_LIMIT_DEFAULT) -> SearchOutcome；render_index(current_book_id, book_title=None) -> str；trigger_extract(book_id=None) -> None；trigger_vectorize() -> None；status_payload() -> dict（含 enabled=True 与 Spec §10.6 status 全部字段）；pages_payload(*, scope, status, limit, offset) -> dict；page_payload(page_id) -> dict（页字段 + revisions 列表）。
   - MemoryFeatureLifecycle(settings, *, box, llm=None, route_plan=None, persistence=None, library=None)：attach(runtime) 时若 settings.enabled 为 False：置 box.service = None 并 return（工具检查 box.settings.enabled 为 False 时抛 ToolRuntimeError("记忆功能未启用", "MEMORY_UNAVAILABLE")，目录返回 ""，HTTP /status 返回 {"enabled": False, ...} 200 其余端点报 503 MEMORY_UNAVAILABLE）；否则严格按 Spec §11.1 顺序执行：调用 check_runtime_ready(settings) 校验 pg_password 非空与阈值合法 → 连 PG ensure_schema（失败抛异常使启动失败，不静默禁用）→ 加载 OnnxEmbedder / OnnxReranker 并各跑一次 1 句真实自检（确认模型目录存在且输出正常，失败抛异常）→ 组装 PgMemoryRepo / WikiStore / MemoryExtractor（传 runtime.llm、runtime.route_plan）/ ConversationProjector（list_session_ids 用 runtime.persistence.list_ids，session_file_path 用 runtime.persistence.path）/ HybridSearchEngine / MemoryWorker，启动 worker 线程，把 service 塞进 box.service（加锁）。close()：若 worker 存在则 worker.close()，置 box.service 为 None。
   - build_memory_components(settings, *, library=None, data_dir=None)：创建 box 和 lifecycle，用 build_memory_tools(box) 构建 3 个工具、build_wiki_index_prompt_context(box) 构建 PromptContext、create_memory_router(box) 构建 router，返回一个简单的 MemoryComponents dataclass（字段 domain: DomainPack, router, lifecycle），其中 domain = DomainPack(id="novel-memory", name="记忆", order=15, tools=(read_wiki, save_mem, search_conv), prompt_contexts=(index_ctx,))。
6. feature.py 修改：build_novel_feature 里原有代码保留，增加 MemorySettings.from_env() 与 build_memory_components(..., library=library, data_dir=settings.data_dir)，返回的 LocalFeature 中 domains=(create_novel_domain(library), components.domain)、routers=(create_novel_router(library), components.router)、body_limit_overrides={UPLOAD_PATH: UPLOAD_BODY_LIMIT_BYTES}、session_policy=policy、lifecycle=components.lifecycle、error_prefixes=(API_PREFIX, "/api/memory")。policy.py 的 NOVEL_TOOL_NAMES 末尾追加那 3 个工具名。

本包验收与门禁命令（绝对路径 python 执行）：
1. 跑全部 5 份记忆验收测试（把 P1.1–P1.5 对应的 tests/acceptance/test_memory_p1*.py 路径全列上）以及现有的本地错误码平价测试 tests/test_local_errors_parity.py 和 novel API 相关测试 tests/test_novel_api.py -q（注意：运行 pytest 时在命令前设置进程环境变量 BOOKFRIEND_MEMORY_ENABLED=false，防止现有测试启动 app 时真实连本机 PG 或加载模型！PowerShell 下可用 $env:BOOKFRIEND_MEMORY_ENABLED="false" 设置后运行，跑完恢复或只影响子进程）。
2. C:\Users\lrs\Desktop\bookfriend\bookfriend-ai\.venv\Scripts\python.exe -m ruff check src/bookfriend/novel_app
```

---

## 三、审查退回修正提示词模板（`codex exec resume` 轮使用）

```text
你的上一次任务包交付经 Lead 独立审查未通过，需要你在当前会话中继续修正。

纪律重申（同样适用于本轮）：
1. 仍然只许修改原任务包白名单内的文件；禁止改 tests/、tests_pg/、tests/acceptance/ 下任何测试文件；禁止改 AGENTS.md、pyproject.toml、docs/、harness/、local/、novel/ 下文件；禁止 git 写命令和 pip install。
2. 如果下面列出的问题里有你认为不成立或属于测试本身写错的，不要擅自改测试去迎合，也不要擅自扩大修改范围：在最终报告里写清楚你的证据（具体文件、行号、报错输出），由 Lead 核实决定。
3. 修完后必须重新运行原任务包指定的测试和 ruff 命令，确认真实结果，不要谎报。

Lead 审查发现的问题清单（逐条修复）：
{{HERE_FILL_ISSUES_LIST}}

修复完成后，最终回复仍然严格使用这 4 个二级标题小节：

## AGENTS 规范确认

## 改动文件清单

## 测试执行记录

## 实现说明与已知偏差
```
