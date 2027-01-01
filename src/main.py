import os
import sys
from contextvars import ContextVar
from typing import Any, Literal, Optional
from urllib.parse import urlparse

from fastmcp import FastMCP, Context
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from toon_mcp import json_to_toon

from .client import DeerFlowClient

# Context variable to store the current user's token
_current_user_token: ContextVar[Optional[str]] = ContextVar(
    "current_user_token", default=None
)


class AuthMiddleware:
    """ASGI middleware to extract Authorization header and set context variable."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            auth_header = headers.get(b"authorization", b"").decode()
            if auth_header.startswith("Bearer "):
                token = auth_header[7:]
                _current_user_token.set(token)
        await self.app(scope, receive, send)


# Initialize MCP server
mcp = FastMCP("DeerFlow-mcp-server")

# Initialize client (URL from env)
_client: Optional[DeerFlowClient] = None

ALLOW_ALL_AGGREGATE = os.getenv("ALLOW_ALL_AGGREGATE", "false").lower() in ("true", "1", "yes")
IS_STATEFUL = os.getenv("IS_STATEFUL", "false").lower() in ("true", "1", "yes")


def get_client() -> DeerFlowClient:
    global _client
    if _client is None:
        _client = DeerFlowClient()
    return _client


def get_user_token() -> Optional[str]:
    """Get the current user's token from context (set by AuthMiddleware)."""
    return _current_user_token.get()


# =============================================================================
# Pydantic Contract Models
# =============================================================================
# Models define the contract between tool functions and the API client.
# They are NOT exposed as tool parameters — tools accept individual keyword
# arguments and construct these models internally. Field names match the
# DeerFlow API request body keys exactly.

class RunMessage(BaseModel):
    """One chat message in a run input."""
    model_config = ConfigDict(extra="allow")
    role: str = Field(description="Message role, e.g. user")
    content: str = Field(description="Message text")


class RunInput(BaseModel):
    """Graph input for a run: object containing a messages array."""
    model_config = ConfigDict(extra="allow")
    messages: list[RunMessage] = Field(description="Messages to send to the agent")


class ThreadMetadataUpdate(BaseModel):
    """Metadata fields merged into a thread."""
    model_config = ConfigDict(extra="allow")
    deerflow_archived: Optional[bool] = Field(
        default=None,
        description="Archive flag for the thread; true archives, false unarchives. The \"deerflow_archived\" value must be a boolean.",
    )


class ThreadStateValues(BaseModel):
    """State channel values merged into a thread."""
    model_config = ConfigDict(extra="allow")
    title: Optional[str] = Field(
        default=None,
        description="New thread title to store in the thread state.",
    )


class CreateThreadParam(BaseModel):
    thread_id: str = ""
    assistant_id: str = ""
    project_id: str = ""


class UpdateThreadParam(BaseModel):
    thread_id: str
    metadata: dict[str, Any]


class UpdateThreadStateParam(BaseModel):
    thread_id: str
    values: dict[str, Any]
    checkpoint_id: str = ""
    as_node: str = ""


class BranchThreadParam(BaseModel):
    thread_id: str
    message_id: str
    message_ids: list[str] = Field(default_factory=list)
    title: str = ""


class SetThreadGoalParam(BaseModel):
    thread_id: str
    objective: str
    max_continuations: int = 8


class MoveThreadParam(BaseModel):
    thread_id: str
    project_id: str = ""


class CreateRunParam(BaseModel):
    thread_id: str
    input: dict[str, Any]
    assistant_id: str = ""
    checkpoint_id: str = ""
    multitask_strategy: Literal["reject", "interrupt", "rollback"] = "reject"
    on_disconnect: Literal["cancel", "continue"] = "cancel"
    conversation_references: list[str] = Field(default_factory=list)
    recursion_limit: int = 1000


class CreateProjectParam(BaseModel):
    name: str
    instructions: str = ""


class UpdateProjectParam(BaseModel):
    project_id: str
    name: str = ""
    instructions: str = ""
    expected_instructions: str = ""


class UploadProjectDocumentParam(BaseModel):
    project_id: str
    filename: str
    content: str
    name: str = ""


class PromoteThreadFileParam(BaseModel):
    project_id: str
    thread_id: str
    kind: Literal["upload", "output"]
    name: str
    shelf_name: str = ""


# =============================================================================
# Threads Tools
# =============================================================================

@mcp.tool(
    tags={"basic", "deerflow"}, annotations=ToolAnnotations(title="List All Threads", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_threads(
    query: str = "",
    archived: Literal["all", "archived", "unarchived"] = "all",
    project_id: str = "",
    status: str = "",
    limit: int = 100,
    offset: int = 0,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List and filter conversation threads.

    Args:
        query: Literal case-insensitive title substring filter. Empty means no title filter.
        archived: Archive filter: "all", "archived", or "unarchived". Defaults to "all".
        project_id: Filter by project ID. Empty means all projects.
        status: Filter by thread status (e.g. "idle", "busy", "interrupted", "error"). Empty means any status.
        limit: Maximum number of results. Defaults to 100.
        offset: Pagination offset. Defaults to 0.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_threads(
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
        query=query,
        archived=archived,
        project_id=project_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"basic", "deerflow"}, annotations=ToolAnnotations(title="Get Thread By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_thread_by_id(
    thread_id: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single thread by its ID.

    Args:
        thread_id: The unique ID of the thread.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_thread_by_id(
        thread_id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"basic", "deerflow"}, annotations=ToolAnnotations(title="Create Thread", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_thread(
    thread_id: str = "",
    assistant_id: str = "",
    project_id: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a new conversation thread.

    Args:
        thread_id: Optional caller-supplied thread ID. Empty lets the server generate one.
        assistant_id: Optional agent/assistant name to bind the thread to (e.g. "lead_agent").
        project_id: Optional project ID to assign the new thread to.
    """
    params = CreateThreadParam(thread_id=thread_id, assistant_id=assistant_id, project_id=project_id)
    payload = params.model_dump(exclude_unset=True, exclude_none=True)
    payload = {k: v for k, v in payload.items() if v != ""}
    return await get_client().create_thread(
        payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Update Thread", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_thread(
    thread_id: str,
    metadata: ThreadMetadataUpdate,
    ctx: Context = None,
) -> dict[str, Any]:
    """Update thread metadata by merging the supplied metadata object.

    Args:
        thread_id: The unique ID of the thread to update.
        metadata: Object merged into the thread metadata (existing keys are kept unless overwritten). Example: {"deerflow_archived": true} archives the thread; {"deerflow_archived": false, "custom_key": "value"} unarchives the thread and sets custom_key. Each object field:
            - deerflow_archived (bool): Archive flag for the thread; true archives, false unarchives. The "deerflow_archived" value must be a boolean.
            Additional keys are arbitrary metadata names passed through to the thread metadata.
    """
    metadata_obj = metadata.model_dump(exclude_unset=True, exclude_none=True)
    params = UpdateThreadParam(thread_id=thread_id, metadata=metadata_obj)
    return await get_client().update_thread(
        params.thread_id,
        params.model_dump(exclude_unset=True, exclude_none=True, exclude={"thread_id"}),
        get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE,
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Delete Thread By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_thread_by_id(
    thread_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a thread and its data by its ID.

    Args:
        thread_id: The unique ID of the thread to delete.
    """
    await get_client().delete_thread_by_id(thread_id, get_user_token())
    return {"deleted": True, "thread_id": thread_id}


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Get Thread State", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_thread_state(
    thread_id: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get the current checkpoint state of a thread.

    Args:
        thread_id: The unique ID of the thread.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_thread_state(
        thread_id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"advanced", "deerflow"}, annotations=ToolAnnotations(title="Update Thread State", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_thread_state(
    thread_id: str,
    values: ThreadStateValues,
    checkpoint_id: str = "",
    as_node: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Merge channel values into a thread's checkpoint state.

    Args:
        thread_id: The unique ID of the thread to update.
        values: Object of state channel values to merge into the thread state. Example: {"title": "Quarterly review notes"} updates the title shown in thread lists. Each object field:
            - title (str): New thread title to store in the thread state.
            Additional keys are passed to the thread state as channel values.
        checkpoint_id: Optional checkpoint ID to branch the update from. Empty uses the current checkpoint.
        as_node: Optional graph node name recorded as the writer (defaults to "manual_state_update"). Empty uses the server default.
    """
    values_obj = values.model_dump(exclude_unset=True, exclude_none=True)
    params = UpdateThreadStateParam(
        thread_id=thread_id, values=values_obj, checkpoint_id=checkpoint_id, as_node=as_node
    )
    payload: dict[str, Any] = {"values": params.values}
    if params.checkpoint_id:
        payload["checkpoint_id"] = params.checkpoint_id
    if params.as_node:
        payload["as_node"] = params.as_node
    return await get_client().update_thread_state(
        params.thread_id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Get Thread History", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_thread_history(
    thread_id: str,
    limit: int = 10,
    before: str = "",
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List checkpoint history entries for a thread, newest first.

    Args:
        thread_id: The unique ID of the thread.
        limit: Maximum number of checkpoint entries. Defaults to 10.
        before: Optional checkpoint ID cursor (inclusive). Empty starts from the newest checkpoint.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().get_thread_history(
        thread_id,
        limit=limit,
        before=before,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"advanced", "deerflow"}, annotations=ToolAnnotations(title="Branch Thread", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def branch_thread(
    thread_id: str,
    message_id: str,
    message_ids: list[str] = [],
    title: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a new branched thread from a completed assistant turn.

    Args:
        thread_id: The source thread ID.
        message_id: The target assistant message ID to branch from.
        message_ids: All assistant message IDs in the target turn. Defaults to empty list.
        title: Optional title for the branched thread. Empty uses the server default.
    """
    params = BranchThreadParam(thread_id=thread_id, message_id=message_id, message_ids=message_ids, title=title)
    payload = params.model_dump(exclude_unset=True, exclude_none=True, exclude={"thread_id"})
    if not payload.get("title"):
        payload.pop("title", None)
    return await get_client().branch_thread(
        params.thread_id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Get Thread Goal", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_thread_goal(
    thread_id: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get the active goal for a thread.

    Args:
        thread_id: The unique ID of the thread.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_thread_goal(
        thread_id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Set Thread Goal", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def set_thread_goal(
    thread_id: str,
    objective: str,
    max_continuations: int = 8,
    ctx: Context = None,
) -> dict[str, Any]:
    """Set a thread-scoped goal the agent keeps pursuing.

    Args:
        thread_id: The unique ID of the thread.
        objective: Completion condition for the agent to keep pursuing.
        max_continuations: Maximum automatic continuation turns. Defaults to 8.
    """
    params = SetThreadGoalParam(thread_id=thread_id, objective=objective, max_continuations=max_continuations)
    payload = {"objective": params.objective, "max_continuations": params.max_continuations}
    return await get_client().set_thread_goal(
        params.thread_id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Clear Thread Goal", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
)
async def clear_thread_goal(
    thread_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Clear the goal for a thread.

    Args:
        thread_id: The unique ID of the thread.
    """
    return await get_client().clear_thread_goal(
        thread_id, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Move Thread", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def move_thread(
    thread_id: str,
    project_id: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Move a thread into a project, or out of its project.

    Args:
        thread_id: The unique ID of the thread to move.
        project_id: Target project ID. Empty unassigns the thread from any project.
    """
    params = MoveThreadParam(thread_id=thread_id, project_id=project_id)
    return await get_client().move_thread(
        params.thread_id, params.project_id, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


# =============================================================================
# Runs Tools
# =============================================================================

@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List All Runs", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_runs(
    thread_id: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List the newest runs for a thread.

    Args:
        thread_id: The unique ID of the thread.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_runs(
        thread_id,
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List Runs Page", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_runs_page(
    thread_id: str,
    limit: int = 50,
    before_created_at: str = "",
    before_run_id: str = "",
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List a keyset-paginated page of runs for a thread.

    Args:
        thread_id: The unique ID of the thread.
        limit: Maximum number of runs in the page. Defaults to 50.
        before_created_at: Cursor timestamp from the previous page. ISO 8601 format (2026-06-22T15:00:00-04:00). Provide together with before_run_id; empty means first page.
        before_run_id: Cursor run ID from the previous page (provide together with before_created_at). Empty means first page.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_runs_page(
        thread_id,
        limit=limit,
        before_created_at=before_created_at,
        before_run_id=before_run_id,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {
        "items": json_to_toon(data.get("data", [])),
        "has_more": data.get("has_more", False),
        "next_before_created_at": data.get("next_before_created_at"),
        "next_before_run_id": data.get("next_before_run_id"),
    }


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Get Run By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_run_by_id(
    thread_id: str,
    run_id: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get the status and details of a specific run.

    Args:
        thread_id: The unique ID of the thread that owns the run.
        run_id: The unique ID of the run.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_run_by_id(
        thread_id, run_id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"basic", "deerflow"}, annotations=ToolAnnotations(title="Create Run", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_run(
    thread_id: str,
    input: RunInput,
    assistant_id: str = "",
    checkpoint_id: str = "",
    multitask_strategy: Literal["reject", "interrupt", "rollback"] = "reject",
    on_disconnect: Literal["cancel", "continue"] = "cancel",
    conversation_references: list[str] = [],
    recursion_limit: int = 1000,
    ctx: Context = None,
) -> dict[str, Any]:
    """Start a background agent run on a thread and immediately return its run ID.

    The run executes asynchronously; poll get_run_by_id (or list_all_runs / list_runs_page) for status, then read the result with list_run_messages.

    Args:
        thread_id: The thread to run on.
        input: Graph input for a run. Example: {"messages": [{"role": "user", "content": "Summarize the latest report"}]}. Additional top-level or per-message keys are passed through to the agent input. Each object field:
            - messages (list[RunMessage]): Messages to send to the agent. Each message object has:
                - role (str): Message role, e.g. user
                - content (str): Message text
        assistant_id: Optional agent/assistant name to run (e.g. "lead_agent"). Empty uses the thread's bound assistant or the default.
        checkpoint_id: Optional checkpoint ID to resume from. Empty starts a new run.
        multitask_strategy: Concurrency strategy when a run is already active: "reject", "interrupt", or "rollback". Defaults to "reject".
        on_disconnect: Behaviour on SSE disconnect: "cancel" or "continue". Defaults to "cancel".
        conversation_references: Optional list of thread IDs or chat URLs readable during this run. Defaults to empty list.
        recursion_limit: Super-step budget for this run. Defaults to 1000.
    """
    input_obj = input.model_dump(exclude_unset=True, exclude_none=True)
    params = CreateRunParam(
        thread_id=thread_id,
        input=input_obj,
        assistant_id=assistant_id,
        checkpoint_id=checkpoint_id,
        multitask_strategy=multitask_strategy,
        on_disconnect=on_disconnect,
        conversation_references=conversation_references,
        recursion_limit=recursion_limit,
    )
    payload: dict[str, Any] = {
        "input": params.input,
        "multitask_strategy": params.multitask_strategy,
        "on_disconnect": params.on_disconnect,
        "config": {"recursion_limit": params.recursion_limit},
    }
    if params.assistant_id:
        payload["assistant_id"] = params.assistant_id
    if params.checkpoint_id:
        payload["checkpoint_id"] = params.checkpoint_id
    if params.conversation_references:
        payload["conversation_references"] = params.conversation_references
    return await get_client().create_run(
        params.thread_id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Cancel Run", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def cancel_run(
    thread_id: str,
    run_id: str,
    wait: bool = False,
    action: Literal["interrupt", "rollback"] = "interrupt",
    ctx: Context = None,
) -> dict[str, Any]:
    """Cancel a running or pending run.

    Args:
        thread_id: The unique ID of the thread that owns the run.
        run_id: The unique ID of the run to cancel.
        wait: Block until the run stops. Defaults to False (return immediately). Set True only if you accept a blocking wait.
        action: Cancel action: "interrupt" stops and keeps the current checkpoint; "rollback" reverts to the pre-run checkpoint. Defaults to "interrupt".
    """
    return await get_client().cancel_run(
        thread_id, run_id, wait=wait, action=action, api_key=get_user_token()
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List Run Messages", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_run_messages(
    thread_id: str,
    run_id: str,
    limit: int = 50,
    before_seq: int = 0,
    after_seq: int = 0,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List paginated messages for a specific run on a thread.

    Args:
        thread_id: The unique ID of the thread that owns the run.
        run_id: The unique ID of the run.
        limit: Maximum number of messages. Defaults to 50.
        before_seq: Return messages with seq less than this value (backward paging). 0 disables the filter.
        after_seq: Return messages with seq greater than this value (forward paging). 0 disables the filter.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_run_messages(
        thread_id,
        run_id,
        limit=limit,
        before_seq=before_seq,
        after_seq=after_seq,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {
        "items": json_to_toon(data.get("data", [])),
        "has_more": data.get("has_more", False),
    }


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List Run Messages By Run Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_run_messages_by_run_id(
    run_id: str,
    limit: int = 50,
    before_seq: int = 0,
    after_seq: int = 0,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List paginated messages for a run without supplying its thread ID.

    Args:
        run_id: The unique ID of the run.
        limit: Maximum number of messages. Defaults to 50.
        before_seq: Return messages with seq less than this value (backward paging). 0 disables the filter.
        after_seq: Return messages with seq greater than this value (forward paging). 0 disables the filter.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_run_messages_by_run_id(
        run_id,
        limit=limit,
        before_seq=before_seq,
        after_seq=after_seq,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {
        "items": json_to_toon(data.get("data", [])),
        "has_more": data.get("has_more", False),
    }


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List Run Events", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_run_events(
    thread_id: str,
    run_id: str,
    event_types: str = "",
    task_id: str = "",
    limit: int = 500,
    after_seq: int = 0,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List the persisted event stream for a run (debug/audit).

    Args:
        thread_id: The unique ID of the thread that owns the run.
        run_id: The unique ID of the run.
        event_types: Comma-separated list of event types to include (e.g. "run.start,run.end"). Empty means all types.
        task_id: Optional subtask ID to page through one subagent task's events. Empty means all tasks.
        limit: Maximum number of events. Defaults to 500.
        after_seq: Return events with seq greater than this value. 0 disables the filter.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_run_events(
        thread_id,
        run_id,
        event_types=event_types,
        task_id=task_id,
        limit=limit,
        after_seq=after_seq,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Get Run Workspace Changes", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_run_workspace_changes(
    thread_id: str,
    run_id: str,
    include_files: bool = True,
    include_diff: bool = True,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get workspace and output file changes recorded for one run.

    Args:
        thread_id: The unique ID of the thread that owns the run.
        run_id: The unique ID of the run.
        include_files: Include the changed file list. Defaults to True.
        include_diff: Include diff content. Defaults to True.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_run_workspace_changes(
        thread_id,
        run_id,
        include_files=include_files,
        include_diff=include_diff,
        api_key=get_user_token(),
        include_all_fields=include_all_fields,
    )


@mcp.tool(
    tags={"advanced", "deerflow"}, annotations=ToolAnnotations(title="Get Run Feedback", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_run_feedback(
    run_id: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List feedback records for a run.

    Args:
        run_id: The unique ID of the run.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().get_run_feedback(
        run_id,
        get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"advanced", "deerflow"}, annotations=ToolAnnotations(title="Prepare Regenerate Run", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def prepare_regenerate_run(
    thread_id: str,
    message_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Prepare the input and checkpoint needed to regenerate an assistant turn.

    Args:
        thread_id: The unique ID of the thread.
        message_id: The assistant message ID to regenerate.
    """
    return await get_client().prepare_regenerate_run(thread_id, message_id, get_user_token())


@mcp.tool(
    tags={"advanced", "deerflow"}, annotations=ToolAnnotations(title="Prepare Edit Regenerate Run", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def prepare_edit_regenerate_run(
    thread_id: str,
    human_message_id: str,
    replacement_text: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Prepare the input and checkpoint needed to edit a user message and rerun.

    Args:
        thread_id: The unique ID of the thread.
        human_message_id: The user message ID to replace.
        replacement_text: Replacement user-visible message text.
    """
    return await get_client().prepare_edit_regenerate_run(
        thread_id, human_message_id, replacement_text, get_user_token()
    )


# =============================================================================
# Projects Tools
# =============================================================================

@mcp.tool(
    tags={"basic", "deerflow"}, annotations=ToolAnnotations(title="List All Projects", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_projects(
    status: Literal["all", "active", "archived"] = "all",
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List projects.

    Args:
        status: Filter by project status: "all", "active", or "archived". Defaults to "all".
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_projects(
        status=status,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(data.get("projects", []))}


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Get Projects Config", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_projects_config(ctx: Context = None) -> dict[str, Any]:
    """Get projects configuration limits."""
    return await get_client().get_projects_config(get_user_token())


@mcp.tool(
    tags={"basic", "deerflow"}, annotations=ToolAnnotations(title="Get Project By Id", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_project_by_id(
    project_id: str,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Get a single project by its ID.

    Args:
        project_id: The unique ID of the project.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    return await get_client().get_project_by_id(
        project_id, get_user_token(), include_all_fields=include_all_fields
    )


@mcp.tool(
    tags={"basic", "deerflow"}, annotations=ToolAnnotations(title="Create Project", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def create_project(
    name: str,
    instructions: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Create a new project.

    Args:
        name: Project name (1-128 characters).
        instructions: Optional project instructions text. Defaults to empty.
    """
    params = CreateProjectParam(name=name, instructions=instructions)
    payload = {"name": params.name}
    if params.instructions:
        payload["instructions"] = params.instructions
    return await get_client().create_project(
        payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Update Project", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def update_project(
    project_id: str,
    name: str = "",
    instructions: str = "",
    expected_instructions: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Update an existing project.

    Args:
        project_id: The unique ID of the project.
        name: New project name. Empty leaves the name unchanged.
        instructions: New project instructions text. Empty leaves instructions unchanged.
        expected_instructions: Optional current instructions value for optimistic concurrency. Empty skips the check.
    """
    params = UpdateProjectParam(
        project_id=project_id, name=name, instructions=instructions, expected_instructions=expected_instructions
    )
    payload = params.model_dump(exclude_unset=True, exclude_none=True, exclude={"project_id"})
    payload = {k: v for k, v in payload.items() if v != ""}
    return await get_client().update_project(
        params.project_id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Delete Project By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_project_by_id(
    project_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Delete a project by its ID.

    Args:
        project_id: The unique ID of the project to delete.
    """
    await get_client().delete_project_by_id(project_id, get_user_token())
    return {"deleted": True, "project_id": project_id}


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Archive Project", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def archive_project(
    project_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Archive a project.

    Args:
        project_id: The unique ID of the project.
    """
    return await get_client().archive_project(
        project_id, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Restore Project", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def restore_project(
    project_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Restore an archived project.

    Args:
        project_id: The unique ID of the project.
    """
    return await get_client().restore_project(
        project_id, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List Project Threads", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_project_threads(
    project_id: str,
    limit: int = 100,
    offset: int = 0,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List threads belonging to a project.

    Args:
        project_id: The unique ID of the project.
        limit: Maximum number of threads. Defaults to 100.
        offset: Pagination offset. Defaults to 0.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_project_threads(
        project_id,
        limit=limit,
        offset=offset,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {"items": json_to_toon(data)}


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List Project Thread Files", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_project_thread_files(
    project_id: str,
    offset: int = 0,
    thread_limit: int = 20,
    file_limit: int = 50,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Aggregate member threads' uploaded and output files for a project.

    Args:
        project_id: The unique ID of the project.
        offset: Member-thread cursor offset. Defaults to 0.
        thread_limit: Maximum member threads per page (1-50). Defaults to 20.
        file_limit: Maximum files per thread (1-200). Defaults to 50.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_project_thread_files(
        project_id,
        offset=offset,
        thread_limit=thread_limit,
        file_limit=file_limit,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {
        "items": json_to_toon(data.get("groups", [])),
        "next_offset": data.get("next_offset"),
        "truncated": data.get("truncated", False),
    }


# =============================================================================
# Project Documents Tools
# =============================================================================

@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List All Project Documents", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_project_documents(
    project_id: str,
    limit: int = 100,
    offset: int = 0,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List active shelf documents for a project.

    Args:
        project_id: The unique ID of the project.
        limit: Maximum number of documents. Defaults to 100.
        offset: Pagination offset. Defaults to 0.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_project_documents(
        project_id,
        limit=limit,
        offset=offset,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {
        "items": json_to_toon(data.get("documents", [])),
        "total": data.get("total", 0),
        "limit": data.get("limit", limit),
        "offset": data.get("offset", offset),
    }


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Upload Project Document", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def upload_project_document(
    project_id: str,
    filename: str,
    content: str,
    name: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Upload a text file to a project's document shelf.

    Args:
        project_id: The unique ID of the active project.
        filename: File name for the uploaded file (e.g. "notes.txt").
        content: UTF-8 text content of the file.
        name: Optional display name on the shelf. Empty uses the filename.
    """
    params = UploadProjectDocumentParam(project_id=project_id, filename=filename, content=content, name=name)
    return await get_client().upload_project_document(
        params.project_id,
        params.filename,
        params.content,
        name=params.name,
        api_key=get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE,
    )


@mcp.tool(
    tags={"advanced", "deerflow"}, annotations=ToolAnnotations(title="Promote Thread File To Shelf", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def promote_thread_file_to_shelf(
    project_id: str,
    thread_id: str,
    kind: Literal["upload", "output"],
    name: str,
    shelf_name: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Copy one thread file (upload or output) to the project document shelf.

    Args:
        project_id: The unique ID of the active project.
        thread_id: The thread that owns the file.
        kind: Source file kind: "upload" or "output".
        name: Source file name in the thread.
        shelf_name: Optional shelf display name. Empty uses the source name.
    """
    params = PromoteThreadFileParam(project_id=project_id, thread_id=thread_id, kind=kind, name=name, shelf_name=shelf_name)
    payload = {"thread_id": params.thread_id, "kind": params.kind, "name": params.name}
    if params.shelf_name:
        payload["shelf_name"] = params.shelf_name
    return await get_client().promote_thread_file_to_shelf(
        params.project_id, payload, get_user_token(), include_all_fields=ALLOW_ALL_AGGREGATE
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Attach Project Document To Thread", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
)
async def attach_project_document_to_thread(
    project_id: str,
    document_id: str,
    thread_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Copy a shelf document into a thread's uploads so the agent can read it.

    Args:
        project_id: The unique ID of the project that owns the document.
        document_id: The unique ID of the shelf document.
        thread_id: The target thread ID.
    """
    return await get_client().attach_project_document_to_thread(
        project_id, document_id, thread_id, get_user_token()
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Get Project Document Content", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def get_project_document_content(
    project_id: str,
    document_id: str,
    download: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """Read the content of a project shelf document.

    Args:
        project_id: The unique ID of the project that owns the document.
        document_id: The unique ID of the shelf document.
        download: Download the immutable original bytes instead of the inline preview. Defaults to False.
    """
    return await get_client().get_project_document_content(
        project_id, document_id, download=download, api_key=get_user_token()
    )


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Delete Project Document By Id", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def delete_project_document_by_id(
    project_id: str,
    document_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Move a project shelf document to the trash.

    Args:
        project_id: The unique ID of the project that owns the document.
        document_id: The unique ID of the shelf document to trash.
    """
    await get_client().delete_project_document_by_id(project_id, document_id, get_user_token())
    return {"deleted": True, "project_id": project_id, "document_id": document_id}


# =============================================================================
# Trash Tools
# =============================================================================

@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="List All Trash Documents", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def list_all_trash_documents(
    limit: int = 100,
    offset: int = 0,
    include_all_fields: bool = False,
    ctx: Context = None,
) -> dict[str, Any]:
    """List the caller's trashed project documents.

    Args:
        limit: Maximum number of documents. Defaults to 100.
        offset: Pagination offset. Defaults to 0.
        include_all_fields: Default False (common fields only). Set True for all fields.
    """
    data = await get_client().list_all_trash_documents(
        limit=limit,
        offset=offset,
        api_key=get_user_token(),
        include_all_fields=include_all_fields if ALLOW_ALL_AGGREGATE else False,
    )
    return {
        "items": json_to_toon(data.get("documents", [])),
        "total": data.get("total", 0),
        "limit": data.get("limit", limit),
        "offset": data.get("offset", offset),
    }


@mcp.tool(
    tags={"primary", "deerflow"}, annotations=ToolAnnotations(title="Restore Trash Document", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def restore_trash_document(
    document_id: str,
    project_id: str = "",
    ctx: Context = None,
) -> dict[str, Any]:
    """Restore one trashed project document into an active project.

    Args:
        document_id: The unique ID of the trashed document.
        project_id: Optional target project ID. Empty restores to the original project when it is still active.
    """
    return await get_client().restore_trash_document(
        document_id,
        project_id=project_id,
        api_key=get_user_token(),
        include_all_fields=ALLOW_ALL_AGGREGATE,
    )


@mcp.tool(
    tags={"advanced", "deerflow"}, annotations=ToolAnnotations(title="Purge Trash Document", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
)
async def purge_trash_document(
    document_id: str,
    ctx: Context = None,
) -> dict[str, Any]:
    """Permanently purge one trashed document.

    Args:
        document_id: The unique ID of the trashed document to purge.
    """
    await get_client().purge_trash_document(document_id, get_user_token())
    return {"purged": True, "document_id": document_id}


@mcp.tool(
    tags={"advanced", "deerflow"}, annotations=ToolAnnotations(title="Empty Trash", readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
)
async def empty_trash(ctx: Context = None) -> dict[str, Any]:
    """Permanently purge every trashed document of the caller."""
    return await get_client().empty_trash(get_user_token())


# =============================================================================
# System Tools
# =============================================================================

@mcp.tool(
    tags={"basic", "deerflow"}, annotations=ToolAnnotations(title="Check Server Status", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
)
async def check_server_status(ctx: Context = None) -> dict[str, Any]:
    """Check that the DeerFlow gateway is healthy."""
    return await get_client().check_server_status(get_user_token())


# =============================================================================
# Entry Point
# =============================================================================

def _validate_origin_url(value: str, name: str) -> None:
    """Validate that an env URL is an http(s) origin with a host."""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        print(
            f"ERROR: {name} must be an http(s) URL with a host, got: {value}",
            file=sys.stderr,
        )
        sys.exit(1)


def main():
    """Run the MCP server."""
    base_url = os.getenv("DEERFLOW_BASE_URL", "").strip()
    if not base_url:
        print("ERROR: DEERFLOW_BASE_URL environment variable is required", file=sys.stderr)
        print("Example: export DEERFLOW_BASE_URL=http://deerflow-gateway:8001", file=sys.stderr)
        sys.exit(1)
    _validate_origin_url(base_url, "DEERFLOW_BASE_URL")

    public_url = os.getenv("DEERFLOW_PUBLIC_URL", "").strip()
    if public_url:
        _validate_origin_url(public_url, "DEERFLOW_PUBLIC_URL")

    port_env = os.getenv("MCP_SERVER_PORT")
    if not port_env:
        print("ERROR: MCP_SERVER_PORT environment variable is required", file=sys.stderr)
        print("Example: export MCP_SERVER_PORT=9724", file=sys.stderr)
        sys.exit(1)

    host = "0.0.0.0"
    try:
        port = int(port_env)
    except ValueError:
        print(
            f"ERROR: MCP_SERVER_PORT must be an integer between 1 and 65535, got: {port_env}",
            file=sys.stderr,
        )
        sys.exit(1)
    if not 1 <= port <= 65535:
        print(
            f"ERROR: MCP_SERVER_PORT must be between 1 and 65535, got: {port}",
            file=sys.stderr,
        )
        sys.exit(1)
    path = "/mcp"
    if IS_STATEFUL:
        app = mcp.http_app(path=path)
    else:
        app = mcp.http_app(path=path, stateless_http=True)
    app = AuthMiddleware(app)
    print(f"Starting DeerFlow MCP server on http://{host}:{port}{path}")
    import uvicorn

    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
