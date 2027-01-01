"""Scenario registration, result collection, safety guards and cleanup."""

from __future__ import annotations

import re
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .mcp_client import AuditClient, AuditError, ToolCall

REGISTRY: list["ScenarioDef"] = []

MUTATING_PREFIXES = (
    "delete_", "update_", "remove_", "bulk_", "set_", "merge_", "reassign_",
    "dismiss_", "empty_", "restore_", "tag_", "untag_", "add_", "share_",
    "scan_", "run_", "create_", "upload_", "copy_", "link_", "unlink_",
    "replace_", "duplicate_", "reorder_", "export_", "hide_", "show_",
    "unshare_", "clear_", "purge_", "cancel_", "attach_", "promote_",
    "move_", "archive_", "branch_",
)
TARGET_KEYS = {
    "id", "ids", "thread_id", "project_id", "document_id", "run_id",
    "message_id", "message_ids", "human_message_id", "task_id",
}
CLEANUP_BENIGN_NEEDLES = (
    "404", "not found", "does not exist", "already deleted",
)


def mutating_tool_names(tools: list[dict[str, Any]]) -> set[str]:
    """Tool names whose annotations declare readOnlyHint=False."""
    names: set[str] = set()
    for tool in tools:
        name = str(tool.get("name") or "")
        annotations = tool.get("annotations") or {}
        if name and annotations.get("readOnlyHint") is False:
            names.add(name)
    return names


IMPLICIT_SCOPE_TOOLS: set[str] = set()


@dataclass
class ScenarioDef:
    domain: str
    name: str
    tools: tuple[str, ...]
    fn: Callable[["Scenario"], None]


def scenario(domain: str, name: str, tools: list[str] | tuple[str, ...]):
    def decorator(fn: Callable[["Scenario"], None]):
        REGISTRY.append(ScenarioDef(domain, name, tuple(tools), fn))
        return fn

    return decorator


@dataclass
class Result:
    domain: str
    scenario: str
    label: str
    tool: str
    status: str
    detail: str = ""
    elapsed: float = 0.0
    args: dict[str, Any] = field(default_factory=dict)


class Run:
    def __init__(self, clients: dict[str, AuditClient], adapter: Any,
                 domains: set[str] | None = None,
                 run_id: str | None = None):
        self.clients = clients
        self.adapter = adapter
        self.domains = domains
        self.run_id = run_id or uuid.uuid4().hex[:8]
        self._mutating_tools: set[str] | None = None
        self.results: list[Result] = []
        self.failures = 0
        self.skips = 0
        self.tools_called: set[str] = set()
        self.declared_tools: set[str] = set()
        self.skipped_tools: dict[str, str] = {}
        self.owned_ids: set[str] = set()
        self.allowed_values: set[str] = set()
        self.warnings: list[str] = []
        self.tenant: dict[str, Any] = {}
        self.workspace_id: str = ""

    @property
    def client(self) -> AuditClient:
        return self.clients["primary"]

    def is_mutating_tool(self, tool: str) -> bool:
        if self._mutating_tools is None:
            try:
                self._mutating_tools = mutating_tool_names(self.client.tools())
            except Exception:
                self._mutating_tools = set()
        return tool in self._mutating_tools or tool.startswith(MUTATING_PREFIXES)

    def own(self, *values: Any) -> str:
        first = ""
        for value in values:
            text = str(value).strip()
            if not text:
                continue
            if first == "":
                first = text
            self.owned_ids.add(text)
        return first

    def record(self, domain: str, scenario_name: str, label: str,
               tool: str, status: str, detail: str = "", elapsed: float = 0.0,
               args: dict[str, Any] | None = None) -> None:
        self.results.append(Result(
            domain=domain, scenario=scenario_name, label=label, tool=tool,
            status=status, detail=detail, elapsed=elapsed, args=args or {},
        ))
        if status == "FAIL":
            self.failures += 1
        elif status == "SKIP":
            self.skips += 1

    def scenarios(self) -> list[ScenarioDef]:
        selected = [
            sc for sc in REGISTRY
            if self.domains is None or sc.domain in self.domains
        ]
        order: dict[str, int] = {}
        for index, sc in enumerate(REGISTRY):
            order.setdefault(sc.domain, index)
        selected.sort(key=lambda sc: (order.get(sc.domain, 0), sc.name))
        return selected

    def run(self) -> None:
        for definition in self.scenarios():
            self.declared_tools.update(definition.tools)
            scenario = Scenario(self, definition)
            try:
                with scenario:
                    definition.fn(scenario)
            except Exception as exc:
                self.record(
                    definition.domain, definition.name, "scenario aborted",
                    "", "FAIL",
                    f"{type(exc).__name__}: {exc}\n"
                    f"{traceback.format_exc(limit=4)}",
                )


class Scenario:
    def __init__(self, run: Run, definition: ScenarioDef):
        self.run = run
        self.definition = definition
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", f"{definition.domain}-{definition.name}")
        self.prefix = f"MCPAudit-{run.run_id}-{safe}"
        self.cleanups: list[tuple[str, dict[str, Any]]] = []
        self.cleanup_fns: list[Callable[[], Any]] = []
        self.failed = False

    def __enter__(self) -> "Scenario":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._run_cleanups()
        return False

    def _record(self, label: str, tool: str, status: str,
                detail: str = "", elapsed: float = 0.0,
                args: dict[str, Any] | None = None) -> None:
        if status == "FAIL":
            self.failed = True
        self.run.record(
            self.definition.domain, self.definition.name, label, tool,
            status, detail, elapsed, args,
        )

    def fixture(self, suffix: str = "") -> str:
        value = f"{self.prefix}-{suffix}" if suffix else self.prefix
        return value[:200]

    def own(self, *values: Any) -> str:
        return self.run.own(*values)

    def allow(self, *values: Any) -> None:
        for value in values:
            if value is not None and str(value).strip():
                self.run.allowed_values.add(str(value))

    def cleanup(self, tool: str, args: dict[str, Any]) -> None:
        self.cleanups.append((tool, args))

    def cleanup_fn(self, fn: Callable[[], Any]) -> None:
        self.cleanup_fns.append(fn)

    def _run_cleanups(self) -> None:
        for fn in reversed(self.cleanup_fns):
            try:
                fn()
            except Exception as exc:
                self._record("cleanup failed", "", "FAIL", f"{type(exc).__name__}: {exc}")
        for tool, args in reversed(self.cleanups):
            try:
                call = self.run.client.call(tool, args)
                self.run.tools_called.add(tool)
                if call.is_error:
                    benign = any(
                        needle in call.error.lower()
                        for needle in CLEANUP_BENIGN_NEEDLES
                    )
                    if not benign:
                        self._record(f"cleanup {tool}", tool, "FAIL", call.error,
                                     call.elapsed, args)
                else:
                    self._record(f"cleanup {tool}", tool, "PASS", "", call.elapsed, args)
            except Exception as exc:
                self._record(f"cleanup {tool}", tool, "FAIL",
                             f"{type(exc).__name__}: {exc}", 0.0, args)

    def _collect_targets(self, args: dict[str, Any]) -> list[str]:
        targets: list[str] = []
        for key, value in args.items():
            if key not in TARGET_KEYS:
                continue
            if isinstance(value, str):
                targets.append(value)
            elif isinstance(value, (int, float)):
                targets.append(str(value))
            elif isinstance(value, list):
                targets.extend(str(item) for item in value)
        return targets

    def _guard(self, tool: str, args: dict[str, Any]) -> None:
        if not self.run.is_mutating_tool(tool):
            return
        for target in self._collect_targets(args):
            if not target:
                continue
            if target in self.run.owned_ids or target in self.run.allowed_values:
                continue
            raise AuditError(
                f"{tool}: refusing to mutate {target!r}; it was not created by "
                f"this audit run and is not allowlisted."
            )

    def _call_client(self, account: str) -> AuditClient:
        client = self.run.clients.get(account)
        if client is None:
            raise AuditError(f"no client for account {account!r}")
        return client

    def call(self, label: str, tool: str, args: dict[str, Any] | None = None,
             required: bool = True, account: str = "primary") -> ToolCall:
        args = args or {}
        self._guard(tool, args)
        call = self._call_client(account).call(tool, args)
        self.run.tools_called.add(tool)
        if call.is_error:
            if required:
                self._record(label, tool, "FAIL", call.error, call.elapsed, args)
                raise AuditError(f"{tool}: {call.error}")
            self._record(label, tool, "FAIL", call.error, call.elapsed, args)
        else:
            self._record(label, tool, "PASS", "", call.elapsed, args)
        return call

    def call_any(self, label: str, tool: str,
                 args: dict[str, Any] | None = None,
                 account: str = "primary") -> ToolCall:
        return self.call(label, tool, args, required=False, account=account)

    def expect_error(self, label: str, tool: str,
                     args: dict[str, Any] | None = None,
                     contains: tuple[str, ...] = ("404", "not found",
                                                  "does not exist", "bad request",
                                                  "400", "422", "must be", "Validation"),
                     account: str = "primary") -> ToolCall:
        args = args or {}
        self._guard(tool, args)
        call = self._call_client(account).call(tool, args)
        self.run.tools_called.add(tool)
        lowered = call.error.lower()
        needles = tuple(needle.lower() for needle in contains)
        ok = call.is_error and any(needle in lowered for needle in needles)
        self._record(
            label, tool, "PASS" if ok else "FAIL",
            "" if ok else f"expected error containing {contains}, got is_error={call.is_error} text={call.error[:500]}",
            call.elapsed, args,
        )
        return call

    def skip(self, label: str, tool: str, reason: str) -> None:
        if tool:
            self.run.skipped_tools[tool] = reason
        self._record(label, tool, "SKIP", reason)
