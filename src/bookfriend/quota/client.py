from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping
from urllib.parse import quote

from bookfriend import internal_auth

from .config import QuotaConfig, warn_missing_config
from .errors import (
    QuotaConflictError,
    QuotaError,
    QuotaInsufficientCreditsError,
    QuotaNotFoundError,
    QuotaProtocolError,
    QuotaUnauthorizedError,
    QuotaUnavailableError,
    QuotaValidationError,
)

log = logging.getLogger("bookfriend.quota")

SOURCE = "PYTHON"
JOB_TYPE = "chat"
RESERVATION_PATH = "/internal/quota/reservations"
USAGE_PATH = "/internal/quota/usages"


@dataclass(frozen=True, slots=True)
class Reservation:
    reservation_no: str
    reserved_credits: int
    expires_at: float | None
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Renewal:
    reservation_no: str
    status: str
    expires_at: float | None
    raw: dict[str, Any]


def parse_expires_at(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number / 1000.0 if number > 1e12 else number
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                return float(text)
            except ValueError:
                return None
        return parsed.timestamp()
    if isinstance(value, (list, tuple)) and 3 <= len(value) <= 7:
        try:
            return datetime(*[int(item) for item in value]).timestamp()
        except (TypeError, ValueError):
            return None
    return None


def _as_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _json_object(raw: bytes) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _error_for_status(status: int, raw: bytes) -> QuotaError:
    data = _json_object(raw) or {}
    code = str(data.get("code") or "")
    detail = str(data.get("detail") or data.get("message") or "")
    label = f"quota HTTP {status}"
    if code:
        label += f" {code}"
    if detail:
        label += f": {detail}"
    fields = {"status": status, "code": code, "detail": detail}
    if status == 402:
        return QuotaInsufficientCreditsError(label, **fields)
    if status == 409:
        return QuotaConflictError(label, **fields)
    if status == 404:
        return QuotaNotFoundError(label, **fields)
    if status in (400, 422):
        return QuotaValidationError(label, **fields)
    if status in (401, 403):
        return QuotaUnauthorizedError(label, **fields)
    if status == 429:
        return QuotaUnavailableError(label, **fields)
    return QuotaError(label, **fields)


def _reservation_path(reservation_no: str, suffix: str = "") -> str:
    encoded = quote(reservation_no, safe="")
    path = f"{RESERVATION_PATH}/{encoded}"
    return f"{path}/{suffix}" if suffix else path


class QuotaClient:

    def __init__(
        self,
        config: QuotaConfig,
        *,
        opener: Any | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if not config.configured:
            raise ValueError("quota config is not configured")
        self.config = config
        self._opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({})
        )
        self._sleep = sleep or time.sleep
        self._clock = clock or time.time

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "QuotaClient | None":
        config = QuotaConfig.from_env(env)
        if not config.enabled:
            return None
        if not config.configured:
            warn_missing_config(config)
            return None
        return cls(config)

    @property
    def enabled(self) -> bool:
        return True

    def _auth_headers(self, method: str, path: str, body: bytes) -> dict[str, str]:
        timestamp = str(int(self._clock()))
        nonce = uuid.uuid4().hex
        signature = internal_auth.sign(
            self.config.secret, method, path, timestamp, nonce, body
        )
        return {
            internal_auth.HEADER_TIMESTAMP: timestamp,
            internal_auth.HEADER_NONCE: nonce,
            internal_auth.HEADER_SIGNATURE: signature,
        }

    def _request(
        self,
        path: str,
        payload: Mapping[str, Any],
        *,
        method: str = "POST",
    ) -> dict[str, Any]:
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        url = f"{self.config.base_url}{path}"
        attempts = 1 + max(0, self.config.max_retries)
        last_error: QuotaError | None = None
        for attempt in range(attempts):
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            headers.update(self._auth_headers(method, path, body))
            request = urllib.request.Request(
                url, data=body, headers=headers, method=method
            )
            try:
                with self._opener.open(
                    request, timeout=self.config.timeout_s
                ) as response:
                    raw = response.read()
                    status = int(getattr(response, "status", 200) or 200)
            except urllib.error.HTTPError as error:
                raw_error = b""
                try:
                    raw_error = error.read() or b""
                except Exception:
                    raw_error = b""
                status = int(error.code or 0)
                if status >= 500:
                    mapped = _error_for_status(status, raw_error)
                    last_error = (
                        mapped
                        if isinstance(mapped, QuotaUnavailableError)
                        else QuotaUnavailableError(
                            str(mapped),
                            status=status,
                            code=mapped.code or "UPSTREAM_ERROR",
                            detail=mapped.detail,
                        )
                    )
                    if attempt + 1 < attempts:
                        self._retry_wait(attempt, path, status)
                        continue
                    raise last_error from None
                raise _error_for_status(status, raw_error) from None
            except (
                urllib.error.URLError,
                TimeoutError,
                OSError,
                http.client.HTTPException,
            ) as error:
                last_error = QuotaUnavailableError(
                    f"quota request to {path} failed: {type(error).__name__}: {error}",
                    status=0,
                    code="NETWORK_ERROR",
                    detail=str(error),
                )
                if attempt + 1 < attempts:
                    self._retry_wait(attempt, path, 0)
                    continue
                raise last_error from None
            if status < 200 or status >= 300:
                raise _error_for_status(status, raw)
            data = _json_object(raw)
            if data is None:
                raise QuotaProtocolError(
                    f"quota response for {path} is not a JSON object",
                    status=status,
                    code="PROTOCOL_ERROR",
                )
            return data
        raise last_error or QuotaUnavailableError(
            f"quota request to {path} failed", status=0, code="NETWORK_ERROR"
        )

    def _retry_wait(self, attempt: int, path: str, status: int) -> None:
        delay = min(2.0, self.config.retry_backoff_s * (2**attempt))
        log.warning(
            "quota request %s failed (attempt %d/%d, status=%s); retrying in %.2fs",
            path,
            attempt + 1,
            1 + self.config.max_retries,
            status,
            delay,
        )
        if delay > 0:
            self._sleep(delay)

    def reserve(
        self,
        *,
        user_id: int,
        session_id: str,
        client_message_id: str,
        estimate_credits: int | None = None,
    ) -> Reservation:
        payload = {
            "user_id": int(user_id),
            "session_id": session_id,
            "client_message_id": client_message_id,
            "job_type": JOB_TYPE,
            "estimate_credits": int(
                self.config.estimate_credits
                if estimate_credits is None
                else estimate_credits
            ),
        }
        data = self._request(RESERVATION_PATH, payload)
        reservation_no = data.get("reservation_no")
        if not isinstance(reservation_no, str) or not reservation_no:
            raise QuotaProtocolError(
                "quota reserve response is missing reservation_no",
                code="PROTOCOL_ERROR",
            )
        return Reservation(
            reservation_no=reservation_no,
            reserved_credits=_as_int(data.get("reserved_credits")),
            expires_at=parse_expires_at(data.get("expires_at")),
            raw=data,
        )

    def renew(self, reservation_no: str) -> Renewal:
        data = self._request(_reservation_path(reservation_no, "renew"), {})
        returned_no = data.get("reservation_no")
        return Renewal(
            reservation_no=(
                returned_no if isinstance(returned_no, str) and returned_no
                else reservation_no
            ),
            status=str(data.get("status") or "RESERVED"),
            expires_at=parse_expires_at(data.get("expires_at")),
            raw=data,
        )

    def finalize_unused(
        self,
        reservation_no: str,
        *,
        source_request_id: str,
        reason: str = "",
        source: str = SOURCE,
    ) -> dict[str, Any]:
        payload = {
            "source": source,
            "source_request_id": source_request_id,
            "reason": str(reason or "")[:256],
        }
        return self._request(
            _reservation_path(reservation_no, "finalize-unused"), payload
        )

    def report_usage(
        self,
        *,
        user_id: int,
        reservation_no: str,
        outcome: str,
        usage: Mapping[str, Any],
        source_request_id: str,
        job_type: str = JOB_TYPE,
        provider: str | None = None,
        model: str | None = None,
        source: str = SOURCE,
    ) -> dict[str, Any]:
        prompt = _as_int(usage.get("prompt_tokens"))
        payload: dict[str, Any] = {
            "user_id": int(user_id),
            "reservation_no": reservation_no,
            "outcome": str(outcome or "").upper(),
            "prompt_tokens": prompt,
            "completion_tokens": _as_int(usage.get("completion_tokens")),
            "reasoning_tokens": _as_int(usage.get("reasoning_tokens")),
            "cached_tokens": _as_int(usage.get("cached_tokens")),
            "cache_miss_tokens": _as_int(
                usage.get("cache_miss_tokens", prompt)
            ),
            "llm_calls": _as_int(usage.get("llm_calls")),
            "tool_calls": _as_int(usage.get("tool_calls")),
            "web_calls": _as_int(usage.get("web_calls")),
            "job_type": job_type,
            "source": source,
            "source_request_id": source_request_id,
        }
        if provider:
            payload["provider"] = provider
        if model:
            payload["model"] = model
        return self._request(USAGE_PATH, payload)


__all__ = [
    "JOB_TYPE",
    "QuotaClient",
    "Renewal",
    "Reservation",
    "SOURCE",
    "parse_expires_at",
]
