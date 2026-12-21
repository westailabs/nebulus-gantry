# Phase 0 write gates

Closes ungated write / tool-action paths before any runner or autopilot work.
Branch: `feat/phase-0-close-gates` (from `develop` after security PRs #13–#15).

Review fix rounds live in `backend/tests/test_phase0_review_fixes.py` (round 2)
and `backend/tests/test_phase0_fix_round3.py` (round 3).

## Approval policy (Jason / Phase 0)

**Self-approval is accepted for Phase 0 only in Overlord**, with Jason as the
sole admin (single-operator mode). The same authenticated admin may create a
preview and later call the separate Approve endpoint; create and execute still
must not imply approval. The approver role is designed in (`created_by` /
`created_by_role`, admin-can-act-on-any) so a later two-person approval flow
can require a distinct approver without redesigning the store.

**MCP write previews:** admin self-approval is **ACCEPTED by Jason on
Dec 21, 2026**, same Phase 0 scope as Overlord (single admin / single-operator
mode; MCP writes remain admin-only). Create and Execute still must not imply
Approve.

## Gates

| # | Path | Gate | How to test | Rollback |
|---|------|------|-------------|----------|
| 1 | `POST /api/chat/dispatch` halt & dispatch intents | Requires an **approved** `preview_id` owned by the caller (or admin). Dispatch executes **only** the frozen preview payload: `task`, `active_project`, and `token_budget` (live client context ignored for those). Preview **create** always freezes the parsed project into `active_project` when the caller omits it (UI/proposal). Questions/status remain open. Governance **fails closed** on missing/None/import/error/unknown project. | `test_phase0_gates.py`, `test_conversation_router.py`, `test_phase0_review_fixes.py`, `test_phase0_fix_round3.py` (N2), `test_phase0_r3_followup.py` (T1) | Restore prior handlers / fail-open governance. |
| 2 | Overlord execute / proposal approve | Lifecycle: **created → approved → consumed**. Create preview; explicit `POST /api/overlord/previews/{id}/approve` required before execute. Execute/proposal apply the **frozen payload** (no re-parse hash). Malformed frozen steps fail with `PreviewError` **before** consume. Proposal approve / NotificationBlock must **not** auto-approve a `created` preview. Audit runs **before** approve state change. | `test_preview_store.py`, `test_phase0_fix_round3.py` (R2, N1-proposal), `test_phase0_r3_followup.py` (R3-1), `test_phase0_r4_followups.py` (R4-2) | Reintroduce auto-approve-on-execute. |
| 3 | Orchestrator `workflow_yaml` | Client-supplied `workflow_yaml` is **rejected** (400). Named `template` submits only. | `test_phase0_gates.py` | Allow `workflow_yaml` passthrough. |
| 4 | MCP `execute_tool` | Auth required. **Writes are admin-only** and need an approved owned preview. Reads: auth + Gantry `MCP_READ_ALLOWLIST`; path args reject `..` and absolute paths (cheap Phase 0 confinement). | `test_phase0_gates.py`, `test_phase0_review_fixes.py`, `test_phase0_fix_round3.py` (N1-MCP, N5) | Remove `mcp.py` registration. |
| 5 | Chat LTM / graph side effects | `send_message` no longer embeds into Chroma or writes the knowledge graph after a reply. | `test_ltm_integration.py`, `test_phase0_gates.py` | Restore post-stream embed/graph blocks. |
| 6 | CLI command builder | Allowlisted `extra_args` only; bypass variants rejected; **values** validated (`--sandbox=false`, `--available-tools` shell/write/`*`/`all`/wildcards/empty/bare, `--excluded-tools` wildcards/`all`, `--workdir=/` / `~` / expanduser+realpath outside mounts). `--resume` rejected unless re-allowlisted. Values must be unchanged by NFKC/format strip, contain no whitespace, be **ASCII-only**; argv emits the normalized value. | `test_cli_command_builder.py`, `test_phase0_fix_round3.py` (R4), `test_phase0_r3_followup.py` (T3), `test_phase0_r4_followups.py` (R4-1 / R5-1 / V2) | Bypass the builder (not recommended). |
| 7 | Sandbox escape harness | Contract helpers + optional Docker. **Contract test only** until Phase 1 runner exists. | `test_sandbox_escape.py` | N/A (test-only). |
| 8 | Audit fail-closed | Validate → `record_required` → mutate. Approve endpoints audit **before** state change. Chat write-intent **preflight** fails closed; post-stream audit failure on completed streams is still swallowed (see Phase 1). | `test_phase0_gates.py`, `test_phase0_fix_round3.py` (R2) | Best-effort `record()` again. |
| 9 | Halt (admin + chat + UI) | Shared `overlord.halt` preview flow. Frontend Halt All: create → approve → halt with body (not empty POST). | `test_situation_map.py`, `frontend/.../overlordHalt.test.ts` (R1) | Ungated halt POST. |

## PR follow-ups included

- `GuardedStreamingResponse` `aclose()` (N14-4).
- Log-stream nested `finally`; catch `CancelledError` + `Exception` only (not `BaseException`) (N14-5 / R5).
- Change-password login throttle.
- Overlord UI: Create Preview → Approve → Execute; NotificationBlock same for proposals.

## Phase 1 follow-ups (documented, not blocking Phase 0)

Review reports use two ID namespaces so numbers do not collide:

- **Plumb** (`/REPORT`): `T5`, `N1`, `N4`, `N6`, `N7`, `V1`
- **Lookout**: `R3-2`, `R3-4`, `R3-5`, `R5-2`

- Wire the sandbox-escape harness to a real Gantry runner.
- MCP read tools: confine absolute paths to **server-advertised roots** (Phase 0 only rejects `..` and absolute/tilde paths).
- **Plumb T5 / Lookout R3-2 (open):** MCP read-path encoding / deeper path confinement beyond Phase 0's `..` and absolute/tilde rejects.
- **Plumb N1 (open):** remaining Plumb N1 follow-up from Phase 0 review reports.
- **Plumb N4 (open):** post-stream / citation edge cases still deferred from Phase 0 review.
- **Plumb N6 / N7 (open):** remaining Plumb N6/N7 follow-ups from Phase 0 review reports.
- **Lookout R3-4 / R3-5 (open):** remaining Lookout Round 3 deferred items (not closed by R3/R4/R5 CLI hardening).
- **Plumb V1 (open):** frozen-step fields `timeout` / `estimated_duration` / `dependencies` / `scope.projects` are not type-validated beyond required shape (`id`/`action`/`project`).
- **Lookout R5-2 (open):** frozen-step validation is shape-only; relies on the server-written preview store (no deeper semantic checks).
- **Preview lifetime (open):** action previews currently expire after **1 hour** (`DEFAULT_PREVIEW_TTL_SECONDS = 3600`); revisit TTL / renewal in Phase 1.
- Post-stream chat.dispatch audit failure after SSE completion is still swallowed in `finally` (preflight write intents already fail closed). Fail the client or mark the action incomplete when the trailing audit fails.
- Two-person approval (distinct approver from creator) using the designed-in approver role.

## Out of scope

Runner, panes, autopilot loop, mounts, memory product features, connectors, PWA, license change, merges, and deploys.

## Commands

```bash
PYTHONPATH=. python3 -m pytest backend/tests -v
cd frontend && npm test && npm run lint && npx tsc -b --pretty false
flake8 backend
```
