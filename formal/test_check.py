#!/usr/bin/env python3
"""Small tests for the formal proof gate."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHECK = ROOT / "check.py"
REUSE = ROOT / "GantryChat" / "Reuse.lean"
GANTRY = ROOT / "GantryChat.lean"
RULES = ROOT / "GantryChat" / "Rules.lean"
LAKEFILE = ROOT / "lakefile.toml"
OUTSIDE = ROOT.parent / "_plant_outside_formal"

INVALID_PROOF = """
open Lean Elab Command
set_option debug.skipKernelTC true
elab "plant_invalid" : command => do
  let decl := Declaration.thmDecl {
    name := `ReviewInvalid
    levelParams := []
    type := mkConst ``False
    value := mkConst ``True.intro
  }
  liftCoreM <| addDecl decl
plant_invalid
"""


def run_check(*args: str, cwd: Path | None = None, check: Path | None = None):
    target = check or CHECK
    return subprocess.run(
        [sys.executable, str(target), *args],
        cwd=cwd or ROOT,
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
        self._gantry_text = GANTRY.read_text(encoding="utf-8")
        self._rules_text = RULES.read_text(encoding="utf-8")
        self._lakefile_text = LAKEFILE.read_text(encoding="utf-8")
        self._extra_files: list[Path] = []
        self._extra_dirs: list[Path] = []

    def tearDown(self) -> None:
        REUSE.write_text(self._reuse_text, encoding="utf-8")
        GANTRY.write_text(self._gantry_text, encoding="utf-8")
        RULES.write_text(self._rules_text, encoding="utf-8")
        LAKEFILE.write_text(self._lakefile_text, encoding="utf-8")
        for path in self._extra_files:
            if path.exists():
                path.unlink()
        for path in self._extra_dirs:
            if path.exists():
                shutil.rmtree(path)

    def _plant_reuse(self, snippet: str) -> None:
        REUSE.write_text(self._reuse_text + "\n" + snippet + "\n", encoding="utf-8")

    def _write_extra(self, body: str) -> Path:
        extra = ROOT / "Extra.lean"
        extra.write_text(body, encoding="utf-8")
        self._extra_files.append(extra)
        return extra

    def _add_extra_lib(self) -> None:
        LAKEFILE.write_text(
            self._lakefile_text + '\n[[lean_lib]]\nname = "Extra"\n',
            encoding="utf-8",
        )

    def _import_extra_from_root(self) -> None:
        GANTRY.write_text("import Extra\n" + self._gantry_text, encoding="utf-8")

    def _assert_fails(self, reason: str) -> None:
        proc = run_check()
        combined = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0, combined)
        self.assertIn(reason, combined)

    def test_clean_tree_passes(self) -> None:
        proc = run_check()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("formal check passed", proc.stdout)
        self.assertIn("leanchecker accepted GantryChat", proc.stdout)

    def test_unimported_lean_file_fails(self) -> None:
        orphan = ROOT / "Orphan.lean"
        orphan.write_text("def orphan : Nat := 1\n", encoding="utf-8")
        self._extra_files.append(orphan)
        self._assert_fails("Lean files not imported by the root module")

    def test_axiom_after_comment_fails(self) -> None:
        self._plant_reuse("/- hidden -/ axiom planted : False")
        self._assert_fails("project axioms are not allowed")

    def test_simp_axiom_fails(self) -> None:
        self._plant_reuse("@[simp] axiom planted : False")
        self._assert_fails("project axioms are not allowed")

    def test_private_axiom_fails(self) -> None:
        self._plant_reuse("private axiom planted : False")
        self._assert_fails("project axioms are not allowed")

    def test_split_debug_option_fails(self) -> None:
        self._plant_reuse("set_option\n  debug.skipKernelTC true")
        self._assert_fails("set_option debug.* is not allowed")

    def test_comment_adjacent_debug_option_fails(self) -> None:
        self._plant_reuse("set_option/-x-/debug.skipKernelTC true")
        self._assert_fails("set_option debug.* is not allowed")

    def test_theorem_outside_namespace_fails(self) -> None:
        self._plant_reuse("theorem Outside.bad : True := by native_decide")
        self._assert_fails("project axioms are not allowed")

    def test_abbrev_native_decide_fails(self) -> None:
        self._plant_reuse("abbrev sneaky : True := by native_decide")
        self._assert_fails("project axioms are not allowed")

    def test_def_prop_native_decide_fails(self) -> None:
        self._plant_reuse(
            "set_option linter.defProp false\n"
            "def sneakyDef : True := by native_decide"
        )
        self._assert_fails("project axioms are not allowed")

    def test_harmless_string_with_debug_option_passes(self) -> None:
        self._plant_reuse(
            'def plantedNote : String := "set_option debug.skipKernelTC true"'
        )
        proc = run_check()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("formal check passed", proc.stdout)

    def test_toml_escaped_debug_option_fails(self) -> None:
        LAKEFILE.write_text(
            self._lakefile_text
            + '\nmoreLeanArgs = ["-Ddebug\\u002eskipKernelTC=true"]\n',
            encoding="utf-8",
        )
        self._assert_fails("lakefile.toml: debug.* option is not allowed")

    def test_extra_lib_unused_axiom_fails(self) -> None:
        self._write_extra("axiom hiddenExtra : False\n")
        self._add_extra_lib()
        self._import_extra_from_root()
        self._assert_fails("lakefile.toml is not on the approved allowlist")

    def test_extra_lib_native_decide_fails(self) -> None:
        self._write_extra("theorem extraNative : True := by native_decide\n")
        self._add_extra_lib()
        self._import_extra_from_root()
        self._assert_fails("lakefile.toml is not on the approved allowlist")

    def test_extra_kernel_invalid_encoded_option_fails(self) -> None:
        self._write_extra(
            "import Lean\n"
            "open Lean Elab Command\n"
            "elab \"plant_invalid\" : command => do\n"
            "  let decl := Declaration.thmDecl {\n"
            "    name := `ReviewInvalid\n"
            "    levelParams := []\n"
            "    type := mkConst ``False\n"
            "    value := mkConst ``True.intro\n"
            "  }\n"
            "  liftCoreM <| addDecl decl\n"
            "plant_invalid\n"
        )
        self._add_extra_lib()
        self._import_extra_from_root()
        LAKEFILE.write_text(
            LAKEFILE.read_text(encoding="utf-8")
            + '\nmoreLeanArgs = ["-Ddebug\\u002eskipKernelTC=true"]\n',
            encoding="utf-8",
        )
        self._assert_fails("lakefile.toml: debug.* option is not allowed")

    def test_extra_imported_by_rules_fails(self) -> None:
        self._write_extra("axiom hiddenExtra : False\n")
        self._add_extra_lib()
        RULES.write_text("import Extra\n" + self._rules_text, encoding="utf-8")
        self._assert_fails("lakefile.toml is not on the approved allowlist")

    def test_srcdir_outside_formal_fails(self) -> None:
        OUTSIDE.mkdir()
        self._extra_dirs.append(OUTSIDE)
        (OUTSIDE / "Extra.lean").write_text(
            "axiom hiddenExtra : False\n"
            "theorem extraFalse : False := hiddenExtra\n",
            encoding="utf-8",
        )
        LAKEFILE.write_text(
            self._lakefile_text
            + '\nsrcDir = "../_plant_outside_formal"\n'
            + '\n[[lean_lib]]\nname = "Extra"\n',
            encoding="utf-8",
        )
        self._import_extra_from_root()
        self._assert_fails("lakefile.toml is not on the approved allowlist")

    def test_package_audit_rejects_nonprefix_axiom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "formal"
            shutil.copytree(
                ROOT,
                dest,
                ignore=shutil.ignore_patterns(".lake"),
            )
            (dest / "Extra.lean").write_text(
                "axiom hiddenExtra : False\n",
                encoding="utf-8",
            )
            gantry = dest / "GantryChat.lean"
            gantry.write_text(
                "import Extra\n" + gantry.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            lakefile = dest / "lakefile.toml"
            lakefile.write_text(
                lakefile.read_text(encoding="utf-8")
                + '\n[[lean_lib]]\nname = "Extra"\n',
                encoding="utf-8",
            )
            build = subprocess.run(
                ["lake", "build"],
                cwd=dest,
                text=True,
                capture_output=True,
            )
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            spec = importlib.util.spec_from_file_location(
                "planted_check",
                dest / "check.py",
            )
            self.assertIsNotNone(spec)
            self.assertIsNotNone(spec.loader)
            planted_check = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(planted_check)
            modules = planted_check.package_modules(dest)
            self.assertIn("Extra", modules)
            with self.assertRaises(planted_check.CheckError) as raised:
                planted_check.audit_environment(dest, modules)
            self.assertIn("project axioms are not allowed", str(raised.exception))

    def test_leanchecker_rejects_kernel_invalid_proof(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "formal"
            shutil.copytree(
                ROOT,
                dest,
                ignore=shutil.ignore_patterns(".lake"),
            )
            check = dest / "check.py"
            text = check.read_text(encoding="utf-8")
            disabled = text.replace(
                "    scan_debug_options(root)\n",
                "    pass  # scan disabled so leanchecker must catch the plant\n",
            )
            self.assertNotEqual(disabled, text)
            check.write_text(disabled, encoding="utf-8")
            reuse = dest / "GantryChat" / "Reuse.lean"
            reuse.write_text(
                "import Lean\n" + reuse.read_text(encoding="utf-8") + INVALID_PROOF,
                encoding="utf-8",
            )
            proc = run_check(cwd=dest, check=check)
            combined = proc.stdout + proc.stderr
            self.assertNotEqual(proc.returncode, 0, combined)
            self.assertIn("leanchecker rejected", combined)


if __name__ == "__main__":
    unittest.main()
