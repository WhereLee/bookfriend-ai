from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from bookfriend.harness.api.principal import Principal
from bookfriend.internal_auth import (
    HEADER_CONTEXT,
    HEADER_CONTEXT_SIGNATURE,
    GatewayIdentity,
    verify_gateway_context,
)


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


def resolve_gateway_principal(
    harness: Any,
    headers: Mapping[str, str],
) -> GatewayPrincipal | None:
    client = getattr(harness, "quota", None)
    if client is None:
        return None
    config = getattr(client, "config", None)
    secret = getattr(config, "secret", "") or ""
    identity = verify_gateway_context(
        secret,
        headers.get(HEADER_CONTEXT, ""),
        headers.get(HEADER_CONTEXT_SIGNATURE, ""),
    )
    return GatewayPrincipal(
        identity=identity,
        principal=principal_from_identity(identity),
    )


__all__ = [
    "GatewayPrincipal",
    "gateway_user_id",
    "principal_from_identity",
    "resolve_gateway_principal",
]
