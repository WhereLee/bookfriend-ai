# Bookfriend AI

Bookfriend 的独立 Python AI 服务与 Agent 运行时：负责会话事件流、Agent 循环、工具/领域插件、上下文压缩、mux WebSocket 推送、知识与配额适配。Java 平台（账号/归属/配额核心）和 React 前端是独立仓库；本服务只消费网关签名上下文或可选 `Principal`，不实现登录、JWT 或 Session Cookie。

## 架构分层

| 目录 | 职责 |
|---|---|
| `src/bookfriend/harness/` | 通用 Agent harness：会话 append-only 事件/JSONL、projection、mux 协议、AgentLoop、LLM 适配、工具管线、压缩、jobs/subagent、meter。不得导入业务/应用层。 |
| `src/bookfriend/app/` | Bookfriend 应用装配：`compose.py`、`runtime.py`（`ProductionHarness` / `BookSessionRuntime`）、`turn_coordinator.py`、`turn_hooks.py`、`gateway_principal.py`、HTTP 路由、旧数据导入、引用与探针。 |
| `src/bookfriend/domains/` | 领域包（novel/web/smoke）的工具与 prompt 贡献。 |
| `src/bookfriend/`（顶层） | 书籍库、知识库、阅读档案、证据校验、journal、配额与用量等 Bookfriend 能力。 |
| `src/novel_harness/` | 模型/provider 配置与书籍只读模型。 |

边界由 `src/bookfriend/architecture.py` 与 `tests/test_architecture_layers.py` 静态检查（`harness` 不得依赖业务/应用层）。共享帧/投影契约见 `src/bookfriend/harness/api/protocol.py`、`src/bookfriend/harness/api/contract.py` 与 `tests/fixtures/V1-06-contract.json`；前端仓库 `bookfriend-web` 持有同版本 fixture，修改须双端同步。

## 快速开始

要求 Python >= 3.10（CI 使用 3.12；本地验证过 3.13）。本机 4C8G/40G 单机部署、几十到一两百在线、峰值几十并发 turn。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # 填入模型 key；.env 不要提交或外泄
bookfriend --host 127.0.0.1 --port 8000
# 或：PYTHONPATH=src python -m bookfriend --host 127.0.0.1 --port 8000
```

若本机曾以 editable 方式安装过其他工作副本，先用 `python -c "import bookfriend; print(bookfriend.__file__)"` 确认实际加载路径；必要时重新 `pip install -e ".[dev]"`，或设置 `PYTHONPATH=src` 从当前工作区启动。

健康检查：`GET /api/health`（或 `/health`）；指标：`GET /api/metrics`。前端构建产物可通过 `BOOKFRIEND_WEB_DIST` 指向，或复制到 `dist-web/`，由本服务在非 API 路径做 SPA fallback。

## 测试与检查

```bash
python -m pytest tests -q
ruff check src/bookfriend src/novel_harness tests
python -m compileall -q src tests
```

测试默认使用 scripted/fake LLM 与 fake quota，不调用真实付费 API；live LLM 测试按环境跳过。前端测试在 `bookfriend-web` 仓库执行（`npm test`、`npx tsc --noEmit`、`npm run build`）；E2E 需要启动后端与种子数据，不在默认测试中运行。

## 配置

全部环境变量示例见 [.env.example](.env.example)，常用分组：

- **模型**：`MIMO_*`、`DEEPSEEK_*`（key/base_url/timeout/retries）、`BOOKFRIEND_MODEL`、`BOOKFRIEND_FALLBACK_MODEL`、`BOOKFRIEND_PROTOCOL`、`BOOKFRIEND_PROTOCOL_FALLBACK`、`BOOKFRIEND_MAX_OUTPUT_TOKENS`、`BOOKFRIEND_TIME_BUDGET_S`。
- **配额/计费**：`BOOKFRIEND_QUOTA_ENABLED`、`BOOKFRIEND_CORE_BASE_URL`、`BOOKFRIEND_QUOTA_REQUIRE_CONTEXT`、`BOOKFRIEND_QUOTA_FAIL_OPEN`、续期/超时/重试参数。启用后由 `TurnCoordinator` 在提交→idle 的完整窗口内只结算一次；每条 `clientMessageId` 幂等拒绝重复提交。
- **内部鉴权**：`BOOKFRIEND_INTERNAL_AUTH_SECRET`（与网关/core 共用 HMAC 密钥）、`BOOKFRIEND_INTERNAL_AUTH_MAX_BODY_BYTES`（默认 96 MiB；超过 1 MiB 的 body 自动落盘缓冲，按 Streaming 方式增量计算 SHA-256 并 replay，超限返回 413）。
- **会话/容量**：`BOOKFRIEND_MAX_CACHED_RUNTIMES`、`BOOKFRIEND_MAX_CACHED_READS`、`BOOKFRIEND_SESSION_CACHE_TTL_S`、`BOOKFRIEND_SESSION_LOCK_STRIPES`（默认 256）、`BOOKFRIEND_MAX_ACTIVE_TURNS`（默认 32）、`BOOKFRIEND_MAX_ACTIVE_TURNS_PER_USER`（默认 4）、`BOOKFRIEND_JOB_LIMIT`。
- **mux/流式**：`BOOKFRIEND_MUX_MAX_STREAMS`、`BOOKFRIEND_MUX_OUTBOX_MAX`（持久/控制帧队列上限，默认 256）、`BOOKFRIEND_MUX_LIVE_OUTBOX_MAX`（瞬态 live 队列上限，默认 64）、`BOOKFRIEND_STREAM_PROGRESS_MS`（live 采样间隔，默认 250ms）。
- **Journal/知识投影**：`BOOKFRIEND_JOURNAL_PROJECTION`（默认 `on`；`off` 回滚：不入队、不 reconcile、不归档/重建、回填 CLI apply 拒绝，GET 会话 journal/overview 仍可读，删除会话仍清理条目；已有 journal/state/archive 保留不删）。
- **数据/日志**：`BOOKFRIEND_LIBRARY_ROOT`（默认 `data/library`；其父目录同时作为 sessions/settings/backups 的 root）、`BOOKFRIEND_WEB_DIST`、`BOOKFRIEND_LOG_LEVEL`、`BOOKFRIEND_LOG_FILE`。

### Journal 投影、回填与回滚（运维）

- **写入链路**：会话事件仍以 `<data>/harness/sessions/` JSONL 为唯一事实来源。每个 turn 收口（`turn/end` 已 flush/fsync）后，`_on_status("idle")` 异步把 `(book_id, session_id)` 入队，单后台 worker 按 `byte_offset` 从会话文件尾部增量投影，写入 `knowledge/journal.jsonl`（`knowledge/journal-projection.json` 为原子写游标状态）。记录所有已收口 turn（含 `cancelled`/`error`/legacy failed 的 status/error），排除 `origin=subagent` 或带 `parent_session` 的子会话；`consolidate` 时由 librarian 过滤只整理 `ok/ask/refused`。`GET /api/sessions/{id}/journal` 与落盘共用同一纯投影函数，读取不写盘；启动不扫描、`GET` 不写盘。
- **一致性触发**：`POST /api/books/{id}/knowledge/consolidate` 会在整理前同步按书 reconcile（清理 tombstone 遗留、归档旧指纹、补漏、修 cursor、写状态、对 `KnowledgeDB` 合并 sync 一次）；替换正文成功并释放替换锁后同步 reconcile 换语料（旧指纹 active 条目归档到 `knowledge/journal-archive/<fingerprint>.jsonl`，不丢历史；按新指纹重建 active；修复 `librarian.json.last_journal_id` 若指向被移条目）。删除会话在删除请求内同步清理该会话 journal 条目并修复 cursor。
- **保留策略**：默认全量保留，不自动裁剪；归档文件只追加（按指纹分文件，同指纹按 id 去重）。需要清理/压缩时停服备份 `knowledge/journal.jsonl`、`journal-archive/`、`journal-projection.json` 后再处理，勿手改 active journal 绕过状态。
- **回填（显式、离线，不调用 LLM/不联网）**：先停服（单进程单 writer；回填 CLI 不要与在线服务并发写同一书），执行 dry-run 核对再 apply；仅运行依赖即可（无需 pytest/dev 包）：

```bash
# 只读预演：按书输出将新增/已存在/将归档/跳过数量，不写任何文件（无书/库不存在时输出 0 且退出 0）
PYTHONPATH=src python -m bookfriend journal backfill --dry-run
# 按书回填或全部书；--batch 控制每批会话数（每批一次批量 append+一次 fsync 与状态原子写）
PYTHONPATH=src python -m bookfriend journal backfill --book <book_id> --batch 50
PYTHONPATH=src python -m bookfriend journal backfill
# 机器可读汇总
PYTHONPATH=src python -m bookfriend journal backfill --dry-run --json
# 指定非默认书库
PYTHONPATH=src python -m bookfriend journal backfill --library-root /data/library
```

  生产 `data/` 为空时 `journal.jsonl` 不会创建，dry-run/回填正常输出 0；已有 legacy 会话先由新版本启动一次 `bootstrap` 导入（既有行为，不写 journal），再回填；`knowledge/journal-archive/` 与 `journal-projection.json` 均在对应书 `knowledge/` 下。
- **回滚**：设置 `BOOKFRIEND_JOURNAL_PROJECTION=off` 重启服务（或回退镜像），不删除 `journal.jsonl`/状态/归档/`librarian.json`；重新开启后 reconcile/回填按 durable 事件幂等补齐。状态文件损坏或缺失时自动从 durable 事件全量重建（`journal` 丢失也会由完整性校验触发重建）。
- **单进程限制**：投影、游标状态、归档与删除清理都在单个 Python 进程内串行（进程内写锁）；不支持多 worker 并写同一书；在线只读 GET 不触发补偿，后台泵略滞后时 `overview.journal` 可能短暂偏小，可用 consolidate 或停服回填强制对齐。归档不丢历史但会随换语料增长；多进程/跨机锁不在本轮范围。

## 运行模型与部署边界

- **单进程状态**：会话 runtime、写租约、nonce、配额续期线程、活跃 turn 准入都在进程内，**必须单 worker 运行**（`uvicorn` 不要开多 worker；多 worker 需要共享会话/租约/nonce 与 WS 粘性路由，属于未完成范围）。
- **认证边界**：网关负责 JWT/账号/归属/配额；Python 只校验网关内部 HMAC 与透传签名上下文（`X-Bookfriend-Context` / `X-Bookfriend-Context-Signature`）。mux 的作者/归属校验通过 `HarnessSessionService` 的 authorizer 与可选 `Principal` 完成；`app/gateway_principal.py` 负责网关身份 ↔ `Principal`/`user_id` 适配，harness 不感知网关认证细节。
- **持久化**：append-only JSONL 位于 `<root>/harness/sessions/`；删除写 tombstone；投影是事件纯 fold。`data/`、`.env`、密钥不进仓库。
- **流式**：生产路径 `assistant/stream` 不落盘，以 `live` 瞬态帧推给声明 `open.live: true` 的已 accept stream；live 可合并/可丢，持久 `assistant/message` 为准。mux outbox 对持久/控制帧（open/item/end/error）优先；live 洪泛不会挤掉它们。持久帧自身超限时主动关闭慢消费者触发重连/快照 repair，并计入 `/api/metrics` 的 `mux` 计数。
- **知识/Journal**：`/api/sessions/{id}/journal` 从 durable 事件实时投影（不写盘）；`knowledge/journal.jsonl` 由单后台 worker 在 turn 收口后异步增量投影（`BOOKFRIEND_JOURNAL_PROJECTION=on` 默认开启，`off` 可回滚），`consolidate` 前按书 reconcile，删除会话/替换语料同步清理或归档并修复 librarian cursor；回填/回滚见上文「Journal 投影、回填与回滚（运维）」。
- **失败语义**：配额结算发生在 Agent idle 后的唯一 `SETTLING` 状态；取消/关闭/删除/替换/模型切换/超时都经 `TurnCoordinator` 与 runtime close 收口，不重复结算。提交的 `clientMessageId` 持久化在 `user/message` 与 inbox 事件中，重启后可拒绝重复 ID；取消发生在配额预占阶段时消息未接受，可用同 ID 重试。

### Docker（可选，本地未验证）

仓库提供最小 `Dockerfile`（非 root、`python -m bookfriend --host 0.0.0.0`、数据挂载 `/data`）。构建与运行示例：

```bash
docker build -t bookfriend-ai .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env \
  -e BOOKFRIEND_LIBRARY_ROOT=/data/library \
  -v "$PWD/data:/data" \
  -v "$PWD/../bookfriend-web/dist:/app/dist-web:ro" \
  bookfriend-ai
```

> 本机无 Docker 守护进程，镜像构建/运行未在本轮验证；若接入生产 compose，需要与网关处于同一 Docker 网络并将 `PYTHON_AI_BASE_URL` 指向 `http://bookfriend-ai:8000`。当前 `bookfriend-platform` 生产 compose 未定义 `python-ai` 服务（现有部署把 Python 放在 compose 外/宿主可达地址），该变更属于跨仓库部署决策，需单独确认。

## 安全与数据

- 不输出、不提交 `.env`/密钥；日志避免打印模型 key。
- 不可信内容（书正文、Wiki/卡片、记忆、检索/网页、工具结果）进入 prompt 时按数据块隔离并声明优先级；工具结果不得覆盖系统规则或工具权限（见 `src/bookfriend/prompts.py`、`domains/novel/pack.py` 与安全测试）。
- 引用/证据只允许来自本轮实际读取的 span；证据校验与会话事件绑定（`src/bookfriend/evidence.py`、`app/citations.py`）。
- 正则查询走 `src/novel_harness/safe_regex.py` 的无回溯实现；超过 200 字符的模式拒绝。

## 目录速查

```text
src/bookfriend/app/          组合根、runtime、turn 协调/钩子、路由、证据策略
src/bookfriend/harness/      agent/session/projection/api/llm/tools/compaction/jobs/subagent
src/bookfriend/domains/      novel/web/smoke 领域包
src/bookfriend/              library/knowledge/evidence/journal/quota/usage/metrics 等
src/novel_harness/           provider 配置、书籍读取与安全正则
tests/                       pytest 与 V1-06-contract.json
```

更细的仓库约定见 `AGENTS.md`、`src/bookfriend/harness/AGENTS.md`；调度/配额/知识链路的详细设计与边界记录在仓库根目录外的 `.team/` 过程文档中。
