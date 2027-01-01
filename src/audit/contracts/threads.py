"""Thread CRUD, state, goal, history, move, branch and projection checks."""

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
    normalize_thread_item,
)

TOOLS = [
    "list_all_threads",
    "get_thread_by_id",
    "create_thread",
    "update_thread",
    "delete_thread_by_id",
    "get_thread_state",
    "update_thread_state",
    "get_thread_history",
    "branch_thread",
    "get_thread_goal",
    "set_thread_goal",
    "clear_thread_goal",
    "move_thread",
]


@scenario("threads", "threads_lifecycle", tools=TOOLS)
def threads_lifecycle(sc: Scenario) -> None:
    project_id, _ = create_project(sc, "threads-project")

    thread_id, created = create_thread(sc, suffix="thread-1",
                                       title=sc.fixture("thread-title-1"))
    default = as_dict(sc.call("get thread default", "get_thread_by_id", {
        "thread_id": thread_id,
    }))
    full = as_dict(sc.call("get thread full", "get_thread_by_id", {
        "thread_id": thread_id, "include_all_fields": True,
    }))
    require(len(default) < len(full),
            "get_thread_by_id include_all_fields=True returned no additional fields")
    for key in ("values", "metadata"):
        require(key in full, f"full thread response missing {key}: {sorted(full)}")
    ensure_public_url(default.get("url"), "get_thread_by_id.url")
    require("metadata" not in default and "values" not in default,
            f"default thread projection leaked full fields: {sorted(default)}")
    for key in ("created_at", "updated_at"):
        value = full.get(key)
        require(is_iso_datetime(value) and str(value).endswith("+00:00"),
                f"thread {key} is not ISO 8601 UTC +00:00: {value!r}")
    check_write_gate("create_thread response", default, created)

    updated = as_dict(sc.call("update thread metadata", "update_thread", {
        "thread_id": thread_id,
        "metadata": {"deerflow_archived": False, "audit_marker": sc.run.run_id},
    }))
    ensure_public_url(updated.get("url"), "update_thread.url")
    check_write_gate("update_thread response", default, updated)
    updated_full = as_dict(sc.call("get thread after metadata update",
                                   "get_thread_by_id", {
                                       "thread_id": thread_id,
                                       "include_all_fields": True,
                                   }))
    metadata = updated_full.get("metadata") or {}
    require(metadata.get("deerflow_archived") is False,
            f"metadata deerflow_archived not persisted: {metadata}")
    require(metadata.get("audit_marker") == sc.run.run_id,
            f"metadata custom key not persisted: {metadata}")

    title = sc.fixture("thread-title-updated")
    state_written = as_dict(sc.call("update thread state", "update_thread_state", {
        "thread_id": thread_id,
        "values": {"title": title},
    }))
    require((state_written.get("values") or {}).get("title") == title,
            f"update_thread_state did not persist title: {state_written}")
    state_default = as_dict(sc.call("get thread state default", "get_thread_state", {
        "thread_id": thread_id,
    }))
    state_full = as_dict(sc.call("get thread state full", "get_thread_state", {
        "thread_id": thread_id, "include_all_fields": True,
    }))
    check_keys_subset(state_default, state_full, "get_thread_state")
    require(set((state_default.get("values") or {}).keys()) <= {"title"},
            f"default thread state leaked state channels: {state_default.get('values')}")
    require((state_full.get("values") or {}).get("title") == title,
            "full thread state missing persisted title")

    check_aggregate_list(sc, "thread history", "get_thread_history", {
        "thread_id": thread_id, "limit": 5,
    })

    objective = sc.fixture("goal")
    goal_set = as_dict(sc.call("set thread goal", "set_thread_goal", {
        "thread_id": thread_id, "objective": objective, "max_continuations": 1,
    }))
    require((goal_set.get("goal") or {}).get("objective") == objective,
            f"set_thread_goal did not persist objective: {goal_set}")
    goal_default = as_dict(sc.call("get thread goal default", "get_thread_goal", {
        "thread_id": thread_id,
    }))
    goal_full = as_dict(sc.call("get thread goal full", "get_thread_goal", {
        "thread_id": thread_id, "include_all_fields": True,
    }))
    check_keys_subset(goal_default, goal_full, "get_thread_goal")
    require((goal_full.get("goal") or {}).get("objective") == objective,
            f"get_thread_goal missing objective: {goal_full}")
    cleared = as_dict(sc.call("clear thread goal", "clear_thread_goal", {
        "thread_id": thread_id,
    }))
    require(cleared.get("goal") is None, f"clear_thread_goal did not clear: {cleared}")
    cleared_again = as_dict(sc.call("clear thread goal repeat", "clear_thread_goal", {
        "thread_id": thread_id,
    }))
    require(cleared_again.get("goal") is None,
            f"repeat clear_thread_goal should succeed/no-op: {cleared_again}")

    search = sc.call("list threads search", "list_all_threads", {"query": title})
    require(bool(find_item(search, "thread_id", thread_id)),
            "updated thread title missing from list_all_threads search")
    check_aggregate_list(sc, "list threads gate", "list_all_threads", {"query": title},
                         item_normalizer=normalize_thread_item)

    sc.expect_error("reject threads limit 0", "list_all_threads", {
        "limit": 0,
    }, contains=("422", "greater than or equal to 1", "limit", "validation"))
    sc.expect_error("reject threads negative offset", "list_all_threads", {
        "offset": -1,
    }, contains=("422", "greater than or equal to 0", "offset", "validation"))

    second_id, _ = create_thread(sc, suffix="thread-2",
                                 title=sc.fixture("thread-title-2"))
    page_one = sc.call("list threads limit 1", "list_all_threads", {
        "limit": 1, "offset": 0,
    })
    require(len(find_items(page_one)) <= 1, "list_all_threads limit=1 returned >1 item")
    page_two = sc.call("list threads offset 1", "list_all_threads", {
        "limit": 1, "offset": 1,
    })
    require(len(find_items(page_two)) <= 1, "list_all_threads offset=1 returned >1 item")

    moved_out = as_dict(sc.call("move thread out", "move_thread", {
        "thread_id": thread_id, "project_id": "",
    }))
    ensure_public_url(moved_out.get("url"), "move_thread.url")
    after_out = as_dict(sc.call("get thread after move out", "get_thread_by_id", {
        "thread_id": thread_id,
    }))
    require(after_out.get("project_id") == "",
            f"move_thread out left project_id={after_out.get('project_id')!r}")

    sc.call("move thread in", "move_thread", {
        "thread_id": thread_id, "project_id": project_id,
    })
    after_in = as_dict(sc.call("get thread after move in", "get_thread_by_id", {
        "thread_id": thread_id,
    }))
    require(after_in.get("project_id") == project_id,
            f"move_thread in did not set project_id: {after_in}")
    project_threads = sc.call("list project threads", "list_project_threads", {
        "project_id": project_id,
    })
    require(bool(find_item(project_threads, "thread_id", thread_id)),
            "moved thread missing from list_project_threads")
    project_search = sc.call("list threads by project", "list_all_threads", {
        "project_id": project_id,
    })
    require(bool(find_item(project_search, "thread_id", thread_id)),
            "moved thread missing from list_all_threads project filter")

    missing_message = f"missing-message-{sc.run.run_id}"
    sc.allow(missing_message)
    sc.expect_error("branch missing message", "branch_thread", {
        "thread_id": thread_id, "message_id": missing_message,
    }, contains=("not found", "branched", "turn", "404", "400"))

    deleted = as_dict(sc.call("delete thread", "delete_thread_by_id", {
        "thread_id": thread_id,
    }))
    require(deleted.get("deleted") is True, f"delete_thread_by_id unexpected: {deleted}")
    sc.expect_error("repeat delete thread fails", "delete_thread_by_id", {
        "thread_id": thread_id,
    }, contains=("404", "not found"))
    sc.expect_error("deleted thread get fails", "get_thread_by_id", {
        "thread_id": thread_id,
    }, contains=("404", "not found"))
    after_delete = sc.call("list threads search excludes deleted", "list_all_threads", {
        "query": title,
    })
    require(not find_item(after_delete, "thread_id", thread_id),
            "deleted thread still returned by list_all_threads search")
    require(second_id != thread_id, "fixture thread ids not distinct")
    sc.skip("thread branch success path requires a live model", "",
            "branch_thread success requires a completed assistant turn produced by a live LLM; error behavior is verified.")
