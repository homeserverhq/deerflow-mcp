"""Shared fixture helpers for audit contracts (not a contract module)."""

from __future__ import annotations

from typing import Any

from ..expect import (
    aggregate_flag,
    as_dict,
    check_list_projection,
    find_items,
    first_id,
    internal_origin,
    public_origin,
    require,
)
from ..harness import Scenario
from ..mcp_client import AuditError, ToolCall, decode_value


def ensure_public_url(value: Any, label: str) -> None:
    origin = public_origin()
    require(bool(origin), f"{label}: public origin env is not configured")
    text = str(value or "")
    require(text.startswith(origin),
            f"{label}: URL {text!r} does not start with public origin {origin!r}")
    internal = internal_origin()
    if internal and internal != origin:
        require(internal not in text,
                f"{label}: URL {text!r} leaks internal origin {internal!r}")


def create_project(sc: Scenario, suffix: str = "project",
                   instructions: str = "MCP audit fixture project.") -> tuple[str, dict[str, Any]]:
    name = sc.fixture(suffix)
    call = sc.call(f"create project {suffix}", "create_project", {
        "name": name,
        "instructions": instructions,
    })
    data = as_dict(call)
    project_id = str(data.get("id") or first_id(call))
    require(bool(project_id), "create_project returned no id")
    require(data.get("name") == name, f"create_project name mismatch: {data.get('name')!r}")
    ensure_public_url(data.get("url"), "create_project.url")
    sc.own(project_id)
    sc.cleanup("delete_project_by_id", {"project_id": project_id})
    return project_id, data


def create_thread(sc: Scenario, project_id: str = "", suffix: str = "thread",
                  title: str | None = None) -> tuple[str, dict[str, Any]]:
    args = {"project_id": project_id} if project_id else {}
    call = sc.call(f"create thread {suffix}", "create_thread", args)
    data = as_dict(call)
    thread_id = str(data.get("thread_id") or first_id(call))
    require(bool(thread_id), "create_thread returned no thread_id")
    ensure_public_url(data.get("url"), "create_thread.url")
    sc.own(thread_id)
    sc.cleanup("delete_thread_by_id", {"thread_id": thread_id})
    state = sc.call(f"set title {suffix}", "update_thread_state", {
        "thread_id": thread_id,
        "values": {"title": title or sc.fixture(suffix)},
    })
    require(as_dict(state).get("values", {}).get("title") == (title or sc.fixture(suffix)),
            f"update_thread_state did not persist title: {state.data}")
    return thread_id, data


def register_document_cleanup(sc: Scenario, project_id: str, document_id: str) -> None:
    sc.cleanup("purge_trash_document", {"document_id": document_id})
    sc.cleanup("delete_project_document_by_id", {
        "project_id": project_id, "document_id": document_id,
    })


def upload_document(sc: Scenario, project_id: str, suffix: str = "doc.txt",
                    content: str | None = None, name: str = "",
                    label: str | None = None) -> tuple[str, dict[str, Any]]:
    filename = sc.fixture(suffix)
    args: dict[str, Any] = {
        "project_id": project_id,
        "filename": filename,
        "content": content if content is not None else sc.fixture("content"),
    }
    if name:
        args["name"] = name
    call = sc.call(label or f"upload document {suffix}", "upload_project_document", args)
    data = as_dict(call)
    document = data.get("document")
    require(isinstance(document, dict), f"upload_project_document response missing document: {data}")
    document_id = str(document.get("id") or "")
    require(bool(document_id), "upload_project_document returned no document id")
    ensure_public_url(document.get("url"), "upload_project_document.document.url")
    sc.own(document_id)
    register_document_cleanup(sc, project_id, document_id)
    return document_id, data


def find_item(call: ToolCall, key: str, value: Any) -> dict[str, Any]:
    for item in find_items(call):
        if isinstance(item, dict) and str(item.get(key)) == str(value):
            return item
    return {}


def check_aggregate_list(
    sc: Scenario,
    label: str,
    tool: str,
    args: dict[str, Any] | None = None,
    item_normalizer: Any = None,
    expect_expansion: bool = True,
) -> tuple[ToolCall, ToolCall]:
    base_args = dict(args or {})
    flag = aggregate_flag()
    default_call = sc.call(f"{label} default", tool, base_args)
    full_call = sc.call(f"{label} full", tool, {**base_args, "include_all_fields": True})
    default_items = find_items(default_call)
    full_items = find_items(full_call)
    if item_normalizer is not None:
        default_items = [item_normalizer(item) for item in default_items]
        full_items = [item_normalizer(item) for item in full_items]
    check_list_projection(default_items, full_items, flag, label,
                          expect_expansion=expect_expansion)
    return default_call, full_call


def check_write_gate(label: str, default_obj: dict[str, Any],
                     written_obj: dict[str, Any]) -> None:
    flag = aggregate_flag()
    default_keys = set(default_obj)
    extra = set(written_obj) - default_keys
    if flag:
        require(bool(extra),
                f"{label}: ALLOW_ALL_AGGREGATE=true but response was not expanded "
                f"(default keys={sorted(default_keys)})")
    else:
        require(not extra,
                f"ALLOW_ALL_AGGREGATE=false but {label} leaked fields {sorted(extra)}")


def project_of(data: dict[str, Any], key: str = "id") -> str:
    if data.get(key) is not None:
        return str(data[key])
    raise AuditError(f"missing {key} in {data}")


def decode_toon_field(call: ToolCall, field: str = "items") -> list[Any]:
    raw = call.data.get(field)
    if isinstance(raw, str):
        decoded = decode_value(raw)
        return decoded if isinstance(decoded, list) else []
    return raw if isinstance(raw, list) else []


def normalize_thread_item(item: Any) -> Any:
    """Derive the projected thread title/project_id on full items for comparison."""
    if not isinstance(item, dict):
        return item
    out = dict(item)
    if "title" not in out:
        values = out.get("values") or {}
        out["title"] = values.get("title", "") if isinstance(values, dict) else ""
    if "project_id" not in out:
        metadata = out.get("metadata") or {}
        out["project_id"] = metadata.get("deerflow_project_id") or "" if isinstance(metadata, dict) else ""
    return out
