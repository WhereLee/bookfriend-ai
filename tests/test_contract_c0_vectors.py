from __future__ import annotations

from bookfriend.internal_auth import canonical_string, sign, sign_payload, verify

SECRET = "test-secret"
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_canonical_matches_java_vector() -> None:
    assert canonical_string(
        "GET", "/api/remote.mux?generation=1", "1750000000", "0123456789abcdef", b""
    ) == (
        "GET\n/api/remote.mux?generation=1\n1750000000\n0123456789abcdef\n"
        + EMPTY_SHA256
    )


def test_ws_handshake_signature_matches_java_vector() -> None:
    signature = sign(
        SECRET, "GET", "/api/remote.mux?generation=1", "1750000000", "0123456789abcdef", b""
    )
    assert signature == "db0144184012b8f5f4ba9eea30649d3184e0feea3023308b3b5bb5ed65a56c43"


def test_query_order_and_body_are_signed() -> None:
    body = b'{"text":"hi"}'
    ab = sign(SECRET, "POST", "/api/x?a=1&b=2", "1750000000", "0123456789abcdef", body)
    ba = sign(SECRET, "POST", "/api/x?b=2&a=1", "1750000000", "0123456789abcdef", body)
    assert ab != ba
    ok, _ = verify(
        SECRET, "POST", "/api/x?a=1&b=2", "1750000000", "n" * 16, ab, b'{"text":"ho"}'
    )
    assert ok is False


def test_context_signature_is_raw_hmac_of_payload() -> None:
    assert sign_payload(
        SECRET, b"eyJzdWIiOiI0MiIsImV4cCI6MTc1MDAwMDAwMH0"
    ) == "d4eea4a936fc5077e570ef94f2e98b4041d137d53eb77fa6dfcaf63af5dc2e02"


def test_method_is_uppercased() -> None:
    body = b""
    assert sign(SECRET, "get", "/api/x", "1750000000", "0123456789abcdef", body) == sign(
        SECRET, "GET", "/api/x", "1750000000", "0123456789abcdef", body
    )
