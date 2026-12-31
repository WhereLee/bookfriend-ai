# 云端订阅接入（Phase 1）

BookFriend 本地客户端既可以只用自己的模型密钥（BYOK，`.env` 里的 `HARNESS_*` 路由），也可以连接 **bookfriend-gateway** 订阅网关：设备码登录或粘贴服务令牌后，从 `/v1/models` 拉取套餐内模型并入本地模型选择器，按网关计量/套餐/额度计费。两条供给路径共用同一套 Agent 内核、会话历史与工具链；**切换供给不改会话历史**，**订阅失败不会静默回落到 BYOK**。未配置 `BOOKFRIEND_CLOUD_BASE_URL` 时全部新代码休眠，既有行为零变化。

设计来源：`bookfriend-gateway` 侧架构设计文档 Part B（§12）。

## 1. 供给边界与安全

- 本地服务只代理：浏览器 ↔ 本地服务（loopback）↔ 网关；**云端令牌只保存在本机 `data/cloud-auth.json`，任何本地 API 响应/健康载荷都不返回令牌**，日志不记录令牌。
- 凭据文件原子写（临时文件 + `os.replace`，Unix 上权限收紧到 `0600`）；文件损坏/不可读时 `GET /api/cloud/status` 的 `lastError` 显式告警而不是伪装已连接。
- 凭据按 `baseUrl` 归属：修改 `BOOKFRIEND_CLOUD_BASE_URL` 后旧令牌不再用于新地址。
- 计费、余额、账本、支付全部在网关侧；本地不实现任何计费逻辑，只展示 `GET /api/wallet`、`GET /api/me/subscription`、`GET /api/usage/requests` 的结果。
- 本地 `local/cloud.py` 只依赖标准库与 `local/errors.py`；云端适配器 `_CloudChatAdapter` 在每次调用前解析当前访问令牌与模型列表，令牌轮换（约 30 分钟）或模型列表变化时重建内部 OpenAI Chat 适配器，不修改 `harness/` 适配器契约。

## 2. 配置与存储

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `BOOKFRIEND_CLOUD_BASE_URL` | 空（休眠） | 网关地址，如 `http://127.0.0.1:8080`；必须为 http(s) URL |
| `BOOKFRIEND_CLOUD_TIMEOUT_S` | `4.0` | 本地 → 网关单次请求超时（秒，> 0） |
| `BOOKFRIEND_CLOUD_DEVICE_POLL_MAX_S` | `900.0` | 设备码登录的最长等待上限（秒，> 0） |

- 令牌刷新：访问令牌剩余有效期 ≤ `min(300s, 25% × expiresIn)` 时先用 refresh token 轮换；读写云端的 `GET /api/*` 遇到 401 时强制刷新并重试一次；刷新被拒（401/400/403）时清空本地凭据、`lastError` 记录原因并热移除云端路由（不静默保留失效连接）。
- 设备码轮询节律（RFC 8628）：客户端**严格按网关下发的 `intervalS` 等待**（仅 0.05s 下限防止测试空转，不再人为封顶 5s），每轮开始时读取当前值；若网关返回 `slow_down`/429，间隔 +5s（上限 60s）并把更新后的 `intervalS` 透出在 status 的 `login` 里；过期立即停止，拿到令牌即写凭据、刷新并触发热重载。
- `data/cloud-auth.json`：设备码模式 `{mode:"device", baseUrl, accessToken, refreshToken, expiresAt, expiresIn, account}`；服务令牌模式 `{mode:"service-token", baseUrl, serviceToken, account:null}`。
- `data/cloud-models.json`：最近一次成功拉取的云端模型缓存（含 `baseUrl` 归属），启动时离线恢复云端路由，随后后台刷新校验。

## 3. 本地 API 契约（/api/cloud/*）

全部为本地 loopback 端点，沿用统一错误信封 `{detail, error:{code,message,retryable}}`；响应永不包含令牌。

| 接口 | 行为 |
|---|---|
| `GET /api/cloud/status` | 返回 `{configured, connected, mode, baseUrl, account, models[], ignoredModels, wallet, subscription, recentUsage, notices, noticesError, products, capabilities{wallet,usage,notices,orders}, login, lastError}`。未配置时返回 `configured=false` 且其余字段为空/`null`/`[]`；`login` 为 `{pending,userCode,verificationUri,expiresInS,intervalS,error}` 或 `null`；`recentUsage` 为最近请求明细（`requestId/model/promptTokens/completionTokens/costMicros/usageSource/status/createdAt` 等，不含正文）；`notices` 为 `{unreadCount, items[{id,kind,title,body,read,createdAt}]}`（最近 10 条）；`products` 为在售商品 `[{code,name,productType(PLAN/PACK),priceCents,includedMicros}]` |
| `POST /api/cloud/connect/start` | 可选 `{clientName}`；调网关 `POST /api/auth/device/start`，启动后台轮询线程按 `intervalS` 轮询；返回最新 status（`login.pending=true`）。已连接或已有进行中配对时幂等返回当前 status |
| `POST /api/cloud/connect/poll` | 立即轮询一次：仍在等待 → `409 CLOUD_DEVICE_PENDING`（`retryable=true`）；已授权 → 原子写凭据、刷新模型/钱包/用量并返回 `200` status；已过期/无进行中配对 → `410 CLOUD_DEVICE_EXPIRED` |
| `GET /api/cloud/connect/events` | **SSE 推送**（`text/event-stream`，`event: status` + `data: <status JSON>`）：面板打开且处于待授权时订阅；仅在登录状态变化时推送（`connected/pending/userCode/intervalS/error/lastError` 指纹变化），`connected` 或不再 pending 即结束流（`cache-control: no-cache`、`x-accel-buffering: no`）。前端不再轮询 `/api/cloud/connect/poll`；该端点保留为手动单步轮询/测试用的回退 |
| `POST /api/cloud/token` | `{token}`（`sk-bf-…` 服务令牌）：用 `GET /v1/models` 校验后保存并返回 status；无效 → `401 CLOUD_AUTH_FAILED`；空白 → `400 INVALID_REQUEST` |
| `POST /api/cloud/disconnect` | 设备码模式 best-effort 调网关 `POST /api/auth/logout` 吊销 refresh token；删除本地凭据与模型缓存；若当前选中云端模型则回退到本地默认路由并持久化（无本地路由时 `modelConfigured=false`）；返回 status |
| `POST /api/cloud/refresh` | 强制刷新令牌（如需）、`/v1/models`、`/api/wallet`、`/api/me/subscription`、`/api/usage/requests`、`/api/notifications?limit=10`、`/api/payment/products` 并返回 status；模型列表变化会触发热重载路由。**通知与商品是辅助数据**：拉取失败时保留上次缓存、把原因写入 `noticesError`（商品失败保留旧 `products`），不让整个 refresh 失败 |
| `POST /api/cloud/notices/{id}/read` | 设备码模式：代理网关 `POST /api/notifications/{id}/read`（网关 404 视为已处理），重新拉取通知并返回 status；`id` 非正整数 → `400 INVALID_REQUEST`；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/notices/read-all` | 设备码模式：代理网关 `POST /api/notifications/read-all` 并刷新通知后返回 status；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/orders` | 设备码模式：`{productCode}`，本地生成一次性 `Idempotency-Key`（`bf-client-<uuid>`）调网关 `POST /api/payment/orders`，返回 `{orderNo,status,productCode,productType,amountFen,payUrl,createdAt,paidAt}`；`productCode` 必须匹配 `[A-Za-z0-9_-]{1,64}` 否则 `400 INVALID_REQUEST`；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `GET /api/cloud/orders/{orderNo}` | 设备码模式：代理网关 `GET /api/payment/orders/{orderNo}` 返回订单当前状态（前端每 2 秒轮询、最多 90 次）；`orderNo` 非法 → `400 INVALID_REQUEST`；订单不存在或响应异常 → `502 CLOUD_CONNECT_FAILED`；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `GET /api/cloud/usage/{requestId}` | 设备码模式：代理网关 `GET /api/usage/requests/{requestId}`，返回单条用量与价格快照（`inputUnitPriceMicrosPerMillion/outputUnitPriceMicrosPerMillion/priceRuleId/holdMicros/usageSource/...`）；网关 404 → 本地 `404 NOT_FOUND`；`requestId` 必须匹配 `[A-Za-z0-9_-]{4,80}` 否则 `400 INVALID_REQUEST`；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/password` | 设备码模式：`{currentPassword, newPassword}`，代理网关 `POST /api/me/password`（校验旧密码、bcrypt 更新、吊销该用户全部旧 refresh token 并返回新令牌族）；本地先校验新密码长度 8–72 位 → 否则 `400 INVALID_REQUEST`；网关 400/401（旧密码错误、新密码不合规）→ 本地 `400 INVALID_REQUEST` 并保留网关中文消息；成功后更新 `cloud-auth.json` 的 access/refresh 令牌并返回 status；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/subscription/renew` | 设备码模式：代理网关 `POST /api/me/subscription/renew`（**提前续费**：订阅生效中且未签约自动续费时即期可下单，支付后 `period_end` 从当前到期时间顺延、本期余额保留；已签约自动续费 → 网关 409，本地映射 `400 INVALID_REQUEST` 并保留中文消息）；返回 `{orderNo,status,payUrl,amountFen,productType,...}`，前端复用订单轮询直到 `PAID` 后刷新 status；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/subscription/change-plan` | 设备码模式：`{planCode}`，代理网关 `POST /api/me/subscription/change-plan`（**下期生效**的套餐变更：只登记待生效目标，本期套餐/权益/余额不动，不折算不退差额）；网关 400/404/409（已是当前套餐、套餐不存在/已下架、有一笔未完成续费订单）→ 本地 `400 INVALID_REQUEST` 并保留中文消息；`planCode` 必须匹配 `[A-Za-z0-9_-]{1,64}` 否则 `400 INVALID_REQUEST`；成功后用 `refresh()` 返回完整 status（`subscription.pendingChange` 为 `{planCode,planName,priceCents,includedMicros,periodDays,requestedAt}` 或 `null`）；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `DELETE /api/cloud/subscription/change-plan` | 设备码模式：撤销待生效套餐变更，代理网关 `DELETE /api/me/subscription/change-plan`（无待生效变更/有未完成续费订单 → 网关 409 → 本地 `400 INVALID_REQUEST` 并保留中文消息），成功后 `refresh()` 返回 status；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `GET /api/cloud/tickets` | 设备码模式：代理网关 `GET /api/me/tickets?limit=20` → `{items:[{ticketNo,category,subject,status,requestId,orderNo,assignedOpsId,createdAt,updatedAt,resolvedAt}], nextBeforeId}`；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/tickets` | 设备码模式：`{category(BILLING/USAGE/ACCOUNT/OTHER), subject, description, requestId?, orderNo?}`，代理网关 `POST /api/me/tickets`；本地仅校验标题/描述非空与 `requestId`/`orderNo` 格式，长度、类别、归属（请求编号/订单号必须属于当前账号）由网关校验，网关 400/404/409 → 本地 `400 INVALID_REQUEST` 并保留中文消息；返回工单详情（含 `messages`）；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `GET /api/cloud/tickets/{ticketNo}` | 设备码模式：代理网关 `GET /api/me/tickets/{ticketNo}`，返回完整对话；不存在或非本人 → 本地 `404 NOT_FOUND`；`ticketNo` 必须匹配 `^btk_[A-Za-z0-9]{4,32}$` 否则 `400 INVALID_REQUEST`；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/tickets/{ticketNo}/messages` | 设备码模式：`{body}`，代理网关 `POST /api/me/tickets/{ticketNo}/messages`，返回更新后的工单详情（已解决的工单会因读者回复重新打开为 `OPEN`/`IN_PROGRESS`）；空回复本地拒绝 `400`；网关 409（已结案等）→ 本地 `400 INVALID_REQUEST` 并保留中文消息；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/tickets/{ticketNo}/attachments` | 设备码模式：multipart `file`，代理网关 `POST /api/me/tickets/{ticketNo}/attachments`（PNG/JPEG/WebP/PDF/纯文本，≤2 MB，每工单 ≤5 个，服务端校验 magic bytes）；返回附件元数据 `{id,fileName,contentType,sizeBytes,uploaderRole,createdAt}`；网关 400/409（类型/大小/上限/已结案）→ 本地 `400 INVALID_REQUEST` 并保留中文消息；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `GET /api/cloud/tickets/{ticketNo}/attachments/{attachmentId}` | 设备码模式：代理网关下载附件并以 `Content-Type` 原样流式返回、`X-Content-Type-Options: nosniff`、`Cache-Control: no-store`；附件不存在/非本人 → 本地 `400 INVALID_REQUEST`（消息「附件不存在或已被删除。」）；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED`；云端令牌不进入浏览器 URL |
| `POST /api/cloud/tickets/{ticketNo}/satisfaction` | 设备码模式：`{satisfied: bool, note?}`，代理网关 `POST /api/me/tickets/{ticketNo}/satisfaction`（仅 RESOLVED/CLOSED 可评一次；网关 409 中文消息保留为本地 `400 INVALID_REQUEST`）；返回更新后的工单（含 `satisfaction`/`satisfactionNote`/`ratedAt`）；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `GET /api/cloud/kb?q=` | 设备码模式：代理网关 `GET /api/kb/articles?q=`（确定性关键词打分，标题 5 / 关键词 3 / 正文 1，中文无空格查询按字符二元组兜底，最多 3 条）→ `[{id,slug,title,bodyMd,tags,score}]`；本地要求 `q` 至少 2 个字符（否则 `400 INVALID_REQUEST`）；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `POST /api/cloud/kb/{articleId}/feedback` | 设备码模式：`{helpful: bool}`，代理网关 `POST /api/kb/articles/{id}/feedback` → `{id, helpfulCount, unhelpfulCount}`；文章不存在/草稿 → 本地 `400 INVALID_REQUEST`；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `GET /api/cloud/sessions` | 设备码模式：代理网关 `GET /api/me/sessions` → `{sessions:[{familyId, clientName, userAgent, createdAt, lastSeenAt}]}`（只含仍有效 refresh token 的令牌族）；`familyId` 不匹配 `[A-Za-z0-9]{8,64}` 的条目被忽略；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |
| `DELETE /api/cloud/sessions/{familyId}` | 设备码模式：代理网关 `DELETE /api/me/sessions/{familyId}`（网关 404 视为已失效并忽略），随后重新拉取并返回 `{sessions:[...]}`；`familyId` 非法 → `400 INVALID_REQUEST`；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED` |

服务令牌只能访问网关 `/v1/**`（网关 `/api/**` 仅接受 Access JWT）：因此 `mode="service-token"` 时 `capabilities.wallet/usage/notices/orders/account/tickets=false`，`wallet/subscription/recentUsage/notices/products` 为 `null`，且通知已读、下单、订单查询、单条用量、修改密码、设备会话、工单这些读者自助端点显式返回 `409 CLOUD_NOT_CONFIGURED`（提示改用设备码登录）；模型列表、模型选择与聊天仍可用。

错误码（`local/errors.py`）：`CLOUD_NOT_CONFIGURED`(409)、`CLOUD_UNREACHABLE`(503, `retryable=true`)、`CLOUD_AUTH_FAILED`(401)、`CLOUD_DEVICE_PENDING`(409, `retryable=true`)、`CLOUD_DEVICE_EXPIRED`(410)、`CLOUD_CONNECT_FAILED`(502, `retryable=true`)。

`GET /api/health` 增量字段：`cloud: {configured, connected, modelCount}`；云端模型路由项带 `cloud: true`（本地路由对象形状不变）；`routes` 为本地已配置路由 + 云端可用（`allowed != false`）模型，云端 provider 为 `bookfriend-cloud`，`contextWindow/maxOutputTokens` 来自网关 `/v1/models`。

## 4. 路由合并、选择与供给隔离

- 云端模型统一 provider `bookfriend-cloud`、协议 `chat_completions`，注册路由 id `bookfriend-cloud-chat`；`ModelEndpoint` 能力字段直接取网关返回值，缺少 `context_window/max_output_tokens` 的模型被忽略并在 status 的 `ignoredModels` 计数（不静默丢弃）。
- 有效模型 profile（上下文窗口/压缩阈值）由「本地端点 + 云端端点」共同计算（`compute_effective_profile`）；云端模型缺失能力字段不会进入候选集合。
- 模型选择 `PUT /api/model` 与 `data/model-selection.json` 持久化机制不变；重启后自动恢复云端选择（云端连接来自凭据文件 + 模型缓存）。
- **供给隔离**：选中云端模型时 `RoutePlan` 只包含云端路由，选中本地路由时只包含本地路由；回退（`allow_fallback_codes`）不会跨供给，因此订阅 402/429/5xx 不会偷偷消耗用户自己的 API Key，本地失败也不会偷偷消耗订阅额度。错误通过 SSE `lastTurnError` 显式展示（`QUOTA`/`RATE_LIMIT`/`AUTH` 等）。
- 连接/刷新/断开触发 `reload_cloud_routes()`：重算路由、选择、有效 profile 与已加载会话状态；未配置模型时创建的历史会话在云端连接后自动补建 Agent，已有会话路由同步到新计划（非运行中会话），**会话历史事件不因切换供给而改变**。

## 5. 前端

- 顶栏「云端」按钮（仅 `health.cloud.configured=true` 时显示；已连接时每 60 秒、窗口可见且 `visibilitychange` 聚焦时轻量刷新 status；有未读通知时显示未读数字徽标）+ `CloudPanel` 对话框：
  - 设备码配对（展示 `userCode` 与 `verificationUri`；面板打开且待授权时通过 `EventSource('/api/cloud/connect/events')` 接收本地服务推送，流结束/出错时关闭并在 2 秒后做一次 status 读取后重连，**不再定时轮询**）、粘贴服务令牌、已连接后的账号/余额/套餐/最近消费、刷新与断开；
  - 「打开云端网页（套餐、充值、账单与通知）」外链：`baseUrl` 派生 `${baseUrl}/reader`，仅接受 `http(s)`，新窗口 `noopener noreferrer`；服务令牌模式的说明文案同样给出该链接；
  - **通知**区块：最近通知列表（网关 5 类续费/额度通知 + `RENEWAL_AFTER_CANCEL`（取消自动续费后仍完成扣款，含订单号，指引联系运营退款）映射中文标签，后者显示为「取消后续费」）、单条「标为已读」、「全部已读」、`noticesError` 显式提示；
  - **充值 / 套餐**区块（`capabilities.orders && products.length`）：列出在售套餐/额度包与价格，点击「购买」→ `POST /api/cloud/orders` → 校验 `payUrl` 后新窗口打开收银台 → 每 2 秒轮询订单状态（最多 3 分钟），`PAID` 后自动刷新 status 并提示「支付成功，余额已更新」；无商品时退化为指向云端网页的链接；
  - **最近消费**每条带「明细」：`GET /api/cloud/usage/{requestId}` 展示模型、状态、是否估算计费（`usageSource=ESTIMATED`）、输入/输出 tokens、实扣、预冻结、单价与价格版本；明细内提供「复制请求编号」并有争议指引（复制后联系运营，运营可在后台 `GET /api/ops/requests?requestId=…` 精确定位该请求的计费与退款；网关不保存对话正文），剪贴板不可用时提示手动选中编号；
  - **解约确认中提示**：订阅视图 `agreementReleasePending=true`（读者已在网关侧关闭自动续费、本地已停扣但渠道解约尚未确认）时，余额区显示「自动续费已关闭，支付渠道解约确认中（系统会自动重试，不会再次扣款）」；此时仍可提前续费；
  - **取消后续费提示**：若读者已申请取消自动续费、但取消前已发起的代扣随后仍成功，网关写入 `RENEWAL_AFTER_CANCEL` 通知（不自动退款，指引携带订单号联系运营按未使用周期退款）；客户端在面板通知区块以「取消后续费」标签展示；
  - **提前续费**：订阅生效且未签约自动续费时，余额区块显示「提前续费」按钮（提示“现在支付下一周期，到期时间顺延，本期剩余额度保留”），点击 → `POST /api/cloud/subscription/renew` → 校验 `payUrl` 打开收银台 → 复用订单轮询到账；已签约自动续费不显示该按钮；
  - **变更套餐（下期生效）**：订阅生效且有其他在售套餐时，余额区列出其余套餐「下期改用 X（价）」按钮 → `POST /api/cloud/subscription/change-plan`；已有待生效变更时显示「下期将改用「X」（价 / 额度 起）」与「撤销变更」按钮；固定说明“本期套餐、权益与余额不变；下次续费（自动扣款或手动续费）时按新套餐扣款并发新额度，不折算、不退差额”；网关拒绝消息内联展示；
  - **争议与反馈**区块（`capabilities.tickets`，仅设备码模式）：工单列表（编号、标题、状态、更新时间）、「新建工单」表单（类别下拉、标题、描述、可选关联请求编号/订单号）、工单详情线程（我/运营发言 + 结论与说明 + 关闭提示「工单已结案，如需继续请新开工单」）与回复框；从「最近消费 → 明细」的「为此笔提交工单」会把该条请求编号预填进表单；网关拒绝消息内联展示、不丢表单内容；
  - **账号安全**区块（`capabilities.account`，仅设备码模式）：修改密码表单（当前密码/新密码/确认，前端校验 8–72 位与两次一致；成功后清空并提示「密码已修改，其他设备的登录已失效」；网关错误消息内联展示）；已登录设备列表（`clientName` 或「未知设备」、最近活动时间、「退出此设备」按钮，吊销后即时刷新列表；列表失败单独 `sessionsError` 提示不影响其余区块）；忘记密码说明（可在云端登录页用邮箱验证码自助重置——网关 `POST /api/auth/password/forgot|reset` 走 mock 邮件通道；也可联系运营重置一次性临时密码）；
  - 服务令牌模式明确提示无法读取余额与账单；错误内联展示。
- `CloudQuotaActions`：线程内 `QUOTA` 错误且云端已连接时展示下一步——按与网关 402 `error.actions` 相同的目录规则派生：可用额度包（`TOP_UP` 语义）、当前套餐之外的可订阅套餐（`UPGRADE` 语义）、本期重置时间（`WAIT_RESET` 语义）与「去云端网页充值 / 查看套餐」链接，不凭空制造购买选项。
- **逐条回复费用对齐**：`X-BookFriend-Request-Id` 响应头被流式传输层捕获到终止块（`FinishChunk.requestId`）→ `SuccessOutcome.provider_request_id` → `assistant/message` 事件数据 `providerRequestId` → 会话投影的消息对象带 `providerRequestId`（只加在渲染消息上，不进发给上游的 message 记录、也不含金额）。前端助手消息底部有「费用」按钮：点击才按 `GET /api/cloud/usage/{requestId}` 拉一次该回复的实扣、输入/输出 tokens、是否估算与请求编号，并可「复制编号」；折叠后再次展开不重复请求；无该字段（BYOK 本地模型）则不显示任何费用入口。
- 模型选择器对 `cloud: true` 的路由显示「云端」标记，搜索「云端」可过滤。
- `errorGuidance` 支持上下文 `{cloudConnected}`：云端连接时 `AUTH`/`QUOTA`/`RATE_LIMIT`/`STREAM_CLOSED` 等给出云端可行动提示（重新连接、面板购买额度包/套餐或云端网页处理、查看当前套餐与余额、切换本地模型、重试），未连接时保持原有 BYOK 文案。

## 6. 验收

`tests/test_local_cloud_contracts.py`（环回 `tests/support/cloud_stub.py` 替代外部网关边界，真实本地 FastAPI + httpx/TestClient）：

1. 未配置休眠：`/api/cloud/status` 全字段默认值、`/api/health` 增量为 `configured=false/connected=false/modelCount=0`、既有路由对象形状不变、所有云端写接口 `409 CLOUD_NOT_CONFIGURED`。
2. 设备码登录：`login.pending` → 409 待授权 → 授权后自动连接；账号/模型/钱包/套餐/最近消费；令牌只落盘不进入任何响应；health 路由/能力字段；云端会话真实聊天经网关（带访问令牌）。
3. 服务令牌模式：模型与聊天可用、余额能力显式不可用、无效/空白令牌错误映射。
4. 本地与云端模型合并、切换持久化、重启恢复，切换供给后同一会话历史完整保留。
5. 订阅 402（`QUOTA`）与 401（`AUTH`）显式报错且不回落本地 provider；显式切回本地后正常聊天。
6. 刷新更新钱包与模型列表、模型变化触发热重载、短 TTL 令牌按刷新窗口轮换；访问令牌被提前吊销时 401 自动刷新重试一次。
7. 断开：回退本地模型并持久化、清空凭据/模型缓存、会话历史保留；无本地模型时 `MODEL_NOT_CONFIGURED`，设备码模式调用网关登出吊销 refresh token。
8. 未配置模型的存量会话在连接云端后自动可用。
9. 错误映射：设备码过期 `410 CLOUD_DEVICE_EXPIRED`、网关不可达 `503 CLOUD_UNREACHABLE`、凭据文件损坏 `lastError` 显式提示且不进入已连接状态。
10. 设备码模式的 status 暴露 `notices`（未读数与条目）与 `products`，`capabilities.{notices,orders}` 为 `true`；单条已读、全部已读后未读数来自网关刷新，未知通知 id 容忍 404，非法 id 拒绝。
11. 通知/商品拉取失败不使 refresh 失败：保留上次 `notices` 缓存并写 `noticesError`，恢复后清空。
12. 服务令牌模式 `notices/products` 为 `null`、`capabilities.{notices,orders}=false`，通知与订单/用量端点显式 `409 CLOUD_NOT_CONFIGURED`，且不向网关发通知请求。
13. 下单/订单查询/单条用量：`POST /api/cloud/orders` 带幂等键创建并返回 `payUrl`，订单状态 `CREATED→PAID` 可查询；非法 `productCode/orderNo` 拒绝，网关商品不存在映射 `502 CLOUD_CONNECT_FAILED`；单条用量返回价格快照字段，不存在 → `404 NOT_FOUND`，非法 id → `400 INVALID_REQUEST`。
14. 改密码：旧密码错误保留网关中文消息（`400 INVALID_REQUEST`）、新密码过短本地拒绝、成功后本地凭据换新（旧 refresh 失效、`cloud-auth.json` 更新）且 status 不回显令牌；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED`。
15. 设备会话：列表返回规范化会话，吊销后返回刷新后的列表（网关 404 容忍）；非法 `familyId` → `400 INVALID_REQUEST`；服务令牌模式 → `409` 且不访问网关 `/api/me/sessions`。
16. 提前续费：`POST /api/cloud/subscription/renew` 返回续费订单（`PAYING` + `payUrl`），可用 `GET /api/cloud/orders/{orderNo}` 轮询到 `PAID`；已签约自动续费（网关 409）映射 `400 INVALID_REQUEST` 并保留“自动续费”消息；服务令牌模式 → `409 CLOUD_NOT_CONFIGURED`。
17. 订阅视图透传：网关 `/api/me/subscription` 新增的 `agreementReleasePending` 直接进入 `status.subscription`，面板据此展示解约确认中提示（服务端语义见网关 README：本地先停扣、任务补偿解约）。
18. 设备码状态 SSE：已连接后 `GET /api/cloud/connect/events` 立即返回一帧 `event: status`（`connected=true`）并关流；待授权时先推 `pending=true` 帧（含 userCode），浏览器批准后推 `connected=true` 帧并关流，全程不调用 `/api/cloud/connect/poll`。
19. 慢轮询：网关对 device token 返回 429 `slow_down` 时，客户端把 `login.intervalS` 增加 5 秒（本次测试 0.05 → 5.05）并继续等待，不将慢速提示当硬失败。
20. 下期套餐变更：`POST /api/cloud/subscription/change-plan` 写入 `subscription.pendingChange` 且当前 `planCode` 与 `periodRemainingMicros` 不变；同一请求体原样转发网关（`{planCode}`）；已是当前套餐 / 有未完成续费订单（网关 409）保留中文消息映射 `400 INVALID_REQUEST`；非法/不存在的 `planCode` 拒绝；`DELETE` 后 `pendingChange` 为 `null`，重复撤销保留“没有待生效的套餐变更”；服务令牌模式两接口均 `409 CLOUD_NOT_CONFIGURED` 且不访问网关。
21. 争议入口：明细中「复制请求编号」把 `requestId` 写入剪贴板并提示“已复制，可发给运营核对”；剪贴板不可用时报“无法自动复制，请手动选中上方的请求编号。”；`tests/features/CloudPanel.test.tsx` 覆盖，运营侧由网关 `GET /api/ops/requests?requestId=…` 按编号精确定位（他人/不存在返回空列表）。
22. 逐条费用：网关响应的 `X-BookFriend-Request-Id` 被写入该条 `assistant/message` 的 `providerRequestId`（契约测试断言消息带编号且不含金额字段；云端桩每次聊天递增一个 `bfreq_stub_chat_NNN` 头）；前端 `MessageCost` 点击后请求一次 `/api/cloud/usage/{id}` 展示「实扣 ¥… · 输入/输出 tokens · 是否估算 · 请求编号」与复制按钮，折叠再展开不重复请求，404 展示网关中文消息；本地 BYOK 回复（无编号）不显示费用入口。单测 `tests/features/MessageCost.test.tsx`（3 例）。
23. 工单：`POST /api/cloud/tickets` 原样转发 `{category, subject, description, requestId?}`（类别本地大写化）；网关类别/归属校验失败（`工单类别不正确`、`请求编号不存在或不属于当前账号`、`订单号不存在或不属于当前账号`）映射 `400 INVALID_REQUEST` 并保留中文消息；非法 `ticketNo`/空回复本地拒绝；不存在的工单 → `404 NOT_FOUND`；回复追加消息且 `已结案` 网关 409 保留消息；服务令牌模式四端点均 `409 CLOUD_NOT_CONFIGURED` 且不访问网关 `/api/me/tickets`。
24. 工单入口联动：面板「最近消费 → 明细」点「为此笔提交工单」打开新建表单并预填 `requestId`；`CloudTickets` 测试覆盖从草稿打开、提交、追加回复、只读已结案工单、拒绝时保留错误与表单（`tests/features/CloudTickets.test.tsx` 4 例）；面板测试断言明细按钮 → 表单预填（`tests/features/CloudPanel.test.tsx`）。
25. 工单附件：`POST /api/cloud/tickets/{ticketNo}/attachments` 以 multipart 转发网关，成功返回附件元数据且工单详情的 `attachments` 立即包含它（不含 `content`）；`GET /api/cloud/tickets/{ticketNo}/attachments/{id}` 以 `nosniff` 头返回原字节；不支持类型 → `400` 保留网关消息「仅支持」；已结案 → `400` 保留「已结案」；不存在 → `400`「附件不存在」；服务令牌模式两端点均 `409 CLOUD_NOT_CONFIGURED` 且不访问网关 `/api/me/tickets`。
26. 云端 E2E：`E2E_CLOUD=1` 让 `frontend/e2e/fixture_server.py` 启动回环 `CloudGatewayStub` 并开放 `POST /__e2e/cloud/approve`；`frontend/e2e/cloud.spec.ts` 用真浏览器完成 设备码（SSE 推送）→ 创建工单 → 上传/下载附件 → 回复，断言无 page error。
27. 知识库自助与满意度：`GET /api/cloud/kb?q=` 短查询本地 400，命中「重复扣费」返回 slug `dup-charge` 且 score>0，无匹配返回 `[]`；反馈 `helpful` 累加对应计数，缺失文章 400「文章不存在」；满意度在工单未解决时 400「解决后」、解决后成功写入 `satisfaction=1`/说明、重复评价 400「已评价」、非法 ticketNo 400；服务令牌模式三个端点均 `409 CLOUD_NOT_CONFIGURED` 且不访问网关 `/api/kb/articles`。
28. 面板 UI：`CloudTickets` 新建表单「先搜知识库」用标题+描述查询并展示命中文章（有帮助（已解决）/没解决 两种反馈，反馈后显示计数提示）；详情显示「处理人：工作人员（显示名）/待工作人员认领」；已解决/已结案工单显示「这次处理你满意吗？」满意度按钮并在提交后显示「我的评价：满意/不满意 · 说明」；`CloudTickets.test.tsx` 5 例（新增 1 例覆盖评价 + 知识库检索反馈），云端 E2E `cloud.spec.ts` 扩为 设备码→工单→附件→回复→切云端模型对话→费用明细→购买额度包轮询 PAID。

前端单测：`tests/features/CloudPanel.test.tsx`（含外链、通知与已读、下单轮询到账、提前续费下单、下期套餐变更与撤销、明细复制请求编号、单条费用明细、改密码与设备列表/吊销、设备码 SSE 推送替代轮询）、`tests/features/MessageCost.test.tsx`（逐条回复费用）、`tests/features/CloudTickets.test.tsx`（工单提交/回复/只读/错误）、`tests/features/CloudQuotaActions.test.tsx`、`tests/api/cloud.test.ts`、`tests/lib/errorGuidance.test.ts`（云端文案）、`tests/features/ModelSelect.test.tsx`（云端标记与搜索）。
