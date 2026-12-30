# Feature: Phase 2 chunk 1 — local coding-agent adapter

## 1. Overview

**Branch**: from `develop`. Adds a `local` runner adapter beside `mock` and `grok`.

The adapter drives a tool-calling loop against a local OpenAI-compatible model
(owner default: qwen3.6:27b on Ollama). Scope is static HTML/CSS/JS sites and
Python projects. The result is a unified diff plus a step log for the existing
plan → preview → approve flow.

Out of scope for this chunk: git push, GitHub tokens, publish, container sandbox,
Node frameworks, network tools.

## 2. Requirements

- [x] `local` adapter with tools `list_files`, `read_file`, `write_file`,
      `run_command`, `finish`
- [x] Hard step limit (default 30), per-task wall clock, token/output cap
- [x] Per-task workspace under a configurable root; reject absolute paths, `..`,
      and escaping symlinks
- [x] Command allowlist: Python and test commands only
- [x] Model URL allowlist: loopback, `ollama`, or private hosts; `trust_env=False`
- [x] Tests with a fake model client (no real Ollama in CI)
- [x] Docs for adapter limits and env vars

## 3. Technical Implementation

| Area | Paths |
|------|--------|
| Adapter | `backend/services/runner/adapters/local.py` |
| Workspace / tools | `backend/services/runner/local_workspace.py`, `local_tools.py` |
| Preview | existing `PlanResult` diff + steps |
| Tests | `backend/tests/test_local_runner_adapter.py` |

## 4. Verification Plan

- `python3 -m pytest backend/tests -v`
- `flake8 backend`
- `cd frontend && npm test && npm run lint`
- Live qwen3.6:27b is not required in CI
