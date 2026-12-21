# Login rate limiting

`POST /api/auth/login` throttles failed logins in memory (`backend/utils/rate_limit.py`).
A caller who is locked out gets `429 Too Many Requests` with a `Retry-After` header, and no
password check runs.

## Behavior

- Two sliding-window buckets: per **email** (the primary control) and per **client IP**
  (a coarser backstop with a higher limit, because a LAN behind NAT can share one IP).
- Each attempt is **reserved atomically** (prune, check and record in one critical section)
  *before* the password is verified. The login handler runs in a threadpool and bcrypt releases
  the GIL, so a check-then-record sequence would let a burst of parallel guesses through.
  At most the configured number of attempts per bucket can reach `authenticate` per window.
  Unknown emails count the same as known ones.
- When a bucket fills, it is locked out for `LOGIN_LOCKOUT_SECONDS` (default 15 minutes). Each
  repeat lockout of the same key doubles the duration, with the doubling capped by
  `LOGIN_MAX_ESCALATION` (default 2, so 15, 30 and 60 minutes at most, never hours). Escalation
  is remembered for `LOGIN_ESCALATION_DECAY_SECONDS` (default 24 hours) after the last lockout
  ends. Cleanup sweeps keep escalated records until then, so repeat lockouts really escalate.
- A successful login clears the email bucket and gives back that one IP slot. It does not clear
  the IP bucket, so an attacker cannot reset it by logging in to an account they own.
- State is per worker and is lost on restart. With several uvicorn workers the effective limit is
  multiplied by the worker count, so run a single worker.

| Setting | Default | Meaning |
| --- | --- | --- |
| `LOGIN_RATE_LIMIT_ENABLED` | `true` | Master switch. Fails closed: only `false`, `0`, `no` or `off` disable it |
| `LOGIN_MAX_ATTEMPTS` | `5` | Attempts per email per window |
| `LOGIN_WINDOW_SECONDS` | `300` | Sliding window |
| `LOGIN_LOCKOUT_SECONDS` | `900` | Base lockout |
| `LOGIN_MAX_ESCALATION` | `2` | Cap on lockout doubling (`0` means a flat lockout) |
| `LOGIN_ESCALATION_DECAY_SECONDS` | `86400` | How long repeat-lockout escalation is remembered |
| `LOGIN_IP_MAX_ATTEMPTS` | `20` | Attempts per client IP per window (`0` disables the IP bucket) |

An unrecognized value for `LOGIN_RATE_LIMIT_ENABLED` is treated as enabled and logged as a
warning. A startup warning is logged if the limiter or the IP bucket is turned off.

## Visibility and unlock

- Each lockout writes one `auth.login_locked` audit event (email, IP, bucket, seconds) and one
  WARNING log line with the IP and a short hash of the email. Requests blocked during an existing
  lockout are not logged again. Passwords are never logged.
- A lockout can deny a known user their account for up to the lockout time. An administrator
  who resets the user's password (`PATCH /api/admin/users/{id}` with a `password`) also clears
  that user's lockout. Restarting Gantry clears all lockouts.

## Unknown emails and long passwords

- An unknown email is verified against a throwaway bcrypt hash, so it costs the same as a known
  email and response time does not reveal which accounts exist.
- bcrypt uses only 72 bytes, and bcrypt 5 raises on longer input. A password over 72 bytes is
  treated as a failed login (counted, 401), never a 500.

## Which client IP is used

The IP bucket keys on `request.client.host` exactly as the ASGI server resolves it. The app never
reads `X-Forwarded-For` itself.

uvicorn runs with proxy headers on. It only honours `X-Forwarded-For` when the connection comes
from an address in `--forwarded-allow-ips`, and then uses the **right-most address that is not
itself trusted**. This repository's run config (`backend/Dockerfile` and `docker-compose.yml`)
sets `--forwarded-allow-ips 127.0.0.1` explicitly. So:

- A request from 127.0.0.1 with `X-Forwarded-For: 198.51.100.7` is bucketed under 198.51.100.7.
- The same header from any other address is ignored, so a client that connects directly cannot
  choose its own bucket.
- If the proxy is not in the allow-list, every user shares the proxy's bucket. Never set the
  allow-list to `*`, in flags or in `FORWARDED_ALLOW_IPS`: any client could then spoof its bucket.

Tests that pin this: `TestLoginClientIp` in `backend/tests/test_auth_routes.py`.

## Deployment contract (with the TLS front, PR D)

Deploy this together with the TLS front. The proxy and the Nebulus launch flags live in the
infrastructure repository and are a separate approved change; this repository does not deploy them.

- Run uvicorn with `--proxy-headers --forwarded-allow-ips=127.0.0.1` (never `*`) and `--workers 1`.
- Bind Gantry to 127.0.0.1 so only the proxy can send requests that uvicorn will believe.
- The proxy must overwrite the header: `proxy_set_header X-Forwarded-For $remote_addr;`.
- Smoke test through the proxy: a spoofed `X-Forwarded-For: 1.2.3.4` from outside must appear in
  the audit table as the real client address.
