"""Single-record projection, privacy, and create/update response gate contracts."""

from __future__ import annotations

from ..expect import aggregate_flag, as_dict, check_keys_subset, find_items, require
from ..harness import Scenario, scenario
from ._helpers import (
    check_aggregate_list,
    check_write_gate,
    create_project,
    create_thread,
    ensure_public_url,
    upload_document,
)

TOOLS = [
    "get_project_by_id",
    "get_thread_by_id",
    "get_thread_state",
    "get_thread_goal",
    "get_thread_history",
    "create_project",
    "update_project",
    "create_thread",
    "update_thread",
    "update_thread_state",
    "upload_project_document",
]


@scenario("projection", "projection_and_write_gate", tools=TOOLS)
def projection_and_write_gate(sc: Scenario) -> None:
    project_id, created_project = create_project(sc, "projection-project")
    project_default = as_dict(sc.call("get project default projection", "get_project_by_id", {
        "project_id": project_id,
    }))
    project_full = as_dict(sc.call("get project full projection", "get_project_by_id", {
        "project_id": project_id, "include_all_fields": True,
    }))
    check_keys_subset(project_default, project_full, "get_project_by_id")
    require(len(project_default) < len(project_full),
            "get_project_by_id full projection did not expand")
    ensure_public_url(project_full.get("url"), "get_project_by_id.url")
    check_write_gate("create_project response", project_default, created_project)
    updated_project = as_dict(sc.call("update project projection", "update_project", {
        "project_id": project_id, "instructions": "Projection updated instructions.",
    }))
    check_write_gate("update_project response", project_default, updated_project)

    thread_id, created_thread = create_thread(sc, project_id=project_id,
                                              suffix="projection-thread",
                                              title=sc.fixture("projection-title"))
    thread_default = as_dict(sc.call("get thread default projection", "get_thread_by_id", {
        "thread_id": thread_id,
    }))
    thread_full = as_dict(sc.call("get thread full projection", "get_thread_by_id", {
        "thread_id": thread_id, "include_all_fields": True,
    }))
    require(len(thread_default) < len(thread_full),
            "get_thread_by_id full projection did not expand")
    for key in ("values", "metadata"):
        require(key in thread_full, f"full thread response missing {key}: {sorted(thread_full)}")
    require("metadata" not in thread_default and "values" not in thread_default,
            f"default thread projection did not hide full fields: {sorted(thread_default)}")
    ensure_public_url(thread_full.get("url"), "get_thread_by_id.url")
    check_write_gate("create_thread response", thread_default, created_thread)
    updated_thread = as_dict(sc.call("update thread projection", "update_thread", {
        "thread_id": thread_id,
        "metadata": {"deerflow_archived": False, "projection_marker": sc.run.run_id},
    }))
    check_write_gate("update_thread response", thread_default, updated_thread)

    state_default = as_dict(sc.call("get state default projection", "get_thread_state", {
        "thread_id": thread_id,
    }))
    state_full = as_dict(sc.call("get state full projection", "get_thread_state", {
        "thread_id": thread_id, "include_all_fields": True,
    }))
    check_keys_subset(state_default, state_full, "get_thread_state")
    require(len(state_default) < len(state_full),
            "get_thread_state full projection did not expand")
    require(set((state_default.get("values") or {}).keys()) <= {"title"},
            f"default state projection leaked channels: {state_default.get('values')}")
    state_written = as_dict(sc.call("update state projection", "update_thread_state", {
        "thread_id": thread_id,
        "values": {"title": sc.fixture("projection-title-updated")},
    }))
    check_write_gate("update_thread_state response", state_default, state_written)

    sc.call("set goal for projection", "set_thread_goal", {
        "thread_id": thread_id, "objective": sc.fixture("projection-goal"),
    })
    goal_default = as_dict(sc.call("get goal default projection", "get_thread_goal", {
        "thread_id": thread_id,
    }))
    goal_full = as_dict(sc.call("get goal full projection", "get_thread_goal", {
        "thread_id": thread_id, "include_all_fields": True,
    }))
    check_keys_subset(goal_default, goal_full, "get_thread_goal")
    require((goal_full.get("goal") or {}).get("objective") == sc.fixture("projection-goal"),
            f"goal projection missing objective: {goal_full}")

    check_aggregate_list(sc, "history projection gate", "get_thread_history", {
        "thread_id": thread_id, "limit": 10,
    })

    document_id, upload_response = upload_document(
        sc, project_id, suffix="projection-doc.txt",
        content=sc.fixture("projection-content"),
    )
    docs_default_call = sc.call("list documents default projection",
                                "list_all_project_documents", {
                                    "project_id": project_id,
                                })
    docs_full_call = sc.call("list documents full projection",
                             "list_all_project_documents", {
                                 "project_id": project_id,
                                 "include_all_fields": True,
                             })
    default_doc = next((d for d in find_items(docs_default_call)
                        if isinstance(d, dict) and str(d.get("id")) == document_id), None)
    full_doc = next((d for d in find_items(docs_full_call)
                     if isinstance(d, dict) and str(d.get("id")) == document_id), None)
    require(isinstance(default_doc, dict) and isinstance(full_doc, dict),
            "projection document missing from default or full list")
    require("sha256" not in default_doc,
            f"document projection did not hide sha256 by default: {default_doc}")
    if aggregate_flag():
        check_keys_subset(default_doc, full_doc, "list_all_project_documents")
        require("sha256" in full_doc,
                f"document full projection did not expose sha256: {full_doc}")
    else:
        require("sha256" not in full_doc,
                f"ALLOW_ALL_AGGREGATE=false leaked aggregate full fields: {full_doc}")
    check_write_gate("upload_project_document response", default_doc,
                     upload_response.get("document") or {})
