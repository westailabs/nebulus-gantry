# Local testing (Phase 1A)

Run Gantry on a laptop without host networking or a Docker socket mount.
The only published port is **gantry-web** (default `127.0.0.1:3002`).

## Prerequisites

### Shared

- Docker Engine + Docker Compose v2
- Git
- Copy `.env.example` → `.env` and set names only (never commit `.env`)
- Optional: [Grok CLI](https://docs.x.ai/) installed and signed in on the host
  (for the real adapter). The mock adapter needs **no** CLI and **no** network
  to an LLM.

### (a) Ubuntu 24.04 in WSL2 (Windows PC)

1. Install WSL2 + Ubuntu 24.04.
2. Install Docker Desktop for Windows with the **WSL2 backend**, and enable
   integration for your Ubuntu distro — **or** install Docker Engine inside
   Ubuntu (either works; Compose must be available as `docker compose`).
3. Clone this repo inside the Linux filesystem (e.g. `~/src/nebulus-gantry`),
   not under `/mnt/c/...`, for better bind-mount performance.
4. Ensure ports you care about are free on Windows/WSL: default Gantry web
   **3002**. Existing Ollama (**11434**) and Neo4j (**7474** / **7687**) are
   **not** published by this stack.

### (b) Apple Silicon Mac mini (macOS)

1. Install Docker Desktop (or Colima / OrbStack) with Compose v2.
2. Clone the repo; images are multi-arch (`linux/arm64`).
3. Same port notes as WSL2. To point at a host Ollama:

   ```bash
   export NEBULUS_LLM_URL=http://host.docker.internal:11434
   ```

   Compose adds `host.docker.internal:host-gateway` for Linux/WSL compatibility.

## Start the stack

```bash
cp .env.example .env
# Optional: change published port if 3002 is taken
# GANTRY_HOST_PORT=3010

# Dry-run: print mounts (and RO flags), bind address, port, profiles
./scripts/gantry-start --dry-run
# or: make dry-run

# Start (detached)
./scripts/gantry-start --detach
# or: make start
# or: docker compose up --build -d
```

Open `http://127.0.0.1:3002/` (or your `GANTRY_HOST_PORT`).

Create an admin user if needed (see README), then sign in.

Optional Ollama profile (in-compose LLM):

```bash
./scripts/gantry-start --detach --profile ollama
```

Default runner adapter is **mock** (`GANTRY_RUNNER_ADAPTER=mock`).

## Smoke test (mock adapter)

With the stack up and a user that can log in:

```bash
export GANTRY_SMOKE_EMAIL='you@example.com'
export GANTRY_SMOKE_PASSWORD='your-password'
make smoke
# or: python3 scripts/smoke_mock.py
```

What it does:

1. Login
2. Create a task
3. Run plan → frozen preview (diff)
4. Deny → workspace unchanged
5. Re-run plan
6. Reject approve without `confirm`
7. Approve with confirm → apply once
8. Replay approve (no-op / reject)
9. Best-effort audit check for `runner.*` actions

### Manual UI path

1. Open **Tasks** in the nav.
2. Enter a prompt → **Create & plan**.
3. Review plan + frozen diff.
4. **Deny** (optional) → **Re-run plan**.
5. Check the confirm box, then **Approve & apply** (separate step from create).
6. Admin → Audit (or API) for `runner.plan`, `runner.preview`, `runner.deny` /
   `runner.approve`, `runner.apply`.

## Optional: real Grok CLI

1. Install and sign in to the Grok CLI on the host (binary not shipped).
2. Mount it read-only into the runner (example env — adjust path):

   ```bash
   # in .env — names only; set paths for your machine
   GANTRY_RUNNER_ADAPTER=grok
   GANTRY_GROK_BINARY=/usr/local/bin/grok
   # Compose should bind-mount the host binary :ro into the runner container
   ```

3. Restart the stack and run a task from the UI. Plan mode only
   (`build_cli_command` + `--permission-mode plan`); no always-approve flags.

## Stop and clean up

```bash
docker compose down
# Remove app DB / secret / worktrees volumes:
docker compose down -v
# Or delete named volumes explicitly after `docker volume ls | grep gantry`
```

Worktrees live in the `gantry-worktrees` volume (default). Removing volumes
deletes task worktrees and SQLite data.

## Port conflicts / troubleshooting

| Symptom | Fix |
|---------|-----|
| Port 3002 in use | `GANTRY_HOST_PORT=3010` (and matching `CORS_ORIGINS`) |
| Cannot reach API from browser | Use the **web** URL only; api/runner/apply are internal |
| Want host Ollama | `NEBULUS_LLM_URL=http://host.docker.internal:11434` |
| Want in-compose Ollama | `--profile ollama` and point LLM URL at `http://ollama:11434` |
| Admin Docker buttons dead | Expected: `GANTRY_DOCKER_HOST` unset; no docker.sock |
| Smoke login fails | Set `GANTRY_SMOKE_EMAIL` / `GANTRY_SMOKE_PASSWORD` |
| Build on Apple Silicon | Use current Docker; bases are multi-arch slim/alpine |

Dry-run log: `data/gantry-start.log`.
