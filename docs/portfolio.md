# 作品说明：BookFriend 本地书友与长期记忆 Agent

> 配套仓库：[WhereLee/bookfriend-ai](https://github.com/WhereLee/bookfriend-ai)（分支 `feat/local-single-user`）。本文说明项目为什么这么设计、踩过哪些坑、如果重做会怎么改，并附可直接使用的简历项目条目。数字与最近验证只以 [verification.md](verification.md) §0 为准。

## 1. 一句话定位

把「读一本小说时想找人说、又希望对方真的翻过书、还别忘了我说过什么」做成一个本地单用户的全栈 AI Agent 应用：React/TypeScript 工作台 + FastAPI 后端 + SQLite 持久化 + 通用 Agent 运行内核；所有记忆写入与知识库修改都走人工审批，另提供只读 MCP server 让外部 Agent 复用书友的原著与记忆工具。

## 2. 我做了什么（端到端链路）

- **前端工作台**（React 19 / TypeScript / Tailwind CSS v4 / Vite / TanStack Query / Radix UI）：书架与 TXT 导入、流式对话与思考过程、工具调用卡片（准备态 → 参数流式 → 结果卡）、人工审批面板与中文改动预览、上下文用量环、会话导出、记忆管理员独立工作区（`/?memory=1`）。
- **后端与 Agent 内核**（Python / FastAPI / 标准库 `sqlite3`）：append-only JSONL 会话 + 纯 fold 读模型、SSE 双水位、流式/重试/回退/熔断、上下文压缩（暖前缀摘要 + 证据 + 工具结果裁剪）、工具 schema 校验与输出预算、审批门、后台 jobs 与 subagent 内核、本地安全边界。
- **书友域**：TXT 导入与章节规则学习、原著只读检索（`search_text` / `read_chapter`）、引用定位（`cite:章序号:行号`）。
- **长期记忆（SQLite Schema v8，17 张表）**：`user`/`book` 双作用域 wiki 页、独立记忆点、用户画像、书本提示词反哺；证据链、修订历史、重要度/访问强化/可恢复休眠；事件驱动后台 worker；压缩事件/回合阈值/手动触发时单事务写入四类产物并注入下一轮对话。
- **记忆管理员 Agent**：独立会话 `agentKind="memory_admin"`、15 工具白名单（13 管理专属 + 2 共享只读）、中文结构化审批预览、可恢复遗忘/恢复/回退。
- **只读 MCP server**：纯标准库 stdio JSON-RPC 2.0，暴露 8 个只读工具；无写入工具、无需 LLM Key。
- **质量工程**：契约/决策/影响分析账本（`tools.project_knowledge`）、pytest + Vitest + Playwright（含 axe）分层测试、GitHub Actions 5 job CI、真实模型校准流程、四轮 AI 编码审查整改。

## 3. 设计与取舍（为什么这么设计）

### 3.1 记忆从「向量/关键词检索」收敛到「事件驱动 + 结构化翻阅 + 证据链」

- **背景**：长期记忆最初是 PostgreSQL + pgvector + 本地 ONNX embedding + jieba 预分词 + FTS5 混合检索；不仅依赖重、模型下载难，而且「相似文本 = 相关记忆」对读者立场、约定、心结这类信息并不可靠。
- **决策**：删除 FTS5 / jieba / embedding / 预标签，改走结构化翻阅——模型读懂问题后按 `scope / status / 时间 / role / kind / 游标` 调用 `search_wiki` / `search_memory_points` / `search_conversation` 翻阅客观字段，再决定读哪条详情；每条记忆带读者原话证据、修订历史与可恢复休眠，单文件 SQLite Schema v8（17 表）承载全部状态，运行时只需标准库 `sqlite3`。
- **取舍**：放弃了「一句话模糊匹配」的便利，换取 0 外部服务、完全可解释的召回与证据可核对；代价是召回依赖模型多一步工具判断，因此用上下文注入 + 结构化目录 + 工具描述做补偿，并用真模型校准验证。
- **踩坑**：
  - 摄入最初是 5 秒轮询 + 每次全量 `json.loads` 扫 JSONL；改为每会话事件游标（`last_seq` / `byte_offset` / `turn_counter`）事件驱动后，后台只在压缩事件/回合阈值/手动触发时增量整理。
  - 改架构时遗留了「测试替身 `InMemoryMemoryRepo`（约 2,100 行）与 `InMemoryCooldownStore` 留在生产包」以及「meter 与 surface_fold 两份 surface 折叠实现」；在 AI 编码审查中用量化对比定位，迁出到 `tests/support/` 并补双仓储一致性契约测试，折叠合并为单一实现。
- **重做会怎么改**：更早把「证据必须来自读者原话或读者明确认可的书友回复」做成校验层规则与硬契约（而不只写在提示词里）；真模型校准集常驻 CI 之外的定期任务，每次提示词版本变更必须重跑。

### 3.2 可信 Agent：不变量 + 服务端审批 + 只读/写隔离

- **设计**：会话事件 append-only、seq 单调、surface 读模型纯 fold；恢复/取消/半成品显式建模；SSE 用双水位支持断线重连；会话 lease + LRU 控制并发与内存。
- **安全**：本地单用户仍坚持服务端审批——只读工具免审批，写工具（`save_memory`、管理员 13 个写/管理工具）全部拦截并展示中文改动预览，只能 `allow_once`；记忆遗忘只做可恢复退休、无物理删除；MCP server 只暴露只读工具；HTTP 只监听 loopback 并校验 `Host` / `Origin` / `Sec-Fetch-Site`。
- **踩坑**：固定轮询等待（50ms/20ms/150ms）在各处累积成隐性延迟与竞态；改为事件/回调唤醒（工具运行时策略去掉轮询字段，`JobOutputSource.wait` 改为必填）。agent 循环遇到测试替身提前返回曾导致 6 个韧性用例失败，说明「协议直调 + 强类型报告对象」比 `getattr` 探测更可维护——后续把 worker 的 11 处 `getattr` 全部改为直接读 `ExtractRunReport` 字段。

### 3.3 评测驱动与「把 AI 生成代码当作审查对象」

- **自动测试不调用真实付费 LLM**：后端 970 例使用 scripted/fake adapter、回环假 provider 与 E2E fixture server；Playwright 14 例覆盖书架/对话/审批/记忆工具/记忆管理员/无障碍（axe serious/critical = 0）。
- **真实模型校准**：隔离临时数据目录 + 单端点（`mimo-v2.6-flash`）+ 真人对话种子，跑 3 个回合、8 次压缩，人工核对四类产物与上下文注入；最近一次 r3 产出 4 条 wiki 页、2 条画像、3 条记忆点、书本提示词 v3，并如实记录了一处提示词遵循偏差（把未被读者认可的书友回复作为证据）。
- **AI 编码审查整改**：四轮整改把「测试替身留在生产包、宽泛 `except Exception`、`getattr` 反射探测、重复实现、未登记魔数、测试盲睡」逐项清零；61 处 `except …: pass` 逐条审计（43 处补日志、18 处受控惯用法保留）；全仓 ≥120 行函数 43 → 0；用契约测试（先红后绿）与项目认知索引防漂移。详见 [ai-coding-review.md](ai-coding-review.md) 与 [ai-coding-remediation-plan.md](ai-coding-remediation-plan.md)。

### 3.4 双项目叙事：本地客户端 + 云端订阅（`bookfriend-gateway`）

- **一个内核，两种供给**：本项目（Python/FastAPI + SQLite + React）负责本地书友体验与记忆；配套的 `bookfriend-gateway`（Java 21/Spring Boot 3/MyBatis/MySQL/Redis/RocketMQ，M0–M6 已完成）负责账号、套餐、计量计费、复式账本、对账与模拟支付渠道。读者可以只填自己的模型密钥（BYOK），也可以连接网关使用订阅套餐——两条路径共用同一套 Agent 内核、工具与会话历史。
- **Phase 1 接入契约**：新增 `local/cloud.py`（设备码登录/刷新轮换/服务令牌/凭据原子存储/模型与钱包缓存、仅标准库）、动态令牌云端适配器（每次调用解析令牌与模型，不改 harness 适配器）、`/api/cloud/*` 本地代理接口与顶栏「云端」面板；默认休眠，未配置 `BOOKFRIEND_CLOUD_BASE_URL` 时既有行为零变化。
- **资金与供给安全边界**：令牌只存本机且不进入任何本地 API 响应；供给回退被分组隔离——订阅额度不足/鉴权失败显式提示并保留错误，**不会静默回落到用户自己的 API Key**；断开云端回退本地模型并保留会话历史；网关错误以 `QUOTA/RATE_LIMIT/AUTH` 等可行动中文提示呈现。

## 4. 已知边界（如实说明）

- 技术栈是 **React/Vite + FastAPI/Python + SQLite**，不是 Next.js/Node/PostgreSQL；没有小程序、Docker/云部署。云端订阅为可选客户端接入：需要单独运行配套的 `bookfriend-gateway`（`docs/cloud.md`），未配置时本地功能完全休眠，且本地不做任何计费/账本逻辑。
- 检索是**结构化翻阅 + 模型理解**，不做向量 RAG / FTS5；不把原著正文、人物百科写进记忆。
- 书友会话不暴露 jobs/subagent 工具（通用内核存在但只在 harness 层启用）；「多 Agent」体现为独立的记忆管理员 Agent 与内核的 subagent/job 机制。
- 真模型校准目前是手工执行并登记结果，不在 CI 中（自动测试不调用付费模型且不访问外网）。

## 5. 简历项目条目（可直接用）

**BookFriend · 本地书友与长期记忆 Agent（个人全栈项目）**

- 独立设计并实现本地优先的 AI 读书伙伴（Python/FastAPI + SQLite Schema v8 + React 19/TypeScript/Tailwind/Vite），打通「TXT 导入 → 流式对话 → 工具调用 → 长期记忆 → 独立记忆管理员 Agent → 只读 MCP server → 云端订阅接入」全链路，共 44 个 HTTP 路由、29 个工具。
- 设计长期记忆系统：事件驱动摄入（会话游标）+ append-only JSONL 会话与纯 fold 读模型 + 后台压缩触发的单事务四产物写入（wiki 页 / 记忆点 / 用户画像 / 书本提示词反哺）；SQLite 17 表覆盖证据链、修订历史、重要度与可恢复休眠；记忆只记读者侧信息、显式页受保护。
- 实现通用 LLM Agent 内核：流式输出、重试/回退/熔断、上下文压缩、工具 schema 校验与输出预算、人工审批（只读免审批 / 写操作 allow_once + 中文改动预览）、后台 jobs 与 subagent 机制；实现本地安全边界（loopback、Host/Origin/Sec-Fetch-Site、统一错误信封）。
- 以评测驱动迭代：建立 pytest 970 例 + Vitest 194 例 + Playwright 14 例（含 axe）分层测试与 5 job GitHub Actions CI（覆盖率门禁、知识漂移门禁）；用真实模型完成 r3/r4/r5 三轮各 3 回合校准（mimo-v2.6-flash → pro），验证四类记忆产物与上下文注入；据 r3 发现把证据来源收紧为确定性「只取读者原话」校验（书友消息拒收并重试，v0.7），再按判据化改写把提示词从 9,617 压到 6,896 字符（v0.8），r4/r5 证据链全部为读者原话且结构与约束零退化。
- 实现「BYOK 或云端订阅」双供给接入（配套 Java 网关 `bookfriend-gateway`）：设备码登录/令牌轮换/服务令牌、动态令牌适配器、云端模型并入选择器与面板（余额/套餐/最近消费）、供给分组隔离防止订阅失败回落 BYOK，并以环回网关桩 11 例契约测试覆盖连接/刷新/断开/错误映射。
- 实现零新增依赖的只读 MCP stdio server，将 8 个原著/记忆只读工具暴露给 Claude Desktop / Cursor；负责代码评审视角的 AI 编码审查：合并重复实现、迁出测试替身、收窄宽泛异常与反射探测、清理 61 处静默吞错、全仓超长函数清零。

> 关键词：Python、FastAPI、SQLite、React、TypeScript、Tailwind CSS、Vite、SSE、LLM Agent、tool use、Prompt Engineering、MCP、Playwright、GitHub Actions、评测与校准。

## 6. 可复现验证

```bash
BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q
ruff check src/bookfriend tests tools
python -m tools.project_knowledge check
cd frontend && pnpm lint && pnpm typecheck && pnpm test && pnpm build && pnpm e2e
python -m bookfriend.mcp_server --data-dir data --book-id <book_id>   # stdio MCP
```
