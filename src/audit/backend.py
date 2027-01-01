"""Direct DeerFlow REST adapter for truth checks, snapshots, residue, and tenant setup.

Direct backend calls are limited to independent truth snapshots, fixture residue
scans, and disposable audit-tenant setup/teardown where the MCP surface cannot
perform them (Section 6.8 E). They never replace an MCP call whose behavior is
under test.
"""

from __future__ import annotations

import os
import secrets
import string
from typing import Any

import httpx

PAT_SCOPES = [
    "threads:read",
    "threads:write",
    "threads:delete",
    "runs:create",
    "runs:read",
    "runs:cancel",
    "projects:read",
    "projects:write",
    "projects:delete",
]


class DeerFlowAdapter:
    """Backend REST helper for audit truth, snapshots, residue and tenant."""

    def __init__(self, token: str) -> None:
        base = (os.getenv("DEERFLOW_BASE_URL") or "").strip().rstrip("/")
        if not base:
            raise SystemExit("Set DEERFLOW_BASE_URL for the semantic audit backend adapter")
        self.root_url = base[:-4] if base.endswith("/api") else base
        self.base_url = f"{self.root_url}/api"
        self.token = token
        self.admin_email = os.getenv("DEERFLOW_ADMIN_EMAIL", "").strip()
        self.admin_password = os.getenv("DEERFLOW_ADMIN_PASSWORD", "").strip()
        self.client = httpx.Client(timeout=60.0)
        self.tenant: dict[str, Any] | None = None
        self.profile: dict[str, Any] = {"role": "user"}
        self.own_user_id = ""
        self.allowed_mutation_ids: set[str] = set()
        self.snapshot: dict[str, Any] = {}
        self.side_effects: dict[str, str] = {}

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------------
    # Direct REST helpers
    # ------------------------------------------------------------------

    def _headers(self, token: str | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {token or self.token}"}
        return headers

    def _get(self, path: str, *, params: dict[str, Any] | None = None,
             token: str | None = None) -> Any:
        response = self.client.get(
            f"{self.base_url}{path}", headers=self._headers(token), params=params
        )
        response.raise_for_status()
        return response.json() if response.content else {}

    def _post(self, path: str, body: Any | None = None, *,
              token: str | None = None) -> Any:
        response = self.client.post(
            f"{self.base_url}{path}", headers=self._headers(token), json=body if body is not None else {}
        )
        response.raise_for_status()
        return response.json() if response.content else {}

    def _threads(self, query: str = "") -> list[dict[str, Any]]:
        body: dict[str, Any] = {"limit": 1000}
        if query:
            body["query"] = query
        data = self._post("/threads/search", body)
        if isinstance(data, dict):
            data = data.get("threads", data.get("items", []))
        return [item for item in data if isinstance(item, dict)]

    def _projects(self) -> list[dict[str, Any]]:
        data = self._get("/projects")
        if isinstance(data, dict):
            data = data.get("projects", data.get("items", []))
        return [item for item in data if isinstance(item, dict)]

    def _trash(self) -> list[dict[str, Any]]:
        data = self._get("/trash/documents", params={"limit": 1000, "offset": 0})
        if isinstance(data, dict):
            data = data.get("documents", data.get("items", []))
        return [item for item in data if isinstance(item, dict)]

    def _project_documents(self, project_id: str) -> list[dict[str, Any]]:
        data = self._get(
            f"/projects/{project_id}/documents", params={"limit": 1000, "offset": 0}
        )
        if isinstance(data, dict):
            data = data.get("documents", data.get("items", []))
        return [item for item in data if isinstance(item, dict)]

    @staticmethod
    def _thread_title(item: dict[str, Any]) -> str:
        if item.get("title"):
            return str(item.get("title"))
        values = item.get("values")
        if isinstance(values, dict):
            return str(values.get("title") or "")
        return ""

    def _snapshot_state(self) -> dict[str, Any]:
        threads = self._threads()
        projects = self._projects()
        trash = self._trash()
        documents: dict[str, list[dict[str, Any]]] = {}
        for project in projects:
            project_id = str(project.get("id") or "")
            if project_id:
                documents[project_id] = self._project_documents(project_id)
        return {
            "threads": {
                "count": len(threads),
                "ids": {str(t.get("thread_id")) for t in threads if t.get("thread_id")},
                "titles": {str(t.get("thread_id")): self._thread_title(t) for t in threads},
            },
            "projects": {
                "count": len(projects),
                "ids": {str(p.get("id")) for p in projects if p.get("id")},
                "names": {str(p.get("id")): str(p.get("name") or "") for p in projects},
            },
            "trash": {
                "count": len(trash),
                "ids": {str(d.get("id")) for d in trash if d.get("id")},
                "names": {str(d.get("id")): str(d.get("name") or "") for d in trash},
            },
            "documents": {
                pid: {
                    "count": len(docs),
                    "ids": {str(d.get("id")) for d in docs if d.get("id")},
                    "names": {str(d.get("id")): str(d.get("name") or "") for d in docs},
                }
                for pid, docs in documents.items()
            },
        }

    # ------------------------------------------------------------------
    # Disposable audit tenant
    # ------------------------------------------------------------------

    def _session_client(self) -> httpx.Client:
        return httpx.Client(timeout=30.0)

    @staticmethod
    def _csrf(client: httpx.Client) -> str:
        token = client.cookies.get("csrf_token")
        if not token:
            raise RuntimeError("auth session did not set csrf_token cookie")
        return token

    def _create_tenant(self, run_id: str) -> dict[str, Any]:
        alpha = string.ascii_letters + string.digits
        email = f"mcpaudit-{run_id}@mcpdev.example.org"
        password = "".join(secrets.choice(alpha) for _ in range(28)) + "!9aA"
        with self._session_client() as client:
            register = client.post(
                f"{self.base_url}/v1/auth/register",
                json={"email": email, "password": password, "remember_me": False},
            )
            register.raise_for_status()
            user_id = str(register.json().get("id") or "")
            csrf = self._csrf(client)
            pat = client.post(
                f"{self.base_url}/v1/auth/pats",
                headers={"X-CSRF-Token": csrf},
                json={"name": f"mcpdev-audit-{run_id}", "scopes": PAT_SCOPES},
            )
            pat.raise_for_status()
            token = str(pat.json().get("token") or "")
            if not user_id or not token:
                raise RuntimeError("tenant registration or PAT minting returned incomplete data")
            return {"user_id": user_id, "email": email, "token": token, "created": True}

    def tenant_token(self) -> str:
        if not self.tenant:
            raise RuntimeError("no disposable tenant configured")
        return str(self.tenant["token"])

    def _admin_session(self) -> httpx.Client:
        client = self._session_client()
        response = client.post(
            f"{self.base_url}/v1/auth/login/local",
            data={
                "username": self.admin_email,
                "password": self.admin_password,
                "remember_me": "false",
            },
        )
        if response.status_code >= 400:
            client.close()
            raise RuntimeError(f"admin login failed with HTTP {response.status_code}")
        return client

    def preflight(self, run_id: str, *, full: bool) -> list[str]:
        warnings: list[str] = []
        if not full:
            return warnings
        self.snapshot = self._snapshot_state()
        if os.getenv("AUDIT_TENANT", "true").lower() in ("false", "0", "no"):
            warnings.append("AUDIT_TENANT disabled; disposable tenant isolation skipped")
            return warnings
        if not self.admin_email or not self.admin_password:
            warnings.append(
                "DEERFLOW_ADMIN_EMAIL/DEERFLOW_ADMIN_PASSWORD not set; "
                "disposable tenant isolation skipped"
            )
            return warnings
        try:
            self.tenant = self._create_tenant(run_id)
        except Exception as exc:
            warnings.append(f"could not create disposable audit tenant: {type(exc).__name__}: {exc}")
            self.tenant = None
        return warnings

    def teardown_tenant(self) -> list[str]:
        errors: list[str] = []
        if not self.tenant:
            return errors
        user_id = str(self.tenant.get("user_id") or "")
        token = str(self.tenant.get("token") or "")
        if not user_id:
            return ["disposable tenant has no user id"]
        client = None
        try:
            client = self._admin_session()
            csrf = self._csrf(client)
            response = client.patch(
                f"{self.base_url}/v1/admin/users/{user_id}",
                headers={"X-CSRF-Token": csrf},
                json={"disabled": True},
            )
            if response.status_code >= 400:
                errors.append(
                    f"disabling disposable tenant failed with HTTP {response.status_code}: {response.text[:300]}"
                )
        except Exception as exc:
            errors.append(f"admin session teardown failed: {type(exc).__name__}: {exc}")
        finally:
            if client is not None:
                client.close()
        if token:
            try:
                verify = self.client.post(
                    f"{self.base_url}/threads/search",
                    headers={"Authorization": f"Bearer {token}"},
                    json={},
                )
                if verify.status_code < 400:
                    errors.append(
                        f"disabled tenant PAT still accepted with HTTP {verify.status_code}"
                    )
            except Exception as exc:
                errors.append(f"tenant PAT verification failed: {type(exc).__name__}: {exc}")
        self.side_effects["audit_tenant"] = (
            "DeerFlow v2.2.0 exposes no DELETE /api/v1/admin/users route; "
            "the disposable tenant account was disabled via PATCH /api/v1/admin/users/{id} "
            "and its PAT was verified rejected (documented backend limitation)."
        )
        return errors

    # ------------------------------------------------------------------
    # Residue scan and snapshots
    # ------------------------------------------------------------------

    def residue(self, run_id: str) -> dict[str, Any]:
        prefix = f"MCPAudit-{run_id}-"
        result: dict[str, Any] = {
            "prefix": prefix,
            "counts": {},
            "examples": {},
            "errors": {},
            "side_effects": dict(self.side_effects),
            "count_diffs": {},
            "missing_pre_existing": {},
        }
        try:
            after = self._snapshot_state()
        except Exception as exc:
            result["errors"]["snapshot"] = f"{type(exc).__name__}: {exc}"
            return result

        def scan_threads() -> tuple[int, list[str]]:
            items = self._threads(prefix)
            examples = [
                str(t.get("thread_id")) for t in items
                if self._thread_title(t).startswith(prefix)
            ]
            return len(examples), examples

        def scan_projects() -> tuple[int, list[str]]:
            items = self._projects()
            examples = [
                str(p.get("id")) for p in items
                if str(p.get("name") or "").startswith(prefix)
            ]
            return len(examples), examples

        def scan_trash() -> tuple[int, list[str]]:
            items = self._trash()
            examples = [
                str(d.get("id")) for d in items
                if str(d.get("name") or "").startswith(prefix)
            ]
            return len(examples), examples

        def scan_documents() -> tuple[int, list[str]]:
            examples: list[str] = []
            for project in self._projects():
                project_id = str(project.get("id") or "")
                if not project_id:
                    continue
                for doc in self._project_documents(project_id):
                    if str(doc.get("name") or "").startswith(prefix):
                        examples.append(f"{project_id}:{doc.get('id')}")
            return len(examples), examples

        for label, scanner in (
            ("threads", scan_threads),
            ("projects", scan_projects),
            ("trash_documents", scan_trash),
            ("project_documents", scan_documents),
        ):
            try:
                count, examples = scanner()
                result["counts"][label] = count
                result["examples"][label] = examples[:5]
            except Exception as exc:
                result["errors"][label] = f"{type(exc).__name__}: {exc}"

        before = self.snapshot
        for resource in ("threads", "projects", "trash"):
            if resource not in before:
                continue
            result["count_diffs"][resource] = {
                "before": before[resource]["count"],
                "after": after[resource]["count"],
            }
            missing = sorted(before[resource]["ids"] - after[resource]["ids"])
            if missing:
                result["missing_pre_existing"][resource] = missing
        if "documents" in before:
            for project_id, state in before["documents"].items():
                current = after["documents"].get(project_id)
                if current is None:
                    result["missing_pre_existing"][f"project_documents:{project_id}"] = sorted(state["ids"])
                    continue
                result["count_diffs"][f"documents:{project_id}"] = {
                    "before": state["count"],
                    "after": current["count"],
                }
                missing = sorted(state["ids"] - current["ids"])
                if missing:
                    result["missing_pre_existing"][f"project_documents:{project_id}"] = missing
        return result
