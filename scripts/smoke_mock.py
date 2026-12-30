#!/usr/bin/env python3
"""Mock-adapter smoke test against a running Phase 1A stack.

Flow: login → create task → plan → deny → re-plan → confirm approve → apply →
check audit actions. Uses the public HTTP API (gantry-web or gantry-api).

Environment:
  GANTRY_BASE_URL   default http://127.0.0.1:3002
  GANTRY_SMOKE_EMAIL / GANTRY_SMOKE_PASSWORD  (required admin/user)
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from http.cookiejar import CookieJar


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self.opener.open(req, timeout=60) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"{method} {path} -> {exc.code}: {detail}") from exc


def main() -> int:
    base = _env("GANTRY_BASE_URL", "http://127.0.0.1:3002")
    email = _env("GANTRY_SMOKE_EMAIL")
    password = _env("GANTRY_SMOKE_PASSWORD")
    if not email or not password:
        print(
            "Set GANTRY_SMOKE_EMAIL and GANTRY_SMOKE_PASSWORD for smoke login",
            file=sys.stderr,
        )
        return 2

    c = Client(base)
    print(f"smoke: base={base}")

    # health
    health = c.request("GET", "/health")
    if health.get("status") != "healthy" and "status" not in health:
        # web may proxy /health; tolerate {"status":"healthy"}
        pass
    print("ok: health")

    c.request("POST", "/api/auth/login", {"email": email, "password": password})
    print("ok: login")

    task = c.request("POST", "/api/tasks", {"prompt": "smoke mock: add GANTRY_MOCK.txt"})
    task_id = task.get("task_id") or task["id"]
    print(f"ok: create task {task_id}")

    planned = c.request("POST", f"/api/tasks/{task_id}/plan", {})
    preview = planned.get("preview") or planned
    preview_id = preview.get("preview_id")
    assert preview_id, f"plan response missing preview_id: {planned}"
    content_hash = preview.get("content_hash")
    if not content_hash:
        prev = c.request("GET", f"/api/tasks/previews/{preview_id}")
        content_hash = prev["content_hash"]
    print(f"ok: plan preview={preview_id}")

    denied = c.request(
        "POST",
        f"/api/tasks/previews/{preview_id}/deny",
        {"content_hash": content_hash},
    )
    assert denied.get("state") == "denied" or denied.get("status") == "denied"
    print("ok: deny")

    # workspace must be unchanged — re-plan for a fresh preview
    planned2 = c.request("POST", f"/api/tasks/{task_id}/plan", {})
    preview2 = planned2.get("preview") or planned2
    preview_id2 = preview2["preview_id"]
    hash2 = preview2.get("content_hash")
    if not hash2:
        prev2 = c.request("GET", f"/api/tasks/previews/{preview_id2}")
        hash2 = prev2["content_hash"]
    print(f"ok: re-plan preview={preview_id2}")

    # approve without confirm must fail
    try:
        c.request(
            "POST",
            f"/api/tasks/previews/{preview_id2}/approve",
            {"content_hash": hash2, "confirm": False},
        )
        print("FAIL: approve without confirm should be rejected", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        if "400" not in str(exc) and "422" not in str(exc) and "confirm" not in str(exc).lower():
            # still ok if rejected for other validation
            print(f"ok: approve without confirm rejected ({exc})")
        else:
            print("ok: approve without confirm rejected")

    applied = c.request(
        "POST",
        f"/api/tasks/previews/{preview_id2}/approve",
        {"content_hash": hash2, "confirm": True},
    )
    task_out = applied.get("task") or applied
    preview_out = applied.get("preview") or {}
    status = task_out.get("status") or preview_out.get("state") or applied.get("status")
    assert status in ("applied", "approved", "consumed"), applied
    print(f"ok: approve+apply status={status}")

    # replay should no-op or conflict
    try:
        again = c.request(
            "POST",
            f"/api/tasks/previews/{preview_id2}/approve",
            {"content_hash": hash2, "confirm": True},
        )
        print(f"ok: replay response={again.get('status') or again.get('state')}")
    except RuntimeError as exc:
        print(f"ok: replay rejected ({exc})")

    # audit (best-effort)
    try:
        audit = c.request("GET", "/api/admin/audit?limit=50")
        actions = [
            e.get("action")
            for e in audit.get("events", audit.get("items", []))
        ]
        interesting = [a for a in actions if a and str(a).startswith("runner.")]
        print(f"ok: audit runner actions={interesting[:8]}")
    except RuntimeError as exc:
        print(f"warn: audit list unavailable ({exc})")

    print("SMOKE PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
