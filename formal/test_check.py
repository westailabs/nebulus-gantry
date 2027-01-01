#!/usr/bin/env python3
"""Small tests for the formal proof gate."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHECK = ROOT / "check.py"
REUSE = ROOT / "GantryChat" / "Reuse.lean"


def run_check(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECK), *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )


class CheckCliTests(unittest.TestCase):
    def test_help_does_not_run_the_check(self) -> None:
        proc = run_check("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("usage:", proc.stdout)
        self.assertNotIn("formal check passed", proc.stdout)
        self.assertNotIn("Build completed", proc.stdout)

    def test_dry_run_does_not_run_the_check(self) -> None:
        proc = run_check("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("dry-run:", proc.stdout)
        self.assertNotIn("formal check passed", proc.stdout)
        self.assertNotIn("Build completed", proc.stdout)


class CheckGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._reuse_text = REUSE.read_text(encoding="utf-8")
        self._extra_files: list[Path] = []

    def tearDown(self) -> None:
        REUSE.write_text(self._reuse_text, encoding="utf-8")
        for path in self._extra_files:
            if path.exists():
                path.unlink()

    def _plant_reuse(self, snippet: str) -> None:
        REUSE.write_text(self._reuse_text + "\n" + snippet + "\n", encoding="utf-8")

    def _assert_fails(self) -> None:
        proc = run_check()
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_clean_tree_passes(self) -> None:
        proc = run_check()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("formal check passed", proc.stdout)

    def test_unimported_lean_file_fails(self) -> None:
        orphan = ROOT / "Orphan.lean"
        orphan.write_text("def orphan : Nat := 1\n", encoding="utf-8")
        self._extra_files.append(orphan)
        self._assert_fails()

    def test_axiom_after_comment_fails(self) -> None:
        self._plant_reuse("/- hidden -/ axiom planted : False")
        self._assert_fails()

    def test_simp_axiom_fails(self) -> None:
        self._plant_reuse("@[simp] axiom planted : False")
        self._assert_fails()

    def test_private_axiom_fails(self) -> None:
        self._plant_reuse("private axiom planted : False")
        self._assert_fails()

    def test_split_debug_option_fails(self) -> None:
        self._plant_reuse("set_option\n  debug.skipKernelTC true")
        self._assert_fails()

    def test_theorem_outside_namespace_fails(self) -> None:
        self._plant_reuse("theorem Outside.bad : True := by native_decide")
        self._assert_fails()

    def test_abbrev_native_decide_fails(self) -> None:
        self._plant_reuse("abbrev sneaky : True := by native_decide")
        self._assert_fails()

    def test_def_prop_native_decide_fails(self) -> None:
        self._plant_reuse(
            "set_option linter.defProp false\n"
            "def sneakyDef : True := by native_decide"
        )
        self._assert_fails()


if __name__ == "__main__":
    unittest.main()
