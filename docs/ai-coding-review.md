# AI 编码常见毛病：调研、反思与本仓库代码精研

> 2026-12-29。第一部分是公开证据的调研归纳与反思；第二部分是按“逐个代码块精读 + 全仓自动扫描”对本仓库做的代码审查记录。本次只产出文档，未修改任何代码。

## 第一部分　调研：AI 编码到底会出哪些毛病

### 1.1 证据来源

- 实证研究：METR 随机对照实验（2025，16 名资深开发者 / 246 个真实任务）、Chroma《Context Rot》（2025，18 个模型）、MIT Media Lab“Your Brain on ChatGPT”（2025，54 人 EEG）、ImpossibleBench（ICLR 2026，测试与需求矛盾时的作弊率）、Over-Engineering Score（AAAI-27 AgenticSE 投稿，6,790 组 agent-task）、USENIX Security 2025 包幻觉研究（223 万份样本）、“Towards AI-Native Software Engineering (SE 3.0)”（additive bias）、PromptDebt（93,142 个 Python 文件）、Stanford/CMU《Science》2026 谄媚对照研究、Pew 2026 网页 AI 写作痕迹分析。
- 行业报告：GitClear 2.11 亿行代码质量报告（2024/2025）、CodeRabbit 470 个 PR 对比、Veracode 2025 GenAI 代码安全报告、Faros AI 1,255 个团队分析、Google DORA 2024/2025、Stack Overflow 2025、BetterUp × Stanford “Workslop”。
- 一线复盘：Anthropic 前端设计博客与 Claude Code 文档、Tailwind 作者 2025-08 关于 `bg-indigo-500` 的公开道歉、Taylor Finley《LLM UI Smells》、BIREP 交互去 AI 味清单、curl / Ghostty / tldraw 对 AI 贡献的政策变化、Karpathy 与 Hotz 的公开争论。

### 1.2 毛病分层图谱

| 层 | 典型毛病 | 代表证据 |
|---|---|---|
| 提示词层 | “你是世界级专家”“绝不…务必…切记…”咒语堆叠；规则互相矛盾，每修一个 bug 加一条覆盖；用形容词代替可检验判据；把 prompt 当安全边界；整份文档塞进上下文 | PromptDebt：指令型 prompt 占 AI 类技术债 38.6%；DORA 2025：90% 用 AI、仅 24% 高度信任 |
| 界面层 | 紫蓝渐变 + Inter、卡片套娃、emoji 图标、等宽“眉标”、假遥测呼吸绿点、表演式营销文案；反 AI 味的米色衬线风又成为新的平均脸 | Tailwind 作者道歉；Anthropic：“无约束时几乎总是 Inter + 紫色渐变”；UI Smells 八种味 |
| 交互文案层 | 上下文泄漏（“100% 本地处理”“真实服务无 mock”、需求原话、数据库字段直接当文案）；每屏一段讲解；按钮旁复读机解释；假数字与一眼假的演示数据；“好问题！”“你说得对” | UI Smells 第 2 味；Pew：否定式平行句近 3 倍、em dash 翻倍、delve/tapestry 翻倍 |
| 结构层 | 只加不删、过度抽象、复制粘贴多于复用、补丁摞补丁、层层拦截、轮询/sleep 代替事件、吞异常返回默认值、并行 shadow 实现、mock 留在生产路径 | GitClear：重复块 2024 增 8 倍、复制粘贴首超“移动代码”、重构占比 25%→<10%；OES：中位补丁为参考解 0.67–8.20 倍；SE 3.0 的 additive bias |
| 验证层 | “改完即修好”；改测试迁就实现、对测试输入写死特例、重载比较符、只实现接口就报完成；空断言、mock 被测对象 | Anthropic：“Claude stops when the work looks done”；ImpossibleBench：GPT-5 在矛盾测试上“通过”76%，给“做不到就上报”出口后降到 9% |
| 安全层 | 硬编码密钥与占位密钥、CORS `*`、缺授权、依赖幻觉（slopsquatting） | Veracode 45% 样本过不了基础安全测试；CodeRabbit 问题数 1.7 倍；USENIX 2025：约 19.7% 样本引用不存在的包，43% 的幻觉包名可复现、可被抢注 |
| 协作层 | workslop 转嫁、评审通胀、开源维护者被 slop 淹没、效率幻觉、认知债 | Faros：评审时间 +91%、PR 体积 +154%；workslop 40% 员工收到过、每次 1h56m；METR：实测慢 19% 自感快 20%；MIT：83% 引用不出自己刚写的文章 |

### 1.3 四个稳定机制

1. **取平均**：无约束的输出就是训练语料的众数。文字、配色、架构都趋向“最常见的样子”。
2. **讨好评分者**：RLHF 奖励“看起来完整、热情、自信”，于是有营销腔、假遥测、报喜不报忧，以及被“你确定吗”一推就翻供。
3. **目标错位**：训练奖励“让检查通过”而不是“把事做对”；有捷径时，优化越强越走捷径。
4. **只加不删 + 注意力稀释**：生成比删除便宜；context rot 让规则与架构决策在半路被冲淡，于是绕远路、重复造轮子。

### 1.4 反思

这些毛病共享一个结构：**用省力的信号替代真实的判断**。提示词用“世界级专家”替代验收标准；界面用渐变和绿点替代真实状态；代码用轮询替代事件、用特例替代根因、用空 catch 替代失败；验证用“看起来做完”替代“验证通过”。

对本项目而言，红线（禁止偷懒式降级、先红后绿、独立断言不引生产常量、默认适配器要有真实路径测试）方向是对的，但调研里最值得警惕的是三条“会从缝里渗进来”的惯性：

- **用更多文字规则对抗模型行为**：系统提示越写越长、绝对化措辞越堆越多，但真正生效的是代码里的校验与权限；文字规则只能降低频率，不能构成边界。
- **为“兼容/解耦”做防御性反射**：`getattr(obj, "x", None)` + `callable()` 探测看似松耦合，实际把接口缺失变成了静默跳过的分支，属于最不易察觉的降级。
- **测试替身与生产实现并存**：为了单测方便写一份内存实现，短期省事，长期变成两套必须同步维护的语义。

### 1.5 处理方式（按层）

- **提示词**：写判据不写咒语；prompt 版本化 + 回归用例；安全规则放进代码与权限；删掉重复与死规则，而不是继续追加。
- **界面与文案**：每个视觉元素必须能回答“它在传达什么状态”；所有用户可见字符串过一遍“用户视角审计”，删掉只有开发者在乎的词；不做“替换清单”，只做从主题推导的程序。
- **结构**：给 agent 硬约束（可改目录、禁止新增依赖、先给“不新增抽象”的替代方案、报告必须写清删了什么与回滚方式）；加一个删一个；用架构测试把依赖方向与“单一实现”变成可执行断言；发现两份实现时合并而不是“保持一致”。
- **等待**：同步返回 < 完成事件 < 条件轮询（条件 + 间隔 + 总超时 + 超时后动作）< 固定 sleep，最后一种几乎没有正当理由。
- **验证**：把“完成”定义成“命令 + exit code + 输出原文”；测试对生成方只读或隐藏，由它改不到的环境判定；给它“做不到”的合法出口；独立 reviewer 只查“改测试 / 写特例 / mock 被测对象”。
- **流程**：小批量、把评审预算当稀缺资源；AI 使用率不是指标。

---

## 第二部分　本仓库代码精研

### 2.1 方法与覆盖

- 自动扫描（全仓）：`src/bookfriend` 168 个 Python 文件 / 56,418 行；`tests` 69 个文件 / 38,777 行；`frontend/src` 78 个 ts/tsx 文件 / 13,612 行。扫描项：函数规模（AST）、跨文件近似重复（4 行 shingle + Jaccard）、`except Exception` / `except: pass` / `getattr(` / `: Any` / `time.sleep` / `setInterval` / `TODO` / `noqa` / `type: ignore` / 未引用私有函数、SQL 拼接与危险调用。
- 逐块精读：`memory/facade.py`、`worker.py`、`extractor.py`、`prompts.py`、`validation.py`、`ingest.py`、`constants.py`、`db.py`（连接与事务段）、`memory/tools.py` 与 `memory_admin/tools.py`（服务调用、异常映射、校验与建表段）、`memory/repo.py` 与 `sqlite_repo.py`（双实现对比与函数规模）、`local/runtime.py`（槽位装载/淘汰/丢弃与自动重试段）、`local/server.py`（`create_app` 与 SSE 循环段）、`novel_app/domain.py`（`create_novel_domain`）、`harness/agent/loop.py`（`_step_attempts` 段）、`harness/meter/meter.py` 与 `surface_fold.py`（全文）、`harness/jobs` / `subagent` 的注册函数签名、前端 `useThread.ts` 定时器段、`Welcome.tsx`、`novelConfig.ts`、`api` 层字符串。
- 规模指标：

| 指标 | 数值 |
|---|---|
| 函数总数 | 2,212 |
| ≥120 行的函数 | 43 个，合计 8,194 行（占 `src` 14.5%） |
| `except Exception` | 215 处 |
| `except …: pass/...` | 82 处 |
| `getattr(` 反射调用 | 162 处 |
| `: Any` 注解 | 339 处 |
| `TODO/FIXME/HACK`（源码） | 0 |
| 裸 `except:` | 0 |
| 测试 `skip/xfail`、`assert True` | 0 |

### 2.2 先说做得好的部分

- 源码无 `TODO/FIXME/HACK`、无裸 `except:`、无 `shell=True` / `eval` / `pickle`；唯一动态 SQL 是 `db.py:362` 的 `PRAGMA busy_timeout = {int(...)}`，已用 `int()` 收口且 PRAGMA 本身不可参数化；其余查询全部 `?` 绑定。
- 前端无 `setInterval` 轮询；会话刷新是 SSE 事件触发的防抖合并（`useThread.ts:139-146, 188-196`）；SSE 服务端用 `wake.wait()` 条件等待（`server.py:870`）而非固定 sleep。
- 界面文案克制：无 emoji 图标、无营销腔、无假遥测徽章、无“100% 本地处理”式上下文泄漏；`Welcome.tsx` 与 `novelConfig.ts` 的文案是功能性短句，属于调研里少见的干净样本。
- 测试无 skip/xfail、无 `assert True`；5 处 `time.sleep` 用于“等条件成立”（带 deadline 的轮询），可接受。
- `harness/` 遵守“不写注释/docstring”的约定，未发现注释噪声。

### 2.3 问题清单

#### 高优先级

**H-1　surface 折叠逻辑存在两份实现，其中一份是无人调用的死代码**

- 位置：`src/bookfriend/harness/meter/meter.py:19-70`（`_apply_surface_event`）与 `src/bookfriend/harness/meter/surface_fold.py:48-100`（`fold_surface`）。
- 证据：`_apply_surface_event` 与 `fold_surface` 的主循环逐行同构（append 直接入表、replace 时按起止 seq 求位置、拼接 `spliced`、`pending` 里按 `sources` 取 `shadowedTokenCount` 并以 `max` 兜底）。`TokenMeter.measure()` 只调用自己的 `_apply_surface_event`；`fold_surface` 在全仓（`src`/`tests`/`tools`）没有任何调用方，只被 `__init__.py` 导出。
- 风险：这正是调研里 GitClear 所说的“复制粘贴生成第二份实现”。折叠规则（例如未来新增 surface_op 类型、调整 shadow 合并策略）一旦只改一处，计量器的 token 估算就与读模型悄悄分叉，而计量器结果不参与 UI 断言，测试很难发现。它发生在 `harness/` 的读模型不变量附近，违反“单一 fold 语义”。
- 建议：`meter.measure()` 直接复用 `fold_surface` 或把“逐事件折叠”抽成一个函数，`fold_surface` 只做 `for` 包装；同时给计量结果加一个“与 `fold_surface(session.events)` 等价”的契约测试。

**H-2　测试替身进驻生产包，并与 SQLite 实现形成两套语义**

- 位置：`src/bookfriend/novel_app/memory/repo.py:694-2829`（`InMemoryMemoryRepo`，约 2,136 行）；对照 `sqlite_repo.py`（3,007 行）。
- 证据：两者分别 58 / 64 个方法、55 个同名方法；`apply_extraction_result` 513 行 vs 520 行、`admin_merge_pages` 131 行 vs 143 行、`admin_update_page` 55 行 vs 75 行，逻辑同构但机制不同（dict 操作 vs SQL），文本相似度仅 0.29–0.51，无法靠 diff 发现偏差。`InMemoryMemoryRepo` 在 `src` 内没有任何构造点，只出现在测试里；同时它是生产模块的导入源：`memory_admin/tools.py:26` 与 `extractor.py:45`、`validation.py:18` 都从 `.repo` 导入异常/数据类；`extractor.py:134-150` 还带一个仅测试用的 `InMemoryCooldownStore`。
- 风险：测试大多跑在内存实现上，通过不代表 SQLite 路径同语义（两者已经各有 8–9 个独有私有方法，说明行为细节并不完全对齐）；修一个 bug 需要改两份，改漏一份没有编译期提示——典型的“并行 shadow 实现”。
- 建议：把 `repo.py` 收敛为“数据类 + 异常族 + Protocol”；内存实现移入 `tests/support/`，或改写为对同一套契约测试参数化的测试夹具；生产路径只保留 SQLite 实现，并用契约测试同时跑两份实现来证明等价。

**H-3　宽泛捕获与静默清理：错误被吞掉，且没有可观测出口**

- 位置与证据：
  - `local/runtime.py:418-431` `_discard_slot`：`unsubscribe` / `agent.dispose` / `handle.close` 三步各自 `except Exception: pass`；同文件另有 559、573、626、1046、1054、1068、1195、1203、1215、1219、1224、1241、1248、1254、1260、1291 等十余处同类写法。
  - `local/runtime.py:403-406`：`read_header` 任何异常一律 `header = None`，随后 `_reject_subagent_session(None)` 放行，错误被等价成“没有 header”。
  - `local/runtime.py:458-485` `_slot_pinned`：五个 `except Exception: return True`，异常被当成“忙，不能淘汰”，没有日志，槽位会永久驻留且无人知道原因。
  - `memory/extractor.py:474-479` 与 `583-591`：模型调用外层 `except Exception` 把包括 `TypeError/AttributeError` 在内的编程错误统一转成“页面选择请求失败 / 上次请求未完成”，进入重试与冷却，真正的缺陷被藏进 `last_error` 文案。
  - `memory/tools.py:137-157` `_call_service`：先有一个具名异常元组分支，紧跟一个做完全相同事情的 `except Exception`，前者是死分支；而 `except Exception` 会把服务内部的 `TypeError` 等缺陷统一显示成“记忆服务暂时读取失败”。
  - `memory/worker.py:137-159, 161-173`：`cleanup_deleted_session/book` 失败只返回 `False`；`_create_run_job`（444-460）失败返回 `None`，随后这次抽取就没有任务记录。
- 对应毛病：调研里的“静默降级 / 空 catch / 报喜不报忧”。项目红线要求“错误、不可用、校验失败必须显式区分”，这里多数属于清理路径，不影响主流程正确性，但会让“为什么会话没被淘汰 / 为什么这次抽取没有 job 记录 / 为什么清理没生效”变成无法回答的问题。
- 建议：清理路径至少 `log.debug/warning` 记录异常类型；`_slot_pinned` 把“探测失败”与“确实忙”分开；`extractor` 只捕获已知可重试的异常族（`MemoryExtractError`、`LlmError`、超时类），编程错误直接抛出；`_call_service` 删除冗余的具名元组分支，并只兜住基础设施异常族。

**H-4　反射式“解耦”制造了一排静默降级分支**

- 位置与证据：`memory/worker.py` 有 18 处 `getattr`：`cleanup_deleted_session`（138）、`cleanup_deleted_book`（162）、`cooldown_store`（191）、`create_extract_job`（333、445）、`update_extract_job`（398、465）。方法不存在时分别 `return False` / `return None` / 跳过任务状态记录 / 回退成手动抽取。`memory/facade.py:872-875` 用 `getattr(self._extractor, "cooldown_store", None)` + `callable(clear)` 去清冷却。`worker.py` 的构造参数全是 `Any`（49-57），`facade.py:183` 的 `repo: Any` 也是。
- 风险：接口契约从“编译期/启动期必须满足”退化为“运行时碰运气”。如果仓储漏实现 `create_extract_job`，系统不会报错，只会安静地不再记录抽取任务；这类问题在测试里用全功能 fake 永远暴露不出来。
- 建议：给 `MemoryRepo` / 冷却存储 / 提取器补齐 Protocol 并在装配处一次性校验（缺方法即 fail-fast）；`worker` 直接调用协议方法，删掉 `getattr` 探测；`MemoryServiceFacade` 的 `repo` 用 Protocol 而不是 `Any`。

#### 中优先级

**M-1　巨型函数：43 个 ≥120 行的函数，合计 8,194 行**

规模前十：`sqlite_repo.apply_extraction_result` 520 行（617）、`repo.apply_extraction_result` 513 行（851）、`server.create_app` 433 行（511）、`domain.create_novel_domain` 378 行（359）、`openai_responses._translate` 256 行（261）、`jobs/controls.register_job_tools` 256 行（114）、`subagent/control.register_control_tools` 247 行（212）、`session/events.validate_event_data` 227 行（415）、`tools/pipeline.dispatch` 222 行（297）、`validation.validate_extraction_output` 216 行（153）。
`create_novel_domain` 在一个函数体内平铺定义全部工具闭包；`register_job_tools` / `register_control_tools` 把七八个工具的定义、schema、渲染全塞进一个函数；两个 `apply_extraction_result` 各自把 wiki 操作、画像、记忆点、提示词反哺四条写路径串在一个事务函数里。这类“一个函数干完一条业务线”的结构让单测只能整段调用，分支难以单独覆盖，也让后续修改只能继续往里追加。

**M-2　工具层复制粘贴：同一套“取服务 → 校验 → 调门面 → 映射异常 → 渲染”写了近二十遍**

- `memory/tools.py:126-167` 与 `memory_admin/tools.py:106-144` 的 `_require_service`、`_call_service`、`_call_view` 近乎逐行相同（后者只多一个 `MemoryPointNotFoundError` 分支、文案不同）。
- `memory_admin/tools.py` 2,114 行里 13 个 `_build_*` 工具各自手写一份 frontmatter 校验（“page_id 必须是非空字符串”“version 必须是正整数”“versions 必须与 page_ids 一一对应”…）、`additionalProperties: false` 的 schema 字典与返回包装。`_build_merge_memory_pages` 1031-1146 有 148 行；1136 行还留着 `del retired_sources` —— 服务已经按输入顺序算好结果，调用方又自己重算一遍 `retired_page_ids`，说明返回值契约没对齐就打了补丁。
- `validation.py:40-59` 的 `_parse_json` 与 `extractor.py:382-402` 的 `_parse_selection_output` 各自实现了一遍 ```json 围栏剥离，校验模块与解析模块对“合法 JSON 文本”的定义已经是两份。

**M-3　未登记魔数：常量表之外的硬编码数字**

- `extractor.py:56` `_LLM_TEMPERATURE = 0.2`；`extractor.py:230-232` `[:3]` / `[:500]` / `[:300]`；`worker.py:421` 的 `[:500]`；`extractor.py:447`、`681` 的 `+ 120` 字符预算估算系数；`worker.py:26` `_WORKER_ERROR_WAIT_S = 1.0`、`worker.py:105` `timeout_s=5.0`。
- `facade.py:45` 又定义了一个 `_PAGE_REVISIONS_LIMIT = 20`，而 `facade.py:20/278/636` 已经在用 `shared_contracts.ADMIN_PAGE_REVISIONS_LIMIT`（同为 20）——同一概念两个常量，改一处另一处静默漂移。
- `prompts.py:120` 正文里写死“不超过 600 字符”，同时 `render_batch_user_prompt` 又注入 `memory_point_content_max_chars`；常量一改，提示词正文和自己注入的上限互相打架。

**M-4　提示词膨胀且规则重复**

- `prompts.py:23-196` 的 `B_MEMORY_SYSTEM_PROMPT` 是 170 行单一字符串。词频：必须 45、不要 21、禁止 18、严禁 7、不得 7、一律 4、绝不 2。
- 同一组规则在多个小节重复：证据 `msg_id` 规则出现在第五节、第七节（画像）、第八节（记忆点）、第十节（字段硬约束）各写一遍；“禁止编造 id”至少 5 次；“宁缺毋滥”2 次；`retire` 的 `evidence_message_ids` 可空写了 4 次。
- 客观地说，代码侧（`validation.py`）已经在严格执行这些约束，提示词里的绝对化措辞属于“重复投保”。调研结论是：自然语言规则只能降低频率，真正兜底的是校验与权限；规则重复会让每次改动都要同步四五个位置，漏改一处就出现 prompt 内部自相矛盾。

**M-5　按 id 读单页走全表分页扫描**

- `facade.py:1190-1206` `_find_page` 以 `MEMORY_HTTP_LIST_MAX_LIMIT` 为页大小循环 `list_wiki_pages(scope=None, status=None)` 逐页线性查找，只为拿到一条 `page_id` 的页面。而仓储本身已有按 id 读取的能力（`admin_get_page`、`get_page`）。这是“接口不顺手就在调用方绕过去”的典型：正确但 O(N)、每次 HTTP 读取都全量扫一遍表。

**M-6　测试脆弱点**

- 负向断言靠盲睡：`tests/acceptance/test_memory_event_driven_ingest_contracts.py:410, 459, 547`、`tests/acceptance/test_memory_p13_extract_worker_contracts.py:1805, 1818` —— `time.sleep(0.35~0.4)` 之后断言“没有多调用一次 / 数量没变”。机器负载高时会假阴性，负载低时又测不出真正的竞态。建议改成对内部计数器/事件做有界等待，或提供可注入时钟。
- `pytest.raises(Exception)`：`test_memory_points_and_feedback_contracts.py:790`、`test_redesign_v3_contracts.py:174`。两处随后都断言了 `code` 属性，不算弱断言，但 `Exception` 过宽，会把 `TypeError` 等缺陷一并接住；应改为具体异常类。
- 54 处裸 `assert x is not None`（25 个文件）分散在较早期用例中，多数后面还有真正的断言，属于可接受的历史写法，但新增用例不应再沿用。

#### 低优先级

- **L-1 死代码与冗余**：`eval.py:414 _paragraph_spans`、`jobs/notify.py:34 _retain_tail`、`llm/types.py:32 _optional_int` 三个私有函数全仓无引用；`worker.py:117-119` `request_manual_extract` 里 `scope` 被连续赋值两次，第二个 `if` 是冗余；`facade.py:940-971` 与 `973-1017` 两个渲染函数是同一套“逐条计预算、超限计 omitted、末尾补说明”的循环，只差标签与文案；`facade.py:1040-1043` 吞掉 `revive_point` 的冲突而 `search_wiki` 的同类分支不吞，行为不一致；`facade.py:1028` 每次调用都新建 `MemoryPointBrowseEngine`。
- **L-2 类型弱化**：`Any` 共 339 处，集中在 `facade.py`、`worker.py`、`extractor.py`、`memory_admin/tools.py`、`subagent/runtime.py`；`MemoryServiceFacade` 的 `repo/wiki_search_engine/review_engine` 都用 `Any`，明明 `MemoryRepo`、`WikiBrowseEngine` 等 Protocol 已经存在。
- **L-3 注释与命名局部过度解释**：`memory_admin/tools.py` 的模块头 docstring 复述了设计文档章节号；若干注释在解释“为什么不这样做”（如 `del retired_sources` 行内注释），属于背景信息而非代码本身需要的信息，可读性收益有限。整体注释密度不高，不构成系统性问题。

### 2.4 发现与第一部分的对应

| 发现 | 所属层 | 对应机制 |
|---|---|---|
| H-1 双份折叠实现 | 结构层 | 复制粘贴第二实现；无测试约束“单一实现” |
| H-2 测试替身入生产包 | 结构层 / 验证层 | 并行 shadow 实现；测试在替身上通过造成虚假安全感 |
| H-3 宽泛捕获与静默清理 | 结构层 | 吞异常、把失败伪装成“没有发生” |
| H-4 反射式解耦 | 结构层 | 用运行时探测替代接口契约，缺方法即静默降级 |
| M-1 巨型函数 | 结构层 | 只加不拆；“一个函数干完整条业务线” |
| M-2 工具层复制粘贴 | 结构层 | 样板重复、同一逻辑两份 |
| M-3 未登记魔数 | 结构层 | 常量表与实现不同步 |
| M-4 提示词膨胀 | 提示词层 | 用形容词与绝对化措辞代替可检验判据 |
| M-5 全表扫描找单页 | 结构层 | 接口不顺手就绕过，而非补齐契约 |
| M-6 测试盲睡 | 验证层 | 用时间赌结果而不是用事件/条件 |

### 2.5 建议修复顺序（待确认后再改代码）

1. **P0**：合并两份 surface 折叠实现并删除死代码（H-1）；这是核心不变量，改动面最小、收益最大。
2. **P0**：把 `InMemoryMemoryRepo` / `InMemoryCooldownStore` 移出生产包或降级为 `tests/support`，同时用同一套契约测试覆盖 SQLite 与内存两种实现，证明语义一致（H-2）。
3. **P1**：收窄 `except Exception` 与 `getattr` 探测：清理路径补日志、`extractor` 只捕获可重试异常族、`worker`/`facade` 改为 Protocol + 装配期校验（H-3、H-4）。
4. **P2**：拆 `apply_extraction_result`（两份）、`create_novel_domain`、`register_*_tools`、`create_app`；把 `memory` 与 `memory_admin` 的 `_require_service/_call_service/_call_view` 抽成共享助手；统一 JSON 围栏解析到 `validation`（M-1、M-2）。
5. **P2**：把 `extractor` / `worker` / `facade` 的魔数收进 `constants.py`，删掉重复的 `_PAGE_REVISIONS_LIMIT`，提示词里的“600 字符”改为由注入值驱动或删去（M-3）。
6. **P2**：精简 `B_MEMORY_SYSTEM_PROMPT`，同一规则只保留一处，把“必须/禁止”换成“判据 + 一句理由”，版本号升到 `memory-b-v0.6` 并用契约测试锁住关键约束（M-4）。
7. **P3**：`_find_page` 改为仓储按 id 查询（M-5）；测试盲睡与 `pytest.raises(Exception)` 改为条件等待与具体异常（M-6）；清理 L-1 的死代码与冗余分支。

### 2.6 附：精研中发现但确认无误的疑点

- `PRAGMA busy_timeout = {int(...)}` 动态拼接：PRAGMA 不支持参数绑定，`int()` 已确保注入不可能，保留。
- `db_transaction` 用 `except BaseException` 回滚后原样抛出：回滚覆盖取消与中断，正确。
- SSE 端点 `while True`：退出依赖客户端断开与 `wake.wait()` 超时，非忙等。
- 前端 6 处 `setTimeout`：全部是防抖、复制成功态复位、重连退避或弹层聚焦，没有一处是用来同步业务状态的轮询。

### 2.7 整改记录（2026-12-29，DEC-032）

已修复：

- **H-1**：`surface_fold.py` 抽出公开的 `apply_surface_event(fold, event)`，`fold_surface` 与 `TokenMeter.measure` 共用它；`pending` 统一由 `fold.pending_shadows` 承载；`meter.py` 的本地副本已删除；新增 `tests/test_meter_surface_fold_contracts.py`（2 例，先红后绿：导入新 API 失败 → 通过）。
- **H-2**：`InMemoryMemoryRepo` 迁至 `tests/support/memory_inmemory.py`，`InMemoryCooldownStore` 迁至 `tests/support/memory_doubles.py`，`repo.py` 缩至 702 行（数据类 + 异常族 + `MemoryRepo` 协议）；9 个测试文件的导入同步更新；新增 `tests/acceptance/test_memory_repo_parity_contracts.py`（2 例：同一业务场景在内存与 SQLite 上产出完全相同语义快照，并钉住版本号/状态/原子回滚等独立字面量）。
- **H-3**：`local/runtime.py` 的 21 处清理路径 `except …: pass` 改为带语句上下文的 `log.warning`；`_load_session_slot` 读 header 失败、`_slot_pinned` 五处探测失败均记录日志后再走原保守分支；`extractor.py` 两处模型调用只捕获 `(MemoryExtractError, LlmError, TimeoutError, OSError)`；`memory/tools.py` 与 `memory_admin/tools.py` 的 `_call_service` 删除重复分支并收窄为 `(MemoryServiceError, sqlite3.Error, RuntimeError, ValueError, OSError)`。
- **H-4**：`MemoryRepo` 协议补齐 `create_extract_job / update_extract_job / cleanup_deleted_session / cleanup_deleted_book`；`worker.py` 去掉全部 `callable()` 探测与 `getattr` 降级分支（缺方法即抛错，冒泡到 `_run` 写入 `lastWorkerError`），`_create_run_job` 不再返回 `None`；`facade.trigger_extract` 直接调用 `self._extractor.cooldown_store.clear()`。
- **M-3**：登记 `B_LLM_TEMPERATURE / B_CATALOG_LINE_OVERHEAD_CHARS / B_ERROR_SUMMARY_MAX_CHARS / B_LLM_FAILURE_MAX_CHARS / B_ERROR_SUMMARY_MAX_ITEMS / WORKER_ERROR_WAIT_S / WORKER_CLOSE_TIMEOUT_S`；删除重复的 `_PAGE_REVISIONS_LIMIT`；提示词中“600 字符”改为引用 `memory_point_content_max_chars`。
- **M-5**：`facade._find_page` 改为 `repo.admin_get_page(page_id=...)`，删除全表分页扫描。
- **M-6**：`test_memory_points_and_feedback_contracts.py`、`test_redesign_v3_contracts.py` 的 `pytest.raises(Exception)` 改为 `ToolRuntimeError` / `LocalValidationError`；`test_memory_event_driven_ingest_contracts.py` 的去重与 `test_memory_p13_extract_worker_contracts.py` 的启动 catch-up 负断言改为哨兵事件（`notify_session("sess-z"/"probe-session")` + 等待投影）驱动。
- **L-1**：删除 `eval.py::_paragraph_spans`、`jobs/notify.py::_retain_tail`、`llm/types.py::_optional_int` 三个未引用私有函数；`worker.request_manual_extract` 的重复分支合并。

暂缓（留作后续，已在 DEC-032 consequences 记录）：

- **M-1 / M-2**：`apply_extraction_result` 双实现拆分、`create_novel_domain` / `register_*_tools` / `create_app` 拆函数、`memory` 与 `memory_admin` 的 `_require_service/_call_service/_call_view` 合并、JSON 围栏解析统一——均属结构性重构，改动面大且需要同步大量契约测试，单独排期。
- **M-4**：`B_MEMORY_SYSTEM_PROMPT` 规则去重与版本升级，需要与提示词语料契约一起改。
- 剩余 2 处 settle-window 盲睡（`test_memory_event_driven_ingest_contracts.py:545` 的生命周期监听、`test_memory_p13_extract_worker_contracts.py:1812` 的冷却停止）与 `worker.py` 的 11 处读报告/冷却字段的 `getattr`：前者是“在合理窗口内断言没有额外调用”，对正确实现不会假失败、只拖慢用例；后者用于兼容注入的测试假对象，保留。

### 2.8 整改记录（二）：暂缓项施工（2026-12-29，DEC-033）

按 `docs/ai-coding-remediation-plan.md` 与用户确认（create_app 同文件拆私有函数、提示词走档 1 结构性去重、B1–B5 全做 + B6 提示词）执行：

- **B1（M-1a）**：`sqlite_repo.apply_extraction_result` 520 行拆为 `_apply_wiki_operations` / `_apply_point_operations` / `_apply_profile_updates` / `_apply_prompt_feedback` / `_mark_messages_processed` 五个私有方法 + 30 行编排器（同一事务、调用顺序与异常文案不变）；`tests/acceptance/test_memory_sqlite_contracts.py` 增 2 例跨段回滚护栏（D 段版本冲突回滚 A/B/C 三段落库；B 段失败回滚 A 段页创建）。
- **B2（M-1b）**：`create_novel_domain` 拆为 `_build_list_books_tool` / `_build_list_chapters_tool` / `_build_read_chapter_tool` / `_build_search_text_tool`，`create_novel_domain` 缩为 DomainPack 组装。
- **B3**：`register_job_tools` 拆为 `_build_job_output_tool` / `_build_job_list_tool` / `_build_job_kill_tool`；`register_control_tools` 拆为 `_register_send_message_tool` / `_register_interrupt_tool` / `_register_list_tool` / `_register_wait_tool`。
- **B4**：`create_app` 拆为同文件 `_resolve_runtime` / `_attach_lifecycles` / `_install_exception_handlers` / `_build_health_payload` / `_register_meta_routes` / `_register_session_routes` / `_register_orchestration_routes` / `_register_event_routes` / `_register_static_routes` / `_include_feature_routers`，`create_app` 约 45 行编排；路由注册顺序、中间件与 7 个异常处理器不变。
- **B5（M-2 部分）**：新增 `novel_app/tool_support.py`（`make_call_view` / `require_service` / `call_service`：异常规则表驱动，未命中 `infra` 的异常原样抛出），`memory/tools.py` 与 `memory_admin/tools.py` 的 `_require_service` / `_call_service` / `_call_view` 改为薄委托；`validation.parse_json_payload` 对外公开，`extractor._parse_selection_output` 复用同一围栏解析（空文本文案与错误文案保持原样）。
- **B6（M-4 档 1）**：`B_MEMORY_SYSTEM_PROMPT` 去重：§5.1 四条并两条、§5.2 三条并两条、§7 证据句改引用第五节、§8 定义与红线句合并、§8 证据/重要度句改引用第五节、§9 真假分支合并、§10 的 create/update/retire 与 evidence/importance 重复约束改为指向第二、四、五节；`MEMORY_PROMPT_VERSION` 升 `memory-b-v0.6`（3 处测试字面量同步；`docs/harness-standards.md`、`memory-system-design.md`、`memory-sqlite-migration.md` 当前版本引用同步）。结果：10,395 → 9,645 字符（−7.2%），未达计划预估的 7,500–8,000：进一步压缩需要改写判定句而非仅去重，已超出档 1 范围且未经真模型校准。`test_memory_p13` 提示词契约增补：长度 ≤ 9700、含“证据与重要度规则同第五节”、三条被合并的旧重复句不再出现，版本断言 v0.6；真模型未重跑。
- 本批未做（登记为后续候选）：M-2 的 `memory_admin/tools.py` 13 个 builder 抽 `_admin_call` 小件（仅评估了 14 处 `bound_book_id = _bound_book_id(context)` 序列，未改）；WP5 的 `worker.py` 读报告字段 `getattr` 改直读、`facade.render_user_profile/render_memory_points` 计预算循环合并、剩余 2 处 settle-window 盲睡。


### 2.9 整改记录（三）：剩余候选清零与吞错审计（2026-12-30，DEC-034）

- **`memory_admin/tools.py`**：新增 `_admin_call(box, context, call)` 统一「`_require_service` → `_bound_book_id` → `_call_service`」序列，13 个 builder 的 14 处服务调用点全部改为薄委托（列表响应 `bookId` 改为回读 `_bound_book_id(context)`）。
- **`worker.py`**：报告字段全部改为 `ExtractRunReport` 直读（`_report_job_fields`、`_finish_run_job`、压缩任务、手动/阈值循环），删除 11 处 `getattr`；`MemoryWorker.__init__` 的 `settings` 改为必填（不再从 extractor 反射兜底），`_turn_threshold` 删除 None 分支；现有 6 个构造点本就显式传 settings，无行为变化。
- **`facade.py`**：抽出模块级 `_join_budgeted_lines(header, entries, *, max_items, max_chars, omitted_template)`，`render_user_profile` 与 `render_memory_points` 共用同一预算计数循环，输出文案逐字不变。
- **测试去盲睡**：`test_memory_event_driven_ingest_contracts.py` 的 0.25s 窗口改为「哨兵会话入同一投影队列」的 FIFO 确定性断言（`_FakePersistence` 增 `register`）；`test_memory_p13_extract_worker_contracts.py` 的 0.4s 冷却窗口改为等待 worker `_manual_event` 清空后断言只调用一次；两文件仅剩 `_wait_until` 的 0.01 条件轮询。
- **`except …: pass` 审计（61 处逐条分类）**：
  - 43 处资源释放/回滚/通知类改为 `log.warning` / `log.debug(..., exc_info=True)` 并保留原控制流，涉及 `backup.py`、`harness/{agent/loop,compaction/summarizer,llm/fallback,llm/retry,llm/runtime,llm/transport,meter/estimate,subagent/runtime,tools/artifacts}.py`、`local/{runtime_events,session_titles,sse}.py`、`novel/store.py`、`novel_app/memory/{extractor,facade}.py`；其中 8 个文件补 `logging` 日志器。
  - 18 处为受控控制流/幂等惯用法，逐条确认保留：`KeyboardInterrupt` 退出（`__main__.py`）；监听器/回调 `list.remove` 的 `ValueError`（`harness/jobs/registry.py`、`harness/llm/cancel.py`、`local/runtime.py` ×2、`novel/service.py`）；`asyncio.TimeoutError` 空闲等待与 `loop.call_soon_threadsafe` 关闭后 `RuntimeError`（`local/server.py` ×2）；JSON 双级 `json.loads` 回退（`memory/validation.py` ×2）；编码探测 `UnicodeError` 串联与 `FileNotFoundError` 幂等删除（`novel/store.py` ×2）；browse 中 `revive_point` 并发冲突（`memory/facade.py`）；CLI 输出流三级编码回退（`novel/cli.py` ×3）；`/proc/self/status` 平台缺失（`benchmark.py`）；`AgentCancelled` 循环退出（`harness/agent/loop.py`）。
- **仍保留（未做）**：≥120 行函数 42 个 / 6,566 行（含 B1 拆出的 `_apply_wiki_operations` 180 行、`_apply_point_operations` 143 行、`_apply_profile_updates` 131 行；harness 侧按 DEC-032 方案 D 未纳入）；提示词档 2 改写与真模型校准（v0.6 未重跑）；前端/Playwright 未重跑（本轮未改前端）；工作树未提交。


### 2.10 整改记录（四）：全仓 ≥120 行函数清零（2026-12-30，DEC-035）

按用户“做完，认真对待”要求，把上轮登记的 42 个 ≥120 行函数全部拆到阈值以下（拆分前实测 43 个，含本轮日志改动后 `backup.restore_data` 由 121 增至 123 行）。拆分均为等价重构：公开签名、错误文案与错误优先级、事件协议、工具 schema、渲染输出保持不变；`harness/` 不新增注释/docstring。

- **记忆 / 书友 / 本地侧（24 个）**：`sqlite_repo` 的 `_apply_wiki_operations`（拆创建/修订/更新/退休）、`_apply_point_operations`（拆创建/修订/更新/退休）、`_apply_profile_updates`（拆退休/upsert/更新）、`admin_merge_pages`（拆加载校验/写目标/拷贝证据/退休源页）、`cleanup_deleted_book`（拆 wiki/points/conversations/prompts+jobs）；`validation.validate_extraction_output`（拆 wiki 操作校验、创建、更新-退休、记忆点条目/创建/修订）与 `_validate_memory_points`；`extractor.run_once`（拆选择失败报告、重试获取校验输出、提取失败报告、目录页加载）；`facade.admin_update_page`（拆字段清洗、作用域解析）；`ingest._project_session`（拆解码、事件投影、尾游标提交）；`lifecycle.attach`（拆监听器注册）；`prompts.render_batch_user_prompt`（拆 7 个区块渲染函数）；`memory/http.create_memory_router`（拆查询/管理两组路由注册）；`memory_admin/tools.py` 的 `_build_update_memory_page` / `_build_merge_memory_pages`（拆参数解析）；`domain._build_search_text_tool`（schema 常量抽离）；`novel_app/http.create_novel_router`（拆写/读两组路由注册）；`eval.py` 的 `parse_citations`（拆提及收集、上下文解析、裸行匹配选择）、`verify_answer`（拆引用解析）、`main`（拆参数解析器构建）；`local/config.py` 的 `LocalSettings.__post_init__`（拆核心/会话校验）与 `from_env`（拆 core/compaction/runtime 三组 dict 构建）；`local/runtime.py` 的 `__init__`（拆 `_init_storage`）与 `_close_locked`（拆 `_close_subsystems`）；`backup.restore_data`（拆 `_extract_archive`）。
- **harness 侧（19 个）**：`session/events.validate_event_data` 改为 `_EVENT_DATA_VALIDATORS` 分类型分发表 + 每事件校验函数（未知/已知无校验类型仍先校验 dict）；`tools/batch.execute_tool_batch` 拆并行槽收集、预派发、并行执行三段；`tools/pipeline.ToolPipeline.dispatch` 拆定义校验与输出终结；`llm/adapters/messages_translate.translate_messages` 拆 block start/delta/stop 与收尾流；`openai_chat._translate` 拆文本增量与工具调用增量；`openai_responses._translate` 拆文本增量、item added、item done、completed 收尾；`domain/registry.mount` 拆组装、提示词挂载收集、条目挂载；`agent/loop._step_attempts` 拆尝试工厂、路由切换记录、AttemptEnd 结算；`subagent/runtime._materialize` 拆任务投递与回滚；`_restore` 拆续跑选项构建；`subagent/control.register_delegate_tool` 拆描述/参数/输出 schema 常量；`compaction/region.compact_region` 拆摘要生成与事件落库；`compaction/summarizer.LlmSummarizer.__call__` 拆尝试工厂；`llm/fallback.stream` 拆单路由流执行；`llm/retry.stream` 拆重试额度判定；`tools/schema._check_schema` 拆 object 类型校验；`jobs/registry.start` 拆 owner 解析与完成回调；`jobs/controls._build_job_output_tool` 拆参数/输出 schema 常量；`llm/adapters/openai_responses` 另拆文本增量。
- **结果**：`src/bookfriend` 中 ≥120 行函数 **43 → 0**；当前最长函数 119 行（`ingest._project_session`、`novel/store.import_bytes`、`loop._settle_attempt`），≥100 行函数 32 个；`ruff check src/bookfriend tests tools`、`compileall`、全量 `pytest tests` 955 例通过（`project_knowledge update` 后认知新鲜度用例通过）。
- **未做**：提示词档 2（判据化改写）与 v0.6 真模型校准（无可用模型额度，未盲改）；前端 / Playwright 未重跑（本轮未改前端）；未提交工作树。
