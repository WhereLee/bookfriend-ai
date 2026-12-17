from __future__ import annotations

from types import SimpleNamespace

from quota_helpers import DEFAULT_SECRET, gateway_headers

from bookfriend.app.gateway_principal import (
    gateway_user_id,
    principal_from_identity,
    resolve_gateway_principal,
)
from bookfriend.harness.api.principal import Principal
from bookfriend.internal_auth import GatewayIdentity


def _harness(secret: str = DEFAULT_SECRET):
    return SimpleNamespace(
        quota=SimpleNamespace(
            config=SimpleNamespace(secret=secret)
        )
    )


def test_gateway_identity_maps_to_non_owner_principal_and_back() -> None:
    identity = GatewayIdentity(42, "")
    principal = principal_from_identity(identity)
    assert principal is not None
    assert principal.subject == "42"
    assert principal.owner is False
    assert principal.claims == {"gateway": "bookfriend", "user_id": 42}
    assert gateway_user_id(principal) == 42
    assert gateway_user_id("42") == 42
    assert gateway_user_id("owner") is None
    assert gateway_user_id(Principal("alice", owner=False)) is None
    assert principal_from_identity(GatewayIdentity(None, "missing")) is None


def test_resolve_gateway_principal_keeps_context_error_and_quota_off() -> None:
    headers = gateway_headers(DEFAULT_SECRET, 7)
    resolved = resolve_gateway_principal(_harness(), headers)
    assert resolved is not None
    assert resolved.authenticated is True
    assert resolved.user_id == 7
    assert resolved.context_error == ""
    assert resolved.principal == Principal(
        "7",
        owner=False,
        claims={"gateway": "bookfriend", "user_id": 7},
    )

    invalid = resolve_gateway_principal(
        _harness(),
        gateway_headers(DEFAULT_SECRET, 7, signature="f" * 64),
    )
    assert invalid is not None
    assert invalid.authenticated is False
    assert invalid.user_id is None
    assert invalid.context_error == "bad_signature"

    missing = resolve_gateway_principal(_harness(), {})
    assert missing is not None
    assert missing.user_id is None
    assert missing.context_error == "missing"

    assert resolve_gateway_principal(SimpleNamespace(quota=None), headers) is None
