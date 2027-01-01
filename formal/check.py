#!/usr/bin/env python3
"""Build the Lean model and reject incomplete or kernel-bypassing proofs."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ROOT_MODULE = "GantryChat"
ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
IMPORT_LINE = re.compile(r"^(?:public\s+|private\s+)?import\s+([A-Za-z0-9_.]+)\s*$")
DEBUG_OPTION = re.compile(r"set_option\s+debug\.")


class CheckError(Exception):
    """A gate failure that should exit nonzero."""


def fail(message: str) -> None:
    raise CheckError(message)


def run(cmd: list[str], root: Path, **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=root,
        text=True,
        capture_output=True,
        **kwargs,
    )


def project_lean_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.rglob("*.lean")):
        if ".lake" in path.parts:
            continue
        files.append(path)
    return files


def module_name_for(path: Path, root: Path) -> str:
    rel = path.relative_to(root).with_suffix("")
    return ".".join(rel.parts)


def module_path_for(module: str, root: Path) -> Path:
    return root.joinpath(*module.split(".")).with_suffix(".lean")


def _skip_line_comment(text: str, i: int) -> int:
    while i < len(text) and text[i] != "\n":
        i += 1
    return i


def _skip_block_comment(text: str, i: int) -> int:
    depth = 1
    i += 2
    while i < len(text) and depth:
        if text.startswith("/-", i):
            depth += 1
            i += 2
        elif text.startswith("-/", i):
            depth -= 1
            i += 2
        else:
            i += 1
    return i


def _copy_string(text: str, i: int, out: list[str]) -> int:
    out.append('"')
    i += 1
    while i < len(text):
        ch = text[i]
        out.append(ch)
        if ch == "\\" and i + 1 < len(text):
            out.append(text[i + 1])
            i += 2
            continue
        i += 1
        if ch == '"':
            break
    return i


def strip_lean_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(text):
        if text.startswith("--", i):
            i = _skip_line_comment(text, i + 2)
        elif text.startswith("/-", i):
            i = _skip_block_comment(text, i)
        elif text[i] == '"':
            i = _copy_string(text, i, out)
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def parse_imports(path: Path) -> list[str]:
    imports: list[str] = []
    stripped = strip_lean_comments(path.read_text(encoding="utf-8"))
    for raw in stripped.splitlines():
        line = raw.strip()
        match = IMPORT_LINE.match(line)
        if match:
            imports.append(match.group(1))
    return imports


def imported_project_modules(root: Path) -> set[str]:
    root_file = module_path_for(ROOT_MODULE, root)
    if not root_file.is_file():
        fail(f"root module {ROOT_MODULE} is missing")
    seen: set[str] = set()
    stack = [ROOT_MODULE]
    while stack:
        module = stack.pop()
        if module in seen:
            continue
        seen.add(module)
        path = module_path_for(module, root)
        if not path.is_file():
            continue
        for imported in parse_imports(path):
            if module_path_for(imported, root).is_file():
                stack.append(imported)
    return seen


def check_imports(root: Path) -> None:
    imported = imported_project_modules(root)
    missing = []
    for path in project_lean_files(root):
        module = module_name_for(path, root)
        if module not in imported:
            missing.append(str(path.relative_to(root)))
    if missing:
        fail("Lean files not imported by the root module:\n" + "\n".join(missing))


def scan_debug_options(root: Path) -> None:
    problems: list[str] = []
    for path in project_lean_files(root):
        stripped = collapse_ws(strip_lean_comments(path.read_text(encoding="utf-8")))
        if DEBUG_OPTION.search(stripped):
            problems.append(f"{path.relative_to(root)}: set_option debug.* is not allowed")
    lakefile = root / "lakefile.toml"
    if lakefile.is_file():
        text = collapse_ws(lakefile.read_text(encoding="utf-8"))
        if "debug." in text:
            problems.append("lakefile.toml: debug.* option is not allowed")
    if problems:
        fail("Debug option scan failed:\n" + "\n".join(problems))


def lake_build(root: Path) -> None:
    proc = subprocess.run(["lake", "build"], cwd=root, text=True)
    if proc.returncode != 0:
        fail("lake build failed")


AUDIT_LEAN = r"""
import Lean
import GantryChat

open Lean

def isProjectModule (moduleName : Name) : Bool :=
  moduleName == `GantryChat || (`GantryChat).isPrefixOf moduleName

def kindOf : ConstantInfo → String
  | .thmInfo _ => "theorem"
  | .defnInfo _ => "def"
  | .opaqueInfo _ => "opaque"
  | .axiomInfo _ => "axiom"
  | _ => "other"

#eval show CoreM Unit from do
  let env ← getEnv
  let mut audited := 0
  for (name, info) in env.constants.toList do
    match env.getModuleIdxFor? name with
    | none => pure ()
    | some idx =>
      let moduleName := env.header.moduleNames[idx.toNat]!
      if isProjectModule moduleName then
        let kind := kindOf info
        if kind == "axiom" then
          IO.println s!"AXIOM {name}"
        else if kind == "theorem" || kind == "def" || kind == "opaque" then
          audited := audited + 1
          let axs ← collectAxioms name
          let rendered :=
            if axs.isEmpty then
              "none"
            else
              String.intercalate "," (axs.toList.map toString)
          IO.println s!"DECL {kind} {name} AXIOMS {rendered}"
  IO.println s!"COUNT {audited}"
"""


def audit_environment(root: Path) -> None:
    proc = run(["lake", "env", "lean", "--stdin"], root, input=AUDIT_LEAN)
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        fail("environment audit failed to run")

    audited = 0
    project_axioms: list[str] = []
    bad: list[str] = []
    for line in proc.stdout.splitlines():
        if line.startswith("COUNT "):
            audited = int(line.split()[1])
            continue
        if line.startswith("AXIOM "):
            project_axioms.append(line.split(" ", 1)[1])
            continue
        if not line.startswith("DECL "):
            continue
        parts = line.split(" ")
        if len(parts) < 5 or parts[3] != "AXIOMS":
            fail(f"unreadable audit line: {line}")
        name = parts[2]
        axioms = " ".join(parts[4:])
        if axioms == "none":
            continue
        extra = [ax for ax in axioms.split(",") if ax not in ALLOWED_AXIOMS]
        if extra:
            bad.append(f"{name}: {', '.join(extra)}")
    if project_axioms:
        fail("project axioms are not allowed:\n" + "\n".join(project_axioms))
    if audited == 0:
        fail("environment audit found no project declarations")
    if bad:
        fail("unexpected axioms:\n" + "\n".join(bad))
    print(
        f"Audited {audited} project declarations; "
        f"axioms limited to {sorted(ALLOWED_AXIOMS)}"
    )


def run_leanchecker(root: Path) -> None:
    checker = None
    for candidate in ("lean4checker", "leanchecker"):
        probe = run(["lake", "env", "bash", "-lc", f"command -v {candidate}"], root)
        if probe.returncode == 0 and probe.stdout.strip():
            checker = candidate
            break
    if checker is None:
        fail("neither lean4checker nor leanchecker is available")
    proc = subprocess.run(
        ["lake", "env", checker, ROOT_MODULE],
        cwd=root,
        text=True,
    )
    if proc.returncode != 0:
        fail(f"{checker} rejected {ROOT_MODULE}")
    print(f"{checker} accepted {ROOT_MODULE}")


def planned_steps() -> list[str]:
    return [
        "fail if any .lean file under formal/ is not imported by GantryChat",
        "reject set_option debug.* after stripping comments and collapsing whitespace",
        "lake build",
        "audit every project theorem, def, abbrev, instance, and opaque",
        "reject any axiom declared in a project module",
        "fail on any collected axiom other than propext, Classical.choice, Quot.sound",
        "run lean4checker or leanchecker on GantryChat",
    ]


def run_check(root: Path, dry_run: bool = False) -> None:
    if dry_run:
        print("dry-run: the proof gate would:")
        for step in planned_steps():
            print(f"- {step}")
        print("project Lean files:")
        for path in project_lean_files(root):
            print(f"- {path.relative_to(root)}")
        return
    check_imports(root)
    scan_debug_options(root)
    lake_build(root)
    audit_environment(root)
    run_leanchecker(root)
    print("formal check passed")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build the Lean chat model and audit every project declaration.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the planned checks and exit without building or auditing",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="formal project root (defaults to the directory that contains check.py)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run_check(args.root.resolve(), dry_run=args.dry_run)
    except CheckError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
