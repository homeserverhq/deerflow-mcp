"""
End-to-end test harness for DeerFlow MCP Server.

Flat unconditional execution — zero conditional branching at the orchestration
level, zero exception handling around tests, zero references to skipping.
Connects via Streamable HTTP (JSON-RPC POST), tests all tools without invoking
any LLM, and prints a Markdown report to stdout.

LLM-free by design: agent runs are never started. Success paths that require a
real completed run (create_run success, cancel_run on a live run, run output
reads, regenerate/branch success) are verified manually after the fact and are
listed in the report footer.
"""

import asyncio
import json
import os
import sys
import time
import uuid
from typing import Any, Optional

import httpx
from toon_mcp import toon_to_json

MCP_SERVER_PORT = os.environ.get("MCP_SERVER_PORT", "9724")
MCP_HOST = os.environ.get("MCP_HOST", "localhost")
MCP_URL = os.environ.get("MCP_URL", f"http://{MCP_HOST}:{MCP_SERVER_PORT}/mcp")
API_KEY = os.environ.get("API_KEY", "")
DEERFLOW_BASE_URL = os.environ.get("DEERFLOW_BASE_URL", "")
DEERFLOW_PUBLIC_URL = os.environ.get("DEERFLOW_PUBLIC_URL", "")
PUBLIC_URL = (DEERFLOW_PUBLIC_URL or DEERFLOW_BASE_URL).rstrip("/")

# MCP_HEADERS contains ONLY the Authorization header.
# Content-Type and Accept are added inside MCPSession.__init__ to base_headers.
MCP_HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
}

rid = uuid.uuid4().hex[:8]

results: list[dict[str, Any]] = []
store: dict[str, Any] = {}

ITERATION_HISTORY = [
    (1, 60, 5, "Initial run"),
    (2, 64, 0, "Fixed move_thread checks to read full metadata under ALLOW_ALL_AGGREGATE=true; removed duplicate delete after promote dedup hit; adjusted trash assertions"),
    (3, 69, 0, "Tightened assertions: exact 409 error expectations, fresh GET checks after move, promote dedup assertion, distinct second document for multi-row empty_trash"),
]


class MCPSession:
    """MCP Streamable HTTP client using JSON-RPC over HTTP POST (async, adaptive)."""

    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.base_headers = {
            **headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.session_headers = dict(self.base_headers)
        self.client = httpx.AsyncClient(timeout=180.0)
        self._request_id = 0
        self._session_id: str | None = None

    async def __aenter__(self):
        await self._initialize()
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    @staticmethod
    def _parse_sse(body: str) -> list[dict]:
        """Parse a text/event-stream body into a list of JSON event payloads."""
        messages: list[dict] = []
        data_buf: list[str] = []
        for line in body.splitlines():
            if line.startswith("data: "):
                data_buf.append(line[6:])
            elif line.startswith("data:"):
                data_buf.append(line[5:])
            elif line == "" and data_buf:
                try:
                    messages.append(json.loads("".join(data_buf)))
                except json.JSONDecodeError:
                    pass
                data_buf = []
        if data_buf:
            try:
                messages.append(json.loads("".join(data_buf)))
            except json.JSONDecodeError:
                pass
        return messages

    def _capture_session(self, response: httpx.Response) -> None:
        sid = response.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
            self.session_headers = {**self.base_headers, "mcp-session-id": sid}

    async def _send_notification(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(self.url, headers=self.session_headers, json=payload)
        self._capture_session(response)
        if response.status_code not in (200, 202):
            response.raise_for_status()

    async def _send(self, method: str, params: dict | None = None) -> dict:
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method}
        if params:
            payload["params"] = params
        response = await self.client.post(self.url, headers=self.session_headers, json=payload)
        self._capture_session(response)
        if response.status_code == 202:
            return {}
        response.raise_for_status()

        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            messages = self._parse_sse(response.text)
            data = messages[0] if messages else {}
        else:
            data = response.json()

        if isinstance(data, list):
            data = data[0]
        if isinstance(data, dict) and "error" in data:
            raise Exception(f"JSON-RPC error: {data['error']}")
        return data.get("result", {})

    async def _initialize(self) -> dict:
        result = await self._send("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {
                "name": "deerflow-test-runner",
                "version": "1.0",
            },
        })
        await self._send_notification("notifications/initialized")
        return result

    async def list_tools(self) -> list[dict]:
        result = await self._send("tools/list")
        return result.get("tools", result)

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        params = {"name": name}
        if arguments:
            params["arguments"] = arguments
        return await self._send("tools/call", params)


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def is_error(result: dict[str, Any]) -> Optional[str]:
    """Check if an MCP tool response contains an error. Returns error string or None."""
    if "error" in result:
        err = result["error"]
        return err.get("message", str(err)) if isinstance(err, dict) else str(err)
    if result.get("isError"):
        content = result.get("content", [])
        for c in content:
            if c.get("type") == "text":
                txt = c["text"]
                if txt.startswith("Error calling tool"):
                    return txt.split(":", 1)[1].strip() if ":" in txt else txt
                try:
                    data = json.loads(txt)
                except json.JSONDecodeError:
                    return txt
                if isinstance(data, dict):
                    return data.get("error", txt)
        return "Tool returned an error"
    return None


def extract_content(result: dict[str, Any]) -> Any:
    """Extract the parsed JSON content from an MCP tool response."""
    if result.get("isError"):
        return {}
    content = result.get("content", [])
    for c in content:
        if c.get("type") == "text":
            try:
                return json.loads(c["text"])
            except json.JSONDecodeError:
                return c["text"]
    return result.get("_meta", {})


async def run_test(
    session: MCPSession,
    label: str,
    tool: str,
    params: dict[str, Any] | None = None,
    check: Any = None,
) -> bool:
    """Run a single MCP tool test expecting success. Optional check(data) -> error string or None."""
    if params is None:
        params = {}
    result = await session.call_tool(tool, params)
    err = is_error(result)
    if err:
        results.append({"label": label, "tool": tool, "status": "FAILED", "reason": err})
        log(f"  FAIL {label}: {err}")
        return False
    data = extract_content(result)
    if check is not None:
        check_err = check(data)
        if check_err:
            results.append({"label": label, "tool": tool, "status": "FAILED", "reason": check_err})
            log(f"  FAIL {label}: {check_err}")
            return False
    results.append({"label": label, "tool": tool, "status": "PASSED", "data": data})
    log(f"  PASS {label}")
    return True


async def run_test_with_store(
    session: MCPSession,
    label: str,
    tool: str,
    params: dict[str, Any] | None = None,
    store_key: str | None = None,
    check: Any = None,
) -> bool:
    """Like run_test but stores the parsed response in the global `store` dict."""
    ok = await run_test(session, label, tool, params, check=check)
    for r in results:
        if r["label"] == label:
            if ok and store_key:
                store[store_key] = r.get("data")
            break
    return ok


async def run_expect_error(
    session: MCPSession,
    label: str,
    tool: str,
    params: dict[str, Any] | None = None,
    expect: str = "error",
) -> bool:
    """Run an MCP tool test expecting a backend error containing `expect` (case-insensitive)."""
    if params is None:
        params = {}
    result = await session.call_tool(tool, params)
    err = is_error(result)
    if not err:
        results.append({
            "label": label, "tool": tool, "status": "FAILED",
            "reason": f"Expected error containing '{expect}' but tool succeeded",
        })
        log(f"  FAIL {label}: expected error, got success")
        return False
    if expect.lower() not in err.lower():
        results.append({
            "label": label, "tool": tool, "status": "FAILED",
            "reason": f"Expected error containing '{expect}', got: {err}",
        })
        log(f"  FAIL {label}: unexpected error: {err}")
        return False
    results.append({"label": label, "tool": tool, "status": "PASSED", "data": {"expected_error": err}})
    log(f"  PASS {label} (expected error: {err[:80]})")
    return True


def make_name(base: str) -> str:
    """Generate a unique test resource name using the run ID prefix."""
    return f"t{rid}-{base}"


def get_list_items(data: Any) -> list[dict[str, Any]]:
    """Decode a TOON-encoded list response into a Python list."""
    if isinstance(data, dict):
        val = data.get("items")
        if isinstance(val, list):
            return val
        if isinstance(val, str):
            try:
                parsed = toon_to_json(val)
                if isinstance(parsed, list):
                    return parsed
            except Exception:
                return []
        return []
    if isinstance(data, list):
        return data
    return []


def contains_item(field: str, value: Any):
    def _check(data: Any) -> Optional[str]:
        items = get_list_items(data)
        if any(isinstance(i, dict) and i.get(field) == value for i in items):
            return None
        return f"No item with {field}={value!r}; got {items[:3]}"
    return _check


def contains_item_with(identity_field: str, identity_value: Any, field: str, value: Any):
    def _check(data: Any) -> Optional[str]:
        items = get_list_items(data)
        for item in items:
            if isinstance(item, dict) and item.get(identity_field) == identity_value:
                if item.get(field) == value:
                    return None
                return f"Item {identity_field}={identity_value!r}: expected {field}={value!r}, got {item.get(field)!r}"
        return f"No item with {identity_field}={identity_value!r}; got {items[:3]}"
    return _check


def check_thread_files(thread_id: str, public_url: str):
    def _check(data: Any) -> Optional[str]:
        groups = get_list_items(data)
        if not groups:
            return "Expected at least one thread file group"
        group = groups[0]
        expected_url = f"{public_url}/workspace/chats/{thread_id}"
        if group.get("url") != expected_url:
            return f"Expected group url {expected_url!r}, got {group.get('url')!r}"
        files = group.get("files") or []
        if not files:
            return "Expected at least one file in group"
        for f in files:
            if not isinstance(f, dict) or not str(f.get("artifact_url", "")).startswith(f"{public_url}/api/threads/"):
                return f"Expected absolute public artifact_url, got {f!r}"
        return None
    return _check


def check_eq(field: str, value: Any):
    def _check(data: Any) -> Optional[str]:
        actual = data.get(field) if isinstance(data, dict) else data
        if actual == value:
            return None
        return f"Expected {field}={value!r}, got {actual!r}"
    return _check


def check_true(fn):
    def _check(data: Any) -> Optional[str]:
        return None if fn(data) else f"Assertion failed for data: {json.dumps(data)[:400]}"
    return _check


def _is_test_artifact(name: str) -> bool:
    """Return True if name matches the test artifact pattern 't{8hexchars}-...'."""
    if not name or not isinstance(name, str):
        return False
    name = name.strip()
    if not name.startswith("t"):
        return False
    dash_pos = name.find("-", 1)
    if dash_pos < 2 or dash_pos > 9:
        return False
    prefix = name[1:dash_pos]
    return bool(prefix) and all(c in "0123456789abcdef" for c in prefix)


async def _run_leak_detection(session: MCPSession) -> None:
    """Scan all resource types for leftover test artifacts and clean them up."""
    total_leaks = 0

    # Threads — artifact title prefix
    result = await session.call_tool("list_all_threads", {"limit": 1000})
    if not is_error(result):
        for item in get_list_items(extract_content(result)):
            title = str(item.get("title", "") or "") if isinstance(item, dict) else ""
            if not _is_test_artifact(title):
                continue
            tid = item.get("thread_id")
            if not tid:
                continue
            total_leaks += 1
            results.append({
                "label": f"LEAK thread id={tid}", "tool": "delete_thread_by_id",
                "status": "FAILED",
                "reason": "Leaked thread found after test run — delete did not clean it up",
            })
            log(f"  FAIL LEAK thread {tid} ({title[:40]})")
            await session.call_tool("delete_thread_by_id", {"thread_id": tid})
            log(f"       => cleaned up thread {tid}")

    # Projects — artifact name prefix
    result = await session.call_tool("list_all_projects", {"status": "all"})
    if not is_error(result):
        for item in get_list_items(extract_content(result)):
            name = str(item.get("name", "") or "") if isinstance(item, dict) else ""
            if not _is_test_artifact(name):
                continue
            pid = item.get("id")
            if not pid:
                continue
            total_leaks += 1
            results.append({
                "label": f"LEAK project id={pid}", "tool": "delete_project_by_id",
                "status": "FAILED",
                "reason": "Leaked project found after test run — delete did not clean it up",
            })
            log(f"  FAIL LEAK project {pid} ({name[:40]})")
            await session.call_tool("delete_project_by_id", {"project_id": pid})
            log(f"       => cleaned up project {pid}")

    # Trash documents — artifact name prefix
    result = await session.call_tool("list_all_trash_documents", {"limit": 1000})
    if not is_error(result):
        for item in get_list_items(extract_content(result)):
            name = str(item.get("name", "") or "") if isinstance(item, dict) else ""
            if not _is_test_artifact(name):
                continue
            did = item.get("id")
            if not did:
                continue
            total_leaks += 1
            results.append({
                "label": f"LEAK trash id={did}", "tool": "purge_trash_document",
                "status": "FAILED",
                "reason": "Leaked trashed document found after test run",
            })
            log(f"  FAIL LEAK trash {did} ({name[:40]})")
            await session.call_tool("purge_trash_document", {"document_id": did})
            log(f"       => cleaned up trash {did}")

    if total_leaks == 0:
        results.append({
            "label": "LEAK no_leaks", "tool": "leak_detection",
            "status": "PASSED", "data": {"leaks": 0},
        })
        log("  PASS LEAK: no test artifacts found")


# =============================================================================
# Main Test Runner
# =============================================================================

async def main():
    print(f"# Test Report — DeerFlow MCP Server")
    print(f"\n**Date**: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}")
    print(f"**Server**: {MCP_URL}")
    print(f"**Run ID**: {rid}")
    print()

    project_name = make_name("Project")
    project_name2 = make_name("Project2")
    thread_title = make_name("Thread")
    doc_name = make_name("doc.txt")
    doc_content = f"hello mcp {rid}"
    attach_name = make_name("attach.txt")
    attach_content = f"attach body {rid}"

    async with MCPSession(MCP_URL, MCP_HEADERS) as session:
        # ------------------------------------------------------------------
        # Phase 0: Session Init & Tool Discovery
        # ------------------------------------------------------------------
        log("\n=== Phase 0: Session Init & Tool Discovery ===")
        tools_list = await session.list_tools()
        tool_names = sorted(t["name"] for t in tools_list)
        print(f"**Discovered**: {len(tool_names)} tools")
        log(f"Tools: {', '.join(tool_names)}")
        if len(tool_names) == 46:
            results.append({"label": "Z0 discover_46_tools", "tool": "tools/list", "status": "PASSED", "data": tool_names})
            log("  PASS Z0 discover_46_tools")
        else:
            results.append({
                "label": "Z0 discover_46_tools", "tool": "tools/list", "status": "FAILED",
                "reason": f"Expected 46 tools, discovered {len(tool_names)}: {tool_names}",
            })
            log(f"  FAIL Z0 discover_46_tools: got {len(tool_names)}")

        # ------------------------------------------------------------------
        # Phase 1: Status / Health Checks
        # ------------------------------------------------------------------
        log("\n=== Phase 1: Status & Health ===")
        await run_test(
            session, "A1 check_server_status", "check_server_status",
            check=check_eq("status", "healthy"),
        )

        # ------------------------------------------------------------------
        # Phase 2: Baseline Read-Only Lists
        # ------------------------------------------------------------------
        log("\n=== Phase 2: Baseline Lists ===")
        await run_test(session, "B1 list_all_projects", "list_all_projects")
        await run_test(
            session, "B2 get_projects_config", "get_projects_config",
            check=check_true(lambda d: "instructions_max_bytes" in d and "trash_retention_days" in d),
        )
        await run_test(session, "B3 list_all_trash_documents", "list_all_trash_documents")
        await run_test(session, "B4 list_all_threads", "list_all_threads")

        # ------------------------------------------------------------------
        # Phase 3: Project, Thread, Document, Trash CRUD
        # ------------------------------------------------------------------
        log("\n=== Phase 3: Project CRUD ===")
        await run_test_with_store(
            session, "C1 create_project", "create_project",
            {"name": project_name, "instructions": f"mcp preflight {rid}"},
            store_key="create_project",
            check=check_true(lambda d: d.get("name") == project_name and str(d.get("url", "")).startswith(f"{PUBLIC_URL}/workspace/projects/")),
        )
        project_id = store["create_project"].get("id")
        log(f"  project_id={project_id}")

        await run_test(
            session, "C2 get_project_by_id", "get_project_by_id",
            {"project_id": project_id},
            check=check_true(lambda d: d.get("name") == project_name and d.get("url") == f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        await run_test(
            session, "C3 list_all_projects", "list_all_projects",
            {"status": "active"},
            check=contains_item_with("id", project_id, "url", f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        await run_test(
            session, "C4 update_project", "update_project",
            {"project_id": project_id, "name": project_name2, "instructions": "updated instructions"},
            check=check_true(lambda d: d.get("name") == project_name2 and d.get("url") == f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        await run_test(
            session, "C5 list_all_project_documents", "list_all_project_documents",
            {"project_id": project_id},
        )
        await run_test(
            session, "C6 list_project_thread_files", "list_project_thread_files",
            {"project_id": project_id},
        )

        log("\n=== Phase 3: Thread CRUD ===")
        await run_test_with_store(
            session, "D1 create_thread", "create_thread",
            {"project_id": project_id},
            store_key="create_thread",
            check=check_true(lambda d: bool(d.get("thread_id")) and str(d.get("url", "")).startswith(f"{PUBLIC_URL}/workspace/chats/")),
        )
        thread_id = store["create_thread"].get("thread_id")
        log(f"  thread_id={thread_id}")

        await run_test(
            session, "D2 get_thread_by_id", "get_thread_by_id",
            {"thread_id": thread_id},
            check=check_true(lambda d: d.get("thread_id") == thread_id and d.get("url") == f"{PUBLIC_URL}/workspace/chats/{thread_id}"),
        )
        await run_test(
            session, "D3 update_thread", "update_thread",
            {"thread_id": thread_id, "metadata": {"mcp_test": rid, "deerflow_archived": False}},
            check=check_true(lambda d: d.get("url") == f"{PUBLIC_URL}/workspace/chats/{thread_id}"),
        )
        await run_test(
            session, "D4 update_thread_state", "update_thread_state",
            {"thread_id": thread_id, "values": {"title": thread_title}},
            check=check_true(lambda d: d.get("values", {}).get("title") == thread_title),
        )
        await run_test(
            session, "D5 get_thread_state", "get_thread_state",
            {"thread_id": thread_id},
            check=check_true(lambda d: d.get("values", {}).get("title") == thread_title),
        )
        await run_test(
            session, "D6 get_thread_history", "get_thread_history",
            {"thread_id": thread_id, "limit": 5},
        )
        await run_test(
            session, "D7 set_thread_goal", "set_thread_goal",
            {"thread_id": thread_id, "objective": f"Verify goal {rid}", "max_continuations": 1},
            check=check_true(lambda d: (d.get("goal") or {}).get("objective") == f"Verify goal {rid}"),
        )
        await run_test(
            session, "D8 get_thread_goal", "get_thread_goal",
            {"thread_id": thread_id},
            check=check_true(lambda d: (d.get("goal") or {}).get("objective") == f"Verify goal {rid}"),
        )
        await run_test(
            session, "D9 clear_thread_goal", "clear_thread_goal",
            {"thread_id": thread_id},
            check=check_true(lambda d: d.get("goal") is None),
        )
        await run_test(
            session, "D10 list_project_threads", "list_project_threads",
            {"project_id": project_id},
            check=contains_item_with("thread_id", thread_id, "url", f"{PUBLIC_URL}/workspace/chats/{thread_id}"),
        )
        await run_test(
            session, "D11 list_all_threads_search", "list_all_threads",
            {"query": thread_title},
            check=contains_item_with("thread_id", thread_id, "url", f"{PUBLIC_URL}/workspace/chats/{thread_id}"),
        )
        await run_test(
            session, "D12 move_thread_out", "move_thread",
            {"thread_id": thread_id, "project_id": ""},
            check=check_true(lambda d: (d.get("metadata") or {}).get("deerflow_project_id") is None and not d.get("project_id") and d.get("url") == f"{PUBLIC_URL}/workspace/chats/{thread_id}"),
        )
        await run_test(
            session, "D12b get_thread_after_move_out", "get_thread_by_id",
            {"thread_id": thread_id},
            check=check_eq("project_id", ""),
        )
        await run_test(
            session, "D13 move_thread_in", "move_thread",
            {"thread_id": thread_id, "project_id": project_id},
            check=check_true(lambda d: ((d.get("metadata") or {}).get("deerflow_project_id") == project_id or d.get("project_id") == project_id) and d.get("url") == f"{PUBLIC_URL}/workspace/chats/{thread_id}"),
        )
        await run_test(
            session, "D13b get_thread_after_move_in", "get_thread_by_id",
            {"thread_id": thread_id},
            check=check_eq("project_id", project_id),
        )
        await run_test(
            session, "D14 list_all_threads_by_project", "list_all_threads",
            {"project_id": project_id},
            check=contains_item_with("thread_id", thread_id, "url", f"{PUBLIC_URL}/workspace/chats/{thread_id}"),
        )

        log("\n=== Phase 3: Runs Tools (LLM-free paths) ===")
        missing_run = f"missing-run-{rid}"
        missing_thread = f"missing-thread-{rid}"
        await run_test(
            session, "E1 list_all_runs_empty", "list_all_runs",
            {"thread_id": thread_id},
            check=check_true(lambda d: get_list_items(d) == []),
        )
        await run_test(
            session, "E2 list_runs_page_empty", "list_runs_page",
            {"thread_id": thread_id, "limit": 10},
            check=check_true(lambda d: d.get("has_more") is False and get_list_items(d) == []),
        )
        await run_expect_error(
            session, "E3 get_run_by_id_missing", "get_run_by_id",
            {"thread_id": thread_id, "run_id": missing_run}, expect="not found",
        )
        await run_test(
            session, "E4 list_run_messages_empty", "list_run_messages",
            {"thread_id": thread_id, "run_id": missing_run},
            check=check_true(lambda d: get_list_items(d) == []),
        )
        await run_expect_error(
            session, "E5 list_run_messages_by_run_id_missing", "list_run_messages_by_run_id",
            {"run_id": missing_run}, expect="not found",
        )
        await run_test(
            session, "E6 list_run_events_empty", "list_run_events",
            {"thread_id": thread_id, "run_id": missing_run},
            check=check_true(lambda d: get_list_items(d) == []),
        )
        await run_test(
            session, "E7 get_run_workspace_changes_empty", "get_run_workspace_changes",
            {"thread_id": thread_id, "run_id": missing_run},
            check=check_true(lambda d: d.get("available") is False),
        )
        await run_expect_error(
            session, "E8 get_run_feedback_missing", "get_run_feedback",
            {"run_id": missing_run}, expect="not found",
        )
        await run_expect_error(
            session, "E9 prepare_regenerate_run_missing", "prepare_regenerate_run",
            {"thread_id": thread_id, "message_id": f"missing-msg-{rid}"}, expect="not found",
        )
        await run_expect_error(
            session, "E10 prepare_edit_regenerate_run_missing", "prepare_edit_regenerate_run",
            {"thread_id": thread_id, "human_message_id": f"missing-msg-{rid}", "replacement_text": "replacement"},
            expect="Only the latest completed user turn can be edited",
        )
        await run_expect_error(
            session, "E11 branch_thread_missing", "branch_thread",
            {"thread_id": thread_id, "message_id": f"missing-msg-{rid}"},
            expect="This turn can no longer be branched from",
        )
        await run_expect_error(
            session, "E12 create_run_missing_thread", "create_run",
            {"thread_id": missing_thread, "input": {"messages": [{"role": "user", "content": "noop"}]}, "recursion_limit": 250},
            expect="not found",
        )
        await run_expect_error(
            session, "E13 cancel_run_missing", "cancel_run",
            {"thread_id": missing_thread, "run_id": missing_run}, expect="not found",
        )

        log("\n=== Phase 3: Document & Trash CRUD ===")
        await run_test_with_store(
            session, "F1 upload_project_document", "upload_project_document",
            {"project_id": project_id, "filename": doc_name, "content": doc_content},
            store_key="upload_doc",
            check=check_true(lambda d: bool(d.get("document", {}).get("id")) and d.get("document", {}).get("url") == f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        doc_id = store["upload_doc"]["document"]["id"]
        log(f"  doc_id={doc_id}")

        await run_test(
            session, "F2 list_all_project_documents_has_doc", "list_all_project_documents",
            {"project_id": project_id},
            check=contains_item_with("id", doc_id, "url", f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        await run_test(
            session, "F3 get_project_document_content", "get_project_document_content",
            {"project_id": project_id, "document_id": doc_id},
            check=check_eq("content", doc_content),
        )
        await run_test(
            session, "F4 delete_project_document_by_id", "delete_project_document_by_id",
            {"project_id": project_id, "document_id": doc_id},
        )
        await run_test(
            session, "F5 list_all_trash_documents_has_doc", "list_all_trash_documents",
            {"limit": 1000},
            check=contains_item_with("id", doc_id, "url", f"{PUBLIC_URL}/workspace/trash"),
        )
        await run_test(
            session, "F6 restore_trash_document", "restore_trash_document",
            {"document_id": doc_id, "project_id": project_id},
            check=check_true(lambda d: d.get("outcome") in ("restored", "merged") and bool(d.get("document", {}).get("id")) and d.get("document", {}).get("url") == f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        await run_test(
            session, "F7 list_all_project_documents_restored", "list_all_project_documents",
            {"project_id": project_id},
            check=contains_item_with("id", doc_id, "url", f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        await run_test(
            session, "F8 delete_project_document_by_id_again", "delete_project_document_by_id",
            {"project_id": project_id, "document_id": doc_id},
        )
        await run_test(
            session, "F9 purge_trash_document", "purge_trash_document",
            {"document_id": doc_id},
        )

        await run_test_with_store(
            session, "F10 upload_attach_document", "upload_project_document",
            {"project_id": project_id, "filename": attach_name, "content": attach_content},
            store_key="upload_attach",
            check=check_true(lambda d: bool(d.get("document", {}).get("id"))),
        )
        attach_doc_id = store["upload_attach"]["document"]["id"]
        await run_test_with_store(
            session, "F11 attach_project_document_to_thread", "attach_project_document_to_thread",
            {"project_id": project_id, "document_id": attach_doc_id, "thread_id": thread_id},
            store_key="attach",
            check=check_true(lambda d: bool(d.get("filename")) and str(d.get("artifact_url", "")).startswith(f"{PUBLIC_URL}/api/threads/")),
        )
        attach_filename = store["attach"].get("filename")
        log(f"  attached filename={attach_filename}")

        await run_test(
            session, "F12 list_project_thread_files_has_file", "list_project_thread_files",
            {"project_id": project_id},
            check=check_thread_files(thread_id, PUBLIC_URL),
        )
        await run_test_with_store(
            session, "F13 promote_thread_file_to_shelf", "promote_thread_file_to_shelf",
            {"project_id": project_id, "thread_id": thread_id, "kind": "upload", "name": attach_filename},
            store_key="promoted",
            check=check_true(lambda d: bool(d.get("document", {}).get("id")) and d.get("document", {}).get("url") == f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        promoted_doc_id = store["promoted"]["document"]["id"]
        await run_test(
            session, "F14 list_all_project_documents_has_promoted", "list_all_project_documents",
            {"project_id": project_id},
            check=contains_item_with("id", promoted_doc_id, "url", f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        # Promotion of the attached thread file is a content-dedup hit on the
        # same shelf document (identical bytes), so promoted_doc_id == attach_doc_id.
        await run_test(
            session, "F14b promote_dedup_same_document", "promote_thread_file_to_shelf",
            {"project_id": project_id, "thread_id": thread_id, "kind": "upload", "name": attach_filename},
            check=check_true(lambda d: d.get("deduplicated") is True and d.get("document", {}).get("id") == attach_doc_id and d.get("document", {}).get("id") == promoted_doc_id),
        )
        await run_test(
            session, "F15 delete_promoted_document", "delete_project_document_by_id",
            {"project_id": project_id, "document_id": promoted_doc_id},
        )
        # Second, distinct document so trash holds multiple rows for empty_trash.
        await run_test_with_store(
            session, "F16 upload_trash_document", "upload_project_document",
            {"project_id": project_id, "filename": make_name("trash.txt"), "content": f"trash body {rid}"},
            store_key="upload_trash",
            check=check_true(lambda d: bool(d.get("document", {}).get("id"))),
        )
        trash_doc_id = store["upload_trash"]["document"]["id"]
        await run_test(
            session, "F17 delete_trash_document", "delete_project_document_by_id",
            {"project_id": project_id, "document_id": trash_doc_id},
        )
        await run_test(
            session, "F18 list_all_trash_documents_multi", "list_all_trash_documents",
            {"limit": 1000},
            check=check_true(lambda d: len(get_list_items(d)) >= 2),
        )
        await run_test(
            session, "F19 empty_trash", "empty_trash",
            check=check_true(lambda d: d.get("purged", 0) >= 2),
        )
        await run_test(
            session, "F20 list_all_trash_documents_empty", "list_all_trash_documents",
            {"limit": 1000},
            check=check_true(lambda d: len(get_list_items(d)) == 0),
        )

        log("\n=== Phase 3: Project Archive / Restore / Delete ===")
        await run_test(
            session, "G1 archive_project", "archive_project",
            {"project_id": project_id},
            check=check_true(lambda d: d.get("status") == "archived" and d.get("url") == f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        await run_test(
            session, "G2 restore_project", "restore_project",
            {"project_id": project_id},
            check=check_true(lambda d: d.get("status") == "active" and d.get("url") == f"{PUBLIC_URL}/workspace/projects/{project_id}"),
        )
        await run_test(
            session, "G3 delete_thread_by_id", "delete_thread_by_id",
            {"thread_id": thread_id},
        )
        await run_expect_error(
            session, "G4 get_thread_by_id_deleted", "get_thread_by_id",
            {"thread_id": thread_id}, expect="not found",
        )
        await run_test(
            session, "G5 delete_project_by_id", "delete_project_by_id",
            {"project_id": project_id},
        )
        await run_expect_error(
            session, "G6 get_project_by_id_deleted", "get_project_by_id",
            {"project_id": project_id}, expect="not found",
        )

        # ------------------------------------------------------------------
        # Phase 5: Leak Detection (always last)
        # ------------------------------------------------------------------
        log("\n=== Phase 5: Leak Detection ===")
        await _run_leak_detection(session)

        # ------------------------------------------------------------------
        # Report Summary
        # ------------------------------------------------------------------
        passed = sum(1 for r in results if r["status"] == "PASSED")
        failed = sum(1 for r in results if r["status"] == "FAILED")

        print(f"\n## Summary\n")
        print(f"| Status | Count |")
        print(f"|--------|-------|")
        print(f"| PASSED | {passed} |")
        print(f"| FAILED | {failed} |")

        if passed:
            print(f"\n## PASSED ({passed})\n")
            for r in results:
                if r["status"] == "PASSED":
                    print(f"- `{r['tool']}` — {r['label']}")

        if failed:
            print(f"\n## FAILED ({failed})\n")
            for r in results:
                if r["status"] == "FAILED":
                    print(f"### {r['label']}")
                    print(f"- **Error**: {r['reason']}")
                    print()

        print(f"\n## Iteration History\n")
        print(f"| Iteration | Passed | Failed | Fixes Applied |")
        print(f"|-----------|--------|--------|---------------|")
        for it, p, f, fixes in ITERATION_HISTORY:
            if p is None:
                print(f"| {it} | {passed} | {failed} | {fixes} |")
            else:
                print(f"| {it} | {p} | {f} | {fixes} |")

        total = len(results)
        print(f"\n---")
        print(f"**Total tests:** {total} | **PASSED:** {passed} | **FAILED:** {failed}")

        print(f"\n## Manual E2E Required (LLM-dependent success paths)\n")
        print("The following tools were exercised on LLM-free / error paths only and must be confirmed manually after launching a real job:")
        print("- `create_run` — start a real background run and capture `run_id`")
        print("- `cancel_run` — cancel a live running run")
        print("- `get_run_by_id` — success shape on a real run")
        print("- `list_run_messages` — assistant output on a real run")
        print("- `list_run_messages_by_run_id` — assistant output by run ID")
        print("- `list_run_events` — populated event stream")
        print("- `get_run_workspace_changes` — real run workspace data")
        print("- `get_run_feedback` — real run feedback")
        print("- `prepare_regenerate_run` — with real assistant message ID")
        print("- `prepare_edit_regenerate_run` — with real human message ID")
        print("- `branch_thread` — with real assistant message ID")

        if failed == 0:
            print(f"\n**ALL TESTS PASS**")
        else:
            print(f"\n**TESTS FAILING** — see above for details")


if __name__ == "__main__":
    asyncio.run(main())
