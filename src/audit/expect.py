"""Small expectation helpers shared by audit contracts."""

from __future__ import annotations

import os
import re
from typing import Any

from .mcp_client import AuditError, ToolCall, decode_value


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AuditError(message)


def as_dict(call: ToolCall) -> dict[str, Any]:
    if not isinstance(call.data, dict):
        raise AuditError(f"{call.name}: expected object response, got {type(call.data).__name__}")
    return call.data


def items(call: ToolCall, field: str = "items") -> list[Any]:
    return call.items(field)


def find_items(call: ToolCall, fields: tuple[str, ...] = (
    "items", "records", "results", "list", "jobs", "filters", "docs",
)) -> list[Any]:
    data = as_dict(call)
    for field in fields:
        if field not in data:
            continue
        raw = decode_value(data[field])
        if isinstance(raw, list):
            return raw
        if isinstance(raw, dict):
            for inner in ("items", "records", "list", "jobs", "docs"):
                if isinstance(raw.get(inner), list):
                    return raw[inner]
    if isinstance(data, list):
        return data
    raise AuditError(f"{call.name}: no list field found in {list(data)}")


def first_id(call: ToolCall, field: str = "id") -> str:
    data = as_dict(call)
    value = data.get(field)
    if value:
        return str(value)
    records = data.get("records")
    if isinstance(records, list) and records:
        first = records[0]
        if isinstance(first, dict) and first.get(field) is not None:
            return str(first[field])
    for candidate in find_items(call):
        if isinstance(candidate, dict) and candidate.get(field) is not None:
            return str(candidate[field])
    raise AuditError(f"{call.name}: could not find id")


def extract_id(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("id", "uuid", "projectId", "tableId", "fieldId", "viewId",
                    "recordId", "docId", "commentId", "hookId"):
            if value.get(key) is not None:
                return str(value[key])
        for key in ("items", "records", "results", "docs", "list"):
            inner = value.get(key)
            if isinstance(inner, list) and inner:
                return extract_id(inner[0])
    if isinstance(value, list) and value:
        return extract_id(value[0])
    return ""


def check_keys_subset(default: dict[str, Any], full: dict[str, Any], label: str) -> None:
    missing = sorted(k for k in default if k not in full)
    require(not missing, f"{label}: include_all_fields response is missing default keys {missing}")


def check_list_projection(
    default_items: list[Any],
    full_items: list[Any],
    aggregate_flag: bool,
    label: str,
    expect_expansion: bool = True,
) -> None:
    if not default_items and not full_items:
        return
    require(
        bool(default_items) and bool(full_items),
        f"{label}: expected at least one item in both default and full responses",
    )
    require(
        all(isinstance(item, dict) for item in default_items)
        and all(isinstance(item, dict) for item in full_items),
        f"{label}: expected object items",
    )

    def keyed(entries: list[Any]) -> dict[str, dict[str, Any]]:
        for key in ("id", "thread_id", "run_id", "document_id", "checkpoint_id"):
            if all(entry.get(key) is not None for entry in entries):
                return {str(entry[key]): entry for entry in entries}
        return {str(index): entry for index, entry in enumerate(entries)}

    default_map = keyed(default_items)
    full_map = keyed(full_items)
    require(
        set(default_map) == set(full_map),
        f"{label}: default and full responses contain different items "
        f"({len(default_map)} vs {len(full_map)})",
    )

    expanded = False
    for item_id, default_item in default_map.items():
        full_item = full_map[item_id]
        default_keys = set(default_item)
        full_keys = set(full_item)
        require(
            default_keys <= full_keys,
            f"{label}: full item is missing default keys {sorted(default_keys - full_keys)}",
        )
        if not aggregate_flag:
            require(
                default_keys == full_keys,
                f"{label}: ALLOW_ALL_AGGREGATE=false but include_all_fields=True changed "
                f"item fields (leaked: {sorted(full_keys - default_keys)})",
            )
            for key in default_keys:
                require(
                    default_item.get(key) == full_item.get(key),
                    f"{label}: ALLOW_ALL_AGGREGATE=false but item field {key!r} "
                    "changed when include_all_fields=True",
                )
        elif full_keys - default_keys:
            expanded = True
    if aggregate_flag and expect_expansion:
        require(
            expanded,
            f"{label}: ALLOW_ALL_AGGREGATE=true but include_all_fields=True did not "
            "expand any item fields over the default projection",
        )


def aggregate_flag() -> bool:
    return os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")


ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_iso_datetime(value: Any) -> bool:
    return isinstance(value, str) and bool(ISO_DATETIME_RE.match(value))


def is_date_only(value: Any) -> bool:
    return isinstance(value, str) and bool(DATE_ONLY_RE.match(value))


def error_contains(call: ToolCall, needles: tuple[str, ...]) -> bool:
    if not call.is_error:
        return False
    lowered = call.error.lower()
    return any(needle.lower() in lowered for needle in needles)


def public_origin() -> str:
    return (os.getenv("DEERFLOW_PUBLIC_URL") or os.getenv("DEERFLOW_BASE_URL") or "").rstrip("/")


def internal_origin() -> str:
    return (os.getenv("DEERFLOW_BASE_URL") or "").rstrip("/")
