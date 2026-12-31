from __future__ import annotations

import http.client
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .errors import CloudError, LocalValidationError

log = logging.getLogger(__name__)

CLOUD_PROVIDER = "bookfriend-cloud"
CLOUD_PROTOCOL = "chat_completions"
# protocol_route_id("bookfriend-cloud", "chat_completions") == "bookfriend-cloud-chat"
CLOUD_ROUTE_ID = "bookfriend-cloud-chat"

AUTH_FILE_NAME = "cloud-auth.json"
MODELS_CACHE_NAME = "cloud-models.json"
TOKEN_REFRESH_MARGIN_S = 300.0
USAGE_PAGE_LIMIT = 20
NOTICES_LIMIT = 10
DEFAULT_DEVICE_CLIENT_NAME = "BookFriend"
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
ORDER_NO_PATTERN = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
PRODUCT_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
FAMILY_ID_PATTERN = re.compile(r"^[A-Za-z0-9]{8,64}$")
TICKET_NO_PATTERN = re.compile(r"^btk_[A-Za-z0-9]{4,32}$")
PASSWORD_MIN_LEN = 8
PASSWORD_MAX_LEN = 72


@dataclass(frozen=True)
class CloudModel:
    id: str
    display_name: str
    context_window: int
    max_output_tokens: int
    allowed: bool = True
    multiplier: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "displayName": self.display_name,
            "contextWindow": self.context_window,
            "maxOutputTokens": self.max_output_tokens,
            "allowed": self.allowed,
            "multiplier": self.multiplier,
        }


def _models_fingerprint(models: list[CloudModel]) -> tuple[tuple[Any, ...], ...]:
    return tuple(
        (
            m.id,
            m.display_name,
            m.context_window,
            m.max_output_tokens,
            m.allowed,
            m.multiplier,
        )
        for m in models
    )


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _normalize_account(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    account = {
        "id": value.get("id"),
        "email": value.get("email"),
        "role": value.get("role"),
    }
    if not account["email"]:
        return None
    return account


def _parse_models(payload: Any) -> tuple[list[CloudModel], int]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise CloudError(
            "云端模型列表格式不正确。", code="CLOUD_CONNECT_FAILED"
        )
    models: list[CloudModel] = []
    ignored = 0
    for entry in data:
        if not isinstance(entry, dict):
            ignored += 1
            continue
        model_id = entry.get("id")
        context_window = entry.get("context_window")
        max_output = entry.get("max_output_tokens")
        if (
            not isinstance(model_id, str)
            or not model_id
            or not _positive_int(context_window)
            or not _positive_int(max_output)
        ):
            ignored += 1
            continue
        display = entry.get("display_name")
        display_name = (
            display if isinstance(display, str) and display.strip() else model_id
        )
        multiplier_raw = entry.get("x_bf_multiplier")
        multiplier = (
            float(multiplier_raw)
            if isinstance(multiplier_raw, (int, float))
            and not isinstance(multiplier_raw, bool)
            else None
        )
        models.append(
            CloudModel(
                id=model_id,
                display_name=display_name,
                context_window=int(context_window),
                max_output_tokens=int(max_output),
                allowed=entry.get("allowed") is not False,
                multiplier=multiplier,
            )
        )
    return models, ignored


def _normalize_usage(payload: Any) -> list[dict[str, Any]]:
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        result.append(
            {
                "requestId": item.get("requestId"),
                "model": item.get("model"),
                "promptTokens": item.get("promptTokens"),
                "completionTokens": item.get("completionTokens"),
                "costMicros": item.get("costMicros"),
                "usageSource": item.get("usageSource"),
                "status": item.get("status"),
                "errorCode": item.get("errorCode"),
                "ttftMs": item.get("ttftMs"),
                "totalMs": item.get("totalMs"),
                "createdAt": item.get("createdAt"),
            }
        )
    return result


def _normalize_notices(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    items_raw = payload.get("items")
    if not isinstance(items_raw, list):
        return None
    items: list[dict[str, Any]] = []
    for entry in items_raw:
        if not isinstance(entry, dict):
            continue
        notice_id = entry.get("id")
        if not isinstance(notice_id, int) or isinstance(notice_id, bool):
            continue
        items.append(
            {
                "id": notice_id,
                "kind": entry.get("kind") if isinstance(entry.get("kind"), str) else None,
                "title": entry.get("title") if isinstance(entry.get("title"), str) else "",
                "body": entry.get("body") if isinstance(entry.get("body"), str) else "",
                "read": entry.get("read") is True,
                "createdAt": entry.get("createdAt"),
            }
        )
    unread_raw = payload.get("unreadCount")
    unread = (
        int(unread_raw)
        if isinstance(unread_raw, int) and not isinstance(unread_raw, bool) and unread_raw >= 0
        else sum(1 for item in items if not item["read"])
    )
    return {"unreadCount": unread, "items": items}


def _normalize_products(payload: Any) -> list[dict[str, Any]] | None:
    if not isinstance(payload, dict):
        return None
    entries = payload.get("products")
    if not isinstance(entries, list):
        return None
    products: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        code = entry.get("code")
        product_type = entry.get("productType")
        if (
            not isinstance(code, str)
            or not code
            or product_type not in {"PLAN", "PACK"}
        ):
            continue
        products.append(
            {
                "code": code,
                "name": entry.get("name") if isinstance(entry.get("name"), str) else code,
                "productType": product_type,
                "priceCents": entry.get("priceCents"),
                "includedMicros": entry.get("includedMicros"),
            }
        )
    return products


def _normalize_sessions(payload: Any) -> list[dict[str, Any]] | None:
    if not isinstance(payload, dict):
        return None
    entries = payload.get("sessions")
    if not isinstance(entries, list):
        return None
    sessions: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        family_id = entry.get("familyId")
        if not isinstance(family_id, str) or not FAMILY_ID_PATTERN.match(family_id):
            continue
        sessions.append(
            {
                "familyId": family_id,
                "clientName": entry.get("clientName")
                if isinstance(entry.get("clientName"), str)
                else None,
                "userAgent": entry.get("userAgent")
                if isinstance(entry.get("userAgent"), str)
                else None,
                "createdAt": entry.get("createdAt"),
                "lastSeenAt": entry.get("lastSeenAt"),
            }
        )
    return sessions


def _normalize_order(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    order_no = payload.get("orderNo")
    status = payload.get("status")
    if not isinstance(order_no, str) or not order_no or not isinstance(status, str):
        return None
    return {
        "orderNo": order_no,
        "status": status,
        "productCode": payload.get("productCode"),
        "productType": payload.get("productType"),
        "amountFen": payload.get("amountFen"),
        "payUrl": payload.get("payUrl") if isinstance(payload.get("payUrl"), str) else None,
        "createdAt": payload.get("createdAt"),
        "paidAt": payload.get("paidAt"),
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        descriptor = os.open(
            temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(temp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            log.debug("cloud credential chmod is not supported", exc_info=True)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            log.warning("failed to clean temporary cloud file", exc_info=True)
        raise


class CloudAuthStore:
    """Atomic local credential store for ``data/cloud-auth.json``."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self.error: str | None = None

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            self.error = None
            try:
                raw = self._path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return None
            except (OSError, UnicodeDecodeError):
                log.warning("failed to read cloud credential file", exc_info=True)
                self.error = "本地云端凭据文件不可读，请重新连接云端服务。"
                return None
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                log.warning("cloud credential file is not valid JSON")
                self.error = "本地云端凭据文件已损坏，请重新连接云端服务。"
                return None
            if not isinstance(payload, dict):
                self.error = "本地云端凭据文件格式不正确，请重新连接云端服务。"
                return None
            return payload

    def save(self, payload: dict[str, Any]) -> None:
        with self._lock:
            try:
                _atomic_write_json(self._path, payload)
            except OSError as exc:
                raise CloudError(
                    "云端凭据保存失败，请检查本地存储权限。",
                    code="CLOUD_CONNECT_FAILED",
                ) from exc

    def clear(self) -> None:
        with self._lock:
            try:
                self._path.unlink(missing_ok=True)
            except OSError as exc:
                raise CloudError(
                    "云端凭据清理失败，请检查本地存储权限。",
                    code="CLOUD_CONNECT_FAILED",
                ) from exc


class _HttpFailure(Exception):
    def __init__(
        self,
        status: int,
        code: str | None,
        message: str,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class CloudClient:
    """Synchronous stdlib HTTP client for the gateway's reader/device/model APIs."""

    def __init__(self, base_url: str, timeout_s: float) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        bearer: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        url = self._base_url + path
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Accept": "application/json"}
        if extra_headers:
            headers.update(extra_headers)
        if data is not None:
            headers["Content-Type"] = "application/json"
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        request = urllib.request.Request(
            url, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(
                request, timeout=self._timeout_s
            ) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except Exception:
                pass
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            code: str | None = None
            message: str | None = None
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except (json.JSONDecodeError, UnicodeDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                nested = parsed.get("error")
                if isinstance(nested, dict):
                    raw_code = nested.get("code")
                    raw_message = nested.get("message")
                    code = raw_code if isinstance(raw_code, str) else None
                    message = (
                        raw_message if isinstance(raw_message, str) else None
                    )
            raise _HttpFailure(
                exc.code,
                code,
                message or f"云端服务返回 HTTP {exc.code}",
            ) from None
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            http.client.HTTPException,
        ) as exc:
            raise CloudError(
                "无法连接云端服务，请检查网络或云端地址配置。",
                code="CLOUD_UNREACHABLE",
            ) from exc
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise CloudError(
                "云端服务返回了无法解析的响应。",
                code="CLOUD_CONNECT_FAILED",
            ) from exc

    def device_start(self, client_name: str) -> dict[str, Any]:
        try:
            payload = self._request(
                "POST",
                "/api/auth/device/start",
                body={"clientName": client_name},
            )
        except _HttpFailure as failure:
            raise CloudError(
                f"发起云端连接失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not isinstance(payload, dict):
            raise CloudError(
                "云端设备码响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def device_token(self, device_code: str) -> dict[str, Any]:
        try:
            payload = self._request(
                "POST",
                "/api/auth/device/token",
                body={"deviceCode": device_code},
            )
        except _HttpFailure as failure:
            if failure.status == 429 or failure.code in {
                "slow_down",
                "SLOW_DOWN",
                "RATE_LIMITED",
            }:
                slow = CloudError(
                    "云端要求放慢轮询。", code="CLOUD_DEVICE_PENDING"
                )
                slow.slow_down = True  # type: ignore[attr-defined]
                raise slow from None
            if failure.status == 428 or failure.code == "AUTHORIZATION_PENDING":
                raise CloudError(
                    "等待浏览器确认授权。", code="CLOUD_DEVICE_PENDING"
                ) from None
            if failure.status in {400, 404, 410} or failure.code in {
                "DEVICE_CODE_EXPIRED",
                "DEVICE_CODE_INVALID",
            }:
                raise CloudError(
                    "配对已过期或已失效，请重新发起连接。",
                    code="CLOUD_DEVICE_EXPIRED",
                ) from None
            if failure.status == 401:
                raise CloudError(
                    f"云端鉴权失败：{failure.message}",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"云端配对失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not isinstance(payload, dict):
            raise CloudError(
                "云端令牌响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def refresh(self, refresh_token: str) -> dict[str, Any]:
        try:
            payload = self._request(
                "POST",
                "/api/auth/refresh",
                body={"refreshToken": refresh_token},
            )
        except _HttpFailure as failure:
            if failure.status in {400, 401, 403}:
                raise CloudError(
                    "云端登录已失效，请在云端服务面板重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"刷新云端令牌失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not isinstance(payload, dict):
            raise CloudError(
                "云端令牌响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def logout(self, refresh_token: str) -> None:
        try:
            self._request(
                "POST",
                "/api/auth/logout",
                body={"refreshToken": refresh_token},
            )
        except _HttpFailure as failure:
            raise CloudError(
                f"云端登出失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None

    def _authorized_get(
        self, path: str, token: str, *, allow_not_found: bool = False
    ) -> Any:
        return self._authorized_send("GET", path, token, allow_not_found=allow_not_found)

    def _authorized_send(
        self,
        method: str,
        path: str,
        token: str,
        *,
        body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        allow_not_found: bool = False,
    ) -> Any:
        try:
            return self._request(
                method,
                path,
                body=body,
                bearer=token,
                extra_headers=extra_headers,
            )
        except _HttpFailure as failure:
            if allow_not_found and failure.status == 404:
                return None
            if failure.status == 401:
                raise CloudError(
                    "云端登录已失效或令牌无效，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"云端接口调用失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None

    def models(self, token: str) -> Any:
        return self._authorized_get("/v1/models", token)

    def me(self, token: str) -> Any:
        return self._authorized_get("/api/me", token)

    def wallet(self, token: str) -> Any:
        return self._authorized_get("/api/wallet", token)

    def subscription(self, token: str) -> Any:
        return self._authorized_get("/api/me/subscription", token)

    def usage_requests(self, token: str, limit: int) -> Any:
        return self._authorized_get(
            f"/api/usage/requests?limit={int(limit)}", token
        )

    def usage_request(self, token: str, request_id: str) -> Any:
        return self._authorized_get(
            f"/api/usage/requests/{request_id}", token, allow_not_found=True
        )

    def notifications(self, token: str, limit: int) -> Any:
        return self._authorized_get(
            f"/api/notifications?limit={int(limit)}", token
        )

    def mark_notification_read(self, token: str, notice_id: int) -> Any:
        return self._authorized_send(
            "POST", f"/api/notifications/{int(notice_id)}/read", token,
            allow_not_found=True,
        )

    def mark_all_notifications_read(self, token: str) -> Any:
        return self._authorized_send(
            "POST", "/api/notifications/read-all", token
        )

    def products(self, token: str) -> Any:
        return self._authorized_get("/api/payment/products", token)

    def create_order(
        self, token: str, product_code: str, idempotency_key: str
    ) -> Any:
        return self._authorized_send(
            "POST",
            "/api/payment/orders",
            token,
            body={"productCode": product_code},
            extra_headers={"Idempotency-Key": idempotency_key},
        )

    def order(self, token: str, order_no: str) -> Any:
        return self._authorized_get(
            f"/api/payment/orders/{order_no}", token, allow_not_found=True
        )

    def change_password(
        self, token: str, current_password: str, new_password: str
    ) -> Any:
        try:
            payload = self._request(
                "POST",
                "/api/me/password",
                body={
                    "currentPassword": current_password,
                    "newPassword": new_password,
                },
                bearer=token,
            )
        except _HttpFailure as failure:
            if failure.status in {400, 401} and failure.code in {
                "INVALID_CREDENTIALS",
                "INVALID_REQUEST",
            }:
                raise LocalValidationError(
                    failure.message or "当前密码不正确或新密码不符合要求。"
                ) from None
            if failure.status == 401:
                raise CloudError(
                    "云端登录已失效或令牌无效，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            if failure.status == 403:
                raise LocalValidationError(failure.message or "当前会话不能修改密码。") from None
            raise CloudError(
                f"修改云端密码失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not isinstance(payload, dict):
            raise CloudError(
                "云端改密响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def sessions(self, token: str) -> Any:
        return self._authorized_get("/api/me/sessions", token)

    def revoke_session(self, token: str, family_id: str) -> Any:
        return self._authorized_send(
            "DELETE", f"/api/me/sessions/{family_id}", token, allow_not_found=True
        )


    def renew_subscription(self, token: str) -> Any:
        try:
            payload = self._request(
                "POST", "/api/me/subscription/renew", body={}, bearer=token
            )
        except _HttpFailure as failure:
            if failure.status in {400, 409}:
                raise LocalValidationError(
                    failure.message or "当前无法续费，请刷新订阅状态后重试。"
                ) from None
            if failure.status == 401:
                raise CloudError(
                    "云端登录已失效或令牌无效，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"创建续费订单失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not isinstance(payload, dict):
            raise CloudError(
                "云端续费响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def change_plan(self, token: str, plan_code: str) -> Any:
        try:
            payload = self._request(
                "POST",
                "/api/me/subscription/change-plan",
                body={"planCode": plan_code},
                bearer=token,
            )
        except _HttpFailure as failure:
            if failure.status in {400, 404, 409}:
                raise LocalValidationError(
                    failure.message or "当前无法变更套餐，请刷新订阅状态后重试。"
                ) from None
            if failure.status == 401:
                raise CloudError(
                    "云端登录已失效或令牌无效，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"提交套餐变更失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not isinstance(payload, dict):
            raise CloudError(
                "云端套餐变更响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def cancel_plan_change(self, token: str) -> Any:
        try:
            payload = self._request(
                "DELETE", "/api/me/subscription/change-plan", bearer=token
            )
        except _HttpFailure as failure:
            if failure.status in {400, 404, 409}:
                raise LocalValidationError(
                    failure.message or "当前没有可撤销的套餐变更。"
                ) from None
            if failure.status == 401:
                raise CloudError(
                    "云端登录已失效或令牌无效，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"撤销套餐变更失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not isinstance(payload, dict):
            raise CloudError(
                "云端套餐变更响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload


    def tickets(self, token: str, limit: int = 20) -> Any:
        return self._authorized_get(f"/api/me/tickets?limit={int(limit)}", token)

    def ticket(self, token: str, ticket_no: str) -> Any:
        return self._authorized_get(
            f"/api/me/tickets/{ticket_no}", token, allow_not_found=True
        )

    def _ticket_mutation(self, path: str, token: str, body: dict[str, Any]) -> Any:
        try:
            payload = self._request("POST", path, body=body, bearer=token)
        except _HttpFailure as failure:
            if failure.status in {400, 404, 409}:
                raise LocalValidationError(
                    failure.message or "云端工单操作未成功，请稍后重试。"
                ) from None
            if failure.status == 401:
                raise CloudError(
                    "云端登录已失效或令牌无效，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"云端工单操作失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not isinstance(payload, dict):
            raise CloudError(
                "云端工单响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def create_ticket(self, token: str, payload: dict[str, Any]) -> Any:
        return self._ticket_mutation("/api/me/tickets", token, payload)

    def reply_ticket(self, token: str, ticket_no: str, body: str) -> Any:
        return self._ticket_mutation(
            f"/api/me/tickets/{ticket_no}/messages", token, {"body": body}
        )

    def rate_ticket(
        self, token: str, ticket_no: str, payload: dict[str, Any]
    ) -> Any:
        return self._ticket_mutation(
            f"/api/me/tickets/{ticket_no}/satisfaction", token, payload
        )

    def kb_search(self, token: str, query: str) -> Any:
        return self._authorized_get(
            f"/api/kb/articles?q={urllib.parse.quote(query)}", token
        )

    def kb_feedback(self, token: str, article_id: int, helpful: bool) -> Any:
        return self._ticket_mutation(
            f"/api/kb/articles/{int(article_id)}/feedback",
            token,
            {"helpful": bool(helpful)},
        )

    def _raw_http(
        self,
        method: str,
        path: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        bearer: str | None = None,
    ) -> tuple[dict[str, str], bytes]:
        request_headers = {"Accept": "*/*"}
        if headers:
            request_headers.update(headers)
        if bearer:
            request_headers["Authorization"] = f"Bearer {bearer}"
        request = urllib.request.Request(
            self._base_url + path,
            data=data,
            headers=request_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(
                request, timeout=self._timeout_s
            ) as response:
                raw = response.read()
                return (
                    {key.lower(): value for key, value in response.headers.items()},
                    raw,
                )
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except Exception:
                pass
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            code: str | None = None
            message: str | None = None
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except (json.JSONDecodeError, UnicodeDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                nested = parsed.get("error")
                if isinstance(nested, dict):
                    raw_code = nested.get("code")
                    raw_message = nested.get("message")
                    code = raw_code if isinstance(raw_code, str) else None
                    message = (
                        raw_message if isinstance(raw_message, str) else None
                    )
            raise _HttpFailure(
                exc.code,
                code,
                message or f"云端服务返回 HTTP {exc.code}",
            ) from None
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            http.client.HTTPException,
        ) as exc:
            raise CloudError(
                "无法连接云端服务，请检查网络或云端地址配置。",
                code="CLOUD_UNREACHABLE",
            ) from exc

    def upload_ticket_attachment(
        self,
        token: str,
        ticket_no: str,
        file_name: str,
        content_type: str,
        content: bytes,
    ) -> Any:
        boundary = "----bfclient" + uuid.uuid4().hex
        safe_name = (
            file_name.replace("\r", "").replace("\n", "").replace('"', "") or "file"
        )
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        body = head + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
        try:
            _headers, raw = self._raw_http(
                "POST",
                f"/api/me/tickets/{ticket_no}/attachments",
                data=body,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Accept": "application/json",
                },
                bearer=token,
            )
        except _HttpFailure as failure:
            if failure.status in {400, 404, 409, 413}:
                raise LocalValidationError(
                    failure.message or "附件上传未成功，请检查文件类型与大小。"
                ) from None
            if failure.status == 401:
                raise CloudError(
                    "云端登录已失效或令牌无效，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"云端附件上传失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise CloudError(
                "云端附件响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            ) from exc

    def ticket_attachment(
        self, token: str, ticket_no: str, attachment_id: int
    ) -> tuple[str, bytes]:
        try:
            headers, raw = self._raw_http(
                "GET",
                f"/api/me/tickets/{ticket_no}/attachments/{int(attachment_id)}",
                headers={"Accept": "*/*"},
                bearer=token,
            )
        except _HttpFailure as failure:
            if failure.status == 404:
                raise LocalValidationError("附件不存在或已被删除。") from None
            if failure.status == 401:
                raise CloudError(
                    "云端登录已失效或令牌无效，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                ) from None
            raise CloudError(
                f"云端附件下载失败：{failure.message}",
                code="CLOUD_CONNECT_FAILED",
            ) from None
        content_type = headers.get("content-type", "application/octet-stream")
        return content_type, raw


class CloudService:
    """Local cloud connection state: credentials, device login, caches, status."""

    def __init__(
        self,
        base_url: str,
        timeout_s: float,
        device_poll_max_s: float,
        data_dir: Path,
        *,
        client: CloudClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._device_poll_max_s = device_poll_max_s
        self._data_dir = Path(data_dir)
        self._client = client or CloudClient(self._base_url, timeout_s)
        self._auth_store = CloudAuthStore(self._data_dir / AUTH_FILE_NAME)
        self._models_path = self._data_dir / MODELS_CACHE_NAME
        self._clock = clock
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._on_change: Callable[[], None] | None = None
        self._login_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._closed = False
        self._auth: dict[str, Any] | None = None
        self._models: list[CloudModel] = []
        self._ignored_models = 0
        self._wallet: dict[str, Any] | None = None
        self._subscription: dict[str, Any] | None = None
        self._recent_usage: list[dict[str, Any]] | None = None
        self._notices: dict[str, Any] | None = None
        self._notices_error: str | None = None
        self._products: list[dict[str, Any]] | None = None
        self._login: dict[str, Any] | None = None
        self._last_error: str | None = None
        if self._base_url:
            loaded = self._auth_store.load()
            if self._auth_store.error:
                self._last_error = self._auth_store.error
            if loaded is not None and self._auth_payload_valid(loaded):
                self._auth = loaded
                self._models = self._load_models_cache()
            elif loaded is not None:
                self._last_error = (
                    "本地云端凭据文件缺少必要字段，请重新连接云端服务。"
                )

    # ---------- state helpers ----------

    @property
    def configured(self) -> bool:
        return bool(self._base_url)

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._auth_valid_locked(self._auth)

    def mode(self) -> str | None:
        with self._lock:
            if not self._auth_valid_locked(self._auth):
                return None
            assert self._auth is not None
            return str(self._auth.get("mode") or "device")

    def _auth_payload_valid(self, payload: dict[str, Any]) -> bool:
        if str(payload.get("baseUrl") or "").rstrip("/") != self._base_url:
            return False
        mode = payload.get("mode") or "device"
        if mode == "service-token":
            return bool(payload.get("serviceToken"))
        if mode == "device":
            return bool(
                payload.get("accessToken") and payload.get("refreshToken")
            )
        return False

    def _auth_valid_locked(self, auth: dict[str, Any] | None) -> bool:
        return isinstance(auth, dict) and self._auth_payload_valid(auth)

    def _require_configured(self) -> None:
        if not self._base_url:
            raise CloudError(
                "云端服务未配置：请设置 BOOKFRIEND_CLOUD_BASE_URL 后重启本地服务。",
                code="CLOUD_NOT_CONFIGURED",
            )

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        self._on_change = callback

    def _fire_change(self) -> None:
        callback = self._on_change
        if callback is None:
            return
        try:
            callback()
        except Exception:
            log.warning("cloud change callback failed", exc_info=True)

    # ---------- models cache ----------

    def _load_models_cache(self) -> list[CloudModel]:
        try:
            raw = self._models_path.read_text(encoding="utf-8")
            payload = json.loads(raw)
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            log.warning("cloud models cache is unreadable; ignoring", exc_info=True)
            return []
        if not isinstance(payload, dict):
            return []
        if str(payload.get("baseUrl") or "").rstrip("/") != self._base_url:
            return []
        entries = payload.get("models")
        if not isinstance(entries, list):
            return []
        models: list[CloudModel] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            model_id = entry.get("id")
            context_window = entry.get("contextWindow")
            max_output = entry.get("maxOutputTokens")
            if (
                not isinstance(model_id, str)
                or not model_id
                or not _positive_int(context_window)
                or not _positive_int(max_output)
            ):
                continue
            multiplier = entry.get("multiplier")
            models.append(
                CloudModel(
                    id=model_id,
                    display_name=str(entry.get("displayName") or model_id),
                    context_window=int(context_window),
                    max_output_tokens=int(max_output),
                    allowed=entry.get("allowed") is not False,
                    multiplier=(
                        float(multiplier)
                        if isinstance(multiplier, (int, float))
                        and not isinstance(multiplier, bool)
                        else None
                    ),
                )
            )
        return models

    def _save_models_cache(self, models: list[CloudModel]) -> None:
        payload = {
            "baseUrl": self._base_url,
            "models": [m.as_dict() for m in models],
        }
        try:
            _atomic_write_json(self._models_path, payload)
        except OSError:
            log.warning("failed to persist cloud models cache", exc_info=True)

    def _clear_models_cache(self) -> None:
        try:
            self._models_path.unlink(missing_ok=True)
        except OSError:
            log.warning("failed to remove cloud models cache", exc_info=True)

    # ---------- model exposure ----------

    def chat_models(self) -> tuple[CloudModel, ...]:
        with self._lock:
            if not self._auth_valid_locked(self._auth):
                return ()
            return tuple(m for m in self._models if m.allowed)

    # ---------- status ----------

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._status_locked()

    def _status_locked(self) -> dict[str, Any]:
        connected = bool(self._base_url) and self._auth_valid_locked(self._auth)
        auth = self._auth if connected else None
        mode = (
            str(auth.get("mode") or "device") if isinstance(auth, dict) else None
        )
        login_view: dict[str, Any] | None = None
        if self._login is not None:
            now = self._clock()
            expires_at = float(self._login["expiresAt"])
            active = (
                bool(self._login.get("deviceCode"))
                and not self._login.get("error")
                and now < expires_at
            )
            login_view = {
                "pending": active,
                "userCode": self._login.get("userCode"),
                "verificationUri": self._login.get("verificationUri"),
                "expiresInS": max(0, int(expires_at - now)),
                "intervalS": self._login.get("intervalS"),
                "error": self._login.get("error"),
            }
        return {
            "configured": bool(self._base_url),
            "connected": connected,
            "mode": mode if connected else None,
            "baseUrl": self._base_url or None,
            "account": auth.get("account") if isinstance(auth, dict) else None,
            "models": (
                [m.as_dict() for m in self._models] if connected else []
            ),
            "ignoredModels": self._ignored_models if connected else 0,
            "wallet": self._wallet if connected else None,
            "subscription": self._subscription if connected else None,
            "recentUsage": self._recent_usage if connected else None,
            "notices": self._notices if connected else None,
            "noticesError": self._notices_error if connected else None,
            "products": self._products if connected else None,
            "capabilities": {
                "wallet": connected and mode == "device",
                "usage": connected and mode == "device",
                "notices": connected and mode == "device",
                "orders": connected and mode == "device",
                "account": connected and mode == "device",
                "tickets": connected and mode == "device",
            },
            "login": login_view,
            "lastError": self._last_error,
        }

    def _record_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message

    # ---------- tokens ----------

    def _refresh_margin(self, auth: dict[str, Any]) -> float:
        """Refresh shortly before expiry, but never more than a quarter of a short TTL."""
        ttl = float(auth.get("expiresIn") or 0)
        if ttl > 0:
            return min(TOKEN_REFRESH_MARGIN_S, ttl * 0.25)
        return TOKEN_REFRESH_MARGIN_S

    def _needs_refresh(self, auth: dict[str, Any]) -> bool:
        if not auth.get("accessToken"):
            return True
        remaining = float(auth.get("expiresAt") or 0) - self._clock()
        return remaining <= self._refresh_margin(auth)

    def ensure_access_token(self) -> str:
        self._require_configured()
        with self._lock:
            auth = self._auth
            if not self._auth_valid_locked(auth):
                raise CloudError(
                    "云端尚未连接，请在云端服务面板完成连接。",
                    code="CLOUD_AUTH_FAILED",
                )
            assert auth is not None
            if auth.get("mode") == "service-token":
                return str(auth["serviceToken"])
            if not self._needs_refresh(auth):
                return str(auth["accessToken"])
        with self._refresh_lock:
            with self._lock:
                auth = self._auth
                if not self._auth_valid_locked(auth):
                    raise CloudError(
                        "云端尚未连接，请在云端服务面板完成连接。",
                        code="CLOUD_AUTH_FAILED",
                    )
                assert auth is not None
                if auth.get("mode") == "service-token":
                    return str(auth["serviceToken"])
                if not self._needs_refresh(auth):
                    return str(auth["accessToken"])
            return self._refresh_tokens_locked()

    def _refresh_tokens_locked(self) -> str:
        with self._lock:
            auth = self._auth
            if (
                not self._auth_valid_locked(auth)
                or not isinstance(auth, dict)
                or auth.get("mode") == "service-token"
                or not auth.get("refreshToken")
            ):
                raise CloudError(
                    "云端登录已失效，请在云端服务面板重新连接。",
                    code="CLOUD_AUTH_FAILED",
                )
            refresh_token = str(auth["refreshToken"])
        try:
            tokens = self._client.refresh(refresh_token)
        except CloudError as exc:
            if exc.code == "CLOUD_AUTH_FAILED":
                self._drop_credentials(str(exc))
                self._fire_change()
            raise
        return self._apply_tokens(tokens, expected_refresh=refresh_token)

    def _apply_tokens(
        self, tokens: dict[str, Any], *, expected_refresh: str
    ) -> str:
        access = tokens.get("accessToken")
        refresh = tokens.get("refreshToken")
        expires_in = tokens.get("expiresIn")
        if (
            not isinstance(access, str)
            or not access
            or not isinstance(refresh, str)
            or not refresh
            or not isinstance(expires_in, (int, float))
            or isinstance(expires_in, bool)
            or expires_in <= 0
        ):
            raise CloudError(
                "云端令牌响应不完整。", code="CLOUD_CONNECT_FAILED"
            )
        with self._lock:
            auth = self._auth
            if (
                not isinstance(auth, dict)
                or auth.get("refreshToken") != expected_refresh
            ):
                raise CloudError(
                    "云端连接状态已变化，请重新连接。",
                    code="CLOUD_AUTH_FAILED",
                )
            account = _normalize_account(tokens.get("user")) or auth.get(
                "account"
            )
            updated = {
                "mode": "device",
                "baseUrl": self._base_url,
                "accessToken": access,
                "refreshToken": refresh,
                "expiresAt": self._clock() + float(expires_in),
                "expiresIn": float(expires_in),
                "account": account,
            }
            self._auth = updated
            self._last_error = None
        try:
            self._auth_store.save(dict(updated))
        except CloudError:
            log.warning("failed to persist refreshed cloud tokens", exc_info=True)
        return access

    def _drop_credentials(self, message: str) -> None:
        with self._lock:
            self._auth = None
            self._models = []
            self._ignored_models = 0
            self._wallet = None
            self._subscription = None
            self._recent_usage = None
            self._notices = None
            self._notices_error = None
            self._products = None
            self._login = None
            self._last_error = message
        try:
            self._auth_store.clear()
        except CloudError:
            log.warning("failed to clear stale cloud credentials", exc_info=True)
        self._clear_models_cache()

    def _authorized(self, operation: Callable[[str], Any]) -> Any:
        token = self.ensure_access_token()
        try:
            return operation(token)
        except CloudError as exc:
            with self._lock:
                mode = (
                    self._auth.get("mode")
                    if isinstance(self._auth, dict)
                    else None
                )
            if exc.code != "CLOUD_AUTH_FAILED" or mode != "device":
                raise
            with self._refresh_lock:
                fresh = self._refresh_tokens_locked()
            return operation(fresh)

    # ---------- device login ----------

    def start_device_login(
        self, client_name: str = DEFAULT_DEVICE_CLIENT_NAME
    ) -> dict[str, Any]:
        self._require_configured()
        with self._lock:
            if self._auth_valid_locked(self._auth):
                return self._status_locked()
            login = self._login
            if (
                login is not None
                and login.get("deviceCode")
                and not login.get("error")
                and self._clock() < float(login["expiresAt"])
            ):
                return self._status_locked()
        payload = self._client.device_start(
            (client_name or DEFAULT_DEVICE_CLIENT_NAME).strip()
            or DEFAULT_DEVICE_CLIENT_NAME
        )
        device_code = payload.get("deviceCode")
        user_code = payload.get("userCode")
        verification_uri = payload.get("verificationUri")
        interval = payload.get("intervalS")
        expires_in = payload.get("expiresInS")
        if (
            not isinstance(device_code, str)
            or not device_code
            or not isinstance(user_code, str)
            or not user_code
            or not isinstance(verification_uri, str)
            or not verification_uri
            or not isinstance(interval, (int, float))
            or isinstance(interval, bool)
            or interval <= 0
            or not isinstance(expires_in, (int, float))
            or isinstance(expires_in, bool)
            or expires_in <= 0
        ):
            raise CloudError(
                "云端设备码响应不完整。", code="CLOUD_CONNECT_FAILED"
            )
        now = self._clock()
        ttl = min(float(expires_in), float(self._device_poll_max_s))
        with self._lock:
            self._login = {
                "deviceCode": device_code,
                "userCode": user_code,
                "verificationUri": verification_uri,
                "intervalS": float(interval),
                "expiresAt": now + ttl,
                "error": None,
            }
            self._last_error = None
            thread = self._login_thread
            if thread is None or not thread.is_alive():
                thread = threading.Thread(
                    target=self._login_loop,
                    name="cloud-device-login",
                    daemon=True,
                )
                self._login_thread = thread
                thread.start()
            return self._status_locked()

    def _login_loop(self) -> None:
        while True:
            with self._lock:
                login = self._login
                if self._closed or login is None:
                    return
                expires_at = float(login["expiresAt"])
                interval = float(login["intervalS"])
                device_code = login.get("deviceCode")
            if not device_code:
                return
            if self._clock() >= expires_at:
                self._expire_login()
                return
            # Respect the interval the gateway asked for (RFC 8628); only a tiny floor keeps
            # tests with sub-second intervals from spinning.
            wait_s = max(interval, 0.05)
            if self._stop_event.wait(wait_s):
                return
            with self._lock:
                if self._login is not login or self._closed:
                    return
            try:
                self._poll_device_once()
            except CloudError as exc:
                if exc.code == "CLOUD_DEVICE_EXPIRED":
                    self._expire_login()
                    return
                if getattr(exc, "slow_down", False):
                    # RFC 8628 slow_down: add 5 seconds to the polling interval for this login.
                    with self._lock:
                        if self._login is login:
                            login["intervalS"] = min(float(login["intervalS"]) + 5.0, 60.0)
                    continue
                if exc.code == "CLOUD_DEVICE_PENDING":
                    continue
                with self._lock:
                    if self._login is login:
                        login["lastError"] = str(exc)
                        self._last_error = str(exc)
                continue
            with self._lock:
                if self._login is None:
                    return

    def poll_login_once(self) -> dict[str, Any]:
        self._require_configured()
        with self._lock:
            if self._auth_valid_locked(self._auth):
                return self._status_locked()
            login = self._login
            if login is None or not login.get("deviceCode"):
                raise CloudError(
                    "没有进行中的配对，请重新发起连接。",
                    code="CLOUD_DEVICE_EXPIRED",
                )
        try:
            self._poll_device_once()
        except CloudError as exc:
            if exc.code == "CLOUD_DEVICE_EXPIRED":
                self._expire_login()
            raise
        return self.status()

    def _poll_device_once(self) -> None:
        with self._poll_lock:
            with self._lock:
                login = self._login
                if login is None:
                    return
                device_code = login.get("deviceCode")
                expires_at = float(login["expiresAt"])
            if not device_code:
                raise CloudError(
                    "配对已过期，请重新发起连接。",
                    code="CLOUD_DEVICE_EXPIRED",
                )
            if self._clock() >= expires_at:
                raise CloudError(
                    "配对已过期，请重新发起连接。",
                    code="CLOUD_DEVICE_EXPIRED",
                )
            tokens = self._client.device_token(device_code)
            self._complete_device_login(tokens)

    def _expire_login(self) -> None:
        with self._lock:
            login = self._login
            if login is None:
                return
            login["error"] = "配对已过期，请重新发起连接。"
            login["deviceCode"] = None
            self._last_error = login["error"]

    def _complete_device_login(self, tokens: dict[str, Any]) -> None:
        access = tokens.get("accessToken")
        refresh = tokens.get("refreshToken")
        expires_in = tokens.get("expiresIn")
        if (
            not isinstance(access, str)
            or not access
            or not isinstance(refresh, str)
            or not refresh
            or not isinstance(expires_in, (int, float))
            or isinstance(expires_in, bool)
            or expires_in <= 0
        ):
            raise CloudError(
                "云端令牌响应不完整。", code="CLOUD_CONNECT_FAILED"
            )
        auth = {
            "mode": "device",
            "baseUrl": self._base_url,
            "accessToken": access,
            "refreshToken": refresh,
            "expiresAt": self._clock() + float(expires_in),
            "expiresIn": float(expires_in),
            "account": _normalize_account(tokens.get("user")),
        }
        self._auth_store.save(auth)
        with self._lock:
            self._auth = auth
            self._login = None
            self._last_error = None
        try:
            self.refresh()
        except CloudError as exc:
            with self._lock:
                if self._auth is auth:
                    self._last_error = str(exc)
        self._fire_change()

    # ---------- service token ----------

    def save_service_token(self, token: str) -> dict[str, Any]:
        self._require_configured()
        cleaned = token.strip() if isinstance(token, str) else ""
        if not cleaned:
            raise LocalValidationError("token must not be empty")
        payload = self._client.models(cleaned)
        models, ignored = _parse_models(payload)
        auth = {
            "mode": "service-token",
            "baseUrl": self._base_url,
            "serviceToken": cleaned,
            "accessToken": None,
            "refreshToken": None,
            "expiresAt": 0,
            "account": None,
        }
        self._auth_store.save(auth)
        with self._lock:
            self._auth = auth
            self._models = models
            self._ignored_models = ignored
            self._wallet = None
            self._subscription = None
            self._recent_usage = None
            self._notices = None
            self._notices_error = None
            self._products = None
            self._login = None
            self._last_error = (
                "云端当前账号没有可用模型。"
                if not models
                else None
            )
            status = self._status_locked()
        self._save_models_cache(models)
        self._fire_change()
        return status

    # ---------- refresh / disconnect ----------

    def refresh(self) -> dict[str, Any]:
        self._require_configured()
        with self._lock:
            if not self._auth_valid_locked(self._auth):
                raise CloudError(
                    "云端尚未连接，请在云端服务面板完成连接。",
                    code="CLOUD_AUTH_FAILED",
                )
            assert self._auth is not None
            mode = str(self._auth.get("mode") or "device")
        try:
            models, ignored = _parse_models(
                self._authorized(self._client.models)
            )
        except CloudError as exc:
            self._record_error(str(exc))
            raise
        wallet: dict[str, Any] | None = None
        subscription: dict[str, Any] | None = None
        usage_items: list[dict[str, Any]] | None = None
        notices: dict[str, Any] | None = None
        notices_ok = False
        notices_error: str | None = None
        products: list[dict[str, Any]] | None = None
        products_ok = False
        if mode == "device":
            try:
                wallet_payload = self._authorized(self._client.wallet)
                subscription_payload = self._authorized(
                    self._client.subscription
                )
                usage_payload = self._authorized(
                    lambda token: self._client.usage_requests(
                        token, USAGE_PAGE_LIMIT
                    )
                )
            except CloudError as exc:
                self._record_error(str(exc))
                raise
            wallet = wallet_payload if isinstance(wallet_payload, dict) else None
            subscription = (
                subscription_payload
                if isinstance(subscription_payload, dict)
                else None
            )
            usage_items = _normalize_usage(usage_payload)
            # Notices and catalog are auxiliary: a failure keeps the previous
            # cache and is reported separately without failing the refresh.
            try:
                notices = _normalize_notices(
                    self._authorized(
                        lambda token: self._client.notifications(
                            token, NOTICES_LIMIT
                        )
                    )
                )
                notices_ok = notices is not None
            except CloudError as exc:
                notices_error = str(exc)
            try:
                products = _normalize_products(
                    self._authorized(self._client.products)
                )
                products_ok = products is not None
            except CloudError:
                products_ok = False
        with self._lock:
            changed = _models_fingerprint(models) != _models_fingerprint(
                self._models
            )
            self._models = models
            self._ignored_models = ignored
            if mode == "device":
                self._wallet = wallet
                self._subscription = subscription
                self._recent_usage = usage_items
                if notices_ok:
                    self._notices = notices
                self._notices_error = notices_error
                if products_ok:
                    self._products = products
            self._last_error = (
                "云端当前账号没有可用模型。" if not models else None
            )
            status = self._status_locked()
        self._save_models_cache(models)
        if changed:
            self._fire_change()
        return status

    # ---------- reader self-service (device mode only) ----------

    def _require_reader_mode(self, what: str) -> str:
        self._require_configured()
        with self._lock:
            auth = self._auth
            if not self._auth_valid_locked(auth):
                raise CloudError(
                    "云端尚未连接，请在云端服务面板完成连接。",
                    code="CLOUD_AUTH_FAILED",
                )
            assert auth is not None
            if (auth.get("mode") or "device") != "device":
                raise CloudError(
                    f"服务令牌模式下不支持{what}，请改用设备码登录后再试。",
                    code="CLOUD_NOT_CONFIGURED",
                )
            return "device"

    def _refresh_notices(self) -> None:
        try:
            notices = _normalize_notices(
                self._authorized(
                    lambda token: self._client.notifications(
                        token, NOTICES_LIMIT
                    )
                )
            )
        except CloudError as exc:
            with self._lock:
                self._notices_error = str(exc)
            return
        with self._lock:
            if notices is not None:
                self._notices = notices
            self._notices_error = None

    def mark_notice_read(self, notice_id: int) -> dict[str, Any]:
        self._require_reader_mode("标记通知")
        if not isinstance(notice_id, int) or isinstance(notice_id, bool) or notice_id <= 0:
            raise LocalValidationError("notice id must be a positive integer")
        self._authorized(
            lambda token: self._client.mark_notification_read(
                token, notice_id
            )
        )
        self._refresh_notices()
        return self.status()

    def mark_all_notices_read(self) -> dict[str, Any]:
        self._require_reader_mode("标记通知")
        self._authorized(self._client.mark_all_notifications_read)
        self._refresh_notices()
        return self.status()

    def create_order(self, product_code: str) -> dict[str, Any]:
        self._require_reader_mode("下单")
        cleaned = product_code.strip() if isinstance(product_code, str) else ""
        if not PRODUCT_CODE_PATTERN.match(cleaned):
            raise LocalValidationError("productCode is invalid")
        idempotency_key = f"bf-client-{uuid.uuid4().hex}"
        payload = self._authorized(
            lambda token: self._client.create_order(
                token, cleaned, idempotency_key
            )
        )
        order = _normalize_order(payload)
        if order is None:
            raise CloudError(
                "云端下单响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return order

    def order_status(self, order_no: str) -> dict[str, Any]:
        self._require_reader_mode("查询订单")
        cleaned = order_no.strip() if isinstance(order_no, str) else ""
        if not ORDER_NO_PATTERN.match(cleaned):
            raise LocalValidationError("orderNo is invalid")
        payload = self._authorized(
            lambda token: self._client.order(token, cleaned)
        )
        order = _normalize_order(payload)
        if order is None:
            raise CloudError(
                "云端订单不存在或响应格式不正确。",
                code="CLOUD_CONNECT_FAILED",
            )
        return order

    def usage_detail(self, request_id: str) -> dict[str, Any] | None:
        self._require_reader_mode("查询单条用量")
        cleaned = request_id.strip() if isinstance(request_id, str) else ""
        if not REQUEST_ID_PATTERN.match(cleaned):
            raise LocalValidationError("requestId is invalid")
        payload = self._authorized(
            lambda token: self._client.usage_request(token, cleaned)
        )
        if payload is None:
            return None
        if not isinstance(payload, dict):
            return None
        return payload

    def change_password(
        self, current_password: str, new_password: str
    ) -> dict[str, Any]:
        self._require_reader_mode("修改密码")
        if not isinstance(new_password, str) or not (
            PASSWORD_MIN_LEN <= len(new_password) <= PASSWORD_MAX_LEN
        ):
            raise LocalValidationError(
                f"新密码长度需为 {PASSWORD_MIN_LEN}–{PASSWORD_MAX_LEN} 位。"
            )
        if not isinstance(current_password, str) or not current_password:
            raise LocalValidationError("请输入当前密码。")
        tokens = self._authorized(
            lambda token: self._client.change_password(
                token, current_password, new_password
            )
        )
        access = tokens.get("accessToken")
        refresh = tokens.get("refreshToken")
        expires_in = tokens.get("expiresIn")
        if (
            not isinstance(access, str)
            or not access
            or not isinstance(refresh, str)
            or not refresh
            or not isinstance(expires_in, (int, float))
            or isinstance(expires_in, bool)
            or expires_in <= 0
        ):
            raise CloudError(
                "云端改密响应不完整。", code="CLOUD_CONNECT_FAILED"
            )
        with self._lock:
            auth = self._auth
            if not self._auth_valid_locked(auth) or not isinstance(auth, dict):
                raise CloudError(
                    "云端登录已失效，请重新连接。", code="CLOUD_AUTH_FAILED"
                )
            updated = {
                "mode": "device",
                "baseUrl": self._base_url,
                "accessToken": access,
                "refreshToken": refresh,
                "expiresAt": self._clock() + float(expires_in),
                "expiresIn": float(expires_in),
                "account": auth.get("account"),
            }
            self._auth = updated
            self._last_error = None
        try:
            self._auth_store.save(dict(updated))
        except CloudError:
            log.warning("failed to persist cloud tokens after password change", exc_info=True)
        return self.status()

    def list_sessions(self) -> list[dict[str, Any]]:
        self._require_reader_mode("查看已登录设备")
        payload = self._authorized(self._client.sessions)
        sessions = _normalize_sessions(payload)
        if sessions is None:
            raise CloudError("云端设备列表响应格式不正确。", code="CLOUD_CONNECT_FAILED")
        return sessions

    def revoke_session(self, family_id: str) -> list[dict[str, Any]]:
        self._require_reader_mode("退出其他设备")
        cleaned = family_id.strip() if isinstance(family_id, str) else ""
        if not FAMILY_ID_PATTERN.match(cleaned):
            raise LocalValidationError("familyId is invalid")
        self._authorized(
            lambda token: self._client.revoke_session(token, cleaned)
        )
        return self.list_sessions()


    def renew_subscription(self) -> dict[str, Any]:
        self._require_reader_mode("续费")
        payload = self._authorized(self._client.renew_subscription)
        order = _normalize_order(payload)
        if order is None:
            raise CloudError(
                "云端续费响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return order

    def change_plan(self, plan_code: str) -> dict[str, Any]:
        self._require_reader_mode("变更套餐")
        cleaned = plan_code.strip() if isinstance(plan_code, str) else ""
        if not PRODUCT_CODE_PATTERN.match(cleaned):
            raise LocalValidationError("planCode is invalid")
        self._authorized(lambda token: self._client.change_plan(token, cleaned))
        # The gateway returns only the subscription view; refresh so wallet/usage caches and the
        # panel's single status payload stay coherent.
        return self.refresh()

    def cancel_plan_change(self) -> dict[str, Any]:
        self._require_reader_mode("撤销套餐变更")
        self._authorized(self._client.cancel_plan_change)
        return self.refresh()

    def tickets(self, limit: int = 20) -> dict[str, Any]:
        self._require_reader_mode("查看工单")
        payload = self._authorized(lambda token: self._client.tickets(token, limit))
        if not isinstance(payload, dict):
            raise CloudError(
                "云端工单列表响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def ticket_detail(self, ticket_no: str) -> dict[str, Any] | None:
        self._require_reader_mode("查看工单")
        cleaned = ticket_no.strip() if isinstance(ticket_no, str) else ""
        if not TICKET_NO_PATTERN.match(cleaned):
            raise LocalValidationError("ticketNo is invalid")
        payload = self._authorized(lambda token: self._client.ticket(token, cleaned))
        return payload if isinstance(payload, dict) else None

    def create_ticket(
        self,
        category: str,
        subject: str,
        description: str,
        request_id: str | None = None,
        order_no: str | None = None,
    ) -> dict[str, Any]:
        self._require_reader_mode("提交工单")
        payload: dict[str, Any] = {
            "category": category.strip().upper() if isinstance(category, str) else "",
            "subject": subject.strip() if isinstance(subject, str) else "",
            "description": (
                description.strip() if isinstance(description, str) else ""
            ),
        }
        if not payload["subject"] or not payload["description"]:
            raise LocalValidationError("请填写工单标题与问题描述。")
        if isinstance(request_id, str) and request_id.strip():
            cleaned_request = request_id.strip()
            if not REQUEST_ID_PATTERN.match(cleaned_request):
                raise LocalValidationError("requestId is invalid")
            payload["requestId"] = cleaned_request
        if isinstance(order_no, str) and order_no.strip():
            cleaned_order = order_no.strip()
            if not ORDER_NO_PATTERN.match(cleaned_order):
                raise LocalValidationError("orderNo is invalid")
            payload["orderNo"] = cleaned_order
        return self._authorized(
            lambda token: self._client.create_ticket(token, payload)
        )

    def reply_ticket(self, ticket_no: str, body: str) -> dict[str, Any]:
        self._require_reader_mode("回复工单")
        cleaned = ticket_no.strip() if isinstance(ticket_no, str) else ""
        if not TICKET_NO_PATTERN.match(cleaned):
            raise LocalValidationError("ticketNo is invalid")
        text = body.strip() if isinstance(body, str) else ""
        if not text:
            raise LocalValidationError("请输入回复内容。")
        return self._authorized(
            lambda token: self._client.reply_ticket(token, cleaned, text)
        )

    def rate_ticket(
        self, ticket_no: str, satisfied: bool, note: str | None = None
    ) -> dict[str, Any]:
        self._require_reader_mode("评价工单")
        cleaned = ticket_no.strip() if isinstance(ticket_no, str) else ""
        if not TICKET_NO_PATTERN.match(cleaned):
            raise LocalValidationError("ticketNo is invalid")
        if not isinstance(satisfied, bool):
            raise LocalValidationError("请选择满意或不满意。")
        payload: dict[str, Any] = {"satisfied": satisfied}
        if isinstance(note, str) and note.strip():
            text = note.strip()
            if len(text) > 500:
                raise LocalValidationError("评价说明不能超过 500 个字符。")
            payload["note"] = text
        return self._authorized(
            lambda token: self._client.rate_ticket(token, cleaned, payload)
        )

    def kb_search(self, query: str) -> list[dict[str, Any]]:
        self._require_reader_mode("检索知识库")
        text = query.strip() if isinstance(query, str) else ""
        if len(text) < 2:
            raise LocalValidationError("请输入至少 2 个字符的问题关键词。")
        payload = self._authorized(
            lambda token: self._client.kb_search(token, text[:100])
        )
        if not isinstance(payload, list):
            raise CloudError(
                "云端知识库响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return [item for item in payload if isinstance(item, dict)]

    def kb_feedback(self, article_id: int, helpful: bool) -> dict[str, Any]:
        self._require_reader_mode("反馈知识库文章")
        if not isinstance(article_id, int) or article_id <= 0:
            raise LocalValidationError("articleId is invalid")
        if not isinstance(helpful, bool):
            raise LocalValidationError("helpful is invalid")
        payload = self._authorized(
            lambda token: self._client.kb_feedback(token, article_id, helpful)
        )
        if not isinstance(payload, dict):
            raise CloudError(
                "云端知识库反馈响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def upload_ticket_attachment(
        self,
        ticket_no: str,
        file_name: str,
        content_type: str,
        content: bytes,
    ) -> dict[str, Any]:
        self._require_reader_mode("上传工单附件")
        cleaned = ticket_no.strip() if isinstance(ticket_no, str) else ""
        if not TICKET_NO_PATTERN.match(cleaned):
            raise LocalValidationError("ticketNo is invalid")
        name = file_name.strip() if isinstance(file_name, str) else ""
        if not name:
            raise LocalValidationError("附件文件名不能为空。")
        kind = (content_type or "").split(";")[0].strip().lower()
        if not isinstance(content, (bytes, bytearray)) or not content:
            raise LocalValidationError("附件内容为空。")
        payload = self._authorized(
            lambda token: self._client.upload_ticket_attachment(
                token, cleaned, name, kind, bytes(content)
            )
        )
        if not isinstance(payload, dict):
            raise CloudError(
                "云端附件响应格式不正确。", code="CLOUD_CONNECT_FAILED"
            )
        return payload

    def ticket_attachment(
        self, ticket_no: str, attachment_id: int
    ) -> tuple[str, bytes]:
        self._require_reader_mode("下载工单附件")
        cleaned = ticket_no.strip() if isinstance(ticket_no, str) else ""
        if not TICKET_NO_PATTERN.match(cleaned):
            raise LocalValidationError("ticketNo is invalid")
        if not isinstance(attachment_id, int) or attachment_id <= 0:
            raise LocalValidationError("attachmentId is invalid")
        return self._authorized(
            lambda token: self._client.ticket_attachment(
                token, cleaned, attachment_id
            )
        )

    def disconnect(self) -> dict[str, Any]:
        self._require_configured()
        with self._lock:
            auth = self._auth
            self._auth = None
            self._login = None
            self._models = []
            self._ignored_models = 0
            self._wallet = None
            self._subscription = None
            self._recent_usage = None
            self._notices = None
            self._notices_error = None
            self._products = None
            self._last_error = None
        if (
            isinstance(auth, dict)
            and (auth.get("mode") or "device") == "device"
            and auth.get("refreshToken")
        ):
            try:
                self._client.logout(str(auth["refreshToken"]))
            except CloudError as exc:
                log.warning(
                    "cloud logout failed (best effort): %s", exc
                )
        self._auth_store.clear()
        self._clear_models_cache()
        self._fire_change()
        return self.status()

    # ---------- lifecycle ----------

    def start_background_refresh(self) -> None:
        if not self._base_url or self._closed or not self.connected:
            return

        def run() -> None:
            try:
                self.refresh()
            except CloudError as exc:
                log.info("cloud background refresh failed: %s", exc)

        threading.Thread(
            target=run, name="cloud-refresh", daemon=True
        ).start()

    def close(self) -> None:
        self._closed = True
        self._stop_event.set()
        thread = self._login_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.2)


__all__ = [
    "CLOUD_PROTOCOL",
    "CLOUD_PROVIDER",
    "CLOUD_ROUTE_ID",
    "TOKEN_REFRESH_MARGIN_S",
    "CloudAuthStore",
    "CloudClient",
    "CloudModel",
    "CloudService",
]
