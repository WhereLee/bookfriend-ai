# 验证与已知边界快照

本文只记录**最近一次已完成的验证快照、测试地图与当前已知边界**。历史逐轮报告、旧测试计数与已删除的评测计划不再保留在文档树（需要查 git 历史）。测试/构建计数只在本文件维护，其他文档只链接此处。

## 0. 当前快照：禁止静默降级修复（10 项 + 删会话父子清理链）（2026-12-28，`feat/local-single-user` @ `b5f73c1` + 本轮未提交工作树改动）

用户准则“工程级架构不允许降级（指架构与实现质量降级：静默兜底/静默降级、绕过契约换能跑、特判补丁）”经全仓审计确认 **10 处**静默降级/状态替换点后拍板“都修”。本轮按根因重构收敛，禁止局部特判补丁，跨模型容灾回退保留但全链路显式可观测。总纲见 [architecture.md](architecture.md) §9 第 12 条，数字/字段契约见 [harness-standards.md](harness-standards.md) §1/§2.2/§2.3/§3/§4/§5/§6、[novel.md](novel.md) §2/§4 与 [frontend/README.md](../frontend/README.md)。

- **10 项根因修复落地（owner 契约先行 → 独立 verifier 先红后绿 → 根因实现）**
  1. **`remove_rule` 静默跳过坏书留悬空 `rulesUsed`**：`novel/store.py` 删除吞错 `continue` 的 `_clear_rule_usage`，改为锁内零写入全量预检 `_plan_rule_usage_updates`（`_book_target`+`_read_book_payload` 严格校验并在内存预序列化）+ `_apply_rule_usage_updates`；先写所有待改 `book.json`、最后原子写 `rules.json`（先清引用后删定义）。任何书坏/越界/IO 失败即整体中止、零文件改动（`tests/acceptance/test_novel_rule_atomic_contracts.py` 9 用例）。
  2. **会话列表吞坏会话与成对缓存错配**：新增 `list_sessions_report()`，`GET /api/sessions` 返回 `{sessions, errors}`（与书架对称；`SESSION_CORRUPT`/`SESSION_VERSION_UNSUPPORTED` 消毒文案不含路径）；`_list_cache`/`_list_errors_cache` 共用版本号成对失效；`list_sessions()` 保持 list 兼容内部调用；`_unloaded_listing` 仅捕 `SessionNotFoundError`，并发已删会话跳过。前端 `api.listSessions` 返回归一化 `SessionsPayload`，书架与工作区挂载共享 `SessionIssuesBanner`（`role="status"`、含数量 `aria-label`、只渲染 `message`/`code`）。
  3. **状态读取伪装空态/`missing`**：`_events_need_resume` 去掉 `except Exception: return False`；`_subagent_summary` 仅真不存在返回 `missing`，投影畸形抛 `LocalError(code="STATE_READ_FAILED")`、损坏子会话抛 `CorruptSessionError`；`subagents_info` 直接 `_read_events` 不兜底 `[]`；`jobs_info` 序列化失败抛 `STATE_READ_FAILED`；新增登记错误码 `MODEL_SELECTION_PERSIST_FAILED`（500 retryable）与 `STATE_READ_FAILED`（500 retryable）。
  4. **分页游标失效伪装空页**：`SessionProjection.page` 在 `before` 已不可见且 `before>0` 时返回 `cursor_stale=True`，HTTP 恒带 `cursorStale`；前端 `loadEarlier` 遇 `cursorStale` 重新 `getSession` 并以 `snapshot` 重置窗口/游标（`loadingEarlier=false`）、弹 info toast 并返回 `true`；重同步失败保留消息/游标并报错。
  5. **协议自动替换/多源死代码**：`protocols.py` 重写精简，删除 `AGENT_REQUIRED_CAPABILITIES`/`ProtocolSelection`/`configured_protocol_order`/`protocol_preference`/`select_protocols`；协议按 `{prefix}PROTOCOL`→`HARNESS_PROTOCOL`→`chat_completions` 单源解析并在 `ModelEndpoint.__post_init__` 用 `normalize_protocol` 启动期 fail-fast 归一；`mimo` 在 `api_key` 非空且 headers 未含（大小写不敏感）时默认注入 `api-key` 头。
  6. **`model-selection.json` 读写静默替换**：`select_model` 改为先 `_persist_model_selection`（失败清临时文件抛 `MODEL_SELECTION_PERSIST_FAILED`）再改内存路由；读坏/路由不匹配回退主路由并置 `modelSelectionWarning={code:"MODEL_SELECTION_IGNORED",message}`（`GET /api/health` 暴露，前端去重 warning toast + 工作区 `role="status"` 警告条），成功重选后清除；文件不存在仍静默默认。
  7. **摘要暖前缀扁平化与 usage 漏算**：`LlmSummarizer` 默认 `warm_prefix=True`、请求不带 `tools`；暖前缀不可 1:1 重放或按 `block_overhead_tokens`+`estimate_block` 估算输入超 `max_input_tokens` 时记日志并抛 `CompactionError(code="summary")`（不调用 LLM），仅显式 `warm_prefix=False` 走扁平 transcript；usage 聚合统一 `USAGE_EVENT_TYPES`（`assistant/message`/`assistant/attempt`/`compaction/summary`），摘要缺 usage 时估算并标 `usageEstimated:true`（事件校验拒绝非 `True` 值）并计入 `estimatedCalls`。
  8. **跨模型回退/熔断跳路由静默**：新增 `CircuitSkip` 帧（`next_provider/next_model` 为下一候选或 `None`），`AgentLoop` 对 `FallbackSchedule`（`kind="switch"`）与 `CircuitSkip`（`kind="circuit-skip"`，`failure.code=PROVIDER_CIRCUIT_OPEN`）落持久非 surface 事件 `llm/fallback`（严格校验，`llm_fallback_data` 构造）；`SessionView.lastFallback`（`views.py`/`read_model.py` 同源 fold）随快照/视图下发。前端收到 `llm/fallback` 立即弹按事件 `seq` 去重 warning toast（“已切换备用模型”/“模型线路熔断跳过”）并合流刷新，`Thread` 在 `retryState` 前渲染 `lastFallback` 常驻警告条（`data-testid="fallback-notice"`，区分 `circuit-skip` 继续尝试下一候选/已无后续候选线路）。
  9. **前端 SSE 异常帧静默丢弃**：`onmessage` 遇 `parseStreamMessage===null` 弹 `dedupeKey="sse-invalid-frame"` 去抖 warning toast（“实时流数据异常”）并 `scheduleRefresh()` 从 `GET /api/sessions/{id}` 权威重同步，不关闭/不重连 EventSource（与 DEC-011 overflow/closed/onerror 重连策略互补）。
  10. **错误码/状态可观测测试同步与构建产物**：契约/错误目录/HTTP 会话列表前端同步构建发布。

- **红/绿证据与测试独立性**
  - **独立出题**：三份后端验收测试由独立 verifier（verifier-novel / verifier-state / verifier-core）从 owner 契约先写，期望值用独立字面量（不 import 生产常量当 expected，无裸 `Exception`、无 `skip/xfail`）。**实现者未修改任何一份 verifier 验收测试的断言或预期**。
  - **先红**（实现前）：`test_novel_rule_atomic_contracts.py` **2 passed / 7 failed**；`test_local_state_observability_contracts.py` **2 passed / 20 failed**；`test_fallback_usage_compaction_contracts.py` **1 passed / 11 failed**（合计 **5 绿 / 38 红**，失败均为目标契约尚未实现的断言失败，非测试语法/导入错误）。注：Windows 无 symlink 权限（`winerror 1314`）时 junction 负例由 verifier 用 `cmd /c mklink /J` 构造，不 skip。
  - **转绿**：三份验收套件合并跑出 `34 passed`（state+core）及 novel 相关回归全绿；随后全量回归全绿。前端新行为测试 `tests/api/sessionList.test.ts`（3 例）与 `tests/features/DegradationVisibility.test.tsx`（8 例）按 `frontend/README.md` 独立契约编写，11/11 通过。
  - **非验收测试按契约同步（不涉及验收断言弱化）**：`tests/test_local_errors_parity.py` 的独立字面量 `EXPECTED_CATALOG` 补登 `MODEL_SELECTION_PERSIST_FAILED: (500, True)`、`STATE_READ_FAILED: (500, True)`；`tests/test_novel_api.py` 中 `GET /api/sessions` 契约由旧 `{"sessions": []}` 更新为新契约 `{"sessions": [], "errors": []}`；前端 `tests/support/app.tsx` 的 `mockAppApi` 按新接口契约改为返回 `{sessions, errors}`（新增可选第 3 参 `sessionErrors`）。前端 `Thread.tsx` 回退警告条文案/样式与 README 对齐（`border-warning/30`、`provider/model` 标识、`circuit-skip` 用“继续尝试”表述而非“交由处理”）。

- **追加修复：删会话父子归属与 `ArtifactStore` 目录安全链（用户追问“什么叫做极端情况下”后拍板“那就修复吧”）**
  - **只读核查推翻/坐实的边界**：① 子会话 `.jsonl` 在删父后**保留**并非“归属没写死”，而是既有测试契约（`test_local_sessions_recovery.py` 断言 204 后子 `.jsonl` 字节不变、单独删子 409 `SUBAGENT_SESSION_READ_ONLY`），故**保留子 `.jsonl` 不动、绝不级联删子日志**；② 真根因是实现违背 `harness-standards.md` §4「父会话按 catalog 连带子会话回收 artifacts 目录」——`_artifact_owner_ids` 用 `except Exception: pass` 把父日志读取失败静默当成“没有子会话”，且它在 `_states.pop`/`_deleting` 标记之后、`try/finally` 之外执行（若抛异常会卡死 `_deleting`），随后先删父 `.jsonl` 再吞错删 artifacts（失败仍报 204）：因子 `.jsonl` 保留，启动 `cleanup_orphans` 永远不把残留子目录当孤儿清，形成**永久残留死结**；③ 连带坐实更严重的跨会话误删隐患：`ArtifactStore._component` 清洗目录名并截断 80 位，而合法 session ID 允许 128 位——前 80 位相同的两个长 ID 共用目录，`"../session-b"` 清洗后变成 `"session-b"`、`"../escape"` 变成 `"escape"`，会**误删别的会话 artifacts 目录**（verifier 先红测试中真实复现误删并返回 `1`）。
  - **owner 契约先行与独立先红**：先更新 `docs/harness-standards.md` §4（ArtifactStore 命名/删除安全契约、三阶段预检与提交契约、错误码表 `SESSION_DELETE_FAILED`）与 `docs/architecture.md` §5/§9 第 12 条；由独立 verifier 新写 `tests/acceptance/test_session_artifact_cleanup_contracts.py`（10 函数 / 11 用例），先红实测 **`3 passed, 8 failed`**（8 红均为新契约未实现；3 绿为快乐路径连带删子目录、header 版本号 `read_header` 已拦截 422、子只读 409/404 本就已满足）。**实现者未修改该验收文件任何断言**。
  - **根因实现与转绿**：`artifacts.py` 对合法 session ID（引用 `SESSION_ID_MAX_CHARS` 正则，无魔数）目录名取**完整原名**（不清洗不截断），仅 `session_id is None` 落 `_unowned`（不与合法 ID 碰撞），非合法 owner 的 `delete_session` 返回 `0` 不动任何目录、非 None 非法 ID 的 `write` 返回 `(None, "spill write failed: invalid session id")`，`delete_session` 的 `rmtree` `OSError` 上抛不吞；`runtime.py` 在 `_states.pop`/`_deleting` 变更**之前**完成归属预检（统一从事件 `_catalog_entries` 提取、`persistence.path(child_id)` 校验合法性），`UnsupportedSessionVersionError` 单独放行，其余 `CorruptSessionError` 与非法 `childId` 统一转为固定无路径文案的 `CorruptSessionError`（422 `SESSION_CORRUPT`，原异常仅留服务端日志）且零副作用；提交阶段保持 lease/dispose/close 顺序，**先回收全部主+子 artifacts 目录（失败抛 `LocalError(code="SESSION_DELETE_FAILED")`，500 `retryable=true` 中文无路径文案、父 `.jsonl` 保留）再 `unlink` 父 `.jsonl`**（失败仍 `AGENT_ERROR` 500）。转绿后验收 11 用例 + 相邻回归 **27 passed**。普通非验收测试仅 `tests/test_local_errors_parity.py` 的独立字面量目录补 `"SESSION_DELETE_FAILED": (500, True)`。

- **验证结果（同一最终工作树，2026-12-28）**
  - **后端全量与覆盖率（含上述追加修复后重跑）**：`.venv` Python `coverage run -m pytest -q` → **462 passed**（**49 测试文件 = 35 常规 + 14 独立验收**；`tests/acceptance/` 收集 **253**、非验收收集 **209**），耗时 **282.03s**，exit 0（其中认知独立验收 `test_project_knowledge_contracts.py` 76 用例在 39 契约/20 决策下同步全绿通过）。8 个 warning 均为既有 `test_novel_link_escape_contracts.py` 调用 `cmd /c mklink` 子进程时 GBK stdout 被 reader 线程按 utf-8 解码触发的 `PytestUnhandledThreadExceptionWarning`（Windows 环境既有噪声，非本轮引入、非失败）。`coverage report` **TOTAL 21,125 stmts / 5,307 missed / 75%**（门禁 `fail_under=70` 通过，exit 0）。
  - **静态检查**：`ruff check src/bookfriend tests tools` → `All checks passed!`（exit 0）；`python -m compileall -q src/bookfriend tests tools` → exit 0；本轮改动的 `harness/` 文件（含 `artifacts.py`）经 AST + 行扫描确认**零注释、零 docstring**。
  - **前端门禁与构建**：`pnpm lint`（`--max-warnings=0`）、`pnpm typecheck`、`pnpm test:coverage`（**31 文件 / 162 passed**，原 29/151 + 新增 2/11）全部 exit 0；覆盖率 Statements **82.37%**（2749/3337）、Branches **75.3%**（2622/3482）、Functions **85.94%**（648/754）、Lines **85.87%**（2456/2860），无阈值。格式：本轮改动文件均经 `prettier --write` 归一，按仓库 Windows CRLF 惯例执行 `pnpm exec prettier --check --end-of-line auto .` → **All matched files use Prettier code style!**（本地 `core.autocrlf=true` 下未改基线文件工作区为 CRLF，裸 `pnpm format:check` 会把 CRLF 报为 warn，属既有 Windows 环境差异，见 §4）。`pnpm build` 成功并同步产物至 `src/bookfriend/local/web/`：`assets/index-DpLgiTfG.js`（**928,769 B**）、`assets/index-C3aZrAm-.css`（**54,168 B**）、`index.html`（**1,287 B**），旧 `index-DKriwWFy.js`/`index-DlOrYaLA.css` 已移除。
  - **Playwright E2E（系统 Chrome）**：`pnpm e2e` → **10 passed / 6 spec**（**57.0s**，axe serious/critical=0，含移除规则流程）。环境说明：第一次在 WorkBuddy 沙箱内运行时，9 个用例的**业务断言均通过**但 teardown（`browserContext.close`/`apiRequestContext.dispose`）被沙箱注入的 `node-safe-delete-shim.cjs` 批量删除保护闸拦截（`SAFE_DELETE_BULK_CONFIRM_REQUIRED`，单回合 50 个临时 trace 文件阈值，第 1 例未达阈值而通过）；在非沙箱模式重跑同一命令 10/10 全绿。
  - **项目认知**：`docs/project/contracts.json` 更新为 **39 契约**（`ARCH-NO-SILENT-DEGRADATION` 总纲 + 10 项子契约 + `SESSION-ARTIFACT-CLEANUP` 删会话清理契约，既有契约补 tests）；`decisions.json` 新增 `DEC-015`~`DEC-020` 共 **20 条 accepted 决策**（`DEC-020` 记录本次删会话归属清理决策）；`benchmark-cases.json` **benchmark 12/12 全 PASS**。`python -m tools.project_knowledge update` 与 `check` 均通过（`0 错误`，新鲜度 `indexFresh=true, generatedFresh=true`）；当前索引规模 **211 模块**（138 Python + 73 前端）、**2,410 符号**、**4,413 调用候选**、**27 路由 / 11 工具 / 87 测试文件 / 524 静态用例**（指纹与生成物 SHA-256 以 `docs/project/generated/manifest.json` 记录为准；`verification.md` 不计入来源指纹）。认知独立验收 `test_project_knowledge_contracts.py` 已随最终全量 pytest 在 39 契约/20 决策下复跑全绿（含于 462 passed 内）。
  - **本地服务重启（按强约束）**：最近一次重启（删会话清理修复后）停旧（23620 / 26296）并启动：launcher PID **19008** → 监听 PID **9964**（已核实 9964 的 `ParentProcessId=19008`），监听 `127.0.0.1:8000`，日志写 `logs/server.out.log`/`logs/server.err.log`。`GET /api/health` → **200 `ok:true`**（provider `mimo`、model `mimo-v2.6-flash`、`modelSelectionWarning=null`）；`GET /` → **200** 且 HTML 引用 `assets/index-DpLgiTfG.js`（前端源码未因本次后端追加修复改动，产物保持该版本）。
  - **提交状态**：按用户要求**未执行 git commit / push**；工作树还保留用户上一轮已确认但未提交的 `docs/memory-system-design.md` 修改（本轮未改动该文件）。远端 CI 本轮未触发。
- **未跑/未验证**：真实付费模型回退/压缩实跑（仅 fake/scripted adapter 验证事件与视图链路）、真实浏览器手工点击验收、Firefox/WebKit、Linux/macOS 本地实跑（由后续推送 CI 覆盖）、远端 GitHub Actions（未推送）。

## 1. 历史与归档

- 2026-12-27 R3（项目认知系统落地，`d7c4ba4`+`e3adcaa`，CI run 52114421105 五项全绿）：落地 `tools/project_knowledge`（27 契约/14 决策/9 基准；76 认知验收用例；当时全量后端 408 passed / coverage 74%，前端 29 文件 151 用例，E2E 10 passed）；`.gitattributes` 固定 `docs/project/generated/* text eol=lf` 修复 Windows CI raw-hash 失败；当时本地重启 PID 20336/22620。
- 2026-12-27 R2：清理旧环境残留（`.env` 旧 memory 键、`data/memory/`、PostgreSQL `bookfriend_memory`）；补齐 41 个后端 + 10 个前端验收与 2 个真实后端 E2E；修复 `eval.run_case` 吞模型错误误报超时、`novel/store.py` library/chapters junction 越界；接入 `@vitest/coverage-v8` 与 CI `test:coverage`；提交 `aa5b41d` + 文档 `21c0425`，CI run 52053947953/52054213056 四项全绿（后端 332 passed / 74%；前端 29 文件 151；E2E 6 spec 10；详见 git 历史与本文件旧版）。
- 2026-12-27 R1：A 配置拆分（`.env`/`.env.example` `HARNESS_INSTRUCTIONS_FILES=off`、根 `AGENTS.md` 只给开发 agent）、9 种内部用户来源统一分类、前端 `tool-jobs` 隐藏/`AGENT_BUSY`/坏书 errors 归一/审批拒绝安静态；38 测试文件/291 passed、前端 27/141、E2E 5 spec/8。
- 2026-12-27 更早：文档/测试清洗（`docs/novel-eval-plan.md` 与旧 `docs/screenshots/` 删除，历史查 git）。
- 2026-12-26 及更早：旧 v2 拆除、引用/上下文用量、旧评测轮次与逐轮细节查 git（如 `4ba4244`、`bc68f90` 及更早提交）。当前评测器口径见 [novel.md](novel.md) §10。

## 2. 测试地图（只写职责；用例数与结果以 §0 为准）

### Python（`tests/`，49 文件 = 35 常规 + 14 独立验收）

- **独立验收层 `tests/acceptance/`（14 文件 / 253 运行期用例）**：
  - `test_session_artifact_cleanup_contracts.py`（删会话归属清理追加修复，10 函数 / 11 用例）：长 ID（>80）不截断独立目录、`../session-b` 等非法 owner 不误删现存目录、`write` 拒绝非法 session_id、`rmtree` OSError 上抛；未加载父会话删父连带清主/子 artifacts 且子 `.jsonl` 字节不变保留；父正文损坏/版本不支持预检 422 零副作用且响应不含路径；非法 catalog `childId` 422 不误删；artifacts 回收失败 500 `SESSION_DELETE_FAILED` retryable 保留父日志、重试 204 收敛；子只读 409/不存在 404 回归、新错误码登记。
  - `test_novel_rule_atomic_contracts.py`（本轮新增，9 参数化用例）：`remove_rule` 正常基线、坏书/越界链接/不可读书预检整体中止零文件改动、未引用目标规则的坏书也不静默跳过、提交顺序先清引用后删定义、写失败无悬空引用。
  - `test_local_state_observability_contracts.py`（本轮新增，22 用例）：协议归一 fail-fast 与单源环境变量、僵尸协议选择符号移除、`mimo` `api-key` 头注入与覆盖；`model-selection.json` 缺失/损坏/告警清除与持久化失败内存不变；`list_sessions_report` 错误码消毒/成对缓存/并发删除；子代理/任务/损坏状态显式错误码与信封；新错误码目录登记。
  - `test_fallback_usage_compaction_contracts.py`（本轮新增，12 用例）：`switch`/`CircuitSkip` 落 `llm/fallback` 与 `lastFallback` fold/下轮清空/全熔断回合失败、摘要默认暖前缀保角色不带 tools、超预算/不可重放抛 `summary` 不调用 LLM、显式扁平 transcript 例外、`compaction/summary` usage 计入聚合与 `usageEstimated` 标记/校验、投影与 HTTP `cursorStale`。
  - `test_project_knowledge_contracts.py`（R3 新增，76 用例 / 3,076 行（2,752 非空行）；独立黑盒 CLI 验收：真实仓库只读事实/注册表/生成物/基准抽查；临时 fixture 的 update→check→stale→update、幂等/确定性/CRLF 归一、注册表/锚点/决策/基准/坏链接负例、update 失败不覆盖、find/module/symbol/contract/decision/impact（含 git `--changed`）/context L0–L3/`--output` 字节一致/benchmark/usage exit2、只读快照）。
  - `test_http_message_pagination.py`（HTTP 尾部窗口 + `before`/`limit` 游标跨页重组、不重不漏、非法 limit 400、缺失会话 404）。
  - `test_instructions_contract.py`（显式 instructions 进 prompt 且 cwd 诱饵 AGENTS 不串入、`off` 禁用、空配置自动发现、`.env.example` 必须 `off` 且该配置不加载 AGENTS、`.gitignore` 排除 `.env` 保留 `!.env.example`）。
  - `test_message_source_classification.py`（9 种内部来源独立字面量构造；标题/投影/Runtime；`_last_real_user_text`、`first_user_brief_seqs`；合法与畸形事件校验；函数级探针已注明）。
  - `test_http_compact_resume_contracts.py`（HTTP compact 成功 200/一次 `compaction/start→summary→end`/checkpoint/续聊与 no-op；resume 404 `SESSION_NOT_FOUND` 信封、无 pending 200 `resumed:false`、运行中 409 `AGENT_BUSY` retryable=true 且 cancel 后恢复）。
  - `test_backup_restore_contracts.py`（13 组损坏归档参数化拒绝且无半恢复残留；force+checksum 中途失败回滚；CLI 缺 manifest exit 2）。
  - `test_eval_case_contracts.py`（适配器 RuntimeError → `status=error` 含 code+message；挂起 timeout；CONTENT_REFUSED 耗尽 → error/calls=3/retryState exhausted；缺失书 → `LocalError`；wait_for_turn 运行中/retry active/终止性错误 stub）。
  - `test_cross_process_lock_contracts.py`（真实子进程共享读并发、读阻塞写、写阻塞读、释放可重获；严格清理）。
  - `test_novel_link_escape_contracts.py`（真实 junction/symlink：chapters/library/novel 根/book_id/book.json/章文件越界正确错误码、外部快照不变、list_books errors 归位；finally 清理；POSIX 文件 symlink 分支由 Linux CI 覆盖）。
  - `test_search_query_cache_contracts.py`（8/100_000 上限、LRU、超匹配数不入查询缓存仍复用行缓存、分页正确、默认缓存最多 8 条）。
- 架构/边界守卫：`test_architecture_boundaries.py`、`test_harness_boundaries.py`、`test_novel_service.py`、`test_local_web_ui.py`。
- 内核与标准：`test_standards_config.py`、`test_session_events_repair.py`、`test_session_read_model.py`、`test_compaction_invariants.py`、`test_agent_lifecycle.py`、`test_tools_approval_budget.py`、`test_llm_resilience.py`、`test_llm_adapter_contracts.py`、`test_harness_fixes.py`、`test_local_errors_parity.py`。
- 本地运行时/HTTP/SSE/安全/生命周期：`test_local_features.py`、`test_local_http_sse.py`、`test_local_read_model.py`、`test_local_view_model.py`、`test_local_session_lifecycle.py`、`test_local_sessions_recovery.py`、`test_local_orchestration.py`、`test_local_sse_wake.py`、`test_local_security.py`、`test_artifacts_and_index.py`、`test_backup.py`。
- 书友域：`test_novel_import.py`、`test_novel_rules.py`、`test_novel_reading.py`、`test_novel_service.py`、`test_novel_search_cache.py`、`test_novel_data_safety.py`、`test_novel_cross_process_lock.py`、`test_novel_cli.py`、`test_novel_api.py`、`test_novel_eval.py`、`test_novel_acceptance.py`。

### 前端 Vitest（`frontend/tests/`，31 文件 / 162 用例；本轮已重跑全量 + coverage）

- API/纯逻辑：`api/{client,novel,sessionList}`（`sessionList` 为本轮新增 3 例：`listSessions` 信封与坏项/空白 message 归一化契约）、`lib/{citations,errorGuidance,helpers,sessionExport,sessionState,stream,threadPagingReducer,threadReducer}`。
- 通用组件/壳/交互：`components/{Markdown,ToolViews}`、`features/{AppFlows,Composer,ContextUsage,DegradationVisibility,Inspector,ModelSelect,Sidebar,Thread,ThreadPaging,ThreadConnection,ToolCard,Topbar,useStickToBottom,WorkspaceExport}`（`DegradationVisibility` 为本轮新增 8 例：书架/工作区会话错误横幅、`modelSelectionWarning` toast 与警告条、SSE 异常帧去抖提示+权威重同步且不重连、`llm/fallback` toast 去重与 `lastFallback` 两种警告条、`cursorStale` 窗口重置与失败保留）。
- 书友产品壳：`features/{NovelApp,NovelCitation,NovelImport,NovelUtils}`。
- R2 新增/加强：SSE_OVERFLOW/closed/onerror 重连；导出历史/下载异常与重试；loadEarlier 失败/重试；NovelCitation 章节/原文失败、空结果；审批拒绝安静态与普通错误；`tool-jobs` 过滤；坏书 errors 警告。

### Playwright E2E（`frontend/e2e/`，6 spec / 10 用例；本轮已全量重跑 10 passed）

- `integrity.spec.ts`（坏书警告 + tool-jobs 隐藏 2 例）、`interaction.spec.ts` 3、`novel-reading.spec.ts` 1、`quality.spec.ts` 1、`shell.spec.ts` 2、`tool-progress.spec.ts` 1；系统 Chrome，axe 每轮 17 次（quality 12 + shell 4 + novel-reading 1），serious/critical=0。
- fixture：真实 FastAPI + `LocalRuntime` + SSE + `build_novel_feature` + 脚本化 adapter；`install_test_hooks` 仅注册 test-only `POST /__e2e/sessions/{id}/tool-jobs-notice`（不进生产 app）；`integrity.spec.ts` 在隔离 `E2E_DATA_DIR/novel/library/bad-e2e-book` 写坏书并 `finally` 清理；`fixture_server.py` 同时作为认知索引的测试支持条目（`python/e2e`，不进模块）。`real-smoke.mjs` 为手工脚本，不自动运行。

## 3. R3 独立验证与红/绿证据

- **顺序**：Lead 写 `docs/project/README.md` 契约与 §5.1 JSON 约定 → impl-knowledge/knowledge-content/verifier-knowledge 并行（编码、资产、验收）→ 期间 Lead 审阅/裁决（core 是否进 L1、fixture_server 测试条目、错误信封/退出码/stale 语义、NOVEL-BACKUP 锚点）→ 独立验收全绿后 Lead 宣布冻结 → verify-knowledge 执行 task-22 最终验证 **PASS** → Lead 补写本验证快照与记忆文档（纯文档改动后请 verifier 轻量复核）。
- **红/绿**：
  - 先红：实现未落地时 `pytest tests/acceptance/test_project_knowledge_contracts.py -q` → **71 failed / 1 passed**（`No module named tools.project_knowledge.__main__`；生成物不存在，8.02s）。
  - 首版实现：**66 passed / 10 failed**；其中 5 个同一**真实缺陷**：`overview` 误用 `stats['sourceKinds']` 触发 `KeyError`（`sourceKinds` 在 index 顶层），impl 修复后转绿；另 5 个为 verifier 按 README §8/§5.1 修正的测试假设（`fixture_server.py` 在 tests 清单为 `python/e2e`、`impact` 显式 target 计入 changedFiles、check benchmark 只断言错误 code 等），非产品缺陷。
  - 第二轮：**75 passed / 1 failed**，唯一失败为 verifier 修改 `tests/**/*.py` 后生成物 stale（真实 freshness 行为），impl 重跑 `update` 后 **76 passed**；后续复跑 98.00s / 75.78s / 72.34s / 71.75s 均 76 passed 0 failed；集成修复后最终重验 **76 passed / 72.31s**。
  - **提交前集成修复**：Lead 首次 `git add` 后 `git diff --cached --check` 报 `docs/project/generated/repo-map.md:575: new blank line at EOF`；根因 `tools/project_knowledge/artifacts.py::render_repo_map` 末尾多一次 `add("")`（尾字节 `\n\n`）。Lead 删除该空 add（1 行修复），重新 `update`：index 不变，repo-map 变为 83,054 B / 574 行、manifest 随哈希更新；`docs/verification.md` 同步新哈希/行数后重新冻结，verify-knowledge task-22 重验 PASS（新窗口 21:05:40–21:11:12，见 §0）。此缺陷是生成物纯格式问题，验收测试首轮未覆盖尾空行，但 `git diff --check` 捕获并已纳入最终门禁（提交前 `git diff --cached --check`）。
  - 内容侧：独立自检 27 契约 / 14 决策 / 9 基准锚点、glob、引用一致；`check` 0 errors；`benchmark` 9/9；`NOVEL-BACKUP` 初锚 README 偏弱，复核后改为 `docs/harness-standards.md` §8（与搜索缓存契约共用标题，README §4 允许）。工具允许同标题多契约；验收测试按每条 heading 在对应 doc 唯一命中校验。
  - 实现自测（仓库外 fixture，不写仓库 tests）：810 checks / 0 failures，覆盖 update→check→stale→update、27 类无效注册表/锚点/模式/决策取代/基准期望、坏链接、update 失败保留旧产物、`impact --changed` 暂存+未暂存+未跟踪、context `--file/--contract/--output` 字节一致、缺索引错误、usage exit2、只读快照、`.env/data/logs` 不泄漏。
  - **收尾 CI 可移植性修复**：首个 R3 推送 `d7c4ba4` 的远端 CI 中 `backend-windows` 暴露 raw-byte 哈希在 Windows CRLF 检出差 1 失败（其余 4 job 绿）；修复 `.gitattributes` 固定 `docs/project/generated/*` 为 LF（`text eol=lf linguist-generated=true`），未改工具/验收测试/生成物内容；修复提交 `e3adcaa` 的 CI run 52114421105 五项全绿（`backend`/`backend-windows`/`knowledge`/`frontend`/`e2e`）。
  - **独立性与质量**：验收测试只通过公开 CLI + 落盘产物观察，期望为 README 字面量/独立推导；无 `skip/xfail`、无 `inspect.getsource`、无 `import tools` 内部实现、无源码字符串守卫；真实仓库用例只读（update 仅在 tmp fixture）；测试自身为指纹输入，冻结前已稳定（SHA-256 `fa7da8b6…d92ca`）。
- **归属**：`tools/**` 与 `docs/project/generated/**` 由 impl-knowledge；`docs/project/{contracts,decisions,benchmark-cases}.json` 由 knowledge-content；验收测试由 verifier-knowledge；README §5.1 裁决、AGENTS/README/architecture/frontend README/CI/verification、服务重启、最终复核与提交由 Lead 完成。Lead 未修改实现/测试换绿。

## 4. 已知边界与待处理

- **项目认知系统边界（R3，详见 [project/README.md](project/README.md) §8）**
  - 静态索引不是程序分析器：Python 不解析动态分派/`getattr`/字符串反射/别名重绑定；前端为声明/导入/词法调用与 JSX 引用级（非 TS 类型检查器/调用图，HOC/动态组件/重导出链/模板字符串内调用可能漏，同名方法可能多边）；路由仅静态字面量/字符串常量/f-string 可求值部分；工具仅 `ToolDefinition|ToolSpec(name="…")`；事件常量仅模块级 `*_SOURCE_KINDS` 字符串集合。
  - `impact` 是候选影响面：基于模块 import 图、词法调用、直接测试导入与契约 code/tests 模式；不证明运行时行为，不替代测试/评审。`impact --changed` 对未跟踪的新源码文件只进 changedFiles/targets，`update` 后才成为索引模块。
  - `context` 是确定性词面匹配（ASCII 词 + 中文二元组），不理解同义词/隐含需求；无命中时返回警告与入口，不编造。L2 按命中契约全量展开 code/tests（示例 42 文件/34 测试），未设人为上限；交付后 agent 仍须阅读精确源码/文档。`benchmark` 只验证词面召回覆盖，不是模型答题正确率；真实模型理解质量未评测。
  - 契约/决策靠人维护：`check` 保证 schema/锚点/路径/测试存在/`update` 新鲜度/链接/基准引用，但无法判断“新行为是否应该登记契约/决策”或断言强度；靠更新纪律、独立验收与评审。没有真实测试的契约无法登记（tests 非空）；测试可能空洞覆盖。
  - 测试映射基于直接 import：setup/helper/动态导入不自动关联；跨层 E2E 通过契约 tests 显式登记；静态 `testCases`（当前 514）与运行期 pytest/Vitest 数（当前 451/162）口径不同。
  - 文档链接校验为近似 Markdown 语法（跳过代码块/行内代码/外链/`#` 锚点；不覆盖 HTML/参考式链接/图片）；`docs/project/generated/*` 被视为 update 将生成的计划产物，避免首次 update 前死锁；生成物缺失由 `freshness` 报错。
  - 性能/健壮性：无缓存，`check`/查询每次重建索引（约 4–6s）；`update` 全量校验通过后逐文件 tempfile+`os.replace`，三文件写入阶段极端 IO 失败未做跨文件事务回滚（正常路径未触发、失败前不写已在 fixture 验证）；`repo-map.md` 83KB、`index.json` 1.85MB、认知验收单文件 3,076 行（2,752 非空行）/125,575 B（约 123KB），属为完整性付出的维护成本（后续可拆分/压缩，但不影响当前契约）。
  - **每次编码后的纪律仍是人的责任 + CI 机械门禁**：`update`/`check` 只能发现“输入变了生成物旧了/锚点/链接/基准坏了”；忘记更新契约/决策语义或验证快照时，`check` 不会理解业务语义；必须按 [project/README.md](project/README.md) §6 与 AGENTS.md 硬性步骤执行。CI `knowledge` job 只跑 `check`（不跑 `update`、不调用真实模型）。
- **环境/运行指令**：本机旧残留已清理（`.env` 无 `HARNESS_MEMORY_*`、`data/memory/` 不存在、PostgreSQL `bookfriend_memory` 已 DROP；`.env` 仍为未跟踪本地文件；`HARNESS_INSTRUCTIONS_FILES=off`，根 `AGENTS.md` 只给开发 agent；新环境从 `.env.example` 复制即 off）。
- **R2 仍有效的安全/功能边界**：`data_dir` 自身可为链接；`novel`/`novel/library` 越界 `STORAGE_ERROR`，`<book_id>` 越界 `INVALID_BOOK_ID`，书内 `book.json`/`chapters`/章文件链接越界 `BOOK_CORRUPT`，规则/临时文件越界 `STORAGE_ERROR`；链接 artifact 报错并保留（不自动移除）；TOCTOU 不在威胁模型；Windows 本地用 junction 验证，POSIX 文件 symlink/`fcntl.flock` 由 Linux CI 覆盖。评测错误回合 `status=error` + `CODE: message`（setup 异常为 `LocalError`），`retryState.active` 不提前结束；仅真正无输出无错误才 timeout；`NovelError:` 字面前缀不是契约。审批拒绝仅在 ToolCard/Markdown 安静显示“已拒绝”，`TOOL_ABORTED` 仍“失败”，原始 JSON 保留协议字段/内部通知；E2E 审批仍只经 fixture `save_note`，tool-jobs 注入为 fixture-only。
- **本轮 10 项修复引入的显式行为边界（非缺陷，属“显式失败优于静默脏数据”取舍）**：`remove_rule` 只要书库中存在任一书目目录校验失败（即使该书未引用待删规则），规则删除即整体阻断，需先修复或移除坏书；`modelSelectionWarning` 在重启读到坏选择文件后非阻塞提示，直到用户成功 `PUT /api/model` 才清除；SSE 异常帧提示 1.8s 去抖窗口内合并为 1 条 toast，但 `scheduleRefresh` 仍按合流守卫执行；`lastFallback` 只保留本轮最近一次 `llm/fallback`（同轮多次切换的完整轨迹在事件 JSONL 与各次实时 toast 中）。删会话清理链路的显式边界：父 `.jsonl` 正文损坏或 catalog 含非法 `childId` 时拒绝删除并返回 422（需外部人工处置损坏文件，不做绕过状态机强删）；若 artifacts 目录因外部占用/权限长期无法删除，删除返回 500 `SESSION_DELETE_FAILED`（retryable=true）直到故障解除，不退化为“先删会话记录留孤儿文件”；子会话 `.jsonl` 按既有契约保留（其只读事件日志不占 artifacts 配额目录）；历史 >80 位 ID 对应的旧 80 位截断目录不再归属任何新会话，由启动 `cleanup_orphans`（若其 80 位名不在 `sessions/*.jsonl` 中）或全局配额 LRU 自然回收，代码不做按前缀猜测的兼容删除以防误删另一会话。
- **前端覆盖率**：`@vitest/coverage-v8@5.1.2`、`pnpm test:coverage`、text/text-summary、无阈值、不落盘 lcov/html；include `src/**/*.{ts,tsx}`；本轮实测 Statements **82.37%** / Branches **75.3%** / Functions **85.94%** / Lines **85.87%**。
- **技术债**：`tests/test_harness_fixes.py` 巨型白盒；R3 新增认知验收单文件 3,076 行（2,752 非空行）/125,575 B 偏大；`index.json` / `repo-map.md` 体积较大；测试 QueryClient `retry:false` 与生产 `retry:1` 不一致；部分 E2E 使用 CSS/精确样式/时间等待；`pnpm format:check` Windows CRLF 噪声（`core.autocrlf=true` 工作树未改基线文件为 CRLF，裸 check 报 warn；本地惯例 `pnpm exec prettier --check --end-of-line auto .` 已通过，CI Linux LF 跑默认 `format:check`）；`tools` 无缓存导致 check 约 5s（可接受，未做增量）。
- **未运行的真实环境验证**：真实付费 LLM 对话/评测、真实模型理解基准、真实浏览器手工 `real-smoke`、Firefox/WebKit、真实移动设备/多视口/`prefers-color-scheme` 初始浅色。自动测试只用 fake/scripted adapter、本机回环假 provider 或前端 fixture；真实模型/浏览器验证需本地 `.env` 手工执行并写回本文件（不记录密钥）。

## 5. CI 与复现

- 自动测试不调用真实付费 LLM/外网；真实模型/真实浏览器验证需本地 `.env` 手工执行，结果写回本文件（不记录密钥）。
- CI（`.github/workflows/python-ci.yml`）：`backend`（Ubuntu 3.12；ruff 覆盖 `src/bookfriend tests tools`、`coverage run -m pytest` + `coverage report` 门禁 `fail_under=70`、compileall 覆盖 `src/bookfriend tests tools`）、`backend-windows`（Windows 3.13；ruff/pytest/compileall，覆盖 `LockFileEx` 与路径差异）、**`knowledge`**（Ubuntu 3.12；`python -m tools.project_knowledge check` 注册表/锚点/文档链接/生成物新鲜度/基准门禁）、`frontend`（lint/typecheck/test:coverage/format:check/build + `git diff --exit-code -- ../src/bookfriend/local/web` 产物检查）、`e2e`（Chromium + 报告/结果上传）。R3 首个 run 52113839281 仅 `backend-windows` 因生成物 CRLF 检出 raw 哈希失败（见 §0）；`.gitattributes` 固定 LF 后 run 52114421105 五项全绿（`e3adcaa`）；本地等价命令均通过。
- 每次编码/测试/契约/决策改动后的本地闭环：

```bash
# 1) 按改动面跑实现/验收测试（后端示例）
python -m pytest tests/acceptance/test_project_knowledge_contracts.py -q
python -m coverage run -m pytest tests -q && python -m coverage report
ruff check src/bookfriend tests tools
python -m compileall -q src/bookfriend tests tools

# 2) 更新相关契约/决策/验证快照后，刷新事实层并校验（不要手改 docs/project/generated）
python -m tools.project_knowledge update
python -m tools.project_knowledge check
python -m tools.project_knowledge benchmark
python -m tools.project_knowledge impact --changed        # 编码前/后查看受影响模块/测试/契约/决策
python -m tools.project_knowledge context --task "<当前任务>" --output <仓库外路径>

# 3) 前端改动时（本轮已跑全套；CI 同样跑全套）
cd frontend
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm format:check && pnpm build
pnpm e2e
# Windows CRLF 工作树格式检查：pnpm exec prettier --check --end-of-line auto .

# 手工评测/验收/运维（真实模型/真实浏览器需本机 .env；资料/证据放仓库外）
python -m bookfriend.novel_app.eval --cases <cases.jsonl> --book-id <id> --run-dir <dir>
python -m bookfriend.novel_app.acceptance --book-id <id> --cases <bank.jsonl> --case-id <id> --browser
python -m bookfriend.backup export --data-dir data --output <outside.zip>
python -m bookfriend.benchmark [--book-file <external.txt>] [--search-query <term>]
```
