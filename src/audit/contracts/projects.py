"""Project lifecycle, archive/restore, threads and thread-files contracts."""

from __future__ import annotations

from ..expect import as_dict, check_keys_subset, find_items, is_iso_datetime, require
from ..harness import Scenario, scenario
from ._helpers import (
    check_aggregate_list,
    check_write_gate,
    create_project,
    create_thread,
    ensure_public_url,
    find_item,
    upload_document,
)

TOOLS = [
    "list_all_projects",
    "get_projects_config",
    "get_project_by_id",
    "create_project",
    "update_project",
    "delete_project_by_id",
    "archive_project",
    "restore_project",
    "list_project_threads",
    "list_project_thread_files",
]


@scenario("projects", "projects_lifecycle", tools=TOOLS)
def projects_lifecycle(sc: Scenario) -> None:
    config = as_dict(sc.call("get projects config", "get_projects_config", {}))
    require("instructions_max_bytes" in config and "trash_retention_days" in config,
            f"get_projects_config missing documented limits: {sorted(config)}")

    initial_projects = sc.call("list projects baseline", "list_all_projects", {})
    require(isinstance(find_items(initial_projects), list), "list_all_projects missing items")

    project_id, created = create_project(
        sc, "projects-main", instructions="Audit project instructions."
    )
    default = as_dict(sc.call("get project default", "get_project_by_id", {
        "project_id": project_id,
    }))
    full = as_dict(sc.call("get project full", "get_project_by_id", {
        "project_id": project_id, "include_all_fields": True,
    }))
    check_keys_subset(default, full, "get_project_by_id")
    require(len(default) < len(full),
            "get_project_by_id include_all_fields=True returned no additional fields")
    ensure_public_url(default.get("url"), "get_project_by_id.url")
    require("instructions" not in default and "created_at" not in default,
            f"default project projection leaked fields: {sorted(default)}")
    require(full.get("instructions") == "Audit project instructions.",
            f"full project missing instructions: {full}")
    for key in ("created_at", "updated_at"):
        value = full.get(key)
        require(is_iso_datetime(value) and str(value).endswith("+00:00"),
                f"project {key} is not ISO 8601 UTC +00:00: {value!r}")
    check_write_gate("create_project response", default, created)

    renamed = sc.fixture("projects-renamed")
    updated = as_dict(sc.call("update project", "update_project", {
        "project_id": project_id,
        "name": renamed,
        "instructions": "Updated audit instructions.",
    }))
    ensure_public_url(updated.get("url"), "update_project.url")
    require(updated.get("name") == renamed, f"update_project name not returned: {updated}")
    check_write_gate("update_project response", default, updated)
    after_update = as_dict(sc.call("get project after update", "get_project_by_id", {
        "project_id": project_id, "include_all_fields": True,
    }))
    require(after_update.get("name") == renamed
            and after_update.get("instructions") == "Updated audit instructions.",
            f"project update not persisted: {after_update}")

    active_list = check_aggregate_list(sc, "list projects gate", "list_all_projects", {
        "status": "active",
    })[0]
    require(bool(find_item(active_list, "id", project_id)),
            "updated project missing from list_all_projects active")

    thread_id, _ = create_thread(sc, project_id=project_id,
                                 suffix="project-thread",
                                 title=sc.fixture("project-thread-title"))
    project_threads_default, project_threads_full = check_aggregate_list(
        sc, "list project threads gate", "list_project_threads", {
            "project_id": project_id,
        }
    )
    thread_item = find_item(project_threads_full, "thread_id", thread_id)
    require(bool(thread_item), "project thread missing from list_project_threads")
    ensure_public_url(thread_item.get("url"), "list_project_threads.url")

    document_id, _ = upload_document(
        sc, project_id, suffix="project-file.txt",
        content=sc.fixture("project-file-content"),
    )
    attached = as_dict(sc.call("attach document for thread files",
                               "attach_project_document_to_thread", {
                                   "project_id": project_id,
                                   "document_id": document_id,
                                   "thread_id": thread_id,
                               }))
    ensure_public_url(attached.get("artifact_url"),
                      "attach_project_document_to_thread.artifact_url")
    files_default, files_full = check_aggregate_list(
        sc, "list project thread files gate", "list_project_thread_files", {
            "project_id": project_id,
        }
    )
    files_data = as_dict(files_full)
    require("next_offset" in files_data and "truncated" in files_data,
            f"list_project_thread_files envelope missing fields: {sorted(files_data)}")
    groups = find_items(files_full)
    require(bool(groups), "list_project_thread_files returned no groups after attach")
    group = next((g for g in groups if isinstance(g, dict)
                  and str(g.get("thread_id")) == thread_id), groups[0])
    require(isinstance(group, dict), "thread file group is not an object")
    ensure_public_url(group.get("url"), "list_project_thread_files.group.url")
    files = group.get("files") or []
    require(bool(files), f"thread file group has no files: {group}")
    for file_item in files:
        if isinstance(file_item, dict):
            ensure_public_url(file_item.get("artifact_url"),
                              "list_project_thread_files.file.artifact_url")

    sc.expect_error("reject project threads limit 0", "list_project_threads", {
        "project_id": project_id, "limit": 0,
    }, contains=("422", "greater than or equal to 1", "limit", "validation"))
    sc.expect_error("reject project threads negative offset", "list_project_threads", {
        "project_id": project_id, "offset": -1,
    }, contains=("422", "greater than or equal to 0", "offset", "validation"))
    sc.expect_error("reject thread files thread_limit 0", "list_project_thread_files", {
        "project_id": project_id, "thread_limit": 0,
    }, contains=("422", "greater than or equal to 1", "thread_limit", "validation"))
    sc.expect_error("reject thread files file_limit 201", "list_project_thread_files", {
        "project_id": project_id, "file_limit": 201,
    }, contains=("422", "less than or equal to 200", "file_limit", "validation"))
    sc.expect_error("reject thread files negative offset", "list_project_thread_files", {
        "project_id": project_id, "offset": -1,
    }, contains=("422", "greater than or equal to 0", "offset", "validation"))

    archived = as_dict(sc.call("archive project", "archive_project", {
        "project_id": project_id,
    }))
    require(archived.get("status") == "archived", f"archive_project status: {archived}")
    ensure_public_url(archived.get("url"), "archive_project.url")
    check_write_gate("archive_project response", default, archived)
    archived_get = as_dict(sc.call("get archived project", "get_project_by_id", {
        "project_id": project_id,
    }))
    require(archived_get.get("status") == "archived",
            f"archived project not reflected: {archived_get}")
    archived_list = sc.call("list archived projects", "list_all_projects", {
        "status": "archived",
    })
    require(bool(find_item(archived_list, "id", project_id)),
            "archived project missing from list_all_projects archived")

    restored = as_dict(sc.call("restore project", "restore_project", {
        "project_id": project_id,
    }))
    require(restored.get("status") == "active", f"restore_project status: {restored}")
    ensure_public_url(restored.get("url"), "restore_project.url")
    check_write_gate("restore_project response", default, restored)
    restored_get = as_dict(sc.call("get restored project", "get_project_by_id", {
        "project_id": project_id,
    }))
    require(restored_get.get("status") == "active",
            f"restored project not reflected: {restored_get}")

    sc.call("delete project document fixture", "delete_project_document_by_id", {
        "project_id": project_id, "document_id": document_id,
    })
    sc.call("purge project document fixture", "purge_trash_document", {
        "document_id": document_id,
    })
    sc.call("delete project thread fixture", "delete_thread_by_id", {
        "thread_id": thread_id,
    })
    deleted = as_dict(sc.call("delete project", "delete_project_by_id", {
        "project_id": project_id,
    }))
    require(deleted.get("deleted") is True, f"delete_project_by_id unexpected: {deleted}")
    sc.expect_error("repeat delete project fails", "delete_project_by_id", {
        "project_id": project_id,
    }, contains=("404", "not found"))
    sc.expect_error("deleted project get fails", "get_project_by_id", {
        "project_id": project_id,
    }, contains=("404", "not found"))
    after_delete = sc.call("list projects after delete", "list_all_projects", {
        "status": "all",
    })
    require(not find_item(after_delete, "id", project_id),
            "deleted project still returned by list_all_projects")
