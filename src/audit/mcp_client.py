"""SSE/TOON-aware MCP JSON-RPC client for the DeerFlow semantic audit.

Talks to the live Streamable HTTP endpoint exactly like an external consumer.
Never imports server implementation code to compute expected values.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx
from toon_mcp import toon_to_json


class AuditError(AssertionError):
    """Raised when a tool response violates an expectation."""


def token_from_env() -> str:
    for name in ("API_KEY", "DEERFLOW_API_KEY"):
        value = os.getenv(name, "").strip()
        if value:
            return value
    return ""


def _parse_sse(body: str) -> list[dict[str, Any]]:
    """Parse SSE frames, tolerating CRLF and multi-line data payloads."""
    messages: list[dict[str, Any]] = []
    data_lines: list[str] = []
    for line in body.replace("\r", "").splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line == "" and data_lines:
            payload = "\n".join(data_lines)
            data_lines = []
            try:
                messages.append(json.loads(payload))
            except json.JSONDecodeError:
                continue
    if data_lines:
        try:
            messages.append(json.loads("\n".join(data_lines)))
        except json.JSONDecodeError:
            pass
    return messages


def decode_value(raw: Any) -> Any:
    """Decode a TOON (or JSON-encoded string) value; leave other values."""
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, (dict, list)):
                return parsed
        except Exception:
            pass
        try:
            return toon_to_json(raw)
        except Exception as exc:
            raise AuditError(f"value is not valid TOON/JSON ({exc}); raw={raw!r}") from exc
    return raw


class ToolCall:
    """One ``tools/call`` result plus decoded payload helpers."""

    def __init__(self, name: str, arguments: dict[str, Any],
                 result: dict[str, Any] | None, elapsed: float):
        self.name = name
        self.arguments = arguments
        self.result = result or {}
        self.elapsed = elapsed
        self.is_error = bool(self.result.get("isError"))
        content = self.result.get("content") or []
        texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        self.text = "\n".join(texts).strip()
        structured = self.result.get("structuredContent")
        self.data: dict[str, Any] = structured if isinstance(structured, dict) else {}
        if not self.data and self.text:
            try:
                parsed = decode_value(self.text)
                if isinstance(parsed, dict):
                    self.data = parsed
                elif isinstance(parsed, list):
                    self.data = {"items": parsed}
            except AuditError:
                pass

    @property
    def error(self) -> str:
        if self.text:
            return self.text
        if "error" in self.result:
            return str(self.result["error"])
        return "unknown tool error"

    def raw_field(self, field: str) -> Any:
        if not isinstance(self.data, dict):
            raise AuditError(f"{self.name}: response is {type(self.data).__name__}, expected dict")
        if field not in self.data:
            raise AuditError(f"{self.name}: response is missing {field!r}: {list(self.data)}")
        return decode_value(self.data[field])

    def items(self, field: str = "items") -> list[Any]:
        raw = self.raw_field(field)
        if not isinstance(raw, list):
            raise AuditError(
                f"{self.name}: {field} is {type(raw).__name__}, expected list; raw={raw!r}"
            )
        return raw

    def to_check(self) -> dict[str, Any]:
        return {
            "tool": self.name,
            "args": self.arguments,
            "elapsed": round(self.elapsed, 3),
            "is_error": self.is_error,
            "text": self.text[:4000],
            "data": self.data,
        }


class AuditClient:
    """Synchronous MCP JSON-RPC client with SSE and session support."""

    def __init__(self, url: str | None = None, token: str | None = None,
                 timeout: float = 120.0, require_token: bool = True):
        self.url = (
            url
            or os.getenv("MCP_URL")
            or f"http://localhost:{os.getenv('MCP_SERVER_PORT', '9724')}/mcp"
        )
        self.token = token if token is not None else token_from_env()
        if require_token and not self.token:
            raise SystemExit("Set API_KEY before running the live audit.")
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"
        self.client = httpx.Client(timeout=timeout)
        self._id = 0
        self._session_id = ""
        self._tools: list[dict[str, Any]] | None = None
        self._initialize()

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = dict(self.headers)
        if self._session_id:
            headers["mcp-session-id"] = self._session_id
        response = self.client.post(self.url, headers=headers, json=payload)
        session_id = response.headers.get("mcp-session-id")
        if session_id:
            self._session_id = session_id
        response.raise_for_status()
        if not response.content or response.status_code == 202:
            return {}
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            messages = _parse_sse(response.text)
            if not messages:
                return {}
            wanted = payload.get("id")
            for message in messages:
                if message.get("id") == wanted:
                    return message
            return messages[0]
        try:
            data = response.json()
        except ValueError:
            return {}
        if isinstance(data, list):
            return data[0] if data else {}
        return data

    def _initialize(self) -> None:
        self._post({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "deerflow-mcp-audit", "version": "1.0"},
            },
        })
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> ToolCall:
        self._id += 1
        started = time.perf_counter()
        data = self._post({
            "jsonrpc": "2.0",
            "id": self._id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })
        elapsed = time.perf_counter() - started
        if "error" in data:
            raise AuditError(f"{name}: JSON-RPC error: {data['error']}")
        return ToolCall(name, arguments or {}, data.get("result"), elapsed)

    def tools(self) -> list[dict[str, Any]]:
        if self._tools is None:
            self._id += 1
            data = self._post({
                "jsonrpc": "2.0",
                "id": self._id,
                "method": "tools/list",
                "params": {},
            })
            self._tools = (data.get("result") or {}).get("tools", [])
        return self._tools

    def tool_names(self) -> set[str]:
        return {tool.get("name", "") for tool in self.tools()}

    def close(self) -> None:
        self.client.close()
