"""Loopback gateway stub for BookFriend cloud (Phase 1) contract tests.

Replaces only the external gateway boundary: device-code flow, rotating refresh tokens,
reader APIs (/api/me, /api/wallet, /api/me/subscription, /api/usage/requests) and
OpenAI-compatible /v1/models + /v1/chat/completions (SSE, with switchable error modes).
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def _sse(*events: dict[str, Any]) -> bytes:
    body = b"".join(
        b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n"
        for event in events
    )
    return body + b"data: [DONE]\n\n"


class CloudGatewayStub:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.requests: list[dict[str, Any]] = []
        self.models: list[dict[str, Any]] = [
            {
                "id": "cloud-flash",
                "object": "model",
                "created": 1_700_000_000,
                "owned_by": "bookfriend",
                "context_window": 128_000,
                "max_output_tokens": 8_192,
                "display_name": "云端轻量模型",
                "allowed": True,
                "x_bf_multiplier": 1.0,
            },
            {
                "id": "cloud-pro",
                "object": "model",
                "created": 1_700_000_000,
                "owned_by": "bookfriend",
                "context_window": 256_000,
                "max_output_tokens": 16_384,
                "display_name": "云端增强模型",
                "allowed": True,
                "x_bf_multiplier": 2.5,
            },
        ]
        self.wallet: dict[str, Any] = {
            "userId": 7,
            "subBalanceMicros": 5_000_000,
            "subHeldMicros": 0,
            "subAvailableMicros": 5_000_000,
            "packBalanceMicros": 1_000_000,
            "packHeldMicros": 0,
            "packAvailableMicros": 1_000_000,
            "totalAvailableMicros": 6_000_000,
            "updatedAt": "2026-12-31T00:00:00Z",
        }
        self.subscription: dict[str, Any] = {
            "active": True,
            "status": "ACTIVE",
            "planCode": "reader-pro",
            "planName": "书友专业版",
            "periodEnd": "2027-01-30T00:00:00Z",
            "includedMicros": 10_000_000,
            "periodUsedMicros": 5_000_000,
            "periodRemainingMicros": 5_000_000,
        }
        self.usage_items: list[dict[str, Any]] = [
            {
                "id": 101,
                "requestId": "bfreq_stub_1",
                "model": "cloud-flash",
                "stream": True,
                "status": "COMPLETED",
                "settleStatus": "SETTLED",
                "promptTokens": 120,
                "completionTokens": 30,
                "costMicros": 45_000,
                "usageSource": "REPORTED",
                "errorCode": None,
                "ttftMs": 320,
                "totalMs": 2100,
                "createdAt": "2026-12-31T01:00:00Z",
                "finishedAt": "2026-12-31T01:00:02Z",
            }
        ]
        self.notices: list[dict[str, Any]] = [
            {
                "id": 11,
                "kind": "QUOTA_WARN",
                "title": "本期额度已使用 80%",
                "body": "本期订阅额度即将用完，可提前购买额度包。",
                "read": False,
                "createdAt": "2026-12-31T02:00:00Z",
            },
            {
                "id": 12,
                "kind": "RENEWAL_UPCOMING",
                "title": "套餐即将到期",
                "body": "月卡将在 3 天后到期。",
                "read": False,
                "createdAt": "2026-12-31T02:05:00Z",
            },
            {
                "id": 13,
                "kind": "RENEWAL_FAILED",
                "title": "自动续费扣款失败",
                "body": "将在 6 小时后重试。",
                "read": True,
                "createdAt": "2026-12-31T02:10:00Z",
            },
        ]
        self.notices_fail = False
        self.products: list[dict[str, Any]] = [
            {
                "code": "pack-10",
                "name": "额度包 10 元",
                "productType": "PACK",
                "priceCents": 1000,
                "includedMicros": 10_000_000,
            },
            {
                "code": "reader-monthly",
                "name": "读者月卡",
                "productType": "PLAN",
                "priceCents": 1990,
                "includedMicros": 30_000_000,
            },
        ]
        self.orders: dict[str, dict[str, Any]] = {}
        self.order_counter = 0
        self.current_password = "Reader#Passw0rd"
        self.open_renewal_order = False
        self.ticket_counter = 0
        self.tickets: dict[str, dict[str, Any]] = {}
        self.ticket_attachments: dict[str, list[dict[str, Any]]] = {}
        self.attachment_counter = 0
        self.kb_articles: list[dict[str, Any]] = [
            {
                "id": 1,
                "slug": "dup-charge",
                "title": "为什么会出现重复扣费",
                "bodyMd": "一次回答只会结算一次：预冻结不是实扣，结算后会释放多余冻结并退回未用部分。",
                "tags": ["扣费", "退款"],
                "status": "PUBLISHED",
                "helpfulCount": 0,
                "unhelpfulCount": 0,
            }
        ]
        self.plan_catalog: dict[str, dict[str, Any]] = {
            "reader-pro-plus": {
                "name": "书友旗舰版",
                "priceCents": 3990,
                "includedMicros": 8_000_000,
                "periodDays": 30,
            },
            "reader-lite": {
                "name": "书友轻量版",
                "priceCents": 990,
                "includedMicros": 1_000_000,
                "periodDays": 30,
            },
        }
        self.sessions: list[dict[str, Any]] = [
            {
                "familyId": "fam0123456789abcdef",
                "clientName": "BookFriend",
                "userAgent": "pytest/1.0",
                "createdAt": "2026-12-31T01:00:00Z",
                "lastSeenAt": "2026-12-31T02:00:00Z",
            },
            {
                "familyId": "famfedcba9876543210",
                "clientName": "web-browser",
                "userAgent": "Mozilla/5.0",
                "createdAt": "2026-12-30T10:00:00Z",
                "lastSeenAt": "2026-12-30T11:00:00Z",
            },
        ]
        self.chat_mode = "ok"
        self.chat_text = "这是来自云端的回复。"
        self.chat_counter = 0
        self.last_chat_request_id: str | None = None
        self.chat_prompt_tokens = 12
        self.chat_completion_tokens = 5
        self.user: dict[str, Any] = {
            "id": 7,
            "email": "reader@cloud.test",
            "role": "READER",
        }
        self.access_expires_in: float = 3600.0
        self.valid_access_tokens: set[str] = set()
        self.valid_refresh_tokens: set[str] = set()
        self.service_tokens: set[str] = {"sk-bf-cloudstub"}
        self.device_states: dict[str, str] = {}
        self.device_codes_by_user_code: dict[str, str] = {}
        self.device_token_slow_down_times = 0
        self.device_counter = 0
        self.token_counter = 0
        self.refresh_count = 0
        self.logout_count = 0
        self.last_access_token: str | None = None
        self.last_refresh_token: str | None = None
        self._server = self._start_server()
        self.port = int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._server.server_thread.join(5.0)

    # ---------- test controls ----------

    def approve_device(self, user_code: str | None = None) -> None:
        with self._lock:
            if user_code is None:
                for code, state in list(self.device_states.items()):
                    if state == "PENDING":
                        self.device_states[code] = "APPROVED"
                return
            device_code = self.device_codes_by_user_code.get(user_code)
            if device_code is None:
                raise AssertionError(f"unknown user code {user_code}")
            self.device_states[device_code] = "APPROVED"

    def expire_devices(self) -> None:
        with self._lock:
            for code, state in list(self.device_states.items()):
                if state in {"PENDING", "APPROVED"}:
                    self.device_states[code] = "EXPIRED"

    def revoke_access_tokens(self) -> None:
        with self._lock:
            self.valid_access_tokens.clear()

    def pay_order(self, order_no: str) -> None:
        with self._lock:
            if order_no not in self.orders:
                raise AssertionError(f"unknown order {order_no}")
            self.orders[order_no]["status"] = "PAID"
            self.orders[order_no]["paidAt"] = "2026-12-31T03:01:00Z"

    def add_model(self, **overrides: Any) -> dict[str, Any]:
        entry = {
            "id": "cloud-mini",
            "object": "model",
            "created": 1_700_000_000,
            "owned_by": "bookfriend",
            "context_window": 32_000,
            "max_output_tokens": 4_096,
            "display_name": "云端迷你模型",
            "allowed": True,
            "x_bf_multiplier": 0.5,
        }
        entry.update(overrides)
        with self._lock:
            self.models.append(entry)
        return entry

    def requests_to(self, path: str) -> list[dict[str, Any]]:
        with self._lock:
            return [item for item in self.requests if item["path"] == path]

    def chat_requests(self) -> list[dict[str, Any]]:
        return self.requests_to("/v1/chat/completions")

    # ---------- internal HTTP ----------

    def _issue_tokens(self) -> dict[str, Any]:
        with self._lock:
            self.token_counter += 1
            counter = self.token_counter
            access = f"at_cloud_{counter}"
            refresh = f"rt_cloud_{counter}"
            self.valid_access_tokens.add(access)
            self.valid_refresh_tokens.add(refresh)
            self.last_access_token = access
            self.last_refresh_token = refresh
            return {
                "accessToken": access,
                "refreshToken": refresh,
                "tokenType": "Bearer",
                "expiresIn": self.access_expires_in,
                "user": dict(self.user),
            }

    def _handle(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        raw: bytes,
        query: str = "",
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        with self._lock:
            self.requests.append(
                {
                    "method": method,
                    "path": path,
                    "headers": dict(headers),
                    "body": body,
                }
            )
        if method == "POST" and path == "/api/auth/device/start":
            name = body.get("clientName") if isinstance(body, dict) else None
            if not isinstance(name, str) or not name.strip():
                return self._api_error(400, "INVALID_REQUEST", "clientName is required")
            with self._lock:
                self.device_counter += 1
                device_code = f"dc_cloud_{self.device_counter}"
                user_code = "WXYZ-2345"
                self.device_states[device_code] = "PENDING"
                self.device_codes_by_user_code[user_code] = device_code
            return self._json(
                200,
                {
                    "deviceCode": device_code,
                    "userCode": user_code,
                    "verificationUri": "http://cloud.test/device",
                    "intervalS": 0.05,
                    "expiresInS": 60,
                },
            )
        if method == "POST" and path == "/api/auth/device/token":
            with self._lock:
                if self.device_token_slow_down_times > 0:
                    self.device_token_slow_down_times -= 1
                    return self._api_error(429, "slow_down", "请放慢轮询")
            device_code = body.get("deviceCode") if isinstance(body, dict) else None
            with self._lock:
                state = self.device_states.get(str(device_code))
                if state is None:
                    return self._api_error(404, "DEVICE_CODE_INVALID", "设备码无效")
                if state == "PENDING":
                    return self._api_error(428, "AUTHORIZATION_PENDING", "等待授权")
                if state == "EXPIRED":
                    return self._api_error(400, "DEVICE_CODE_EXPIRED", "配对已过期")
                if state == "USED":
                    return self._api_error(400, "DEVICE_CODE_INVALID", "设备码已使用")
                self.device_states[str(device_code)] = "USED"
            return self._json(200, self._issue_tokens())
        if method == "POST" and path == "/api/auth/refresh":
            refresh_token = body.get("refreshToken") if isinstance(body, dict) else None
            with self._lock:
                if refresh_token not in self.valid_refresh_tokens:
                    return self._api_error(401, "TOKEN_INVALID", "刷新令牌无效")
                self.valid_refresh_tokens.discard(refresh_token)
                self.refresh_count += 1
            return self._json(200, self._issue_tokens())
        if method == "POST" and path == "/api/auth/logout":
            refresh_token = body.get("refreshToken") if isinstance(body, dict) else None
            with self._lock:
                self.logout_count += 1
                if refresh_token:
                    self.valid_refresh_tokens.discard(refresh_token)
            return 204, {}, b""
        bearer = headers.get("authorization", "")
        token = bearer[7:].strip() if bearer.lower().startswith("bearer ") else ""
        if path.startswith("/v1/"):
            with self._lock:
                allowed = token in self.valid_access_tokens or token in self.service_tokens
            if not allowed:
                return self._openai_error(401, "TOKEN_INVALID", "令牌无效或已过期", "authentication_error")
            if method == "GET" and path == "/v1/models":
                with self._lock:
                    data = [dict(item) for item in self.models]
                return self._json(200, {"object": "list", "data": data})
            if method == "POST" and path == "/v1/chat/completions":
                with self._lock:
                    mode = self.chat_mode
                if mode == "quota":
                    return self._json(
                        402,
                        {
                            "error": {
                                "message": "云端余额不足，请充值或购买额度包。",
                                "type": "insufficient_quota",
                                "code": "INSUFFICIENT_BALANCE",
                                "actions": [
                                    {"type": "TOP_UP", "productCodes": ["pack-10"]}
                                ],
                            }
                        },
                    )
                if mode == "rate_limit":
                    return self._json(
                        429,
                        {
                            "error": {
                                "message": "请求过于频繁，请稍后再试。",
                                "type": "rate_limit_error",
                                "code": "RATE_LIMITED",
                                "retryAfterSeconds": 3,
                            }
                        },
                    )
                if mode == "auth":
                    return self._openai_error(401, "TOKEN_INVALID", "令牌已被吊销", "authentication_error")
                if mode == "server":
                    return self._openai_error(500, "UPSTREAM_FAILED", "上游失败", "server_error")
                events = (
                    {"choices": [{"delta": {"content": self.chat_text}}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                    {
                        "choices": [],
                        "usage": {
                            "prompt_tokens": self.chat_prompt_tokens,
                            "completion_tokens": self.chat_completion_tokens,
                            "total_tokens": self.chat_prompt_tokens + self.chat_completion_tokens,
                        },
                    },
                )
                chunks = b"".join(
                    b"data: " + json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n\n"
                    for event in events
                ) + b"data: [DONE]\n\n"
                with self._lock:
                    self.chat_counter += 1
                    request_id = f"bfreq_stub_chat_{self.chat_counter:03d}"
                    self.last_chat_request_id = request_id
                    model_name = (
                        str(body.get("model"))
                        if isinstance(body, dict) and body.get("model")
                        else "cloud-flash"
                    )
                    self.usage_items.insert(
                        0,
                        {
                            "id": 200 + self.chat_counter,
                            "requestId": request_id,
                            "model": model_name,
                            "stream": True,
                            "status": "COMPLETED",
                            "settleStatus": "SETTLED",
                            "promptTokens": 120,
                            "completionTokens": 30,
                            "costMicros": 45_000,
                            "usageSource": "REPORTED",
                            "errorCode": None,
                            "ttftMs": 120,
                            "totalMs": 800,
                            "createdAt": "2026-12-31T08:00:00Z",
                            "finishedAt": "2026-12-31T08:00:01Z",
                        },
                    )
                headers = {
                    "Content-Type": "text/event-stream",
                    "Connection": "close",
                    "X-BookFriend-Request-Id": request_id,
                }
                return 200, headers, chunks
            return self._openai_error(404, "NOT_FOUND", "未知路径", "invalid_request_error")
        with self._lock:
            allowed = token in self.valid_access_tokens
        if not allowed:
            return self._api_error(401, "TOKEN_INVALID", "令牌无效或已过期")
        if method == "POST" and path == "/api/me/tickets":
            body_map = body if isinstance(body, dict) else {}
            category = str(body_map.get("category") or "").upper()
            if category not in {"BILLING", "USAGE", "ACCOUNT", "OTHER"}:
                return self._api_error(400, "INVALID_REQUEST", "工单类别不正确")
            request_id = body_map.get("requestId")
            if request_id is not None:
                known_requests = {item["requestId"] for item in self.usage_items}
                if request_id not in known_requests:
                    return self._api_error(
                        400, "INVALID_REQUEST", "请求编号不存在或不属于当前账号"
                    )
            order_no = body_map.get("orderNo")
            if order_no is not None and order_no not in self.orders:
                return self._api_error(
                    400, "INVALID_REQUEST", "订单号不存在或不属于当前账号"
                )
            with self._lock:
                self.ticket_counter += 1
                ticket_no = f"btk_t{self.ticket_counter:019d}"
                ticket = {
                    "ticketNo": ticket_no,
                    "category": category,
                    "subject": str(body_map.get("subject") or ""),
                    "status": "OPEN",
                    "requestId": request_id,
                    "orderNo": order_no,
                    "resolution": None,
                    "resolutionNote": None,
                    "assignedOpsId": None,
                    "staffName": None,
                    "priority": "P2",
                    "userId": None,
                    "userEmail": None,
                    "createdAt": "2026-12-31T08:00:00Z",
                    "updatedAt": "2026-12-31T08:00:00Z",
                    "resolvedAt": None,
                    "closedAt": None,
                    "satisfaction": None,
                    "satisfactionNote": None,
                    "ratedAt": None,
                    "attachments": [],
                    "messages": [
                        {
                            "id": 1,
                            "authorRole": "READER",
                            "body": str(body_map.get("description") or ""),
                            "createdAt": "2026-12-31T08:00:00Z",
                        }
                    ],
                }
                self.tickets[ticket_no] = ticket
                return self._json(201, dict(ticket))
        if method == "GET" and path == "/api/me/tickets":
            with self._lock:
                items = []
                for ticket in reversed(list(self.tickets.values())):
                    items.append({key: value for key, value in ticket.items() if key != "messages"})
                return self._json(200, {"items": items, "nextBeforeId": None})
        if (
            method == "POST"
            and path.startswith("/api/me/tickets/")
            and path.endswith("/attachments")
        ):
            ticket_no = path.split("/")[4]
            with self._lock:
                ticket = self.tickets.get(ticket_no)
                if ticket is None:
                    return self._api_error(404, "NOT_FOUND", "工单不存在")
                if ticket["status"] == "CLOSED":
                    return self._api_error(409, "CONFLICT", "工单已结案，不能继续上传附件")
            parsed = self._parse_multipart(headers.get("content-type", ""), raw)
            if parsed is None:
                return self._api_error(400, "INVALID_REQUEST", "附件内容为空")
            file_name, file_type, content = parsed
            if file_type not in {
                "image/png",
                "image/jpeg",
                "image/webp",
                "application/pdf",
                "text/plain",
            }:
                return self._api_error(
                    400, "INVALID_REQUEST", "仅支持 PNG / JPEG / WebP / PDF / 纯文本附件"
                )
            if len(content) > 2 * 1024 * 1024:
                return self._api_error(
                    400, "INVALID_REQUEST", "附件超过大小上限（2 MB）"
                )
            with self._lock:
                existing = self.ticket_attachments.setdefault(ticket_no, [])
                if len(existing) >= 5:
                    return self._api_error(
                        409, "CONFLICT", "每个工单最多 5 个附件"
                    )
                self.attachment_counter += 1
                attachment = {
                    "id": self.attachment_counter,
                    "fileName": file_name or "attachment",
                    "contentType": file_type,
                    "sizeBytes": len(content),
                    "uploaderRole": "READER",
                    "createdAt": "2026-12-31T09:00:00Z",
                    "content": content,
                }
                existing.append(attachment)
                ticket["attachments"] = [
                    self._public_attachment(item) for item in existing
                ]
                return self._json(201, self._public_attachment(attachment))
        if (
            method == "GET"
            and path.startswith("/api/me/tickets/")
            and "/attachments/" in path
        ):
            parts = path.split("/")
            ticket_no = parts[4]
            raw_id = parts[6]
            with self._lock:
                match = None
                if raw_id.isdigit():
                    match = next(
                        (
                            item
                            for item in self.ticket_attachments.get(ticket_no, [])
                            if item["id"] == int(raw_id)
                        ),
                        None,
                    )
            if match is None:
                return self._api_error(404, "NOT_FOUND", "附件不存在")
            from urllib.parse import quote

            disposition = (
                "attachment; filename*=UTF-8''" + quote(match["fileName"])
            )
            return (
                200,
                {
                    "Content-Type": match["contentType"],
                    "Content-Disposition": disposition,
                    "X-Content-Type-Options": "nosniff",
                    "Connection": "close",
                },
                match["content"],
            )
        if method == "GET" and path.startswith("/api/me/tickets/"):
            ticket_no = path.rsplit("/", 1)[-1]
            with self._lock:
                ticket = self.tickets.get(ticket_no)
                if ticket is None:
                    return self._api_error(404, "NOT_FOUND", "工单不存在")
                return self._json(200, dict(ticket))
        if method == "POST" and path.startswith("/api/me/tickets/") and path.endswith("/messages"):
            ticket_no = path.split("/")[4]
            body_map = body if isinstance(body, dict) else {}
            with self._lock:
                ticket = self.tickets.get(ticket_no)
                if ticket is None:
                    return self._api_error(404, "NOT_FOUND", "工单不存在")
                if ticket["status"] == "CLOSED":
                    return self._api_error(409, "CONFLICT", "工单已结案，如需继续请新开工单")
                ticket["messages"].append(
                    {
                        "id": len(ticket["messages"]) + 1,
                        "authorRole": "READER",
                        "body": str(body_map.get("body") or ""),
                        "createdAt": "2026-12-31T08:30:00Z",
                    }
                )
                if ticket["status"] == "RESOLVED":
                    ticket["status"] = (
                        "IN_PROGRESS" if ticket.get("assignedOpsId") is not None else "OPEN"
                    )
                    ticket["resolution"] = None
                    ticket["resolutionNote"] = None
                    ticket["resolvedAt"] = None
                ticket["updatedAt"] = "2026-12-31T08:30:00Z"
                return self._json(200, dict(ticket))
        if method == "GET" and path == "/api/me":
            with self._lock:
                return self._json(200, dict(self.user))
        if method == "GET" and path == "/api/wallet":
            with self._lock:
                return self._json(200, dict(self.wallet))
        if method == "POST" and path == "/api/me/password":
            body_map = body if isinstance(body, dict) else {}
            if body_map.get("currentPassword") != self.current_password:
                return self._api_error(401, "INVALID_CREDENTIALS", "当前密码不正确")
            with self._lock:
                self.current_password = str(body_map.get("newPassword") or "")
                # Real gateway revokes every existing refresh token on password change.
                self.valid_refresh_tokens.clear()
                tokens = self._issue_tokens()
            return self._json(200, tokens)
        if method == "GET" and path == "/api/me/sessions":
            with self._lock:
                return self._json(200, {"sessions": [dict(item) for item in self.sessions]})
        if method == "DELETE" and path.startswith("/api/me/sessions/"):
            family_id = path.rsplit("/", 1)[-1]
            with self._lock:
                before = len(self.sessions)
                self.sessions = [item for item in self.sessions if item["familyId"] != family_id]
                if len(self.sessions) == before:
                    return self._api_error(404, "NOT_FOUND", "会话不存在或已失效")
            return 204, {}, b""
        if method == "POST" and path == "/api/me/subscription/change-plan":
            body_map = body if isinstance(body, dict) else {}
            plan_code = str(body_map.get("planCode") or "")
            with self._lock:
                if self.open_renewal_order:
                    return self._api_error(
                        409,
                        "CONFLICT",
                        "有一笔未完成的续费订单，请先完成支付或等待订单过期后再变更套餐",
                    )
                if plan_code == self.subscription.get("planCode"):
                    return self._api_error(409, "CONFLICT", "已是当前套餐，无需变更")
                if plan_code == "missing-plan":
                    return self._api_error(404, "NOT_FOUND", "套餐不存在")
                if plan_code not in self.plan_catalog:
                    return self._api_error(409, "CONFLICT", "套餐已下架，无法变更为该套餐")
                target = self.plan_catalog[plan_code]
                self.subscription = {
                    **self.subscription,
                    "pendingChange": {
                        "planCode": plan_code,
                        "planName": target["name"],
                        "priceCents": target["priceCents"],
                        "includedMicros": target["includedMicros"],
                        "periodDays": target.get("periodDays", 30),
                        "requestedAt": "2026-12-31T06:00:00Z",
                    },
                }
                return self._json(200, dict(self.subscription))
        if method == "DELETE" and path == "/api/me/subscription/change-plan":
            with self._lock:
                if not self.subscription.get("pendingChange"):
                    return self._api_error(409, "CONFLICT", "没有待生效的套餐变更")
                if self.open_renewal_order:
                    return self._api_error(
                        409,
                        "CONFLICT",
                        "有一笔未完成的续费订单，请先完成支付或等待订单过期后再撤销套餐变更",
                    )
                cleared = {k: v for k, v in self.subscription.items() if k != "pendingChange"}
                self.subscription = {**cleared, "pendingChange": None}
                return self._json(200, dict(self.subscription))
        if method == "GET" and path == "/api/me/subscription":
            with self._lock:
                return self._json(200, dict(self.subscription))
        if method == "POST" and path == "/api/me/subscription/renew":
            with self._lock:
                if self.subscription.get("autoRenew") is True:
                    return self._api_error(
                        409, "CONFLICT", "已开启自动续费，到期将自动扣款；如需手动续订或提前续费请先取消自动续费"
                    )
                self.order_counter += 1
                order_no = f"BFP20261231{self.order_counter:04d}"
                order = {
                    "orderNo": order_no,
                    "status": "CREATED",
                    "productCode": self.subscription.get("planCode") or "reader-monthly",
                    "productType": "PLAN",
                    "amountFen": 1990,
                    "includedMicros": self.subscription.get("includedMicros") or 10_000_000,
                    "payUrl": f"{self.base_url}/vp/cashier/{order_no}",
                    "createdAt": "2026-12-31T04:00:00Z",
                    "paidAt": None,
                    "idempotencyKey": f"renew-{order_no}",
                }
                self.orders[order_no] = order
                return self._json(
                    201,
                    {
                        "orderNo": order_no,
                        "amountFen": order["amountFen"],
                        "includedMicros": order["includedMicros"],
                        "status": "PAYING",
                        "payUrl": order["payUrl"],
                        "expireAt": "2026-12-31T04:30:00Z",
                    },
                )
        if method == "GET" and path == "/api/usage/requests":
            with self._lock:
                return self._json(
                    200,
                    {"items": [dict(item) for item in self.usage_items], "nextBeforeId": None},
                )
        if method == "GET" and path.startswith("/api/usage/requests/"):
            request_id = path.rsplit("/", 1)[-1]
            with self._lock:
                for item in self.usage_items:
                    if item.get("requestId") == request_id:
                        detail = dict(item)
                        detail.update(
                            {
                                "priceRuleId": 3,
                                "inputUnitPriceMicrosPerMillion": 2_000_000,
                                "outputUnitPriceMicrosPerMillion": 8_000_000,
                                "holdMicros": 500_000,
                                "estimated": detail.get("usageSource") == "ESTIMATED",
                            }
                        )
                        return self._json(200, detail)
            return self._api_error(404, "NOT_FOUND", "用量记录不存在")
        if method == "GET" and path == "/api/notifications":
            with self._lock:
                if self.notices_fail:
                    return self._api_error(503, "DEPENDENCY_UNAVAILABLE", "通知服务暂不可用")
                items = [dict(item) for item in self.notices]
                unread = sum(1 for item in items if not item["read"])
            return self._json(200, {"items": items, "unreadCount": unread, "nextBeforeId": None})
        if method == "POST" and path.startswith("/api/notifications/") and path.endswith("/read"):
            raw_id = path.split("/")[3]
            with self._lock:
                for item in self.notices:
                    if str(item["id"]) == raw_id:
                        item["read"] = True
                        return 204, {}, b""
            return self._api_error(404, "NOT_FOUND", "通知不存在")
        if method == "POST" and path == "/api/notifications/read-all":
            with self._lock:
                for item in self.notices:
                    item["read"] = True
            return self._json(200, {"updated": len(self.notices)})
        if method == "GET" and path == "/api/payment/products":
            with self._lock:
                return self._json(200, {"products": [dict(item) for item in self.products]})
        if method == "POST" and path == "/api/payment/orders":
            code = body.get("productCode") if isinstance(body, dict) else None
            idem = headers.get("idempotency-key", "")
            if not idem:
                return self._api_error(400, "INVALID_REQUEST", "缺少 Idempotency-Key 请求头")
            with self._lock:
                product = next((item for item in self.products if item["code"] == code), None)
                if product is None:
                    return self._api_error(404, "PAYMENT_PRODUCT_NOT_FOUND", "商品不存在或已下架")
                existing = None
                for order in self.orders.values():
                    if order.get("idempotencyKey") == idem:
                        existing = order
                        break
                if existing is None:
                    self.order_counter += 1
                    order_no = f"BFP20261231{self.order_counter:04d}"
                    existing = {
                        "orderNo": order_no,
                        "status": "CREATED",
                        "productCode": product["code"],
                        "productType": product["productType"],
                        "amountFen": product["priceCents"],
                        "payUrl": f"{self.base_url}/vp/cashier/{order_no}",
                        "createdAt": "2026-12-31T03:00:00Z",
                        "paidAt": None,
                        "idempotencyKey": idem,
                    }
                    self.orders[order_no] = existing
                public = {k: v for k, v in existing.items() if k != "idempotencyKey"}
                return self._json(201, public)
        if method == "GET" and path.startswith("/api/payment/orders/"):
            order_no = path.rsplit("/", 1)[-1]
            with self._lock:
                order = self.orders.get(order_no)
                if order is None:
                    return self._api_error(404, "PAYMENT_ORDER_NOT_FOUND", "支付订单不存在")
                return self._json(
                    200, {k: v for k, v in order.items() if k != "idempotencyKey"}
                )
        if method == "GET" and path == "/api/kb/articles":
            from urllib.parse import parse_qs

            query_text = (parse_qs(query).get("q") or [""])[0].strip().lower()
            if not query_text:
                return self._json(200, [])
            tokens = [part for part in query_text.split() if part]
            with self._lock:
                hits = []
                for article in self.kb_articles:
                    if article["status"] != "PUBLISHED":
                        continue
                    title = article["title"].lower()
                    tags = " ".join(article["tags"]).lower()
                    body = article["bodyMd"].lower()
                    score = 0
                    for token in tokens:
                        if token in title:
                            score += 5
                        if token in tags:
                            score += 3
                        if token in body:
                            score += 1
                    if score == 0:
                        grams = {query_text[i : i + 2] for i in range(len(query_text) - 1)}
                        score = sum(1 for gram in grams if gram in title)
                    if score > 0:
                        hits.append(
                            {
                                "id": article["id"],
                                "slug": article["slug"],
                                "title": article["title"],
                                "bodyMd": article["bodyMd"],
                                "tags": list(article["tags"]),
                                "score": score,
                            }
                        )
                hits.sort(key=lambda item: (-item["score"], item["id"]))
                return self._json(200, hits[:3])
        if (
            method == "POST"
            and path.startswith("/api/kb/articles/")
            and path.endswith("/feedback")
        ):
            article_id = path.split("/")[4]
            body_map = body if isinstance(body, dict) else {}
            with self._lock:
                article = next(
                    (
                        item
                        for item in self.kb_articles
                        if str(item["id"]) == article_id
                        and item["status"] == "PUBLISHED"
                    ),
                    None,
                )
                if article is None:
                    return self._api_error(404, "NOT_FOUND", "文章不存在")
                if body_map.get("helpful") is True:
                    article["helpfulCount"] += 1
                else:
                    article["unhelpfulCount"] += 1
                return self._json(
                    200,
                    {
                        "id": article["id"],
                        "helpfulCount": article["helpfulCount"],
                        "unhelpfulCount": article["unhelpfulCount"],
                    },
                )
        if (
            method == "POST"
            and path.startswith("/api/me/tickets/")
            and path.endswith("/satisfaction")
        ):
            ticket_no = path.split("/")[4]
            body_map = body if isinstance(body, dict) else {}
            with self._lock:
                ticket = self.tickets.get(ticket_no)
                if ticket is None:
                    return self._api_error(404, "NOT_FOUND", "工单不存在")
                if ticket["status"] not in {"RESOLVED", "CLOSED"}:
                    return self._api_error(409, "CONFLICT", "工单解决后才能评价")
                if ticket.get("satisfaction") is not None:
                    return self._api_error(409, "CONFLICT", "工单已评价过")
                ticket["satisfaction"] = 1 if body_map.get("satisfied") is True else 0
                ticket["satisfactionNote"] = body_map.get("note")
                ticket["ratedAt"] = "2026-12-31T09:30:00Z"
                ticket["updatedAt"] = "2026-12-31T09:30:00Z"
                return self._json(200, dict(ticket))
        return self._api_error(404, "NOT_FOUND", "未知路径")

    @staticmethod
    def _public_attachment(attachment: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in attachment.items() if key != "content"}

    @staticmethod
    def _parse_multipart(
        content_type: str, raw: bytes
    ) -> tuple[str, str, bytes] | None:
        marker = "boundary="
        index = content_type.find(marker)
        if index < 0:
            return None
        boundary = (
            content_type[index + len(marker) :].split(";", 1)[0].strip().strip('"')
        )
        if not boundary:
            return None
        delimiter = ("--" + boundary).encode("utf-8")
        for part in raw.split(delimiter)[1:]:
            if part.startswith(b"--"):
                break
            part = part.lstrip(b"\r\n")
            if b"\r\n\r\n" not in part:
                continue
            header_blob, body = part.split(b"\r\n\r\n", 1)
            header_text = header_blob.decode("utf-8", "replace")
            if 'name="file"' not in header_text:
                continue
            if body.endswith(b"\r\n"):
                body = body[:-2]
            file_name = ""
            file_type = "application/octet-stream"
            for line in header_text.split("\r\n"):
                lower = line.lower()
                if lower.startswith("content-disposition:"):
                    match = re.search(r'filename="([^"]*)"', line)
                    if match:
                        file_name = match.group(1)
                elif lower.startswith("content-type:"):
                    file_type = line.split(":", 1)[1].strip().lower()
            return file_name, file_type, body
        return None

    @staticmethod
    def _json(status: int, payload: Any) -> tuple[int, dict[str, str], bytes]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return status, {"Content-Type": "application/json", "Connection": "close"}, data

    @staticmethod
    def _api_error(status: int, code: str, message: str) -> tuple[int, dict[str, str], bytes]:
        return CloudGatewayStub._json(
            status,
            {"error": {"code": code, "message": message, "traceId": "stub-trace"}},
        )

    @staticmethod
    def _openai_error(
        status: int, code: str, message: str, kind: str
    ) -> tuple[int, dict[str, str], bytes]:
        return CloudGatewayStub._json(
            status,
            {"error": {"message": message, "type": kind, "code": code}},
        )

    def _start_server(self) -> Any:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: Any) -> None:
                return

            def _dispatch(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length else b""
                headers = {key.lower(): value for key, value in self.headers.items()}
                path, _, query = self.path.partition("?")
                status, response_headers, data = stub._handle(
                    self.command, path, headers, raw, query
                )
                try:
                    self.send_response(status)
                    if status != 204:
                        self.send_header("Content-Length", str(len(data)))
                    for name, value in response_headers.items():
                        self.send_header(name, value)
                    self.end_headers()
                    if status != 204 and data:
                        self.wfile.write(data)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return

            def do_GET(self) -> None:
                self._dispatch()

            def do_POST(self) -> None:
                self._dispatch()

            def do_DELETE(self) -> None:
                self._dispatch()

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        server = Server(("127.0.0.1", 0), Handler)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        thread.start()
        server.server_thread = thread  # type: ignore[attr-defined]
        return server


__all__ = ["CloudGatewayStub"]
