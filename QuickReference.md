# Quick Reference — DeerFlow MCP Server

> Committed project quickstart notes. Contains NO secrets. Never paste API
> keys, tokens, passwords, or generated sandbox values here; use `$API_KEY`
> and environment variables.

## Durable Facts
| Item | Value |
|------|-------|
| MCP port | `MCP_SERVER_PORT` (e.g. 9724) |
| Internal base URL | `DEERFLOW_BASE_URL` (gateway root, e.g. `http://deerflow-gateway:8001`; `/api` routes are appended internally) |
| Public URL | `DEERFLOW_PUBLIC_URL` (e.g. `https://deerflow.example.com`; defaults to `DEERFLOW_BASE_URL` when unset; used only for client-facing URL fields) |
| Auth scheme | Caller sends `Authorization: Bearer <PAT>` (`dfp_...` personal access token). The proxy forwards the same Bearer header to DeerFlow. PATs need a SQLite/Postgres-backed deployment. |
| API quirks | PATs are minted only through an interactive session (`POST /api/v1/auth/pats` with the `access_token` and `csrf_token` cookies plus `X-CSRF-Token`); PAT scopes are `threads:read`, `threads:write`, `threads:delete`, `runs:create`, `runs:read`, `runs:cancel`, `projects:read`, `projects:write`, `projects:delete`. PAT route allowlist covers threads/runs/projects/documents/trash; `/api/v1/auth/me` and other auth/memory/model routes return 403 to PATs. Repeat deletes return 404 for thread/project/document/trash-purge; repeat `empty_trash` succeeds with `purged: 0`; repeat `clear_thread_goal` succeeds with `goal: null`. `create_run` returns a run id immediately and executes asynchronously (LLM-dependent). `list_runs_page` uses a keyset cursor returned as `next_before_created_at`/`next_before_run_id`; the MCP accepts ISO 8601 with an explicit offset and returns UTC `+00:00` timestamps. URL fields (`url`, `artifact_url`, `thread_url`) are rewritten to `DEERFLOW_PUBLIC_URL`. |
| Key API paths | `/health`, `/health/ready`, `/api/v1/auth/initialize`, `/api/v1/auth/login/local`, `/api/v1/auth/pats`, `/api/v1/admin/users`, `/api/threads/*`, `/api/runs/*`, `/api/projects/*`, `/api/projects/{id}/documents/*`, `/api/projects/{id}/thread-files`, `/api/trash/documents*`, `/api/trash/purge` |
| Smoke / audit commands | see below |

## Disposable Dev Stack (dind — §3M)

Recipe source: upstream `https://github.com/bytedance/deer-flow` (tag `v2.2.0`,
commit `58fc5bd5b8e6ea46538e9481ba06ca2a46e14e2a`; `docker/docker-compose.yaml`
defines the gateway on port 8001 with Redis for multi-worker only). The single
gateway container works with SQLite and the in-memory stream bridge; no Redis
is needed for one worker.

Images verified on 2027-01-01:

| Role | Image | Digest observed |
|------|-------|-----------------|
| DeerFlow Gateway API + embedded agent runtime | `ghcr.io/bytedance/deer-flow-backend:latest` (image reports version 2.2.0; pin digest for exact replay) | `sha256:5a0c01ae939e4c8b0213b8df4f3fe712ce0663c3fbaf7d83c929274b2e9dfa60` |
| One-shot tests / helper HTTP | the gateway image's `/app/backend/.venv/bin/python` (no curl in the runtime image) | same image |

`config.yaml` minimum: copy the matching `config.example.yaml` from upstream
tag `v2.2.0` and add at least one entry under `models:` (the gateway refuses to
start with zero models; the audit/smoke suites never call the model). A dummy
OpenAI-compatible entry pointing at `http://127.0.0.1:9/v1` is sufficient for
LLM-free tests. Keep `database.backend: sqlite`, `sandbox.use:
deerflow.sandbox.local:LocalSandboxProvider`, and leave `DEER_FLOW_AUTH_DISABLED`
unset so PAT auth and per-user isolation are exercised. Provide a writable
`extensions_config.json` (`{"middlewares": [], "mcpServers": {}, "skills": {}}`).

```bash
export DOCKER_HOST="tcp://paperclip-docker:2375"   # dind daemon; verify with `docker version`
export TASK_ID="<short-id>"
export OWNER="<agent-name>"
export NET="mcpdev-deerflow-${TASK_ID}"
export GW="mcpdev-deerflow-${TASK_ID}-gw"
export MCP_CONTAINER="mcpdev-deerflow-${TASK_ID}-mcp"
export MCP_PORT="9724"
export DATA_VOLUME="mcpdev-deerflow-${TASK_ID}-data"
export DEERFLOW_BASE_URL="http://${GW}:8001"
export DEERFLOW_PUBLIC_URL="https://deerflow.example.com"
```

Generate secrets at runtime; save generated values only in a mode-600 per-task
env file outside the repo (for example `${HOME}/.mcpdev/${TASK_ID}/sandbox.env`
or `/tmp/mcpdev/${TASK_ID}/sandbox.env`).

```bash
D="${HOME}/.mcpdev/${TASK_ID}"; mkdir -p "$D" && chmod 700 "$D"
docker pull ghcr.io/bytedance/deer-flow-backend:latest
docker network create --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" "$NET"
docker volume create --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" "$DATA_VOLUME"
# Place config.yaml and a writable extensions_config.json in a host dir outside the repo, e.g. $D/df
docker run -d --name "$GW" --network "$NET" \
  --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" \
  -e CI=true \
  -e DEER_FLOW_PROJECT_ROOT=/app \
  -e DEER_FLOW_HOME=/app/backend/.deer-flow \
  -e DEER_FLOW_CONFIG_PATH=/app/backend/config.yaml \
  -e DEER_FLOW_EXTENSIONS_CONFIG_PATH=/app/backend/extensions_config.json \
  -e AUTH_JWT_SECRET="$(openssl rand -hex 32)" \
  -v "$D/df/config.yaml:/app/backend/config.yaml:ro" \
  -v "$D/df/extensions_config.json:/app/backend/extensions_config.json" \
  -v "${DATA_VOLUME}:/app/backend/.deer-flow" \
  ghcr.io/bytedance/deer-flow-backend:latest

# Readiness: gateway logs "Uvicorn running on http://0.0.0.0:8001" in ~3-6s
# (first boot migrates SQLite); /health/ready becomes 200.
docker exec "$GW" /app/backend/.venv/bin/python -c \
  'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8001/health/ready", timeout=5).read().decode())'
```

Bootstrap once on a fresh volume (procedure only; write values to mode-600 env
file, never commit or log them):

1. `POST /api/v1/auth/initialize` with `{"email": "<admin-email>", "password":
   "<generated-strong-password>", "remember_me": false}` — creates the first
   admin and sets `access_token` and `csrf_token` cookies. Email domains such
   as `.test` are rejected by `email-validator`; use a normal domain (e.g.
   `mcpdev.example.org`). No `DELETE /api/v1/admin/users` route exists in
   v2.2.0; teardown disables the disposable audit user via `PATCH
   /api/v1/admin/users/{id}` with `{"disabled": true}` (admin session + CSRF),
   which rejects its PATs, and the audit reports this documented limitation.
2. `POST /api/v1/auth/pats` with header `X-CSRF-Token: <csrf_token cookie>` and
   body `{"name": "<task>-token", "scopes": ["threads:read", "threads:write",
   "threads:delete", "runs:create", "runs:read", "runs:cancel",
   "projects:read", "projects:write", "projects:delete"]}` — returns `token`
   (`dfp_...`) once. Use it as `API_KEY`.
3. Verify with `POST /api/threads/search` `{}` and `Authorization: Bearer
   $API_KEY` (returns `[]` on a fresh user). `/api/v1/auth/me` is not on the
   PAT route allowlist in v2.2.0 and returns 403.

## Build & Run MCP Server (task network)
```bash
docker build --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" \
  -t "deerflow-mcp:${TASK_ID}" /repos/deerflow-mcp
docker rm -f "$MCP_CONTAINER" 2>/dev/null || true
docker run -d --name "$MCP_CONTAINER" --network "$NET" \
  --label "mcpdev.task=${TASK_ID}" --label "mcpdev.owner=${OWNER}" \
  -e DEERFLOW_BASE_URL="$DEERFLOW_BASE_URL" \
  -e DEERFLOW_PUBLIC_URL="$DEERFLOW_PUBLIC_URL" \
  -e MCP_SERVER_PORT="$MCP_PORT" \
  "deerflow-mcp:${TASK_ID}"
sleep 3
docker logs --tail 5 "$MCP_CONTAINER"
```

To verify the public-URL fallback, restart the MCP container without
`DEERFLOW_PUBLIC_URL` and run the smoke/audit with `DEERFLOW_PUBLIC_URL` also
unset; expected URLs then start with `DEERFLOW_BASE_URL`.

## Run Tests and Semantic Audit
```bash
docker exec "$MCP_CONTAINER" \
  env API_KEY="$API_KEY" MCP_URL="http://${MCP_CONTAINER}:${MCP_PORT}/mcp" \
      DEERFLOW_BASE_URL="$DEERFLOW_BASE_URL" \
      DEERFLOW_PUBLIC_URL="$DEERFLOW_PUBLIC_URL" \
  python -m src.test_runner

docker exec "$MCP_CONTAINER" \
  env API_KEY="$API_KEY" MCP_URL="http://${MCP_CONTAINER}:${MCP_PORT}/mcp" \
      DEERFLOW_BASE_URL="$DEERFLOW_BASE_URL" \
      DEERFLOW_PUBLIC_URL="$DEERFLOW_PUBLIC_URL" \
      DEERFLOW_ADMIN_EMAIL="$ADMIN_EMAIL" \
      DEERFLOW_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
  python -m src.audit.runner --all \
      --report /tmp/deerflow-audit.md --json /tmp/deerflow-audit.json

docker exec "$MCP_CONTAINER" python -m src.audit.runner --l0
docker exec "$MCP_CONTAINER" python -m src.audit.selftest

# Optional aggregate-gate true-mode check: restart MCP with
# -e ALLOW_ALL_AGGREGATE=true and pass ALLOW_ALL_AGGREGATE=true to the audit.
```

## Teardown
```bash
docker ps -aq --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker rm -f
docker network rm "$NET" 2>/dev/null || true
docker volume ls -q --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker volume rm 2>/dev/null || true
docker images -q --filter "label=mcpdev.task=${TASK_ID}" | xargs -r docker rmi 2>/dev/null || true
rm -f "${HOME}/.mcpdev/${TASK_ID}/sandbox.env" "/tmp/mcpdev/${TASK_ID}/sandbox.env"

# Verification — all four must print nothing
docker ps -a --filter "label=mcpdev.task=${TASK_ID}" --format '{{.Names}}'
docker network ls --filter "label=mcpdev.task=${TASK_ID}" --format '{{.Name}}'
docker volume ls --filter "label=mcpdev.task=${TASK_ID}" --format '{{.Name}}'
docker images --filter "label=mcpdev.task=${TASK_ID}" --format '{{.Repository}}:{{.Tag}}'
```

## Files
- `src/main.py` — Tool definitions, `@mcp.tool()` signatures, tags/annotations, MCP entrypoint
- `src/client.py` — DeerFlow API client, projection, ISO 8601 handling, `DEERFLOW_PUBLIC_URL` rewriting
- `src/test_runner.py` — Smoke test harness
- `src/audit/` — Semantic audit suite
