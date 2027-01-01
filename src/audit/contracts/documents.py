"""Project document shelf, attach/promote, and trash lifecycle contracts."""

from __future__ import annotations

from ..expect import (
    aggregate_flag,
    as_dict,
    check_keys_subset,
    find_items,
    is_iso_datetime,
    require,
)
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
    "list_all_project_documents",
    "upload_project_document",
    "promote_thread_file_to_shelf",
    "attach_project_document_to_thread",
    "get_project_document_content",
    "delete_project_document_by_id",
    "list_all_trash_documents",
    "restore_trash_document",
    "purge_trash_document",
    "empty_trash",
]


@scenario("documents", "documents_trash_lifecycle", tools=TOOLS)
def documents_trash_lifecycle(sc: Scenario) -> None:
    project_id, _ = create_project(sc, "documents-project")
    thread_id, _ = create_thread(sc, project_id=project_id,
                                 suffix="documents-thread",
                                 title=sc.fixture("documents-thread-title"))

    doc1_id, upload1 = upload_document(
        sc, project_id, suffix="shelf-1.txt",
        content=sc.fixture("shelf-content-1"),
    )
    document = upload1.get("document") or {}
    require(upload1.get("deduplicated") is False,
            f"first upload unexpectedly deduplicated: {upload1}")
    ensure_public_url(document.get("url"), "upload_project_document.document.url")

    docs_default, docs_full = check_aggregate_list(
        sc, "list project documents gate", "list_all_project_documents", {
            "project_id": project_id,
        }
    )
    docs_default_data = as_dict(docs_default)
    for key in ("total", "limit", "offset"):
        require(key in docs_default_data,
                f"list_all_project_documents missing envelope field {key}")
    default_item = find_item(docs_default, "id", doc1_id)
    require(bool(default_item), "uploaded document missing from list_all_project_documents")
    full_item = find_item(docs_full, "id", doc1_id)
    require(bool(full_item), "uploaded document missing from full list")
    check_keys_subset(default_item, full_item, "list_all_project_documents")
    require("sha256" not in default_item and "created_at" not in default_item,
            f"default document projection leaked fields: {sorted(default_item)}")
    for key in ("created_at", "updated_at"):
        value = full_item.get(key)
        if value is not None:
            require(is_iso_datetime(value) and str(value).endswith("+00:00"),
                    f"document {key} is not ISO 8601 UTC +00:00: {value!r}")
    check_write_gate("upload_project_document response", default_item, document)

    dup_call = sc.call("upload duplicate document", "upload_project_document", {
        "project_id": project_id,
        "filename": sc.fixture("shelf-1.txt"),
        "content": sc.fixture("shelf-content-1"),
    })
    dup_data = as_dict(dup_call)
    require(dup_data.get("deduplicated") is True,
            f"identical upload was not deduplicated: {dup_data}")
    require(str((dup_data.get("document") or {}).get("id")) == doc1_id,
            f"deduplicated upload returned wrong document: {dup_data}")

    content = as_dict(sc.call("get project document content",
                              "get_project_document_content", {
                                  "project_id": project_id,
                                  "document_id": doc1_id,
                              }))
    require(content.get("content") == sc.fixture("shelf-content-1"),
            f"document content mismatch: {content}")
    download = as_dict(sc.call("get project document content download",
                               "get_project_document_content", {
                                   "project_id": project_id,
                                   "document_id": doc1_id,
                                   "download": True,
                               }))
    require(bool(download.get("content")) and download.get("encoding") in ("text", "base64"),
            f"download content response unexpected: {download}")

    attached = as_dict(sc.call("attach document to thread",
                               "attach_project_document_to_thread", {
                                   "project_id": project_id,
                                   "document_id": doc1_id,
                                   "thread_id": thread_id,
                               }))
    require(bool(attached.get("filename")), f"attach response missing filename: {attached}")
    ensure_public_url(attached.get("artifact_url"),
                      "attach_project_document_to_thread.artifact_url")

    promoted_call = sc.call("promote thread file to shelf",
                            "promote_thread_file_to_shelf", {
                                "project_id": project_id,
                                "thread_id": thread_id,
                                "kind": "upload",
                                "name": attached.get("filename"),
                            })
    promoted = as_dict(promoted_call)
    promoted_doc = promoted.get("document") or {}
    require(bool(promoted_doc.get("id")),
            f"promote_thread_file_to_shelf returned no document: {promoted}")
    require(promoted.get("deduplicated") is True
            and str(promoted_doc.get("id")) == doc1_id,
            f"promote of identical attached file should deduplicate: {promoted}")

    doc2_id, _ = upload_document(
        sc, project_id, suffix="shelf-2.txt",
        content=sc.fixture("shelf-content-2"),
    )
    sc.call("delete document to trash", "delete_project_document_by_id", {
        "project_id": project_id,
        "document_id": doc2_id,
    })
    sc.expect_error("deleted document content fails", "get_project_document_content", {
        "project_id": project_id, "document_id": doc2_id,
    }, contains=("404", "not found", "422"))
    sc.expect_error("repeat document delete fails", "delete_project_document_by_id", {
        "project_id": project_id, "document_id": doc2_id,
    }, contains=("404", "not found"))
    active_docs = sc.call("list documents excludes trashed", "list_all_project_documents", {
        "project_id": project_id,
    })
    require(not find_item(active_docs, "id", doc2_id),
            "trashed document still listed as active")

    trash_default, trash_full = check_aggregate_list(
        sc, "list trash documents gate", "list_all_trash_documents", {"limit": 1000}
    )
    trash_data = as_dict(trash_default)
    for key in ("total", "limit", "offset"):
        require(key in trash_data, f"list_all_trash_documents missing envelope field {key}")
    trash_item_default = find_item(trash_default, "id", doc2_id)
    trash_item_full = find_item(trash_full, "id", doc2_id)
    require(bool(trash_item_default) and bool(trash_item_full),
            "trashed document missing from list_all_trash_documents")
    check_keys_subset(trash_item_default, trash_item_full, "list_all_trash_documents")
    ensure_public_url(trash_item_default.get("url"), "list_all_trash_documents.url")
    require("trashed_at" not in trash_item_default and "sha256" not in trash_item_default,
            f"default trash projection leaked fields: {sorted(trash_item_default)}")
    if aggregate_flag():
        require(is_iso_datetime(trash_item_full.get("trashed_at")),
                f"trashed_at is not ISO 8601: {trash_item_full.get('trashed_at')!r}")
    else:
        require("trashed_at" not in trash_item_full,
                f"ALLOW_ALL_AGGREGATE=false leaked trash full fields: {sorted(trash_item_full)}")

    sc.expect_error("reject trash limit 0", "list_all_trash_documents", {
        "limit": 0,
    }, contains=("422", "greater than or equal to 1", "limit", "validation"))
    sc.expect_error("reject document limit 0", "list_all_project_documents", {
        "project_id": project_id, "limit": 0,
    }, contains=("422", "greater than or equal to 1", "limit", "validation"))
    sc.expect_error("reject document negative offset", "list_all_project_documents", {
        "project_id": project_id, "offset": -1,
    }, contains=("422", "greater than or equal to 0", "offset", "validation"))

    restored = as_dict(sc.call("restore trashed document", "restore_trash_document", {
        "document_id": doc2_id, "project_id": project_id,
    }))
    require(restored.get("outcome") in ("restored", "merged"),
            f"restore_trash_document unexpected outcome: {restored}")
    restored_doc = restored.get("document") or {}
    require(str(restored_doc.get("id") or "") == doc2_id,
            f"restore returned wrong document: {restored}")
    ensure_public_url(restored_doc.get("url"), "restore_trash_document.document.url")
    restored_list = sc.call("list documents includes restored", "list_all_project_documents", {
        "project_id": project_id,
    })
    require(bool(find_item(restored_list, "id", doc2_id)),
            "restored document missing from list_all_project_documents")

    sc.call("delete restored document", "delete_project_document_by_id", {
        "project_id": project_id, "document_id": doc2_id,
    })
    purged = as_dict(sc.call("purge trashed document", "purge_trash_document", {
        "document_id": doc2_id,
    }))
    require(purged.get("purged") is True, f"purge_trash_document unexpected: {purged}")
    sc.expect_error("repeat purge fails", "purge_trash_document", {
        "document_id": doc2_id,
    }, contains=("404", "not found"))
    trash_after_purge = sc.call("list trash after purge", "list_all_trash_documents", {
        "limit": 1000,
    })
    require(not find_item(trash_after_purge, "id", doc2_id),
            "purged document still in trash list")

    doc3_id, _ = upload_document(
        sc, project_id, suffix="shelf-3.txt",
        content=sc.fixture("shelf-content-3"),
    )
    sc.call("delete document for empty trash", "delete_project_document_by_id", {
        "project_id": project_id, "document_id": doc3_id,
    })
    before_empty = sc.call("list trash before empty", "list_all_trash_documents", {
        "limit": 1000,
    })
    foreign = [
        item for item in find_items(before_empty)
        if isinstance(item, dict)
        and not str(item.get("name") or "").startswith(sc.prefix)
    ]
    if foreign:
        sc.skip("empty_trash skipped to protect foreign trash rows", "empty_trash",
                f"found {len(foreign)} non-audit trash document(s); refusing to purge pre-existing data")
    else:
        empty = as_dict(sc.call("empty trash", "empty_trash", {}))
        require(int(empty.get("purged", 0)) >= 1,
                f"empty_trash did not purge fixture document: {empty}")
        empty_again = as_dict(sc.call("empty trash repeat", "empty_trash", {}))
        require(int(empty_again.get("purged", 0)) == 0,
                f"repeat empty_trash should purge 0: {empty_again}")
        trash_empty = sc.call("list trash after empty", "list_all_trash_documents", {
            "limit": 1000,
        })
        require(not find_items(trash_empty),
                f"trash still contains documents after empty_trash: {find_items(trash_empty)}")
