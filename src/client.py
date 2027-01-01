import base64
import datetime as dt
import os
import re
from typing import Any, Optional
from urllib.parse import quote, urlparse

import httpx


# =============================================================================
# Common Fields — post-response field filtering
# =============================================================================
#
# Filtering is ALWAYS applied here, post-response, never via API query parameters.
# "thread", "thread_state" and "thread_goal" use dedicated filter helpers below
# because their primary identifier (title) is nested inside values/metadata.
# =============================================================================

COMMON_FIELDS: dict[str, set[str]] = {
    "thread": {"thread_id", "status", "unread", "execution_status", "url"},
    "thread_history": {"checkpoint_id", "parent_checkpoint_id", "next"},
    "thread_state": {"values", "next", "checkpoint_id", "parent_checkpoint_id"},
    "thread_goal": {"objective", "status", "continuation_count", "max_continuations"},
    "thread_branch": {"thread_id", "parent_thread_id", "branched_from_message_id", "url", "parent_url"},
    "run": {"run_id", "thread_id", "assistant_id", "status", "stop_reason", "total_tokens", "thread_url"},
    "run_message": {"seq", "event_type", "category", "content"},
    "run_event": {"seq", "event_type", "category"},
    "feedback": {"feedback_id", "run_id", "rating"},
    "workspace_changes": {"available", "summary", "files"},
    "project": {"id", "name", "status", "url"},
    "project_thread": {"thread_id", "display_name", "url"},
    "thread_file_group": {"thread_id", "display_name", "files", "url"},
    "project_document": {
        "id", "name", "size_bytes", "source_kind", "source_thread_id", "content_missing", "url",
    },
    "trash_document": {
        "id", "name", "size_bytes", "source_kind", "source_thread_id", "url",
    },
}


def _filter_fields(data: Any, common_set: set[str]) -> Any:
    """Filter a dict or list of dicts to only the common field set.
    Applied post-response — never touches the API request."""
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k in common_set}
    if isinstance(data, list):
        return [_filter_fields(item, common_set) for item in data]
    return data


def _filter_thread(data: Any) -> Any:
    """Filter thread record(s); derives title and project_id into the common set."""
    if isinstance(data, list):
        return [_filter_thread(item) for item in data]
    if not isinstance(data, dict):
        return data
    out = {k: v for k, v in data.items() if k in COMMON_FIELDS["thread"]}
    values = data.get("values") or {}
    if isinstance(values, dict):
        out["title"] = values.get("title", "")
    metadata = data.get("metadata") or {}
    if isinstance(metadata, dict):
        out["project_id"] = metadata.get("deerflow_project_id") or ""
    return out


def _filter_thread_state(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    values = data.get("values") or {}
    title = values.get("title", "") if isinstance(values, dict) else ""
    return {
        "values": {"title": title},
        "next": data.get("next", []),
        "checkpoint_id": data.get("checkpoint_id"),
        "parent_checkpoint_id": data.get("parent_checkpoint_id"),
    }


def _filter_goal(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    goal = data.get("goal")
    if isinstance(goal, dict):
        return {"goal": {k: v for k, v in goal.items() if k in COMMON_FIELDS["thread_goal"]}}
    return data


def _filter_branch(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k in COMMON_FIELDS["thread_branch"]}
    return data


def _filter_run(data: Any) -> Any:
    return _filter_fields(data, COMMON_FIELDS["run"])


def _filter_thread_files(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    groups = data.get("groups", [])
    return {
        "groups": _filter_fields(groups, COMMON_FIELDS["thread_file_group"]),
        "next_offset": data.get("next_offset"),
        "truncated": data.get("truncated", False),
    }


# =============================================================================
# Datetime helpers (Section 3I)
# =============================================================================

_ISO_DATETIME_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)$'
)
_RESPONSE_DATETIME_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$'
)


def _parse_iso_datetime(value: str) -> dt.datetime:
    if not isinstance(value, str) or not _ISO_DATETIME_RE.match(value):
        raise ValueError(
            f"Invalid datetime: {value}. Timezone offset is required. "
            "Must use format: 2026-06-22T15:00:00-04:00"
        )
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _normalize_datetime(value: str) -> str:
    """Validate ISO 8601 input with an explicit offset and return canonical UTC ISO 8601."""
    return _parse_iso_datetime(value).astimezone(dt.timezone.utc).isoformat()


def _denormalize_datetime(value: str) -> str:
    """Return timestamps as canonical ISO 8601 UTC with an explicit +00:00 offset."""
    if not _RESPONSE_DATETIME_RE.match(value):
        return value
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).isoformat()


def _denormalize_response(data: Any) -> Any:
    """Recursively convert UTC datetime strings in responses back to ISO 8601."""
    if isinstance(data, dict):
        return {k: _denormalize_response(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_denormalize_response(item) for item in data]
    if isinstance(data, str):
        return _denormalize_datetime(data)
    return data


class DeerFlowAPIError(Exception):
    """Error returned by the DeerFlow API."""

    def __init__(self, status_code: int, detail: Any):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"DeerFlow API error {status_code}: {detail}")


def _validate_http_url(value: str, name: str) -> None:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{name} must be an http(s) URL with a host, got: {value}")


class DeerFlowClient:
    """Client for DeerFlow API with auth passthrough."""

    def __init__(self, base_url: Optional[str] = None):
        raw = (base_url or os.getenv("DEERFLOW_BASE_URL", "")).strip().rstrip("/")
        if not raw:
            raise ValueError(
                "DeerFlow URL required. Set DEERFLOW_BASE_URL env var "
                "or pass base_url."
            )
        _validate_http_url(raw, "DEERFLOW_BASE_URL")
        # DEERFLOW_BASE_URL is the gateway root (e.g. http://deerflow-gateway:8001).
        # All DeerFlow API routes live under /api; tolerate a base URL that
        # already carries the /api suffix so both forms work.
        self.root_url = raw[:-4] if raw.endswith("/api") else raw
        self.base_url = f"{self.root_url}/api"
        # Public-facing URL used for generated links; falls back to the gateway root.
        public_url = os.getenv("DEERFLOW_PUBLIC_URL", "").strip().rstrip("/")
        if public_url:
            _validate_http_url(public_url, "DEERFLOW_PUBLIC_URL")
        self.public_url = public_url or self.root_url

    # -------------------------------------------------------------------------
    # Public URL helpers
    # -------------------------------------------------------------------------

    def _public_url(self, path: str) -> str:
        return f"{self.public_url}{path}"

    def _thread_url(self, thread_id: str, metadata: Optional[dict[str, Any]] = None) -> str:
        agent_name = metadata.get("agent_name") if isinstance(metadata, dict) else None
        encoded_thread = quote(str(thread_id), safe="")
        if isinstance(agent_name, str) and agent_name:
            return self._public_url(
                f"/workspace/agents/{quote(agent_name, safe='')}/chats/{encoded_thread}"
            )
        return self._public_url(f"/workspace/chats/{encoded_thread}")

    def _project_url(self, project_id: str) -> str:
        return self._public_url(f"/workspace/projects/{quote(str(project_id), safe='')}")

    def _absolutize_artifact_url(self, url: Any) -> Any:
        if isinstance(url, str) and url.startswith("/") and not url.startswith("//"):
            return self._public_url(url)
        return url

    def _replace_internal_urls(self, data: Any) -> Any:
        """Rewrite any internal gateway URL found in response data to the public URL."""
        if isinstance(data, dict):
            return {k: self._replace_internal_urls(v) for k, v in data.items()}
        if isinstance(data, list):
            return [self._replace_internal_urls(item) for item in data]
        if isinstance(data, str) and self.root_url and self.public_url != self.root_url:
            return data.replace(self.root_url, self.public_url)
        return data

    def _add_thread_urls(self, data: Any) -> Any:
        if isinstance(data, list):
            return [self._add_thread_urls(item) for item in data]
        if isinstance(data, dict) and data.get("thread_id"):
            out = dict(data)
            out["url"] = self._thread_url(out["thread_id"], out.get("metadata"))
            return out
        return data

    def _add_branch_urls(self, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if out.get("thread_id"):
            out["url"] = self._thread_url(out["thread_id"])
        if out.get("parent_thread_id"):
            out["parent_url"] = self._thread_url(out["parent_thread_id"])
        return out

    def _add_run_urls(self, data: Any) -> Any:
        if isinstance(data, list):
            return [self._add_run_urls(item) for item in data]
        if isinstance(data, dict):
            if "run_id" in data and "thread_id" in data and "status" in data and "assistant_id" in data:
                out = dict(data)
                out["thread_url"] = self._thread_url(out["thread_id"])
                return out
            return {k: self._add_run_urls(v) for k, v in data.items()}
        return data

    def _add_project_urls(self, data: Any) -> Any:
        if isinstance(data, list):
            return [self._add_project_urls(item) for item in data]
        if isinstance(data, dict):
            if "id" in data and "name" in data and "status" in data and "instructions" in data:
                out = dict(data)
                out["url"] = self._project_url(out["id"])
                return out
            return {k: self._add_project_urls(v) for k, v in data.items()}
        return data

    def _add_document_urls(self, data: Any, project_id: str) -> Any:
        if not project_id or not isinstance(data, dict):
            return data
        url = self._project_url(project_id)
        if isinstance(data.get("document"), dict):
            return {**data, "document": {**data["document"], "url": url}}
        if isinstance(data.get("documents"), list):
            return {
                **data,
                "documents": [
                    ({**d, "url": url} if isinstance(d, dict) else d)
                    for d in data["documents"]
                ],
            }
        return data

    def _add_thread_file_urls(self, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        groups = []
        for group in data.get("groups", []):
            if not isinstance(group, dict):
                groups.append(group)
                continue
            new_group = dict(group)
            if new_group.get("thread_id"):
                new_group["url"] = self._thread_url(new_group["thread_id"])
            if isinstance(new_group.get("files"), list):
                new_group["files"] = [
                    {**f, "artifact_url": self._absolutize_artifact_url(f.get("artifact_url"))}
                    if isinstance(f, dict) else f
                    for f in new_group["files"]
                ]
            groups.append(new_group)
        return {**data, "groups": groups}

    def _add_trash_urls(self, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        url = self._public_url("/workspace/trash")
        if isinstance(data.get("documents"), list):
            return {
                **data,
                "documents": [
                    ({**d, "url": url} if isinstance(d, dict) else d)
                    for d in data["documents"]
                ],
            }
        return data

    def _get_headers(self, api_key: Optional[str] = None, *, json_body: bool = True) -> dict[str, str]:
        headers: dict[str, str] = {}
        if json_body:
            headers["Content-Type"] = "application/json"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    async def request(
        self,
        method: str,
        path: str,
        api_key: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        url = f"{self.base_url}{path}"
        json_body = "files" not in kwargs
        headers = self._get_headers(api_key, json_body=json_body)
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
            if response.status_code >= 400:
                try:
                    body = response.json()
                    detail = body.get("detail", body) if isinstance(body, dict) else body
                except Exception:
                    detail = response.text[:2000]
                raise DeerFlowAPIError(response.status_code, detail)
            if response.status_code == 204:
                return {}
            if not response.content:
                return {}
            if response.headers.get("content-type", "").startswith("application/json"):
                return self._replace_internal_urls(response.json())
            return self._replace_internal_urls({"text": response.text})

    async def get(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("GET", path, api_key, **kwargs)

    async def post(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("POST", path, api_key, **kwargs)

    async def put(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("PUT", path, api_key, **kwargs)

    async def patch(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("PATCH", path, api_key, **kwargs)

    async def delete(self, path: str, api_key: Optional[str] = None, **kwargs: Any) -> Any:
        return await self.request("DELETE", path, api_key, **kwargs)

    # =========================================================================
    # System
    # =========================================================================

    async def check_server_status(self, api_key: Optional[str] = None) -> Any:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(f"{self.root_url}/health", headers=self._get_headers(api_key, json_body=False))
            if response.status_code >= 400:
                raise DeerFlowAPIError(response.status_code, response.text[:500])
            return response.json()

    # =========================================================================
    # Threads
    # =========================================================================

    async def list_all_threads(
        self,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
        query: str = "",
        archived: str = "all",
        project_id: str = "",
        status: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> Any:
        payload: dict[str, Any] = {"limit": limit, "offset": offset}
        if query:
            payload["query"] = query
        if archived == "archived":
            payload["archived"] = True
        elif archived == "unarchived":
            payload["archived"] = False
        if project_id:
            payload["project_id"] = project_id
        if status:
            payload["status"] = status
        data = await self.post("/threads/search", api_key, json=payload)
        data = self._add_thread_urls(data)
        if not include_all_fields:
            data = _filter_thread(data)
        return _denormalize_response(data)

    async def get_thread_by_id(
        self,
        thread_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/threads/{thread_id}", api_key)
        data = self._add_thread_urls(data)
        if not include_all_fields:
            data = _filter_thread(data)
        return _denormalize_response(data)

    async def create_thread(
        self,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post("/threads", api_key, json=payload)
        data = self._add_thread_urls(data)
        if not include_all_fields:
            data = _filter_thread(data)
        return _denormalize_response(data)

    async def update_thread(
        self,
        thread_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.patch(f"/threads/{thread_id}", api_key, json=payload)
        data = self._add_thread_urls(data)
        if not include_all_fields:
            data = _filter_thread(data)
        return _denormalize_response(data)

    async def delete_thread_by_id(
        self,
        thread_id: str,
        api_key: Optional[str] = None,
    ) -> Any:
        return await self.delete(f"/threads/{thread_id}", api_key)

    async def get_thread_state(
        self,
        thread_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/threads/{thread_id}/state", api_key)
        if not include_all_fields:
            data = _filter_thread_state(data)
        return _denormalize_response(data)

    async def update_thread_state(
        self,
        thread_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post(f"/threads/{thread_id}/state", api_key, json=payload)
        if not include_all_fields:
            data = _filter_thread_state(data)
        return _denormalize_response(data)

    async def get_thread_history(
        self,
        thread_id: str,
        limit: int = 10,
        before: str = "",
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        payload: dict[str, Any] = {"limit": limit}
        if before:
            payload["before"] = before
        data = await self.post(f"/threads/{thread_id}/history", api_key, json=payload)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["thread_history"])
        return _denormalize_response(data)

    async def branch_thread(
        self,
        thread_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post(f"/threads/{thread_id}/branches", api_key, json=payload)
        data = self._add_branch_urls(data)
        if not include_all_fields:
            data = _filter_branch(data)
        return _denormalize_response(data)

    async def get_thread_goal(
        self,
        thread_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/threads/{thread_id}/goal", api_key)
        if not include_all_fields:
            data = _filter_goal(data)
        return _denormalize_response(data)

    async def set_thread_goal(
        self,
        thread_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.put(f"/threads/{thread_id}/goal", api_key, json=payload)
        if not include_all_fields:
            data = _filter_goal(data)
        return _denormalize_response(data)

    async def clear_thread_goal(
        self,
        thread_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.delete(f"/threads/{thread_id}/goal", api_key)
        if not include_all_fields:
            data = _filter_goal(data)
        return _denormalize_response(data)

    async def move_thread(
        self,
        thread_id: str,
        project_id: str = "",
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post(
            f"/threads/{thread_id}/move",
            api_key,
            json={"project_id": project_id or None},
        )
        data = self._add_thread_urls(data)
        if not include_all_fields:
            data = _filter_thread(data)
        return _denormalize_response(data)

    # =========================================================================
    # Runs
    # =========================================================================

    async def list_all_runs(
        self,
        thread_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/threads/{thread_id}/runs", api_key)
        data = self._add_run_urls(data)
        if not include_all_fields:
            data = _filter_run(data)
        return _denormalize_response(data)

    async def list_runs_page(
        self,
        thread_id: str,
        limit: int = 50,
        before_created_at: str = "",
        before_run_id: str = "",
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if before_created_at:
            params["before_created_at"] = _normalize_datetime(before_created_at)
        if before_run_id:
            params["before_run_id"] = before_run_id
        data = await self.get(f"/threads/{thread_id}/runs/page", api_key, params=params)
        data = self._add_run_urls(data)
        if not include_all_fields and isinstance(data, dict):
            data = {
                **data,
                "data": _filter_run(data.get("data", [])),
            }
        return _denormalize_response(data)

    async def get_run_by_id(
        self,
        thread_id: str,
        run_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/threads/{thread_id}/runs/{run_id}", api_key)
        data = self._add_run_urls(data)
        if not include_all_fields:
            data = _filter_run(data)
        return _denormalize_response(data)

    async def create_run(
        self,
        thread_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post(f"/threads/{thread_id}/runs", api_key, json=payload)
        data = self._add_run_urls(data)
        if not include_all_fields:
            data = _filter_run(data)
        return _denormalize_response(data)

    async def cancel_run(
        self,
        thread_id: str,
        run_id: str,
        wait: bool = False,
        action: str = "interrupt",
        api_key: Optional[str] = None,
    ) -> Any:
        result = await self.post(
            f"/threads/{thread_id}/runs/{run_id}/cancel",
            api_key,
            params={"wait": wait, "action": action},
        )
        return {
            "cancelled": True,
            "thread_id": thread_id,
            "run_id": run_id,
            "action": action,
            "thread_url": self._thread_url(thread_id),
            "response": result,
        }

    async def list_run_messages(
        self,
        thread_id: str,
        run_id: str,
        limit: int = 50,
        before_seq: int = 0,
        after_seq: int = 0,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if before_seq:
            params["before_seq"] = before_seq
        if after_seq:
            params["after_seq"] = after_seq
        data = await self.get(f"/threads/{thread_id}/runs/{run_id}/messages", api_key, params=params)
        if not include_all_fields and isinstance(data, dict):
            data = {**data, "data": _filter_fields(data.get("data", []), COMMON_FIELDS["run_message"])}
        return _denormalize_response(data)

    async def list_run_messages_by_run_id(
        self,
        run_id: str,
        limit: int = 50,
        before_seq: int = 0,
        after_seq: int = 0,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if before_seq:
            params["before_seq"] = before_seq
        if after_seq:
            params["after_seq"] = after_seq
        data = await self.get(f"/runs/{run_id}/messages", api_key, params=params)
        if not include_all_fields and isinstance(data, dict):
            data = {**data, "data": _filter_fields(data.get("data", []), COMMON_FIELDS["run_message"])}
        return _denormalize_response(data)

    async def list_run_events(
        self,
        thread_id: str,
        run_id: str,
        event_types: str = "",
        task_id: str = "",
        limit: int = 500,
        after_seq: int = 0,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if event_types:
            params["event_types"] = event_types
        if task_id:
            params["task_id"] = task_id
        if after_seq:
            params["after_seq"] = after_seq
        data = await self.get(f"/threads/{thread_id}/runs/{run_id}/events", api_key, params=params)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["run_event"])
        return _denormalize_response(data)

    async def get_run_workspace_changes(
        self,
        thread_id: str,
        run_id: str,
        include_files: bool = True,
        include_diff: bool = True,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        params = {"include_files": include_files, "include_diff": include_diff}
        data = await self.get(
            f"/threads/{thread_id}/runs/{run_id}/workspace-changes", api_key, params=params
        )
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["workspace_changes"])
        return _denormalize_response(data)

    async def get_run_feedback(
        self,
        run_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/runs/{run_id}/feedback", api_key)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["feedback"])
        return _denormalize_response(data)

    async def prepare_regenerate_run(
        self,
        thread_id: str,
        message_id: str,
        api_key: Optional[str] = None,
    ) -> Any:
        data = await self.post(
            f"/threads/{thread_id}/runs/regenerate/prepare",
            api_key,
            json={"message_id": message_id},
        )
        return _denormalize_response(data)

    async def prepare_edit_regenerate_run(
        self,
        thread_id: str,
        human_message_id: str,
        replacement_text: str,
        api_key: Optional[str] = None,
    ) -> Any:
        data = await self.post(
            f"/threads/{thread_id}/runs/edit-regenerate/prepare",
            api_key,
            json={"human_message_id": human_message_id, "replacement_text": replacement_text},
        )
        return _denormalize_response(data)

    # =========================================================================
    # Projects
    # =========================================================================

    async def list_all_projects(
        self,
        status: str = "all",
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        params: dict[str, Any] = {}
        if status in ("active", "archived"):
            params["status"] = status
        data = await self.get("/projects", api_key, params=params or None)
        data = self._add_project_urls(data)
        if not include_all_fields and isinstance(data, dict):
            data = {**data, "projects": _filter_fields(data.get("projects", []), COMMON_FIELDS["project"])}
        return _denormalize_response(data)

    async def get_projects_config(self, api_key: Optional[str] = None) -> Any:
        return await self.get("/projects/config", api_key)

    async def get_project_by_id(
        self,
        project_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/projects/{project_id}", api_key)
        data = self._add_project_urls(data)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["project"])
        return _denormalize_response(data)

    async def create_project(
        self,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post("/projects", api_key, json=payload)
        data = self._add_project_urls(data)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["project"])
        return _denormalize_response(data)

    async def update_project(
        self,
        project_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.patch(f"/projects/{project_id}", api_key, json=payload)
        data = self._add_project_urls(data)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["project"])
        return _denormalize_response(data)

    async def delete_project_by_id(self, project_id: str, api_key: Optional[str] = None) -> Any:
        return await self.delete(f"/projects/{project_id}", api_key)

    async def archive_project(
        self,
        project_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post(f"/projects/{project_id}/archive", api_key)
        data = self._add_project_urls(data)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["project"])
        return _denormalize_response(data)

    async def restore_project(
        self,
        project_id: str,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post(f"/projects/{project_id}/restore", api_key)
        data = self._add_project_urls(data)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["project"])
        return _denormalize_response(data)

    async def list_project_threads(
        self,
        project_id: str,
        limit: int = 100,
        offset: int = 0,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/projects/{project_id}/threads", api_key, params={"limit": limit, "offset": offset})
        data = self._add_thread_urls(data)
        if not include_all_fields:
            data = _filter_fields(data, COMMON_FIELDS["project_thread"])
        return _denormalize_response(data)

    async def list_project_thread_files(
        self,
        project_id: str,
        offset: int = 0,
        thread_limit: int = 20,
        file_limit: int = 50,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        params = {"offset": offset, "thread_limit": thread_limit, "file_limit": file_limit}
        data = await self.get(f"/projects/{project_id}/thread-files", api_key, params=params)
        data = self._add_thread_file_urls(data)
        if not include_all_fields:
            data = _filter_thread_files(data)
        return _denormalize_response(data)

    # =========================================================================
    # Project Documents
    # =========================================================================

    async def list_all_project_documents(
        self,
        project_id: str,
        limit: int = 100,
        offset: int = 0,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get(f"/projects/{project_id}/documents", api_key, params={"limit": limit, "offset": offset})
        data = self._add_document_urls(data, project_id)
        if not include_all_fields and isinstance(data, dict):
            data = {
                **data,
                "documents": _filter_fields(data.get("documents", []), COMMON_FIELDS["project_document"]),
            }
        return _denormalize_response(data)

    async def upload_project_document(
        self,
        project_id: str,
        filename: str,
        content: str,
        name: str = "",
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        form: dict[str, Any] = {}
        if name:
            form["name"] = name
        files = {"file": (filename, content.encode("utf-8"), "application/octet-stream")}
        data = await self.post(f"/projects/{project_id}/documents", api_key, files=files, data=form)
        data = self._add_document_urls(data, project_id)
        if not include_all_fields and isinstance(data, dict) and isinstance(data.get("document"), dict):
            data = {
                **data,
                "document": _filter_fields(data["document"], COMMON_FIELDS["project_document"]),
            }
        return _denormalize_response(data)

    async def promote_thread_file_to_shelf(
        self,
        project_id: str,
        payload: dict[str, Any],
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.post(f"/projects/{project_id}/documents/from-thread", api_key, json=payload)
        data = self._add_document_urls(data, project_id)
        if not include_all_fields and isinstance(data, dict) and isinstance(data.get("document"), dict):
            data = {
                **data,
                "document": _filter_fields(data["document"], COMMON_FIELDS["project_document"]),
            }
        return _denormalize_response(data)

    async def attach_project_document_to_thread(
        self,
        project_id: str,
        document_id: str,
        thread_id: str,
        api_key: Optional[str] = None,
    ) -> Any:
        data = await self.post(
            f"/projects/{project_id}/documents/{document_id}/attach-to-thread/{thread_id}", api_key
        )
        if isinstance(data, dict) and "artifact_url" in data:
            data = {**data, "artifact_url": self._absolutize_artifact_url(data["artifact_url"])}
        return _denormalize_response(data)

    async def get_project_document_content(
        self,
        project_id: str,
        document_id: str,
        download: bool = False,
        api_key: Optional[str] = None,
    ) -> Any:
        url = f"{self.base_url}/projects/{project_id}/documents/{document_id}/content"
        headers = self._get_headers(api_key, json_body=False)
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.get(url, headers=headers, params={"download": download})
            if response.status_code >= 400:
                try:
                    body = response.json()
                    detail = body.get("detail", body) if isinstance(body, dict) else body
                except Exception:
                    detail = response.text[:2000]
                raise DeerFlowAPIError(response.status_code, detail)
            content_type = response.headers.get("content-type", "application/octet-stream")
            is_text = content_type.startswith("text/") or "json" in content_type or "xml" in content_type
            if is_text:
                return {"content_type": content_type, "encoding": "text", "content": response.text}
            return {
                "content_type": content_type,
                "encoding": "base64",
                "content": base64.b64encode(response.content).decode("ascii"),
            }

    async def delete_project_document_by_id(
        self,
        project_id: str,
        document_id: str,
        api_key: Optional[str] = None,
    ) -> Any:
        return await self.delete(f"/projects/{project_id}/documents/{document_id}", api_key)

    # =========================================================================
    # Trash
    # =========================================================================

    async def list_all_trash_documents(
        self,
        limit: int = 100,
        offset: int = 0,
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        data = await self.get("/trash/documents", api_key, params={"limit": limit, "offset": offset})
        data = self._add_trash_urls(data)
        if not include_all_fields and isinstance(data, dict):
            data = {
                **data,
                "documents": _filter_fields(data.get("documents", []), COMMON_FIELDS["trash_document"]),
            }
        return _denormalize_response(data)

    async def restore_trash_document(
        self,
        document_id: str,
        project_id: str = "",
        api_key: Optional[str] = None,
        include_all_fields: bool = False,
    ) -> Any:
        kwargs: dict[str, Any] = {}
        if project_id:
            kwargs["json"] = {"project_id": project_id}
        data = await self.post(f"/trash/documents/{document_id}/restore", api_key, **kwargs)
        data = self._add_document_urls(data, project_id)
        if not include_all_fields and isinstance(data, dict) and isinstance(data.get("document"), dict):
            data = {
                **data,
                "document": _filter_fields(data["document"], COMMON_FIELDS["project_document"]),
            }
        return _denormalize_response(data)

    async def purge_trash_document(self, document_id: str, api_key: Optional[str] = None) -> Any:
        return await self.post(f"/trash/documents/{document_id}/purge", api_key)

    async def empty_trash(self, api_key: Optional[str] = None) -> Any:
        return await self.post("/trash/purge", api_key)
