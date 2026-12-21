# Phase 0 write gates

Closes ungated write / tool-action paths before any runner or autopilot work.
Branch: `feat/phase-0-close-gates` (from `develop` after security PRs #13–#15).
Review fix round: frozen-payload dispatch, preview ownership, explicit approve
step, shared halt preview, CLI/MCP hardenings, audit/governance fail-closed,
and N14 cleanup regressions (`backend/tests/test_phase0_review_fixes.py`).

## Gates

| # | Path | Gate | How to test | Rollback |
|---|------|------|-------------|----------|
| 1 | `POST /api/chat/dispatch` halt & dispatch intents | Requires an **approved** `preview_id` owned by the caller (or admin). Dispatch executes **only** the frozen preview payload (never the live `user_message`). Questions/status remain open. Governance **fails closed** on missing/None/import/error/unknown project. | `test_phase0_gates.py`, `test_conversation_router.py`, `test_phase0_review_fixes.py` (B1/B2/S-gov) | Restore prior `_handle_dispatch` / `_handle_halt` and governance fail-open returns. |
| 2 | Overlord execute / proposal approve | Lifecycle: **created → approved → consumed**. Create preview (`POST /api/overlord/dispatch/preview` or proposal preview). Explicit `POST /api/overlord/previews/{id}/approve` required before execute. Execute takes preview id (+ hash); ownership enforced; expired/reused rejected (410/409). | `test_preview_store.py`, `test_phase0_gates.py`, `test_overlord_router.py`, `test_phase0_review_fixes.py` (S-approve) | Reintroduce implicit approve-on-create/execute and ungated `ExecuteTaskRequest.task`. |
| 3 | Orchestrator `workflow_yaml` | Client-supplied `workflow_yaml` is **rejected** (400). Named `template` submits only. | `test_phase0_gates.py` / orchestrator route tests | Allow `workflow_yaml` passthrough in `submit_job` again. |
| 4 | MCP `execute_tool` | `/api/mcp/*` routes. Auth required. Writes need **approved** owned `preview_id`. Reads classified by **Gantry `MCP_READ_ALLOWLIST` only** (tool `read_only`/`mutating` metadata ignored; unknown = write). | `test_phase0_gates.py`, `test_phase0_review_fixes.py` (S-mcp) | Remove `backend/routers/mcp.py` registration from `main.py`. |
| 5 | Chat LTM / graph side effects | `send_message` no longer embeds into Chroma or writes the knowledge graph after a reply. Reads for context injection remain. | `test_ltm_integration.py`, `test_phase0_gates.py` | Restore post-stream embed/graph blocks in `chat.py`. |
| 6 | CLI command builder | Every CLI argv goes through `build_cli_command`. Caller `extra_args` filtered by **allowlist**; bypass variants rejected case-insensitively with `=` / prefix forms (`--allow-all`, `--allow-all=*`, `--allow-all-tools`, `--allow-tool …`, `--yolo`, `--YOLO`, etc.). Autopilot bypass only with `SandboxContext` (sandboxed worktree, no write credentials). Destructive `--deny-tool` always added. | `test_cli_command_builder.py` | Delete or bypass the builder (not recommended). |
| 7 | Sandbox escape harness | Contract helpers in `sandbox_contract.py` plus optional Docker tests. Asserts: path outside mounts blocked; write credential env names absent; non-allowed host blocked; `git push` blocked. **Contract test only** until a real Gantry runner exists (Phase 1) — today it exercises helpers and a plain Alpine container, not a Gantry runner. | `test_sandbox_escape.py` (Docker cases skip when Docker unavailable). | N/A (test-only). |
| 8 | Audit fail-closed | Gated actions use `AuditService.record_required`. Order: **validate preview → audit → consume/execute**. If audit fails, action is refused (503). Chat halt/dispatch write intents also fail closed on audit error. | `test_phase0_gates.py`, `test_phase0_review_fixes.py` (S-audit) | Call best-effort `record()` on gated paths again. |
| 9 | Halt (admin + chat) | Both use the same `overlord.halt` preview flow. Mint via `POST /api/overlord/halt/preview`, approve, then `POST /api/overlord/halt` or chat halt with `preview_id`. | `test_situation_map.py`, `test_phase0_review_fixes.py` (S-halt) | Restore ungated admin `halt_all`. |

## PR follow-ups included

- `GuardedStreamingResponse.__call__` finally also `await body_iterator.aclose()` (N14-4).
- Log-stream `_sse_log_events` uses nested `try`/`finally` so `asyncio.CancelledError` (BaseException on 3.11+) still runs `lines.close()` and `release_once()` (N14-5).
- `POST /api/auth/change-password` uses the login throttle (`reserve_login_attempt`).
- `test_auth_routes.py` asserts `--forwarded-allow-ips *` is absent from Dockerfile/compose.
- Overlord UI `DispatchTab`: Create Preview → Approve Preview → Execute (separate deliberate actions).

## Phase 1 follow-ups (documented, not in this PR)

- Wire the sandbox-escape harness to a real Gantry runner (mounts, credential scrubbing, network policy) once the Phase 1 runner exists. Until then it remains a **contract test**.

## Out of scope

Runner, panes, autopilot loop, mounts, memory product features, connectors, PWA, license change, merges, and deploys.

## Commands

```bash
PYTHONPATH=. python3 -m pytest backend/tests -v
cd frontend && npm test && npm run lint
flake8 backend
```
