"""Tiny self-test for audit transport/decoding/expectation helpers."""

from __future__ import annotations

import datetime as dt

from toon_mcp import json_to_toon

from .expect import check_list_projection, is_date_only, is_iso_datetime
from .mcp_client import AuditError, _parse_sse, decode_value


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


def check_projection_helper() -> None:
    base = [{"id": "fixture-1", "name": "fixture"}]
    expanded = [{"id": "fixture-1", "name": "fixture", "extra": "detail"}]
    check_list_projection(base, base, False, "selftest-equal")
    try:
        check_list_projection(base, expanded, False, "selftest-leak")
    except AuditError:
        pass
    else:
        raise AssertionError("check_list_projection accepted a projection leak")
    check_list_projection(base, expanded, True, "selftest-expansion")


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
    check_projection_helper()
    check_dates()
    print("audit selftest: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
