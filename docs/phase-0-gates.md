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
| 4 | MCP `execute_tool` | Auth required. **Writes are admin-only** and need an approved owned preview. Reads: auth + Gantry `MCP_READ_ALLOWLIST`; path args reject `..` and absolute paths after percent-decode / backslash normalization (cheap confinement). | `test_phase0_gates.py`, `test_phase0_review_fixes.py`, `test_phase0_fix_round3.py` (N1-MCP, N5) | Remove `mcp.py` registration. |
| 5 | Chat LTM / graph side effects | `send_message` no longer embeds into Chroma or writes the knowledge graph after a reply. | `test_ltm_integration.py`, `test_phase0_gates.py` | Restore post-stream embed/graph blocks. |
| 6 | CLI command builder | Allowlisted `extra_args` only; bypass variants rejected; **values** validated (`--sandbox=false`, `--available-tools` shell/write/`*`/`all`/wildcards/empty/bare, `--excluded-tools` wildcards/`all`, `--workdir=/` / `~` / expanduser+realpath outside mounts). `--resume` rejected unless re-allowlisted. Values must be unchanged by NFKC/format strip, contain no whitespace, be **ASCII-only**; argv emits the normalized value. | `test_cli_command_builder.py`, `test_phase0_fix_round3.py` (R4), `test_phase0_r3_followup.py` (T3), `test_phase0_r4_followups.py` (R4-1 / R5-1 / V2) | Bypass the builder (not recommended). |
| 7 | Sandbox escape harness | Contract helpers + optional Docker. **Contract test only** until Phase 1 runner exists. | `test_sandbox_escape.py` | N/A (test-only). |
| 8 | Audit fail-closed | Validate → `record_required` → mutate. Approve endpoints audit **before** state change. Chat write-intent **preflight** fails closed; a post-stream audit failure on a completed stream surfaces as an SSE `error` event (`audit_failed`) with no `[DONE]` (Plumb N4, Phase 1A). | `test_phase0_gates.py`, `test_phase0_fix_round3.py` (R2) | Best-effort `record()` again. |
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
- ~~**Plumb T5 / Lookout R3-2:** MCP read-path encoding / deeper path confinement.~~ **Closed (Phase 1A / P20-4):** `assert_mcp_read_path_safe` percent-decodes (nested), NFKC-normalizes, refuses zero-width/soft-hyphen/format chars, converts `\` to `/`, rejects `..`/absolute/`~`/drive/NUL, rejects non-file URIs, checks known path-like keys (including `paths`/`source`/`root`/`cwd`/`url`/`glob`/`pattern`/`location`) plus suffix matches (unknown path-like keys denied), and when `GANTRY_MCP_READ_ROOTS` is set confines `realpath` under those roots. Tests: `test_phase1a_security.py::TestMcpReadPathBypasses`, `test_phase1a_p20.py::TestMcpP20PathGuard`.
- **Plumb N1 (open):** remaining Plumb N1 follow-up from Phase 0 review reports.
- **Plumb N4 (open):** post-stream / citation edge cases still deferred from Phase 0 review. This ID is **not** the post-stream `chat.dispatch` audit failure, and the PR #4 `<think>` over-strip note is **not Plumb N4**.
- ~~**Post-stream `chat.dispatch` audit failure:**~~ **Closed (Phase 1A):** the trailing audit now runs while the SSE stream is still open; on failure the client receives an `error` event (`audit_failed`, `incomplete`) and no `[DONE]` / `done` event. Aborted or errored streams (no further SSE possible) log the failed audit. Tests: `test_phase1a_security.py::TestPostStreamAuditFailure`.
- ~~**Round 3 leftover:** unused `sandbox_contract.try_connect` removed (separate from Plumb N4).~~
- ~~**Lookout R3-4 (Overlord):** separate confirm before approve.~~ **Closed (P20-6):** Overlord `POST /api/overlord/previews/{id}/approve` now requires `confirm: true` (same as runner tasks).
- **Plumb N6 / N7 (open):** remaining Plumb N6/N7 follow-ups from Phase 0 review reports (report not in-tree; left open).
- ~~**Lookout R3-5:** `trust_level` from the client.~~ **Closed (Phase 1A):** gated dispatch always uses the server-set `SERVER_TRUST_LEVEL` (`"standard"`); `DispatchContext.trust_level` is accepted for wire compatibility and ignored. Test: `TestServerSetTrustLevel`.
- ~~**Lookout R3-4:** separate confirm before approve.~~ **Closed (Phase 1A / P20-6):** runner `POST /api/tasks/previews/{id}/approve` and Overlord `POST /api/overlord/previews/{id}/approve` both require `confirm: true`.
- ~~**Plumb V1:** frozen-step field types.~~ **Closed (Phase 1A):** `timeout` / `estimated_duration` (step and plan) must be non-negative finite numbers or null (no bools); `dependencies` a list of strings; `model_tier` string or null; `scope.projects` a list of non-empty strings. Tests: `TestFrozenStepValidation`.
- ~~**Lookout R5-2:** frozen-step semantic validation.~~ **Closed (Phase 1A):** step ids unique, `id`/`action`/`project` non-empty strings, dependencies reference existing ids (no self-dependency, no cycles). All fail with `PreviewError` before consume.
- ~~**Preview lifetime:** 1 hour TTL.~~ **Closed (Phase 1A):** default **900 s**, configurable with `GANTRY_PREVIEW_TTL_SECONDS` (`backend/config.py`, `preview_store.get_preview_ttl_seconds`). Renewal is not implemented. Tests: `TestPreviewTtl`.
- ~~**W1 / R6-1, W3 (CLI):**~~ **Closed (Phase 1A):** `--deny-tool` and `--json-schema` accept internal ASCII spaces only (no leading/trailing space, tabs, newlines or non-ASCII spaces; still ASCII-only and normalization-stable); every other flag still refuses whitespace. A flag token with surrounding whitespace (`" --model"`) is rejected instead of silently stripped. Tests: `TestCliWhitespace`.
- ~~**Log-stream nits:**~~ **Closed (Phase 1A):** `GANTRY_DOCKER_LOG_MAX_BYTES` (default 1,000,000) alongside line/second caps; hard ceilings 100,000 lines / 3600 s / 50,000,000 bytes (also applied to `tail`); lines are redacted (`sk-…`, `Bearer …`, `password=`/`token:`/`api_key` style pairs) before yield; reader threads stop when the consumer closes. Tests: `TestLogStreamHardening`.
- Two-person approval (distinct approver from creator) using the designed-in approver role.

## Out of scope (Phase 0)

Runner, panes, autopilot loop, mounts, memory product features, connectors, PWA, license change, merges, and deploys.

Phase 1A delivers the local Compose stack, runner/apply services, and Tasks UI
(see `docs/features/phase-1a-local-mvp.md` and `docs/local-testing.md`). Still out
of scope for 1A: multi-agent panes, autopilot, Jira/Confluence/GCP connectors,
Neo4j memory, PWA, raw-Cypher tools.

## Commands

```bash
PYTHONPATH=. python3 -m pytest backend/tests -v
cd frontend && npm test && npm run lint && npx tsc -b --pretty false
flake8 backend
```
