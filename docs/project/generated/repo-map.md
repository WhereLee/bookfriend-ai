# 项目地图（Project Knowledge Repo Map）

> 自动生成，请勿手改：运行 `python -m tools.project_knowledge update` 重建。 事实层为 `index.json`，意图层为 `docs/project/contracts.json` 与 `decisions.json`，更新协议见 `docs/project/README.md` §6。

- 来源指纹：`6d7e90215f996ba81b520f07b801daf108e380bc84518813c9f00b81108d5688`（输入 392 个文件；换行归一、相对 POSIX 路径、无时间戳/绝对路径/提交号）
- 生成物：`index.json`（机器可读事实）、`repo-map.md`（本文件）、`manifest.json`（指纹与 SHA-256）

## 1. 规模

| 指标 | 数量 |
|---|---:|
| Python 模块 | 172 |
| 前端模块 | 84 |
| 模块合计 | 256 |
| 符号（函数/类/方法/TS 声明） | 3313 |
| 调用/引用候选边 | 6259 |
| HTTP 路由 | 65 |
| 工具定义 | 29 |
| 测试文件 | 117 |
| 测试用例/标题 | 946 |
| 契约 | 53 |
| 决策 | 37 |
| 理解基准 case | 16 |

## 2. 层间依赖

依赖边来自索引内模块的直接 import（外部包不计）；同层与跨层均列出。

### Python（172 模块 / 2668 符号）

| 层 | 模块数 | 符号数 |
|---|---:|---:|
| `(root)` | 6 | 33 |
| `harness` | 99 | 1391 |
| `local` | 18 | 441 |
| `novel` | 10 | 176 |
| `novel_app` | 39 | 627 |

| 源层 | 目标层 | 模块依赖边数 |
|---|---|---:|
| `(root)` | `(root)` | 1 |
| `(root)` | `harness` | 2 |
| `(root)` | `local` | 4 |
| `(root)` | `novel` | 2 |
| `(root)` | `novel_app` | 11 |
| `harness` | `harness` | 388 |
| `local` | `harness` | 58 |
| `local` | `local` | 41 |
| `novel` | `novel` | 23 |
| `novel_app` | `harness` | 24 |
| `novel_app` | `local` | 10 |
| `novel_app` | `novel` | 13 |
| `novel_app` | `novel_app` | 116 |

### 前端（84 模块 / 645 符号）

| 层 | 模块数 | 符号数 |
|---|---:|---:|
| `(root)` | 2 | 4 |
| `api` | 4 | 136 |
| `components` | 21 | 117 |
| `features` | 38 | 240 |
| `hooks` | 3 | 9 |
| `lib` | 16 | 139 |

| 源层 | 目标层 | 模块依赖边数 |
|---|---|---:|
| `(root)` | `(root)` | 1 |
| `(root)` | `components` | 2 |
| `(root)` | `features` | 2 |
| `api` | `api` | 5 |
| `components` | `api` | 4 |
| `components` | `components` | 17 |
| `components` | `features` | 1 |
| `components` | `lib` | 32 |
| `features` | `api` | 44 |
| `features` | `components` | 72 |
| `features` | `features` | 52 |
| `features` | `hooks` | 6 |
| `features` | `lib` | 58 |
| `hooks` | `lib` | 3 |
| `lib` | `api` | 7 |
| `lib` | `features` | 1 |
| `lib` | `lib` | 3 |

## 3. 入口与对外面

### 3.1 HTTP 路由（65）

| 方法 | 路径 | 处理器 | 位置 |
|---|---|---|---|
| GET | `/api/cloud/status` | `cloud_status` | `src/bookfriend/local/server.py:777` |
| POST | `/api/cloud/connect/start` | `cloud_connect_start` | `src/bookfriend/local/server.py:784` |
| POST | `/api/cloud/connect/poll` | `cloud_connect_poll` | `src/bookfriend/local/server.py:796` |
| GET | `/api/cloud/connect/events` | `cloud_connect_events` | `src/bookfriend/local/server.py:803` |
| POST | `/api/cloud/token` | `cloud_token` | `src/bookfriend/local/server.py:839` |
| POST | `/api/cloud/disconnect` | `cloud_disconnect` | `src/bookfriend/local/server.py:846` |
| POST | `/api/cloud/refresh` | `cloud_refresh` | `src/bookfriend/local/server.py:853` |
| POST | `/api/cloud/notices/{notice_id}/read` | `cloud_notice_read` | `src/bookfriend/local/server.py:860` |
| POST | `/api/cloud/notices/read-all` | `cloud_notices_read_all` | `src/bookfriend/local/server.py:867` |
| POST | `/api/cloud/orders` | `cloud_create_order` | `src/bookfriend/local/server.py:874` |
| GET | `/api/cloud/orders/{order_no}` | `cloud_order_status` | `src/bookfriend/local/server.py:881` |
| POST | `/api/cloud/password` | `cloud_change_password` | `src/bookfriend/local/server.py:888` |
| GET | `/api/cloud/sessions` | `cloud_sessions` | `src/bookfriend/local/server.py:895` |
| DELETE | `/api/cloud/sessions/{family_id}` | `cloud_revoke_session` | `src/bookfriend/local/server.py:902` |
| POST | `/api/cloud/subscription/renew` | `cloud_renew_subscription` | `src/bookfriend/local/server.py:909` |
| POST | `/api/cloud/subscription/change-plan` | `cloud_change_plan` | `src/bookfriend/local/server.py:916` |
| DELETE | `/api/cloud/subscription/change-plan` | `cloud_cancel_plan_change` | `src/bookfriend/local/server.py:923` |
| GET | `/api/cloud/tickets` | `cloud_tickets` | `src/bookfriend/local/server.py:930` |
| POST | `/api/cloud/tickets` | `cloud_create_ticket` | `src/bookfriend/local/server.py:937` |
| GET | `/api/cloud/tickets/{ticket_no}` | `cloud_ticket_detail` | `src/bookfriend/local/server.py:950` |
| POST | `/api/cloud/tickets/{ticket_no}/messages` | `cloud_reply_ticket` | `src/bookfriend/local/server.py:960` |
| POST | `/api/cloud/tickets/{ticket_no}/attachments` | `cloud_upload_ticket_attachment` | `src/bookfriend/local/server.py:967` |
| GET | `/api/cloud/tickets/{ticket_no}/attachments/{attachment_id}` | `cloud_ticket_attachment` | `src/bookfriend/local/server.py:982` |
| POST | `/api/cloud/tickets/{ticket_no}/satisfaction` | `cloud_rate_ticket` | `src/bookfriend/local/server.py:997` |
| GET | `/api/cloud/kb` | `cloud_kb_search` | `src/bookfriend/local/server.py:1004` |
| POST | `/api/cloud/kb/{article_id}/feedback` | `cloud_kb_feedback` | `src/bookfriend/local/server.py:1011` |
| GET | `/api/cloud/usage/{request_id}` | `cloud_usage_detail` | `src/bookfriend/local/server.py:1018` |
| GET | `/api/health` | `health` | `src/bookfriend/local/server.py:1032` |
| PUT | `/api/model` | `select_model` | `src/bookfriend/local/server.py:1036` |
| GET | `/api/sessions` | `list_sessions` | `src/bookfriend/local/server.py:1043` |
| POST | `/api/sessions` | `create_session` | `src/bookfriend/local/server.py:1047` |
| GET | `/api/sessions/{session_id}` | `get_session` | `src/bookfriend/local/server.py:1063` |
| PATCH | `/api/sessions/{session_id}` | `rename_session` | `src/bookfriend/local/server.py:1067` |
| GET | `/api/sessions/{session_id}/messages` | `get_session_messages` | `src/bookfriend/local/server.py:1071` |
| POST | `/api/sessions/{session_id}/messages` | `send_message` | `src/bookfriend/local/server.py:1081` |
| POST | `/api/sessions/{session_id}/cancel` | `cancel` | `src/bookfriend/local/server.py:1087` |
| POST | `/api/sessions/{session_id}/resume` | `resume` | `src/bookfriend/local/server.py:1091` |
| POST | `/api/sessions/{session_id}/retry` | `retry` | `src/bookfriend/local/server.py:1095` |
| POST | `/api/sessions/{session_id}/compact` | `compact` | `src/bookfriend/local/server.py:1099` |
| POST | `/api/sessions/{session_id}/approvals/{approval_id}` | `resolve_approval` | `src/bookfriend/local/server.py:1103` |
| GET | `/api/sessions/{session_id}/subagents` | `list_subagents` | `src/bookfriend/local/server.py:1113` |
| GET | `/api/sessions/{session_id}/subagents/{child_id}` | `get_subagent` | `src/bookfriend/local/server.py:1118` |
| GET | `/api/sessions/{session_id}/jobs` | `list_jobs` | `src/bookfriend/local/server.py:1122` |
| POST | `/api/sessions/{session_id}/jobs/{job_id}/kill` | `kill_job` | `src/bookfriend/local/server.py:1127` |
| DELETE | `/api/sessions/{session_id}` | `delete_session` | `src/bookfriend/local/server.py:1136` |
| GET | `/api/sessions/{session_id}/events` | `session_events` | `src/bookfriend/local/server.py:1148` |
| GET | `/` | `index` | `src/bookfriend/local/server.py:1235` |
| GET | `/` | `index` | `src/bookfriend/local/server.py:1248` |
| POST | `/api/novel/import` | `import_novel` | `src/bookfriend/novel_app/http.py:56` |
| GET | `/api/novel/books` | `list_books` | `src/bookfriend/novel_app/http.py:83` |
| PATCH | `/api/novel/books/{book_id}` | `update_book` | `src/bookfriend/novel_app/http.py:95` |
| GET | `/api/novel/books/{book_id}/chapters` | `list_chapters` | `src/bookfriend/novel_app/http.py:126` |
| GET | `/api/novel/books/{book_id}/chapters/{seq}` | `read_chapter` | `src/bookfriend/novel_app/http.py:133` |
| GET | `/api/novel/rules` | `list_rules` | `src/bookfriend/novel_app/http.py:153` |
| DELETE | `/api/novel/rules/{rule_id}` | `delete_rule` | `src/bookfriend/novel_app/http.py:160` |
| DELETE | `/api/novel/books/{book_id}` | `delete_book` | `src/bookfriend/novel_app/http.py:167` |
| GET | `/status` | `memory_status` | `src/bookfriend/novel_app/memory/http.py:159` |
| GET | `/pages` | `memory_pages` | `src/bookfriend/novel_app/memory/http.py:178` |
| GET | `/pages/{page_id}` | `memory_page_detail` | `src/bookfriend/novel_app/memory/http.py:218` |
| POST | `/extract` | `memory_extract` | `src/bookfriend/novel_app/memory/http.py:239` |
| GET | `/profile` | `memory_profile` | `src/bookfriend/novel_app/memory/http.py:260` |
| GET | `/extract/jobs` | `memory_extract_jobs` | `src/bookfriend/novel_app/memory/http.py:270` |
| GET | `/book-prompts/{book_id}` | `memory_book_prompt` | `src/bookfriend/novel_app/memory/http.py:282` |
| POST | `/book-prompts/{book_id}/revert` | `memory_book_prompt_revert` | `src/bookfriend/novel_app/memory/http.py:292` |
| POST | `/review` | `memory_review` | `src/bookfriend/novel_app/memory/http.py:317` |

### 3.2 工具定义（29）

| 工具名 | 模块 | 位置 |
|---|---|---|
| `job_output` | `bookfriend.harness.jobs.controls` | `src/bookfriend/harness/jobs/controls.py:245` |
| `job_list` | `bookfriend.harness.jobs.controls` | `src/bookfriend/harness/jobs/controls.py:273` |
| `job_kill` | `bookfriend.harness.jobs.controls` | `src/bookfriend/harness/jobs/controls.py:343` |
| `send_message` | `bookfriend.harness.subagent.control` | `src/bookfriend/harness/subagent/control.py:236` |
| `interrupt_agent` | `bookfriend.harness.subagent.control` | `src/bookfriend/harness/subagent/control.py:285` |
| `list_agents` | `bookfriend.harness.subagent.control` | `src/bookfriend/harness/subagent/control.py:359` |
| `wait_agent` | `bookfriend.harness.subagent.control` | `src/bookfriend/harness/subagent/control.py:426` |
| `list_books` | `bookfriend.novel_app.domain` | `src/bookfriend/novel_app/domain.py:372` |
| `list_chapters` | `bookfriend.novel_app.domain` | `src/bookfriend/novel_app/domain.py:450` |
| `read_chapter` | `bookfriend.novel_app.domain` | `src/bookfriend/novel_app/domain.py:527` |
| `search_text` | `bookfriend.novel_app.domain` | `src/bookfriend/novel_app/domain.py:711` |
| `read_wiki_page` | `bookfriend.novel_app.memory.tools` | `src/bookfriend/novel_app/memory/tools.py:281` |
| `save_memory` | `bookfriend.novel_app.memory.tools` | `src/bookfriend/novel_app/memory/tools.py:437` |
| `search_conversation` | `bookfriend.novel_app.memory.tools` | `src/bookfriend/novel_app/memory/tools.py:674` |
| `search_wiki` | `bookfriend.novel_app.memory.tools` | `src/bookfriend/novel_app/memory/tools.py:875` |
| `search_memory_points` | `bookfriend.novel_app.memory.tools` | `src/bookfriend/novel_app/memory/tools.py:1091` |
| `list_memory_pages` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:554` |
| `read_memory_page` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:666` |
| `update_memory_page` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:924` |
| `merge_memory_pages` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:1195` |
| `retire_memory_page` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:1301` |
| `restore_memory_page` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:1346` |
| `revert_memory_page` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:1452` |
| `list_memory_points` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:1633` |
| `read_memory_point` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:1789` |
| `update_memory_point` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:1890` |
| `retire_memory_point` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:1960` |
| `restore_memory_point` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:2010` |
| `revert_memory_point` | `bookfriend.novel_app.memory_admin.tools` | `src/bookfriend/novel_app/memory_admin/tools.py:2112` |

### 3.3 事件来源常量（2）

- `CONTEXT_SOURCE_KINDS`（`bookfriend.harness.session.events`，`src/bookfriend/harness/session/events.py:176`）：`agent-instructions`、`compact-checkpoint`、`runtime-context`、`session-reference`、`system-prompt`、`time-context`
- `INTERNAL_USER_SOURCE_KINDS`（`bookfriend.harness.session.events`，`src/bookfriend/harness/session/events.py:187`）：`agent-instructions`、`agent-message`、`compact-checkpoint`、`runtime-context`、`session-reference`、`subagent-settled`、`system-prompt`、`time-context`、`tool-jobs`

## 4. 模块地图

每条为 `路径`（`name`，符号数）→ 索引内直接依赖的模块名；无 `→` 表示没有索引内依赖。完整字段见 `index.json`。

### 4.1 Python模块

#### `(root)`（6 模块）

- `src/bookfriend/__init__.py`（`bookfriend`，0 符号）
- `src/bookfriend/__main__.py`（`bookfriend.__main__`，1 符号）
- `src/bookfriend/backup.py`（`bookfriend.backup`，9 符号）
- `src/bookfriend/benchmark.py`（`bookfriend.benchmark`，8 符号） → `bookfriend.harness.session`, `bookfriend.local.config`, `bookfriend.local.runtime`, `bookfriend.novel.service`
- `src/bookfriend/composition.py`（`bookfriend.composition`，1 符号） → `bookfriend.local.config`, `bookfriend.local.server`, `bookfriend.novel_app.feature`
- `src/bookfriend/mcp_server.py`（`bookfriend.mcp_server`，14 符号） → `bookfriend`, `bookfriend.harness.tools`, `bookfriend.novel.service`, `bookfriend.novel_app.domain`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.lifecycle`, `bookfriend.novel_app.memory.read_service`, `bookfriend.novel_app.memory.retrieval`, `bookfriend.novel_app.memory.sqlite_repo`, `bookfriend.novel_app.memory.tools`, `bookfriend.novel_app.memory.wiki_search`, `bookfriend.novel_app.shared_contracts`

#### `harness`（99 模块）

- `src/bookfriend/harness/__init__.py`（`bookfriend.harness`，0 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.jsonl`, `bookfriend.harness.session.persistence`, `bookfriend.harness.session.repair`, `bookfriend.harness.session.session`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/agent/__init__.py`（`bookfriend.harness.agent`，0 符号） → `bookfriend.harness.agent.errors`, `bookfriend.harness.agent.inbox`, `bookfriend.harness.agent.loop`, `bookfriend.harness.agent.messages`, `bookfriend.harness.agent.prompt`, `bookfriend.harness.agent.stream`, `bookfriend.harness.agent.tool_step`, `bookfriend.harness.agent.types`
- `src/bookfriend/harness/agent/errors.py`（`bookfriend.harness.agent.errors`，11 符号） → `bookfriend.harness.agent.types`
- `src/bookfriend/harness/agent/inbox.py`（`bookfriend.harness.agent.inbox`，28 符号） → `bookfriend.harness.callbacks`, `bookfriend.harness.session.payloads`, `bookfriend.harness.session.session`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/agent/loop.py`（`bookfriend.harness.agent.loop`，74 符号） → `bookfriend.harness.agent.errors`, `bookfriend.harness.agent.inbox`, `bookfriend.harness.agent.messages`, `bookfriend.harness.agent.prompt`, `bookfriend.harness.agent.stream`, `bookfriend.harness.agent.tool_progress`, `bookfriend.harness.agent.tool_step`, `bookfriend.harness.agent.types`, `bookfriend.harness.callbacks`, `bookfriend.harness.compaction.types`, `bookfriend.harness.context.runtime`, `bookfriend.harness.llm.attempt_plan`, `bookfriend.harness.llm.attempts`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.circuit`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.fallback`, `bookfriend.harness.llm.retry`, `bookfriend.harness.llm.runtime`, `bookfriend.harness.llm.types`, `bookfriend.harness.meter.estimate`, `bookfriend.harness.session`, `bookfriend.harness.session.payloads`, `bookfriend.harness.standards`, `bookfriend.harness.tools`
- `src/bookfriend/harness/agent/messages.py`（`bookfriend.harness.agent.messages`，0 符号） → `bookfriend.harness.llm.messages`
- `src/bookfriend/harness/agent/prompt.py`（`bookfriend.harness.agent.prompt`，6 符号） → `bookfriend.harness.llm.types`, `bookfriend.harness.session.session`
- `src/bookfriend/harness/agent/stream.py`（`bookfriend.harness.agent.stream`，12 符号） → `bookfriend.harness.llm.assembler`, `bookfriend.harness.llm.stream`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/agent/tool_progress.py`（`bookfriend.harness.agent.tool_progress`，12 符号） → `bookfriend.harness.llm.types`, `bookfriend.harness.standards`
- `src/bookfriend/harness/agent/tool_step.py`（`bookfriend.harness.agent.tool_step`，6 符号） → `bookfriend.harness.llm.types`, `bookfriend.harness.tools.registry`, `bookfriend.harness.tools.types`
- `src/bookfriend/harness/agent/types.py`（`bookfriend.harness.agent.types`，11 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.fallback`, `bookfriend.harness.standards`
- `src/bookfriend/harness/callbacks.py`（`bookfriend.harness.callbacks`，2 符号）
- `src/bookfriend/harness/compaction/__init__.py`（`bookfriend.harness.compaction`，0 符号） → `bookfriend.harness.compaction.engine`, `bookfriend.harness.compaction.evidence`, `bookfriend.harness.compaction.pairing`, `bookfriend.harness.compaction.pruner`, `bookfriend.harness.compaction.region`, `bookfriend.harness.compaction.summarizer`, `bookfriend.harness.compaction.types`
- `src/bookfriend/harness/compaction/engine.py`（`bookfriend.harness.compaction.engine`，9 符号） → `bookfriend.harness.compaction.pairing`, `bookfriend.harness.compaction.pruner`, `bookfriend.harness.compaction.region`, `bookfriend.harness.compaction.types`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.meter.meter`, `bookfriend.harness.session.session`, `bookfriend.harness.standards`
- `src/bookfriend/harness/compaction/evidence.py`（`bookfriend.harness.compaction.evidence`，14 符号） → `bookfriend.harness.compaction.pairing`, `bookfriend.harness.session.events`, `bookfriend.harness.standards`
- `src/bookfriend/harness/compaction/pairing.py`（`bookfriend.harness.compaction.pairing`，9 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.session`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/compaction/pruner.py`（`bookfriend.harness.compaction.pruner`，7 符号） → `bookfriend.harness.compaction.pairing`, `bookfriend.harness.compaction.types`, `bookfriend.harness.meter.estimate`, `bookfriend.harness.session.payloads`, `bookfriend.harness.session.session`, `bookfriend.harness.session.types`, `bookfriend.harness.standards`, `bookfriend.harness.textfit`
- `src/bookfriend/harness/compaction/region.py`（`bookfriend.harness.compaction.region`，20 符号） → `bookfriend.harness.compaction.evidence`, `bookfriend.harness.compaction.pairing`, `bookfriend.harness.compaction.types`, `bookfriend.harness.meter.estimate`, `bookfriend.harness.session.events`, `bookfriend.harness.session.payloads`, `bookfriend.harness.session.session`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/compaction/summarizer.py`（`bookfriend.harness.compaction.summarizer`，11 符号） → `bookfriend.harness.compaction.types`, `bookfriend.harness.llm.attempt_plan`, `bookfriend.harness.llm.attempts`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.circuit`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.fallback`, `bookfriend.harness.llm.messages`, `bookfriend.harness.llm.retry`, `bookfriend.harness.llm.runtime`, `bookfriend.harness.llm.types`, `bookfriend.harness.meter.estimate`, `bookfriend.harness.standards`
- `src/bookfriend/harness/compaction/types.py`（`bookfriend.harness.compaction.types`，16 符号） → `bookfriend.harness.standards`
- `src/bookfriend/harness/context/__init__.py`（`bookfriend.harness.context`，0 符号） → `bookfriend.harness.context.admission`, `bookfriend.harness.context.runtime`, `bookfriend.harness.context.system_prompt`
- `src/bookfriend/harness/context/admission.py`（`bookfriend.harness.context.admission`，8 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.payloads`, `bookfriend.harness.session.session`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/context/runtime.py`（`bookfriend.harness.context.runtime`，12 符号） → `bookfriend.harness.session.session`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/context/system_prompt.py`（`bookfriend.harness.context.system_prompt`，14 符号） → `bookfriend.harness.agent.prompt`, `bookfriend.harness.context.admission`, `bookfriend.harness.llm.types`, `bookfriend.harness.session.session`
- `src/bookfriend/harness/domain/__init__.py`（`bookfriend.harness.domain`，0 符号） → `bookfriend.harness.domain.registry`, `bookfriend.harness.domain.types`, `bookfriend.harness.tools.errors`
- `src/bookfriend/harness/domain/registry.py`（`bookfriend.harness.domain.registry`，15 符号） → `bookfriend.harness.context.system_prompt`, `bookfriend.harness.domain.types`, `bookfriend.harness.tools.errors`, `bookfriend.harness.tools.registry`, `bookfriend.harness.tools.types`
- `src/bookfriend/harness/domain/types.py`（`bookfriend.harness.domain.types`，9 符号） → `bookfriend.harness.context.system_prompt`, `bookfriend.harness.tools.types`
- `src/bookfriend/harness/jobs/__init__.py`（`bookfriend.harness.jobs`，0 符号） → `bookfriend.harness.jobs.controls`, `bookfriend.harness.jobs.notify`, `bookfriend.harness.jobs.registry`, `bookfriend.harness.jobs.types`
- `src/bookfriend/harness/jobs/controls.py`（`bookfriend.harness.jobs.controls`，12 符号） → `bookfriend.harness.jobs.notify`, `bookfriend.harness.jobs.registry`, `bookfriend.harness.jobs.types`, `bookfriend.harness.llm.types`, `bookfriend.harness.tools`, `bookfriend.harness.tools.errors`
- `src/bookfriend/harness/jobs/notify.py`（`bookfriend.harness.jobs.notify`，25 符号） → `bookfriend.harness.jobs.registry`, `bookfriend.harness.jobs.types`
- `src/bookfriend/harness/jobs/pump.py`（`bookfriend.harness.jobs.pump`，9 符号） → `bookfriend.harness.jobs.types`
- `src/bookfriend/harness/jobs/registry.py`（`bookfriend.harness.jobs.registry`，40 符号） → `bookfriend.harness.jobs.pump`, `bookfriend.harness.jobs.ring`, `bookfriend.harness.jobs.types`, `bookfriend.harness.session`, `bookfriend.harness.session.payloads`
- `src/bookfriend/harness/jobs/ring.py`（`bookfriend.harness.jobs.ring`，9 符号） → `bookfriend.harness.jobs.types`
- `src/bookfriend/harness/jobs/types.py`（`bookfriend.harness.jobs.types`，14 符号）
- `src/bookfriend/harness/llm/__init__.py`（`bookfriend.harness.llm`，0 符号） → `bookfriend.harness.llm.adapter`, `bookfriend.harness.llm.adapters.anthropic_messages`, `bookfriend.harness.llm.assembler`, `bookfriend.harness.llm.attempts`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.circuit`, `bookfriend.harness.llm.config`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.fallback`, `bookfriend.harness.llm.protocols`, `bookfriend.harness.llm.retry`, `bookfriend.harness.llm.runtime`, `bookfriend.harness.llm.stream`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/adapter.py`（`bookfriend.harness.llm.adapter`，8 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/adapters/__init__.py`（`bookfriend.harness.llm.adapters`，0 符号） → `bookfriend.harness.llm.adapters.anthropic_messages`, `bookfriend.harness.llm.adapters.openai_chat`, `bookfriend.harness.llm.adapters.openai_responses`
- `src/bookfriend/harness/llm/adapters/anthropic_messages.py`（`bookfriend.harness.llm.adapters.anthropic_messages`，18 符号） → `bookfriend.harness.llm.adapter`, `bookfriend.harness.llm.adapters.common`, `bookfriend.harness.llm.adapters.http_stream`, `bookfriend.harness.llm.adapters.messages_serialize`, `bookfriend.harness.llm.adapters.messages_translate`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.config`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.retry`, `bookfriend.harness.llm.transport`, `bookfriend.harness.llm.types`, `bookfriend.harness.standards`
- `src/bookfriend/harness/llm/adapters/common.py`（`bookfriend.harness.llm.adapters.common`，14 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.config`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.sse`, `bookfriend.harness.llm.transport`, `bookfriend.harness.llm.types`, `bookfriend.harness.standards`
- `src/bookfriend/harness/llm/adapters/finish.py`（`bookfriend.harness.llm.adapters.finish`，4 符号） → `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/adapters/http_stream.py`（`bookfriend.harness.llm.adapters.http_stream`，2 符号） → `bookfriend.harness.llm.adapters.common`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.sse`, `bookfriend.harness.llm.transport`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/adapters/messages_replay.py`（`bookfriend.harness.llm.adapters.messages_replay`，6 符号） → `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/adapters/messages_serialize.py`（`bookfriend.harness.llm.adapters.messages_serialize`，6 符号） → `bookfriend.harness.llm.adapters.messages_replay`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/adapters/messages_translate.py`（`bookfriend.harness.llm.adapters.messages_translate`，15 符号） → `bookfriend.harness.llm.adapters.common`, `bookfriend.harness.llm.adapters.finish`, `bookfriend.harness.llm.adapters.messages_replay`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.sse`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/adapters/openai_chat.py`（`bookfriend.harness.llm.adapters.openai_chat`，18 符号） → `bookfriend.harness.llm.adapter`, `bookfriend.harness.llm.adapters.common`, `bookfriend.harness.llm.adapters.finish`, `bookfriend.harness.llm.adapters.http_stream`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.config`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.protocols`, `bookfriend.harness.llm.sse`, `bookfriend.harness.llm.transport`, `bookfriend.harness.llm.types`, `bookfriend.harness.llm.usage`
- `src/bookfriend/harness/llm/adapters/openai_responses.py`（`bookfriend.harness.llm.adapters.openai_responses`，22 符号） → `bookfriend.harness.llm.adapter`, `bookfriend.harness.llm.adapters.common`, `bookfriend.harness.llm.adapters.finish`, `bookfriend.harness.llm.adapters.http_stream`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.config`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.sse`, `bookfriend.harness.llm.transport`, `bookfriend.harness.llm.types`, `bookfriend.harness.llm.usage`
- `src/bookfriend/harness/llm/assembler.py`（`bookfriend.harness.llm.assembler`，15 符号） → `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/attempt_plan.py`（`bookfriend.harness.llm.attempt_plan`，6 符号） → `bookfriend.harness.llm.attempts`, `bookfriend.harness.llm.budget`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/attempts.py`（`bookfriend.harness.llm.attempts`，18 符号） → `bookfriend.harness.llm.assembler`, `bookfriend.harness.llm.stream`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/budget.py`（`bookfriend.harness.llm.budget`，5 符号）
- `src/bookfriend/harness/llm/cancel.py`（`bookfriend.harness.llm.cancel`，19 符号） → `bookfriend.harness.callbacks`, `bookfriend.harness.llm.errors`
- `src/bookfriend/harness/llm/circuit.py`（`bookfriend.harness.llm.circuit`，18 符号） → `bookfriend.harness.llm.errors`, `bookfriend.harness.standards`
- `src/bookfriend/harness/llm/config.py`（`bookfriend.harness.llm.config`，6 符号） → `bookfriend.harness.llm.types`, `bookfriend.harness.session.types`, `bookfriend.harness.standards`
- `src/bookfriend/harness/llm/errors.py`（`bookfriend.harness.llm.errors`，10 符号） → `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/fallback.py`（`bookfriend.harness.llm.fallback`，9 符号） → `bookfriend.harness.llm.attempts`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.circuit`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.retry`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/messages.py`（`bookfriend.harness.llm.messages`，5 符号） → `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/protocols.py`（`bookfriend.harness.llm.protocols`，4 符号）
- `src/bookfriend/harness/llm/retry.py`（`bookfriend.harness.llm.retry`，16 符号） → `bookfriend.harness.llm.attempts`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.types`, `bookfriend.harness.standards`
- `src/bookfriend/harness/llm/runtime.py`（`bookfriend.harness.llm.runtime`，24 符号） → `bookfriend.harness.llm.adapter`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.retry`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/sse.py`（`bookfriend.harness.llm.sse`，2 符号） → `bookfriend.harness.llm.errors`, `bookfriend.harness.standards`
- `src/bookfriend/harness/llm/stream.py`（`bookfriend.harness.llm.stream`，28 符号） → `bookfriend.harness.llm.assembler`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/llm/transport.py`（`bookfriend.harness.llm.transport`，23 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.standards`
- `src/bookfriend/harness/llm/types.py`（`bookfriend.harness.llm.types`，89 符号） → `bookfriend.harness.session.types`
- `src/bookfriend/harness/llm/usage.py`（`bookfriend.harness.llm.usage`，6 符号） → `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.types`
- `src/bookfriend/harness/meter/__init__.py`（`bookfriend.harness.meter`，0 符号） → `bookfriend.harness.meter.estimate`, `bookfriend.harness.meter.meter`, `bookfriend.harness.meter.surface_fold`
- `src/bookfriend/harness/meter/estimate.py`（`bookfriend.harness.meter.estimate`，6 符号） → `bookfriend.harness.standards`
- `src/bookfriend/harness/meter/meter.py`（`bookfriend.harness.meter.meter`，6 符号） → `bookfriend.harness.meter.estimate`, `bookfriend.harness.meter.surface_fold`, `bookfriend.harness.session.session`
- `src/bookfriend/harness/meter/surface_fold.py`（`bookfriend.harness.meter.surface_fold`，7 符号） → `bookfriend.harness.meter.estimate`, `bookfriend.harness.session.events`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/session/__init__.py`（`bookfriend.harness.session`，0 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.jsonl`, `bookfriend.harness.session.persistence`, `bookfriend.harness.session.repair`, `bookfriend.harness.session.session`, `bookfriend.harness.session.surface`, `bookfriend.harness.session.types`, `bookfriend.harness.session.views`
- `src/bookfriend/harness/session/events.py`（`bookfriend.harness.session.events`，60 符号） → `bookfriend.harness.session.types`, `bookfriend.harness.standards`
- `src/bookfriend/harness/session/jsonl.py`（`bookfriend.harness.session.jsonl`，44 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.persistence`, `bookfriend.harness.session.repair`, `bookfriend.harness.session.session`, `bookfriend.harness.session.types`, `bookfriend.harness.standards`
- `src/bookfriend/harness/session/payloads.py`（`bookfriend.harness.session.payloads`，31 符号）
- `src/bookfriend/harness/session/persistence.py`（`bookfriend.harness.session.persistence`，18 符号） → `bookfriend.harness.session.session`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/session/read_model.py`（`bookfriend.harness.session.read_model`，25 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.types`, `bookfriend.harness.session.views`
- `src/bookfriend/harness/session/repair.py`（`bookfriend.harness.session.repair`，9 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.payloads`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/session/session.py`（`bookfriend.harness.session.session`，38 符号） → `bookfriend.harness.callbacks`, `bookfriend.harness.session.events`, `bookfriend.harness.session.surface`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/session/surface.py`（`bookfriend.harness.session.surface`，7 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.types`
- `src/bookfriend/harness/session/titles.py`（`bookfriend.harness.session.titles`，2 符号） → `bookfriend.harness.session.events`, `bookfriend.harness.session.types`, `bookfriend.harness.standards`
- `src/bookfriend/harness/session/types.py`（`bookfriend.harness.session.types`，30 符号）
- `src/bookfriend/harness/session/views.py`（`bookfriend.harness.session.views`，7 符号） → `bookfriend.harness.session.types`
- `src/bookfriend/harness/standards.py`（`bookfriend.harness.standards`，7 符号）
- `src/bookfriend/harness/subagent/__init__.py`（`bookfriend.harness.subagent`，0 符号） → `bookfriend.harness.subagent.control`, `bookfriend.harness.subagent.errors`, `bookfriend.harness.subagent.names`, `bookfriend.harness.subagent.runtime`, `bookfriend.harness.subagent.types`
- `src/bookfriend/harness/subagent/control.py`（`bookfriend.harness.subagent.control`，10 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.types`, `bookfriend.harness.subagent.errors`, `bookfriend.harness.subagent.names`, `bookfriend.harness.subagent.runtime`, `bookfriend.harness.subagent.types`, `bookfriend.harness.tools`
- `src/bookfriend/harness/subagent/errors.py`（`bookfriend.harness.subagent.errors`，3 符号）
- `src/bookfriend/harness/subagent/names.py`（`bookfriend.harness.subagent.names`，5 符号） → `bookfriend.harness.subagent.errors`
- `src/bookfriend/harness/subagent/runtime.py`（`bookfriend.harness.subagent.runtime`，78 符号） → `bookfriend.harness.agent.loop`, `bookfriend.harness.agent.types`, `bookfriend.harness.callbacks`, `bookfriend.harness.llm.fallback`, `bookfriend.harness.llm.types`, `bookfriend.harness.session`, `bookfriend.harness.session.payloads`, `bookfriend.harness.session.types`, `bookfriend.harness.standards`, `bookfriend.harness.subagent.errors`, `bookfriend.harness.subagent.names`, `bookfriend.harness.subagent.types`, `bookfriend.harness.tools`
- `src/bookfriend/harness/subagent/types.py`（`bookfriend.harness.subagent.types`，11 符号） → `bookfriend.harness.agent.types`, `bookfriend.harness.session.payloads`
- `src/bookfriend/harness/textfit.py`（`bookfriend.harness.textfit`，3 符号） → `bookfriend.harness.meter.estimate`
- `src/bookfriend/harness/tools/__init__.py`（`bookfriend.harness.tools`，0 符号） → `bookfriend.harness.tools.approval`, `bookfriend.harness.tools.artifacts`, `bookfriend.harness.tools.batch`, `bookfriend.harness.tools.errors`, `bookfriend.harness.tools.output`, `bookfriend.harness.tools.pipeline`, `bookfriend.harness.tools.presentation`, `bookfriend.harness.tools.registry`, `bookfriend.harness.tools.schema`, `bookfriend.harness.tools.types`
- `src/bookfriend/harness/tools/approval.py`（`bookfriend.harness.tools.approval`，10 符号） → `bookfriend.harness.llm.cancel`
- `src/bookfriend/harness/tools/artifacts.py`（`bookfriend.harness.tools.artifacts`，12 符号） → `bookfriend.harness.standards`
- `src/bookfriend/harness/tools/batch.py`（`bookfriend.harness.tools.batch`，6 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.types`, `bookfriend.harness.standards`, `bookfriend.harness.tools.pipeline`, `bookfriend.harness.tools.types`
- `src/bookfriend/harness/tools/errors.py`（`bookfriend.harness.tools.errors`，12 符号）
- `src/bookfriend/harness/tools/output.py`（`bookfriend.harness.tools.output`，5 符号） → `bookfriend.harness.meter.estimate`, `bookfriend.harness.standards`, `bookfriend.harness.textfit`, `bookfriend.harness.tools.artifacts`
- `src/bookfriend/harness/tools/pipeline.py`（`bookfriend.harness.tools.pipeline`，37 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.types`, `bookfriend.harness.standards`, `bookfriend.harness.tools.approval`, `bookfriend.harness.tools.errors`, `bookfriend.harness.tools.output`, `bookfriend.harness.tools.presentation`, `bookfriend.harness.tools.registry`, `bookfriend.harness.tools.schema`, `bookfriend.harness.tools.types`
- `src/bookfriend/harness/tools/presentation.py`（`bookfriend.harness.tools.presentation`，23 符号） → `bookfriend.harness.llm.types`
- `src/bookfriend/harness/tools/registry.py`（`bookfriend.harness.tools.registry`，8 符号） → `bookfriend.harness.llm.types`, `bookfriend.harness.tools.errors`, `bookfriend.harness.tools.types`
- `src/bookfriend/harness/tools/schema.py`（`bookfriend.harness.tools.schema`，18 符号） → `bookfriend.harness.tools.errors`
- `src/bookfriend/harness/tools/types.py`（`bookfriend.harness.tools.types`，22 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.types`, `bookfriend.harness.tools.errors`, `bookfriend.harness.tools.presentation`, `bookfriend.harness.tools.schema`

#### `local`（18 模块）

- `src/bookfriend/local/__init__.py`（`bookfriend.local`，0 符号） → `bookfriend.local.config`, `bookfriend.local.runtime`
- `src/bookfriend/local/approval.py`（`bookfriend.local.approval`，11 符号） → `bookfriend.harness.llm.cancel`, `bookfriend.harness.session`, `bookfriend.harness.tools.approval`
- `src/bookfriend/local/cloud.py`（`bookfriend.local.cloud`，114 符号） → `bookfriend.local.errors`
- `src/bookfriend/local/config.py`（`bookfriend.local.config`，36 符号） → `bookfriend.harness.jobs`, `bookfriend.harness.llm.protocols`, `bookfriend.harness.standards`, `bookfriend.local.instructions`
- `src/bookfriend/local/errors.py`（`bookfriend.local.errors`，25 符号）
- `src/bookfriend/local/features.py`（`bookfriend.local.features`，8 符号） → `bookfriend.harness.domain`, `bookfriend.harness.session.types`
- `src/bookfriend/local/instructions.py`（`bookfriend.local.instructions`，4 符号）
- `src/bookfriend/local/runtime.py`（`bookfriend.local.runtime`，43 符号） → `bookfriend.harness.agent`, `bookfriend.harness.agent.errors`, `bookfriend.harness.compaction`, `bookfriend.harness.context`, `bookfriend.harness.domain`, `bookfriend.harness.jobs`, `bookfriend.harness.llm`, `bookfriend.harness.llm.errors`, `bookfriend.harness.meter`, `bookfriend.harness.session`, `bookfriend.harness.session.events`, `bookfriend.harness.session.jsonl`, `bookfriend.harness.session.read_model`, `bookfriend.harness.session.titles`, `bookfriend.harness.session.types`, `bookfriend.harness.subagent`, `bookfriend.harness.tools`, `bookfriend.harness.tools.output`, `bookfriend.local.approval`, `bookfriend.local.cloud`, `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.features`, `bookfriend.local.runtime_events`, `bookfriend.local.runtime_index`, `bookfriend.local.runtime_routing`, `bookfriend.local.runtime_support`, `bookfriend.local.runtime_views`, `bookfriend.local.session_index`, `bookfriend.local.session_runtime`, `bookfriend.local.session_titles`, `bookfriend.local.sse`
- `src/bookfriend/local/runtime_events.py`（`bookfriend.local.runtime_events`，20 符号） → `bookfriend.harness.agent`, `bookfriend.harness.jobs`, `bookfriend.harness.session.read_model`, `bookfriend.harness.subagent`, `bookfriend.harness.tools`, `bookfriend.local.runtime_support`, `bookfriend.local.sse`
- `src/bookfriend/local/runtime_index.py`（`bookfriend.local.runtime_index`，10 符号） → `bookfriend.harness.session`, `bookfriend.harness.session.titles`, `bookfriend.harness.session.types`, `bookfriend.local.errors`, `bookfriend.local.runtime_support`, `bookfriend.local.session_index`
- `src/bookfriend/local/runtime_routing.py`（`bookfriend.local.runtime_routing`，28 符号） → `bookfriend.harness.llm`, `bookfriend.harness.llm.protocols`, `bookfriend.harness.session`, `bookfriend.local.cloud`, `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.features`, `bookfriend.local.runtime_support`, `bookfriend.local.session_runtime`
- `src/bookfriend/local/runtime_support.py`（`bookfriend.local.runtime_support`，25 符号） → `bookfriend.harness.agent`, `bookfriend.harness.compaction`, `bookfriend.harness.llm`, `bookfriend.harness.llm.adapters`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.protocols`, `bookfriend.harness.session`, `bookfriend.harness.standards`, `bookfriend.harness.tools`, `bookfriend.local.cloud`, `bookfriend.local.config`, `bookfriend.local.errors`
- `src/bookfriend/local/runtime_views.py`（`bookfriend.local.runtime_views`，21 符号） → `bookfriend.harness.agent`, `bookfriend.harness.jobs`, `bookfriend.harness.meter`, `bookfriend.harness.session`, `bookfriend.harness.session.read_model`, `bookfriend.harness.session.titles`, `bookfriend.harness.session.types`, `bookfriend.harness.session.views`, `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.runtime_support`, `bookfriend.local.session_runtime`
- `src/bookfriend/local/server.py`（`bookfriend.local.server`，48 符号） → `bookfriend.harness.domain`, `bookfriend.harness.session.types`, `bookfriend.local.cloud`, `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.features`, `bookfriend.local.runtime`
- `src/bookfriend/local/session_index.py`（`bookfriend.local.session_index`，8 符号） → `bookfriend.harness.standards`
- `src/bookfriend/local/session_runtime.py`（`bookfriend.local.session_runtime`，25 符号） → `bookfriend.harness.session.types`
- `src/bookfriend/local/session_titles.py`（`bookfriend.local.session_titles`，7 符号）
- `src/bookfriend/local/sse.py`（`bookfriend.local.sse`，8 符号）

#### `novel`（10 模块）

- `src/bookfriend/novel/__init__.py`（`bookfriend.novel`，0 符号） → `bookfriend.novel.errors`, `bookfriend.novel.learning`, `bookfriend.novel.rules`, `bookfriend.novel.search`, `bookfriend.novel.service`, `bookfriend.novel.store`
- `src/bookfriend/novel/__main__.py`（`bookfriend.novel.__main__`，0 符号） → `bookfriend.novel.cli`
- `src/bookfriend/novel/cache.py`（`bookfriend.novel.cache`，11 符号）
- `src/bookfriend/novel/cli.py`（`bookfriend.novel.cli`，18 符号） → `bookfriend.novel.errors`, `bookfriend.novel.learning`, `bookfriend.novel.store`
- `src/bookfriend/novel/errors.py`（`bookfriend.novel.errors`，3 符号）
- `src/bookfriend/novel/learning.py`（`bookfriend.novel.learning`，22 符号） → `bookfriend.novel.errors`, `bookfriend.novel.rules`
- `src/bookfriend/novel/rules.py`（`bookfriend.novel.rules`，23 符号）
- `src/bookfriend/novel/search.py`（`bookfriend.novel.search`，5 符号） → `bookfriend.novel`, `bookfriend.novel.cache`, `bookfriend.novel.errors`, `bookfriend.novel.store`
- `src/bookfriend/novel/service.py`（`bookfriend.novel.service`，14 符号） → `bookfriend.novel`, `bookfriend.novel.cache`, `bookfriend.novel.search`, `bookfriend.novel.store`
- `src/bookfriend/novel/store.py`（`bookfriend.novel.store`，80 符号） → `bookfriend.novel.errors`, `bookfriend.novel.learning`, `bookfriend.novel.rules`

#### `novel_app`（39 模块）

- `src/bookfriend/novel_app/__init__.py`（`bookfriend.novel_app`，2 符号）
- `src/bookfriend/novel_app/acceptance.py`（`bookfriend.novel_app.acceptance`，13 符号） → `bookfriend.local.config`, `bookfriend.local.runtime`, `bookfriend.local.server`, `bookfriend.novel_app.feature`
- `src/bookfriend/novel_app/domain.py`（`bookfriend.novel_app.domain`，20 符号） → `bookfriend.harness.context`, `bookfriend.harness.domain`, `bookfriend.harness.llm`, `bookfriend.harness.tools`, `bookfriend.novel.errors`, `bookfriend.novel.search`, `bookfriend.novel.service`, `bookfriend.novel.store`, `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/errors.py`（`bookfriend.novel_app.errors`，2 符号） → `bookfriend.novel.errors`
- `src/bookfriend/novel_app/eval.py`（`bookfriend.novel_app.eval`，51 符号） → `bookfriend.local.config`, `bookfriend.local.runtime`, `bookfriend.novel.errors`, `bookfriend.novel.service`, `bookfriend.novel.store`, `bookfriend.novel_app.feature`
- `src/bookfriend/novel_app/feature.py`（`bookfriend.novel_app.feature`，2 符号） → `bookfriend.local.config`, `bookfriend.local.features`, `bookfriend.novel.service`, `bookfriend.novel_app.domain`, `bookfriend.novel_app.http`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory_admin`, `bookfriend.novel_app.policy`
- `src/bookfriend/novel_app/http.py`（`bookfriend.novel_app.http`，6 符号） → `bookfriend.novel.errors`, `bookfriend.novel.service`, `bookfriend.novel_app.errors`
- `src/bookfriend/novel_app/memory/__init__.py`（`bookfriend.novel_app.memory`，2 符号）
- `src/bookfriend/novel_app/memory/config.py`（`bookfriend.novel_app.memory.config`，7 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/constants.py`（`bookfriend.novel_app.memory.constants`，0 符号）
- `src/bookfriend/novel_app/memory/context.py`（`bookfriend.novel_app.memory.context`，6 符号） → `bookfriend.harness.context`, `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/memory/db.py`（`bookfriend.novel_app.memory.db`，9 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/extractor.py`（`bookfriend.novel_app.memory.extractor`，25 符号） → `bookfriend.harness.llm.attempt_plan`, `bookfriend.harness.llm.attempts`, `bookfriend.harness.llm.cancel`, `bookfriend.harness.llm.circuit`, `bookfriend.harness.llm.errors`, `bookfriend.harness.llm.fallback`, `bookfriend.harness.llm.retry`, `bookfriend.harness.llm.types`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.prompts`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.validation`
- `src/bookfriend/novel_app/memory/facade.py`（`bookfriend.novel_app.memory.facade`，48 符号） → `bookfriend.local.errors`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.ingest`, `bookfriend.novel_app.memory.read_service`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.retrieval`, `bookfriend.novel_app.memory.review`, `bookfriend.novel_app.memory.wiki_store`, `bookfriend.novel_app.memory.worker`, `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/memory/http.py`（`bookfriend.novel_app.memory.http`，11 符号） → `bookfriend.local.errors`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/ingest.py`（`bookfriend.novel_app.memory.ingest`，20 符号） → `bookfriend.harness.session.events`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/memory/lifecycle.py`（`bookfriend.novel_app.memory.lifecycle`，12 符号） → `bookfriend.harness.domain`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.facade`, `bookfriend.novel_app.memory.ingest`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.retrieval`, `bookfriend.novel_app.memory.review`, `bookfriend.novel_app.memory.sqlite_repo`, `bookfriend.novel_app.memory.wiki_search`, `bookfriend.novel_app.memory.wiki_store`, `bookfriend.novel_app.memory.worker`, `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/memory/point_search.py`（`bookfriend.novel_app.memory.point_search`，6 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/prompts.py`（`bookfriend.novel_app.memory.prompts`，15 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/read_service.py`（`bookfriend.novel_app.memory.read_service`，8 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.point_search`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.retrieval`, `bookfriend.novel_app.memory.wiki_search`
- `src/bookfriend/novel_app/memory/repo.py`（`bookfriend.novel_app.memory.repo`，86 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/memory/retrieval.py`（`bookfriend.novel_app.memory.retrieval`，6 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/review.py`（`bookfriend.novel_app.memory.review`，12 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/sqlite_repo.py`（`bookfriend.novel_app.memory.sqlite_repo`，101 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/tools.py`（`bookfriend.novel_app.memory.tools`，22 符号） → `bookfriend.harness.llm`, `bookfriend.harness.tools`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.tool_support`
- `src/bookfriend/novel_app/memory/validation.py`（`bookfriend.novel_app.memory.validation`，18 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/wiki_search.py`（`bookfriend.novel_app.memory.wiki_search`，6 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/wiki_store.py`（`bookfriend.novel_app.memory.wiki_store`，9 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory/worker.py`（`bookfriend.novel_app.memory.worker`，23 符号） → `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.repo`
- `src/bookfriend/novel_app/memory_admin/__init__.py`（`bookfriend.novel_app.memory_admin`，2 符号）
- `src/bookfriend/novel_app/memory_admin/assembly.py`（`bookfriend.novel_app.memory_admin.assembly`，1 符号） → `bookfriend.harness.domain`, `bookfriend.novel_app.memory_admin.constants`, `bookfriend.novel_app.memory_admin.context`, `bookfriend.novel_app.memory_admin.tools`
- `src/bookfriend/novel_app/memory_admin/constants.py`（`bookfriend.novel_app.memory_admin.constants`，0 符号） → `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/memory_admin/context.py`（`bookfriend.novel_app.memory_admin.context`，2 符号） → `bookfriend.harness.context`, `bookfriend.novel_app.memory_admin.constants`, `bookfriend.novel_app.memory_admin.prompts`, `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/memory_admin/ports.py`（`bookfriend.novel_app.memory_admin.ports`，15 符号）
- `src/bookfriend/novel_app/memory_admin/prompts.py`（`bookfriend.novel_app.memory_admin.prompts`，0 符号） → `bookfriend.novel_app.memory_admin.constants`
- `src/bookfriend/novel_app/memory_admin/tools.py`（`bookfriend.novel_app.memory_admin.tools`，48 符号） → `bookfriend.harness.llm`, `bookfriend.harness.tools`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.review`, `bookfriend.novel_app.memory_admin.constants`, `bookfriend.novel_app.memory_admin.ports`, `bookfriend.novel_app.shared_contracts`, `bookfriend.novel_app.tool_support`
- `src/bookfriend/novel_app/policy.py`（`bookfriend.novel_app.policy`，7 符号） → `bookfriend.harness.session.types`, `bookfriend.harness.tools`, `bookfriend.local.errors`, `bookfriend.novel.errors`, `bookfriend.novel.service`, `bookfriend.novel_app.shared_contracts`
- `src/bookfriend/novel_app/shared_contracts.py`（`bookfriend.novel_app.shared_contracts`，1 符号）
- `src/bookfriend/novel_app/tool_support.py`（`bookfriend.novel_app.tool_support`，3 符号） → `bookfriend.harness.tools`

### 4.2 前端模块

#### `(root)`（2 模块）

- `frontend/src/App.tsx`（`App`，2 符号） → `features/memoryAdmin/MemoryAdminApp`, `features/novel/NovelApp`
- `frontend/src/main.tsx`（`main`，2 符号） → `App`, `components/ErrorBoundary`, `components/ui/Toast`

#### `api`（4 模块）

- `frontend/src/api/client.ts`（`api/client`，13 符号） → `api/types`
- `frontend/src/api/cloud.ts`（`api/cloud`，2 符号） → `api/client`, `api/types`
- `frontend/src/api/novel.ts`（`api/novel`，34 符号） → `api/client`, `api/types`
- `frontend/src/api/types.ts`（`api/types`，87 符号）

#### `components`（21 模块）

- `frontend/src/components/ErrorBoundary.tsx`（`components/ErrorBoundary`，2 符号） → `components/ui/Button`
- `frontend/src/components/markdown/CitationContext.tsx`（`components/markdown/CitationContext`，4 符号） → `lib/citations`
- `frontend/src/components/markdown/CitationLink.tsx`（`components/markdown/CitationLink`，1 符号） → `components/markdown/CitationContext`, `lib/citations`
- `frontend/src/components/markdown/CodeBlock.tsx`（`components/markdown/CodeBlock`，1 符号） → `lib/clipboard`, `lib/cn`
- `frontend/src/components/markdown/Markdown.tsx`（`components/markdown/Markdown`，7 符号） → `components/markdown/CitationLink`, `components/markdown/CodeBlock`, `lib/citations`, `lib/cn`, `lib/markdown`
- `frontend/src/components/markdown/ReasoningBlock.tsx`（`components/markdown/ReasoningBlock`，1 符号） → `components/markdown/Markdown`, `lib/cn`
- `frontend/src/components/tool/ApprovalTray.tsx`（`components/tool/ApprovalTray`，2 符号） → `api/types`, `components/tool/SideEffectBadges`, `components/ui/Button`, `components/ui/Spinner`, `features/memoryAdmin/approvalPreview`, `lib/cn`, `lib/json`, `lib/labels`
- `frontend/src/components/tool/SideEffectBadges.tsx`（`components/tool/SideEffectBadges`，1 符号） → `api/types`, `lib/labels`, `lib/sessionState`
- `frontend/src/components/tool/ToolCard.tsx`（`components/tool/ToolCard`，14 符号） → `api/types`, `components/tool/SideEffectBadges`, `components/tool/ToolViews`, `components/ui/CopyButton`, `lib/cn`, `lib/json`, `lib/labels`, `lib/sessionState`, `lib/toolPresentation`
- `frontend/src/components/tool/ToolViews.tsx`（`components/tool/ToolViews`，45 符号） → `api/types`, `components/ui/CopyButton`, `lib/json`, `lib/messages`
- `frontend/src/components/ui/AlertDialog.tsx`（`components/ui/AlertDialog`，2 符号） → `components/ui/Button`, `lib/cn`
- `frontend/src/components/ui/Badge.tsx`（`components/ui/Badge`，3 符号） → `lib/cn`, `lib/sessionState`
- `frontend/src/components/ui/Button.tsx`（`components/ui/Button`，6 符号） → `lib/cn`
- `frontend/src/components/ui/CopyButton.tsx`（`components/ui/CopyButton`，1 符号） → `components/ui/Tooltip`, `lib/clipboard`, `lib/cn`
- `frontend/src/components/ui/Dialog.tsx`（`components/ui/Dialog`，5 符号） → `components/ui/IconButton`
- `frontend/src/components/ui/DropdownMenu.tsx`（`components/ui/DropdownMenu`，5 符号） → `lib/cn`
- `frontend/src/components/ui/IconButton.tsx`（`components/ui/IconButton`，2 符号） → `components/ui/Button`, `components/ui/Tooltip`
- `frontend/src/components/ui/Spinner.tsx`（`components/ui/Spinner`，1 符号） → `lib/cn`
- `frontend/src/components/ui/Tabs.tsx`（`components/ui/Tabs`，4 符号） → `lib/cn`
- `frontend/src/components/ui/Toast.tsx`（`components/ui/Toast`，9 符号） → `lib/cn`, `lib/constants`
- `frontend/src/components/ui/Tooltip.tsx`（`components/ui/Tooltip`，1 符号） → `lib/constants`

#### `features`（38 模块）

- `frontend/src/features/cloud/CloudPanel.tsx`（`features/cloud/CloudPanel`，9 符号） → `api/client`, `api/cloud`, `api/types`, `components/ui/Button`, `components/ui/Dialog`, `components/ui/Spinner`, `features/cloud/CloudTickets`, `lib/cloudLinks`, `lib/cn`, `lib/format`
- `frontend/src/features/cloud/CloudQuotaActions.tsx`（`features/cloud/CloudQuotaActions`，2 符号） → `api/cloud`, `lib/cloudLinks`, `lib/format`
- `frontend/src/features/cloud/CloudTickets.tsx`（`features/cloud/CloudTickets`，9 符号） → `api/client`, `api/cloud`, `api/types`, `components/ui/Button`
- `frontend/src/features/cloud/MessageCost.tsx`（`features/cloud/MessageCost`，1 符号） → `api/client`, `api/cloud`, `api/types`, `components/ui/CopyButton`, `features/cloud/CloudPanel`
- `frontend/src/features/memoryAdmin/MemoryAdminApp.tsx`（`features/memoryAdmin/MemoryAdminApp`，13 符号） → `api/client`, `api/novel`, `api/types`, `components/ui/Button`, `components/ui/IconButton`, `components/ui/Spinner`, `components/ui/Toast`, `features/memoryAdmin/memoryAdminConfig`, `features/thread/useThread`, `features/workspace/BootScreen`, `features/workspace/Workspace`, `hooks/useDraft`, `hooks/useTheme`, `lib/errorGuidance`, `lib/format`, `lib/storage`
- `frontend/src/features/memoryAdmin/approvalPreview.ts`（`features/memoryAdmin/approvalPreview`，12 符号） → `features/memoryAdmin/memoryAdminConfig`
- `frontend/src/features/memoryAdmin/memoryAdminConfig.ts`（`features/memoryAdmin/memoryAdminConfig`，19 符号）
- `frontend/src/features/novel/BookshelfPage.tsx`（`features/novel/BookshelfPage`，3 符号） → `api/novel`, `api/types`, `components/ui/AlertDialog`, `components/ui/Button`, `components/ui/DropdownMenu`, `components/ui/IconButton`, `components/ui/Spinner`, `components/ui/Toast`, `features/novel/NovelEditBookDialog`, `features/novel/NovelRulesDialog`, `features/novel/NovelUploadDialog`, `features/novel/novelUtils`, `features/sessions/SessionIssuesBanner`, `lib/format`
- `frontend/src/features/novel/NovelApp.tsx`（`features/novel/NovelApp`，16 符号） → `api/client`, `api/novel`, `api/types`, `components/ui/Toast`, `features/cloud/CloudPanel`, `features/novel/BookshelfPage`, `features/novel/NovelCitation`, `features/novel/novelConfig`, `features/novel/novelUtils`, `features/thread/useThread`, `features/workspace/BootScreen`, `features/workspace/Workspace`, `hooks/useDraft`, `hooks/useTheme`, `lib/errorGuidance`, `lib/sessionState`, `lib/storage`
- `frontend/src/features/novel/NovelCitation.tsx`（`features/novel/NovelCitation`，9 符号） → `api/novel`, `components/markdown/CitationContext`, `lib/citations`, `lib/cn`
- `frontend/src/features/novel/NovelEditBookDialog.tsx`（`features/novel/NovelEditBookDialog`，4 符号） → `api/novel`, `components/ui/Button`, `components/ui/Dialog`
- `frontend/src/features/novel/NovelRulesDialog.tsx`（`features/novel/NovelRulesDialog`，3 符号） → `api/novel`, `components/ui/Button`, `components/ui/Dialog`, `components/ui/Spinner`
- `frontend/src/features/novel/NovelUploadDialog.tsx`（`features/novel/NovelUploadDialog`，4 符号） → `api/novel`, `components/ui/Button`, `components/ui/Dialog`, `components/ui/Spinner`, `features/novel/novelUtils`, `features/novel/useNovelImport`
- `frontend/src/features/novel/novelConfig.ts`（`features/novel/novelConfig`，4 符号）
- `frontend/src/features/novel/novelUtils.ts`（`features/novel/novelUtils`，10 符号）
- `frontend/src/features/novel/useNovelImport.ts`（`features/novel/useNovelImport`，6 符号） → `api/novel`, `features/novel/novelUtils`
- `frontend/src/features/runtime/ContextUsage.tsx`（`features/runtime/ContextUsage`，9 符号） → `api/types`, `lib/cn`, `lib/format`
- `frontend/src/features/runtime/Inspector.tsx`（`features/runtime/Inspector`，13 符号） → `api/types`, `components/ui/AlertDialog`, `components/ui/Button`, `components/ui/CopyButton`, `components/ui/Dialog`, `components/ui/IconButton`, `components/ui/Spinner`, `components/ui/Tabs`, `features/thread/useThread`, `lib/cn`, `lib/format`, `lib/labels`, `lib/sessionState`
- `frontend/src/features/runtime/ModelSelect.tsx`（`features/runtime/ModelSelect`，4 符号） → `api/types`, `components/ui/Spinner`, `lib/cn`, `lib/format`
- `frontend/src/features/runtime/SubagentDialog.tsx`（`features/runtime/SubagentDialog`，2 符号） → `api/client`, `components/tool/ToolCard`, `components/ui/Badge`, `components/ui/Button`, `components/ui/Dialog`, `components/ui/IconButton`, `components/ui/Spinner`, `features/thread/InterruptedDraft`, `features/thread/MessageItem`, `lib/format`, `lib/labels`, `lib/threadView`
- `frontend/src/features/sessions/RenameSessionDialog.tsx`（`features/sessions/RenameSessionDialog`，3 符号） → `components/ui/Button`, `components/ui/Dialog`
- `frontend/src/features/sessions/SessionIssuesBanner.tsx`（`features/sessions/SessionIssuesBanner`，1 符号） → `api/types`, `lib/cn`
- `frontend/src/features/sessions/Sidebar.tsx`（`features/sessions/Sidebar`，7 符号） → `api/types`, `components/ui/Button`, `components/ui/Dialog`, `components/ui/DropdownMenu`, `components/ui/IconButton`, `components/ui/Spinner`, `features/sessions/RenameSessionDialog`, `lib/cn`, `lib/format`, `lib/sessionState`
- `frontend/src/features/sessions/Topbar.tsx`（`features/sessions/Topbar`，2 符号） → `api/types`, `components/ui/Button`, `components/ui/DropdownMenu`, `components/ui/IconButton`, `components/ui/Spinner`, `features/sessions/RenameSessionDialog`, `features/thread/useThread`, `lib/cn`, `lib/sessionState`
- `frontend/src/features/thread/Composer.tsx`（`features/thread/Composer`，2 符号） → `components/ui/Button`, `components/ui/Spinner`, `hooks/useMediaQuery`, `lib/constants`, `lib/sessionState`
- `frontend/src/features/thread/InterruptedDraft.tsx`（`features/thread/InterruptedDraft`，1 符号） → `api/types`, `components/markdown/Markdown`, `components/ui/CopyButton`, `lib/citations`, `lib/labels`
- `frontend/src/features/thread/MessageItem.tsx`（`features/thread/MessageItem`，5 符号） → `api/types`, `components/markdown/Markdown`, `components/markdown/ReasoningBlock`, `components/tool/ToolCard`, `components/ui/CopyButton`, `features/cloud/MessageCost`, `lib/citations`, `lib/cn`, `lib/messages`
- `frontend/src/features/thread/PendingInputsBar.tsx`（`features/thread/PendingInputsBar`，2 符号） → `api/types`, `components/ui/Button`, `components/ui/Spinner`, `lib/format`
- `frontend/src/features/thread/StreamingMessage.tsx`（`features/thread/StreamingMessage`，2 符号） → `components/markdown/Markdown`, `components/markdown/ReasoningBlock`, `features/thread/threadReducer`
- `frontend/src/features/thread/Thread.tsx`（`features/thread/Thread`，5 符号） → `api/types`, `components/tool/ToolCard`, `components/ui/Button`, `components/ui/Spinner`, `features/cloud/CloudQuotaActions`, `features/thread/InterruptedDraft`, `features/thread/MessageItem`, `features/thread/StreamingMessage`, `features/thread/Welcome`, `features/thread/useStickToBottom`, `features/thread/useThread`, `lib/cn`, `lib/constants`, `lib/errorGuidance`, `lib/sessionState`, `lib/threadView`
- `frontend/src/features/thread/Welcome.tsx`（`features/thread/Welcome`，3 符号） → `api/types`, `components/ui/Button`
- `frontend/src/features/thread/sessionExport.ts`（`features/thread/sessionExport`，11 符号） → `api/client`, `api/types`, `lib/citations`, `lib/messages`, `lib/threadView`, `lib/toolPresentation`
- `frontend/src/features/thread/stream.ts`（`features/thread/stream`，8 符号） → `api/types`
- `frontend/src/features/thread/threadReducer.ts`（`features/thread/threadReducer`，14 符号） → `api/client`, `api/types`
- `frontend/src/features/thread/useStickToBottom.ts`（`features/thread/useStickToBottom`，2 符号） → `lib/constants`
- `frontend/src/features/thread/useThread.ts`（`features/thread/useThread`，15 符号） → `api/client`, `api/types`, `components/ui/Toast`, `features/thread/stream`, `features/thread/threadReducer`, `lib/constants`, `lib/errorGuidance`
- `frontend/src/features/workspace/BootScreen.tsx`（`features/workspace/BootScreen`，2 符号） → `components/ui/Button`, `components/ui/Spinner`
- `frontend/src/features/workspace/Workspace.tsx`（`features/workspace/Workspace`，3 符号） → `api/client`, `api/types`, `components/tool/ApprovalTray`, `components/ui/AlertDialog`, `components/ui/Toast`, `features/runtime/ContextUsage`, `features/runtime/Inspector`, `features/runtime/ModelSelect`, `features/runtime/SubagentDialog`, `features/sessions/SessionIssuesBanner`, `features/sessions/Sidebar`, `features/sessions/Topbar`, `features/thread/Composer`, `features/thread/PendingInputsBar`, `features/thread/Thread`, `features/thread/sessionExport`, `features/thread/useThread`, `hooks/useMediaQuery`, `lib/citations`, `lib/clipboard`, `lib/constants`, `lib/download`, `lib/errorGuidance`, `lib/sessionState`, `lib/storage`

#### `hooks`（3 模块）

- `frontend/src/hooks/useDraft.ts`（`hooks/useDraft`，2 符号） → `lib/storage`
- `frontend/src/hooks/useMediaQuery.ts`（`hooks/useMediaQuery`，4 符号）
- `frontend/src/hooks/useTheme.ts`（`hooks/useTheme`，3 符号） → `lib/constants`, `lib/storage`

#### `lib`（16 模块）

- `frontend/src/lib/citations.ts`（`lib/citations`，24 符号）
- `frontend/src/lib/clipboard.ts`（`lib/clipboard`，1 符号）
- `frontend/src/lib/cloudLinks.ts`（`lib/cloudLinks`，2 符号）
- `frontend/src/lib/cn.ts`（`lib/cn`，1 符号）
- `frontend/src/lib/constants.ts`（`lib/constants`，11 符号）
- `frontend/src/lib/download.ts`（`lib/download`，1 符号）
- `frontend/src/lib/errorGuidance.ts`（`lib/errorGuidance`，5 符号） → `api/client`
- `frontend/src/lib/format.ts`（`lib/format`，13 符号） → `api/types`
- `frontend/src/lib/json.ts`（`lib/json`，1 符号）
- `frontend/src/lib/labels.ts`（`lib/labels`，10 符号） → `api/types`, `lib/sessionState`
- `frontend/src/lib/markdown.ts`（`lib/markdown`，5 符号）
- `frontend/src/lib/messages.ts`（`lib/messages`，11 符号） → `api/types`
- `frontend/src/lib/sessionState.ts`（`lib/sessionState`，37 符号） → `api/types`, `features/thread/useThread`
- `frontend/src/lib/storage.ts`（`lib/storage`，5 符号） → `lib/constants`
- `frontend/src/lib/threadView.ts`（`lib/threadView`，11 符号） → `api/types`, `lib/messages`
- `frontend/src/lib/toolPresentation.ts`（`lib/toolPresentation`，1 符号） → `api/types`

## 5. 测试概览

共 117 个测试文件、946 个用例/标题；映射仅来自测试文件直接导入的索引内模块（`index.testTargets`）与契约的 `tests` 锚点。

| 语言 | 类型 | 文件数 | 用例数 |
|---|---|---:|---:|
| python | acceptance | 27 | 475 |
| python | e2e | 1 | 0 |
| python | unit | 39 | 243 |
| typescript | e2e | 9 | 15 |
| typescript | unit | 41 | 213 |

| 测试文件 | 类型 | 用例数 | 直接导入的索引模块 |
|---|---|---:|---|
| `frontend/e2e/cloud.spec.ts` | typescript / e2e | 1 | — |
| `frontend/e2e/fixture_server.py` | python / e2e | 0 | `bookfriend.harness.domain`, `bookfriend.harness.llm`, `bookfriend.harness.tools`, `bookfriend.local.config`, `bookfriend.local.runtime`, `bookfriend.local.server`, `bookfriend.novel_app.feature`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.review`, `bookfriend.novel_app.memory.wiki_search` |
| `frontend/e2e/integrity.spec.ts` | typescript / e2e | 2 | — |
| `frontend/e2e/interaction.spec.ts` | typescript / e2e | 3 | — |
| `frontend/e2e/memory-admin.spec.ts` | typescript / e2e | 2 | — |
| `frontend/e2e/memory-tools.spec.ts` | typescript / e2e | 2 | — |
| `frontend/e2e/novel-reading.spec.ts` | typescript / e2e | 1 | — |
| `frontend/e2e/quality.spec.ts` | typescript / e2e | 1 | — |
| `frontend/e2e/shell.spec.ts` | typescript / e2e | 2 | — |
| `frontend/e2e/tool-progress.spec.ts` | typescript / e2e | 1 | — |
| `frontend/tests/api/client.test.ts` | typescript / unit | 4 | `api/client` |
| `frontend/tests/api/cloud.test.ts` | typescript / unit | 1 | `api/cloud` |
| `frontend/tests/api/novel.test.ts` | typescript / unit | 7 | `api/client`, `api/novel` |
| `frontend/tests/api/sessionList.test.ts` | typescript / unit | 3 | `api/client` |
| `frontend/tests/components/Markdown.test.tsx` | typescript / unit | 5 | `components/markdown/Markdown` |
| `frontend/tests/components/tool/ToolViews.test.tsx` | typescript / unit | 4 | `api/types`, `components/tool/ApprovalTray`, `components/tool/ToolCard`, `components/tool/ToolViews` |
| `frontend/tests/features/AppFlows.test.tsx` | typescript / unit | 13 | `api/client`, `api/types`, `lib/storage` |
| `frontend/tests/features/CloudPanel.test.tsx` | typescript / unit | 13 | `api/types`, `features/cloud/CloudPanel` |
| `frontend/tests/features/CloudQuotaActions.test.tsx` | typescript / unit | 2 | `api/types`, `features/cloud/CloudQuotaActions` |
| `frontend/tests/features/CloudTickets.test.tsx` | typescript / unit | 5 | `features/cloud/CloudTickets` |
| `frontend/tests/features/Composer.test.tsx` | typescript / unit | 3 | `features/thread/Composer` |
| `frontend/tests/features/ContextUsage.test.tsx` | typescript / unit | 3 | `features/runtime/ContextUsage` |
| `frontend/tests/features/DegradationVisibility.test.tsx` | typescript / unit | 8 | `api/client`, `api/types`, `components/ui/Toast`, `features/thread/Thread`, `features/thread/useThread` |
| `frontend/tests/features/Inspector.test.tsx` | typescript / unit | 4 | `api/client`, `features/runtime/Inspector`, `features/runtime/SubagentDialog` |
| `frontend/tests/features/MemoryAdminApp.test.tsx` | typescript / unit | 6 | `api/client`, `api/novel` |
| `frontend/tests/features/MemoryAdminApprovalPreview.test.tsx` | typescript / unit | 9 | `api/types`, `components/tool/ApprovalTray` |
| `frontend/tests/features/MemoryAdminToolLabels.test.tsx` | typescript / unit | 2 | `features/memoryAdmin/memoryAdminConfig`, `features/thread/StreamingMessage` |
| `frontend/tests/features/MessageCost.test.tsx` | typescript / unit | 3 | `features/cloud/MessageCost`, `features/thread/MessageItem` |
| `frontend/tests/features/ModelSelect.test.tsx` | typescript / unit | 4 | `api/types`, `features/runtime/ModelSelect` |
| `frontend/tests/features/NovelApp.test.tsx` | typescript / unit | 18 | `api/client`, `api/novel`, `api/types`, `components/ui/Toast`, `features/novel/NovelApp`, `lib/storage` |
| `frontend/tests/features/NovelCitation.test.tsx` | typescript / unit | 12 | `api/client`, `api/novel`, `components/markdown/Markdown`, `features/novel/NovelCitation`, `features/thread/MessageItem` |
| `frontend/tests/features/NovelImport.test.tsx` | typescript / unit | 7 | `api/novel`, `components/ui/Toast`, `features/novel/BookshelfPage`, `features/novel/useNovelImport` |
| `frontend/tests/features/NovelMemoryToolLabels.test.tsx` | typescript / unit | 2 | `features/novel/novelConfig`, `features/thread/StreamingMessage` |
| `frontend/tests/features/NovelUtils.test.ts` | typescript / unit | 3 | `features/novel/novelConfig`, `features/novel/novelUtils` |
| `frontend/tests/features/RenameAndBookEdit.test.tsx` | typescript / unit | 4 | `api/novel`, `features/novel/NovelEditBookDialog`, `features/sessions/Sidebar` |
| `frontend/tests/features/Sidebar.test.tsx` | typescript / unit | 3 | `features/sessions/Sidebar` |
| `frontend/tests/features/Thread.test.tsx` | typescript / unit | 9 | `api/client`, `features/thread/Thread`, `features/thread/threadReducer`, `features/thread/useThread` |
| `frontend/tests/features/ThreadConnection.test.tsx` | typescript / unit | 3 | `api/client` |
| `frontend/tests/features/ThreadPaging.test.tsx` | typescript / unit | 3 | `api/client`, `api/types` |
| `frontend/tests/features/ToolCard.test.tsx` | typescript / unit | 6 | `components/tool/ToolCard` |
| `frontend/tests/features/Topbar.test.tsx` | typescript / unit | 3 | `features/sessions/Topbar` |
| `frontend/tests/features/WorkspaceExport.test.tsx` | typescript / unit | 2 | `api/client`, `api/novel`, `api/types` |
| `frontend/tests/features/useStickToBottom.test.tsx` | typescript / unit | 2 | `features/thread/useStickToBottom` |
| `frontend/tests/lib/citations.test.ts` | typescript / unit | 8 | `lib/citations` |
| `frontend/tests/lib/errorGuidance.test.ts` | typescript / unit | 4 | `api/client`, `lib/errorGuidance` |
| `frontend/tests/lib/helpers.test.tsx` | typescript / unit | 6 | `components/tool/SideEffectBadges`, `lib/format`, `lib/labels`, `lib/messages`, `lib/threadView` |
| `frontend/tests/lib/sessionExport.test.ts` | typescript / unit | 5 | `api/types`, `features/thread/sessionExport` |
| `frontend/tests/lib/sessionState.test.ts` | typescript / unit | 4 | `features/thread/useThread`, `lib/sessionState` |
| `frontend/tests/lib/stream.test.ts` | typescript / unit | 3 | `features/thread/stream` |
| `frontend/tests/lib/threadPagingReducer.test.ts` | typescript / unit | 3 | `api/types`, `features/thread/threadReducer` |
| `frontend/tests/lib/threadReducer.test.ts` | typescript / unit | 4 | `api/types`, `features/thread/threadReducer`, `lib/sessionState` |
| `tests/acceptance/test_backup_restore_contracts.py` | python / acceptance | 3 | `bookfriend.backup` |
| `tests/acceptance/test_cross_process_lock_contracts.py` | python / acceptance | 4 | — |
| `tests/acceptance/test_eval_case_contracts.py` | python / acceptance | 7 | `bookfriend.harness.llm`, `bookfriend.novel_app.eval` |
| `tests/acceptance/test_fallback_usage_compaction_contracts.py` | python / acceptance | 12 | `bookfriend.harness.compaction`, `bookfriend.harness.compaction.types`, `bookfriend.harness.llm`, `bookfriend.harness.session`, `bookfriend.harness.session.payloads`, `bookfriend.harness.session.read_model`, `bookfriend.harness.session.types`, `bookfriend.harness.session.views`, `bookfriend.local.server` |
| `tests/acceptance/test_http_compact_resume_contracts.py` | python / acceptance | 5 | `bookfriend.harness.llm`, `bookfriend.local.server` |
| `tests/acceptance/test_http_message_pagination.py` | python / acceptance | 1 | `bookfriend.local.server` |
| `tests/acceptance/test_instructions_contract.py` | python / acceptance | 5 | `bookfriend.harness.llm`, `bookfriend.local.config`, `bookfriend.local.runtime`, `bookfriend.local.server` |
| `tests/acceptance/test_local_state_observability_contracts.py` | python / acceptance | 18 | `bookfriend.harness.llm`, `bookfriend.harness.llm.protocols`, `bookfriend.harness.session`, `bookfriend.harness.session.types`, `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.server` |
| `tests/acceptance/test_memory_admin_contracts.py` | python / acceptance | 60 | `bookfriend.harness.context`, `bookfriend.harness.domain`, `bookfriend.harness.llm`, `bookfriend.harness.tools`, `bookfriend.local.errors`, `bookfriend.local.server`, `bookfriend.novel.service`, `bookfriend.novel_app.domain`, `bookfriend.novel_app.feature`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.context`, `bookfriend.novel_app.memory.ingest`, `bookfriend.novel_app.memory.lifecycle`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.wiki_store`, `bookfriend.novel_app.memory_admin`, `bookfriend.novel_app.memory_admin.constants`, `bookfriend.novel_app.memory_admin.context`, `bookfriend.novel_app.memory_admin.tools`, `bookfriend.novel_app.policy` |
| `tests/acceptance/test_memory_event_driven_ingest_contracts.py` | python / acceptance | 9 | `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.ingest`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.sqlite_repo`, `bookfriend.novel_app.memory.worker` |
| `tests/acceptance/test_memory_p11_foundation_contracts.py` | python / acceptance | 43 | `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.ingest`, `bookfriend.novel_app.memory.repo` |
| `tests/acceptance/test_memory_p12_wiki_contracts.py` | python / acceptance | 14 | `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.wiki_store` |
| `tests/acceptance/test_memory_p13_extract_worker_contracts.py` | python / acceptance | 64 | `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.prompts`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.validation`, `bookfriend.novel_app.memory.wiki_store`, `bookfriend.novel_app.memory.worker` |
| `tests/acceptance/test_memory_p14_retrieval_contracts.py` | python / acceptance | 7 | `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.facade`, `bookfriend.novel_app.memory.lifecycle`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.retrieval`, `bookfriend.novel_app.memory.sqlite_repo`, `bookfriend.novel_app.memory.tools`, `bookfriend.novel_app.memory.wiki_search` |
| `tests/acceptance/test_memory_p15_surface_contracts.py` | python / acceptance | 48 | `bookfriend.harness.context`, `bookfriend.harness.llm`, `bookfriend.harness.tools`, `bookfriend.local.errors`, `bookfriend.novel.errors`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.context`, `bookfriend.novel_app.memory.http`, `bookfriend.novel_app.memory.lifecycle`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.retrieval`, `bookfriend.novel_app.memory.tools`, `bookfriend.novel_app.policy` |
| `tests/acceptance/test_memory_points_and_feedback_contracts.py` | python / acceptance | 16 | `bookfriend.harness.tools`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.context`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.facade`, `bookfriend.novel_app.memory.lifecycle`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.review`, `bookfriend.novel_app.memory.sqlite_repo`, `bookfriend.novel_app.memory.tools`, `bookfriend.novel_app.memory.validation`, `bookfriend.novel_app.memory.wiki_store`, `bookfriend.novel_app.memory.worker`, `bookfriend.novel_app.memory_admin.tools` |
| `tests/acceptance/test_memory_production_path_contracts.py` | python / acceptance | 4 | `bookfriend.local.config`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.sqlite_repo`, `bookfriend.novel_app.memory.wiki_store`, `bookfriend.novel_app.memory.worker` |
| `tests/acceptance/test_memory_repo_parity_contracts.py` | python / acceptance | 2 | `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.sqlite_repo` |
| `tests/acceptance/test_memory_sqlite_contracts.py` | python / acceptance | 20 | `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.sqlite_repo` |
| `tests/acceptance/test_memory_v3_lifecycle_contracts.py` | python / acceptance | 29 | `bookfriend.harness.context`, `bookfriend.harness.tools`, `bookfriend.local.errors`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.constants`, `bookfriend.novel_app.memory.context`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.http`, `bookfriend.novel_app.memory.lifecycle`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.review`, `bookfriend.novel_app.memory.tools`, `bookfriend.novel_app.memory.validation`, `bookfriend.novel_app.memory.wiki_search`, `bookfriend.novel_app.memory.wiki_store`, `bookfriend.novel_app.memory.worker` |
| `tests/acceptance/test_message_source_classification.py` | python / acceptance | 13 | `bookfriend.harness.compaction.region`, `bookfriend.harness.session`, `bookfriend.harness.session.read_model`, `bookfriend.harness.session.titles`, `bookfriend.harness.session.types` |
| `tests/acceptance/test_novel_link_escape_contracts.py` | python / acceptance | 6 | `bookfriend.novel`, `bookfriend.novel.errors`, `bookfriend.novel.rules`, `bookfriend.novel.search`, `bookfriend.novel.service`, `bookfriend.novel.store` |
| `tests/acceptance/test_novel_rule_atomic_contracts.py` | python / acceptance | 3 | `bookfriend.local.server`, `bookfriend.novel.errors`, `bookfriend.novel.service`, `bookfriend.novel_app.feature` |
| `tests/acceptance/test_project_knowledge_contracts.py` | python / acceptance | 52 | — |
| `tests/acceptance/test_redesign_v3_contracts.py` | python / acceptance | 16 | `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.server`, `bookfriend.novel.service`, `bookfriend.novel_app.http`, `bookfriend.novel_app.memory`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.context`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.facade`, `bookfriend.novel_app.memory.lifecycle`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.sqlite_repo`, `bookfriend.novel_app.memory.validation`, `bookfriend.novel_app.memory.wiki_store` |
| `tests/acceptance/test_search_query_cache_contracts.py` | python / acceptance | 4 | `bookfriend.novel`, `bookfriend.novel.cache`, `bookfriend.novel.search`, `bookfriend.novel.service`, `bookfriend.novel.store` |
| `tests/acceptance/test_session_artifact_cleanup_contracts.py` | python / acceptance | 10 | `bookfriend.harness.session`, `bookfriend.harness.tools.artifacts`, `bookfriend.local.errors`, `bookfriend.local.server` |
| `tests/test_agent_lifecycle.py` | python / unit | 7 | `bookfriend.harness.agent`, `bookfriend.harness.llm`, `bookfriend.harness.tools` |
| `tests/test_architecture_boundaries.py` | python / unit | 5 | — |
| `tests/test_artifacts_and_index.py` | python / unit | 6 | `bookfriend.harness.session`, `bookfriend.harness.tools`, `bookfriend.local.config`, `bookfriend.local.session_index` |
| `tests/test_backup.py` | python / unit | 4 | `bookfriend.backup` |
| `tests/test_compaction_invariants.py` | python / unit | 6 | `bookfriend.harness.agent`, `bookfriend.harness.compaction`, `bookfriend.harness.meter`, `bookfriend.harness.session` |
| `tests/test_harness_boundaries.py` | python / unit | 1 | — |
| `tests/test_harness_fixes.py` | python / unit | 13 | `bookfriend.harness.agent`, `bookfriend.harness.compaction`, `bookfriend.harness.compaction.summarizer`, `bookfriend.harness.jobs.ring`, `bookfriend.harness.llm`, `bookfriend.harness.meter`, `bookfriend.harness.session`, `bookfriend.harness.subagent`, `bookfriend.harness.tools`, `bookfriend.local.runtime` |
| `tests/test_llm_adapter_contracts.py` | python / unit | 2 | `bookfriend.harness.llm.adapters`, `bookfriend.harness.llm.config`, `bookfriend.harness.llm.transport`, `bookfriend.harness.llm.types` |
| `tests/test_llm_resilience.py` | python / unit | 6 | — |
| `tests/test_local_cloud_contracts.py` | python / unit | 26 | `bookfriend.local.config`, `bookfriend.local.runtime`, `bookfriend.local.server` |
| `tests/test_local_errors_parity.py` | python / unit | 7 | `bookfriend.harness.agent`, `bookfriend.harness.agent.errors`, `bookfriend.harness.compaction`, `bookfriend.harness.llm.errors`, `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.runtime`, `bookfriend.local.server` |
| `tests/test_local_features.py` | python / unit | 3 | `bookfriend.harness.domain`, `bookfriend.harness.session`, `bookfriend.harness.session.types`, `bookfriend.local.errors`, `bookfriend.local.features`, `bookfriend.local.runtime`, `bookfriend.local.server`, `bookfriend.novel.errors`, `bookfriend.novel_app.errors`, `bookfriend.novel_app.feature` |
| `tests/test_local_http_sse.py` | python / unit | 5 | `bookfriend.harness.domain`, `bookfriend.harness.llm`, `bookfriend.local.runtime`, `bookfriend.local.server` |
| `tests/test_local_orchestration.py` | python / unit | 9 | `bookfriend.harness.agent`, `bookfriend.harness.jobs`, `bookfriend.harness.session`, `bookfriend.harness.subagent`, `bookfriend.harness.subagent.control`, `bookfriend.harness.tools`, `bookfriend.local.runtime`, `bookfriend.local.server`, `bookfriend.novel.service`, `bookfriend.novel_app.domain` |
| `tests/test_local_read_model.py` | python / unit | 4 | `bookfriend.harness.session.read_model`, `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.runtime` |
| `tests/test_local_security.py` | python / unit | 3 | `bookfriend.local.server` |
| `tests/test_local_session_lifecycle.py` | python / unit | 5 | `bookfriend.harness.session.types`, `bookfriend.local.config`, `bookfriend.local.errors`, `bookfriend.local.server` |
| `tests/test_local_sessions_recovery.py` | python / unit | 9 | `bookfriend.harness.agent`, `bookfriend.harness.context`, `bookfriend.harness.domain`, `bookfriend.harness.llm`, `bookfriend.harness.session`, `bookfriend.harness.subagent`, `bookfriend.local.errors`, `bookfriend.local.server` |
| `tests/test_local_sse_wake.py` | python / unit | 2 | `bookfriend.local.runtime`, `bookfriend.local.sse` |
| `tests/test_local_view_model.py` | python / unit | 9 | `bookfriend.harness.agent`, `bookfriend.harness.compaction`, `bookfriend.harness.llm`, `bookfriend.harness.meter`, `bookfriend.harness.session`, `bookfriend.harness.session.types`, `bookfriend.harness.tools`, `bookfriend.local.config`, `bookfriend.local.runtime`, `bookfriend.local.server` |
| `tests/test_local_web_ui.py` | python / unit | 1 | `bookfriend.local.server` |
| `tests/test_mcp_server_contracts.py` | python / unit | 4 | `bookfriend.novel.service`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.db`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.sqlite_repo` |
| `tests/test_memory_runtime_regressions.py` | python / unit | 1 | `bookfriend.local.config`, `bookfriend.novel_app.memory.config`, `bookfriend.novel_app.memory.extractor`, `bookfriend.novel_app.memory.repo`, `bookfriend.novel_app.memory.wiki_store` |
| `tests/test_meter_surface_fold_contracts.py` | python / unit | 2 | `bookfriend.harness.meter`, `bookfriend.harness.meter.surface_fold`, `bookfriend.harness.session`, `bookfriend.harness.session.types` |
| `tests/test_novel_acceptance.py` | python / unit | 2 | `bookfriend.novel.service`, `bookfriend.novel_app.acceptance` |
| `tests/test_novel_api.py` | python / unit | 8 | `bookfriend.local.server` |
| `tests/test_novel_cli.py` | python / unit | 7 | — |
| `tests/test_novel_cross_process_lock.py` | python / unit | 1 | `bookfriend.novel`, `bookfriend.novel.store` |
| `tests/test_novel_data_safety.py` | python / unit | 16 | `bookfriend.novel`, `bookfriend.novel.cli`, `bookfriend.novel.errors`, `bookfriend.novel.rules`, `bookfriend.novel.service`, `bookfriend.novel.store`, `bookfriend.novel_app.domain` |
| `tests/test_novel_eval.py` | python / unit | 16 | `bookfriend.harness.llm`, `bookfriend.local.runtime`, `bookfriend.novel.errors`, `bookfriend.novel.service`, `bookfriend.novel_app.eval` |
| `tests/test_novel_import.py` | python / unit | 10 | — |
| `tests/test_novel_reading.py` | python / unit | 4 | `bookfriend.harness.llm`, `bookfriend.harness.session`, `bookfriend.local.server`, `bookfriend.novel_app.domain` |
| `tests/test_novel_rules.py` | python / unit | 8 | — |
| `tests/test_novel_search_cache.py` | python / unit | 3 | `bookfriend.novel`, `bookfriend.novel.cache`, `bookfriend.novel.errors`, `bookfriend.novel.search`, `bookfriend.novel.service`, `bookfriend.novel.store` |
| `tests/test_novel_service.py` | python / unit | 8 | `bookfriend.novel.errors`, `bookfriend.novel.service` |
| `tests/test_session_events_repair.py` | python / unit | 5 | `bookfriend.harness`, `bookfriend.harness.session`, `bookfriend.harness.session.jsonl`, `bookfriend.harness.session.types` |
| `tests/test_session_read_model.py` | python / unit | 4 | `bookfriend.harness.session`, `bookfriend.harness.session.payloads`, `bookfriend.harness.session.read_model`, `bookfriend.harness.session.surface`, `bookfriend.harness.session.titles`, `bookfriend.harness.session.views` |
| `tests/test_standards_config.py` | python / unit | 7 | `bookfriend.harness.agent`, `bookfriend.harness.compaction`, `bookfriend.harness.llm.adapters.common`, `bookfriend.harness.llm.fallback`, `bookfriend.harness.meter`, `bookfriend.harness.standards`, `bookfriend.local.config`, `bookfriend.local.instructions`, `bookfriend.local.runtime_support` |
| `tests/test_tools_approval_budget.py` | python / unit | 4 | `bookfriend.harness.domain`, `bookfriend.harness.llm`, `bookfriend.harness.tools`, `bookfriend.local.runtime` |

## 6. 契约索引

| ID | 标题 | 级别 | 职责 | 文档锚点 | 标签 | code/tests 模式 | 关联决策 |
|---|---|---|---|---|---|---|---|
| `ARCH-LAYERS` | 分层依赖方向与导入边界 | core + L1 | 架构 | docs/architecture.md § 1. 总览与依赖方向 | architecture, layers, dependency, imports, 依赖方向, 分层, 导入边界, 架构, core | 5 / 3 | `DEC-007`、`DEC-025` |
| `ARCH-SINGLE-LIBRARY` | 单一 NovelLibrary 与 feature 装配 fail-fast | L1 | 架构 | docs/architecture.md § 6. 书友域与 feature（`novel/`、`novel_app/`） | single-library, NovelLibrary, build_novel_feature, 单一库, feature, composition, create_app, fail-fast, 装配 | 5 / 4 | — |
| `ARCH-EVENTS` | 会话事件 append-only、纯 fold、增量读模型与跨层不变量 | core + L1 | 内核 | docs/architecture.md § 9. 跨层不变量（修改前对照） | events, session, read-model, projection, surface, 事件, 读模型, append-only, seq, core | 5 / 6 | `DEC-002` |
| `ARCH-SSE` | SSE 快照、双水位与 overflow/closed 帧协议 | L1 | 本地运行时 | docs/harness-standards.md § 6. SSE、HTTP 与本地安全 | SSE, snapshot, streamSeq, eventCount, overflow, closed, SSE_OVERFLOW, SubscriptionBuffer, 重连, 双水位, 帧协议 | 5 / 5 | `DEC-011` |
| `HARNESS-INSTRUCTIONS` | 运行时指令加载与显式 off（不复用开发 AGENTS） | core + L1 | 配置 | docs/architecture.md § 2. 组合与配置 | instructions, instructions_files, off, AGENTS.md, 运行时指令, local-instructions, SystemPrompt, core | 4 / 2 | `DEC-001` |
| `HARNESS-SOURCES` | 9 类内部用户来源统一分类（含 tool-jobs） | L1 | 内核 | docs/architecture.md § 3. 会话事件模型与读模型（`harness/session/`） | internal-source, internal-user, tool-jobs, agent-message, subagent-settled, 内部来源, 9 类, 隐藏, INTERNAL_USER_SOURCE_KINDS, is_internal_user_message, 标题 | 6 / 4 | `DEC-002` |
| `HARNESS-COMPACT` | 模型能力包络与压缩（compact）触发、摘要、pinned brief | L1 | 内核 | docs/harness-standards.md § 2. 模型能力与压缩（`local/config.py`、`harness/standards.py`、`harness/compaction/`） | compact, compaction, checkpoint, summary, prune, pinned brief, 压缩, 手动压缩, 续聊, 上下文, HARNESS_COMPACT, MODEL_SWITCH_COMPACTION_FAILED | 6 / 5 | `DEC-012` |
| `HARNESS-RESUME` | 恢复/取消、待恢复输入与 HTTP 控制契约 | L1 | 本地运行时 | docs/harness-standards.md § 5. 指令、上下文与会话/恢复 | resume, cancel, pendingInputs, needsResume, interrupted, 恢复, 取消, 待恢复, PENDING_INPUTS, AGENT_BUSY, retry | 7 / 4 | `DEC-012` |
| `HARNESS-TOOLS` | 工具管线、审批、输出预算与呈现 | L1 | 内核 | docs/harness-standards.md § 4. 工具、审批与输出（`harness/tools/`、`local/approval.py`） | tools, approval, output budget, artifact, 工具, 审批, 输出预算, APPROVAL_REJECTED, APPROVAL_NOT_PENDING, TOOL_ABORTED, tool call | 3 / 4 | `DEC-003` |
| `NOVEL-PATHS` | 书库路径包含、junction/symlink 越界与错误码矩阵 | L1 | 书友域 | docs/novel.md § 1. 数据布局与格式 | junction, symlink, 路径包含, 越界, BOOK_CORRUPT, INVALID_BOOK_ID, STORAGE_ERROR, artifact, chapters, book.json, list_books, 错误码 | 3 / 3 | `DEC-005`、`DEC-013` |
| `NOVEL-IMPORT` | 小说导入、编码探测、样例学习与规则库 | L1 | 书友域 | docs/novel.md § 2. 导入、编码与错误 | import, encoding, GB18030, BOM, UTF-8, 样例学习, 导入, 编码, NEEDS_CHAPTER_FORMAT, ENCODING_ERROR, rule, 规则 | 6 / 6 | — |
| `NOVEL-RULES` | 章节识别内置规则与优先级 | L1 | 书友域 | docs/novel.md § 3.1 规则模型 | rules, 规则, 章节识别, 内置规则, 优先级, fullmatch, builtin:zh-chapter, 切片 | 2 / 2 | — |
| `NOVEL-READING` | 书友会话隐藏子代理/任务工具（通用 harness 保留能力） | L1 | 书友域 | docs/harness-standards.md § 7. 本地编排默认值 | novel, tool_filter, subagent, job, 只读工具, 工具过滤, search_text, read_chapter, bookId, SessionPolicy, 工具面, 隐藏子代理, 任务工具 | 3 / 4 | — |
| `NOVEL-SEARCH-CACHE` | 搜索分页与 BookTextCache 查询缓存上限/LRU | L1 | 书友域 | docs/harness-standards.md § 8. 书友域数字与协议常量 | search, search_text, cache, query cache, 查询缓存, LRU, SEARCH_QUERY_CACHE_MAX_ENTRIES, SEARCH_QUERY_CACHE_MAX_MATCHES, SEARCH_CACHE_MAX_BOOKS, 分页, 缓存, BOOK_CORRUPT, 文件变化, 失效 | 3 / 3 | `DEC-014` |
| `NOVEL-EVAL` | 评测 run_case 错误/超时判定与离线重算 | L1 | 评测 | docs/novel.md § 10. 评测器当前口径（`novel_app/eval.py`，`VERIFIER_VERSION=5`） | eval, run_case, timeout, error, CONTENT_REFUSED, retryState, lastTurnError, 评测, 超时, 错误, VERIFIER_VERSION | 1 / 2 | `DEC-004` |
| `NOVEL-API` | 小说 HTTP API 端点、上传上限与错误信封 | L1 | 书友域 | docs/novel.md § 6. HTTP API（`novel_app/http.py`） | API, HTTP, novel, /api/novel, upload, 422, 413, 错误信封, import, books, search | 3 / 2 | — |
| `NOVEL-BACKUP` | 备份/恢复归档 schema 与安全校验 | L1 | 运维 | docs/harness-standards.md § 8. 书友域数字与协议常量 | backup, restore, 备份, 恢复, 归档, zip, manifest, schemaVersion, 校验, 回滚, CLI | 1 / 2 | — |
| `LOCAL-SECURITY` | 本地安全边界（loopback/Host/Origin/body limit）与统一错误信封 | L1 | 本地运行时 | docs/architecture.md § 5. 本地运行时与 HTTP/SSE（`local/`） | security, loopback, Host, Origin, Sec-Fetch-Site, body limit, 错误信封, error envelope, HOST_NOT_ALLOWED, CROSS_SITE_BLOCKED, REQUEST_TOO_LARGE, SSE_OVERFLOW | 3 / 3 | — |
| `UI-APPROVAL` | 审批拒绝安静态、已停止与普通错误区分（ToolCard/导出） | L1 | 前端 | frontend/README.md § 已知边界 | approval, APPROVAL_REJECTED, 已拒绝, 审批, 拒绝, 安静态, TOOL_ABORTED, 已停止, tool-rejected, ToolCard, 导出 | 5 / 4 | `DEC-003` |
| `UI-EXPORT` | 会话导出：Markdown 隐藏内部来源/拒绝安静态，JSON 保留协议 | L1 | 前端 | frontend/README.md § 书友产品壳（`features/novel/`） | export, 导出, Markdown, JSON, tool-jobs, internal-source, APPROVAL_REJECTED, 导出会话, 历史加载, WorkspaceExport, 协议码 | 5 / 4 | `DEC-002`、`DEC-003`、`DEC-010` |
| `UI-BOOKSHELF` | 书架坏书 errors 非阻塞警告与上传入口保留 | L1 | 前端 | docs/novel.md § 5. `NovelLibrary` 与 CLI | 坏书, bookshelf, 书架, errors, 警告, 非阻塞, bad book, BOOK_CORRUPT, 上传入口, list_books, 消毒 | 5 / 6 | `DEC-005`、`DEC-010`、`DEC-013` |
| `UI-CITATION` | 引用来源卡、原文懒加载与 cite 协议降级 | L1 | 前端 | docs/novel.md § 7. 会话绑定与 Agent 工具（`novel_app/policy.py`、`domain.py`） | citation, cite:, 引用, 来源卡, 原文懒加载, Popover, 引用出处无法定位, NovelCitation, stripCitationLinks, 键盘 | 7 / 4 | — |
| `UI-SSE` | 前端 SSE 重连：overflow 短延迟、closed 手动、onerror 指数退避 | L1 | 前端 | frontend/README.md § 线程控制器与 SSE 协议（`features/thread/`） | SSE, SSE_OVERFLOW, overflow, closed, onerror, reconnect, 重连, EventSource, 退避, snapshot, streamSeq, 断线 | 4 / 4 | `DEC-011` |
| `UI-TESTING` | 前端测试命令、覆盖率 provider 与无阈值口径 | L1 | 前端 | frontend/README.md § 快速开始 | frontend, 测试策略, Vitest, Playwright, coverage, 覆盖率, test:coverage, 无阈值, @vitest/coverage-v8, E2E, fixture | 6 / 3 | `DEC-006`、`DEC-010` |
| `STD-NUMBERS` | 标准数字登记与新增数字准入（S1–S8） | core + L1 | 标准 | docs/harness-standards.md § 10. 新增数字准入（S1–S8） | standards, numbers, 数字登记, 新增数字, S1–S8, standards.py, config.py, 默认值, 魔数, core | 3 / 3 | — |
| `KNOWLEDGE-INDEX` | 项目认知产物、索引模型与零依赖边界 | L1 | 项目认知 | docs/project/README.md § 3. 产物与数据模型 | project knowledge, knowledge, 索引, index.json, generated, repo-map, manifest, 静态事实层, 认知, project_knowledge, 产物, 零依赖 | 4 / 1 | `DEC-007`、`DEC-008`、`DEC-009` |
| `KNOWLEDGE-UPDATE` | 每次编码后同步契约/决策/测试/验证并运行 update/check | core + L1 | 项目认知 | docs/project/README.md § 6. 更新纪律：每次编码之后 | knowledge, update, check, 更新纪律, CI, knowledge job, generated, freshness, 认知资产, project_knowledge, 生成物, 索引, 地图, manifest, 门禁, 验证快照, core | 8 / 1 | `DEC-008`、`DEC-009` |
| `ARCH-NO-SILENT-DEGRADATION` | 禁止静默降级与静默状态替换（跨层总纲） | core + L1 | 架构 | docs/architecture.md § 9. 跨层不变量（修改前对照） | 禁止静默降级, 静默状态替换, no silent fallback, 可观测, fail-fast, 两阶段预检, 错误信封, core | 9 / 6 | `DEC-015`、`DEC-020` |
| `NOVEL-RULE-ATOMIC` | remove_rule 两阶段预检与先清引用后删定义提交顺序 | L1 | 书友域 | docs/novel.md § 4. 用户样例学习与全局规则库 | remove_rule, 两阶段预检, 原子性, rulesUsed, rules.json, BOOK_CORRUPT, STORAGE_ERROR, INVALID_BOOK_ID, 坏书不跳过 | 1 / 2 | `DEC-018` |
| `SESSION-LIST-ERRORS` | 会话列表 {sessions, errors} 报告、错误码消毒与成对缓存 | L1 | 本地运行时 | docs/harness-standards.md § 5. 指令、上下文与会话/恢复 | list_sessions_report, GET /api/sessions, sessions, errors, SESSION_CORRUPT, SESSION_VERSION_UNSUPPORTED, 成对缓存, _list_errors_cache, 坏会话 | 4 / 3 | `DEC-017` |
| `STATE-READ-ENVELOPE` | 子代理/任务/状态读取失败显式错误信封而非伪装空态 | L1 | 本地运行时 | docs/harness-standards.md § 5. 指令、上下文与会话/恢复 | STATE_READ_FAILED, subagents_info, jobs_info, _subagent_summary, CorruptSessionError, 错误信封, missing, 不伪装空态 | 3 / 3 | `DEC-017` |
| `SESSION-CURSOR-STALE` | 分页 keyset 游标失效显式 cursorStale 与前端窗口重置 | L1 | 内核与前端 | docs/harness-standards.md § 5. 指令、上下文与会话/恢复 | cursorStale, cursor_stale, nextBefore, before, 分页游标, snapshot, loadEarlier, 历史压缩 | 4 / 3 | `DEC-017`、`DEC-019` |
| `LLM-PROTOCOL-RESOLVE` | 协议环境变量单一来源与启动期归一 fail-fast、mimo 默认认证头 | L1 | 配置与 LLM | docs/harness-standards.md § 3. LLM 运行时自保（`harness/standards.py`、`harness/llm/`） | normalize_protocol, HARNESS_PROTOCOL, PROTOCOL, chat_completions, 协议归一, mimo, api-key, fail-fast | 3 / 2 | `DEC-016` |
| `MODEL-SELECTION-PERSIST` | model-selection 先写盘后改内存与坏文件显式 modelSelectionWarning | L1 | 本地运行时 | docs/harness-standards.md § 2.3 手动模型切换 | model-selection.json, modelSelectionWarning, MODEL_SELECTION_IGNORED, MODEL_SELECTION_PERSIST_FAILED, select_model, 先写盘后改内存 | 4 / 2 | `DEC-017` |
| `COMPACT-SUMMARY-INTEGRITY` | 摘要暖前缀完整性、不带 tools、超预算显式报错与 usage 汇总 | L1 | 内核 | docs/harness-standards.md § 2.2 压缩配置默认值（`HARNESS_COMPACT_*`） | warm_prefix, LlmSummarizer, CompactionError, usageEstimated, compaction/summary, usage_from_events, 摘要, 角色结构 | 7 / 2 | `DEC-016` |
| `LLM-FALLBACK-OBSERVABLE` | 跨路由回退与 CircuitSkip 熔断跳过持久化 llm/fallback 并前端可见 | L1 | 内核与前端 | docs/harness-standards.md § 3. LLM 运行时自保（`harness/standards.py`、`harness/llm/`） | llm/fallback, CircuitSkip, FallbackSchedule, lastFallback, circuit-skip, switch, 备用模型, 熔断跳过 | 10 / 2 | `DEC-016`、`DEC-019` |
| `UI-SSE-FRAME-INTEGRITY` | SSE 无法解析帧显式提示并经 scheduleRefresh 权威重同步不重连 | L1 | 前端 | frontend/README.md § 线程控制器与 SSE 协议（`features/thread/`） | SSE, parseStreamMessage, 异常帧, 实时流数据异常, scheduleRefresh, sse-invalid-frame, 不重连 | 2 / 2 | `DEC-019` |
| `UI-STATE-WARNINGS` | 前端会话列表 errors 与 modelSelectionWarning 非阻塞横幅/toast | L1 | 前端 | frontend/README.md § 书友产品壳（`features/novel/`） | SessionIssuesBanner, sessionErrors, listSessions, modelSelectionWarning, 部分会话无法显示, 非阻塞警告, 书架, Workspace | 6 / 3 | `DEC-019` |
| `SESSION-ARTIFACT-CLEANUP` | 删会话父子 artifacts 归属预检、无碰撞目录命名与可重试提交 | L1 | 本地运行时与内核 | docs/harness-standards.md § 4. 工具、审批与输出（`harness/tools/`、`local/approval.py`） | ArtifactStore, delete_session, _artifact_owner_ids, SESSION_DELETE_FAILED, SESSION_CORRUPT, 目录碰撞, 截断80, childId, 父子清理, 无碰撞, 子会话 .jsonl | 3 / 5 | `DEC-020` |
| `MEMORY-SPEC-V2` | 书友记忆系统 Spec v2 受控实现契约（PG+pgvector 双作用域 wiki + 混合检索） | L1 | 书友域/记忆 | docs/architecture.md § 6.1 书友记忆系统（受控实现 · Spec v2：第二层 wiki + 第三层 RAG） | memory, pgvector, wiki, rag, onnx, bm25, 双作用域, explicit, user, book, no-canon, BOOKFRIEND_MEMORY, M0, M1 | 8 / 3 | `DEC-021`、`DEC-022` |
| `MEMORY-V3-LIFECYCLE` | 记忆系统 V3 增补：证据链、wiki 混合检索 search_wiki、重要度/复习强化/可逆休眠与 schema v2 迁移 | L1 | 书友域/记忆 | docs/memory-architecture-v3.md § 书友记忆系统 V3 架构增补：可检索、可溯源、可复习的长期记忆 | memory, V3, provenance, evidence, wiki-search, search_wiki, review, dormancy, decay, importance, schema-v2, migration | 4 / 4 | `DEC-023` |
| `MEMORY-ADMIN-AGENT` | 记忆管理员独立 Agent 系统（记忆管理 v1 / Schema v3） | L1 | 书友域/记忆 | docs/memory-admin-architecture.md § 书友记忆管理员独立 Agent 系统架构契约（记忆管理 v1 / Schema v3） | memory, memory-admin, agent, schema-v3, session-isolation, approval, reversible-retire, migration, 记忆管理员, 独立Agent | 19 / 6 | `DEC-024`、`DEC-025` |
| `MEMORY-SQLITE-FTS` | 记忆系统 SQLite + FTS5 迁移（Schema v4 / 关键词检索 / 去 PG+ONNX） | L1 | 书友域/记忆 | docs/memory-sqlite-migration.md § 记忆系统 SQLite + FTS5 迁移（2026-12-29 已实施） | memory, sqlite, fts5, keyword-search, schema-v4, migration, 记忆, 检索 | 10 / 6 | `DEC-026` |
| `MEMORY-EVENT-INGEST-V5` | 记忆摄入事件驱动 + 偏移游标（Schema v5）与默认路径修复契约 | L1 | 书友域/记忆 | docs/memory-sqlite-migration.md § 11. T1-1 事件驱动摄入与 Schema v5（2026-12-29 实施） | memory, sqlite, ingest, event-driven, cursor, schema-v5, 记忆 | 10 / 5 | `DEC-027` |
| `MEMORY-V7-PIPELINE` | 记忆 Schema v7：模型选候选页、用户画像、书本提示词反哺闭环、压缩事件任务与删除清理 | L1 | 书友域/记忆 | docs/memory-sqlite-migration.md § 13. T2-2/T2-3/T3-1–T3-7/T4-1 实施记录（2026-12-29） | memory, schema-v7, profile, book-prompt, compaction-jobs, deletion, rename | 20 / 4 | `DEC-029`、`DEC-030`、`DEC-031` |
| `HARNESS-EVENT-WAIT` | harness 取消/完成/任务输出等待事件化（移除固定短间隔轮询） | L1 | harness | docs/harness-standards.md § 12. 记忆域标准（`novel_app/memory/constants.py`、`novel_app/memory_admin/constants.py`、`docs/memory-coding-spec.md`、`docs/memory-architecture-v3.md`、`docs/memory-admin-architecture.md`） | harness, event-driven, cancel, jobs | 8 / 2 | `DEC-029` |
| `MEMORY-POINTS-V8` | 记忆 Schema v8：独立记忆点（抽取/证据/注入/翻阅/复习/管理员）与反哺去时间门槛 | L1 | 书友域/记忆 | docs/memory-system-design.md § 4. 提示词与产物 | memory, schema-v8, memory-points, prompt-feedback, admin | 20 / 5 | `DEC-031` |
| `AI-REVIEW-REMEDIATION-V1` | AI 编码审查整改：单一 surface 折叠、仓储协议直调、测试替身出生产包、宽泛捕获收窄 | L1 | 架构/记忆 | docs/ai-coding-review.md § 2.3 问题清单 | review, harness, memory, architecture, tests, remediation | 10 / 2 | `DEC-032` |
| `AI-REVIEW-REMEDIATION-V2` | 暂缓项施工：抽取事务拆编排器、装配/注册函数拆构建函数、工具助手合并、JSON 解析统一、提示词档1去重 v0.6 | L1 | 架构/记忆 | docs/ai-coding-review.md § 2.8 整改记录（二）：暂缓项施工（2026-12-29，DEC-033） | review, remediation, memory, harness, local, prompts | 12 / 4 | `DEC-033` |
| `AI-REVIEW-REMEDIATION-V3` | 剩余候选清零（_admin_call、worker 报告直读、渲染预算合并、去盲睡）与 except-pass 审计补日志 | L1 | 架构/记忆 | docs/ai-coding-review.md § 2.9 整改记录（三）：剩余候选清零与吞错审计（2026-12-30，DEC-034） | review, remediation, memory, harness, local, logging | 18 / 2 | `DEC-034` |
| `AI-REVIEW-REMEDIATION-V4` | 全仓 ≥120 行函数清零：43 个超长函数等价拆分，事件校验改分发表，工具/提示词/流翻译/压缩/调度拆子函数 | L1 | 架构/harness/记忆 | docs/ai-coding-review.md § 2.10 整改记录（四）：全仓 ≥120 行函数清零（2026-12-30，DEC-035） | review, remediation, harness, memory, refactor | 32 / 10 | `DEC-035` |
| `MCP-READONLY-SERVER-V1` | 只读 MCP stdio server：8 个只读工具、只读记忆基类、协议与错误映射 | L1 | 外层适配器/MCP | docs/mcp-server.md § 2. 协议与工具契约 | mcp, agent, tool-use, readonly, stdio, jsonrpc, adapter | 4 / 1 | `DEC-036` |
| `LOCAL-CLOUD-SUPPLY-V1` | 云端订阅接入：设备码/服务令牌、动态令牌路由、双供给隔离与 /api/cloud/* 契约 | L1 | 本地运行时 | docs/cloud.md § 3. 本地 API 契约（/api/cloud/*） | cloud, subscription, BYOK, device-code, service-token, api/cloud, bookfriend-cloud, 订阅, 设备码, 供给隔离, 路由 | 10 / 5 | `DEC-037` |

契约正文不复制进生成物：以 `doc` + `heading` 定位，用 `python -m tools.project_knowledge contract <id>` 查看文档节与展开后的代码/测试文件。

## 7. 决策索引

| ID | 标题 | 状态 | 记录日 | 关联契约 | 取代关系 | code/tests 模式 | 标签 |
|---|---|---|---|---|---|---|---|
| `DEC-001` | 运行时指令显式 off，不复用开发 AGENTS | accepted | 2026-12-27 | `HARNESS-INSTRUCTIONS` | — | 3 / 2 | instructions, HARNESS_INSTRUCTIONS_FILES, off, AGENTS.md, 运行时指令, local-instructions |
| `DEC-002` | 9 类内部用户来源统一分类，前后端同源隐藏 | accepted | 2026-12-27 | `HARNESS-SOURCES`、`ARCH-EVENTS`、`UI-EXPORT` | — | 4 / 3 | tool-jobs, internal-source, internal-user, 9 类, 内部来源, agent-message, subagent-settled, 隐藏 |
| `DEC-003` | 审批拒绝安静态，原始 JSON 保留协议码 | accepted | 2026-12-27 | `UI-APPROVAL`、`UI-EXPORT`、`HARNESS-TOOLS` | — | 4 / 4 | APPROVAL_REJECTED, TOOL_ABORTED, 审批, 拒绝, 已拒绝, toolPresentation, 安静态, JSON 导出 |
| `DEC-004` | 评测 run_case 模型错误记 error，仅真正挂起才 timeout | accepted | 2026-12-27 | `NOVEL-EVAL` | — | 1 / 2 | eval, run_case, timeout, error, CONTENT_REFUSED, retryState, lastTurnError, 评测, 超时 |
| `DEC-005` | 书库路径包含按链接位置映射错误码，链接 artifact 报错保留 | accepted | 2026-12-27 | `NOVEL-PATHS`、`UI-BOOKSHELF` | — | 3 / 2 | junction, symlink, 路径包含, 越界, BOOK_CORRUPT, INVALID_BOOK_ID, STORAGE_ERROR, artifact, chapters |
| `DEC-006` | 前端覆盖率接入 v8 provider，text-only 且无阈值 | accepted | 2026-12-27 | `UI-TESTING` | — | 3 / 2 | coverage, 覆盖率, test:coverage, @vitest/coverage-v8, vitest, 无阈值, text-summary, frontend |
| `DEC-007` | 项目认知采用确定性静态索引 + 人维护契约/决策，零运行时/第三方依赖 | accepted | 2026-12-27 | `KNOWLEDGE-INDEX`、`ARCH-LAYERS` | — | 4 / 1 | project knowledge, 静态索引, 确定性, LLM, 零依赖, 事实源, generated, project_knowledge |
| `DEC-008` | 每次编码后同步认知资产并跑 update/check，CI 设 knowledge 门禁 | accepted | 2026-12-27 | `KNOWLEDGE-UPDATE`、`KNOWLEDGE-INDEX` | — | 8 / 1 | knowledge, update, check, 更新纪律, CI, knowledge job, generated, freshness, 认知资产 |
| `DEC-009` | 认知基准仅验证确定性检索覆盖，不替代真实模型评测/独立验收 | accepted | 2026-12-27 | `KNOWLEDGE-INDEX`、`KNOWLEDGE-UPDATE` | — | 2 / 2 | benchmark, 基准, 检索覆盖, 真实模型, 独立验收, 评测, context, 词面 |
| `DEC-010` | E2E 测试注入与隔离数据目录仅限 fixture，不进生产 API | accepted | 2026-12-27 | `UI-TESTING`、`UI-EXPORT`、`UI-BOOKSHELF` | — | 3 / 2 | fixture-only, E2E, tool-jobs, 隔离数据目录, test hook, 生产 API, 坏书, fixture_server |
| `DEC-011` | 前端 SSE 重连策略：overflow 短延迟、closed 手动、onerror 指数退避 | accepted | 2026-12-27 | `UI-SSE`、`ARCH-SSE` | — | 4 / 3 | SSE, SSE_OVERFLOW, closed, onerror, reconnect, 重连, EventSource, 退避, overflow |
| `DEC-012` | HTTP compact/resume 契约与错误映射 | accepted | 2026-12-27 | `HARNESS-COMPACT`、`HARNESS-RESUME` | — | 5 / 4 | compact, resume, checkpoint, POST /resume, PENDING_INPUTS, AGENT_BUSY, 恢复, 待恢复, 压缩 |
| `DEC-013` | 书架坏书 errors 非阻塞警告与消息消毒 | accepted | 2026-12-27 | `UI-BOOKSHELF`、`NOVEL-PATHS` | — | 5 / 4 | 坏书, errors, 书架, bookshelf, 非阻塞警告, list_books, 消毒, BOOK_CORRUPT |
| `DEC-014` | 搜索查询缓存上限与 LRU 淘汰口径 | accepted | 2026-12-27 | `NOVEL-SEARCH-CACHE` | — | 3 / 2 | search, 查询缓存, query cache, LRU, SEARCH_QUERY_CACHE_MAX_ENTRIES, SEARCH_QUERY_CACHE_MAX_MATCHES, 分页, 缓存, search_text |
| `DEC-015` | 架构与实现禁止静默降级/静默状态替换；运行时韧性必须显式设计且可观测 | accepted | 2026-12-28 | `ARCH-NO-SILENT-DEGRADATION` | — | 1 / 3 | 禁止静默降级, 静默状态替换, 工程红线, 可观测, fail-fast, 错误信封 |
| `DEC-016` | 协议启动期归一、跨路由回退持久事件与摘要暖前缀不静默扁平化 | accepted | 2026-12-28 | `LLM-PROTOCOL-RESOLVE`、`LLM-FALLBACK-OBSERVABLE`、`COMPACT-SUMMARY-INTEGRITY` | — | 6 / 2 | 协议归一, CircuitSkip, llm/fallback, lastFallback, warm_prefix, usageEstimated, 摘要 |
| `DEC-017` | 模型选择先写盘后改内存、会话列表/状态读取显式错误与游标失效 cursorStale | accepted | 2026-12-28 | `MODEL-SELECTION-PERSIST`、`SESSION-LIST-ERRORS`、`STATE-READ-ENVELOPE`、`SESSION-CURSOR-STALE` | — | 5 / 2 | model-selection.json, modelSelectionWarning, MODEL_SELECTION_PERSIST_FAILED, list_sessions_report, STATE_READ_FAILED, cursorStale |
| `DEC-018` | remove_rule 全量两阶段预检与先写 rulesUsed 后删 rules.json 提交顺序 | accepted | 2026-12-28 | `NOVEL-RULE-ATOMIC` | — | 1 / 2 | remove_rule, 两阶段预检, rulesUsed, rules.json, 原子提交, 坏书 |
| `DEC-019` | 前端 SSE 异常帧权威重同步而非盲重连、回退与坏数据/模型告警显式可见 | accepted | 2026-12-28 | `UI-SSE-FRAME-INTEGRITY`、`UI-STATE-WARNINGS`、`LLM-FALLBACK-OBSERVABLE`、`SESSION-CURSOR-STALE` | — | 6 / 3 | SSE, 异常帧, scheduleRefresh, llm/fallback, SessionIssuesBanner, modelSelectionWarning, cursorStale |
| `DEC-020` | 删会话父子归属预检前置、artifacts 目录原名无碰撞且先收目录后删父日志 | accepted | 2026-12-28 | `SESSION-ARTIFACT-CLEANUP`、`ARCH-NO-SILENT-DEGRADATION` | — | 3 / 4 | ArtifactStore, delete_session, 目录碰撞, 无碰撞, 两阶段预检, SESSION_DELETE_FAILED, 父子清理 |
| `DEC-021` | 记忆系统 Spec v2：独立 PG+pgvector 统一承载第二层 wiki 与第三层对话混合检索，双作用域与 explicit 保护，验收测试先行 | accepted | 2026-12-28 | `MEMORY-SPEC-V2` | — | 2 / 5 | memory, pgvector, dual-scope, explicit, onnx, bm25, hybrid-search, M0, no-canon, TDD |
| `DEC-022` | 记忆 M1 真实对谈冒烟修复：B 推理预算与 prepared 配置镜像、待向量统计口径、显式写入审批与作用域观测 | accepted | 2026-12-28 | `MEMORY-SPEC-V2` | — | 5 / 2 | memory, M1, real-smoke, reasoning-model, prepared-call, stats, explicit |
| `DEC-023` | 记忆系统 V3 新增架构：原话证据链、wiki 混合检索 search_wiki、重要度/复习强化/可逆休眠（schema v2 迁移） | accepted | 2026-12-28 | `MEMORY-V3-LIFECYCLE` | — | 15 / 5 | memory, V3, provenance, wiki-search, review, dormancy, schema-v2, real-dialogue |
| `DEC-024` | 记忆管理员独立 Agent 系统：独立会话/入口/提示词/工具、可恢复遗忘、写前确认预览与 Schema v3 修订 actor | accepted | 2026-12-29 | `MEMORY-ADMIN-AGENT` | — | 20 / 9 | memory, memory-admin, agent, schema-v3, approval, reversible-retire, real-dialogue, no-physical-delete |
| `DEC-025` | Pythonic 模块解耦与边界整理：共享叶子契约、懒加载包入口、facade/lifecycle 拆分与 memory_admin 端口 | accepted | 2026-12-29 | `ARCH-LAYERS`、`MEMORY-ADMIN-AGENT` | — | 19 / 5 | architecture, pythonic, decoupling, lazy-import, ports-and-adapters, module-boundaries, memory-admin |
| `DEC-026` | 记忆系统去 PostgreSQL/pgvector/ONNX，迁移到 SQLite + FTS5 关键词检索（Schema v4） | accepted | 2026-12-29 | `MEMORY-SQLITE-FTS` | — | 8 / 3 | memory, sqlite, fts5, migration, decision, 记忆 |
| `DEC-027` | 记忆摄入改为事件驱动 + 偏移游标（Schema v5），修复默认冷却存储并建立生产路径集成测试 | accepted | 2026-12-29 | `MEMORY-EVENT-INGEST-V5` | — | 11 / 5 | memory, ingest, event-driven, schema-v5, cooldown, decision, 记忆 |
| `DEC-028` | 检索路线重定：废止 FTS5 关键词索引与 embedding 方案，采用客观结构化字段 + 模型理解问题 | accepted | 2026-12-29 | — | — | 15 / 4 | memory, retrieval, fts5, embedding, structured-memory, decision, 检索, 决策 |
| `DEC-029` | 按设计报告 v2 实施 T2-2/T2-3/T3-1–T3-7/T4-1：Schema v7 画像/书本提示词/压缩任务/删除清理/改名与事件等待 | accepted | 2026-12-29 | `MEMORY-V7-PIPELINE`、`HARNESS-EVENT-WAIT` | — | 31 / 3 | memory, schema-v7, profile, book-prompt, compaction, deletion, rename, harness, decision |
| `DEC-030` | T3-8 mimo-only 真实校准：B 提示词 v0.4（画像与显式页同步、反哺只写读者侧） | accepted | 2026-12-29 | `MEMORY-V7-PIPELINE` | — | 5 / 3 | memory, calibration, prompt, profile, book-prompt, mimo, decision |
| `DEC-031` | Schema v8 独立记忆点与书本提示词反哺去时间门槛（T3-8 收口） | accepted | 2026-12-29 | `MEMORY-POINTS-V8`、`MEMORY-V7-PIPELINE` | — | 21 / 8 | memory, schema-v8, memory-points, prompt-feedback, admin, decision |
| `DEC-032` | AI 编码审查整改：P0 单一 fold 与替身出生产包、P1 收窄宽泛捕获与反射探测、P2 常量与测试整改 | accepted | 2026-12-29 | `AI-REVIEW-REMEDIATION-V1` | — | 17 / 2 | review, harness, memory, architecture, remediation |
| `DEC-033` | 暂缓项施工（二）：create_app 同文件拆私有函数、工具助手合并、JSON 解析统一、B 提示词档1去重升 v0.6 | accepted | 2026-12-29 | `AI-REVIEW-REMEDIATION-V2` | — | 15 / 4 | review, remediation, memory, harness, local, prompts |
| `DEC-034` | 完成剩余暂缓项并审计全部 except-pass：去反射/去盲睡/补日志；42 个大函数与提示词档 2 仍未做 | accepted | 2026-12-30 | `AI-REVIEW-REMEDIATION-V3` | — | 3 / 2 | review, remediation, memory, harness, local, logging |
| `DEC-035` | 全仓 ≥120 行函数清零（43→0）：等价拆分记忆/书友/本地/harness 函数、不新增注释，事件校验改分发表；提示词档 2/真模型校准/前端/提交仍未做 | accepted | 2026-12-30 | `AI-REVIEW-REMEDIATION-V4` | — | 6 / 5 | review, remediation, harness, memory, refactor |
| `DEC-036` | 按招聘要求收尾：只读 MCP server + 只读记忆基类抽取 + 对外展示包（README/截图/portfolio/LICENSE） | accepted | 2026-12-30 | `MCP-READONLY-SERVER-V1` | — | 10 / 1 | mcp, agent, portfolio, readme, log, remediation |
| `DEC-037` | BookFriend 接入云端订阅（Phase 1）：双供给路由、设备码/服务令牌、动态令牌适配与供给隔离 | accepted | 2026-12-31 | `LOCAL-CLOUD-SUPPLY-V1` | — | 12 / 4 | cloud, subscription, BYOK, device-code, service-token, supply-isolation, local, routing |

## 8. 理解基准

| ID | 任务 | 期望契约 | 期望决策 | 期望文件 | 期望测试 |
|---|---|---|---|---|---|
| `BENCH-EVAL-ERROR` | 评测器的 run_case 把模型/适配器错误回合误报成 timeout；修复后这类回合应返回 status=error 且 error 含 code 与 message，CONTENT_REFUSED 自动重试进行中不能提前结束，只有真正挂起、无输出且无 lastTurnError 才判 timeout。 | `NOVEL-EVAL` | `DEC-004` | `src/bookfriend/novel_app/eval.py` | `tests/acceptance/test_eval_case_contracts.py` |
| `BENCH-NOVEL-JUNCTION` | 真实 junction 测试暴露书库路径包含漏洞：书内章节目录或元数据文件指向数据目录外时仍被读取；需要按越界位置返回 STORAGE_ERROR、INVALID_BOOK_ID 或 BOOK_CORRUPT，list_books 把坏书归入 errors 且不跟随链接，清理时保留链接 artifact。 | `NOVEL-PATHS` | `DEC-005` | `src/bookfriend/novel/store.py`、`src/bookfriend/novel/search.py` | `tests/acceptance/test_novel_link_escape_contracts.py` |
| `BENCH-SSE-RECONNECT` | 修复前端 SSE 重连：收到 SSE_OVERFLOW 时警告并短延迟自动重连，用新 snapshot 恢复视图且旧帧不污染；closed 停止自动重连并显示可手动重新连接；onerror 按 1s 到 8s 指数退避重连。 | `UI-SSE` | `DEC-011` | `frontend/src/features/thread/useThread.ts`、`frontend/src/features/thread/threadReducer.ts`、`frontend/src/features/thread/stream.ts` | `frontend/tests/features/ThreadConnection.test.tsx` |
| `BENCH-APPROVAL-QUIET` | 审批拒绝 APPROVAL_REJECTED 应是安静“已拒绝”而非红色失败：ToolCard 默认折叠、展开只显示中文未执行说明且不暴露内部码，Markdown 导出同样显示已拒绝，原始 JSON 导出保留协议码；TOOL_ABORTED 在 Markdown 导出仍按失败显示。 | `UI-APPROVAL`、`UI-EXPORT` | `DEC-003` | `frontend/src/components/tool/ToolCard.tsx`、`frontend/src/lib/toolPresentation.ts`、`frontend/src/features/thread/sessionExport.ts` | `frontend/tests/features/ToolCard.test.tsx`、`frontend/tests/lib/sessionExport.test.ts` |
| `BENCH-COMPACT-RESUME` | 手动压缩 compact 成功后只写一次 checkpoint 并让后续对话继续；同时明确 resume 的 HTTP 契约：缺失会话返回 404 SESSION_NOT_FOUND、无待恢复输入返回 200 resumed=false、运行中返回 409 AGENT_BUSY 且不破坏运行，空闲有 pending 时 submit 返回 PENDING_INPUTS，不能自动续跑。 | `HARNESS-COMPACT`、`HARNESS-RESUME` | `DEC-012` | `src/bookfriend/local/runtime.py`、`src/bookfriend/local/runtime_support.py`、`src/bookfriend/local/server.py` | `tests/acceptance/test_http_compact_resume_contracts.py` |
| `BENCH-BOOKSHELF-BADBOOK` | 书架遇到坏书时不能整体加载失败：后端 list_books 跳过坏书并放进 errors，前端在书架顶部显示 role=status 的非阻塞警告（标题、数量与消毒后的 message），全部坏书时仍保留上传入口，正常书可打开和移除，且不泄露路径或 JSON。 | `UI-BOOKSHELF` | `DEC-013` | `frontend/src/features/novel/BookshelfPage.tsx`、`frontend/src/features/novel/NovelApp.tsx` | `frontend/tests/features/NovelApp.test.tsx`、`frontend/e2e/integrity.spec.ts` |
| `BENCH-SEARCH-CACHE` | 搜索查询缓存需要上限：默认最多 8 条查询、单查询最多缓存 100_000 个匹配行号，超出条目按 LRU 淘汰并把命中提为最近；超过单查询匹配上限的结果不入查询缓存但仍复用行缓存，翻页结果仍正确，章节文件变化后缓存失效并保留 BOOK_CORRUPT 校验。 | `NOVEL-SEARCH-CACHE` | `DEC-014` | `src/bookfriend/novel/cache.py`、`src/bookfriend/novel/search.py` | `tests/acceptance/test_search_query_cache_contracts.py` |
| `BENCH-KNOWLEDGE-UPDATE` | 改动代码或契约后必须同步更新契约、决策、测试与验证快照，并运行 project knowledge 的 update 重建生成物、check 校验；CI 的 knowledge 门禁只跑 check，生成的索引、地图与 manifest 不允许手改。 | `KNOWLEDGE-UPDATE` | `DEC-008` | `docs/project/contracts.json`、`AGENTS.md`、`docs/project/README.md` | `tests/acceptance/test_project_knowledge_contracts.py` |
| `BENCH-INTERNAL-TOOLJOBS` | tool-jobs 通知被当成真实用户消息显示在线程和 Markdown 导出中，还会污染会话标题；9 类内部用户来源应统一隐藏（前端隐藏集合含 tool-jobs），人类与助手消息保留，原始 JSON 导出仍保留协议字段。 | `HARNESS-SOURCES`、`UI-EXPORT` | `DEC-002` | `src/bookfriend/harness/session/events.py`、`frontend/src/lib/messages.ts`、`frontend/src/features/thread/sessionExport.ts` | `tests/acceptance/test_message_source_classification.py`、`frontend/tests/lib/helpers.test.tsx`、`frontend/e2e/integrity.spec.ts` |
| `BENCH-NO-SILENT-DEGRADE` | 修复架构中的静默降级与静默状态替换：规则删除 remove_rule 遇到坏书不能跳过留下悬空 rulesUsed，会话列表坏文件要通过 errors 报告，状态读取失败要返回 STATE_READ_FAILED 错误信封，遵循禁止静默降级不变量。 | `ARCH-NO-SILENT-DEGRADATION`、`NOVEL-RULE-ATOMIC` | `DEC-015` | `src/bookfriend/novel/store.py` | `tests/acceptance/test_novel_rule_atomic_contracts.py` |
| `BENCH-FALLBACK-COMPACT` | 跨模型回退与熔断跳过 CircuitSkip 要持久化 llm/fallback 事件并在 lastFallback 暴露；LlmSummarizer 压缩摘要默认 warm_prefix 保留角色结构且不携带 tools，不可重放或超预算抛 CompactionError，usageEstimated 纳入 usage 汇总。 | `LLM-FALLBACK-OBSERVABLE`、`COMPACT-SUMMARY-INTEGRITY` | `DEC-016` | `src/bookfriend/harness/compaction/summarizer.py`、`src/bookfriend/harness/llm/fallback.py` | `tests/acceptance/test_fallback_usage_compaction_contracts.py` |
| `BENCH-MODEL-SELECTION` | 模型选择 model-selection.json 持久化失败要抛 MODEL_SELECTION_PERSIST_FAILED 且内存路由不变，读坏文件返回 modelSelectionWarning；select_model 先写盘后改内存。 | `MODEL-SELECTION-PERSIST` | `DEC-017` | `src/bookfriend/local/runtime_routing.py` | `tests/acceptance/test_local_state_observability_contracts.py` |
| `BENCH-MEMORY-SPEC-V2` | 实现书友记忆系统 Spec v2：PostgreSQL+pgvector 统一承载第二层 wiki 与第三层对话混合检索，双作用域 user/book、explicit 保护、JSONL 游标对账（turn_index 单调）、本地 ONNX 向量与重排、BM25/RRF 与 /api/memory 可观测接口。 | `MEMORY-SPEC-V2` | `DEC-021` | `docs/memory-coding-spec.md` | `tests/acceptance/test_memory_p11_foundation_contracts.py` |
| `BENCH-MEMORY-V3` | 为书友记忆系统新增 V3 长期记忆能力：B 抽取将原话证据链 evidence_message_ids 与 importance 写入 memory_wiki_evidence，新增只读工具 search_wiki 做 wiki 页向量+BM25+RRF+rerank 混合检索，实现重要度/访问强化/指数衰减与 auto 页可逆休眠与检索唤醒，并提供 PostgreSQL schema v1→v2 幂等迁移。 | `MEMORY-V3-LIFECYCLE` | `DEC-023` | `src/bookfriend/novel_app/memory/review.py`、`src/bookfriend/novel_app/memory/wiki_search.py` | `tests/acceptance/test_memory_v3_lifecycle_contracts.py` |
| `BENCH-MEMORY-ADMIN-AGENT` | 实现独立于书友对话系统的记忆管理员 AI Agent：新增独立入口与管理员会话，对长期记忆页做查看、修改、合并、可恢复遗忘、恢复与回退，写操作经确认预览与审批，记忆管理员对话不进入书友检索与后台抽取，并完成 PostgreSQL schema v3 修订 actor 迁移。 | `MEMORY-ADMIN-AGENT` | `DEC-024` | `src/bookfriend/novel_app/memory_admin/tools.py`、`docs/memory-admin-architecture.md` | `tests/acceptance/test_memory_admin_contracts.py` |
| `BENCH-MEMORY-SQLITE` | 把记忆系统从 PostgreSQL/pgvector 与本地 ONNX 向量重排迁移到 SQLite 单文件 + FTS5 关键词检索（Schema v4），删除 vectorize 接口与向量字段并修复复习候选窗口 | `MEMORY-SQLITE-FTS` | `DEC-026` | `src/bookfriend/novel_app/memory/sqlite_repo.py`、`docs/memory-sqlite-migration.md` | `tests/acceptance/test_memory_sqlite_contracts.py`、`tests/acceptance/test_memory_p14_retrieval_contracts.py` |

基准只衡量 `context --task` 的确定性检索覆盖（L1 契约/决策、L2 文件/测试），不代表真实模型答题质量。

## 9. 更新协议

每次改动代码、测试、契约、决策或影响生成物的配置后，按顺序完成：

1. **相关更新**：行为/接口/边界变化 → 更新对应 owner 文档与 `docs/project/contracts.json`；取舍变化 → 追加 `docs/project/decisions.json`（旧条标 `superseded`）；测试/验证变化 → 更新测试与 `docs/verification.md`；重要任务 → 更新 `benchmark-cases.json`。
2. **刷新事实层**：`python -m tools.project_knowledge update`（重建本目录三个生成物并全量校验；失败不写入）。
3. **校验**：`python -m tools.project_knowledge check`，再按改动面运行相关测试（`pytest`、`pnpm test`/`pnpm lint` 等）。
4. **提交前**：`git status` 确认生成物已纳入本次变更且没有 `.env`/`data/`/日志/临时上下文包；`git diff --check`。

- 只读校验/CI：`python -m tools.project_knowledge check [--json]`；CI `knowledge` job 运行 `check`。
- 定位与影响：`find`、`module`、`symbol`、`impact <path-or-symbol>`、`impact --changed`；任务上下文：`python -m tools.project_knowledge context --task "<任务>" --output <仓库外路径>`。
- 生成物不含时间戳、绝对路径或 git 提交号，Windows/Linux 输出一致（换行归一为 LF）；禁止手改，`check` 以逐字节（换行归一）比对新鲜度。

## 10. 已知边界

- **静态索引，不是程序分析器**：Python 调用边基于 AST 名字/导入/类方法/局部变量类型推断；前端是声明/导入/词法调用与 JSX 引用匹配（非 TS 类型检查器）。动态分派、反射、HOC、重导出链、模板字符串内的调用可能漏边。
- **契约与决策靠人维护**：`check` 能验证 schema、锚点、模式命中、引用、链接、基准与生成物新鲜度，不能判断“新行为是否应该登记契约”或测试断言是否足够。
- **测试映射基于直接导入**：辅助模块/全局 setup/动态导入不会自动关联；跨层 E2E 通过契约 `tests` 显式登记；`testTargets` 不是覆盖率证明。
- **不索引敏感或生成数据**：`.env`、`data/`、`logs/`、`node_modules`、`src/bookfriend/local/web/` 构建产物与缓存不进入事实层；`frontend/e2e/fixture_server.py` 只作为测试文件出现在指纹/测试清单，不产模块符号。
- **匹配是词面检索**：`context`/`find` 基于 ASCII 词与中文二元组，不理解同义词/隐式语义；拿到包后仍须阅读链接的精确代码/文档并用测试验证。
