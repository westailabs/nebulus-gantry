# Phase 0 write gates

Closes ungated write / tool-action paths before any runner or autopilot work.
Branch: `feat/phase-0-close-gates` (from `develop` after security PRs #13–#15).

## Gates

| # | Path | Gate | How to test | Rollback |
|---|------|------|-------------|----------|
| 1 | `POST /api/chat/dispatch` halt & dispatch intents | Requires an approved `preview_id` (and matching `content_hash` when supplied). Questions/status remain open. Governance **fails closed** on import/error/unknown project. | `backend/tests/test_phase0_gates.py`, `test_conversation_router.py` — dispatch phrase without preview yields an error event and does not call `dispatch_from_chat` / `halt_all`. | Restore prior `_handle_dispatch` / `_handle_halt` and governance fail-open returns. |
| 2 | Overlord execute / proposal approve | Create frozen preview (`POST /api/overlord/dispatch/preview` or `.../proposals/{id}/preview`) storing payload + SHA-256 `content_hash` + `preview_id`. Execute/approve take **preview id only**; hash must match; expired/reused previews are rejected (410/409). | `test_preview_store.py`, `test_phase0_gates.py`, `test_overlord_router.py` — mismatch/replay/expiry refused; approve without bound preview fails. | Reintroduce `ExecuteTaskRequest.task` + `auto_approve` and proposal re-parse. |
| 3 | Orchestrator `workflow_yaml` | Client-supplied `workflow_yaml` is **rejected** (400). Named `template` submits only. | `test_phase0_gates.py` / orchestrator route tests — admin POST with `workflow_yaml` → 400. | Allow `workflow_yaml` passthrough in `submit_job` again. |
| 4 | MCP `execute_tool` | New `/api/mcp/*` routes. Auth required. **Writes** need approved `preview_id`; reads need auth only. Unknown tools default to write. | `test_phase0_gates.py` — 401 unauthenticated; write without preview → 403; read with auth OK. | Remove `backend/routers/mcp.py` registration from `main.py`. |
| 5 | Chat LTM / graph side effects | `send_message` no longer embeds into Chroma or writes the knowledge graph after a reply. Reads for context injection remain. | `test_ltm_integration.py`, `test_phase0_gates.py` — `embed_message` / `add_fact` / `save` not called. | Restore post-stream embed/graph blocks in `chat.py`. |
| 6 | CLI command builder | Every CLI argv goes through `backend.services.cli_command_builder.build_cli_command`. Bypass flags (Copilot `--autopilot`/`--allow-all`/`--yolo`; Grok `--always-approve`/`--yolo`/`--permission-mode bypassPermissions`) only when `mode=autopilot` **and** `SandboxContext` asserts sandboxed worktree with **no** write credentials. `--deny-tool` for destructive commands is always added. | `test_cli_command_builder.py` | Delete or bypass the builder (not recommended). |
| 7 | Sandbox escape harness | Contract helpers in `sandbox_contract.py` plus optional Docker tests. Asserts: path outside mounts blocked; write credential env names absent; non-allowed host blocked; `git push` blocked. | `test_sandbox_escape.py` (Docker cases skip when Docker unavailable). | N/A (test-only). |
| 8 | Audit fail-closed | Gated actions use `AuditService.record_required` / `fail_closed=True`. If the audit write fails, the action is refused (503). Best-effort `record()` remains for non-gated chat/query paths. | `test_phase0_gates.py` — mocked audit failure blocks execute. | Call best-effort `record()` on gated paths again. |

## PR follow-ups included

- `GuardedStreamingResponse.__call__` finally also `await body_iterator.aclose()`.
- Log-stream `await watch` suppresses any `Exception` (not only `CancelledError`).
- `POST /api/auth/change-password` uses the login throttle (`reserve_login_attempt`).
- `test_auth_routes.py` asserts `--forwarded-allow-ips *` is absent from Dockerfile/compose.

## Out of scope

Runner, panes, autopilot loop, mounts, memory product features, connectors, PWA, license change, merges, and deploys.

## Commands

```bash
PYTHONPATH=. python3 -m pytest backend/tests -v
cd frontend && npm test && npm run lint
flake8 backend
```
