"""Offline mock adapter: deterministic diff for ``GANTRY_MOCK.txt``, never applied."""
from __future__ import annotations

import hashlib
from pathlib import Path

from backend.services.runner.adapters.base import PlanResult
from backend.services.runner.diffs import make_file_diff

MOCK_FILENAME = "GANTRY_MOCK.txt"


class MockAdapter:
    name = "mock"

    def run_plan(self, task_id: str, prompt: str, worktree_path: str) -> PlanResult:
        prompt_digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]
        line = f"mock task={task_id} prompt_sha256={prompt_digest}\n"
        target = Path(worktree_path) / MOCK_FILENAME
        if target.is_file():
            old = target.read_text(encoding="utf-8")
            new = old if old.endswith("\n") or not old else old + "\n"
            new += line
            action = "Append a line to"
        else:
            old = None
            new = "Gantry mock runner output\n" + line
            action = "Create"
        diff = make_file_diff(MOCK_FILENAME, old, new)
        return PlanResult(
            diff=diff,
            steps=[
                f"Inspect worktree for {MOCK_FILENAME}",
                f"{action} {MOCK_FILENAME}",
                "Present the frozen diff for approval",
            ],
            summary=f"{action} {MOCK_FILENAME} (mock adapter, no network or CLI).",
            adapter=self.name,
        )
