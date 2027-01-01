"""Schema/metadata-only contract checks (Section 6.8 A/D9)."""

from __future__ import annotations

import re
from typing import Any

from ..harness import Scenario, scenario

DATETIME_HINT = "ISO 8601 format (2026-06-22T15:00:00-04:00)."
EXACT_INCLUDE_DOC = "Default False (common fields only). Set True for all fields."

INCLUDE_TOOLS = {
    "list_all_threads", "get_thread_by_id", "get_thread_state",
    "get_thread_history", "get_thread_goal",
    "list_all_runs", "list_runs_page", "get_run_by_id", "list_run_messages",
    "list_run_messages_by_run_id", "list_run_events",
    "get_run_workspace_changes", "get_run_feedback",
    "list_all_projects", "get_project_by_id", "list_project_threads",
    "list_project_thread_files", "list_all_project_documents",
    "list_all_trash_documents",
}

PAGINATION_DEFAULTS = {
    "list_all_threads": {"limit": 100, "offset": 0},
    "list_runs_page": {"limit": 50},
    "list_run_messages": {"limit": 50},
    "list_run_messages_by_run_id": {"limit": 50},
    "list_run_events": {"limit": 500},
    "list_project_threads": {"limit": 100, "offset": 0},
    "list_project_thread_files": {"offset": 0, "thread_limit": 20, "file_limit": 50},
    "list_all_project_documents": {"limit": 100, "offset": 0},
    "list_all_trash_documents": {"limit": 100, "offset": 0},
}

TARGET_KEYS = {"thread_id", "project_id", "document_id", "run_id"}


def _prop(tool: dict[str, Any], name: str) -> dict[str, Any]:
    return ((tool.get("inputSchema") or {}).get("properties") or {}).get(name) or {}


def _is_destructive(name: str) -> bool:
    return name.startswith(("delete_", "purge_", "empty_", "clear_"))


def _schema_checks(sc: Scenario) -> None:
    tools = sc.run.client.tools()
    by_name = {str(t.get("name")): t for t in tools}
    names = sorted(by_name)

    def check(label: str, ok: bool, detail: str = "") -> None:
        sc._record(label, "", "PASS" if ok else "FAIL", detail)

    check("tool count is 46", len(tools) == 46, f"found {len(tools)}")
    check("tool names unique", len(names) == len(tools), "duplicate names found")
    check("tool names snake_case",
          all(re.fullmatch(r"[a-z][a-z0-9_]*", n) for n in names),
          f"invalid: {[n for n in names if not re.fullmatch(r'[a-z][a-z0-9_]*', n)]}")
    check("all tools have descriptions",
          all(str(t.get("description") or "").strip() for t in tools),
          f"missing: {[n for n, t in by_name.items() if not str(t.get('description') or '').strip()]}")
    check("all input schemas are objects",
          all((t.get("inputSchema") or {}).get("type") == "object" for t in tools), "")

    missing_param_desc: list[str] = []
    for name, tool in by_name.items():
        props = (tool.get("inputSchema") or {}).get("properties") or {}
        for prop, spec in props.items():
            if not str(spec.get("description") or "").strip():
                missing_param_desc.append(f"{name}.{prop}")
    check("all parameters have schema descriptions", not missing_param_desc,
          f"missing: {missing_param_desc[:20]}")

    missing_ann: list[str] = []
    for name, tool in by_name.items():
        ann = tool.get("annotations") or {}
        required = ("title", "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
        missing = [k for k in required if k not in ann or ann[k] is None]
        if missing:
            missing_ann.append(f"{name}:{missing}")
        elif not isinstance(ann.get("title"), str) or not ann["title"].strip():
            missing_ann.append(f"{name}:empty-title")
    check("all annotations have five fields", not missing_ann, f"issues: {missing_ann[:20]}")

    bad_titles: list[str] = []
    for name, tool in by_name.items():
        ann = tool.get("annotations") or {}
        expected = name.replace("_", " ").title()
        if ann.get("title") != expected:
            bad_titles.append(f"{name}:{ann.get('title')!r}!={expected!r}")
    check("annotation titles are formal function names", not bad_titles,
          f"bad: {bad_titles}")

    conflicts: list[str] = []
    for name, tool in by_name.items():
        ann = tool.get("annotations") or {}
        if name.startswith("create_") and ann.get("idempotentHint") is True:
            conflicts.append(f"{name}:create-idempotent")
        if _is_destructive(name) and ann.get("destructiveHint") is not True:
            conflicts.append(f"{name}:destructive")
        if not _is_destructive(name) and ann.get("destructiveHint") is True:
            conflicts.append(f"{name}:destructive-false-positive")
        if name.startswith(("delete_", "purge_")) and ann.get("idempotentHint") is not False:
            conflicts.append(f"{name}:delete-idempotent")
        if name in ("empty_trash", "clear_thread_goal") and ann.get("idempotentHint") is not True:
            conflicts.append(f"{name}:observed-idempotent")
        if name.startswith(("get_", "list_", "check_", "prepare_")) and ann.get("readOnlyHint") is not True:
            conflicts.append(f"{name}:readonly")
        if not name.startswith(("get_", "list_", "check_", "prepare_")) and ann.get("readOnlyHint") is True:
            conflicts.append(f"{name}:mutation-readonly")
        if ann.get("openWorldHint") is not False:
            conflicts.append(f"{name}:openworld")
    check("annotation safety hints consistent with observed behavior", not conflicts,
          f"conflicts: {conflicts}")

    date_desc = str(_prop(by_name.get("list_runs_page", {}), "before_created_at").get("description") or "")
    check("canonical datetime hint on list_runs_page.before_created_at",
          DATETIME_HINT in date_desc,
          f"description={date_desc!r}")

    bad_pagination: list[str] = []
    for name, fields in PAGINATION_DEFAULTS.items():
        props = (by_name.get(name, {}).get("inputSchema") or {}).get("properties") or {}
        for field, default in fields.items():
            spec = props.get(field) or {}
            if spec.get("type") != "integer" or spec.get("default") != default:
                bad_pagination.append(f"{name}.{field}")
    check("pagination fields present with integer defaults", not bad_pagination,
          f"bad: {bad_pagination}")

    actual_include = {
        name for name, tool in by_name.items()
        if "include_all_fields" in ((tool.get("inputSchema") or {}).get("properties") or {})
    }
    check("expected projection-capable tools expose include_all_fields",
          actual_include == INCLUDE_TOOLS,
          f"missing={sorted(INCLUDE_TOOLS - actual_include)} "
          f"extra={sorted(actual_include - INCLUDE_TOOLS)}")

    bad_param: list[str] = []
    bad_doc: list[str] = []
    for name in sorted(actual_include):
        spec = _prop(by_name[name], "include_all_fields")
        if spec.get("type") != "boolean" or spec.get("default") is not False:
            bad_param.append(f"{name}:param")
        desc = str(spec.get("description") or "").strip()
        if desc != EXACT_INCLUDE_DOC:
            bad_doc.append(f"{name}:{desc!r}")
    check("include_all_fields is boolean with False default", not bad_param,
          f"bad: {bad_param}")
    check("include_all_fields schema description is exact", not bad_doc,
          f"non-exact: {bad_doc}")

    update_missing_id: list[str] = []
    for name, tool in by_name.items():
        if not name.startswith("update_"):
            continue
        required = (tool.get("inputSchema") or {}).get("required") or []
        if not set(required) & TARGET_KEYS:
            update_missing_id.append(name)
    check("update tools require target id", not update_missing_id,
          f"missing id: {update_missing_id}")


@scenario("schema", "metadata_contract", tools=[])
def metadata_contract(sc: Scenario) -> None:
    _schema_checks(sc)
