from __future__ import annotations

import base64
import json
import time

from quota_helpers import DEFAULT_SECRET, gateway_headers, hmac_hex

from bookfriend.internal_auth import (
    HEADER_CONTEXT,
    HEADER_CONTEXT_SIGNATURE,
    sign_payload,
    verify_gateway_context,
)


def verify(headers: dict[str, str], *, now: float | None = None):
    return verify_gateway_context(
        DEFAULT_SECRET,
        headers.get(HEADER_CONTEXT, ""),
        headers.get(HEADER_CONTEXT_SIGNATURE, ""),
        now=now,
    )


def test_gateway_headers_match_java_algorithm() -> None:
    headers = gateway_headers(DEFAULT_SECRET, 42)
    encoded = headers[HEADER_CONTEXT]
    assert "=" not in encoded
    payload = json.loads(
        base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    )
    assert payload["sub"] == "42"
    expected = hmac_hex(DEFAULT_SECRET, encoded.encode("ascii"))
    assert headers[HEADER_CONTEXT_SIGNATURE] == expected
    assert sign_payload(DEFAULT_SECRET, encoded.encode("ascii")) == expected

    identity = verify(headers)
    assert identity.valid is True
    assert identity.user_id == 42
    assert identity.reason == ""


def test_expired_context_is_rejected() -> None:
    now = int(time.time())
    headers = gateway_headers(DEFAULT_SECRET, 7, expires_at=now - 1)
    identity = verify(headers, now=now)
    assert identity.user_id is None
    assert identity.reason == "expired"

    boundary = verify(
        gateway_headers(DEFAULT_SECRET, 7, expires_at=now), now=now
    )
    assert boundary.reason == "expired"


def test_bad_signature_is_rejected() -> None:
    headers = gateway_headers(
        DEFAULT_SECRET, 7, signature="0" * 64
    )
    identity = verify(headers)
    assert identity.user_id is None
    assert identity.reason == "bad_signature"

    valid = gateway_headers(DEFAULT_SECRET, 7)
    tampered = dict(valid)
    tampered[HEADER_CONTEXT] = valid[HEADER_CONTEXT][:-1] + "A"
    assert verify(tampered).reason == "bad_signature"


def test_missing_or_partial_context_is_rejected() -> None:
    assert verify({}).reason == "missing"
    headers = gateway_headers(DEFAULT_SECRET, 7)
    assert verify({HEADER_CONTEXT: headers[HEADER_CONTEXT]}).reason == "missing"
    assert (
        verify(
            {HEADER_CONTEXT_SIGNATURE: headers[HEADER_CONTEXT_SIGNATURE]}
        ).reason
        == "missing"
    )
    assert (
        verify_gateway_context("", *headers.values()).reason
        == "not_configured"
    )


def test_malformed_payload_and_subject_are_rejected() -> None:
    bad_payload = b"not-json"
    encoded = base64.urlsafe_b64encode(bad_payload).rstrip(b"=").decode()
    signature = hmac_hex(DEFAULT_SECRET, encoded.encode())
    identity = verify(
        {
            HEADER_CONTEXT: encoded,
            HEADER_CONTEXT_SIGNATURE: signature,
        }
    )
    assert identity.reason == "invalid_payload"

    no_exp = gateway_headers(
        DEFAULT_SECRET, 0, payload=b'{"sub":"7"}'
    )
    assert verify(no_exp).reason == "invalid_payload"

    bad_sub = gateway_headers(
        DEFAULT_SECRET,
        0,
        payload=(
            '{"sub":"abc","exp":' + str(int(time.time()) + 60) + "}"
        ).encode(),
    )
    assert verify(bad_sub).reason == "invalid_subject"

    zero_sub = gateway_headers(
        DEFAULT_SECRET,
        0,
        payload=(
            '{"sub":"0","exp":' + str(int(time.time()) + 60) + "}"
        ).encode(),
    )
    assert verify(zero_sub).reason == "invalid_subject"


def test_signed_context_accepts_padded_base64() -> None:
    payload = json.dumps(
        {"sub": "9", "exp": int(time.time()) + 60}, separators=(",", ":")
    ).encode()
    encoded = base64.urlsafe_b64encode(payload).decode()
    signature = hmac_hex(DEFAULT_SECRET, encoded.encode())
    identity = verify_gateway_context(
        DEFAULT_SECRET, encoded, signature.upper()
    )
    assert identity.user_id == 9
