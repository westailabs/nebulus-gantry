# TLS in front of Gantry

Gantry's session cookie is the only credential (cookie-only auth, `HttpOnly`, `SameSite=Strict`). Over plain
HTTP on a LAN, anyone on the path can read it. Run Gantry on loopback and put a TLS proxy in front.

## Settings

| Variable | Value | Effect |
| --- | --- | --- |
| `BIND_HOST` | `127.0.0.1` (default) | Interface the server binds to. Only the TLS proxy on the same host can reach it. |
| `HTTPS_ENABLED` | `true` once served over https | The `session_token` cookie gets the `Secure` flag (login and logout). Default `false`. |
| `CORS_ORIGINS` | `https://gantry.example.com` | Exact browser origin(s), comma-separated. Never `*` or `null`. |
| `GANTRY_PORT` | `8000` (default) | Port for `python -m backend`. |
| `GANTRY_ALLOWED_HOSTS` | `gantry.example.com` (placeholder) | Extra host names the Vite dev server accepts (dev server only). |

## Who reads `BIND_HOST`

Only `python -m backend`, the backend Dockerfile and `docker-compose.yml` read `BIND_HOST`. A service that
runs `uvicorn backend.main:app` directly, such as a LaunchDaemon, **ignores it** unless its command line
passes `--host`. An explicit `--host 0.0.0.0` (or `BIND_HOST=0.0.0.0`) always wins, so a host that currently
binds wide stays wide until its own configuration changes.

For the Nebulus host, the service definition must pass `--host 127.0.0.1` (or switch to `python -m backend`
with `BIND_HOST=127.0.0.1`). That change, together with the TLS proxy, the certificate, the firewall rules and
the live `CORS_ORIGINS` / `HTTPS_ENABLED` values, belongs to the infrastructure repo
(`nebulus-mac-mini-4-pro`) and needs its own approved change. Nothing in this repo applies it.

## Running behind the proxy

Start uvicorn with explicit proxy trust and a single worker:

```bash
uvicorn backend.main:app --host 127.0.0.1 --port 8003 \
  --proxy-headers --forwarded-allow-ips=127.0.0.1 --workers 1
```

- `--proxy-headers --forwarded-allow-ips=127.0.0.1`: trust `X-Forwarded-For` / `X-Forwarded-Proto` only from
  the proxy on this host. **Never `*`**: with `*` uvicorn takes the left-most (client-forged) address. The
  audit log and the login rate limiter then see the real client address, and `request.url.scheme` becomes
  `https`. `python -m backend` sets this explicitly.
- `--workers 1`: the login rate limiter is per-worker.
- Production serves a **static frontend build** from the proxy, not the Vite dev server and not `--reload`
  (those are dev tools; the compose stack is dev-only).
- Route `/api/` straight to the backend. If the API went through Vite's proxy, the backend would see Vite's
  address and every client would share one rate-limit bucket.

## Secure cookie

The cookie is `Secure` when `HTTPS_ENABLED=true` **or** when the request really arrived over https (uvicorn
rewrites the scheme from `X-Forwarded-Proto` for trusted proxies). As a second guard, startup refuses a
non-loopback `https://` origin while `HTTPS_ENABLED` is not true, so a forgotten flag cannot go unnoticed.

A `Secure` cookie is dropped by browsers over plain http (except on `localhost`).

## Startup checks

Gantry refuses to start (`InsecureConfigError`) when, with CORS credentials on:

- `CORS_ORIGINS` contains `*` (Starlette would reflect any caller's `Origin` with
  `Access-Control-Allow-Credentials: true`);
- `CORS_ORIGINS` contains `null` (sandboxed iframes and `file://` pages);
- `CORS_ORIGINS` has a non-loopback `https://` origin and `HTTPS_ENABLED` is not true;
- `HTTPS_ENABLED` is true and `CORS_ORIGINS` has a non-loopback `http://` origin.

It only warns when the bind host is not loopback, and warns harder when `HTTPS_ENABLED` is also false.
Fix the variables; do not work around the checks.

If you change `CORS_ORIGINS` on a running install, set it to the https origin and `HTTPS_ENABLED=true`
**before** restarting a build that contains these checks, or the service will not come back up.

## Containers

- `backend/Dockerfile` binds `BIND_HOST` (default `127.0.0.1`). With bridge networking (`docker run -p`) the
  container must listen on `0.0.0.0` inside, so set `BIND_HOST=0.0.0.0` **and** publish on loopback only:
  `-p 127.0.0.1:8000:8000`.
- `docker-compose.yml` runs the backend with `network_mode: host` on `BIND_HOST` (default `127.0.0.1`) and
  publishes the frontend on `127.0.0.1:3002`. The frontend container is on the bridge network and cannot reach
  a loopback-bound backend, so either run Vite on the host with `GANTRY_API_PROXY=http://127.0.0.1:8000`,
  or set `BIND_HOST` to the docker bridge gateway address (the default `GANTRY_API_PROXY` value) for the dev
  stack only.

## Sample proxy configs

Not applied by anything in this repo. Copy, edit the host name, certificate paths and ports, and apply them
yourself. The backend upstream is `127.0.0.1:8003` on Nebulus (a dev checkout uses `8000`).

- [`deploy/tls/Caddyfile.sample`](../deploy/tls/Caddyfile.sample): automatic certificates, or `tls internal`
  for a LAN name.
- [`deploy/tls/nginx-gantry.conf.sample`](../deploy/tls/nginx-gantry.conf.sample): bring your own certificate.
  Includes `client_max_body_size 12m` (document uploads are up to 10 MB), the Mozilla intermediate AEAD
  cipher list, no session tickets, `X-Forwarded-For` overwritten with `$remote_addr`, and `/api/` routed
  straight to the backend (the health route is `/api/health`).
- Certificates for a LAN or tailnet name: a Tailscale certificate (`tailscale cert`, or `tailscale serve`, which
  also gives the real origin `https://<machine>.<tailnet>.ts.net`; the review's minimum is Tailscale 1.106.3),
  or mkcert / Caddy `tls internal` with the CA trusted on each client. OCSP stapling applies only to a
  public-CA certificate.
- Private key: owned by root (or the proxy user), mode `0600`, in a directory of mode `0750`; never in this
  repo or a world-readable path.
- HSTS starts at `max-age=300` in the samples. Ramp to 1 day, 1 week, then 1 year after clean traffic.
  Browsers ignore HSTS for IP-literal hosts, so use a name.
- On a LAN host, listen on the LAN address only and make sure the firewall allows 443 (and 80 if the redirect
  stays). Do not leave an unencrypted proxy port as a second way in.

The existing [Reverse Proxy Setup](wiki/Reverse-Proxy-Setup.md) wiki page has more nginx and Caddy options.

## Verify (read-only)

```bash
# Backend listens on loopback only (macOS/Linux)
lsof -nP -iTCP:8003 -sTCP:LISTEN
# Cookie is Secure after a login through the proxy
curl -si -X POST https://gantry.example.com/api/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"...","password":"..."}' | grep -i set-cookie
```

## Rollback

Revert the commit(s) to restore the previous behavior (hard-coded non-Secure cookie, no startup checks, no
`python -m backend`). To keep the code but go back to plain http: set `HTTPS_ENABLED=false`, point
`CORS_ORIGINS` at an explicit **http** origin list (not `*`, not `null`; the startup checks refuse those and
refuse https origins without `HTTPS_ENABLED`), restart, and expect to log in again. To bind wider again set
`BIND_HOST` explicitly.
