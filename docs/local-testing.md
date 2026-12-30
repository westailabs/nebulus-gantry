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
3. Same port notes as WSL2. Host Ollama via `host.docker.internal` is blocked
   by the isolation gate; use the in-compose `ollama` profile instead.

## Start the stack

```bash
cp .env.example .env
# Required: distinct internal tokens (each >= 32 chars; legacy GANTRY_INTERNAL_TOKEN refused)
# openssl rand -hex 32  → GANTRY_RUNNER_TOKEN
# openssl rand -hex 32  → GANTRY_APPLY_TOKEN  (must differ)
# Optional: change published port if 3002 is taken
# GANTRY_HOST_PORT=3010

# Dry-run: print mounts (and RO flags), bind address, port, profiles;
# also notes creating ./workspaces if missing (bind-mount overrides)
./scripts/gantry-start --dry-run
# or: make dry-run

# Start (detached). Runs the network isolation gate first (fail closed).
# Checks: gantry-internal is Internal=true; work containers attach only to
# that network; LTM containers/networks stay separate; no extra_hosts /
# host-gateway / host.docker.internal; work containers and gantry-web are
# unprivileged with no NET_ADMIN, NET_RAW, or docker.sock. Check 6 is
# supporting evidence: a throwaway probe on gantry-internal (cap_drop ALL)
# must fail to reach shared-neo4j, shared-rag, the Docker gateway,
# host.lima.internal, 192.168.5.2 (ports 7474, 7687, 8000, 8002, 8003,
# 3001, 4000), and a public IP. DNS failure fails closed; a connect
# timeout on the internal network still counts as isolated.
# Check 6 scores each target on its own result: open fails; unreachable or timeout is isolated; refused fails, including refused from the gateway or an LTM container IP; NXDOMAIN is isolated for that name only; any other DNS error (SERVFAIL, timeout) fails closed. The gateway is also probed on 22, 2375 and 2376. The LTM containers' real IPs, read from `docker network inspect` of the LTM networks (Containers[].IPv4Address), are probed and must be unreachable. The probe exits 0 whenever it ran and prints one `RESULT` line per target; a nonzero exit means the probe crashed and fails closed, and a missing result fails closed. Lookout rules (pending Jason's approval): the gate reads the live gantry-internal network and requires Internal=true plus `com.docker.network.bridge.gateway_mode_ipv4: isolated`; if IPv6 is enabled, `gateway_mode_ipv6` must be isolated too. A refused gateway counts as isolated only when that holds; gateway port 22 is a required canary and any open gateway port fails. LTM container IPs, 192.168.5.2 and 1.1.1.1 must be unreachable or time out. For names, NXDOMAIN and EAI_AGAIN are isolated only when every one of those IP probes passed; a name that resolves fails; any other probe error fails closed. `gantry-internal` pins `gateway: 172.31.0.1` in its IPAM config because, with isolated gateway mode, Docker leaves the gateway out of `docker network inspect` unless it is set explicitly, and check 6 needs the gateway IP. `gantry-internal` sets `com.docker.network.bridge.gateway_mode_ipv4: isolated` (Docker Engine 28+).
# Plain `docker compose up|start|restart` is refused unless the gate set
# GANTRY_GATE_OK. Use bin/gantry start or ./scripts/gantry-compose.
# Non-Nebulus hosts only: GANTRY_SKIP_ISOLATION_GATE=1 (exact value;
# WARNING + audit row). Skip audit is written with a short-lived
# `docker run --network none` of the local nebulus-gantry-backend:local
# image (no pull, API user 10001:10001) mounting gantry-data at /app/data.
# Host volume paths are not visible on Colima. Unverified on real Colima.
./scripts/gantry-start --detach
# or: make start
# or: bin/gantry start
# docker compose wrappers: ./scripts/gantry-compose up --detach
# stop: bin/gantry stop   # or: make stop
```

Open `http://127.0.0.1:3002/` (or your `GANTRY_HOST_PORT`).

Create an **admin** user if needed (see README), then sign in. Task
plan/approve/apply are **admin-only**.

Optional Ollama profile (in-compose LLM on the internal network):

```bash
./scripts/gantry-start --detach --profile ollama
```

`NEBULUS_LLM_URL` defaults to **empty** (no silent `localhost:5000` fallback;
`/api/health` reports `LLM not configured`). Ollama runs as uid `10001` with
`HOME`/`OLLAMA_MODELS` under the `ollama-models` volume (`/var/lib/ollama`).
Compose runs a one-shot `ollama-init` (root) that `chown`s the volume before
ollama starts. Ollama sits on `gantry-internal` (`internal: true`), so it
**cannot pull** from the internet. Seed first, then point the API at it:

```bash
# 1) Create volume, chown as root, then pull as uid 10001 (needs host egress)
docker volume create nebulus-gantry_ollama-models 2>/dev/null || true
docker run --rm -u 0:0 -v nebulus-gantry_ollama-models:/var/lib/ollama busybox:1.36.1 \
  sh -c 'mkdir -p /var/lib/ollama/models && chown -R 10001:10001 /var/lib/ollama'
docker run --rm -u 10001:10001 \
  -e HOME=/var/lib/ollama -e OLLAMA_MODELS=/var/lib/ollama/models \
  -v nebulus-gantry_ollama-models:/var/lib/ollama \
  ollama/ollama:0.6.5 pull gemma2:2b
# (Compose project prefix may differ — check `docker volume ls | grep ollama`.)
# 2) Start the profile, then set NEBULUS_LLM_URL=http://ollama:11434 in .env
```

Image tag is pinned (`ollama/ollama:0.6.5`).

Default runner adapter is **mock** (`GANTRY_RUNNER_ADAPTER=mock`) and requires
`GANTRY_ENV=dev|test|local` (compose default `dev`). The Tasks UI mock banner
appears only when `/api/health` reports `mock_adapter: true`. Set
`GANTRY_RUNNER_ADAPTER=grok` for the real CLI, or `local` for the local
coding-agent adapter.

### Local coding-agent adapter

`GANTRY_RUNNER_ADAPTER=local` runs a tool-calling loop against a local
OpenAI-compatible model (owner default **qwen3.6:27b** on Ollama). The runner
copies the task worktree into a unique per-run workspace, lets the model call
`list_files`, `read_file`, `write_file`, and `finish`, then returns a unified
diff plus a step log to the existing preview flow. The git worktree stays
read-only until approve/apply. `run_command` is offered only when
`GANTRY_LOCAL_AGENT_SANDBOX=1` **and** a startup self-check proves the sandbox
works. The default is off.

Limits (override with env vars):

- Hard step limit `GANTRY_LOCAL_AGENT_MAX_STEPS` (default 30)
- Per-task wall clock `GANTRY_LOCAL_AGENT_TIMEOUT_SECONDS` (default 600)
- Per-completion cap `GANTRY_LOCAL_AGENT_MAX_TOKENS` (default 2048) and
  cumulative output cap `GANTRY_LOCAL_AGENT_MAX_OUTPUT_TOKENS` (default 16384)
- Per-turn tool-call cap `GANTRY_LOCAL_AGENT_MAX_TOOL_CALLS_PER_TURN` (default 8)
- Tool output cap `GANTRY_LOCAL_AGENT_TOOL_OUTPUT_CAP` (default 8000)
- Command sandbox `GANTRY_LOCAL_AGENT_SANDBOX` (default off). When enabled,
  commands run in a namespace jail with `GANTRY_LOCAL_AGENT_COMMAND_TIMEOUT`
  (default 30s), CPU `GANTRY_LOCAL_AGENT_SANDBOX_CPU_SECONDS` (default 10),
  memory `GANTRY_LOCAL_AGENT_SANDBOX_MEMORY_BYTES` (default 512MiB), pids
  `GANTRY_LOCAL_AGENT_SANDBOX_PIDS` (default 32), and output
  `GANTRY_LOCAL_AGENT_SANDBOX_OUTPUT_BYTES` (default 65536)

`GANTRY_LOCAL_AGENT_URL` defaults to `http://localhost:11434` in code. The host
must be loopback, `ollama`, or a private address. Unspecified, link-local,
multicast, reserved, `0.0.0.0/8`, and IPv4-mapped public addresses are refused.
The HTTP client that talks to the model sets `trust_env=False`. With the compose
`ollama` profile, set `GANTRY_LOCAL_AGENT_URL=http://ollama:11434` and pull
`qwen3.6:27b` after seeding. File tools stay inside the per-run directory under
`GANTRY_LOCAL_AGENT_WORKSPACE_ROOT` (compose default `/tmp/gantry-local-agent`
on the runner tmpfs). Absolute paths, `..`, `.git`, dead or escaping symlinks,
hard links, FIFOs, and other non-regular files are refused. File opens use
`O_NOFOLLOW|O_NONBLOCK` and then `fstat`. Secret-like files such as `.env` and
`id_rsa` are not copied into the workspace. The file tools themselves make no
network calls. The adapter's model client is the OpenAI-compatible request to
`GANTRY_LOCAL_AGENT_URL`. Sandboxed commands have no network. Each command gets
a unique `0700` jail that is deleted afterwards, including when the child
fails to launch. The jail resolves every symlink component of the interpreter path, recreates
those symlinks, and binds only the resolved venv and stdlib directories
read-only. The parent records `$HOME` and its ancestors before `unshare`.
The jail never binds `$HOME` or an ancestor of `$HOME`; a bind that
would do so refuses to start. The self-check fails if any extra file
descriptor remains, if `/opt` is writable, or if the interpreter or venv
prefix is writable. Tool output and the finish summary are passed through
secret redaction. Touched paths are still scanned. Content refuse applies to
`+` lines only, and only for high-confidence shapes: prefixed tokens
(`ghp_`, `gho_`, `github_pat_`, and similar), PEM private-key headers, JWTs,
AKIA/ASIA keys, Slack/GitLab/Google tokens, and
`password|secret|token|api_key = "<literal>"`. Weaker matches only warn in
the approval view, including unquoted secret-named assignments, URL
credentials, Bearer tokens, and JSON password fields. `-` and context lines
never refuse. The approval view shows `+` lines raw and masks `-` and
context lines, including a multiline PEM block. A removed secret is
flagged with the value masked. The stored preview, logs, error text, and
the apply record keep masked copies plus the content hash. The raw patch
lives only in `plan.diff` (mode `0600`) inside a `0700` task directory
under `GANTRY_PLAN_ROOT`. Writes use a temp file and rename so a planted
symlink is not followed. Reads and writes keep CRLF bytes. Apply checks
that hash, writes the raw patch byte-identical, and deletes `plan.diff`
after apply, reject, expiry, or failure. The owner deletes its own plan.
A startup sweep and a periodic timer are only a crash backstop. The sweep
never reads the in-memory preview store. It deletes an unlocked task
directory only when `plan.diff` (or the directory) is older than
`max(2 * preview TTL, preview TTL + 10 minutes)`. While apply runs it
holds an exclusive `fcntl.flock` on `applying.lock` in the task directory,
and the sweep skips any locked task whatever its age. Apply patches are
written under `GANTRY_PLAN_ROOT/.apply-patches`, which the sweep never
touches, and are removed in a `finally` block after each apply. Failed
`.plan.*.tmp` writes are removed the same way. The sweep `lstat`s every
entry, skips symlinked task directories and files, and never deletes
outside the plan root.
Path errors name only the header type and line, and line errors do not
include the secret. Binary and non-UTF-8 files stay out of the snapshot
and diff, are listed as skipped, and apply refuses any change to them. A plan
that turns an existing text file into a binary or a symlink is refused. The approval UI flags
`conftest.py`, CI workflow files, git hooks, and other files that can change
test or install behavior (`sitecustomize.py`, `.pth`, `pytest.ini`, `.envrc`,
`pyproject.toml`, `setup.py`, `.pre-commit-config.yaml`, `Makefile`). This
chunk does not add git push or GitHub tokens. The runner still has no Docker
socket; the command sandbox is a namespace jail, not a nested container.
User namespaces inside the Docker `gantry-runner` container are unverified
until they are smoke-tested on Nebulus. Keep `GANTRY_LOCAL_AGENT_SANDBOX` off
there until that smoke test passes.

### Host LLM / egress (opt-in)

`gantry-internal` is `internal: true` (no host egress). **`gantry-edge` is not
internal** — it carries **only `gantry-web`** (published UI on
`127.0.0.1:${GANTRY_HOST_PORT:-3002}`). `gantry-api` / runner / apply / ollama
are internal-only; web also joins internal so nginx can proxy to the API.

The isolation gate refuses `docker-compose.egress.yml`: that overlay adds
`extra_hosts` (`host.docker.internal:host-gateway`) and attaches api/runner
to `gantry-edge`. Work containers must stay on `gantry-internal` only.
`gantry-web` is the control proxy and may join both `gantry-edge` and
`gantry-internal`.

**Colima / lima + LTM:** On Colima/lima, `host.docker.internal` and
`host.lima.internal` reach **Mac loopback**. Binding LTM ports on the Mac
to `127.0.0.1` does **not** isolate containers that can still reach the
host gateway. Isolation comes from the Docker network: work containers run
on `gantry-internal` (`internal: true`). The start gate inspects that
network and probes from a throwaway container; any successful connection
to shared-neo4j (`7687`/`7474`), shared-rag (`8002`), the Docker gateway,
Colima's host address (`host.lima.internal` / `192.168.5.2`), or a public
IP refuses start. The in-VM Colima firewall approach was abandoned on
2026-12-25 because it hung Colima boot.

Workspaces use the named volume `gantry-workspaces` (avoids `compose up`
failing when `./workspaces` is missing).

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
   GANTRY_GROK_BINARY=/opt/grok/grok
   # GANTRY_GROK_BINARY_HOST=/path/on/host/to/linux-grok
   # then: ./scripts/gantry-start --detach -f docker-compose.yml -f docker-compose.grok.yml
   ```

3. Restart the stack and run a task from the UI. Plan mode only
   (`build_cli_command` + `--permission-mode plan`); no always-approve flags.

**macOS caveat:** a Homebrew / Desktop Grok binary is Mach-O and will not run
inside the Linux runner container. Use a Linux build of the CLI (or run the
grok adapter outside Docker). `--json-schema` values must be compact
single-line JSON (newlines are refused).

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
| Isolation gate refuses start | Work containers must stay on `gantry-internal`; do not attach LTM or add extra_hosts |
| Want host Ollama | Isolation gate refuses the egress overlay (extra_hosts + second network) |
| compose up fails on tokens | Set distinct 32+ char `GANTRY_RUNNER_TOKEN` / `GANTRY_APPLY_TOKEN`; remove `GANTRY_INTERNAL_TOKEN` |
| MOCK_ADAPTER_ACTIVE | Expected when `GANTRY_ENV=dev` + adapter=mock; set `GANTRY_RUNNER_ADAPTER=grok` or `local` otherwise |
| Want in-compose Ollama | Seed models (egress once), then `--profile ollama` + `NEBULUS_LLM_URL=http://ollama:11434` |
| macOS grok binary fails in container | Use a Linux grok binary or run the adapter outside Docker |
| Admin Docker buttons dead | Expected: `GANTRY_DOCKER_HOST` unset; no docker.sock |
| Smoke login fails | Set `GANTRY_SMOKE_EMAIL` / `GANTRY_SMOKE_PASSWORD` |
| Build on Apple Silicon | Use current Docker; bases are multi-arch slim/alpine |

Dry-run log: `data/gantry-start.log`.
