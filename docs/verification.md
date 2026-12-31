# 验证与已知边界

本文记录当前验证快照、测试地图、已知边界与 CI/复现方式。测试与构建计数只在此维护，其他文档链接到本文，不重复硬编码。

## 0. 当前验证快照

快照日期：2026-12-31 深夜（**第十一轮：智能工单系统开工前准备**——工单附件、SLA 计时与超时告警、工单联动退款、`/reader` 网页工单面板、云端 Playwright E2E；本地客户端 + 配套 `bookfriend-gateway` V15）。

- **本轮定向验证**（执行环境 shell 通道在网关 `mvn -B verify` 之后卡死，以下为卡死前已实际跑通的项；全量待恢复后补跑）：
  - 后端：`tests/test_local_cloud_contracts.py` → **25 passed**（+1 例附件：上传→详情带 `attachments` 元数据→下载字节/nosniff、不支持类型 400「仅支持」、缺失 400「附件不存在」、已结案 409→400「已结案」、服务令牌两端点 409 且不访问网关）；全量 `pytest`（预计 984）**未重跑**。
  - 前端：`CloudTickets.test.tsx` → **4 passed**（+1 例：上传走 FormData → 重载详情列出「扣费截图.png · 2.0 KB」→ 下载 blob 触发 `createObjectURL`/anchor click/`revokeObjectURL`）；`tsc --noEmit`、eslint（0 warning）、`vite build` 通过；产物 `index-2aIpPShx.css`（55.63 kB）、`index-JL7tVmQD.js`（990.49 kB）、`index.html`（1.28 kB）；全量 Vitest（预计 212）与 Prettier 检查**未重跑**。
  - 云端 E2E：`E2E_CLOUD=1 PLAYWRIGHT_BROWSER=chromium npx playwright test e2e/cloud.spec.ts` → **1 passed**（设备码 SSE 登录 → 新建工单 → 上传/下载附件 → 回复；`fixture_server.py` 以 `E2E_CLOUD=1` 启动 `CloudGatewayStub` 并提供 `POST /__e2e/cloud/approve`）；旧 14 例未重跑。
  - 项目认知：本轮改动后**未重跑** `tools.project_knowledge update/check`（上次快照：0 错误，256 模块 / 60 路由 / 116 测试文件 / 941 静态用例）。
  - 网关：`mvn -B verify` BUILD SUCCESS，**160 + 19 = 179 例 0 失败**（新增 `SupportTicketFoundationIntegrationTest` 4 例；Spotless/SpotBugs/JaCoCo/ArchUnit 通过），见 `bookfriend-gateway/README.md` 第十一轮补充。
- **第十轮快照（已被上条取代，保留作对照）**：后端全量 **983 用例全部通过**；前端 **41 文件 / 211 passed**；产物 `index-C6SB-d3T.js`（988.48 kB）；知识 `update`/`check` 0 错误（53 契约 / 37 决策 / 16 基准 / 256 模块 / 60 路由 / 29 工具 / 116 测试文件 / 941 静态用例）。
- **本轮变更（第十轮：驳回首轮清单补齐 + mock 外发通道解锁自助找回密码）**：网关 `V14__outbound_password_reset_and_poll_pacing.sql`（`outbound_messages` mock 邮件/短信外发收件箱、`password_reset_codes`、`device_codes.last_polled_at`）；`OutboundMessageService`（`sendEmail/sendSms` 只落库不外发；OPS `GET /api/ops/outbound-messages` 可读）；`PasswordResetService` + `POST /api/auth/password/forgot`（同一通用文案、60 秒静默节流、6 位码 sha256 存储/10 分钟 TTL/5 次尝试/一次性）与 `POST /api/auth/password/reset`（bcrypt 更新 + 吊销全部 refresh token；`noRollbackFor=ApiException` 让错误验证码计数不被回滚）；`/api/auth/**` 登录面板（app.js）加「忘记密码？」两段式流程；`AuthFlowIntegrationTest` 增设备码 `slow_down` 断言，新增 `PasswordResetIntegrationTest`（1 例覆盖 8 个分支）。P2-3 收尾：`ReconciliationDiffService.recordRenewalAfterCancel` 自动生成 `PAYMENT/RENEWAL_AFTER_CANCEL` 待处理差异单（按订单去重、金额分→micros），`SubscriptionService` 在 `afterCancel` 履约时调用；`SubscriptionRenewalService.processPendingAgreementReleases` 改指数退避（5m 起 ×2、上限 6h，满 5 次 `subscription_agreement_release_stuck` 告警日志）并新增 `bf.gateway.subscription.agreement.release{outcome}` 指标；`SubscriptionRenewalIntegrationTest` 取消用例改两段（退避跳过 → 6 分钟后释放成功）并断言自动差异单存在且幂等。`/ops` 网页（ops.js）新增「争议工单队列」（等得最久的在前、等待时长、状态过滤、认领/回复/解决/结案）与「外发消息（邮件 / 短信 mock）」区块；OpenAPI 契约测试新增 3 条路由断言。客户端仅更新面板「忘记密码」文案与对应断言。**本轮未做**：云端 E2E 自动化（还欠着）、`/reader` 网页工单 UI、工单附件、真实上游校准、公网 demo。
- **上一轮（第九轮：争议工单闭环，P2-4 远端补齐）**：撤回上一轮“等有真实运营主体再做”的理由——项目既已用沙箱支付 / mock 上游 / 种子 OPS 账号端到端演示机制，工单同样可以用种子 OPS 跑通并留审计，按一致标准补齐。网关 `V13__support_tickets.sql`（`support_tickets`：ticket_no/category/subject/request_id/order_no/status/resolution/resolution_note/assigned_ops_id；`support_ticket_messages`：author_role/body；`notifications.kind` CHECK 增 `TICKET_REPLY`/`TICKET_RESOLVED`）；读者 `POST/GET /api/me/tickets`、`GET /api/me/tickets/{ticketNo}`、`POST /api/me/tickets/{ticketNo}/messages`（归属校验 requestId/orderNo、未结案 ≤5、他人 404、已结案 409、已解决被追问自动重开）；运营 `GET /api/ops/tickets`、详情、`claim`（幂等/被抢 409）、`messages`（自动认领+通知）、`resolve`（结论+说明+通知）、`close`（仅 RESOLVED），四个写操作 `@AuditLog`；`SupportTicketIntegrationTest` 2 例（含已结案后写操作全 409、审计四条齐全、5 张上限第 6 张 409）、`SchemaAndMapperIntegrationTest` 升 V13；`OpsPlatformContractIntegrationTest` 的 `/v3/api-docs` 请求单独放宽到 30 秒（springdoc 首次生成在满载下会超过共享 5 秒超时，此前两次全量校验被这个抖动误伤）并断言 9 条工单路由已进入 OpenAPI。客户端 `capabilities.tickets`、四个 `/api/cloud/tickets*` 代理端点（服务令牌 409）、`CloudTickets` 组件（列表/新建/详情线程/回复/结案只读）、明细「为此笔提交工单」预填 `requestId`。**仍未做**：`/reader`、`/ops` 网页的工单 UI（读者入口在客户端面板，运营走 `/api/ops/tickets`，与 OPS 重置密码先例一致）、工单附件、SLA 计时与超时提醒、邮件短信通道。
- **上一轮（第八轮：逐条回复费用对齐，P1-1 剩余完成）**：响应头 `X-BookFriend-Request-Id` 从 `http_stream` 捕获进 `FinishChunk.request_id`（可选字段，序列化仅在有值时写 `requestId`）→ `BlockAssembler.request_id` → `SuccessOutcome.provider_request_id` → `assistant_message_data` 写事件字段 `providerRequestId` → `derive_event_message` 只在渲染消息附 `providerRequestId`（不改进程内 message 记录、不含金额）；前端 `ChatMessage.providerRequestId` + 新组件 `MessageCost`（助手消息底部「费用」，点击才拉 `GET /api/cloud/usage/{id}`，展示实扣/输入输出 tokens/估算标记/请求编号与复制，折叠再展开走缓存，失败展示网关消息；BYOK 回复无编号无入口）；云端桩每次聊天返回递增 `bfreq_stub_chat_NNN` 头，契约测试断言消息编号一致且不含 `costMicros`。**边界**：回复被中断或上游失败（无终止块）不带编号、不显示费用入口；重试以成功那次为准。后端用例数不变（扩展既有契约测试），新增前端 3 例。
- **上一轮（第七轮：版本化收口 + 扣费争议入口 + 下期套餐变更）**：① 版本化收口：`bookfriend-gateway` 初始化 git 仓库并提交基线（`4e65b35`，364 文件；`target/`、`keys/`、`.env` 不入库），`bookfriend-ai` 拆两次提交（`641990b` 云端订阅实现与测试、`98f0ed7` 文档与知识产物；未 push）。② 扣费争议入口：客户端面板明细「复制请求编号」+ 争议指引（剪贴板不可用回退手动复制）；网关运营查询 `GET /api/ops/requests?requestId=…` 按读者提供的编号精确定位（他人/不存在为空列表，非 OPS 403）。③ 下期套餐变更（D2，不折算/不退差额）：网关 `V12__subscription_plan_change.sql`（`subscriptions.pending_plan_id/pending_plan_requested_at`）、`POST/DELETE /api/me/subscription/change-plan`、`SubscriptionService.effectiveRenewalPlan` 统一代扣/手动续费/OPS `renew-now`/到期提醒的定价计划、续费履约在 `period_end` 重设时切换 `plan_id` 并清空待生效（存在未支付续费订单时变更/撤销 409）、订阅视图 `pendingChange`；客户端 `POST/DELETE /api/cloud/subscription/change-plan` 与面板「变更套餐（下期生效）」区块。网关 `SubscriptionRenewalIntegrationTest` 16 例（新增 2 例，覆盖手动提前续费按目标套餐定价并切换、代扣按目标套餐扣款并切换）、`SchemaAndMapperIntegrationTest` 升 V12；`OpsReconciliationIntegrationTest` 夹具改用 `UTC_TIMESTAMP` 修正本地时间 16:00 后的时区性失败。
- **上一轮（第六轮：设备码体验精进）**：`local/cloud.py` 设备码轮询严格按网关 `intervalS` 等待（去掉 5s 人为封顶，保留 0.05s 下限），新增 `slow_down`/429 处理（间隔 +5s、上限 60s，并通过 `login.intervalS` 透出），过期即停；`server.py` 新增本地 `GET /api/cloud/connect/events` SSE（`event: status`，指纹变化才推帧，`connected` 或非 pending 即关流；`POST /api/cloud/connect/poll` 保留为手动回退）；`CloudPanel` 待授权期间改用 `EventSource` 接收推送，出错时关流并在 2 秒后做一次 status 读取重连，不再定时轮询；`tests/support/cloud_stub.py` 支持注入 device-token `slow_down`；契约测试 +3、面板设备码测试改写。**未做**：网关侧主动对过快轮询下发 `slow_down`（客户端已就绪）。
- **上一轮（第五轮：取消后仍完成续费的显式通知，P2-3 后续）**：网关 `V11__renewal_after_cancel_notification.sql`（`notifications.kind` CHECK 增 `RENEWAL_AFTER_CANCEL`）；`NotificationService.renewedAfterCancel`（标题「取消自动续费后仍完成了一次续费扣款」，正文含订单号与“联系运营按未使用周期退款”，dedupe `renew_after_cancel:{subId}:{orderNo}`）；`SubscriptionService.renewByPaidOrder` 在锁内检测 `cancel_requested_at != null && !auto_renew` → 履约后写该通知并打 `subscription_renewed_after_cancel` 告警日志（重放幂等不重复通知）；`SubscriptionRenewalIntegrationTest` 新增 1 例（共 14 例）、`SchemaAndMapperIntegrationTest` 升 V11；客户端 `CloudPanel` 通知标签增「取消后续费」。**仍未做**：自动退款/差异单自动生成（当前显式通知 + 运营人工退款）、补偿解约的指数退避与告警指标。
- **上一轮（第四轮：取消自动续费与渠道解耦 P2-3）**：网关 `V10__agreement_release_pending.sql`（`subscriptions` 加 `cancel_requested_at/agreement_cancelled_at/agreement_cancel_attempts/agreement_cancel_last_attempt_at`）；`ReaderSubscriptionService.cancelRenewal` 本地先停扣（`auto_renew=0 + cancel_requested_at`）再尽力渠道解约，渠道不可用仍 200 且视图 `agreementReleasePending=true`；`SubscriptionRenewalService.processDue()` 先补偿解约、`prepare()` 对 `cancel_requested_at != null` 永不再代扣；`view()` 的 `agreementSigned` 收紧为「生效中且 autoRenew 且已签协议」并新增 `agreementReleasePending`；`SubscriptionRenewalIntegrationTest` 13 例（新增渠道 503 本地照常取消/到期不代扣只进宽限/任务补偿解约成功/释放后 409），`SchemaAndMapperIntegrationTest` 升 V10；客户端 `CloudPanel` 展示「自动续费已关闭，支付渠道解约确认中（系统会自动重试，不会再次扣款）」。**未做**：已 `PAYING` 的代扣回调晚于取消申请时的自动退款/差异单兜底、补偿重试的指数退避与告警指标。
- **上一轮（第三轮：读者提前续费 P2-1）**：`ReaderSubscriptionService.createManualRenewalOrder` 对「生效中且未签约自动续费」的订阅开放（提前续费：支付后 `period_end` 从当前到期时间顺延、本期余额保留、下一期额度支付即入账，复用既有 `renewByPaidOrder` 履约，与 OPS `renew-now` 同一路径）；客户端 `CloudClient/CloudService.renew_subscription`、`POST /api/cloud/subscription/renew`、`CloudPanel`「提前续费」按钮（复用订单轮询）；网关 `SubscriptionRenewalIntegrationTest` 12 例（新增提前续费用例并调整原“尚未到期 409”断言）、客户端契约 19 例、面板 9 例。
- **上一轮（第二轮：账号自救 P1-2）**：`local/cloud.py` 增改密（成功后换新本地凭据写回 `cloud-auth.json`，网关 400/401 保留中文消息映射 `INVALID_REQUEST`）、设备会话列表与吊销（`familyId` 校验、网关 404 容忍），`capabilities.account` 仅设备码模式；`server.py` 增 `POST /api/cloud/password`、`GET /api/cloud/sessions`、`DELETE /api/cloud/sessions/{familyId}`；`CloudPanel` 增「账号安全」区（改密表单 8–72 位与两次确认校验、已登录设备列表与「退出此设备」、忘记密码联系运营说明）。配套网关：`V9__refresh_token_sessions.sql`、`POST /api/me/password`、`GET /api/me/sessions`、`DELETE /api/me/sessions/{familyId}`、OPS `POST /api/ops/users/{userId}/reset-password`（新增 `AccountSecurityIntegrationTest` 2 例；`SchemaAndMapperIntegrationTest` 升至 V9）。
- **上一快照（2026-12-31 第一轮：用户侧缺口止血 + P1-1/P1-3/P1-4）**：975 用例、前端 39 文件 / 199 例、254 模块 / 49 路由 / 114 测试文件 / 921 静态用例；`CloudPanel` 云端网页外链、通知与已读、充值/套餐下单轮询、最近消费明细、未读徽标；`CloudQuotaActions`；网关 `GET /api/usage/requests/{requestId}`、`/reader` 订单自动刷新、模拟器结果页关闭提示。
- **再前（2026-12-31 Phase 1 完成）**：970 用例、前端 38 文件 / 194 例、53 契约 / 37 决策 / 252 模块 / 44 路由 / 113 测试文件 / 911 静态用例；Phase 1 云端订阅接入（DEC-037 / 契约 `LOCAL-CLOUD-SUPPLY-V1`）。更早（2026-12-30）：959 用例、前端 36 文件 / 187 例、T3-8 mimo 校准 r3 通过。
- **已知边界**：书友端不暴露 jobs/subagent（内核能力保留）；云端接入为 Phase 1 + 用户侧补齐八轮：**未做** 无人值守自动退款（第十一轮起改为运营在工单内人工触发的一键幂等退款，`resolve=REFUNDED` 需真实退款单）、云端 E2E 的对话/费用明细/下单链路（第十一轮已覆盖设备码 SSE 登录 → 建工单 → 附件上传下载 → 回复）、真实上游校准/公网 demo、跨设备同步、智能工单 L1/L2 本体（设计见仓库外 `智能工单系统设计.md`）；逐条费用只对拿到终止块的回复可用（中断/失败的上游请求无编号），网关侧对过快轮询主动下发 `slow_down` 未做；云端模型缺少 `context_window/max_output_tokens` 时忽略并计数 `ignoredModels`；服务令牌模式不可读余额/账单/通知/商品、不可下单、不可改密/看设备；真模型校准手工执行、不在 CI 中；`gateway` 侧测试与压测结果见 `bookfriend-gateway/README.md`。

## 1. 运行方式与分层

- 自动测试不调用真实付费 LLM、不访问外网：使用 scripted/fake adapter、本机回环假 provider 或 `frontend/e2e/fixture_server.py`。
- 本地默认后端测试建议显式设置 `BOOKFRIEND_MEMORY_ENABLED=false`（避免 app 级测试读取本地 `.env` 的真实模型配置）；CI 的 `backend` / `backend-windows` / `e2e` 同样设置。
- SQLite 记忆契约测试在 `tmp_path` 临时库上运行（`tests/acceptance/test_memory_sqlite_contracts.py`），不依赖任何外部服务或环境变量。
- 真实模型/浏览器验收需本地 `.env`/数据，证据放仓库外，结果只在本文件登记，不记录密钥。

## 2. 测试地图

### Python（`tests/`，66 文件 = 39 常规 + 27 独立验收；977 用例）

- **独立验收层 `tests/acceptance/`（27 文件 / 742 用例）**：
  - 记忆（SQLite Schema v8，独立记忆点 + 结构化翻阅）：`test_memory_p11_foundation_contracts.py`（常量/配置/异常/InMemory 仓储/对账）、`test_memory_p12_wiki_contracts.py`（WikiStore 与事务）、`test_memory_p13_extract_worker_contracts.py`（校验器/提示词/extractor/worker）、`test_memory_p14_retrieval_contracts.py`（结构化翻阅契约 ConversationRecallEngine/WikiBrowseEngine，按 InMemory 与 SQLite 双实现参数化）、`test_memory_p15_surface_contracts.py`（工具/目录/HTTP/装配）、`test_memory_sqlite_contracts.py`（SQLite schema/约束/FK/事务/显式保护/复习候选）。
  - V3 增补与记忆管理员：`test_memory_v3_lifecycle_contracts.py`（91，证据链/wiki 关键词检索/复习休眠/worker/HTTP/facade）、`test_memory_admin_contracts.py`（80，常量/policy 元数据与工具白名单/上下文抑制/InMemory `admin_*`/门面校验/7 工具/装配/HTTP 管理员会话）。
  - 其他：`test_project_knowledge_contracts.py`（76，认知索引 CLI/注册表/生成物/基准黑盒）、`test_novel_rule_atomic_contracts.py`（9）、`test_session_artifact_cleanup_contracts.py`（11）、`test_local_state_observability_contracts.py`（22）、`test_fallback_usage_compaction_contracts.py`（12）、`test_backup_restore_contracts.py`、`test_cross_process_lock_contracts.py`、`test_eval_case_contracts.py`、`test_http_message_pagination.py`、`test_http_compact_resume_contracts.py`、`test_instructions_contract.py`、`test_message_source_classification.py`、`test_novel_link_escape_contracts.py`、`test_search_query_cache_contracts.py` 等。
- **常规层**：架构边界（`test_architecture_boundaries.py`：依赖方向、`shared_contracts` 纯 stdlib 叶子、PEP 562 懒加载子进程断言等）、harness 边界、standards/config、事件修复、读模型、压缩不变量、agent 生命周期、工具审批/预算、LLM 恢复与适配器、本地 HTTP/SSE/安全/会话生命周期、备份/artifacts、书友域导入/规则/搜索缓存/跨进程锁/CLI/API/评测/验收、`test_memory_runtime_regressions.py` 等。
- **SQLite 集成/契约层**（`tests/acceptance/test_memory_sqlite_contracts.py` + `test_memory_production_path_contracts.py` + `test_memory_event_driven_ingest_contracts.py`）：schema v5 七表+两 FTS 虚表、v4→v5 迁移、CHECK/FK 约束、`schema_version` 守卫、事务回滚、游标幂等/偏移增量/截断回退、事件驱动 worker/lifecycle 监听、默认 SQLite 冷却存储与端到端阈值抽取、抽取原子性、explicit 保护、管理员 7 操作、复习候选窗口、FTS 同步。

### 前端 Vitest（`frontend/tests/`，39 文件 / 200 用例）

- API/纯逻辑：`api/{client,novel,sessionList}`、`lib/{citations,errorGuidance,helpers,sessionExport,sessionState,stream,threadPagingReducer,threadReducer}`。
- 通用组件/壳/交互：`components/{Markdown,ToolViews}`、`features/{AppFlows,CloudQuotaActions,Composer,ContextUsage,DegradationVisibility,Inspector,ModelSelect,Sidebar,Thread,ThreadPaging,ThreadConnection,ToolCard,Topbar,useStickToBottom,WorkspaceExport}`。
- 书友与记忆管理员：`features/{NovelApp,NovelCitation,NovelImport,NovelUtils,NovelMemoryToolLabels}`、`MemoryAdminApp`（6 例：阻断/重试/范围选择/metadata/已有会话/创建失败）、`MemoryAdminApprovalPreview`（9 例：9 个管理写工具中文预览/原始参数折叠/审批回调 + `save_note`/`save_memory` 回归）、`MemoryAdminToolLabels`（2 例：15 工具准备态中文标签）。

### Playwright E2E（`frontend/e2e/`，8 spec / 14 用例）

`integrity.spec.ts` 2、`interaction.spec.ts` 3、`memory-admin.spec.ts` 2、`memory-tools.spec.ts` 2、`novel-reading.spec.ts` 1、`quality.spec.ts` 1、`shell.spec.ts` 2、`tool-progress.spec.ts` 1。

- `memory-tools.spec.ts`：`search_wiki`（准备态中文标题、只读免审批、结果卡）与 `save_memory`（本地审批卡片、允许一次、写入结果卡）。
- `memory-admin.spec.ts`：`/?memory=1` 落地页范围选择 → 管理员会话范围提示与只读 `list_memory_pages` 工具卡/回复；`update_memory_page` 中文审批预览 → 允许 → 工具卡与回复 → 返回书架验证管理员会话不出现在旧会话、服务端存在 `agentKind/memoryScope`。
- fixture（`fixture_server.py`）：真实 FastAPI + LocalRuntime + SSE + `build_novel_feature` + 脚本化 adapter；E2E-only `_FakeMemoryService`（固定页、`search_wiki` 命中、`explicit_save`、7 个 `admin_*`）不依赖任何外部服务，仅 fixture 注入；`install_test_hooks` 仅注册 test-only 路由，不进生产 app；`playwright.config.ts` 单 worker、固定隔离 `E2E_DATA_DIR`、清理旧数据。

## 3. 真实模型与浏览器验收

- 历史（迁移前 PG+ONNX 时期）：25 轮《射雕英雄传》连续讨论与 5 轮记忆管理员对话（隔离数据目录 + 独立 PG 库 + 真实主模型 + 本机 ONNX int8）；生产库 Schema `v2→v3` 迁移验证。
- 2026-12-29 mimo-only 真实校准（T3-8，当时 Schema v7 / 提示词 v0.3→v0.4）：临时隔离数据目录 + 《射雕英雄传》副本，3 个基于旧会话真人原话的种子回合，两轮跑通「正式回复 → 自动压缩 → 四产物落库 → 上下文注入 → 显式记忆」闭环，证据见设计报告 §7 与仓库外 `bookfriend-calib-t38/{r1,r2}`。后续收口（Schema v8 独立记忆点、反哺去 6h 时间门槛、提示词 v0.5、管理员记忆点工具）已由 17 例新契约 + 全量 949 用例验证，2026-12-30 已用 mimo-v2.6-flash 以现行 v0.6/Schema v8 在全新隔离目录重跑 r3 通过（3 回合 completed、四产物与四类上下文注入见设计报告 §7 末行）；真实数据上的回忆工具（结构化翻阅）质量尚未单独评测；思考模型无步骤上限时的长工具循环属通用 harness 运行时能力，不在记忆系统修改范围。
- 未运行环境：Firefox/WebKit 真实浏览器验收、Linux/macOS 本地实跑（由 CI 覆盖）、多用户/高并发压力测试（产品定位外，未做）。

## 4. 已知边界与待处理

- **项目认知系统边界**（详见 [project/README.md](project/README.md) §8）：静态词法/AST 索引，不做类型推断或运行时行为证明；`impact` 是候选影响面；`context` 是确定性词面匹配；`benchmark` 只验证召回覆盖，不替代真实模型评测与人工评审；契约/决策语义靠人维护。
- **测试与运行环境**：
  - `.env.example` 显式 `HARNESS_INSTRUCTIONS_FILES=off`，根 `AGENTS.md` 不注入运行时；本地 `.env` 不提交。
  - 记忆启用时只依赖 `<data_dir>/memory.sqlite3`（可用 `BOOKFRIEND_MEMORY_DB_PATH` 覆盖），无需 PostgreSQL/pgvector/本地模型；数据目录不可写或建表失败启动 fail-fast。
  - 检索为结构化翻阅（无 FTS5/向量/rerank）：`search_conversation` 按 scope/session_id/role/kind/时间范围游标翻阅对话原话记录（`user/reply/progress`）；`search_wiki` 按 scope/status 游标浏览记忆页清单（active/dormant），由模型阅读返回记录自行判断相关性。
  - 自动测试只使用 fake/scripted adapter、回环假 provider、fixture 假服务或临时 SQLite 库；真实模型验收需本地配置并写回本文件（不记密钥）。
  - Windows 工作树 CRLF：`pnpm format:check` 裸跑会报既有 CRLF 警告，仓库惯例使用 `pnpm exec prettier --check --end-of-line auto .` 或 CI Linux LF。
  - 前端覆盖率使用 `@vitest/coverage-v8`，text/text-summary，无阈值门禁，不落盘 lcov/html。
- **产品/实现边界**：
  - 本地单用户 loopback，无账号/多租户/鉴权/配额计费；不接旧 Java 平台/旧前端。
  - 书友会话固定隐藏子代理/任务工具与管理员专属工具；记忆管理员会话固定 15 工具白名单（13 专属：wiki 页 7 + 记忆点 6；共享只读 2），不读原著正文、不提供直接编辑 wiki/记忆点表单、遗忘仅可恢复、无物理删除。
  - 记忆只索引读者/书友历史对话原话，不索引小说 canon；检索无匹配返回空结果，服务/模型故障显式 `MEMORY_UNAVAILABLE`。
  - 单次 `read_chapter` 不截断，超长由工具输出预算截断落盘；TXT 仅支持自动编码探测（BOM→UTF-8→GB18030）与正则章节规则+样例学习，不支持 PDF/EPUB。
  - 权限/符号链接/锁在 Windows 与 Linux CI 覆盖；TOCTOU 不在威胁模型。
- **技术债**：`tests/test_harness_fixes.py` 体积较大；认知验收单文件较长；`index.json`/`repo-map.md` 体积较大；测试 QueryClient `retry:false` 与生产 `retry:1` 不一致；部分 E2E 使用精确样式/等待；`tools` 无缓存使 check 约数秒；`fetch_unprocessed_batch` 首组不受 `B_BATCH_USER_PROMPT_MAX_CHARS` 约束且 `context_per_message_chars` 未实现；旧 PG 记忆数据不自动迁移。

## 5. CI 与复现

- CI（`.github/workflows/python-ci.yml`）五个 job：
  - `backend`：Ubuntu + Python 3.12，`BOOKFRIEND_MEMORY_ENABLED=false`；ruff、`coverage run -m pytest -q` + `coverage report`（`fail_under=70`）、compileall。
  - `backend-windows`：Windows + Python 3.13；ruff/pytest/compileall，覆盖 `LockFileEx` 与路径差异；`BOOKFRIEND_MEMORY_ENABLED=false`。
  - `knowledge`：Ubuntu + Python 3.12，`python -m tools.project_knowledge check`。
  - `frontend`：pnpm lint / typecheck / test:coverage / format:check / build + `git diff --exit-code -- ../src/bookfriend/local/web`。
  - `e2e`：Chromium (`PLAYWRIGHT_CHANNEL=chromium`)；始终上传报告/结果。
- 本地闭环：

```bash
# 后端
BOOKFRIEND_MEMORY_ENABLED=false python -m pytest tests -q
BOOKFRIEND_MEMORY_ENABLED=false python -m coverage run -m pytest tests -q && python -m coverage report
ruff check src/bookfriend tests tools
python -m compileall -q src/bookfriend tests tools

# 认知资产（代码/测试/契约/决策/文档变化后）
python -m tools.project_knowledge update
python -m tools.project_knowledge check
python -m tools.project_knowledge benchmark

# 前端
cd frontend
pnpm lint && pnpm typecheck && pnpm test:coverage && pnpm format:check && pnpm build
pnpm e2e

# 手工评测/验收/运维（需本地 .env；证据放仓库外）
python -m bookfriend.novel_app.eval --cases <cases.jsonl> --book-id <id> --run-dir <dir>
python -m bookfriend.novel_app.acceptance --book-id <id> --cases <bank.jsonl> --case-id <id> --browser
python -m bookfriend.backup export --data-dir data --output <outside.zip>
python -m bookfriend.benchmark [--book-file <external.txt>] [--search-query <term>]
```
