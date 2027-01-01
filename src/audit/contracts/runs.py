"""Run creation, pagination cursor, projections, messages, events and errors."""

from __future__ import annotations

import time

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
    create_thread,
    ensure_public_url,
    find_item,
)

TOOLS = [
    "list_all_runs",
    "list_runs_page",
    "get_run_by_id",
    "create_run",
    "cancel_run",
    "list_run_messages",
    "list_run_messages_by_run_id",
    "list_run_events",
    "get_run_workspace_changes",
    "get_run_feedback",
    "prepare_regenerate_run",
    "prepare_edit_regenerate_run",
]


def _wait_run_terminal(sc: Scenario, thread_id: str, run_id: str,
                       timeout: float = 15.0) -> str:
    deadline = time.time() + timeout
    status = ""
    while time.time() < deadline:
        call = sc.run.client.call("get_run_by_id", {
            "thread_id": thread_id, "run_id": run_id,
        })
        sc.run.tools_called.add("get_run_by_id")
        if not call.is_error:
            status = str((call.data or {}).get("status") or "")
            if status in ("success", "error", "cancelled", "interrupted", "failed"):
                return status
        time.sleep(0.3)
    return status


def _check_run_events_gate(sc: Scenario, thread_id: str, run_id: str) -> None:
    flag = aggregate_flag()
    default_call = sc.call("list run events gate default", "list_run_events", {
        "thread_id": thread_id, "run_id": run_id,
    })
    full_call = sc.call("list run events gate full", "list_run_events", {
        "thread_id": thread_id, "run_id": run_id,
        "include_all_fields": True,
    })
    default_items = [i for i in find_items(default_call) if isinstance(i, dict)]
    full_items = [i for i in find_items(full_call) if isinstance(i, dict)]
    require(bool(default_items) and bool(full_items),
            "list_run_events returned no events for projection gate")
    default_map = {str(item.get("seq", index)): item
                   for index, item in enumerate(default_items)}
    full_map = {str(item.get("seq", index)): item
                for index, item in enumerate(full_items)}
    common = [key for key in default_map if key in full_map]
    require(bool(common), "list_run_events calls had no common event seq")
    common_fields = {"seq", "event_type", "category"}
    expanded = False
    for key in common:
        default_item = default_map[key]
        full_item = full_map[key]
        default_keys = set(default_item)
        full_keys = set(full_item)
        require(default_keys <= full_keys,
                f"list_run_events full item missing default keys: {sorted(default_keys - full_keys)}")
        if flag:
            if full_keys - default_keys:
                expanded = True
        else:
            require(default_keys <= common_fields and full_keys <= common_fields,
                    f"ALLOW_ALL_AGGREGATE=false list_run_events leaked fields: "
                    f"default={sorted(default_keys - common_fields)} full={sorted(full_keys - common_fields)}")
            require(default_keys == full_keys,
                    f"ALLOW_ALL_AGGREGATE=false list_run_events full call changed keys: "
                    f"{sorted(full_keys - default_keys)}")
    if flag and full_items:
        require(expanded,
                "list_run_events full call did not expand any event fields")


@scenario("runs", "runs_lifecycle", tools=TOOLS)
def runs_lifecycle(sc: Scenario) -> None:
    thread_id, _ = create_thread(sc, suffix="runs-thread",
                                 title=sc.fixture("runs-thread-title"))
    input_payload = {
        "messages": [{"role": "user", "content": f"Audit prompt {sc.run.run_id}"}],
    }
    run1_call = sc.call("create run 1", "create_run", {
        "thread_id": thread_id, "input": input_payload,
        "recursion_limit": 50,
    })
    run1 = as_dict(run1_call)
    run1_id = str(run1.get("run_id") or "")
    require(bool(run1_id), f"create_run returned no run_id: {run1}")
    sc.own(run1_id)
    require(run1.get("thread_id") == thread_id,
            f"create_run returned wrong thread_id: {run1}")
    ensure_public_url(run1.get("thread_url"), "create_run.thread_url")
    first_cancel = as_dict(sc.call("cancel run 1 before second create", "cancel_run", {
        "thread_id": thread_id, "run_id": run1_id,
        "action": "interrupt", "wait": True,
    }))
    require(first_cancel.get("cancelled") is True,
            f"cancel_run before second create unexpected: {first_cancel}")
    _wait_run_terminal(sc, thread_id, run1_id)
    run2_call = sc.call("create run 2", "create_run", {
        "thread_id": thread_id, "input": input_payload,
        "recursion_limit": 50,
    })
    run2 = as_dict(run2_call)
    run2_id = str(run2.get("run_id") or "")
    require(bool(run2_id) and run2_id != run1_id,
            f"second create_run returned invalid id: {run2}")
    sc.own(run2_id)

    run_default = as_dict(sc.call("get run default", "get_run_by_id", {
        "thread_id": thread_id, "run_id": run1_id,
    }))
    run_full = as_dict(sc.call("get run full", "get_run_by_id", {
        "thread_id": thread_id, "run_id": run1_id, "include_all_fields": True,
    }))
    check_keys_subset(run_default, run_full, "get_run_by_id")
    require(len(run_default) < len(run_full),
            "get_run_by_id include_all_fields=True returned no additional fields")
    require("kwargs" not in run_default and "metadata" not in run_default,
            f"default run projection leaked fields: {sorted(run_default)}")
    for key in ("created_at", "updated_at"):
        value = run_full.get(key)
        if value is not None:
            require(is_iso_datetime(value) and str(value).endswith("+00:00"),
                    f"run {key} is not ISO 8601 UTC +00:00: {value!r}")
    check_write_gate("create_run response", run_default, run1)

    runs_list = check_aggregate_list(sc, "list runs gate", "list_all_runs", {
        "thread_id": thread_id,
    })[1]
    require(bool(find_item(runs_list, "run_id", run1_id))
            and bool(find_item(runs_list, "run_id", run2_id)),
            "created runs missing from list_all_runs")

    page1 = sc.call("list runs page 1", "list_runs_page", {
        "thread_id": thread_id, "limit": 1,
    })
    page1_data = as_dict(page1)
    page1_items = find_items(page1)
    require(bool(page1_items), f"list_runs_page page 1 empty: {page1_data}")
    require(page1_data.get("has_more") is True,
            f"list_runs_page page 1 expected has_more=true: {page1_data}")
    cursor_ts = page1_data.get("next_before_created_at")
    cursor_run = page1_data.get("next_before_run_id")
    require(is_iso_datetime(cursor_ts) and str(cursor_ts).endswith("+00:00"),
            f"list_runs_page cursor is not ISO 8601 +00:00: {cursor_ts!r}")
    require(bool(cursor_run), f"list_runs_page missing next cursor run id: {page1_data}")
    page2 = sc.call("list runs page 2", "list_runs_page", {
        "thread_id": thread_id,
        "limit": 1,
        "before_created_at": cursor_ts,
        "before_run_id": cursor_run,
    })
    page2_items = find_items(page2)
    require(len(page2_items) == 1,
            f"list_runs_page cursor page expected 1 item, got {len(page2_items)}")
    first_page_ids = {str(item.get("run_id")) for item in page1_items if isinstance(item, dict)}
    second_page_ids = {str(item.get("run_id")) for item in page2_items if isinstance(item, dict)}
    require(not (first_page_ids & second_page_ids),
            f"list_runs_page cursor returned overlapping runs: {first_page_ids & second_page_ids}")
    check_aggregate_list(sc, "list runs page gate", "list_runs_page", {
        "thread_id": thread_id, "limit": 5,
    })

    sc.call("list runs page accepts offset timezone", "list_runs_page", {
        "thread_id": thread_id,
        "limit": 5,
        "before_created_at": "2026-06-22T15:00:00-04:00",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    })
    sc.call("list runs page accepts Z timezone", "list_runs_page", {
        "thread_id": thread_id,
        "limit": 5,
        "before_created_at": "2026-06-22T15:00:00Z",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    })
    sc.expect_error("reject naive runs page datetime", "list_runs_page", {
        "thread_id": thread_id,
        "before_created_at": "2026-06-22T15:00:00",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    }, contains=("Invalid datetime", "Timezone offset is required", "ISO 8601", "422"))
    sc.expect_error("reject space runs page datetime", "list_runs_page", {
        "thread_id": thread_id,
        "before_created_at": "2026-06-22 15:00:00",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    }, contains=("Invalid datetime", "Timezone offset is required", "ISO 8601", "422"))
    sc.expect_error("reject epoch runs page datetime", "list_runs_page", {
        "thread_id": thread_id,
        "before_created_at": "1782145200",
        "before_run_id": f"audit-cursor-{sc.run.run_id}",
    }, contains=("Invalid datetime", "Timezone offset is required", "ISO 8601", "422"))
    sc.expect_error("reject runs page limit 0", "list_runs_page", {
        "thread_id": thread_id, "limit": 0,
    }, contains=("422", "greater than or equal to 1", "limit", "validation"))

    cancelled_again = as_dict(sc.call("cancel run 1 repeat", "cancel_run", {
        "thread_id": thread_id, "run_id": run1_id, "action": "interrupt",
    }))
    require(cancelled_again.get("cancelled") is True,
            f"repeat cancel_run should succeed: {cancelled_again}")
    ensure_public_url(cancelled_again.get("thread_url"), "cancel_run.thread_url")
    cancelled2 = as_dict(sc.call("cancel run 2", "cancel_run", {
        "thread_id": thread_id, "run_id": run2_id,
        "action": "rollback", "wait": True,
    }))
    require(cancelled2.get("cancelled") is True,
            f"cancel_run run2 unexpected: {cancelled2}")
    _wait_run_terminal(sc, thread_id, run1_id)
    _wait_run_terminal(sc, thread_id, run2_id)

    messages = check_aggregate_list(sc, "list run messages gate", "list_run_messages", {
        "thread_id": thread_id, "run_id": run1_id,
    })[0]
    require("has_more" in as_dict(messages),
            f"list_run_messages missing has_more: {messages.data}")
    sc.expect_error("reject run messages limit 0", "list_run_messages", {
        "thread_id": thread_id, "run_id": run1_id, "limit": 0,
    }, contains=("422", "greater than or equal to 1", "limit", "validation"))

    by_run = check_aggregate_list(sc, "list run messages by run id gate",
                                  "list_run_messages_by_run_id", {
                                      "run_id": run1_id,
                                  })[0]
    require("has_more" in as_dict(by_run),
            f"list_run_messages_by_run_id missing has_more: {by_run.data}")
    sc.expect_error("missing run messages by run id fails",
                    "list_run_messages_by_run_id", {
                        "run_id": f"missing-run-{sc.run.run_id}",
                    }, contains=("404", "not found"))

    _check_run_events_gate(sc, thread_id, run1_id)
    sc.expect_error("reject run events limit 0", "list_run_events", {
        "thread_id": thread_id, "run_id": run1_id, "limit": 0,
    }, contains=("422", "greater than or equal to 1", "limit", "validation"))

    workspace = as_dict(sc.call("get run workspace changes",
                                "get_run_workspace_changes", {
                                    "thread_id": thread_id, "run_id": run1_id,
                                }))
    require("available" in workspace,
            f"get_run_workspace_changes missing available: {workspace}")
    missing_workspace = as_dict(sc.call("get missing run workspace changes",
                                        "get_run_workspace_changes", {
                                            "thread_id": thread_id,
                                            "run_id": f"missing-run-{sc.run.run_id}",
                                        }))
    require(missing_workspace.get("available") is False,
            f"missing run workspace expected available false: {missing_workspace}")

    check_aggregate_list(sc, "get run feedback gate", "get_run_feedback", {
        "run_id": run1_id,
    })
    sc.expect_error("missing run feedback fails", "get_run_feedback", {
        "run_id": f"missing-run-{sc.run.run_id}",
    }, contains=("404", "not found"))

    missing_run = f"missing-run-{sc.run.run_id}"
    missing_thread = f"missing-thread-{sc.run.run_id}"
    sc.allow(missing_run, missing_thread)
    sc.expect_error("get missing run fails", "get_run_by_id", {
        "thread_id": thread_id, "run_id": missing_run,
    }, contains=("404", "not found"))
    sc.expect_error("create run missing thread fails", "create_run", {
        "thread_id": missing_thread,
        "input": input_payload,
        "recursion_limit": 50,
    }, contains=("404", "not found"))
    sc.expect_error("cancel missing run fails", "cancel_run", {
        "thread_id": thread_id, "run_id": missing_run,
    }, contains=("404", "not found"))
    sc.expect_error("prepare regenerate missing message fails",
                    "prepare_regenerate_run", {
                        "thread_id": thread_id,
                        "message_id": f"missing-message-{sc.run.run_id}",
                    }, contains=("404", "not found", "regenerate", "turn"))
    sc.expect_error("prepare edit regenerate missing message fails",
                    "prepare_edit_regenerate_run", {
                        "thread_id": thread_id,
                        "human_message_id": f"missing-message-{sc.run.run_id}",
                        "replacement_text": "replacement",
                    }, contains=("Only the latest completed user turn can be edited",
                                 "404", "not found", "400"))
    sc.skip("run assistant-turn success paths require a live model", "",
            "prepare_regenerate_run, prepare_edit_regenerate_run and feedback/message "
            "success with real assistant turns require a live LLM; error and empty paths are verified.")
