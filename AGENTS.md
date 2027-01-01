# Agent and engineer guide

## What Gantry is

Nebulus Gantry is the web interface to Nebulus, a private, local-first AI
server. The owner's vision is: “Nebulus to me is an AI sitting on my desk...
Gantry is my window into that machine. My desktop should be AI.”

Local models are preferred. A cloud model is a deliberate configuration
choice, not a default. See [architecture](docs/architecture.md).

## Repository map

- `backend/`: FastAPI application, routers, services, models, and tests.
- `frontend/`: React, TypeScript, Vite application and tests.
- `deploy/`: current Compose web proxy, TLS samples, and legacy deployment
  reference.
- `scripts/`, `bin/`, `Makefile`: guarded stack startup and developer commands.
- `docs/`: architecture, runbook, decisions, development notes, and wiki.
- `docker-compose.yml`: isolated local Compose stack.

## Local setup

Use Docker Engine with Compose v2. Copy `.env.example` to `.env`, configure
the required settings locally, and never commit or print `.env`. The task
runner needs distinct `GANTRY_RUNNER_TOKEN` and `GANTRY_APPLY_TOKEN` values,
each at least 32 characters. See [local testing](docs/local-testing.md).

```bash
./scripts/gantry-start --dry-run
bin/gantry start
```

Use `bin/gantry start --ollama` to start the optional local Ollama profile.
The startup script runs the network isolation gate; do not start services with
plain `docker compose up`. The browser UI defaults to `http://localhost:3002`.

## Test, lint, and build

From the repository root:

```bash
make test
make test-frontend
flake8 backend
cd frontend && npm ci && npm run lint && npm test && npm run build
```

The CI workflow runs backend flake8 and pytest, then frontend ESLint and
Vitest. `bin/gantry validate` runs pre-commit hooks when installed.

## Branch and documentation rules

- Create a feature branch and open a PR into `develop`.
- Do not push or merge to `main`. Do not force-push.
- Do not commit directly to `develop`; use review through the PR.
- Update the relevant documentation whenever a change affects documented
  behavior, setup, operations, or configuration.
- Keep secrets, credentials, private host details, and `.env` files out of
  commits.

## Start here

Read [architecture](docs/architecture.md), [runbook](docs/runbook.md), and the
[documentation index](docs/README.md). See [AI directives](AI_DIRECTIVES.md)
and [workflow](WORKFLOW.md) for additional project guidance.

## Code style

- Backend: Python 3.12, FastAPI, SQLAlchemy 2, Pydantic schemas, services in `backend/services/`, routes in `backend/routers/`.
- Frontend: React 19, TypeScript, Vite 7, Tailwind CSS v4, Zustand stores.
- Follow patterns already in `backend/` and `frontend/src/` and the notes in `CONTEXT.md`. Prefer small, focused diffs. Type-hint new Python; use existing component patterns in the UI.
- Pre-commit currently runs trailing-whitespace, end-of-file-fixer, check-yaml, detect-private-key, flake8, ansible-lint, markdownlint, yamllint, djLint, stylelint, eslint, and pytest.

## Git workflow

- Branch off `develop`, not `main`. Conventional commits (`feat:`, `fix:`, `docs:`, `chore:`).
- Merge with `--no-ff`. Never commit straight to `main` or `develop`.
- Keep feature branches local until Jason approves a push or pull request. Do not push, publish, or open a PR unless he asked for that specific action.
- `main` and `develop` have diverged in this repo; do not merge them unless he asks.

## Security and privacy

- Never commit secrets, tokens, or `.env` files. Name environment variables only; never print values.
- Never read vault files or `~/.config/neo4j-shared.env`.
- No proprietary O'Reilly data in this repo or in agent context. Pattern-level problems only.
- Ask before installing packages, changing remotes, merging, pushing, or restarting services.

Current environment variable names (values belong in `.env`, not here):

- `DATABASE_URL`, `SECRET_KEY`, `SESSION_EXPIRE_HOURS`, `GANTRY_DATA_DIR`
- `NEBULUS_CHROMA_URL` (legacy alias: `CHROMA_HOST`) — Gantry's **private** memory Chroma, default port 8001
- `NEBULUS_LLM_URL` (legacy alias: `TABBY_HOST`), `NEBULUS_LLM_API_KEY`, `NEBULUS_DEFAULT_MODEL`
- `CORS_ORIGINS`, `VITE_API_URL`, `BIND_HOST`, `HTTPS_ENABLED`
- `ATOM_BASE_URL`, `OVERLORD_ROUTING_ENABLED`, `NEBULUS_NETWORK`
- `GANTRY_RUNNER_ADAPTER` (`mock`, `grok`, or `local`)
- Local coding agent: `GANTRY_LOCAL_AGENT_URL` (default `http://localhost:11434`; loopback, `ollama`, or private hosts only), `GANTRY_LOCAL_AGENT_MODEL` (default `qwen3.6:27b`), `GANTRY_LOCAL_AGENT_MAX_STEPS` (default 30), `GANTRY_LOCAL_AGENT_TIMEOUT_SECONDS` (default 600), `GANTRY_LOCAL_AGENT_MAX_TOKENS`, `GANTRY_LOCAL_AGENT_MAX_OUTPUT_TOKENS`, `GANTRY_LOCAL_AGENT_MAX_TOOL_CALLS_PER_TURN`, `GANTRY_LOCAL_AGENT_TOOL_OUTPUT_CAP`, `GANTRY_LOCAL_AGENT_WORKSPACE_ROOT`, `GANTRY_LOCAL_AGENT_SANDBOX` (default off), `GANTRY_LOCAL_AGENT_COMMAND_TIMEOUT`, `GANTRY_LOCAL_AGENT_SANDBOX_CPU_SECONDS`, `GANTRY_LOCAL_AGENT_SANDBOX_MEMORY_BYTES`, `GANTRY_LOCAL_AGENT_SANDBOX_PIDS`, `GANTRY_LOCAL_AGENT_SANDBOX_OUTPUT_BYTES`

## Deployment topology

The Compose stack publishes `gantry-web` on `gantry-edge` (not internal);
the API, runner, apply, and Ollama services use `gantry-internal`. On Colima,
`host.docker.internal` can reach host LTM services; binding their ports to
loopback does not isolate them. The isolation gate checks this boundary. The
pre-Phase 1A host-network Compose file is
`deploy/legacy/docker-compose.host.yml` and is reference-only.

## Agent boundaries

- Canonical run path is Docker Compose via `bin/gantry`. Check existing architecture before proposing new abstractions.
- For significant features: read `docs/AI_INSIGHTS.md`, draft a plan / spec under `docs/features/`, and wait for approval before coding.
- Update or add tests for the code you change. After meaningful lessons, update `docs/AI_INSIGHTS.md`.
- Wiki or remote doc pushes require explicit approval.

## Nebulus shared services

- Shared RAG in the West AI Labs ecosystem is `shared-rag` on port **8002**. The old **shared** ChromaDB on port 8001 is retired; do not treat Gantry as a client of that shared instance.
- Gantry may still use a **private** Chroma for its own long-term memory. On this branch, compose sets `NEBULUS_CHROMA_URL=http://127.0.0.1:8001`. That process is external — this `docker-compose.yml` does not start it.
- `NEBULUS_LLM_URL` empty means unset (no silent `localhost:5000` fallback); health reports `LLM not configured`. Compose leaves it empty until you set it (e.g. `http://ollama:11434` after seeding). The isolation gate refuses host LLM via `docker-compose.egress.yml`.
- Optional integration with Nebulus Atom via `ATOM_BASE_URL` (default `http://localhost:8010`) and overlord/orchestrator routes.

## Key files and directories

| Path | Purpose |
|------|---------|
| `backend/main.py` | FastAPI app entry point, CORS, router registration |
| `backend/config.py` | Settings loaded from environment variables |
| `backend/platform.py` | LLM / Chroma URL resolution |
| `backend/models/` | ORM models (user, conversation, message, session, and others) |
| `backend/schemas/` | Pydantic request/response schemas |
| `backend/services/` | Business logic (auth, chat, LLM, memory, graph, Docker, overlord, …) |
| `backend/services/runner/` | Task runner: plan → preview → approve; adapters `mock`, `grok`, `local` |
| `backend/routers/` | API routes (`auth`, `chat`, `admin`, plus documents, personas, overlord, orchestrator, …) |
| `frontend/src/stores/` | Zustand stores |
| `frontend/src/services/api.ts` | HTTP client |
| `frontend/src/pages/` | Route-level pages |
| `docker-compose.yml` | Guarded Compose stack; web proxy publishes the UI |
| `bin/gantry` | CLI for compose, tests, and validate |

## Generated or restricted files

- Do not commit `.env`, `data/*.db`, or `venv/` / `.venv/`.
- Do not edit `.claude/cache/` or similar tool caches.
- `bin/gantry test` should run backend pytest; if you find it still pointing at a missing `venv/` or at root `tests/` only, fix that wrapper rather than inventing a third command.
