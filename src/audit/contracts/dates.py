"""Datetime accepted/rejected examples and returned ISO shape contracts (Section 3I)."""

from __future__ import annotations

from ..expect import as_dict, find_items, is_iso_datetime, require
from ..harness import Scenario, scenario
from ._helpers import create_project, create_thread, find_item, upload_document

TOOLS = [
    "list_runs_page",
    "get_thread_by_id",
    "get_project_by_id",
    "list_all_project_documents",
]


@scenario("dates", "datetime_classes_and_return_shape", tools=TOOLS)
def datetime_classes_and_return_shape(sc: Scenario) -> None:
    project_id, _ = create_project(sc, "dates-project")
    thread_id, _ = create_thread(sc, project_id=project_id,
                                 suffix="dates-thread",
                                 title=sc.fixture("dates-thread-title"))

    project_full = as_dict(sc.call("get project timestamps", "get_project_by_id", {
        "project_id": project_id, "include_all_fields": True,
    }))
    for key in ("created_at", "updated_at"):
        value = project_full.get(key)
        require(is_iso_datetime(value) and str(value).endswith("+00:00"),
                f"project {key} is not ISO 8601 UTC +00:00: {value!r}")
    thread_full = as_dict(sc.call("get thread timestamps", "get_thread_by_id", {
        "thread_id": thread_id, "include_all_fields": True,
    }))
    for key in ("created_at", "updated_at"):
        value = thread_full.get(key)
        require(is_iso_datetime(value) and str(value).endswith("+00:00"),
                f"thread {key} is not ISO 8601 UTC +00:00: {value!r}")

    document_id, _ = upload_document(
        sc, project_id, suffix="dates-doc.txt",
        content=sc.fixture("dates-content"),
    )
    docs = sc.call("list documents timestamps", "list_all_project_documents", {
        "project_id": project_id, "include_all_fields": True,
    })
    doc_item = find_item(docs, "id", document_id)
    require(bool(doc_item), "uploaded document missing from timestamps list")
    for key in ("created_at", "updated_at"):
        value = doc_item.get(key)
        if value is not None:
            require(is_iso_datetime(value) and str(value).endswith("+00:00"),
                    f"document {key} is not ISO 8601 UTC +00:00: {value!r}")

    sc.call("list runs page accepts offset datetime", "list_runs_page", {
        "thread_id": thread_id,
        "before_created_at": "2026-06-22T15:00:00-04:00",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    })
    sc.call("list runs page accepts Z datetime", "list_runs_page", {
        "thread_id": thread_id,
        "before_created_at": "2026-06-22T15:00:00Z",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    })
    sc.expect_error("reject naive datetime", "list_runs_page", {
        "thread_id": thread_id,
        "before_created_at": "2026-06-22T15:00:00",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    }, contains=("Invalid datetime", "Timezone offset is required", "ISO 8601", "422"))
    sc.expect_error("reject space-separated datetime", "list_runs_page", {
        "thread_id": thread_id,
        "before_created_at": "2026-06-22 15:00:00",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    }, contains=("Invalid datetime", "Timezone offset is required", "ISO 8601", "422"))
    sc.expect_error("reject epoch datetime", "list_runs_page", {
        "thread_id": thread_id,
        "before_created_at": "1782145200",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    }, contains=("Invalid datetime", "Timezone offset is required", "ISO 8601", "422"))
    sc.skip("date-only class not applicable", "",
            "DeerFlow MCP exposes no date-only parameter or field class.")
    sc.skip("duration class not applicable", "",
            "DeerFlow MCP exposes no ISO 8601 duration parameter or field class.")
