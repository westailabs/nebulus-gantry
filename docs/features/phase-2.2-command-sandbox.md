# Feature: Phase 2.2 — local adapter command sandbox

## 1. Overview

**Branch**: from `develop`. Restores `run_command` for the local runner adapter,
but only inside a verified sandbox. The sandbox is **off by default**.

Each command runs in a throwaway Linux namespace jail: separate user namespace
UID, no network, no parent environment, no parent `/proc`, and only that run's
`0700` workspace mounted read-write. The parent creates a unique `0700`
`mkdtemp` jail per command and deletes it in `finally`, including when the
child fails to launch. The child `pivot_root`s into that jail, mounts a
private tmpfs at `/tmp`, remounts system paths read-only, resolves every
interpreter symlink component, recreates those symlinks, binds only the
resolved interpreter directories, refuses to bind `$HOME` or an ancestor of
`$HOME` using the home path computed in the parent before `unshare`, and
drops every capability set. The runner image
has no Docker socket, so this chunk uses process namespaces rather than a
nested container.

User namespaces inside the Docker `gantry-runner` service (`uid 10001`,
`cap_drop: ALL`, `no-new-privileges`, read-only root) are **unverified** until
they are smoke-tested on Nebulus. Do not enable `GANTRY_LOCAL_AGENT_SANDBOX`
there until that smoke test passes.

## 2. Requirements

- [x] `GANTRY_LOCAL_AGENT_SANDBOX` off by default
- [x] Startup self-check: network blocked, parent loopback unreachable, parent
      env hidden, sibling workspace hidden, `/usr`, `/opt`, and the
      interpreter/venv prefixes read-only, no extra fds or sockets,
      capabilities cleared
- [x] `run_command` omitted unless the self-check passes
- [x] Process-group kill on timeout (`start_new_session` + `killpg`)
- [x] CPU, memory, pids, nproc, wall-clock, and output-size caps clamped to the
      run deadline
- [x] Allowlist remains Python / pytest / unittest; no shell; `--basetemp` and
      other path-bearing pytest flags are refused
- [x] Plumb N-A: `O_NOFOLLOW|O_NONBLOCK` opens, then `fstat` regular file with `nlink == 1`
- [x] Plumb N-B: diffs require `---` / `+++` headers
- [x] Lookout N6: reject `0.0.0.0/8`
- [x] Lookout N3: flag `conftest.py`, CI workflows, git hooks, `sitecustomize.py`,
      `.pth`, `pytest.ini`, `.envrc`, `pyproject.toml`, `setup.py`,
      `.pre-commit-config.yaml`, and `Makefile` in the approval UI
- [x] Apply diffs stay byte-identical to the approved patch. Touched paths stay
      scanned. Content refuse applies to `+` lines only, and only for
      high-confidence secret shapes. Weaker matches warn in the approval view.
      `-` and context lines never refuse. Weaker matches include unquoted
      secret-named assignments, URL credentials, Bearer tokens, and JSON
      password fields. The approval view shows `+` lines raw and masks `-`
      and context lines, including multiline PEM blocks. Stored records keep
      masked copies plus the content hash. The raw patch lives only in
      `plan.diff`, written without following symlinks. The owner deletes the
      plan on success, reject, or failure. A startup and periodic sweep is
      only a crash backstop: it is age-based (`max(2 * TTL, TTL + 10 minutes)`),
      skips tasks that hold `applying.lock`, never touches
      `.apply-patches`, and never follows symlinks.
      Secret-like filenames are not copied into the workspace. Binary and
      non-UTF-8 files are skipped in the snapshot and refused at apply. A
      text file turned into a binary or symlink is refused

## 3. Technical Implementation

| Area | Paths |
|------|--------|
| Sandbox parent | `backend/services/runner/sandbox.py` |
| Sandbox child | `backend/services/runner/sandbox_child.py` |
| Tools | `backend/services/runner/local_tools.py` |
| Redaction | `backend/services/redact.py` |
| Approval UI | `frontend/src/pages/Tasks.tsx` |
| Tests | `backend/tests/test_runner_sandbox.py` |

## 4. Verification Plan

- `python3 -m pytest backend/tests/test_runner_sandbox.py -v`
- `python3 -m pytest backend/tests -v`
- `flake8 backend`
- `cd frontend && npx tsc -b && npm test && npm run lint && npm run build`
- Live sandbox tests run (they do not skip) on hosts where user namespaces work
- User namespaces inside Docker `gantry-runner` on Nebulus remain unverified
