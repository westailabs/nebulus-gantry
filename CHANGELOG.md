# Changelog

All notable changes to **Nebulus Gantry** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- User-facing Gantry help at `docs/help/gantry.md`. Chat loads a short About
  Gantry block from that doc into every persona system prompt.

- Phase 1A local MVP: self-contained Compose stack (`gantry-web` only published on
  `127.0.0.1:${GANTRY_HOST_PORT:-3002}`, plus internal `gantry-api` / `gantry-runner` /
  `gantry-apply`, optional `ollama` profile). No host networking and no Docker socket.
  Mock and Grok CLI plan adapters with plan → frozen preview → deny/approve (confirm
  required) → apply-once. Tasks UI, `scripts/gantry-start --dry-run`, `make smoke`,
  and `docs/local-testing.md` (WSL2 + Apple Silicon). See `docs/features/phase-1a-local-mvp.md`.

### Security

- Chat data invariants are documented in `docs/security/invariants.md` and
  checked by Hypothesis property tests. Conversation and message IDs are no
  longer reused on SQLite, message foreign keys cascade on conversation
  delete, and export, search, pin, document-scope, persona assignment, and
  post-write reloads are scoped to the owner. Existing databases keep live
  rows; orphaned messages are quarantined. The SQLite rebuild seeds ID
  sequences and `chat_id_high_water` from deleted history, checks foreign
  keys before commit, quarantines conversations whose owner is gone, and
  offers a dry-run preflight. See `docs/security/chat-schema-migration.md`.
- Replaced the Colima VM firewall start gate with a Docker-network isolation
  gate (`scripts/isolation_gate.py`). Start refuses unless `gantry-internal` is
  internal, work containers attach only to that network, LTM containers and
  networks stay separate, extra_hosts / host-gateway are absent, work
  containers are unprivileged without docker.sock, and a live probe cannot
  reach LTM, the host gateway, Colima's host address, or a public IP.
  `GANTRY_SKIP_ISOLATION_GATE=1` remains an audited opt-out.
  The gate reads compose with `docker compose config --format json` (no
  PyYAML), fails closed on `docker ps` errors or an empty container list,
  re-checks after `compose up`, and requires `GANTRY_GATE_OK` so plain
  `docker compose up` cannot skip the gate. Check 6 is supporting evidence.


- Phase 1A carry-overs: MCP read-path checks decode percent-encoding (nested), normalize backslashes/NFKC and cover more path-like arg names; gated dispatch ignores the client `trust_level` (server-set `standard`); a failed trailing `chat.dispatch` audit now sends an SSE `error` (`audit_failed`) instead of passing silently; frozen dispatch steps are type- and reference-validated (unique ids, existing dependencies, no cycles); previews default to a 900 s TTL (`GANTRY_PREVIEW_TTL_SECONDS`); CLI `--deny-tool`/`--json-schema` allow internal spaces while flag names with surrounding whitespace are rejected; admin log streams gain `GANTRY_DOCKER_LOG_MAX_BYTES`, hard upper bounds and secret redaction. See `docs/phase-0-gates.md`.
- Admin service restart and log routes (and the services list) are limited to Gantry's own containers: an exact-name allowlist or a Docker Compose project label, deny by default with `403`. `shared-*` containers (the shared LTM) are always denied. See `docs/admin-docker-access.md`.
- The Docker connection is now explicit (`GANTRY_DOCKER_HOST` only, `unix://` only) and no longer falls back to `DOCKER_HOST` or the Docker CLI context. If it is unset, Docker management is disabled with a clear error; leaving it unset keeps the admin buttons off.
- `docker` is pinned to `>=7.0.0,<8`.
- Admin list, restart and log routes never fall back to the platform adapter; they return `503` when Docker is not configured, even if an adapter is loaded.
- Exact container names are the default allowlist; `GANTRY_DOCKER_ALLOWED_PROJECTS` defaults to empty.
- Log streams are capped by line count, duration and concurrency. Idle streams end at the duration deadline (not only when a chunk arrives), and a full concurrent-stream cap returns `503` before SSE headers. Invalid `GANTRY_DOCKER_LOG_MAX_LINES` / `GANTRY_DOCKER_LOG_MAX_SECONDS` fail at config load.
- A failed container inspect returns `503`, not `404`.
- Login now throttles failed attempts: after 5 failures per email in 5 minutes, or 20 per client IP, POST /api/auth/login returns 429 with Retry-After. Lockouts last 15 minutes and double on repeat, capped by LOGIN_MAX_ESCALATION (default 2: 15, 30, 60 minutes), and repeat lockouts are remembered for 24 hours (LOGIN_ESCALATION_DECAY_SECONDS). Attempts are reserved atomically before the password check, so parallel guesses cannot exceed the limit. A success clears the email bucket and gives back its one IP slot but does not clear the IP bucket. Each lockout is written to the audit log (auth.login_locked) and logged without the email or password, and an admin password reset clears that user's lockout. LOGIN_RATE_LIMIT_ENABLED fails closed: only false, 0, no or off disable it. Also tunable with LOGIN_MAX_ATTEMPTS, LOGIN_WINDOW_SECONDS, LOGIN_LOCKOUT_SECONDS and LOGIN_IP_MAX_ATTEMPTS (0 disables the IP bucket). The run config pins --forwarded-allow-ips 127.0.0.1. See docs/login-rate-limiting.md.
- Startup refuses to run (`InsecureConfigError`) when CORS credentials are on and `CORS_ORIGINS` contains `*`
  or `null`, has a non-loopback `https://` origin while `HTTPS_ENABLED` is not true, or (with
  `HTTPS_ENABLED=true`) a non-loopback `http://` origin. Set `CORS_ORIGINS` to the exact https origin(s).
- The session cookie is `Secure` when `HTTPS_ENABLED=true` or when the request scheme is https (trusted
  proxy headers), on login and logout. It was hard-coded off.
- Bind to loopback by default: `python -m backend`, the backend Dockerfile and `docker-compose.yml` honor
  `BIND_HOST` (default `127.0.0.1`). `BIND_HOST` is **not** read by a service that runs
  `uvicorn backend.main:app` directly (for example a LaunchDaemon); that service must pass `--host`. The
  compose frontend is published on loopback only. A warning is logged when the bind is not loopback.
- Proxy trust is explicit: `--proxy-headers --forwarded-allow-ips 127.0.0.1` (never `*`), one worker.
- Added `docs/tls-front.md`, sample (not applied) Caddy and nginx TLS front configs in `deploy/tls/`, and
  `GANTRY_ALLOWED_HOSTS` for the Vite dev server.

### Fixed

- Login for an unknown email now does the same bcrypt work as a known one (no timing oracle), and a password over 72 bytes is a counted failed login instead of a 500 with bcrypt 5.

## [2.3.1] - 2026-11-21

### Fixed

- GitHub Actions CI: backend flake8 and frontend eslint failures that blocked tests (unused imports and variables, a missing `FPDF` name, bare `except` clauses, export-spreadsheet complexity, an explicit `any`, setState-during-effect, and helpers moved out of a component file).
- Stale frontend tests that still expected the "Message Nebulus..." prompt and absolute API URLs.
- Removed a committed `test_output.txt` and ignored it going forward.

### Changed

- Version metadata set to 2.3.1 (`frontend/package.json`, Settings UI). The FastAPI app `version` is updated from the stale `2.0.0` string to `2.3.1`.

## [2.3.0] - 2026-11-13

Shipped on `main` as tag `v2.3.0`. Highlights from that release: MIT license, AGENTS.md baseline, develop/main history reconciliation, TabbyAPI `model_name` load payload, Excel and structured PDF conversation export, Gantry branding, frontend on port 3002, and `NEBULUS_CHROMA_URL` / `NEBULUS_LLM_URL` env names (legacy aliases still work).
