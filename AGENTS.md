# Bookfriend AI 指南

本仓库是 Bookfriend 的独立 Python AI 服务与 Agent 运行时。Java 平台和 React 前端是独立仓库，不在本仓库内；本仓库不依赖它们启动、开发或测试。

## 项目结构

- `src/bookfriend/server.py`：FastAPI 服务入口、HTTP/WS 路由、中间件、本地书籍/知识/健康接口
- `src/bookfriend/__main__.py`：`bookfriend` 启动入口
- `src/bookfriend/app/`：应用装配
  - `compose.py`：组合根
  - `settings.py`：环境配置
  - `runtime.py`：`ProductionHarness`，会话运行时、模型路由、持久化、旧数据导入
  - `routes.py`：生产会话/模型 HTTP 路由
  - `legacy.py`、`citations.py`、`probe.py`
- `src/bookfriend/harness/`：Agent 运行时、会话事件流、projection、mux 协议、上下文压缩、LLM 适配、工具、子 Agent、jobs、知识策略、评测（详见 `src/bookfriend/harness/AGENTS.md`）
- `src/bookfriend/domains/`：novel/web/smoke 领域包
- `src/bookfriend/library.py`、`ingest.py`、`book_map.py`、`memory.py`、`reader.py`、`profile.py`、`knowledge.py`、`knowledge_db.py`、`librarian.py`、`prior_selection.py`、`evaluation.py`、`evidence.py`：书籍、知识库、阅读档案与评测
- `src/bookfriend/internal_auth.py`：可选内部 HMAC 验签（供外部 gateway 集成使用）
- `src/novel_harness/`：模型/provider 配置与基础书籍模型
- `tests/`：pytest 测试与 fixtures
- `tests/fixtures/V1-06-contract.json`：HTTP/WS/投影契约 fixture

## 常用命令

从仓库根目录运行：

```bash
python -m pytest -q
ruff check src/bookfriend src/novel_harness tests
python -m compileall -q src tests
```

启动本地服务：

```bash
bookfriend --host 127.0.0.1 --port 8000
# 或
PYTHONPATH=src python -m bookfriend --host 127.0.0.1 --port 8000
```

本地默认通过 `.env` 读取模型 API key；`.env` 与 `.env.deepseek.bak` 不提交、不输出内容。

## 关键约束

- 会话持久化为 append-only JSONL（`data/harness/sessions/`）；删除用 tombstone；旧会话通过 `app/legacy.py` 导入。
- 会话事件与投影是纯 fold 关系；`harness/api/protocol.py` 的帧格式、错误码、projection key/stateVersion 是对外契约。
- 原文证据与引用只来自本轮实际读取的 span；不要绕过 `evidence.py` 的校验。
- `internal_auth.py` 仅在配置 `BOOKFRIEND_INTERNAL_AUTH_SECRET` 时启用，普通本地开发不需要设置。
- `BOOKFRIEND_WEB_DIST` 可选指向构建好的前端静态目录；前端源码在独立仓库 `bookfriend-web`，本仓库不需要它即可运行 API/测试。
- 不恢复大篇幅 wiki/过程文档/注释块；以代码、测试和本指南为准。
- 不随意修改 `data/` 运行时数据、`target/`、`dist/` 或提交密钥。

## 工作方式

1. 先用 `rg` / `git grep` 定位入口和调用链，再读相邻测试。
2. 修改后至少运行受影响的 pytest；高风险区域跑完整 `python -m pytest -q` 和 ruff。
3. 跨语言/前端契约变化通过独立集成流程验证，不在本仓库测试里启动 Java 或前端。
4. 除用户明确要求外不要执行 `git commit` / `git push`。

## 通用 harness 边界与性能设置

- `harness/` 是通用 Agent harness：会话事件/持久化、投影、mux 协议、AgentLoop、LLM 适配、工具管线、压缩、jobs/subagent。`app/`、`domains/`、`library`/`knowledge`/`evidence`/`legacy`/`quota` 是 Bookfriend 适配层。
- 通用能力只放在 `harness/`；业务耦合放适配层。不要把 Java 平台的登录、JWT、账号、会话归属、配额规则复制进 Python；认证边界仍是网关，Python 只消费网关注入的签名上下文。
- 新会话默认从轻量目录/摘要冷加载，冷会话按需激活；`_runtimes`、`_read_handles` 有 LRU 上限，活跃 turn 与 WS 订阅不会被淘汰。
- 配额网络调用不持全局 harness 锁；Agent 回到 idle 的状态回调不持 Agent 锁做网络收口；提交容量默认全局 32、每用户 4（`BOOKFRIEND_MAX_ACTIVE_TURNS*`）。
- 事件推送按会话订阅、outbox 有界、单连接 stream 有上限。生产路径中间流以 `live` 瞬态帧推送（open 时 `live: true` 协商）并合并到前端 `activeTurn` overlay，不再写入 `assistant/stream` 持久事件；`BOOKFRIEND_STREAM_PROGRESS_MS` 控制采样间隔。
- `app/turn_hooks.py` 的 `TurnHooks` 注入 quota/evidence policy；`harness.api.principal.Principal` 可作为授权主体，默认仍由网关/owner 约束，不引入登录。
- 相关配置见 `.env.example`；单 Python 进程仍依赖进程内会话/租约/nonce，未做多 worker 共享状态。
