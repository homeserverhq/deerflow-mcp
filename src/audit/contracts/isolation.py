"""Cross-tenant isolation contract using a disposable second user."""

from __future__ import annotations

from ..expect import as_dict, find_items, require
from ..harness import Scenario, scenario
from ._helpers import create_project, create_thread, find_item, upload_document

TOOLS = [
    "list_all_projects",
    "get_project_by_id",
    "update_project",
    "delete_project_by_id",
    "list_all_threads",
    "get_thread_by_id",
    "update_thread",
    "delete_thread_by_id",
    "upload_project_document",
    "list_all_project_documents",
]

DENIED = ("404", "not found", "not exist", "403", "forbidden", "permission", "access")


@scenario("isolation", "disposable_tenant_isolation", tools=TOOLS)
def disposable_tenant_isolation(sc: Scenario) -> None:
    if "tenant" not in sc.run.clients:
        sc.skip("second-user isolation", "",
                "no disposable tenant configured (set DEERFLOW_ADMIN_EMAIL/DEERFLOW_ADMIN_PASSWORD "
                "or allow AUDIT_TENANT)")
        return

    project_id, _ = create_project(sc, "isolation-project")
    thread_id, _ = create_thread(sc, project_id=project_id,
                                 suffix="isolation-thread",
                                 title=sc.fixture("isolation-thread-title"))
    document_id, _ = upload_document(
        sc, project_id, suffix="isolation-doc.txt",
        content=sc.fixture("isolation-content"),
    )

    tenant_projects = find_items(sc.call(
        "tenant lists projects", "list_all_projects", {}, account="tenant"
    ))
    require(not any(str(p.get("id")) == project_id for p in tenant_projects
                    if isinstance(p, dict)),
            "tenant can list another tenant's project")

    tenant_threads = find_items(sc.call(
        "tenant lists threads", "list_all_threads", {}, account="tenant"
    ))
    require(not any(str(t.get("thread_id")) == thread_id for t in tenant_threads
                    if isinstance(t, dict)),
            "tenant can list another tenant's thread")

    sc.expect_error("tenant cannot read primary project", "get_project_by_id", {
        "project_id": project_id,
    }, account="tenant", contains=DENIED)
    sc.expect_error("tenant cannot update primary project", "update_project", {
        "project_id": project_id, "name": "unauthorized",
    }, account="tenant", contains=DENIED)
    sc.expect_error("tenant cannot delete primary project", "delete_project_by_id", {
        "project_id": project_id,
    }, account="tenant", contains=DENIED)
    sc.expect_error("tenant cannot read primary thread", "get_thread_by_id", {
        "thread_id": thread_id,
    }, account="tenant", contains=DENIED)
    sc.expect_error("tenant cannot update primary thread", "update_thread", {
        "thread_id": thread_id, "metadata": {"deerflow_archived": False},
    }, account="tenant", contains=DENIED)
    sc.expect_error("tenant cannot delete primary thread", "delete_thread_by_id", {
        "thread_id": thread_id,
    }, account="tenant", contains=DENIED)
    sc.expect_error("tenant cannot list primary project documents",
                    "list_all_project_documents", {
                        "project_id": project_id,
                    }, account="tenant", contains=DENIED)
    sc.expect_error("tenant cannot upload to primary project",
                    "upload_project_document", {
                        "project_id": project_id,
                        "filename": sc.fixture("unauthorized.txt"),
                        "content": "unauthorized",
                    }, account="tenant", contains=DENIED)

    primary_project = as_dict(sc.call("primary project still readable",
                                      "get_project_by_id", {
                                          "project_id": project_id,
                                      }))
    require(primary_project.get("id") == project_id,
            f"primary project changed after tenant attempts: {primary_project}")
    primary_thread = as_dict(sc.call("primary thread still readable",
                                     "get_thread_by_id", {
                                         "thread_id": thread_id,
                                     }))
    require(primary_thread.get("thread_id") == thread_id,
            f"primary thread changed after tenant attempts: {primary_thread}")
    require(document_id != "", "isolation fixture document id empty")
