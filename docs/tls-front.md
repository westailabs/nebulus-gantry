# TLS in front of Gantry

Gantry's session cookie is the only credential (cookie-only auth, `HttpOnly`, `SameSite=Strict`). Over plain
HTTP on a LAN, anyone on the path can read it. Run Gantry on loopback and put a TLS proxy in front.

## Settings

| Variable | Value | Effect |
| --- | --- | --- |
| `BIND_HOST` | `127.0.0.1` (default) | Interface the server binds to. Only the TLS proxy on the same host can reach it. |
| `HTTPS_ENABLED` | `true` once served over https | The `session_token` cookie gets the `Secure` flag (login and logout). Default `false`. |
| `CORS_ORIGINS` | `https://gantry.example.com` | Exact browser origin(s), comma-separated. Never `*`. |
| `GANTRY_PORT` | `8000` (default) | Port for `python -m backend`. |

Notes:

- `python -m backend` reads `BIND_HOST` and `GANTRY_PORT`. If you start `uvicorn` yourself, pass
  `--host 127.0.0.1` (or `--host "$BIND_HOST"`). The docker-compose file does this and publishes the frontend
  on loopback only.
- A `Secure` cookie is dropped by browsers over plain http (except on `localhost`), so set
  `HTTPS_ENABLED=true` only when users really come in over https.
- Uvicorn trusts `X-Forwarded-For` from `127.0.0.1` by default, so the audit log records the real client
  address when the proxy runs on the same host and sets that header (the samples do).

## Startup check

Gantry refuses to start (`InsecureConfigError`) when `CORS_ORIGINS` contains `*` while CORS credentials are on,
because Starlette would then reflect any caller's `Origin` with `Access-Control-Allow-Credentials: true`.
Fix the variable; do not work around the check.

If you are changing `CORS_ORIGINS` on a running install, set it to the https origin **before** restarting a
build that contains this check, or the service will not come back up.

## Sample proxy configs

Not applied by anything in this repo. Copy, edit the host name and certificate paths, and apply them yourself.

- [`deploy/tls/Caddyfile.sample`](../deploy/tls/Caddyfile.sample): automatic certificates, or `tls internal` for a LAN name.
- [`deploy/tls/nginx-gantry.conf.sample`](../deploy/tls/nginx-gantry.conf.sample): bring your own certificate.
- Tailscale users can instead use `tailscale serve` to terminate TLS on the tailnet and proxy to
  `127.0.0.1:8000` and the frontend; keep Tailscale current. The `CORS_ORIGINS` value is then the
  `https://<machine>.<tailnet>.ts.net` origin.

The existing [Reverse Proxy Setup](wiki/Reverse-Proxy-Setup.md) wiki page has more nginx and Caddy options.

## Verify (read-only)

```bash
# Backend listens on loopback only (macOS/Linux)
lsof -nP -iTCP:8000 -sTCP:LISTEN
# Cookie is Secure after a login through the proxy
curl -si -X POST https://gantry.example.com/api/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"...","password":"..."}' | grep -i set-cookie
```

## Rollback

Set `HTTPS_ENABLED=false`, point `CORS_ORIGINS` back to the previous explicit origin list (not `*`; the
startup check will refuse it), and restart. To bind wider again set `BIND_HOST` explicitly. Reverting the
commit restores the previous behavior (hard-coded non-Secure cookie, no startup check).
