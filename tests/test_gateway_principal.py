from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from quota_helpers import DEFAULT_SECRET, gateway_headers

from bookfriend.app.gateway_principal import (
    GATEWAY_CONTEXT_REJECTED_DETAIL,
    gateway_user_id,
    principal_from_identity,
    resolve_gateway_principal,
)
from bookfriend.harness.api.principal import Principal
from bookfriend.internal_auth import GatewayIdentity


def _harness(secret: str = DEFAULT_SECRET, *, require_context: bool = True):
    return SimpleNamespace(
        quota=SimpleNamespace(
            config=SimpleNamespace(
                secret=secret, require_context=require_context
            )
        )
    )


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", raising=False)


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


def test_resolve_gateway_principal_keeps_context_error_and_quota_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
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


def test_resolve_gateway_principal_decoupled_from_quota_with_env_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", DEFAULT_SECRET)
    headers = gateway_headers(DEFAULT_SECRET, 7)

    resolved = resolve_gateway_principal(SimpleNamespace(quota=None), headers)
    assert resolved is not None
    assert resolved.authenticated is True
    assert resolved.user_id == 7
    assert resolved.principal == Principal(
        "7",
        owner=False,
        claims={"gateway": "bookfriend", "user_id": 7},
    )

    lower_headers = {
        "x-bookfriend-context": headers["X-Bookfriend-Context"],
        "x-bookfriend-context-signature": headers[
            "X-Bookfriend-Context-Signature"
        ],
    }
    resolved_lower = resolve_gateway_principal(
        SimpleNamespace(quota=None), lower_headers
    )
    assert resolved_lower is not None
    assert resolved_lower.user_id == 7


def test_resolve_gateway_principal_env_secret_without_quota_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", DEFAULT_SECRET)

    with pytest.raises(HTTPException) as missing_error:
        resolve_gateway_principal(SimpleNamespace(quota=None), {})
    assert missing_error.value.status_code == 401
    assert missing_error.value.detail == GATEWAY_CONTEXT_REJECTED_DETAIL

    forged = gateway_headers(DEFAULT_SECRET, 7, signature="f" * 64)
    with pytest.raises(HTTPException) as forged_error:
        resolve_gateway_principal(SimpleNamespace(quota=None), forged)
    assert forged_error.value.status_code == 401
    assert forged_error.value.detail == GATEWAY_CONTEXT_REJECTED_DETAIL

    bare = {"X-Bookfriend-Context": forged["X-Bookfriend-Context"]}
    with pytest.raises(HTTPException):
        resolve_gateway_principal(SimpleNamespace(quota=None), bare)

    expired = gateway_headers(DEFAULT_SECRET, 7, expires_at=1)
    with pytest.raises(HTTPException):
        resolve_gateway_principal(SimpleNamespace(quota=None), expired)

    optional = resolve_gateway_principal(
        SimpleNamespace(quota=None), forged, required=False
    )
    assert optional is not None
    assert optional.authenticated is False
    assert optional.context_error == "bad_signature"


def test_resolve_gateway_principal_no_secret_never_trusts_bare_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    headers = gateway_headers(DEFAULT_SECRET, 7)
    unsigned = {"X-Bookfriend-Context": headers["X-Bookfriend-Context"]}

    assert resolve_gateway_principal(SimpleNamespace(quota=None), headers) is None
    assert resolve_gateway_principal(SimpleNamespace(quota=None), unsigned) is None
    assert resolve_gateway_principal(SimpleNamespace(quota=[]), headers) is None


def test_resolve_gateway_principal_prefers_env_secret_over_quota_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", DEFAULT_SECRET)
    harness = _harness(secret="old-quota-secret-value-0000")
    headers = gateway_headers(DEFAULT_SECRET, 7)

    resolved = resolve_gateway_principal(harness, headers)
    assert resolved is not None
    assert resolved.user_id == 7
    assert resolved.authenticated is True


def test_resolve_gateway_principal_quota_require_context_false_keeps_principal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    harness = _harness(require_context=False)
    valid = resolve_gateway_principal(harness, gateway_headers(DEFAULT_SECRET, 7))
    assert valid is not None
    assert valid.authenticated is True
    assert valid.user_id == 7

    missing = resolve_gateway_principal(harness, {})
    assert missing is not None
    assert missing.authenticated is False
    assert missing.user_id is None
    assert missing.context_error == "missing"

    forged = resolve_gateway_principal(
        harness, gateway_headers(DEFAULT_SECRET, 7, signature="f" * 64)
    )
    assert forged is not None
    assert forged.authenticated is False
    assert forged.user_id is None
    assert forged.context_error == "bad_signature"
