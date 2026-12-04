# Changelog

All notable changes to **Nebulus Gantry** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- Login now throttles failed attempts: after 5 failures per email in 5 minutes, or 20 per client IP, POST /api/auth/login returns 429 with Retry-After and escalating lockouts. Previously check_rate_limit_for_email existed but login() never called it. Tunable with LOGIN_RATE_LIMIT_ENABLED, LOGIN_MAX_ATTEMPTS, LOGIN_WINDOW_SECONDS, LOGIN_LOCKOUT_SECONDS and LOGIN_IP_MAX_ATTEMPTS (0 disables the IP bucket). Only failures count; a success clears the email bucket but not the IP bucket.

## [2.3.1] - 2026-11-21

### Fixed

- GitHub Actions CI: backend flake8 and frontend eslint failures that blocked tests (unused imports and variables, a missing `FPDF` name, bare `except` clauses, export-spreadsheet complexity, an explicit `any`, setState-during-effect, and helpers moved out of a component file).
- Stale frontend tests that still expected the "Message Nebulus..." prompt and absolute API URLs.
- Removed a committed `test_output.txt` and ignored it going forward.

### Changed

- Version metadata set to 2.3.1 (`frontend/package.json`, Settings UI). The FastAPI app `version` is updated from the stale `2.0.0` string to `2.3.1`.

## [2.3.0] - 2026-11-13

Shipped on `main` as tag `v2.3.0`. Highlights from that release: MIT license, AGENTS.md baseline, develop/main history reconciliation, TabbyAPI `model_name` load payload, Excel and structured PDF conversation export, Gantry branding, frontend on port 3002, and `NEBULUS_CHROMA_URL` / `NEBULUS_LLM_URL` env names (legacy aliases still work).
