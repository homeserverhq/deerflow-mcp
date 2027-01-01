# DeerFlow MCP Multitenant Proxy Server

This repository contains a Model Context Protocol (MCP) server that acts
as a secure, multi-tenant proxy between an AI Assistant and the
DeerFlow backend API. It exposes **46 MCP tools** covering **6 resource domains** with full CRUD, non-blocking job management, document management, and system operations.

## ✨ Features

- **🔑 Identity Passthrough** — Extracts the `Authorization: Bearer <token>`
  header from incoming HTTP requests and forwards it to the DeerFlow
  API without server-side authentication.
- **👥 Multi-Tenancy** — Uses Python `contextvars` to maintain thread-safe
  user identity isolation, ensuring all AI-driven actions are scoped to
  the authenticated user's permissions.
- **📊 Full DeerFlow Coverage** — 46 tools mapped to DeerFlow
  API endpoints across 6 resource domains.
- **⚡ TOON Optimization** — Bulk list responses are automatically compressed
  using TOON (Token-Optimized Object Notation) to reduce token consumption
  and maximize context window efficiency.
- **🚀 Efficient Gets** — GET responses return only commonly used fields by
  default. Full objects are available via an `include_all_fields` flag.
- **🧪 Comprehensive Testing** — 69 automated tests covering all tool domains,
  run via the test runner pipeline.
- **🏷️ Tool Annotations** — All tools expose standard MCP ToolAnnotations hints
  (readOnlyHint, destructiveHint, idempotentHint, openWorldHint). The tags field carries
  grouping metadata (basic/primary/advanced + deerflow).

## 🔧 Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `DEERFLOW_BASE_URL` | Yes | Docker-internal URL of the DeerFlow API (e.g. `http://deerflow-gateway:8001`) |
| `DEERFLOW_PUBLIC_URL` | Yes | External client-facing URL of your DeerFlow instance (e.g. `https://deerflow.example.com`). When set, certain tools apply this base URL to the response. Falls back to `DEERFLOW_BASE_URL` if unset. |
| `MCP_SERVER_PORT` | Yes | Port number the MCP server listens on |
| `ALLOW_ALL_AGGREGATE` | No | When `true`, aggregate listing tools honor the `include_all_fields` parameter. When `false` (default), the parameter is silently forced to `False` for aggregate list operations. |
| `IS_STATEFUL` | No | When `true`, uses stateful Streamable HTTP with session tracking. When `false` (default), uses stateless mode. |

## 📦 Installation & Local Development

1. Ensure you have Python 3.12+ installed.
2. Install dependencies:
   ```bash
   pip install fastmcp httpx pydantic uvicorn toon-mcp-server
   ```
3. Run the server:
   ```bash
   export DEERFLOW_BASE_URL=http://deerflow-gateway:8001
   export DEERFLOW_PUBLIC_URL=https://deerflow.example.com
   export MCP_SERVER_PORT=80
   python -m src.main
   ```

## 🐳 Docker Deployment

Build and run the server using Docker:

```bash
docker build -t deerflow-mcp:latest .
docker run -d --name deerflow-mcp \
    -e DEERFLOW_BASE_URL="http://deerflow-gateway:8001" \
    -e DEERFLOW_PUBLIC_URL="https://deerflow.example.com" \
    -e MCP_SERVER_PORT=80 \
    deerflow-mcp:latest
```

The MCP server serves at `http://deerflow-mcp:80/mcp` (Streamable HTTP).

## ⚠️ Important Notes

- **📋 `include_all_fields`** — The `include_all_fields` parameter (available on all `get_*` and `list_*` tools) controls whether all available fields are included in responses. Defaults to `False` for performance; set to `True` only when additional fields are needed.
- **🔒 `ALLOW_ALL_AGGREGATE`** — Controls whether aggregate listing tools respect the `include_all_fields` parameter. When set to `false` (default), all aggregate list operations silently return only default fields regardless of the caller's request.
- **⚡ TOON Compression** — All bulk list responses are automatically compressed using TOON (Token-Optimized Object Notation) to reduce token consumption by 30-60%.
- **📝 Required Fields & Defaults** — Each `create_*` tool requires specific key fields (e.g. `name` for resources). All other fields default to empty strings or reasonable values.

## 🛠️ API Tool Mapping

The server implements 46 MCP tools organized into the following categories:

### 🧵 Threads (13 tools)
- `list_all_threads` — List and filter conversation threads
- `get_thread_by_id` — Get a single thread by ID
- `create_thread` — Create a new conversation thread
- `update_thread` — Update thread metadata
- `delete_thread_by_id` — Delete a thread by ID
- `get_thread_state` — Get the current checkpoint state of a thread
- `update_thread_state` — Update thread state values
- `get_thread_history` — List checkpoint history entries for a thread
- `branch_thread` — Branch a new thread from a completed assistant turn
- `get_thread_goal` — Get a thread's goal
- `set_thread_goal` — Set a thread goal
- `clear_thread_goal` — Clear a thread's goal
- `move_thread` — Move a thread into or out of a project

### 🏃 Runs (12 tools)
- `list_all_runs` — List all runs for a thread
- `list_runs_page` — List a paginated page of runs for a thread
- `get_run_by_id` — Get a single run by ID (status and details)
- `create_run` — Start a background agent run and return its run ID immediately
- `cancel_run` — Cancel a running or pending run
- `list_run_messages` — List messages for a run on a thread
- `list_run_messages_by_run_id` — List messages for a run by run ID
- `list_run_events` — List the event stream for a run
- `get_run_workspace_changes` — Get workspace and output file changes for a run
- `get_run_feedback` — List feedback records for a run
- `prepare_regenerate_run` — Prepare input and checkpoint to regenerate an assistant turn
- `prepare_edit_regenerate_run` — Prepare input and checkpoint to edit a user message and rerun

### 📁 Projects (10 tools)
- `list_all_projects` — List all projects
- `get_projects_config` — Get projects configuration limits
- `get_project_by_id` — Get a single project by ID
- `create_project` — Create a new project
- `update_project` — Update a project
- `delete_project_by_id` — Delete a project by ID
- `archive_project` — Archive a project
- `restore_project` — Restore an archived project
- `list_project_threads` — List all threads in a project
- `list_project_thread_files` — List member thread files for a project

### 📄 Project Documents (6 tools)
- `list_all_project_documents` — List all project shelf documents
- `upload_project_document` — Upload a text file to the project document shelf
- `promote_thread_file_to_shelf` — Copy a thread file to the project document shelf
- `attach_project_document_to_thread` — Attach a project document to a thread
- `get_project_document_content` — Get the content of a project document
- `delete_project_document_by_id` — Delete a project document by ID (moves to trash)

### 🗑️ Trash (4 tools)
- `list_all_trash_documents` — List all trashed project documents
- `restore_trash_document` — Restore a trashed document
- `purge_trash_document` — Permanently purge a trashed document
- `empty_trash` — Permanently purge all trashed documents

### ⚙️ System (1 tool)
- `check_server_status` — Check DeerFlow gateway health
