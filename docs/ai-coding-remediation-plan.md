# AI 编码审查整改：暂缓项实施准备（M-1 / M-2 / M-4 及剩余项）

> 2026-12-29。对应 `docs/ai-coding-review.md` §2.3 问题清单、§2.7 已完成的 P0/P1/P2 整改、`docs/project/decisions.json` DEC-032 中“暂缓”的条目。本文是动手前的施工方案：现状、目标结构、步骤、测试护栏、风险与回滚。**本文档不改变任何代码与契约。**

## 0. 基线

- 已完成：H-1（surface 折叠单一实现）、H-2（测试替身出生产包 + 双仓储一致性契约）、H-3（宽泛捕获收窄 + 清理路径日志）、H-4（`MemoryRepo` 协议直调，去 `getattr` 降级）、M-3（魔数登记）、M-5（`_find_page` 改按 id 查询）、M-6（宽泛异常断言与两处盲睡）、L-1（3 个死函数）。
- 当前 `src/bookfriend`：168 个 py 文件 / 54,287 行；≥120 行函数 42 个、合计 7,686 行；≥90 行函数 64 个、合计 10,027 行。
- 全量后端 953 例通过；`ruff check` / `compileall` / `project_knowledge check` 通过；48 契约 / 32 决策。
- 说明：H-2 迁出后 `repo.py` 的 `InMemoryMemoryRepo`（含 513 行 `apply_extraction_result`）已位于 `tests/support/memory_inmemory.py`，生产侧 `apply_extraction_result` 只剩 `sqlite_repo.py` 一份（520 行），因此 M-1 中该项只处理 SQLite 一份。

## 1. 施工原则

1. **行为不变**：全部是等价重构 + 少量可观测性/断言收紧；任何对外行为变化必须单独列为一个“行为变更点”并配先红后绿测试。
2. **小步提交单元**：每个工作包（WP）独立成批，批内先跑相关子集 + ruff，WP 收尾跑相关 acceptance 全集；全部完成后跑全量 953 例。
3. **现有契约是护栏**：记忆侧 388 例（`test_memory_*`）、本地 HTTP/SSE/生命周期、harness 边界与事件协议测试构成主要安全网；新增测试只补“现有测试断言不到的新接缝”。
4. **不动红线**：`harness/` 不写注释/docstring；不引入新依赖；不得用 `inspect.getsource` 类源码守卫；不改事件协议与 surface 语义；前端未涉及。
5. **不混批**：M-4 提示词改写会影响模型行为，必须与纯重构分开，单独验证与决策（见 §6 决策点 B）。

## 2. WP1（M-1a）拆 `sqlite_repo.apply_extraction_result`（520 行）

**现状**（`src/bookfriend/novel_app/memory/sqlite_repo.py:617`）：一个 `with db_transaction(...) as conn:` 内顺序执行五段互不依赖的写逻辑：

| 段 | 行范围（约） | 职责 |
|---|---|---|
| A | 636–805 | wiki 页 create / update / retire（乐观锁、explicit 保护、revision、evidence） |
| B | 806–941 | `memory_points` create / update / retire |
| C | 942–1066 | `profile_updates` upsert / retire |
| D | 1067–1118 | `prompt_feedback` 写入书本提示词 + 修订 |
| E | 1119–1137 | 标记消息已处理、返回页列表 |

**目标结构**（同一文件内私有方法，全部接收 `conn`，不改类公开接口）：

- `_apply_wiki_operations(conn, *, operations, expected_versions, now_ms) -> list[WikiPage]`
- `_apply_point_operations(conn, *, point_operations, expected_point_versions, now_ms) -> int`
- `_apply_profile_updates(conn, *, profile_updates, now_ms) -> int`
- `_apply_prompt_feedback(conn, *, prompt_feedback, now_ms) -> bool`
- `_mark_messages_processed(conn, message_ids, now_ms) -> None`
- `apply_extraction_result` 保留为 30 行以内的编排器：开事务、按 A→B→C→D→E 调用、组装返回值；`del prompt_version` 语义保留。

**步骤**

1. 先写 2 个“跨段原子性”契约测试（先确认现状通过，作为护栏而非先红）：
   - D 段因 `expected_version` 过期抛 `MemoryRepoConflictError` 时，A 段新建的页、B 段的记忆点、C 段的画像条目全部不可见（SQLite 真实路径）；
   - B 段某个 point 操作目标不存在时，A 段已执行的页更新回滚。
   现有回滚测试覆盖了 A/E 组合与消息标记，这两条补的是“后段失败、前段回滚”的跨段覆盖。
2. 纯搬移：按上表把代码切到私有方法，保持语句顺序、异常类型、错误文案完全一致；不顺手改任何条件。
3. `apply_extraction_result` 改编排后，跑 `tests/acceptance/test_memory_sqlite_contracts.py`、`test_memory_p13_extract_worker_contracts.py`、`test_memory_points_and_feedback_contracts.py`、`test_memory_v3_lifecycle_contracts.py`、`tests/acceptance/test_memory_repo_parity_contracts.py`。

**不做**：不改 SQL、不合并 `Repo` 与 `Sqlite` 的语义、不引入通用“事务脚本框架”。

**风险/回滚**：低。纯代码搬移，可用 git diff 逐块核对语句顺序；回滚即还原单文件。

## 3. WP2（M-1b）拆装配/注册类巨型函数

### 3.1 `novel_app/domain.py::create_novel_domain`（378 行，359–736）

现状：4 个 nested `*_execute` 闭包 + 4 个 `ToolDefinition` 字面量，都塞在一个函数体里。

目标：同文件内拆出 4 个构建函数，`create_novel_domain` 只做组装：

- `_list_books_tool(library) -> ToolDefinition`
- `_list_chapters_tool(library) -> ToolDefinition`
- `_read_chapter_tool(library) -> ToolDefinition`
- `_search_text_tool(library) -> ToolDefinition`
- `create_novel_domain(library)` = `DomainPack(id=..., tools=(...4 个), ...)`（核对原 return 的全部字段，不得漏项）

护栏：`tests/test_architecture_boundaries.py`（`domain.py` 不得 import `memory`/`policy`）、`tests/test_novel_api.py`、`tests/test_novel_acceptance.py`、`tests/acceptance/test_memory_*` 里凡通过 domain 暴露工具列表的断言。**先跑一遍现有对 4 个工具 schema/output 的契约断言确认覆盖存在**；若某工具没有直接 schema 断言，先补一条（现状即绿）再拆。

### 3.2 `harness/jobs/controls.py::register_job_tools`（256 行，114–369）

现状：`job_output` / `job_list` / `job_kill` 三个工具的 execute/render/output 各自内联，末尾三次 `tools.register(...)`。

目标：拆成 `_build_job_output_tool(runtime) -> ToolDefinition`、`_build_job_list_tool(runtime)`、`_build_job_kill_tool(runtime)`，`register_job_tools` 只剩 `tools.register(...)` ×3。注意闭包捕获的 `runtime`/`manager` 参数按现有签名逐个核对。

### 3.3 `harness/subagent/control.py::register_control_tools`（247 行，212–458）

现状：`send` / `interrupt` / `list` / `wait` 四个 `*_execute` 闭包 + 四次 `disposers.append(...)`。

目标：拆成四个 `_register_send(...)` / `_register_interrupt(...)` / `_register_list(...)` / `_register_wait(...)`，每个内部定义 execute 并 append disposer、注册工具，返回 `disposers`。`register_delegate_tool`（152 行）同法可拆，但**本轮不做**，避免一次改两个入口。

### 3.4 `local/server.py::create_app`（433 行，511–943）

现状四段：runtime 校验/构造与 lifecycle attach（511–559）；`lifespan` + `FastAPI(...)` + middleware（560–592）；7 个 `@app.exception_handler`（593–661）；`health_payload` + 全部路由（662–943）。

两种拆法（决策点 A）：

- **方案 A（保守，推荐）**：保持单模块单文件，同文件拆 `_resolve_runtime(...)`、`_install_exception_handlers(app, ...)`、`_build_health_payload(runtime, ...)`、`_register_routes(app, runtime, ...)`（路由注册按资源分成 2–3 个私有函数：会话/消息/审批/SSE、模型/健康/状态、特性路由）。`create_app` 变 ~40 行编排。
- **方案 B（彻底）**：每个资源一个 `APIRouter` 工厂模块（`local/routes_sessions.py` 等）。diff 大、import 图变化、`test_architecture_boundaries` 与 `create_app` fail-fast 契约（settings 不一致、feature 重复绑定、路由冲突）需要同步重写，不建议本轮做。

护栏：`tests/test_local_security.py`、`test_local_http_sse.py`、`test_local_errors_parity.py`、`test_local_features.py`、`test_local_view_model.py`、`test_local_sessions_recovery.py`、`test_local_session_lifecycle.py`、`tests/acceptance/test_local_state_observability_contracts.py`，以及前端契约所用的路由/状态码/错误信封断言。拆路由注册时用“注册前后 `app.routes` 路径+方法集合完全一致”的临时断言自查（写成一次性校验脚本，不入库）。

### 3.5 其余 ≥120 行函数（不在本轮必做，列入候选）

`openai_responses._translate`(256) / `openai_chat._translate`(162) / `translate_messages`(211)：协议翻译，按“请求块→响应块→工具调用”分段抽纯函数，风险中（适配器契约 10 余个测试 + loopback 假 provider）。`events.validate_event_data`(227)：校验分发可按事件族拆 `_validate_<family>`，风险中低（事件协议测试多）。`pipeline.dispatch`(222) / `batch.execute_tool_batch`(216) / `loop._step_attempts`(214)：核心调度，**默认不动**，除非单独评审。`validation.validate_extraction_output`(216)、`extractor.run_once`(177)、`http.create_memory_router`(172)、`config.from_env`(173)：可延后。

## 4. WP3（M-2）工具层去重与解析统一

### 4.1 公共助手合并（`memory/tools.py` 与 `memory_admin/tools.py`）

现状：两文件各有一份逐行相同的 `_call_view(title, kind)`；`_require_service(box)` 与 `_call_service(call)` 结构相同但异常文案、额外异常类型不同（admin 多 `MemoryPointNotFoundError`）。

目标：新增 `novel_app/tool_support.py`（纯叶子，只依赖 `bookfriend.harness.tools`），提供：

- `make_call_view(title, kind) -> Callable[[Mapping], GenericCallView]`
- `call_service(call, *, not_found: Mapping[type[Exception], tuple[str, str]], conflict: tuple[str, str], invalid: tuple[str, str], unavailable: tuple[str, str], log_event: str) -> T`：把“按异常类型映射为 `ToolRuntimeError`”的固定骨架收进来，各调用点只传自己的文案表与日志事件名。
- `require_service(box, *, disabled_message, not_ready_message) -> service`：只做 `enabled is False` / `service is None` 两查。

约束：`memory/tools.py` 与 `memory_admin/tools.py` 保留原有常量文案并作为参数传入，输出逐字不变；`memory_admin` 仍不得 import `memory.facade`/`memory.lifecycle`（工具支持模块仅依赖 harness）。`shared_contracts.py` 保持 stdlib-only 不动（架构测试会检查）。

护栏：`tests/acceptance/test_memory_admin_contracts.py`（80 例含 13 工具异常映射矩阵）、`test_memory_p15_surface_contracts.py`（记忆工具异常映射/文案）、`test_memory_points_and_feedback_contracts.py`。先核对是否有断言直接引用 `_call_service`/`_require_service` 名字（若有，改为行为断言或同步改引用）。

### 4.2 JSON 围栏解析统一

现状：`validation._parse_json`（40–59）与 `extractor._parse_selection_output`（382–402）各写一遍 ````json` 围栏剥离。

目标：`validation.py` 暴露 `parse_json_payload(raw_text: Any) -> Any`（即现 `_parse_json`，抛 `MemoryValidationError([_INVALID_JSON_MESSAGE])`）；`extractor._parse_selection_output` 改为调用它并捕获 `MemoryValidationError` 转成自己的错误列表。**注意行为差异点**：选择器当前对非 JSON 的错误文案是“页面选择输出不是合法 JSON”，统一后要保留该文案（在外层映射），不改变对外错误字符串。补 2 条先红后绿的契约测试：围栏包裹的页选择输出被接受、坏 JSON 的错误文案不变。

### 4.3 `memory_admin/tools.py` 13 个 builder 样板（2,114 行）

现状：每个工具重复“reject_unknown_args → 逐个 `_require_text`/`_require_positive_int` → `_call_service` → 组装返回 → `ToolDefinition(...)`”。

分两级推进（决策点 C）：

- **增量（推荐，低风险）**：抽 5–6 个参数读取小件：`_page_id_arg(args)`、`_base_version_arg(args)`、`_version_pairs_arg(args, page_ids)`、`_reason_arg(args)`、`_importance_arg(args)`、`_book_markdown_args(args)`、`_admin_call(box, context, call)`（合并 `_require_service + _bound_book_id + _call_service` 的固定四步）。每个 builder 预计从 ~90 行降到 ~55–65 行；schema 字面量保持原样（它们被 `test_admin_tool_parameter_and_output_schemas_contract` 精确断言）。
- **声明式重写（不做）**：用表驱动 spec 生成 schema + 校验；收益有限、行为漂移风险高，`additionalProperties`/错误文案/审批视图逐项对齐成本大。

护栏：`test_memory_admin_contracts.py`（含参数非法矩阵、错误映射矩阵、输出 schema 全键集断言、`_VALID_ADMIN_TOOL_ARGS` 全工具冒烟），每改 2–3 个工具跑一次该文件。

## 5. WP4（M-4）`B_MEMORY_SYSTEM_PROMPT` 去重瘦身（单独一批）

**现状**：`prompts.py:23–196`，10,395 字符、10 节；词频 必须 45 / 不要 21 / 禁止 18 / 严禁 7 / 不得 7 / 一律 4 / 绝不 2；`evidence_message_ids` 出现 18 次、`msg_id` 12 次、`禁止编造` 2 次（另有“严禁编造”等同义表述）；同一约束在 §5 / §7 / §8 / §10 分别重述。`MEMORY_PROMPT_VERSION = "memory-b-v0.5"`；3 个测试钉版本字面量（`test_memory_p11_foundation_contracts.py:296`、`test_memory_p13_extract_worker_contracts.py:824`、`test_memory_v3_lifecycle_contracts.py:537`），5 处引用 `B_MEMORY_SYSTEM_PROMPT`（断言“非空、>200 字、含关键输出格式字面量”）。

**目标（两档，决策点 B）**

- **档 1 · 结构性去重（不改语义措辞）**：把每条约束归位到唯一小节；其它小节只写“见第 X 节”或删除重复句。预期 10,395 → ~7,500–8,000 字符，保留全部既有规则句与关键中文术语，规则集合不变。
- **档 2 · 判据化改写**：在档 1 基础上把“必须/严禁/绝不”的堆叠改成“条件 + 判据 + 一句理由”，删掉代码侧已强校验的重复威慑（如 `schema_version`、长度上限、id 存在性由 `validation.py` 兜底）。预期 ~6,000 字符以内，但**会改变模型输出分布**，必须真模型回归。

**步骤（档 1）**

1. 建“规则清单”对照表（文档内表格，不入代码）：每条规则一行（规则 ID、原所在节、保留位置、是否重复）。
2. 逐节改写 `B_MEMORY_SYSTEM_PROMPT`；只动重复与组织，不改判定条件；`render_batch_user_prompt` / `render_page_selection_user_prompt` 的动态注入与 `_FIXED_TAIL_LINE` 不动。
3. 版本号 `memory-b-v0.5` → `memory-b-v0.6`；同步 3 处测试字面量与 `docs/memory-system-design.md` / `docs/memory-coding-spec.md` 里引用的版本。
4. 先红后绿：先写/改测试断言 v0.6 与“重复规则不再出现”（用独立字面量断言旧的重复句已并入某节——只断言最终保留的关键句子与总长度上限，不用源码片段守卫），再改提示词到绿。
5. 回归：`test_memory_p13_extract_worker_contracts.py`（提示词/校验/extractor/worker）、`test_memory_points_and_feedback_contracts.py`、`test_memory_v3_lifecycle_contracts.py`、`test_memory_production_path_contracts.py`。

**真模型校准（档 2 必需、档 1 建议）**：现有真模型校准脚本与三轮种子在仓库外 `bookfriend-calib-t38/`（DEC-031 记录）；需可用模型与额度。若无可用模型：只做档 1 并明确登记“未重跑真模型”，不得声称档 2 已验证。

**风险/回滚**：模型行为风险中等（提示词是运行时生产物）；回滚 = 还原 `prompts.py` + 版本号 + 3 处字面量。

## 6. WP5 剩余小项

- `worker.py` 11 处 `getattr(report/..., "status"|"error"|...)`：把 `ExtractRunReport` 定为协议（`extractor.py` 已有 dataclass），测试假对象补齐属性后改为直读；与 WP3 同批做，风险低。**注意**：`test_memory_p13` 的 `_FakeExtractor` 返回真实 `ExtractRunReport`，`_NoWorkExtractor` 同；个别测试传 `None` 的路径（`MemoryWorker(None, None, ...)` 只调 `_finish_run_job`）需保留 `extractor is not None` 判空。
- 剩余 2 处 settle-window 盲睡（`test_memory_event_driven_ingest_contracts.py:545` 生命周期监听、`test_memory_p13_extract_worker_contracts.py:1812` 冷却停止）：各增加一个“哨兵事件 + 有界等待”即可去掉 sleep；若改造后比原断言更绕，保留并在测试注释说明理由。
- `facade.render_user_profile` / `render_memory_points` 同构计预算循环：抽 `_render_budgeted_lines(entries, *, header, max_items, max_chars, render_line, omission_note)`，两处共用；纯函数、易测。

## 7. 决策点（需要确认）

- **A. `create_app` 拆法**：方案 A 同文件私有注册函数（推荐）vs 方案 B 拆 APIRouter 模块。
- **B. 提示词口径**：档 1 结构性去重（推荐，低风险、可不依赖真模型）vs 档 2 判据化改写（需真模型校准与额度）vs 本轮不做。
- **C. 管理工具去样板**：增量抽小件（推荐）vs 声明式重写（不建议）。
- **D. 是否纳入 harness 大函数**（`_translate`、`validate_event_data`）：默认**不纳入**，只做 `novel_app`/`local`/`memory` 侧；若要动 harness，需单独一批并全量跑 harness 边界与事件协议测试。

## 8. 批次顺序与门禁

| 批次 | 内容 | 门禁 |
|---|---|---|
| B1 | WP1 抽 `apply_extraction_result` + 2 条跨段原子性测试 | 记忆 5 个测试文件 + ruff |
| B2 | WP2.1 `create_novel_domain` 拆 4 个工具构建函数 | 书友域/架构/记忆相关 + ruff |
| B3 | WP2.2–2.3 `register_job_tools` / `register_control_tools` 拆构建函数 | jobs/subagent/loop 相关 + ruff |
| B4 | WP2.4 `create_app` 按决策 A 拆 | local 全套 + 前端相关 HTTP 契约（后端侧）+ ruff |
| B5 | WP3 工具支持模块、JSON 解析统一、admin builder 增量去样板、WP5 小项 | 记忆 admin/工具/契约全集 + ruff |
| B6 | WP4 提示词（按决策 B）+ 版本与文档同步 | 记忆提示词相关 + 全量后端（若档 2 另需真模型记录） |
| 收尾 | 全量 `pytest tests`、`ruff check src/bookfriend tests tools`、`compileall`、`project_knowledge update/check`；更新 `verification.md` §0、`ai-coding-review.md`（新增“整改记录（二）”）、`contracts.json`、`decisions.json` | 全绿后交付 |

每批完成即登记一次 `verification.md`？不：按项目约定只在最终或明确节点更新 §0，中间批次在当日日志记录即可，避免计数频繁抖动。若某批出现行为变更点，单独写先红后绿测试并在 DEC-032 追加 `supersedes`/新决策记录。

## 9. 执行结果（2026-12-29，DEC-033）

- 已按决策执行：A=方案 A（同文件私有函数）；B=档 1 结构性去重；C=未动（memo：`memory_admin/tools.py` builder 抽小件评估后未做）；D=未纳入 harness 大函数；范围=B1–B6。
- B1–B4 为纯等价重构，现有契约全绿；B5 只合并工具助手与 JSON 解析；B6 提示词 10,395 → 9,645 字符、版本 `memory-b-v0.6`、真模型未重跑。
- 实际验证：全量后端 955 例通过（953 + 2 条新增跨段回滚护栏），ruff/compileall 通过；详见 `docs/verification.md` §0 与 `docs/ai-coding-review.md` §2.8。
- 未完成项：admin builder 抽 `_admin_call`、worker 报告字段 `getattr` 直读、facade 渲染循环合并、2 处 settle-window 盲睡；提示词未到 7,500–8,000 目标。


## 10. 执行结果（续，2026-12-30，DEC-034）

- 第二批暂缓项全部落地：`memory_admin/tools.py` 抽 `_admin_call`（13 builder / 14 调用点）；`worker.py` 报告字段直读并去 `settings` 反射兜底；`facade` 两个渲染预算循环合并为 `_join_budgeted_lines`；两处 settle-window 盲睡改确定性等待。
- 吞错审计：61 处 `except …: pass` 中 43 处补日志（8 个文件新增日志器），18 处受控惯用法逐条确认保留，清单见 `docs/ai-coding-review.md` §2.9。
- 未做：42 个 ≥120 行函数拆分（harness 按方案 D 不纳入，novel_app/memory 侧亦未继续拆）、提示词档 2 与真模型校准、前端/Playwright 复跑、提交。


## 11. 执行结果（续二，2026-12-30，DEC-035）

- 43 个 ≥120 行函数全部拆分至阈值以下（0 个），最长 119 行；覆盖记忆/书友/本地/harness 全部文件，等价重构 + 全量 955 例通过。
- 拆分清单与方法见 `docs/ai-coding-review.md` §2.10。
- 仍未做：提示词档 2 与真模型校准、前端/Playwright 复跑、提交。
