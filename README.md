# BookFriend · 本地书友与长期记忆 Agent

一个**本地优先（local-first）的 AI 读书伙伴**：在浏览器里导入 TXT 小说，和能「边说边查」原著的书友对话；对话会沉淀为带证据链的长期记忆，并有一个独立的「记忆管理员」Agent 通过审批预览帮你查看、校正、合并、可恢复地遗忘记忆。

全栈 TypeScript/React 前端 + Python/FastAPI 后端 + SQLite 持久化，内置通用 LLM Agent 运行时（流式、工具调用、上下文压缩、重试回退、后台任务、子代理内核、人工审批），另提供**只读 MCP server**，把原著与记忆工具暴露给 Claude Desktop / Cursor 等外部 Agent 客户端。

<p align="center">
  <img src="docs/assets/screenshots/03-memory-approval.png" alt="书友对话中的工具审批" width="49%">
  <img src="docs/assets/screenshots/07-memory-admin-approval.png" alt="记忆管理员的中文改动审批预览" width="49%">
  <br>
  <sub>左：书友调用 <code>save_memory</code> 时的人工审批；右：记忆管理员修改记忆页前的中文改动预览（界面截图来自本地 fixture 服务，无需真实模型/API Key）</sub>
</p>

| 书架 | 书友对话 | 记忆管理员 |
| --- | --- | --- |
| ![书架](docs/assets/screenshots/01-bookshelf.png) | ![对话首页](docs/assets/screenshots/02-chat-welcome.png) | ![记忆管理员](docs/assets/screenshots/06-memory-admin-list.png) |

## 核心能力

- **边说边查的书友 Agent**：原著 4 个只读工具（`list_books` / `list_chapters` / `read_chapter` / `search_text`）+ 5 个记忆工具；回答带可定位的原文引用（`cite:章序号:行号`），流式输出、工具卡片、来源懒加载、会话导出（Markdown/JSON）。
- **长期记忆与知识库（SQLite Schema v8，17 张表）**：`user`（跨书通用）/ `book`（当前书）双作用域；wiki 页、独立记忆点、用户画像、书本提示词反哺；**证据链**（每条记忆指向读者原话消息）、修订历史、重要度 / 访问强化 / 可恢复休眠；后台在压缩事件 / 回合阈值 / 手动触发时增量整理，单事务输出四类产物并注入下一轮对话；记忆只记录读者侧信息，不索引原著正文或人物百科。
- **独立记忆管理员 Agent**：入口 `/?memory=1`，独立会话与 `agentKind="memory_admin"`，15 工具白名单（13 个管理专属 + 2 个共享只读），不暴露原著工具；所有写操作经本地审批与中文结构化改动预览；遗忘仅可恢复退休，无物理删除。
- **人工兜底与本地安全边界**：工具审批（允许一次 / 拒绝）、只读工具免审批、写工具与只读工具分离；仅监听 loopback；`Host` / `Origin` / `Sec-Fetch-Site` 校验；请求体上限；统一错误信封；关闭 `/docs`、`/redoc`、`/openapi.json`。
- **可靠的 Agent 内核**：append-only JSONL 会话 + 纯 fold 读模型、SSE 双水位、会话 lease/LRU、流式/重试/回退/熔断、上下文压缩（暖前缀摘要 + 证据 + 工具结果裁剪）、工具 schema 校验与输出预算、通用 jobs / subagent 内核、可观测的 `/api/memory/extract/jobs` 与状态接口。
- **只读 MCP server**：纯标准库实现的 stdio JSON-RPC 服务，暴露 4 个原著只读工具 + 4 个记忆只读工具（`read_wiki_page` / `search_conversation` / `search_wiki` / `search_memory_points`），**不暴露写入工具、不需要 LLM 配置**。
- **双供给模型：BYOK 或云端订阅**：不订阅时填自己的 `HARNESS_*` 模型密钥；也可以连接 bookfriend-gateway 订阅（顶栏「云端」面板设备码配对或粘贴服务令牌），自动拉取套餐内云端模型并入模型选择器，展示账号/余额/最近消费；切换供给不改会话历史，订阅额度不足/鉴权失败显式提示且**不会静默回落到自己的 API Key**。未配置 `BOOKFRIEND_CLOUD_BASE_URL` 时功能完全休眠（详见 [docs/cloud.md](docs/cloud.md)）。

## 架构

```mermaid
flowchart TB
  UI["浏览器工作台<br/>React 19 · TypeScript · Tailwind CSS v4 · Vite · TanStack Query"]
  subgraph Local["本地 FastAPI 服务（仅 loopback）"]
    API["HTTP API · SSE · 静态资源<br/>安全中间件 · 统一错误信封"]
    RT["LocalRuntime<br/>append-only JSONL 会话 + 纯 fold 读模型 + 会话租约"]
    AG["Agent 循环<br/>流式/重试/回退/熔断 · 上下文压缩 · 工具管线 · 审批"]
  end
  subgraph Domains["领域与特性（显式装配）"]
    BOOK["书友域<br/>TXT 导入 · 章节规则学习 · 原著检索"]
    MEM["长期记忆<br/>SQLite Schema v8 · 事件驱动整理 · 证据链 · 休眠/复习"]
    ADMIN["记忆管理员 Agent<br/>独立会话 · 15 工具白名单 · 中文审批预览"]
  end
  subgraph Store["本地存储"]
    JSONL[("data/sessions/*.jsonl")]
    SQLITE[("data/memory.sqlite3")]
    BOOKS[("data/novel/")]
  end
  MCP["bookfriend-mcp<br/>只读 MCP server（stdio）"]
  EXT["Claude Desktop / Cursor 等 MCP 客户端"]

  UI --> API --> RT --> AG
  AG --> BOOK & MEM & ADMIN
  ADMIN --> MEM
  BOOK --> BOOKS
  MEM --> SQLITE
  RT --> JSONL
  EXT -.-> MCP
  MCP -.-> BOOK & MEM
```

- **分层依赖方向**：`harness`（通用 Agent 内核，仅标准库）← `novel`（长文本域，仅标准库）← `novel_app`（特性装配：书友 / 记忆 / 管理员 / MCP）；`local` 不依赖 `novel`；`novel_app` 是唯一允许反向装配三者的外层。详见 [docs/architecture.md](docs/architecture.md)。
- **单一事实源**：契约、决策、模块/路由/工具清单与测试计数登记在 `docs/project/`（生成地图见 [docs/project/generated/repo-map.md](docs/project/generated/repo-map.md)）与 [docs/verification.md](docs/verification.md) §0；数字以这些文件为准。

## 设计与取舍

- **为什么是「模型理解 + 结构化翻阅」，而不是向量检索 / FTS5**：记忆回忆不依赖关键词命中或 embedding，而是由模型读懂问题后调用 `search_wiki` / `search_memory_points` / `search_conversation` 按 `scope / status / 时间 / role / kind / 游标` 结构化翻阅，再决定读取哪条详情；每条结论可追到读者原话证据与版本历史。项目早期做过 PG + pgvector + ONNX + jieba 路线，后被明确否决并移除，最终收敛到单文件 SQLite Schema v8（0 外部服务、0 模型下载）。取舍与踩坑记录见 [docs/portfolio.md](docs/portfolio.md) 与 [docs/memory-system-design.md](docs/memory-system-design.md)。
- **为什么本地单用户仍做服务端审批**：LLM 的工具调用不可信；写入记忆、管理记忆、耗时后台整理都默认不可自动执行，只读工具免审批、写工具全部服务端拦截并附中文改动预览，批准后仅 `allow_once`。MCP server 也据此只暴露只读工具。
- **用评测驱动迭代**：`eval` / `acceptance` / `benchmark` 三层工具 + 真实模型校准（隔离数据目录、固定种子对话、人工核对四类产物与上下文注入）；最近一次 `mimo-v2.6-flash` 校准跑通 3 个对话回合（8 次压缩、4 条 wiki 页、2 条画像、3 条记忆点、书本提示词更新至 v3），并如实登记了一处提示词遵循偏差。详见 [docs/verification.md](docs/verification.md) §0。
- **把 AI 生成代码当作需要被审查的对象**：仓库做过四轮 AI 编码审查整改——合并 surface 折叠双实现、把测试替身移出生产包、收窄宽泛异常与反射探测、清理 61 处 `except …: pass`、全仓 ≥120 行函数清零；契约/决策/影响分析由 `tools.project_knowledge` 持续校验漂移。详见 [docs/ai-coding-review.md](docs/ai-coding-review.md)。

## 只读 MCP server

把书友的原著与记忆只读工具暴露给任意 MCP 客户端（无需 `.env`、无需 LLM Key）：

```bash
python -m bookfriend.mcp_server --data-dir ./data --book-id <book_id>
```

- 工具清单（8 个，全部只读）：`list_books`、`list_chapters`、`read_chapter`、`search_text`、`read_wiki_page`、`search_conversation`、`search_wiki`、`search_memory_points`。
- `--book-id` 可选：绑定后省略 `book_id` 的原著工具与记忆工具默认作用于该书；不绑定则书内工具会明确返回 `BOOK_NOT_SPECIFIED`，可按提示先调 `list_books`。
- 协议：MCP stdio（换行分隔 JSON-RPC 2.0），支持 `initialize` / `ping` / `tools/list` / `tools/call`；`BOOKFRIEND_MEMORY_ENABLED=false` 时不暴露记忆工具并明确提示。
- Claude Desktop 配置示例（路径按本机修改）：

```json
{
  "mcpServers": {
    "bookfriend": {
      "command": "/path/to/bookfriend-ai/.venv/bin/python",
      "args": ["-m", "bookfriend.mcp_server", "--data-dir", "/path/to/bookfriend-ai/data", "--book-id", "<book_id>"]
    }
  }
}
```

接口与边界详见 [docs/mcp-server.md](docs/mcp-server.md)。

## 快速开始

要求 Python ≥ 3.10（本机验证 3.13）；修改前端另需 Node ≥ 22.12 与 pnpm 11。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# 编辑 .env：填写模型凭证与 HARNESS_CONTEXT_WINDOW / HARNESS_MAX_OUTPUT_TOKENS
bookfriend --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000>；书架头部「记忆」进入记忆管理员工作区 <http://127.0.0.1:8000/?memory=1>。只允许绑定 loopback；缺少模型 Key 时仍可启动（页面提示配置模型，发送/压缩返回 `503 MODEL_NOT_CONFIGURED`）。长期记忆默认开启，存储为单文件 `<HARNESS_DATA_DIR>/memory.sqlite3`（SQLite Schema v8，首次启动幂等建表，无外部服务）；可设 `BOOKFRIEND_MEMORY_ENABLED=false` 显式关闭记忆集成。

**云端订阅（可选）**：在 `.env` 设置 `BOOKFRIEND_CLOUD_BASE_URL`（如 `http://127.0.0.1:8080`）后重启本地服务，顶栏出现「云端」入口：点「使用设备码连接」后在网关页面输入配对码，或粘贴 `sk-bf-…` 服务令牌。连接后云端模型出现在模型选择器中（带「云端」标记）并可查看账户、余额、套餐与最近消费；断开即回退本地模型。此模式下本地服务仍只监听 loopback、令牌仅存 `data/cloud-auth.json`；不配 `.env` 也可以只连云端（本地无需任何模型密钥）。

网页使用仓库中已提交的构建产物 `src/bookfriend/local/web/`，运行时不需要 Node；修改前端源码时才需要：

```bash
cd frontend
pnpm install
pnpm dev          # http://127.0.0.1:5173，/api 代理到 127.0.0.1:8000
pnpm build        # 重新生成 ../src/bookfriend/local/web/；产物须与源码一起提交
```

## 技术栈

Python 3.10+（FastAPI、uvicorn、标准库 `sqlite3`） · React 19 · TypeScript 5.9 · Tailwind CSS v4 · Vite 8 · TanStack Query · Radix UI · react-markdown · pytest · Vitest · Playwright（含 axe 无障碍检查）· GitHub Actions CI

## 测试与检查

```bash
BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q
ruff check src/bookfriend tests tools
python -m compileall -q src/bookfriend tests tools
python -m tools.project_knowledge update    # 刷新项目认知生成物并校验
python -m tools.project_knowledge check

cd frontend
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm build
pnpm e2e        # 8 spec / 14 例，含 axe serious/critical=0；默认系统 Chrome，CI 用 Chromium
```

- 后端自动测试不调用真实付费 LLM、不访问外网（scripted/fake adapter、回环假 provider、E2E fixture server）；SQLite 契约测试使用临时库。
- 最近一次测试/构建规模与结果只维护在 [docs/verification.md](docs/verification.md) §0。
- CI（`.github/workflows/python-ci.yml`）：`backend`（Linux 3.12，ruff / pytest+覆盖率门禁 / compileall）、`backend-windows`（Windows 3.13）、`knowledge`（认知漂移门禁）、`frontend`（lint / typecheck / test / format / build + 产物新鲜度检查）、`e2e`（Chromium + Playwright 报告）。

## 手工评测与运维

```bash
python -m bookfriend.novel_app.eval --cases <cases.jsonl> --book-id <id> --run-dir <dir>
python -m bookfriend.novel_app.acceptance --book-id <id> --cases <bank.jsonl> --case-id <id> --browser
python -m bookfriend.benchmark [--book-file <external.txt>] [--search-query <term>]
python -m bookfriend.backup export --data-dir data --output <outside.zip>
python -m bookfriend.backup restore <archive.zip> --target <dir> [--force]
```

记忆内容与修订在 `data/memory.sqlite3`，升级或实验前直接复制该单文件备份；可观测接口：`GET /api/memory/status`、`GET /api/memory/pages`、`GET /api/memory/extract/jobs`、`POST /api/memory/review`。真实模型校准口径见 [docs/verification.md](docs/verification.md)。

## 文档地图

[作品说明与设计取舍](docs/portfolio.md) · [MCP server](docs/mcp-server.md) · [云端订阅接入](docs/cloud.md) · [架构与工程地图](docs/architecture.md) · [书友域契约](docs/novel.md) · [数字与策略标准](docs/harness-standards.md) · [验证快照与已知边界](docs/verification.md) · [项目认知与账本](docs/project/README.md) · [记忆系统设计](docs/memory-system-design.md) · [SQLite 迁移记录](docs/memory-sqlite-migration.md) · [记忆管理员 Agent](docs/memory-admin-architecture.md) · [AI 编码审查报告](docs/ai-coding-review.md) · [前端说明](frontend/README.md) · [开发指南 AGENTS.md](AGENTS.md)

## 明确不做（边界）

- 仅本地单用户 loopback，不做本地账号/多租户/云同步/计费/遥测；不提供 Docker/远程部署（安全边界要求仅监听 loopback）。云端订阅是可选的**客户端接入**（账号、套餐与计费都在外部 bookfriend-gateway，令牌只存本机），未配置时完全休眠。
- 不做向量检索 / FTS5 关键词检索（走结构化翻阅 + 模型理解 + 证据链）；不索引原著正文/人物百科进入记忆；记忆遗忘仅可恢复退休、无物理删除。
- 书友不做多会话混读（单本绑定）、不做角色扮演/亲密度；通用 jobs/subagent 内核存在于 harness，但不在书友会话暴露。
- 不提供 shell/PTY/代码执行、IDE/插件市场、skills/connectors 市场；管理员 Agent 不暴露原著正文工具。

## License

[MIT](LICENSE) © 2026 WhereLee
