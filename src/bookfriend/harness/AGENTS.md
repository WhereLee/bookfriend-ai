# Harness 指南

作用域：`src/bookfriend/harness/`。这是通用 Agent 运行时内核；本地单用户装配在 `../local/`，书友域在 `../novel/` 与 `../novel_app/`。`harness` 不得导入 `local`/`novel`/`novel_app` 或任何业务层；只允许 stdlib + `bookfriend.harness.*`。

## 模块

- `agent/`：`AgentLoop` / `Agent` / `AgentHandle`（`loop.py`）、inbox（`inbox.py`，事件 `agent/inbox/spliced` 投影）、turn/step/attempt 与取消/恢复、prompt 装配（`prompt.py`）、工具 step 快照与 `tool_filter`（`tool_step.py`）、流式尝试（`stream.py`）、工具准备进度（`tool_progress.py`）。入口：`agent/loop.py`。
- `session/`：append-only `Session`、事件类型/严格载荷校验（`events.py`、`types.py`）、JSONL 持久化（`jsonl.py`、`persistence.py`、`session.py`，header+事件行、torn tail 处理）、repair（`repair.py`）、纯 fold `SessionSurface`（`surface.py`）、读模型派生（`views.py`：presentations/usage/interrupted 标注/`interruptedDraft`；`payloads.py` 构造载荷）、增量读模型 `SessionProjection`（`read_model.py`，与全量 fold oracle 等价）、标题（`titles.py`）。
- `llm/`：协议与能力（`protocols.py`）、provider/模型配置（`config.py`）、adapter 接口（`adapter.py`）、运行时注册/调用（`runtime.py`）、重试（`retry.py`）、回退 `RoutePlan`/`FallbackExecutor`（`fallback.py`）、熔断（`circuit.py`）、取消/看门狗（`cancel.py`）、流解析/组装（`stream.py`、`assembler.py`、`sse.py`）、usage 归一（`usage.py`）、错误分类（`errors.py`）、attempt 预算/计划/执行（`attempt_plan.py`、`attempts.py`、`budget.py`）、HTTP 传输（`transport.py`）与 `adapters/`（`openai_chat`、`openai_responses`、`anthropic_messages`、`messages_*`、`http_stream`、`common`、`finish`）。
- `tools/`：`ToolDefinition`/`ToolResult`/`ToolOutput`（`types.py`）、schema 子集校验（`schema.py`）、注册表（`registry.py`）、`ToolPipeline`（`pipeline.py`）、并行批次（`batch.py`）、审批协议与审计（`approval.py`）、输出预算（`output.py`）与 `ArtifactStore` 落盘（`artifacts.py`）、presentation 视图（`presentation.py`）、错误码（`errors.py`）。
- `compaction/`：`CompactSpec` 公式/校验（`types.py`）、区间选择与原子提交（`region.py`）、工具结果裁剪（`pruner.py`）、工具证据账本（`evidence.py`）、配对平衡（`pairing.py`）、`LlmSummarizer`（`summarizer.py`）、`BasicCompactionEngine`（`engine.py`）。
- `context/`：`SystemPrompt`/`PromptSection`/`PromptContext`（`system_prompt.py`）、system admission fold（`admission.py`）、runtime context 投影（`runtime.py`）。
- `domain/`：`DomainPack`/`DomainPolicies`/`DomainPackRegistry`（`types.py`、`registry.py`）；具体领域在 harness 外。
- `jobs/`：`JobRegistry`、`JobHandle`/`JobSpec`（`registry.py`）、环形输出（`ring.py`）、输出泵（`pump.py`）、通知器（`notify.py`）、job 工具（`controls.py`）；本地装配已接入，仍不依赖 `local/`。
- `subagent/`：`SubagentRuntime`（`runtime.py`，激活/恢复/取消/摘要通知/结构化输出）、控制与委派工具（`control.py`）、名称保留（`names.py`）、错误（`errors.py`）；本地装配已接入。
- `meter/`：Token 估算（`estimate.py`）、`TokenMeter` anchor（`meter.py`）、surface fold（`surface_fold.py`）。
- 其他：`callbacks.py`、`textfit.py`（head/tail token 适配）、`standards.py`（集中数字/策略常量）。

## 不变量

- 会话事件只追加、seq 从 0 连续；surface/派生视图是事件纯 fold，不依赖可变外部状态；`replace`（压缩/裁剪）必须列出被 shadow 的 `sourceEventSeqs` 且先于事件 seq；同一批事件先整体校验再写盘。
- 做长文本时上下文靠压缩/裁剪治理，不是 token 预算；harness 没有单轮累计 token 预算、没有默认步数/工具次数/时间硬上限。`AgentOptions` 的 `max_steps`/`max_tool_calls`/`turn_time_budget_s` 默认 `None`；需要时由本地 env 显式开启。保留运行时自保（LLM 超时/重试/回退/熔断、工具超时、取消、会话修复/恢复、上下文压缩）。
- 取消语义：`Agent.cancel` 取消当前 running/maintenance（空闲时返回 False 不取消未来 turn）；已 `commit` 的 followup 在持久化前不因取消丢弃；pre-step reject/空 messages 必须归还 claim（含跨重启 `discardedClaimIds` 投影），不能吞输入。`turn/end` 为 `interrupted` 时 pending claim 进 `interrupted` 供显式 resume；其它结束清 pending。
- 非人类消息：`user/message` 的真实人类判定统一走 `session.events.is_internal_user_message`（`INTERNAL_USER_SOURCE_KINDS` 9 种：6 context + `agent-message`/`subagent-settled`/`tool-jobs`）；标题、`SessionProjection`、retry 原文、`first_user_brief_seqs` 不得各维护子集。`CONTEXT_SOURCE_KINDS` 仅保留 6 种 context 校验语义；relay/notice 校验分支不得放宽。
- 流式半成品不得伪装正常完成：取消/关闭且已有非空 text 或 reasoning 块时写 `assistant/message(interrupted=true)`（不含 tool-call；text 与 reasoning 均为空/仅空白才不产生中断消息）；硬崩溃由启动 repair 闭合 turn 后从 `assistant/stream` 重建 `interruptedDraft`。
- LLM 默认仅对瞬态错误自动回退（`DEFAULT_FALLBACK_CODES`）；终态错误不换路由；同一路由已产出内容后不回退；`FallbackExecutor` 在任何生成器 close/break/取消路径都要释放熔断 probe；open circuit 跳过该 provider，全跳过报 `PROVIDER_CIRCUIT_OPEN`。
- 工具副作用元数据默认保守；`read_only` 与 `destructive` 互斥、`read_only` 不得 `requires_approval`；是否 ask 由 `pre_execute` 决定（本地默认对只读与编排 allowlist 放行，其余走网页审批）；无 approval provider 时 fail-closed。工具输出 schema/render 校验先于输出预算；超预算写 `<data_dir>/artifacts/` 并在结果中记录截断元数据；展示视图（`callView/resultView/meta`）错误只降级为 None，不破坏工具执行。
- `SystemPrompt` 支持 section/context/tool_order 与 system admission；不可信内容放 `local-untrusted-content` section；`local-instructions` 由 `local` 在启动时加入。
- 新增/修改限制数字时先在 `standards.py` 或所属模块登记来源/默认值/校验，再更新 `docs/harness-standards.md` 与测试；不要留下未登记的窗口/压缩/工具输出/队列/恢复相关魔数。测试与构建计数只记录在 `docs/verification.md`。
- 该目录代码保持无注释/docstring；靠命名、类型和测试表达行为，不要堆解释性注释。
- 不引入插件市场/Cordis/IDE/桌面/沙箱执行/技能市场等多用户产品层；长文本 domain 通过 `domain`/`tools` 在外部扩展。

## 测试定位

- 事件/修复/恢复/读模型：`tests/test_session_events_repair.py`、`tests/test_session_read_model.py`、`tests/test_local_sessions_recovery.py`、`tests/test_local_view_model.py`（`eventCount`/`streamSeq`/模型切换/工具进度）、`tests/test_local_read_model.py`、`tests/test_local_session_lifecycle.py`
- Agent 生命周期/LLM：`tests/test_agent_lifecycle.py`、`tests/test_llm_resilience.py`、`tests/test_llm_adapter_contracts.py`、`tests/test_local_errors_parity.py`、`tests/test_standards_config.py`
- B1–B5 回归：`tests/test_harness_fixes.py`（pre-step reject/claim、subagent interrupt 队列与 closing/父取消、TokenMeter anchor、circuit probe、工具取消/prune/ring/interruptedDraft、contextTokens）
- 工具/审批/输出预算：`tests/test_tools_approval_budget.py`；压缩/上下文不变量：`tests/test_compaction_invariants.py`；标准/配置：`tests/test_standards_config.py`
- 本地编排/索引/产物/唤醒/装配：`tests/test_local_orchestration.py`、`tests/test_artifacts_and_index.py`、`tests/test_local_sse_wake.py`、`tests/test_local_features.py`、`tests/test_local_http_sse.py`、`tests/test_local_security.py`、`tests/test_local_web_ui.py`
- 边界守卫：`tests/test_harness_boundaries.py`、`tests/test_architecture_boundaries.py`、`tests/test_novel_service.py`
- 常用命令：`python -m pytest tests -q && ruff check src/bookfriend tests && python -m compileall -q src tests`
- 完整测试地图、契约缺口与最近结果只维护在 `docs/verification.md`；测试独立性纪律见根 `AGENTS.md`。
