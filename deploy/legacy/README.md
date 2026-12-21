# Legacy compose files

`docker-compose.host.yml` is the **pre-Phase 1A** host-network stack (Docker
socket mounted, ports published on the host). It is kept for reference only and
is **not** the supported run path.

Use the repository-root `docker-compose.yml` (via `./scripts/gantry-start`) for
local Phase 1A. Do not point automation or docs at these legacy files.
