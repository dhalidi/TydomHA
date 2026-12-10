"""Tests for the protocol helpers of the Tydom client (no network)."""

from __future__ import annotations

import hashlib
import re

from custom_components.tydom.tydom_client import (
    TydomClient,
    _dechunk,
    normalize_mac,
    parse_frame,
)


def _md5(value: str) -> str:
    return hashlib.md5(value.encode()).hexdigest()


def test_normalize_mac() -> None:
    assert normalize_mac("00:1a:25-ab:cd:ef") == "001A25ABCDEF"
    assert normalize_mac("") == ""


def test_dechunk() -> None:
    body = "5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
    assert _dechunk(body) == "hello world"


def test_parse_response_frame_with_uri_origin() -> None:
    raw = (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: application/json\r\n"
        b"Uri-Origin: /configs/file\r\n"
        b"Transac-Id: 1\r\n"
        b"\r\n"
        b'{"endpoints": []}'
    )
    assert parse_frame(raw) == {"uri": "/configs/file", "data": {"endpoints": []}}


def test_parse_chunked_frame() -> None:
    payload = '[{"id": 1, "endpoints": []}]'
    raw = (
        "HTTP/1.1 200 OK\r\n"
        "Uri-Origin: /devices/data\r\n"
        "Transfer-Encoding: chunked\r\n"
        "\r\n"
        f"{len(payload):x}\r\n{payload}\r\n0\r\n\r\n"
    ).encode()
    assert parse_frame(raw) == {
        "uri": "/devices/data",
        "data": [{"id": 1, "endpoints": []}],
    }


def test_parse_push_frame_uses_request_line() -> None:
    raw = b'\x02PUT /devices/data HTTP/1.1\r\n\r\n[{"id": 2, "endpoints": []}]'
    assert parse_frame(raw) == {
        "uri": "/devices/data",
        "data": [{"id": 2, "endpoints": []}],
    }


def test_parse_frame_without_json_is_ignored() -> None:
    assert parse_frame(b"HTTP/1.1 200 OK\r\nTransac-Id: 3\r\n\r\n") is None


def test_digest_header_matches_rfc2617() -> None:
    client = TydomClient("192.0.2.10", "00:1A:25:00:00:01", "secret")
    uri = "/mediation/client?mac=001A25000001&appli=1"
    challenge = (
        'Digest realm="Protected Area", qop="auth", nonce="abc123", opaque="xyz"'
    )
    header = client._build_digest_header(challenge, uri)
    fields = dict(re.findall(r'(\w+)="?([^",]+)"?', header))

    assert fields["username"] == "001A25000001"
    assert fields["realm"] == "Protected Area"
    assert fields["opaque"] == "xyz"
    assert fields["qop"] == "auth"
    assert "algorithm" not in fields

    ha1 = _md5("001A25000001:Protected Area:secret")
    ha2 = _md5(f"GET:{uri}")
    expected = _md5(f"{ha1}:abc123:{fields['nc']}:{fields['cnonce']}:auth:{ha2}")
    assert fields["response"] == expected


def test_remote_client_uses_command_prefix() -> None:
    client = TydomClient("mediation.tydom.com", "001A25000001", "secret")
    assert client.remote
    assert client._cmd_prefix == "\x02"
