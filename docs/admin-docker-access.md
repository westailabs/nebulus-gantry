# Admin Docker access (service restart and logs)

The admin routes `GET /api/admin/services`, `POST /api/admin/services/{name}/restart` and
`GET /api/admin/logs/{name}` talk to Docker. They are limited to Gantry's own containers and
use an explicit Docker connection.

## Required setting

Set one of these before starting the backend. There is no implicit fallback.

| Variable | Meaning |
| --- | --- |
| `GANTRY_DOCKER_HOST` | Docker endpoint URL, for example `unix:///var/run/docker.sock`. Wins over `DOCKER_HOST`. |
| `DOCKER_HOST` | Standard Docker variable, used when `GANTRY_DOCKER_HOST` is not set. |

If neither is set, Docker management is disabled: the backend logs an error at startup and
the admin service routes return `503` with the reason. Gantry does not read the Docker CLI
context (for example `colima`), which docker-py 7.2 and later can pick up when `DOCKER_HOST`
is unset. Set the value to the socket of the Docker engine that runs Gantry's containers.

## Which containers are reachable

A container is reachable when either rule matches:

| Variable | Meaning | Default |
| --- | --- | --- |
| `GANTRY_DOCKER_ALLOWED_PROJECTS` | Comma-separated Docker Compose project names. A container is allowed when its `com.docker.compose.project` label is listed. | `nebulus-gantry` |
| `GANTRY_DOCKER_ALLOWED_CONTAINERS` | Comma-separated exact container names. | empty |

Everything else is denied with `403`, for unknown names too. Names that start with `shared-`
(the shared LTM containers, `shared-neo4j` and `shared-rag`) are always denied, even if they
are listed or carry an allowed label. Restart and log requests look the container up by exact
name; IDs and partial names are not accepted. The services list shows only reachable containers.

To manage another container from the admin page, add its exact name to
`GANTRY_DOCKER_ALLOWED_CONTAINERS`. Never add `shared-*` names; they are refused anyway.

## Before a redeploy

1. Set `GANTRY_DOCKER_HOST` (or `DOCKER_HOST`) in the backend's environment.
2. Set `GANTRY_DOCKER_ALLOWED_CONTAINERS` or `GANTRY_DOCKER_ALLOWED_PROJECTS` if the containers
   you manage from the admin page are not in the `nebulus-gantry` compose project.
3. Reinstall dependencies; `docker` is pinned to `>=7.0.0,<8`.
4. After the restart, `GET /api/admin/services` should list only Gantry's containers.
   A `503` that names the missing setting means step 1 was skipped.

## Rollback

Revert the commit and redeploy. The previous behavior (any container whose name contains
`nebulus`, `tabby`, `chroma` or `gantry`, and the Docker CLI context fallback) returns.
