from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import Any, Mapping

from fastapi import HTTPException

from bookfriend.harness.api.principal import Principal
from bookfriend.internal_auth import (
    HEADER_CONTEXT,
    HEADER_CONTEXT_SIGNATURE,
    GatewayIdentity,
    verify_gateway_context,
)

GATEWAY_SECRET_ENV = "BOOKFRIEND_INTERNAL_AUTH_SECRET"
GATEWAY_CONTEXT_REJECTED_DETAIL = "缺少或无效的网关用户上下文"

log = logging.getLogger(__name__)
_secret_warning_lock = threading.Lock()
_secret_warning_logged = False


@dataclass(frozen=True, slots=True)
class GatewayPrincipal:
    identity: GatewayIdentity
    principal: Principal | None

    @property
    def user_id(self) -> int | None:
        return self.identity.user_id

    @property
    def context_error(self) -> str:
        return self.identity.reason

    @property
    def authenticated(self) -> bool:
        return self.principal is not None


def principal_from_identity(identity: GatewayIdentity) -> Principal | None:
    if identity.user_id is None or not identity.valid:
        return None
    user_id = int(identity.user_id)
    return Principal(
        subject=str(user_id),
        owner=False,
        claims={"gateway": "bookfriend", "user_id": user_id},
    )


def gateway_user_id(principal: str | Principal) -> int | None:
    if isinstance(principal, Principal):
        claimed = principal.claims.get("user_id")
        if isinstance(claimed, int) and not isinstance(claimed, bool) and claimed > 0:
            return claimed
        subject = principal.subject
    else:
        subject = principal
    clean = subject.strip()
    if clean.isdigit():
        value = int(clean)
        if value > 0:
            return value
    return None


def _gateway_secret(harness: Any) -> str:
    env_secret = os.environ.get(GATEWAY_SECRET_ENV, "").strip()
    if env_secret:
        return env_secret
    client = getattr(harness, "quota", None)
    config = getattr(client, "config", None)
    return str(getattr(config, "secret", "") or "").strip()


def _header_value(headers: Mapping[str, str], name: str) -> str:
    value = headers.get(name)
    if value is not None:
        return str(value)
    lowered = name.lower()
    for key, candidate in headers.items():
        if str(key).lower() == lowered:
            return str(candidate or "")
    return ""


def _warn_secret_not_configured() -> None:
    global _secret_warning_logged
    if _secret_warning_logged:
        return
    with _secret_warning_lock:
        if _secret_warning_logged:
            return
        _secret_warning_logged = True
    log.warning(
        "%s is not configured; signed gateway context is ignored and "
        "per-user admission limits are inactive (global limit only)",
        GATEWAY_SECRET_ENV,
    )


def gateway_auth_configured(harness: Any) -> bool:
    return bool(_gateway_secret(harness))


def resolve_gateway_principal(
    harness: Any,
    headers: Mapping[str, str],
    *,
    required: bool | None = None,
) -> GatewayPrincipal | None:
    secret = _gateway_secret(harness)
    if not secret:
        _warn_secret_not_configured()
        return None
    identity = verify_gateway_context(
        secret,
        _header_value(headers, HEADER_CONTEXT),
        _header_value(headers, HEADER_CONTEXT_SIGNATURE),
    )
    resolved = GatewayPrincipal(
        identity=identity,
        principal=principal_from_identity(identity),
    )
    if resolved.principal is None:
        if required is None:
            required = getattr(harness, "quota", None) is None
        if required:
            raise HTTPException(
                status_code=401,
                detail=GATEWAY_CONTEXT_REJECTED_DETAIL,
            )
    return resolved


__all__ = [
    "GATEWAY_CONTEXT_REJECTED_DETAIL",
    "GATEWAY_SECRET_ENV",
    "GatewayPrincipal",
    "gateway_auth_configured",
    "gateway_user_id",
    "principal_from_identity",
    "resolve_gateway_principal",
]
