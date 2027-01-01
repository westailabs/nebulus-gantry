# Feature: Phase 2 chunk 1 — local coding-agent adapter

## 1. Overview

**Branch**: from `develop`. Adds a `local` runner adapter beside `mock` and `grok`.

The adapter drives a tool-calling loop against a local OpenAI-compatible model
(owner default: qwen3.6:27b on Ollama). Scope is static HTML/CSS/JS sites and
Python projects. The result is a unified diff plus a step log for the existing
plan → preview → approve flow.

Out of scope for this chunk: git push, GitHub tokens, publish, Node frameworks,
and network tools. Command execution is phase 2.2 and stays off unless
`GANTRY_LOCAL_AGENT_SANDBOX` is enabled and the sandbox self-check passes. See
`docs/features/phase-2.2-command-sandbox.md`.

## 2. Requirements

- [x] `local` adapter with tools `list_files`, `read_file`, `write_file`, `finish`
- [x] Hard step limit (default 30), per-task wall clock, token/output cap,
      per-turn tool-call cap
- [x] Unique per-run workspace (`tempfile.mkdtemp`) under a configurable root;
      reject absolute paths, `..`, `.git`, dead or escaping symlinks, hard links,
      FIFOs, and non-UTF-8 files
- [x] Model URL allowlist shared with vision: loopback, `ollama`, or private
      hosts; unwrap IPv4-mapped IPv6; reject unspecified, link-local, multicast,
      and reserved addresses; `trust_env=False`
- [x] Tool output and summaries redacted before preview storage. Apply uses the
      raw `plan.diff` after a content-hash check. Touched paths stay scanned.
      High-confidence secrets on `+` lines refuse the plan. Weaker matches
      warn, including unquoted assignments, URL credentials, Bearer tokens,
      and JSON password fields. `-` and context lines never refuse. Stored
      records and the Tasks display keep masked copies. The raw patch lives
      only in `plan.diff` under `GANTRY_PLAN_ROOT`. The owner deletes that
      file after apply, reject, or failure. A crash-backstop sweep removes
      unlocked plans older than `max(2 * TTL, TTL + 10 minutes)` and skips
      locked tasks and `.apply-patches`. Binary and non-UTF-8
      files are skipped.
- [x] Tests with a fake model client (no real Ollama in CI)
- [x] Docs for adapter limits and env vars

CI for this repo sets `REQUIRE_NEBULUS_ATOM=1` so Atom-dependent checks fail
closed when Atom is required. The local adapter itself does not call Atom.

## 3. Technical Implementation

| Area | Paths |
|------|--------|
| Adapter | `backend/services/runner/adapters/local.py` |
| Shared model URL check | `backend/services/local_model_url.py` |
| Workspace / tools | `backend/services/runner/local_workspace.py`, `local_tools.py` |
| Preview | existing `PlanResult` diff + steps |
| Tests | `backend/tests/test_local_runner_adapter.py` |

## 4. Verification Plan

- `python3 -m pytest backend/tests -v`
- `flake8 backend`
- `cd frontend && npx tsc --noEmit && npm test && npm run lint && npm run build`
- Live qwen3.6:27b is not required in CI
