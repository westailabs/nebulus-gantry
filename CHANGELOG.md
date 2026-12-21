# Changelog

All notable changes to **Nebulus Gantry** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- Admin service restart and log routes (and the services list) are limited to Gantry's own containers: an exact-name allowlist or a Docker Compose project label, deny by default with `403`. `shared-*` containers (the shared LTM) are always denied. See `docs/admin-docker-access.md`.
- The Docker connection is now explicit (`GANTRY_DOCKER_HOST` only, `unix://` only) and no longer falls back to `DOCKER_HOST` or the Docker CLI context. If it is unset, Docker management is disabled with a clear error; leaving it unset keeps the admin buttons off.
- `docker` is pinned to `>=7.0.0,<8`.
- Admin list, restart and log routes never fall back to the platform adapter; they return `503` when Docker is not configured, even if an adapter is loaded.
- Exact container names are the default allowlist; `GANTRY_DOCKER_ALLOWED_PROJECTS` defaults to empty.
- Log streams are capped by line count, duration and concurrency. Idle streams end at the duration deadline (not only when a chunk arrives), and a full concurrent-stream cap returns `503` before SSE headers. Invalid `GANTRY_DOCKER_LOG_MAX_LINES` / `GANTRY_DOCKER_LOG_MAX_SECONDS` fail at config load.
- A failed container inspect returns `503`, not `404`.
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

## [2.3.1] - 2026-11-21

### Fixed

- GitHub Actions CI: backend flake8 and frontend eslint failures that blocked tests (unused imports and variables, a missing `FPDF` name, bare `except` clauses, export-spreadsheet complexity, an explicit `any`, setState-during-effect, and helpers moved out of a component file).
- Stale frontend tests that still expected the "Message Nebulus..." prompt and absolute API URLs.
- Removed a committed `test_output.txt` and ignored it going forward.

### Changed

- Version metadata set to 2.3.1 (`frontend/package.json`, Settings UI). The FastAPI app `version` is updated from the stale `2.0.0` string to `2.3.1`.

## [2.3.0] - 2026-11-13

Shipped on `main` as tag `v2.3.0`. Highlights from that release: MIT license, AGENTS.md baseline, develop/main history reconciliation, TabbyAPI `model_name` load payload, Excel and structured PDF conversation export, Gantry branding, frontend on port 3002, and `NEBULUS_CHROMA_URL` / `NEBULUS_LLM_URL` env names (legacy aliases still work).
