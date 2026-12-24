# Feature: Phase 1A Local MVP

## 1. Overview

**Branch**: `feat/phase-1a-local-mvp` (from `develop` @ `05d81d6`)

Self-contained Docker Compose stack so the owner can run and test Gantry locally on
(a) Ubuntu 24.04 in WSL2 with Docker and (b) Apple Silicon macOS with Docker Desktop,
using `docker compose up`. Replaces `network_mode: host` and the `/var/run/docker.sock`
mount with an internal bridge network, loopback-only published web port, and separate
`gantry-runner` / `gantry-apply` services. Adds a plan → frozen preview → approve/deny →
apply-once flow with mock and Grok CLI adapters.

Out of scope: multi-agent panes, autopilot, Jira/Confluence/GCP connectors, Neo4j
memory, PWA, raw-Cypher tools, always-approve/allow-all CLI flags.

## 2. Requirements

### Compose (priority 1)

- [ ] Services: `gantry-web` (only published port, `127.0.0.1` by default), `gantry-api`,
      `gantry-runner`, `gantry-apply`; optional `ollama` via compose profile
- [ ] Internal network for api/runner/apply/ollama; no docker.sock; no host networking
- [ ] Defaults: no connectors, no projects allowed, OpenRouter off, admin Docker off
- [ ] Drop capabilities, non-root, read-only root FS where practical
- [ ] Builds on `linux/amd64` and `linux/arm64`
- [ ] Committed `.env.example` (names only); `SECRET_KEY` auto-generated if unset
- [ ] Configurable host port (`GANTRY_HOST_PORT`) to avoid Ollama/Neo4j conflicts

### Runner flow (priority 2)

- [ ] Grok CLI adapter: headless `grok -p … --output-format json`, permission mode plan;
      reuse `build_cli_command`; CLI binary mounted read-only by user (not shipped)
- [ ] `mock` adapter for offline E2E
- [ ] task → plan → frozen preview (diff + payload hash) → approve/deny by preview id →
      apply exactly once in task worktree
- [ ] Acceptance: deny unchanged; approve applies once; replay no-op; expired rejected;
      audit shows run, preview, decision, result

### Frontend (priority 3)

- [ ] Task view, plan view, preview diff, approve/deny (no bulk approve)
- [ ] Separate confirm step before approve (R3-4)

### DX (priority 4)

- [ ] `scripts/gantry-start` with `--dry-run` (mounts, RO flags, port, bind, profile, log)
- [ ] `docs/local-testing.md` (WSL2 + macOS), `make smoke` / smoke script

### Security carry-overs (priority 5)

- [ ] R3-2/T5 MCP path encoding / backslashes / arg names
- [ ] R3-4 separate approve confirm
- [ ] R3-5 server sets `trust_level` (ignore client)
- [ ] N4 post-stream chat audit fail-closed when possible
- [ ] V1 validate timeout, estimated_duration, dependencies, scope.projects
- [ ] R5-2 frozen-step semantic validation
- [ ] Configurable preview TTL with shorter safe default
- [ ] W1/R6-1 allow internal spaces on specific flags; W3 reject whitespace in flag names
- [x] W2 docs N4 label; log-stream byte cap, limit upper bounds, redact, stop readers

## 3. Technical Implementation

| Area | Paths |
|------|--------|
| Compose | `docker-compose.yml`, `deploy/web/`, Dockerfiles |
| Config / env | `.env.example`, `backend/config.py` |
| Runner | `backend/services/runner/`, `backend/routers/tasks.py`, `backend/runner_app.py`, `backend/apply_app.py` |
| Frontend | `frontend/src/pages/Tasks.tsx`, store + API client |
| DX | `scripts/gantry_start.py`, `scripts/gantry-start`, `scripts/smoke_mock.py`, `Makefile`, `docs/local-testing.md` |
| Security | `cli_command_builder.py`, `mcp.py`, `preview_store.py`, `overlord_service.py`, `conversation_router.py`, `chat.py`, `docker_service.py` |

**Data**: SQLite volume for app + audit (default). Worktree volume for runner/apply.
Task/preview metadata in preview store + lightweight task store (DB or file under data).

## 4. Verification Plan

**Automated**:

- [ ] `python3 -m pytest backend/tests -v` (existing + new runner/security tests)
- [ ] `cd frontend && npm test && npm run lint`
- [ ] `flake8 backend`
- [ ] `make smoke` against running mock stack

**Manual**:

- [ ] WSL2 and macOS: follow `docs/local-testing.md`
- [ ] Mock: create task → preview → deny → re-run → approve → audit
- [ ] Optional real Grok CLI with read-only mount

## 5. Workflow Checklist

- [x] **Branch**: `feat/phase-1a-local-mvp`
- [ ] **Work**: Implemented
- [ ] **Test**: All tests pass
- [ ] **Doc**: CHANGELOG + local-testing + phase-0-gates updates
- [ ] **PR**: Draft into `develop` only (no merge, no force-push, no main)
