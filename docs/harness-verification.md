# 通用 Harness 验证记录（feat/local-single-user）

验证日期：2026-12-18 / 2026-12-19（Asia/Shanghai）。验证对象：本地单用户通用 Agent harness（`src/bookfriend/harness/` + `src/bookfriend/local/`），基线 `904216a` 加上本轮改动。标准与数字见 [harness-standards.md](harness-standards.md)。

这份记录回答三个问题：**自动测试覆盖了什么、真实模型/浏览器实际跑通了什么、还有哪些明确边界**。它不是“零缺陷”或“生产可用”承诺；范围是本地单用户 harness。

## 1. 自动测试

```bash
python -m pytest tests -q
```

本轮结果：**682 passed**（35.31s，2 个第三方 `websockets` DeprecationWarning，无失败）。此前基线为 670 个；本轮新增：

- `tests/test_local_http_provider.py`（11 个）：本机回环起一个真实 HTTP/SSE 的 OpenAI Chat Completions 假 provider，经 `LocalRuntime` 走真实的 `OpenAIChatAdapter`、`HttpTransport`、HTTP/重试/回退/审批/工具链路，不访问外网、不调用付费 API。
- `tests/test_local_scale.py`（1 个）：10,000 事件会话的启动、列表、首读、缓存读与增量重算预算。

新增故障矩阵（`tests/test_local_http_provider.py`）：

| 场景 | 验证行为 |
|---|---|
| SSE 工具调用 + 审批 | 真实 HTTP 请求带 `Authorization`/`model`/`stream`/工具 schema；`pendingApprovals` → `allow_once` → 工具执行 → 第二次请求带 tool message → 最终回答/展示卡/usage |
| HTTP 500 后重试成功 | 同路由重试（`max_retries=1`），出现 `llm/retry`，最终成功 |
| 瞬态 500 耗尽重试 → 回退 | 主路由失败后真实请求备用 provider，回答与 usage 来自备用路由 |
| HTTP 401 终态错误 | 不触发回退；SSE `error` 为 `AUTH`、`retryable=false`；无 assistant 消息 |
| 流已产生部分内容后断开 | 不回退（避免重复内容）；`STREAM_CLOSED`、`retryable=true`；保留 `interruptedDraft`；无 assistant 消息 |
| 空流/无内容响应 | 判定为瞬态错误并回退成功 |
| 流空闲超时 | 0.3s idle timeout → `TIMEOUT`、`retryable=true`；保留已输出片段，不挂起 |
| 慢流运行中取消 | `cancel` 后 5s 内回到 idle；无 pending approval；保留中断片段；不泄漏后台 turn |
| 上下文超限 | 400 context length → `CONTEXT_WINDOW_EXCEEDED`、`retryable=false`；无 assistant、无挂起 |
| 输出上限 `length` | 保留部分回答；`turn/end` 为 `max-tokens`；下一轮可继续 |
| `max_steps=1` | 工具执行后硬停：`turn/end` 为 `aborted`、不再发模型请求；用户可继续下一轮 |

顺带修复：本地 `_error_payload` 的 `retryable` 原先漏了 `STREAM_CLOSED`，与重试/回退语义不一致；现统一使用 `DEFAULT_RETRYABLE_CODES`（`src/bookfriend/local/runtime.py`），并由上述断开测试断言。

既有套件仍覆盖：压缩公式/触发/pending 预压缩/失败 warn 且 turn 继续、pinned brief/暖前缀/证据预算、工具输出预算/spill/超时/拒批、审批生命周期/取消/删除/关闭、SSE 有界队列/重放/snapshot、Host/Origin/body 安全、崩溃修复/中断草稿/坏文件/标题、子代理与 jobs、instructions 加载、配置 fail-fast。

## 2. 真实模型与真实浏览器验收

环境：用户提供的真实 MiMo/DeepSeek 密钥写入本地 `.env`（`.gitignore`，未打印、未提交）；真实聊天模型为 `mimo-v2.6-flash`（Chat Completions，窗口 1,048,576，输出上限 65,536），备用为 `deepseek-flash`（`https://api.deepseek.com`）。验收用临时脚本，不进自动测试；自动测试仍只用 scripted/fake 与本机假 HTTP provider。以下为实际观察结果。

| 场景 | 实际结果 |
|---|---|
| 基础对话 | MiMo 回复“收到”，真实 usage 入事件（calls=1） |
| 真实多轮上下文 | 第 1 轮“第一轮收到”；第 2 轮问上一轮回复，答“第一轮收到” |
| 运行中 follow-up 排队 | 长任务运行中提交“排队收到”；结束后 4 条 assistant 消息，`pendingInputs=[]`、`needsResume=false` |
| 真实流式取消 + 恢复 | 散文生成中收到 12 字后取消：`cancel=true`，assistant 消息 `interrupted=true`，无 `interruptedDraft`，status=idle；随后“恢复成功”正常回答；取消轮 usage `calls=5, estimatedCalls=1`，恢复后 `calls=6` |
| 真实工具调用 + 审批允许（API/SSE） | `save_note` → `pendingApprovals` → `allow_once` → 执行 → 模型答“已保存。”；SSE 收到 `approval`/`approval_resolved`/`live`/`status`/`event`；usage `calls=2, input=2534, output=83, cacheRead=3200, reasoning=68` |
| 真实审批拒绝 | `reject` 后工具未执行（calls=0）；tool result `isError=true, code=APPROVAL_REJECTED`；presentation 为 error；模型答“被拒绝”；pending 清空 |
| 真实子代理 | 父模型调用 `subagent`，子代理 `simple-child` 完成并返回“子代理完成”；catalog 为 completed；父最终回答“主代理收到”；child 记录可读；usage `calls=5`（含规划/推理/汇总） |
| 真实自动压缩（调小窗口） | `W=10000, O=4096, retain=600, summary cap=2048, T=5904`；第 1/2 轮 ctx 4323/5297，第 3 轮 pending 使总量 6217 越过阈值；产生 `compaction/start` → `compaction/summary`（provider `mimo-chat`，shadowed 2224 tokens，usage input=59/output=794/reasoning=375）→ `compaction/end`；压缩后 ctx 4576，第 3 轮正常回答“收到”；同配置复跑成功 |
| 真实压缩失败路径（刻意收紧摘要上限） | `summary cap=1024` 对带推理的 MiMo 过紧：`compaction/end` 记录 `summarizer finished with max-tokens`，无 summary 应用；turn 继续并正常回答“收到”，无数据丢失（该失败按 warning 语义处理，见 `test_pre_step_compaction_failure_warns_and_turn_continues`） |
| 真实 fallback（主路由不可达） | 主路由改为 `http://127.0.0.1:1`，备用为真实 DeepSeek；2.14s 回答“回退成功”；消息 source 为路由 `deepseek-chat` / model `deepseek-flash`；usage `calls=1, input=3167, output=57`；无错误 |
| 真实浏览器审批（Chrome CDP） | 真实 MiMo 调用 `save_note`；页面出现审批卡（含 `save_note` 与 `real-browser-check`）；点击允许后工具执行 1 次；工具卡 `Save note`/`save_note`/`Saved`；最终回答“已保存”；usage `calls=2, input=102, total=5801, cacheRead=5632`；`window.__errors=[]`、无 JS 日志错误 |

补充观察：

- 上述“真实自动压缩”第一次调参尝试（窗口 12000、摘要上限 1024）因 summary max-tokens 失败而只记录错误并继续；把摘要上限调到 2048 后成功。**推理模型的摘要上限要给推理 token 留余量**；默认值取 `O_eff`（真实 `.env` 下是 65536）是安全选择。
- 同配置自动压缩有一次运行在 120s 内以 `idle` 结束但未产出回复；当时未捕获到错误事件，随后同配置复跑 2 次均成功（上述记录是成功轮次）。这是一次**未归因的真实 provider 偶发失败**，不应当作 harness 可复现缺陷，也不能据此宣称真实 provider 永不失败；本地 HTTP 故障矩阵覆盖了错误分类/回退/中断路径。
- 真实压缩还观察到：若首条用户消息本身就远大于声明窗口，没有可压缩的既有历史，预压缩不会截断该消息；请求仍会发出，是否报错取决于 provider 的真实窗口。这是边界，不是自动截断。
- 消息 `source.provider` 记录的是带协议的内部路由 id（如 `mimo-chat`、`deepseek-chat`），不是 `.env` 里的裸 provider 名；这是路由隔离（provider+protocol）的实现结果。

## 3. 性能基线

环境：Windows 本机、Python 3.13、本地磁盘、单次观测；用于发现数量级问题，不是严格 benchmark。合成会话事件由 `test_local_scale.py` 同款结构生成（每轮 user/assistant/tool call/tool result）。

| 规模 | 文件 | 启动 | 首次 list | 缓存 list | 首次 session 视图 | 缓存视图 | 追加 1 事件后重算 | 初始 SSE snapshot |
|---|---|---|---|---|---|---|---|---|
| 10,000 事件 / 1 会话 | 1.8 MiB | 0.16s | 0.18s | <0.001s | 0.42s | 0.001s | 0.010s | 0.93 MiB |
| 50,000 事件 / 1 会话 | 9.1 MiB | 0.97s | 0.88s | <0.001s | 1.98s | 0.003s | 0.075s | 4.70 MiB |
| 100 会话 × 100 事件 | 1.8 MiB 总 | 0.23s | 0.195s | <0.001s | 0.003s（单会话） | — | — | — |
| 200 会话 × 50 事件 | 1.8 MiB 总 | 0.23s | 0.205s | <0.001s | 0.004s | — | — | — |
| 1000 会话 × 10 事件 | 2.3 MiB 总 | 0.56s | 0.509s | <0.001s | 0.001s | — | — | — |

结论：10k 事件在本地“首次读毫秒级到亚秒级、缓存读亚毫秒级”；50k 事件首读约 2s、snapshot 约 4.7MiB。**snapshot 是全量历史视图，没有分页**；事件继续增长时首次连接/重连的 JSON 与重算成本会线性上升，这是当前本地单用户实现的规模边界，长文本 domain 应通过压缩/工具输出落盘/按需读取控制事件与上下文规模。`tests/test_local_scale.py` 对 10k 事件设了宽松预算（启动/列表/首读/重算均 <5s，缓存读 <0.1s，snapshot <4MiB）。

## 4. 明确未覆盖 / 边界

- **真实 Anthropic Messages / OpenAI Responses 未联网验证**：没有对应真实密钥。两套 adapter 有 fake transport 测试，本地配置与路由支持这两种协议；真实联网证据只在 MiMo/DeepSeek 的 Chat Completions 上取得。
- **长文本 domain 未做**：文本源、切块、检索、引用/证据、阅读器视图不在本轮；本轮只交付通用机制（工具契约、输出预算/spill、证据/暖前缀、压缩、恢复、SSE、安全）。
- **声明窗口不是本地硬拦截**：`W_eff`/`T` 驱动压缩与视图，但不会在发送前拒绝一条超过窗口的单个消息；provider 真实窗口更大时可能成功，更小时返回 `CONTEXT_WINDOW_EXCEEDED`。超限错误路径已测，但单条超大消息不会自动截断。
- **真实 provider 偶发失败**：见第 2 节；错误分类、重试、回退、中断与保留草稿由脚本/本机 HTTP 测试覆盖，但不保证外部 provider 永远可用。失败轮不自动重放；排队输入保留为 pending，需显式 resume。
- **摘要失败是 warning，不是 turn 失败**：默认摘要上限是模型输出上限；调得过小（对推理模型）会在 `compaction/end` 记录错误并继续当前 turn，不自动换更小预算重试。
- **`max_steps`** 是硬护栏：到点直接中止 turn（`turn/end` 为 `aborted`），不会给模型最后一次无工具收尾机会；已执行的工具结果保留，用户可继续下一轮。**`max-tokens`** 会保留部分 assistant 消息并结束该 turn，不自动续写。两者均有测试。
- **编排边界**：本地不内置后台任务生产者；`jobs` 需 domain/上层经 `runtime.jobs.start` 启动。网页里子代理记录是只读快照，不支持对子会话直接输入或继续。
- **规模边界**：见第 3 节；全量 snapshot 无分页，事件无上限清理（应通过压缩工具输出落盘等保持在合理量级）。

## 5. 复现方式

自动检查（不需要密钥）：

```bash
python -m pytest tests -q
python -m pytest tests/test_local_http_provider.py tests/test_local_scale.py -q
ruff check src/bookfriend tests
python -m compileall -q src tests
node --check src/bookfriend/local/web/app.js
```

真实模型/浏览器验收需要本地配置 `.env`（模型能力、密钥与真实窗口/输出上限），手工运行；本项目按约定**不在自动测试中调用真实付费 API**，也不提交 `.env`、密钥或 `data/`。本轮真实验收使用临时脚本完成，结果记录在第 2 节；真实失败路径的确定性回归由 `tests/test_local_http_provider.py` 承担。
