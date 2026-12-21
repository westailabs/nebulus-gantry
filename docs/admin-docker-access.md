# Admin Docker access (service restart and logs)

The admin routes `GET /api/admin/services`, `POST /api/admin/services/{name}/restart` and
`GET /api/admin/logs/{name}` talk to Docker. They are limited to Gantry's own containers and
use an explicit Docker connection.

## Required setting

Set `GANTRY_DOCKER_HOST` before starting the backend if the admin list, restart and log
buttons should work. There is no implicit fallback.

| Variable | Meaning |
| --- | --- |
| `GANTRY_DOCKER_HOST` | Docker endpoint URL. Must be a `unix://` absolute socket path, for example `unix:///var/run/docker.sock`. |

If it is unset, Docker management is disabled: the backend logs an error at startup and the
admin list, restart and log routes return `503` with the reason, even if a platform adapter
(nebulus-core / Prime / Edge) is loaded. Those routes never fall back to the adapter, which
would otherwise run `docker compose` or `pm2` outside the allowlist. Gantry does not read
`DOCKER_HOST` or the Docker CLI context (for example `colima`). `tcp://` and every other
scheme are refused. Leaving `GANTRY_DOCKER_HOST` unset is the safest default: the admin
buttons stay off.

## Which containers are reachable

A container is reachable when either rule matches:

| Variable | Meaning | Default |
| --- | --- | --- |
| `GANTRY_DOCKER_ALLOWED_CONTAINERS` | Comma-separated exact container names. This is the default allowlist. | empty |
| `GANTRY_DOCKER_ALLOWED_PROJECTS` | Comma-separated Docker Compose project names. A container is allowed when its `com.docker.compose.project` label is listed. Opt-in; leave empty unless you intend to trust that label. | empty |

Everything else is denied with `403`, for unknown names too. Names that start with `shared-`
(the shared LTM containers, `shared-neo4j` and `shared-rag`) are always denied, even if they
are listed or carry an allowed label. That deny is by name prefix only: it does not inspect
labels or IDs, and a container renamed away from `shared-*` would no longer match it.
Restart and log requests look the container up by exact name; IDs and partial names are not
accepted. The services list shows only reachable containers.

To manage another container from the admin page, add its exact name to
`GANTRY_DOCKER_ALLOWED_CONTAINERS`. Never add `shared-*` names; they are refused anyway.

The compose-project rule trusts the `com.docker.compose.project` label on the container.
Anyone who can create containers on the same Docker engine can set that label, so the
project allowlist is only as trustworthy as access to that engine. Exact names are the
safer default. Do not add a Gantry route that creates or relabels containers without
re-reviewing this allowlist.

## Before a redeploy

1. Decide whether the admin list/restart/log buttons should work. The safer default is to
   leave `GANTRY_DOCKER_HOST` unset, which keeps those routes at `503`.
2. If they should work, set `GANTRY_DOCKER_HOST` to the engine's `unix://` socket in the
   backend's environment (on Nebulus, a separate IaC change; do not set `DOCKER_HOST` or
   `DOCKER_CONTEXT`). Set `GANTRY_DOCKER_ALLOWED_CONTAINERS` to the exact names to manage,
   and leave `GANTRY_DOCKER_ALLOWED_PROJECTS` empty unless you are opting into labels.
3. Reinstall dependencies; `docker` is pinned to `>=7.0.0,<8`.
4. After the restart, `GET /api/admin/services` should list only the named containers, or
   return `503` if the host was left unset. A `shared-*` restart or log request should be
   `403` once the host is set.

## Rollback

Revert the commits from this change and redeploy. That restores the old substring name
filter, the `docker.from_env()` Docker CLI context fallback, and the platform-adapter
fallback for admin list and restart. Applying that revert, or redeploying the reverted
code, needs Jason's yes.
