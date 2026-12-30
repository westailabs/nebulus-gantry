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
