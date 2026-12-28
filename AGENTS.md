# Local Harness 开发指南

作用域：`bookfriend-ai` 仓库 `feat/local-single-user` 分支。本文件是**给开发 agent 的工作规则与阅读路由**；架构、契约、数字、验证各有 owner 文档，不要凭旧摘要或历史记忆猜代码。

> 指令路径：本文件只给开发 agent。仓库 `.env.example` 与本地 `.env` 均显式设 `HARNESS_INSTRUCTIONS_FILES=off`，因此它**不会**作为 `local-instructions` 注入运行时书友会话。需要产品级运行指令时，另建独立文件并用 `HARNESS_INSTRUCTIONS_FILES` 指向它，不要复用本文件；通用 harness 的空值自动发现 `AGENTS.md` 行为仍保留（见 `docs/architecture.md` §2）。

## 先按任务读 owner 文档

| 任务 | 先读 |
|---|---|
| 产品定位、快速开始、命令 | [README.md](README.md) |
| 模块、调用链、跨层不变量 | [docs/architecture.md](docs/architecture.md)（修改前对照 §9） |
| 数字、默认值、公式、策略 | [docs/harness-standards.md](docs/harness-standards.md)（代码登记：`harness/standards.py`、`local/config.py`） |
| 书友域：导入/章节/规则/CLI/HTTP/工具 | [docs/novel.md](docs/novel.md) |
| 前端协议、组件结构、样式、测试 | [frontend/README.md](frontend/README.md) |
| 最新验证、测试地图、已知边界 | [docs/verification.md](docs/verification.md) §0 |
| 项目认知、契约/决策账本、影响分析与更新纪律 | [docs/project/README.md](docs/project/README.md)（生成地图：[docs/project/generated/repo-map.md](docs/project/generated/repo-map.md)） |
| 记忆系统（受控实现阶段，Spec v2） | [docs/memory-coding-spec.md](docs/memory-coding-spec.md)（实现契约）、[docs/memory-development-plan.md](docs/memory-development-plan.md)（开发流程与任务包白名单）；背景与提示词依据见 [docs/memory-system-design.md](docs/memory-system-design.md) |
| 产品概念基线 | [docs/设计概念.md](docs/设计概念.md) |
| harness 子目录局部规则 | [src/bookfriend/harness/AGENTS.md](src/bookfriend/harness/AGENTS.md) |

> 单一事实源：数字/默认值只在代码登记与 `docs/harness-standards.md` 维护；测试/构建计数与最近验证只写 `docs/verification.md` §0；其他文档不要复制。发现文档与代码不一致时，先核对代码与用户意图，再同步修文档；历史查 git。

## 协作原则（用户要求，优先遵守）

- **语焉不详先问，不要猜着做**：用户的话有歧义、信息不足或存在多种合理解释时，先复述你的理解、列出选项/推荐与各自代价，在正文询问并等用户确认后再动手；不要替用户拍板。能用代码、文档或命令自行查证的事实不算歧义。
- **杜绝补丁式修复**：修问题先定位根因；从架构与性能层面评估是否应重构，再决定改法。禁止靠临时特判、硬编码兼容、绕过状态机或安全边界来换绿；若判断只需局部修复，要说明为何不做更大重构及其风险。

## 当前状态与禁区

- **记忆系统已按 Spec v2 受控实现（第二层 wiki + 第三层 RAG，P1.1–P1.5 落地）**：后续改动仍须按 [docs/memory-coding-spec.md](docs/memory-coding-spec.md) 与 [docs/memory-development-plan.md](docs/memory-development-plan.md) 的契约/白名单执行；**禁止恢复旧 v2 代码/schema/公式**（旧 v2 的 `harness/memory`、前端记忆管理、测试、备份、配置模板均已删除）；编码 agent 只做 Lead 下发任务卡白名单内文件。本机环境：旧残留已清理（旧 `HARNESS_MEMORY_*` 与 `data/memory/` 已删）；已按 Spec 新建本机独立 PG 库 `bookfriend_memory`（应用）与 `bookfriend_memory_test`（测试），**绝不连接/读写本机其他项目数据库**；见 `docs/verification.md` §0/§4。原始备份 `.workbuddy/backups/memory-system-design.原始备份.md` 只读不改；不提交 `.env`/密钥/`data/`/日志/临时报告。
- **不恢复已裁撤方向**：调研模式、链式编排、分组 handoff、旧难题链式评测、M2 阅读器/overlay/`?view=novel`、旧 `bookfriend-web`/书库/V1-06 契约、`docs/开发讨论.md` 中的旧方向（历史查 git）。
- **书友边界**：书友是读书讨论伙伴，不是虚拟女友/恋爱养成；不做亲密度/好感度数值、角色扮演、自动 `persona`/`relationship`/`affect`/反思晋升。记忆系统（见 [docs/memory-coding-spec.md](docs/memory-coding-spec.md)）只记读者对话产生的信息，不对小说原文/章节/人物设定/书内事实（canon）建记忆；`bookId` 只作不透明作用域字符串；小说原著检索（`search_text`/`read_chapter` 查 canon）保持现有方式，不改为向量检索；记忆第三层向量库仅索引读者与书友的历史对话原话（不索引小说原文）。
- **当前产品形态**：书架 → 单本对话；统一“边说边查、持续反馈”的连续阅读体验；书友会话不接入子代理/任务工具（通用 harness 保留能力，书友策略隐藏其工具）。

## 硬红线（易违反；细则见 owner 文档与静态守卫）

- **导入方向**：`harness` 只依赖 stdlib/`bookfriend.harness.*`；`novel` 只依赖 stdlib/`bookfriend.novel.*`；`local` 不导入 `novel`/`novel_app` 且代码中不出现 `novel` 字样；`novel_app` 可依赖三者、不得被反向导入。见 `docs/architecture.md` §1/§9。
- **单一库**：`NovelLibrary` 仅由 `build_novel_feature` 创建一次，供 HTTP/Agent domain/SessionPolicy 共用；`create_app(runtime, features=...)` 对未绑定 domain/policy、重复 feature/domain/路由/body-limit、settings 不一致 fail-fast。不要绕过接缝另建实例。
- **内核不变量**：会话事件 append-only、seq 单调、surface 读模型纯 fold；`harness/` 代码不写注释/docstring；不得为绕问题改 `AgentOptions` 默认护栏、事件协议、surface/纯 fold 语义或 `harness/` 分层。恢复/取消/半成品、lease/LRU、SSE 双水位、错误信封、本地安全边界见 `docs/architecture.md` 与 `docs/harness-standards.md`，修改前先读。
- **数字登记**：新增/修改限制数字先在 `harness/standards.py` / `local/config.py`（或域模块）登记默认值/来源/校验，再更新 `docs/harness-standards.md` 与测试；不得留未登记魔数。
- **前端**：`src/bookfriend/local/web/` 是构建产物，**禁止手改**；改 `frontend/` 必须 `pnpm build` 并提交产物。Markdown 用 `react-markdown` + `remark-gfm`；**禁用 `rehype-raw`/`dangerouslySetInnerHTML`，启用 `skipHtml` 丢弃原始 HTML**；URL 只允许 `http/https/mailto/tel/#` 与受控 `cite:` 引用协议；远程图片仅渲染为链接；不引入远程字体/CDN/遥测；保持中性安静界面、辅助字号 ≥12px、零 console/page error；E2E axe serious/critical=0（次数只在 `docs/verification.md`）。
- **安全边界**：仅监听 loopback；Host/Origin/`Sec-Fetch-Site` 校验；请求体上限、统一错误信封、关闭 `/docs`/`/redoc`/`/openapi.json`；不泄露数据目录/密钥/指令正文。不要通过反向代理暴露。
- **范围/依赖**：不改未授权范围；不新增运行时依赖（dev 工具依赖明确需要再登记）——**唯一经用户批准的运行时依赖例外**：记忆系统 5 个包 `psycopg[binary]`、`onnxruntime`、`tokenizers`、`jieba`、`rank_bm25`（仅限 `src/bookfriend/novel_app/memory/` 使用；`pyproject.toml` 与安装由 Lead 在 M0 统一完成，编码 agent 不得新增其他依赖或修改 `pyproject.toml`；`harness/` 保持纯 stdlib 不变）；不动 `main`/其他分支/生产；不提交 `.env`、密钥、`data/`、日志/临时报告；除用户明确要求不 commit/push（授权时只推 `origin` 当前分支）。

## 测试纪律（独立出题，避免“出题人=考生”）

- **题源独立**：验收/回归测试从 owner 文档契约（architecture/novel/standards）、用户验收场景与公开接口/事件/落盘结果出题；不要看完实现再反推期望。新增验收测试注明契约锚点（文档节/用户场景）。
- **期望值独立**：验收测试不得 import 生产常量/默认值/错误码/提示词文本/长度上限/schema 版本 作为 expected；期望写独立字面量或独立推导。生产常量只可作 actual/输入。禁止 `inspect.getsource` 源码字符串守卫。
- **写码与出题分离**：非琐碎改动的验收测试由独立 verifier（如 `verifier-tester`）从契约先写/独立审题；实现者不得修改验收测试的断言/预期来换绿；规格有歧义先问 Lead/用户，不自行改题。实现者补的最小回归测试必须来自复现，不得自证。
- **先红后绿**：修 bug/新增契约先写（或独立得到）失败用例并记录失败，再修到绿；禁止 skip/xfail/弱化断言/放宽超时/删测试换绿；无法先红的修补要说明原因并补负例证据。
- **黑盒优先**：验收走真实 HTTP/CLI/公开 API/落盘结果/文档化 SSE 事件流；mock 只替代外部边界（LLM transport/回环假 provider/文件系统故障/时钟），不替换被测对象、不镜像内部调用、不依赖私有成员。确需白盒的内部回归测试与验收测试分开标注，不作为唯一验收。
- **禁止弱/自证断言**：不得 `pytest.raises(Exception)`、裸 `is not None`、`A or B` 兜底、恒真/空集合真、`except Exception: pass`；错误必须断言 status/code/retryable/信封结构 + 可观察副作用；错误码/默认值等契约用字面量。
- **覆盖地图必须真实**：`docs/verification.md` 的测试地图只写“存在且断言到位”的测试（文档声明 → 测试函数 → 断言可核对）；文档声明高于测试实际时，补测试或修正文档。每个修复 guard 尽量有“去掉 guard 测试会红”的负例/人工变异核对。
- **测试分层（按改动面选，默认不全量）**：
  - 文档/题库/评测口径/提示词文案等局部改动：只跑受影响子集 + `ruff`、`compileall`（改评测器时离线 `--rescore-run`）；不跑全量、不重跑整套覆盖率；`verification` 写明“本轮未重跑全量”。
  - 前端改动：相关 Vitest 文件 + `pnpm lint/typecheck/test/format:check/build`（改 `frontend/` 必须 `build`）；只在相关交互涉及 E2E 时跑对应 spec，不默认整套 Playwright。
  - 全量 `coverage run -m pytest tests -q`、全套前端/Playwright：仅在改动 `harness/`、`local/runtime*`、`local/server.py`、feature 装配/安全边界、共享依赖/构建配置，或 CI/发版前/用户明确要求时跑；真实模型整轮评测同样需明确范围。
  - 阶段性收口（用户明确要求时）：全量后端 coverage、全量前端 lint/typecheck/test/format:check/build、全套 Playwright E2E，整理 `docs/verification.md` §0，核对过时测试/文档后提交并推 `origin` 当前分支，盯 CI。
- 自动测试不调用真实付费 LLM、不联网；用 fake/scripted adapter、本机回环假 provider 或 `frontend/e2e/fixture_server.py`。真实模型/真实浏览器验证需本地 `.env` 手工执行，证据放仓库外，结果写 `docs/verification.md`（不记录密钥）。E2E fixture 使用隔离 `E2E_DATA_DIR` 并清理，不写仓库/`.env`/`data/`。

## 工作流与修改约定

1. 先定位入口、调用链、相邻测试与 owner 文档；不要凭旧报告猜代码。改前记录工作区基线；有歧义先问。
2. 先写/改最小复现或验收测试（见测试纪律），再改行为；不弱化测试换绿。
3. 改完按“测试分层”跑检查；前端改动 `pnpm build` 同步产物；契约/数字变化同步 owner 文档；测试/构建计数与最近验证只回填 `docs/verification.md` §0（写明树状态/日期）。
4. **每次编码之后必须同步认知资产**：行为/契约/决策/测试变化 → 更新对应 owner 文档、`docs/project/contracts.json`、`docs/project/decisions.json`、验收/回归测试与 `docs/verification.md`；随后运行 `python -m tools.project_knowledge update`（重建生成物并全量校验）与 `check`。`docs/project/generated/` 禁止手改；`impact --changed`/`context --task` 可定位受影响契约、决策与测试。细节与边界见 [docs/project/README.md](docs/project/README.md) §6。
5. 每次编码修改（含运行时配置）结束前按“本地服务收尾”重启；纯文档/测试/开发工具改动不强制重启（但会影响下次启动加载的指令，需在交付中说明）。
6. 不修改未授权范围；不新增运行时依赖（唯一例外为记忆系统 5 个包 `psycopg[binary]`、`onnxruntime`、`tokenizers`、`jieba`、`rank_bm25`，仅限 `src/bookfriend/novel_app/memory/` 使用，由 Lead 在 M0 登记并安装，见上方硬红线）；不动 `main`/其他分支/生产；不提交 `.env`/密钥/`data/`/日志/临时报告；除用户明确要求不 commit/push。

## 常用命令

详见 [README.md](README.md)「测试与检查」与 [frontend/README.md](frontend/README.md)。

```bash
python -m pytest tests -q
ruff check src/bookfriend tests tools
python -m compileall -q src/bookfriend tests tools
# 项目认知（每次编码/测试/契约/决策改动后）
python -m tools.project_knowledge update
python -m tools.project_knowledge check
python -m tools.project_knowledge context --task "<当前任务>" --output <仓库外路径>
# 前端（cd frontend）
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm format:check && pnpm build
pnpm e2e   # 默认系统 Chrome；PLAYWRIGHT_BROWSER=firefox|webkit|chromium；CI 用 PLAYWRIGHT_CHANNEL=chromium
# 手工/运维
python -m bookfriend.backup --help
python -m bookfriend.benchmark --help
python -m bookfriend.novel_app.acceptance --help
```

## 本地服务收尾（强约束）

- 每次编码修改结束前，停止当前监听 `HARNESS_PORT`（默认 8000）的 bookfriend 进程，再用 `.venv` 的 Python 在同一地址/端口启动 `python -m bookfriend --host 127.0.0.1 --port 8000`（若 `.env` 显式改了端口则用对应端口），日志写入 `logs/server.out.log` / `logs/server.err.log`。
- 启动后必须确认 `GET http://127.0.0.1:8000/api/health` 返回 `ok: true` 且 `GET /` 返回 200（端口变化时用对应 URL）；最终回复必须写明新进程 PID、监听地址/端口和健康检查结果。
- 只有用户明确要求“不要重启服务”时才可跳过；不要因“怕影响当前会话”自行跳过。

## 协作与排查经验

- **提示词修改先核对、要克制**：先看实际下发 prompt（会话 JSONL / 域模块），区分“提示词约束”与“模型自行理解”；用户要求删除某条约束时直接删除，不擅自替换成新约束；避免加入会鼓励过早停止查证的措辞。
- **模型答错先查会话证据链**：看 `data/sessions/<id>.jsonl` 的 `user/message`、`assistant/message`、`tool/call`、`tool/result`、reasoning stream 与 usage，区分工具缺陷（分页/编号/返回）与模型行为（跳过 offset、忽略 hasMore/read_chapter、先验补全）。真实模型复测用隔离临时数据目录 + 新会话，不写网页原会话；token 统计以 usage 为准。
- **面向用户的工具反馈不裸露内部技术细节**：`TOOL_ABORTED`、英文异常等底层信息只留日志/诊断；手动取消映射为安静“已停止”状态且不自动展开；审批拒绝（`APPROVAL_REJECTED`）是用户正常决定，ToolCard 默认折叠并显示“已拒绝”，展开仅中文说明“已拒绝本次工具调用，未执行。”，Markdown 导出状态“已拒绝”，不得展示内部码/英文错误；原始 JSON 导出保留协议码。真实错误避免重复“失败/结果”和双层边框，展开详情保持轻量。
- **引用展示保持正文干净**：正文只显示原文或判断，出处通过 `[显示文本](cite:章序号:行号[-结束行])` 的悬浮/聚焦/点击来源卡展示；提示词禁止重复引文与裸露 `[cite:...]`；前端对旧消息/无效引用/重复引文降级；复制回复去掉引用 marker。
- **书友语气**：像和读过同一本书的朋友聊天，优先给明确回答和取舍；用户没要求比较时，不默认输出“主推/备选一/备选二”或任务汇报模板。
