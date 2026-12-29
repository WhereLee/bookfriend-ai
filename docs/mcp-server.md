# 只读 MCP server（`bookfriend.mcp_server`）

> 代码：`src/bookfriend/mcp_server.py`（外层适配器，仅依赖 `novel` / `novel_app` / `harness`，不反向被导入）。
> 契约：`tests/test_mcp_server_contracts.py`（真实子进程 + stdio JSON-RPC）。账本：`MCP-READONLY-SERVER-V1`。

## 1. 目标与边界

- 把书友已有的**只读**工具通过 MCP（Model Context Protocol）stdio 暴露给外部 Agent 客户端（Claude Desktop、Cursor 等），复用产品同一套工具定义、参数校验与渲染，不复制业务逻辑。
- **只暴露只读工具**：原著 4 个 + 记忆 4 个；不暴露 `save_memory`、管理员写/管理工具或任何后台任务触发。
- **不需要 LLM 配置**：只读取本地数据目录（小说库 + `memory.sqlite3`），不启动后台 worker，不触发压缩/抽取。
- 记忆读取沿用产品语义：`read_page` / `search_wiki` / `search_memory_points` 会更新访问统计，命中 `dormant` 页/点时会按产品规则唤醒（这不属于内容写入，但与产品只读工具行为一致）。
- `BOOKFRIEND_MEMORY_ENABLED=false` 时不暴露记忆工具（只返回原著 4 工具），并在 stderr 明确说明；不创建/触碰 `memory.sqlite3`。

## 2. 协议与工具契约

- 传输：stdio，换行分隔 JSON-RPC 2.0（UTF-8，stdout 只输出 JSON-RPC 响应，日志全部走 stderr）。
- 支持方法：
  - `initialize`：返回 `protocolVersion`（客户端请求的版本在支持列表内则回显，否则回退 `2025-06-18`）、`capabilities.tools.listChanged=false`、`serverInfo={name:"bookfriend-mcp", version:__version__}`。
  - `notifications/initialized` 等通知：无响应。
  - `ping`：返回 `{}`。
  - `tools/list`：返回固定顺序 8 个工具，`inputSchema` 直接来自 `ToolDefinition.parameters`。
  - `tools/call`：参数必须为对象；未知工具 → JSON-RPC 错误 `-32602`；工具执行期 `ToolRuntimeError` → `result.isError=true` 且文本为 `<CODE>: <message>`；未预期异常 → 记录 stderr 日志并返回 `isError=true` 的 `INTERNAL_ERROR` 文本。
- 协议错误码：解析失败 `-32700`（`id=null`）、非法请求 `-32600`、未知方法 `-32601`、未知工具/非法参数 `-32602`。

工具清单（顺序固定）：

| 序号 | 工具 | 来源 | 说明 |
|---|---|---|---|
| 1–4 | `list_books` / `list_chapters` / `read_chapter` / `search_text` | `novel_app.domain.create_novel_domain` | 原著只读；`book_id` 可省略（回退绑定书籍） |
| 5 | `read_wiki_page` | `novel_app.memory.tools.build_memory_tools` | 读取记忆页正文与证据 |
| 6 | `search_conversation` | 同上 | 按结构化条件翻阅读者与书友对话 |
| 7 | `search_wiki` | 同上 | 按 scope/status/游标翻阅记忆页清单（无关键词参数） |
| 8 | `search_memory_points` | 同上 | 按 scope/status/游标翻阅独立记忆点清单（无关键词参数） |

## 3. 绑定、作用域与错误

- 启动参数：`--data-dir`（默认 `BOOKFRIEND_MCP_DATA_DIR` 或 `HARNESS_DATA_DIR` 或 `data`）、`--book-id`（默认 `BOOKFRIEND_MCP_BOOK_ID`，可选）。
- 上下文中的 `header.metadata["bookId"]` 取自 `--book-id`：绑定后省略 `book_id` 的原著工具与 `scope=context` 的记忆工具默认作用于该书；未绑定时 `search_wiki` 只返回跨书 `user` 页，原著工具在缺 `book_id` 时返回 `BOOK_NOT_SPECIFIED`（提示先调 `list_books`）。
- 记忆工具依赖的只读门面是 `MemoryReadService`（`novel_app/memory/read_service.py`），由 `MemoryServiceFacade` 与 MCP server 共用，保证读取语义只有一份实现。

## 4. 运行与客户端配置

```bash
python -m bookfriend.mcp_server --data-dir ./data --book-id <book_id>
# 或安装后：bookfriend-mcp --data-dir ./data --book-id <book_id>
```

Claude Desktop 等客户端按 MCP stdio 规范配置 `command` 为 Python 解释器（或 `bookfriend-mcp`）、`args` 为 `["-m","bookfriend.mcp_server","--data-dir","<绝对路径>","--book-id","<id>"]`。

## 5. 测试与维护约定

- 契约测试覆盖：握手与工具白名单（只读、无写入/管理员工具、`search_wiki` 无 `query` 字段）、带绑定与不绑定的真实读取（临时小说库 + SQLite 记忆库）、清晰工具错误与 JSON-RPC 错误码、`BOOKFRIEND_MEMORY_ENABLED=false` 隐藏记忆工具且不触碰数据库。
- 修改工具定义、记忆只读语义或 MCP 协议字段时同步本文件与 `docs/project/contracts.json`、`decisions.json`，并运行 `python -m tools.project_knowledge update && check`。
