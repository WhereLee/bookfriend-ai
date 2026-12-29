# 书友域与书友 feature 契约

作用域：`src/bookfriend/novel/`（纯书友域）与 `src/bookfriend/novel_app/`（显式 feature 装配）。产品语义见 [设计概念.md](设计概念.md)；整体架构见 [architecture.md](architecture.md)；数字登记见 [harness-standards.md](harness-standards.md)。本文以当前代码为准，取代旧的 M1/M2 设计与模式方案文档。

## 1. 数据布局与格式

所有数据在 `<data_dir>/novel/` 下（`data_dir` 默认 `data`，由 `LocalSettings.data_dir` 提供）：

```text
<data_dir>/novel/
├─ library/
│  └─ <book_id>/
│     ├─ book.json              # schemaVersion=1
│     └─ chapters/0001.txt ...  # UTF-8，4 位零填充，无标题行
└─ rules.json                   # 全局用户规则 {"schemaVersion":1,"rules":[...]}
```

- `book.json` 字段：`schemaVersion`、`id`、`title`、`author`、`sourceName`（仅 basename，已清洗）、`sourceSha256`、`encoding`（实际使用的 codec 名）、`charCount`、`chapterCount`、`createdAt`（UTC ISO `...Z`）、`rulesUsed`（命中的规则 id 集合，含 `builtin:*` / `user-*`，不含合成 `synthetic:preamble`）、`chapters`：
  `{seq, title, kind: "chapter"|"extra", volume: str|null, lineCount, charCount, file: "chapters/NNNN.txt"}`。
- 章节正文文件为 `"\n".join(lines) + "\n"`；`lineCount=len(lines)`、`charCount=sum(len(line))`；读取后校验文件存在、非空、行数/字数与元数据一致。
- `book_id = <slug>-<raw_sha256 前 8 位小写>`；`slug` 取 title 小写 ASCII `[a-z0-9-]` 截断 55 字符，为空则 `book`；必须匹配 `^[a-z0-9][a-z0-9-]{2,63}$`。重新导入同一 `book_id` 原子覆盖。
- 校验：`title`/`author` 清洗控制字符/换行/双向文本类字符，折叠空白，上限 `MAX_TITLE_CHARS=200`、`MAX_AUTHOR_CHARS=120`；`sourceName` 去路径、去非法字符，超 255 保留后缀；标识/路径解析阻止目录穿越与符号链接越界。
- 写入：章节与 `book.json` 先写入同目录临时目录（`.tmp-<id>-*`），逐文件 fsync，回读校验后再替换目标；被替换目标进入 `.bak-<id>-*`；`cleanup_library` 清理 `.tmp-*`/`.rm-*`、在目标缺失时恢复 `.bak-*`、清理 `.rules.json.*.tmp`，并收集错误；`rules.json` 用临时文件 + `os.replace` 原子写。
- 锁：`store.py` 按规范化 `data_dir` 维护进程内读写锁 + 跨进程共享/独占文件锁（Windows `LockFileEx`/`UnlockFileEx`；Unix `fcntl.flock`；锁文件在系统临时目录 `bookfriend-novel-locks/<hash>.lock`）。读路径 `load_book`/`book_meta`/`validate_book`/`read`/`search`/`load_user_rules`/`list_rules` 与稳定状态下的 `list_books` 持共享读；`import_bytes`/`save_book`/`remove_book`/`save_user_rules`/`remove_rule`/`cleanup_library` 持独占写；`list_books` 仅当检测到书库残留 artifact/规则临时文件时才先取得独占写锁执行 `cleanup_library`，随后以共享读扫描（读写互斥仍阻止其穿越正在进行的导入）。锁获取/IO 失败统一 `STORAGE_ERROR`。同进程持共享读时不可升级为写（抛 `RuntimeError`）；写锁可重入写、可内嵌读。自动测试覆盖同进程并发读写与锁错误路径；`tests/test_novel_cross_process_lock.py` 覆盖跨进程独占写锁阻塞/释放（共享读与其它组合的跨进程探针尚无自动测试，见 `docs/verification.md` 已知边界）。
- 路径包含校验：以 `data_dir.resolve()` 为根，`<root>/novel`、`<root>/novel/library` 解析后必须仍是根下规范路径（否则 `STORAGE_ERROR`，通用中文文案不含路径）；`library/<book_id>` 自身链接/junction 指外 → `INVALID_BOOK_ID`；书内 `book.json`、`chapters` 目录或章文件链接/junction 指向书目录外 → `BOOK_CORRUPT`；`rules.json`/规则临时文件越界 → `STORAGE_ERROR`。`store.py` 以 `lstat` 识别 symlink 与 Windows reparse point（junction）；目录级包含在每次/每书操作级校验，`cleanup_library`/`_remove_path` 不跟随链接（链接 artifact 报 `STORAGE_ERROR` 并保留；真实 artifact 内嵌链接只移除链接本身，不删目标）；`list_books` 对越界条目归入 `errors` 且不读外部；`_needs_cleanup` 越界返回 False 且不探测外部；`search` 指纹阶段同样校验章节目录归属。真实 junction/symlink 越界用例见 `tests/acceptance/test_novel_link_escape_contracts.py`。

## 2. 导入、编码与错误

- `import_bytes(raw, filename, *, data_dir, title=None, author=None, encoding=None, samples=None)`（CLI/HTTP 共用，`NovelLibrary.import_upload` 等价）：
  1. 解码：显式 `encoding` 严格解码；否则 BOM 优先（UTF-8-SIG / UTF-16 LE / UTF-16 BE），再试 UTF-8 严格，再试 GB18030 严格；失败/不支持编码报 `ENCODING_ERROR`，不静默替换。
  2. 归一化：剥离开头 BOM，`\r\n`/`\r` → `\n`；全空白报 `EMPTY_FILE`。
  3. 对全文按当前 `matching_rules(previous_user_rules)` 切片；不满足成功条件时按 §4 进入用户样例学习或报 `NEEDS_CHAPTER_FORMAT`。
  4. 切片成功才组装 `book_id`、写书库；没有固定字数片段保底、不会产出半成品书或“片段”。
- 错误以 `NovelError(code, message, prompt?)` 表示；CLI exit code 2；HTTP 状态映射在 `novel_app/errors.py`：

| HTTP | code | 说明 |
|---|---|---|
| 422 | `NEEDS_CHAPTER_FORMAT` | 需要用户提供第一章标题行样例；`error.prompt` 附提示文案（唯一带字段的错误） |
| 422 | `SAMPLE_INVALID` | 样例无序号/无法生成候选规则 |
| 422 | `CHAPTER_FORMAT_FAILED` | 样例学到的规则仍无法通过全书校验 |
| 422 | `ENCODING_ERROR` / `EMPTY_FILE` | 编码失败 / 空文件 |
| 400 | `INVALID_ARGUMENTS` / `INVALID_BOOK_ID` / `INVALID_LINE_RANGE` / `BUILTIN_RULE` | 参数/ID/行范围/内置规则不可移除 |
| 404 | `BOOK_NOT_FOUND` / `CHAPTER_NOT_FOUND` / `RULE_NOT_FOUND` | 书/章/用户规则不存在 |
| 500 | `STORAGE_ERROR` | 本地存储失败，`retryable=true`；对外消息为中文通用文案，不泄露路径 |
| 500 | `BOOK_CORRUPT` / `RULES_CORRUPT` | 书/规则库损坏或不受支持；`remove_rule` 前置校验遇坏书时报 `BOOK_CORRUPT` 通用中文文案（不泄露路径/异常原文），不修改任何文件 |
| 400 | 其他未知码（含 HTTP 路径上未登记的 `FILE_NOT_FOUND`/`CANCELLED`） | 映射默认 400 |

CLI 额外会报 `FILE_NOT_FOUND`、`CANCELLED`。

## 3. 章节识别规则与切片

### 3.1 规则模型

- `Rule{id,name,kind,pattern,flags,source,sample?,createdAt?}`；`kind` ∈ `chapter|extra|volume`，`source` ∈ `builtin|user`。匹配整行（`fullmatch`，允许首尾空白）：去空白后为空、含换行/CR、长度 > `MAX_TITLE_LINE_CHARS=100`、或以 `。` 结尾的行一律不匹配；生成的规则 `flags` 为 `""` 或 `"i"`（`rule_from_mapping` 可接受由 `i` 重复组成的等价 flags）；英文规则额外校验数字 token（`Chapter Zero` 等非法英文数被拒）。
- 优先级（`matching_rules`）：用户规则按 `(createdAt, 索引)` 倒序（新→旧）在前，随后内置规则按定义顺序：`builtin:zh-chapter` → `builtin:en-chapter` → `builtin:md-heading` → `builtin:zh-extra` → `builtin:en-volume` → `builtin:zh-volume`。一行只命中第一条匹配规则。
- 内置规则覆盖：
  - `builtin:zh-chapter`（chapter）：`第<数字><章|回|节|话|集|幕>`，数字支持半/全角阿拉伯、中文数字（零〇一二三四五六七八九十百千万两）、大写数字（壹贰叁肆伍陆柒捌玖拾佰仟）；`章/回` 可无分隔直接接标题（如 `第一章初遇`），`节/话/集/幕` 必须有分隔或标题为空（防 `第一节课上`）；标题部分中文上限 `MAX_ZH_TITLE_CHARS=60`；允许 `！？""’` 等结尾，不允许 `。`。
  - `builtin:en-chapter`（chapter，`i`）：`Chapter|Episode|Ch.` + 空白 + 数字（阿拉伯/罗马/英文单词 1–99）+ 可选分隔与标题（总长 ≤100）。
  - `builtin:md-heading`（chapter）：`#{1,3}` + 空白 + 标题（≤100）。
  - `builtin:zh-extra`（extra）：独立成行的特殊篇目标题（`序`/`序章`/`序言`/`前言`/`楔子`/`引子`/`尾声`/`终章`/`后记`/`番外`/`番外篇`/`附录`/`间章`/`外传`/`特别篇`），可选编号与标题。
  - `builtin:en-volume`（volume，`i`）：`Volume|Part|Book` + 空白 + 数字（阿拉伯/罗马/英文单词 1–99）+ 可选分隔与标题。
  - `builtin:zh-volume`（volume）：`第<数字><卷|部|篇>`，标题可选但须以空白/标点分隔（`第一卷风起` 不匹配，防止正文误判）。
- 不内置（应走用户样例学习）：`【第一话】初遇`、`◆ 第1章 · 初遇`、`1. 初遇`、`Ch.1` 紧贴、变体英文拼写等。

### 3.2 切片与成功条件（`slice_lines` / `slice_text`）

- 逐行扫描：命中 `volume` → 更新 `current_volume` 并把该行从正文剔除；其后的正文进入 pending（`after_volume`）；命中 `chapter`/`extra` → 开启新 section，pending 作为该 section 开头（卷首/卷间文字归下一节，不并入上一章），标题行不进正文；普通行 → 归当前正文或（首标题前的）preamble。
- 前置非空正文成为合成 section：`title="序"`、`kind="extra"`、`volume=null`、`rule_id="synthetic:preamble"`；只有空白则不生成。
- 每个 section 去掉首尾空行，保留内部空行；空正文 section 丢弃；末尾没有后续 section 的 pending 忽略。
- **成功条件**：至少 2 个有效 section，且至少 1 个 `kind=="chapter"`。不满足即失败（不切片、不写书库、不写规则库）。
- 已知接受的边界：仅 1 个标题/无前置的单章文本无法成功；前置非空 + 单章可成功（合成序 + 章）；前置正文与真实“序”标题可能同时出现；连续卷标记累积 pending；`kind` 仅 `chapter|extra`，`volume` 是最近卷标题或 `null`。
- 读取（`read` / `NovelLibrary.read`）：默认整章；`start_line`/`end_line` 为 1-based 闭区间，空/缺省取整章；`1 ≤ start ≤ end ≤ totalLines`，否则 `INVALID_LINE_RANGE`；坏章/空章/元数据不一致/文件缺失为 `BOOK_CORRUPT`。不做固定字数/行数截断，不返回 `truncated`；超长内容由上层工具输出预算处理。

## 4. 用户样例学习与全局规则库

- 触发：当前规则集切片失败且调用方提供样例（CLI 交互或 `--chapter-sample`，HTTP `sample` 查询参数可重复）；无样例则 `NEEDS_CHAPTER_FORMAT`（不建书）。
- 样例学习（`novel/learning.py`）：样例须包含可识别章节序号；`generate_candidates` 泛化数字与分隔、锚定整行、标题用有界通配，并校验候选能命中样例；`learn_rule(samples, text, user_rules)` 对每个候选（已存在的同 pattern/flags 用户规则复用，否则生成 `user-<hash>` 新规则）在全书上试切片，要求成功且确实使用该规则；取有效 section 最多者，并列取更早候选；全部失败 → `SAMPLE_INVALID` / `CHAPTER_FORMAT_FAILED`，不写规则/书。
- 规则持久化：成功后若为新规则写入全局 `<data_dir>/novel/rules.json`（`source="user"`、`sample`、`createdAt` UTC）；规则库损坏不静默覆盖（`RULES_CORRUPT`）；用户规则 id 不得以 `builtin:` 开头或与内置 id 冲突、不得重复；`flags` 仅 `""`/`"i"`。
- 回滚：学习后写规则 → 重新切片 → 若失败，仅在规则文件仍是本次写入内容（`expected_bytes`）时恢复旧规则；若已被其他进程改写则不覆盖、保留现状，原错误继续上抛（不保证规则无残留）；恢复 I/O 失败才报回滚失败。写书失败时同样按条件回滚规则。
- `list_rules`：内置在前 + 用户规则；`remove_rule` 只允许用户规则（内置 `BUILTIN_RULE`，不存在 `RULE_NOT_FOUND`），移除时清理所有书籍 `rulesUsed` 中的该规则 id，后续导入不再使用。**两阶段一致性（禁止静默跳过坏书/半套删除）**：在独占写锁内先执行全量预检（不写任何文件）——遍历书库中符合 `BOOK_ID_RE` 的非隐藏书籍目录项，逐个经 `_book_target` 与 `_read_book_payload` 严格路径包含与 `book.json`/章节元数据校验并在内存中算好剔除该 `rule_id` 后的 JSON 文本；**任何一本书校验失败、路径越界/链接不安全或 IO 读取失败，立即整体中止并抛对应 `NovelError`（`INVALID_BOOK_ID`/`BOOK_CORRUPT`/`STORAGE_ERROR`），`rules.json` 与所有 `book.json` 字节保持原样，绝不 `continue` 静默跳过留下悬空 `rulesUsed` 引用**。预检全部通过后按“先写所有需更新的 `book.json`、最后原子写 `rules.json`”的提交顺序落盘（先清引用后删定义，任何阶段写失败都不会出现“规则定义已删但引用残留”的悬空状态；中途写失败抛 `STORAGE_ERROR` 且 `rules.json` 保持未删，重试可收敛）。HTTP 映射沿用现有码表（`BOOK_CORRUPT` 500 `retryable=false`、`STORAGE_ERROR` 500 `retryable=true`、`INVALID_BOOK_ID` 400），统一 `{"detail","error":{code,message,retryable}}` 信封。
- 所有用户规则全局生效：在一本书学到的自定义格式，对后续同格式书自动命中。

## 5. `NovelLibrary` 与 CLI

`NovelLibrary(data_dir)`（`novel/service.py`）是 CLI/HTTP/Agent 共用的业务门面；关键方法：
`import_upload`, `list_books`（返回带 `.errors` 的 `BookList`）, `book_meta`, `validate_book`（共享读锁下逐个校验章节文件，供会话绑定预校验）, `chapters_payload`, `read`, `search`, `list_rules`, `remove_rule`, `remove_book`。

- `list_books`：检测到残留 artifact/规则临时文件时先 `cleanup_library`（独占写），随后在共享读锁下逐个合法 id 目录调用 `_read_book_payload`，坏书跳过并记录 `{id,code,message}`（消息不含数据目录）；非合法目录名忽略。HTTP `GET /api/novel/books` 返回 `{books, errors?}`（仅 errors 非空时携带 `errors`）；前端 `listNovelBooks` 归一化为 `{books, errors}`（缺失/非数组 errors → `[]`，坏项丢弃），书架在 errors 非空时显示非阻塞警告（标题/数量 + 每条消毒后的 `message`，不显示路径/堆栈/JSON；全部坏书时仍保留警告与上传入口，正常书可打开/移除）。
- `remove_book`：校验合法 ID，允许删除损坏目录：先原子 rename 到 `.rm-<id>-<hex>` 再删除；不存在 `BOOK_NOT_FOUND`。
- `search`（`novel/search.py`）：按行做子串匹配（默认 `casefold` 不区分大小写），返回 `bookId/bookTitle/query/caseSensitive/offset/limit/totalMatches/hasMore/matches[{chapter,title,kind,line,text}]`；`DEFAULT_SEARCH_LIMIT=50`、`MAX_SEARCH_LIMIT=200`；`offset>=0`、`limit` 1..200、空 query 报 `INVALID_ARGUMENTS`；全章读取失败 `BOOK_CORRUPT`（包括已缓存书在外部文件被改坏时指纹失效重建）。`NovelLibrary.search` 使用 `BookTextCache`（`novel/cache.py`）：LRU 上限 `SEARCH_CACHE_MAX_BOOKS=4`、`SEARCH_CACHE_MAX_CHARS=4_000_000`（始终至少保留 1 本，单本超上限不会被逐出）；查询缓存 `SEARCH_QUERY_CACHE_MAX_ENTRIES=8`、单查询最多缓存 `SEARCH_QUERY_CACHE_MAX_MATCHES=100_000` 个匹配行号（翻页只按行号切片构建当前页结果，不需要重扫全书）；指纹 = `book.json` 规范化 JSON + 各章文件 `(mtime_ns,size)`（通过一次目录扫描取得），不符即从盘重读校验；导入/删书清缓存。`load_book` 用一次目录扫描校验章文件存在性；`_chapter_file_path` 对规范 `chapters/NNNN.txt` 走不调用 `Path.resolve()` 的快速路径（仅 `lstat` 级 link 检测；book/chapters 目录归属由 `_read_book_payload` 每书一次校验），非规范路径与链接仍走严格解析校验（解析后必须落在规范 `chapters` 下），避免千章书每次请求为 1219+ 个文件各做两次 `resolve()`。查询缓存对超 `max_query_matches` 的查询不入查询缓存但仍复用行缓存，超 `max_query_entries` 按 LRU 淘汰；`search` 指纹扫描前校验章节目录归属，链接章文件先走严格路径校验再 `stat`。
- CLI：`python -m bookfriend.novel [--data-dir DIR] [--json] <command>`（`import <file> [--title] [--author] [--encoding] [--chapter-sample SAMPLE]...`、`books`、`chapters <book_id>`、`read <book_id> <seq> [--start-line N] [--end-line M]`、`rules list`、`rules remove <rule_id>`）。
  - 退出码 0 成功 / 2 可预期错误；`--json` 成功与错误 JSON 均以 UTF-8 写 stdout（Windows 非 TTY 管道同样可直接 `json.loads`）；`--json --help` 仍是 argparse 人类帮助；人类模式错误与交互提示走 stderr。
  - `import` 无 `--json` 且匹配失败时交互提示粘贴第一章标题行（空行/EOF 取消 `CANCELLED` exit 2；样例失败继续提示）；`--json` 或给定 `--chapter-sample` 不交互。
  - 导入 JSON：`{"book":{id,title,author,chapterCount,charCount,createdAt},"learnedRule": null | {id,pattern,source:"user",sample}}`（触发学习时即使复用已有同 pattern/flags 用户规则，也会返回该字段；成功切片时 `null`）。
  - `books --json` 只输出 `{"books":[...]}`，不附带损坏书 `errors`（HTTP/Agent `list_books` 才附带；`store.list_books_report` 可取完整诊断）；坏书被跳过不阻塞 `books`。

## 6. HTTP API（`novel_app/http.py`）

- 全部 `/api/novel/*` 异常走统一信封 `{detail, error:{code,message,retryable,prompt?}}`；未知路径/方法 404/405 也返回信封 `NOT_FOUND`/`METHOD_NOT_ALLOWED`（405 保留 `Allow`）。所有处理在 `run_in_threadpool` 中调用 `NovelLibrary`（import 除外部分 async 读 body 后入线程池）。
- `POST /api/novel/import?filename=&title=&author=&encoding=&sample=...`：请求体为原始 TXT 字节（非 multipart）；`filename` 必填非空；`sample` 可重复；路由层独立 body limit **32 MiB**（其他路由继承 `HARNESS_MAX_BODY_BYTES` 默认 8 MiB，超限 `413 REQUEST_TOO_LARGE`）。成功 `200 {"book":{summary},"learnedRule":null|{...}}`；需要格式 `422 NEEDS_CHAPTER_FORMAT`。
- `GET /api/novel/books` → `{"books":[{id,title,author,chapterCount,charCount,createdAt}], "errors":[{id,code,message}]?}`（仅存在错误时带 `errors`）。
- `GET /api/novel/books/{id}/chapters` → `{"book":{id,title,author,sourceName,sourceSha256,encoding,charCount,chapterCount,createdAt,rulesUsed,schemaVersion}, "chapters":[...]}`。
- `GET /api/novel/books/{id}/chapters/{seq}?startLine=&endLine=` → 章节读取结果（见 §3.2）；非整数 `seq` 按 `CHAPTER_NOT_FOUND`，行号解析失败 `INVALID_ARGUMENTS`。
- `GET /api/novel/rules` → `{"rules":[...]}`；`DELETE /api/novel/rules/{rule_id}` → `{"removed":{...}}`；`DELETE /api/novel/books/{id}` → `{"removed":{...}}`（不删除任何会话；关联会话查不到书后成为旧会话只读；记忆域经 `add_book_removed_listener` 清理该书 book 作用域派生数据并保留 user 记忆）；`PATCH /api/novel/books/{id}` body `{title?, author?}`（至少一项；title 非空≤200、author≤120，控制字符/换行清洗为空白，超长拒绝 `400 INVALID_ARGUMENTS`；保持 book_id/章节/会话绑定不变，原子写 book.json，返回 `{"book": meta}`）。

## 7. 会话绑定与 Agent 工具（`novel_app/policy.py`、`domain.py`）

- `build_novel_feature(settings)` 只创建一次 `NovelLibrary(settings.data_dir)`，共享给 `create_novel_domain`、`create_novel_router`、`NovelSessionPolicy` 与记忆装配；同时从 `MemorySettings.from_env()` 构建 `MemoryRuntimeBox`（`build_memory_components(..., library=library, data_dir=settings.data_dir)`），装配三个 DomainPack：`create_novel_domain`（4 个原著工具）、记忆 domain（`read_wiki_page`/`save_memory`/`search_conversation`/`search_wiki`/`search_memory_points` + 书本提示词/画像/记忆点/wiki 目录上下文）、`build_memory_admin_domain`（`novel-memory-admin`，13 个管理员专属工具 + `memory-admin-domain` 上下文）；返回 `LocalFeature(name="novel", domains=(create_novel_domain, components.domain, admin_domain), routers=(create_novel_router, components.router), body_limit_overrides={"/api/novel/import": 32MiB}, session_policy=policy, lifecycle=components.lifecycle, error_prefixes=("/api/novel", "/api/memory"))`。`create_novel_domain(library)` 无模式/编排开关。记忆默认启用；`BOOKFRIEND_MEMORY_ENABLED=false` 时记忆路由/工具显式返回未启用（disabled status / `MEMORY_UNAVAILABLE`），不静默降级。记忆契约见 [memory-coding-spec.md](memory-coding-spec.md)、[memory-architecture-v3.md](memory-architecture-v3.md) 与 [memory-admin-architecture.md](memory-admin-architecture.md)。
- 会话 metadata：`bookId`（可选，字符串，非空时 `NovelSessionPolicy.prepare_metadata` 调用 `library.validate_book`：书不存在 `404 BOOK_NOT_FOUND`，非法/损坏输入 `400 INVALID_REQUEST`；空白串移除字段）；`agentKind`（可选，唯一合法值 `"memory_admin"`；非字符串或其他值 `400 INVALID_REQUEST`，绝不静默丢弃/改写）。书友会话不带 `agentKind`；记忆管理员会话 `agentKind="memory_admin"`，无 `bookId` 为跨书通用作用域、带合法 `bookId` 为本书作用域。无模式字段，历史会话若带旧 `mode` 元数据会被忽略且新建会话时移除。`view_fields` 纯计算：书友返回 `{bookId: str|null}`；管理员返回 `{bookId: str|null, agentKind: "memory_admin", memoryScope: "book"|"user"}`。
- 无 `bookId` 为旧会话只读；带 `bookId` 的旧会话（含历史调研元数据）按普通书友会话处理。
- 会话改名：`PATCH /api/sessions/{session_id}` body `{"title": str}`；去空白后非空、长度超过 `TITLE_MAX_CHARS=80` 拒绝（不静默截断）、非字符串 400、子代理会话 `SUBAGENT_SESSION_READ_ONLY`、不存在 404；标题按“显式改名覆盖 > metadata.title > 首条真人消息派生”优先级读取；改名持久化到 `<data_dir>/session-titles.json` 并刷新会话索引与列表缓存。
- `tool_filter`：书友会话始终隐藏 `subagent/send_message/list_agents/interrupt_agent/wait_agent/job_output/job_list/job_kill` 与 13 个管理员专属工具（`ADMIN_ONLY_TOOL_NAMES`），保留 4 个原著只读工具 + 5 个记忆工具（`read_wiki_page`/`save_memory`/`search_conversation`/`search_wiki`/`search_memory_points`；`save_memory` 非只读，经本地审批）；记忆管理员会话返回固定 15 工具白名单（13 专属 + 共享只读 `search_conversation`/`search_wiki`），不暴露原著工具与 `read_wiki_page`/`save_memory`/`search_memory_points`。`NovelSessionPolicy.bind_tools` 由 runtime 注入 registry 以动态计算；未绑定时书友返回 `NOVEL_TOOL_NAMES`。通用 harness/local 仍保留 subagent 能力，但暂不接入书友 Agent（避免子代理自行调用破坏连续反馈）。
- prompt context（`novel_app/domain.py`、`memory/context.py`、`memory_admin/context.py`）：书友绑定书时注入单行清洗后的书名/作者/book_id/章节数/字数；未绑定提示先 `list_books`；所有书友会话注入 `NOVEL_BASE_GUIDANCE` + `NOVEL_READING_GUIDANCE`（边说边查、回答一点做一点），不注入子代理/调研编排提示。记忆域 `book-prompt`（书本提示词，order 22）、`user-profile`（跨书用户画像，order 23）、`wiki-index`（尾部目录，order 25）只对书友会话渲染；记忆管理员会话的 `memory-admin-domain` 只对管理员会话渲染（含作用域/状态行），书友的 `novel-domain` 与 `wiki-index` 对管理员/子代理返回空串；管理员不读原著正文。
- 4 个原著只读工具（均 `read_only=True, idempotent=True`；省略 `book_id` 时用当前会话绑定书；未绑定且未传则 `BOOK_NOT_SPECIFIED` 工具错误；`NovelError` 的参数类错误归 `INVALID_ARGS`，其他码保留）：
  - `list_books`：参数 `{}`；返回书架列表/当前绑定 id/坏书 `errors`；渲染带绑定标记。
  - `list_chapters`：参数 `book_id?`, `offset?`, `limit?`（默认 200，上限 500）；返回分页目录 `hasMore`；空页显示“当前页没有章节”，越界 offset 附加提示。
  - `read_chapter`：参数 `book_id?`, `seq`（必填 int）, `start_line?`, `end_line?`；返回行号+完整原文；渲染明确标出章节标题、章序号与行号；参数错误 `INVALID_ARGS`，坏章 `BOOK_CORRUPT`；不截断。
  - `search_text`：参数 `book_id?`, `query`（必填非空）, `offset?`, `limit?`（默认 50，上限 200）, `case_sensitive?`；按行子串匹配并分页。结果逐行标明章节标题、行号、章序号与匹配序号，附下一 `offset` 与剩余匹配数、越界 offset 提示，并提醒涉及因果/时间顺序/师承时用 `read_chapter` 读相邻行确认。
- 5 个记忆工具（书友会话；均按当前会话作用域访问记忆，不读原著正文，细节见 [memory-system-design.md](memory-system-design.md) 与 [memory-architecture-v3.md](memory-architecture-v3.md)）：
  - `read_wiki_page`（只读）：按 `page_id` 读取 `user` 或当前书 `book` 页全文、当前版本原话证据与修订元信息；跨书/已失效页 `MEMORY_PAGE_NOT_FOUND`；读取强化访问统计（不改内容）。
  - `save_memory`（`read_only=False`，需本地审批）：显式把读者偏好/约定/对本书看法写入长期记忆（`explicit` 页，B 永不自动修改/废止）；未绑定书时仅允许 `scope="user"`；同步写入不调 LLM。
  - `search_conversation`（只读）：按客观结构化条件（scope/session_id/role/kind/after_ms/before_ms/cursor/limit）翻阅历史对话原话记录（无 query 关键词参数、无向量/预标签）；默认 `limit=10`、上限 20、单条显示上限 1200 字符；真实无匹配返回空结果（`count=0`），存储故障显式 `MEMORY_UNAVAILABLE`。
  - `search_wiki`（只读）：按 scope/status/cursor/limit 翻阅长期记忆页结构化清单（默认 `context` = 跨书 `user` + 当前书 `book`，绝不返回其他书页；可 `scope="user"`），命中 `dormant` auto 页时自动唤醒并强化访问，需正文再调用 `read_wiki_page`。
  - `search_memory_points`（只读）：按 scope/status/cursor/limit 翻阅独立记忆点（默认 `context` = 跨书 `user` + 当前书 `book`，绝不返回其他书记忆点；可 `scope="user"`），返回 pointId/content/importance/status/version/evidence（当前版本原话）；命中 `dormant` 记忆点自动唤醒并强化访问。
- 记忆管理员专属 7 工具（仅在 `agentKind="memory_admin"` 会话可用，写工具均非只读并经本地审批与中文结构化预览）：`list_memory_pages`、`read_memory_page`、`update_memory_page`、`merge_memory_pages`、`retire_memory_page`（可恢复遗忘）、`restore_memory_page`、`revert_memory_page`（仅回退标题/摘要/正文，保留证据并生成新修订）；契约见 [memory-admin-architecture.md](memory-admin-architecture.md)。
- 工具卡片 `callView` 标题定义在 `novel_app/domain.py` 与记忆域工具定义中：`list_books`/`查看书架`、`list_chapters`/`查看章节目录`、`read_chapter`/`读取章节`、`search_text`/`搜索正文`、`read_wiki_page`/`读取记忆页`、`save_memory`/`写入长期记忆`、`search_conversation`/`检索历史对话`、`search_wiki`/`检索长期记忆`、`search_memory_points`/`翻阅记忆点`（管理员 13 专属工具见记忆管理员契约）；`frontend/src/features/novel/novelConfig.ts` 的 `NOVEL_TOOL_LABELS`（4 原著 + 5 记忆）与 `features/memoryAdmin/memoryAdminConfig.ts` 的 `MEMORY_ADMIN_TOOL_LABELS`（15 个白名单工具）是流式准备态文案，由 `StreamingMessage` 消费。
- 引用渲染：正文中的 `[显示文本](cite:章序号:起始行[-结束行])` 由通用 `Markdown`/`CitationLink` 解析，`NovelCitationProvider` 用现有 `GET /api/novel/books/{book_id}/chapters` 缓存章节映射并在 `NovelCitation` 中显示悬浮/聚焦/点击/键盘来源卡（不直接暴露行号）；长引用用流式行内 `span[role=button]`，可拖选原文且保持后随标点不换行，拖选文本时不误弹卡；模型偶尔写成数字占位标签（如 `（[40:239](cite:40:239)）`）时，前端归一为紧凑引用 marker 并去掉只包裹该引用的括号，复制/导出同步去掉占位数字；来源卡打开时按引用行范围懒加载 `GET /api/novel/books/{book_id}/chapters/{seq}?startLine=&endLine=` 并在书名/章节/行号下显示对应原文（多行保留换行、去除首尾空白、超长可滚动，失败显示“原文读取失败”），请求由 React Query 缓存且不在渲染消息时预取全部引用；无 provider、旧格式文本或无效引用降级为纯文本；“复制回复”通过 `stripCitationLinks` 去掉引用标记。

## 8. 前端书友产品壳（摘要）

- `frontend/src/App.tsx` 按 `?memory=1` 路由：命中时渲染独立的 `features/memoryAdmin/MemoryAdminApp`（不渲染 `NovelApp`），否则渲染 `features/novel/NovelApp`；书架头部“记忆”按钮跳到 `/?memory=1`。`NovelApp` 负责书架/`?book=<id>`/裸 `#<sessionId>`/旧会话分组只读/移除小说/元数据创建（`{bookId}`）/模型切换/导航 epoch、客户端 `messageId` 乐观消息与创建后立即发送（不等待 SSE 握手）；会话列表、书内会话、旧会话、深链与 hash 恢复均过滤 `agentKind==="memory_admin"` 的管理员会话。
- `features/novel/` 还包含 `BookshelfPage.tsx`（含“记忆”入口）、`NovelUploadDialog.tsx`、`useNovelImport.ts`、`NovelRulesDialog.tsx`、`novelConfig.ts`（欢迎文案/工具标题/建议）。`features/memoryAdmin/` 是记忆管理员独立工作区（`MemoryAdminApp.tsx`、`memoryAdminConfig.ts`、`approvalPreview.ts`）：查询记忆状态、未启用/状态失败阻断、落地页选择跨书通用或某本书作用域并创建 `metadata:{agentKind:"memory_admin"}` 或 `metadata:{agentKind:"memory_admin", bookId}` 会话、复用 `Workspace`、5 个管理写工具中文结构化审批预览；不提供 wiki 编辑表单或直接改库入口。调研模式、模式选择器与研究进展面板已移除；通用壳的 SubagentDialog/子代理页签保留，但书友会话固定隐藏。通用壳与线程组件不得 import 本 feature。
- 详情见 [frontend/README.md](../frontend/README.md)。

## 9. 测试定位

- 主题映射：`test_novel_rules.py`（内置规则/误判防护/卷与前置切片/优先级/成功条件）、`test_novel_import.py`（编码/BOM/样例学习/反哺/规则移除/重导入/路径安全/长章读取）、`test_novel_cli.py`（CLI 人类与 `--json`/退出码/交互样例/UTF-8 管道/数据目录隔离）、`test_novel_service.py`（服务与架构边界）、`test_novel_api.py`（HTTP 端点/上传上限/删除隔离/错误信封）、`test_novel_reading.py`（无模式/旧 `mode` 清洗/统一提示/书友 9 工具与管理员 15 工具白名单/流式查证脚本）、`test_novel_data_safety.py`（坏书容错/锁与并发回滚/坏章与参数/ID 保护/清洗/原子清理/规则使用清理/预校验）、`test_novel_search_cache.py`（搜索与查询缓存复用/分页/文件变化失效/`BOOK_CORRUPT`）、`test_novel_cross_process_lock.py`（跨进程独占写锁）、`test_novel_eval.py`（核验器/报告/离线重算）、`test_novel_acceptance.py`（验收题解析/隔离目录/错误输入）。记忆与记忆管理员验收见 [verification.md](verification.md) §2（`tests/acceptance/test_memory_*`、`test_memory_sqlite_contracts.py` 与前端 `MemoryAdmin*`/E2E）。
- 精确用例、覆盖缺口与最近结果以 [verification.md](verification.md) 为准。

## 10. 评测器当前口径（`novel_app/eval.py`，`VERIFIER_VERSION=5`）

- 运行：`python -m bookfriend.novel_app.eval --cases <cases.jsonl> --book-id <id> [--route provider/model[/protocol]] [--run-dir <run目录>] [--ids <ids>] [--limit N] [--timeout 240]`；`--rescore-run <已有run目录>` 使用当前核验器离线重算、不调模型。无 `--mode`（书友统一连续阅读体验）；每题新建会话并绑定同一本书；默认把目标书复制到 `<data_dir>/novel/eval/runs/<run-id>/data/` 隔离运行；原始 `results.json`/`report.md` 只留在 run 目录、不入库，摘要回填 [verification.md](verification.md)。
- 引用解析：识别 Markdown `[label](cite:seq:line[-end])`、裸 `[cite:seq:line[-end]]` 与自然写法（`第N章`、`第N章 第A-B行`、`行 A-B` 等，含上下文承接）；章/行段须存在于书内才计合法，仅章号无行段单独记录。
- 锚点召回：题库证据锚点可带 `alternatives`（等价锚点；`replaces` 指定被替换的原始行段）；行段重叠即命中；统计标准证据行段命中率与“全锚点命中题数”。
- 引文核验：提取回答中的 `「…」`/“…”/`"…"` 引文，只统计与某条引用标注相距 ≤80 字符的 `linked` 引文；逐字（去空白/Markdown 强调符）在书内匹配为 `verified` / `partial` / `notFound`；另将“明确出处/紧跟引用”的原文引文（`sourceLinked`）与术语/泛引号（`inlineLinked`）拆分统计；未关联引文单列 `unlinked`，不进核验分母。
- 成本与质量：评测器自动统计完成题数、工具调用分布、耗时、input/output/total tokens、calls；人工质量评分（0/1/2 与 `pitfalls`、文本明示/推断/评价）不由评测器自动计算，按需另行记录。
- 错误/超时判定：`run_case` 以真实回合完成为准——会话 idle、非 busy、无活跃子代理、事件推进且（有 assistant 文本或存在终止性 `lastTurnError`）即结束；`retryState.active` 期间不提前结束，`CONTENT_REFUSED` 自动重试耗尽后按 `error` 记录（`error` 含 `lastTurnError.code` 与 `message`）；模型/适配器错误回合不再被等成 `timeout`。真正挂起、无输出且无 `lastTurnError` 才 `timeout`；setup 异常（`NovelError` 经 `SessionPolicy` 映射为 `LocalError`）仍记 `error`。

## 11. 已知边界

- 章节识别只靠正则：带说明文字的目录条目、仅 1 个标题/无前置的单章、连续卷标记、混合多格式一次最多学一条规则，均按上述接受边界处理。
- `--json --help` 仍为 argparse 人类帮助；PDF/EPUB/多编码自动探测（仅 BOM → UTF-8 → GB18030）不在范围；整文件上传在内存/线程池处理，无进度百分比。
- 无独立阅读器/章节浏览 UI、无阅读进度/防剧透/跨本比较/搜索框；引用来源卡、原文懒加载与导出已实现（见 §7 与 [../frontend/README.md](../frontend/README.md)），更完整的引用/证据审计能力仍属后续。
- 单次读取不设上下文边界；`read_chapter` 返回完整请求范围，超长内容由 Agent 工具输出预算截断并落盘，模型需按提示分段读取。
- 全局规则库为单文件 JSON，损坏时拒绝覆盖；`list_books` 为清理 artifact 持独占写锁。
- 评测为本地手工工具（真实模型/回放需 `.env`/题库/数据），自动测试仅用 fake/scripted adapter；评测器内的历史 research 子代理等待逻辑仍保留但当前书友会话不接入子代理；启发式引用/引文解析不是语义判断。已删除的旧评测计划与历史轮次只查 git。
