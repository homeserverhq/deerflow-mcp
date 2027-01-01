"""Tiny self-test for audit transport/decoding/expectation helpers."""

from __future__ import annotations

import datetime as dt

from toon_mcp import json_to_toon

from .expect import is_date_only, is_iso_datetime
from .mcp_client import _parse_sse, decode_value


def check_toon() -> None:
    payload = [{"id": "abc", "name": "fixture"}]
    encoded = json_to_toon(payload)
    decoded = decode_value(encoded)
    assert decoded == payload, decoded


def check_sse() -> None:
    body = (
        'event: message\n'
        'data: {"jsonrpc":"2.0","id":2,"result":{"ok":true}}\n\n'
        'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
    )
    messages = _parse_sse(body)
    assert len(messages) == 2
    assert messages[0]["result"]["ok"] is True


def check_pagination_shape() -> None:
    envelope = {"items": [], "page": 1, "per_page": 50, "total": 0, "total_pages": 0}
    for key in ("items", "page", "per_page", "total", "total_pages"):
        assert key in envelope
    assert envelope["page"] == 1 and envelope["per_page"] > 0


def check_dates() -> None:
    assert is_iso_datetime("2026-06-22T15:00:00-04:00")
    assert is_iso_datetime("2026-06-22T15:00:00Z")
    assert not is_iso_datetime("2026-06-22T15:00:00")
    assert not is_iso_datetime("2026-06-22 15:00:00")
    assert is_date_only("2026-06-22")
    assert not is_date_only("2026-06-22T15:00:00Z")
    parsed = dt.date.fromisoformat("2026-06-22")
    assert parsed.year == 2026


def main() -> int:
    check_toon()
    check_sse()
    check_pagination_shape()
    check_dates()
    print("audit selftest: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
