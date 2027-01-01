#!/usr/bin/env python3
"""Build the Lean model and reject incomplete or kernel-bypassing proofs."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
AXIOM_DECL = re.compile(r"^\s*(?:private\s+|protected\s+)?axiom\b")
DEBUG_OPTION = re.compile(r"set_option\s+debug\.")
SORRY = re.compile(r"\b(?:sorry|admit)\b")


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=ROOT,
        text=True,
        capture_output=True,
        **kwargs,
    )


def scan_sources() -> None:
    problems: list[str] = []
    for path in sorted(ROOT.rglob("*.lean")):
        if ".lake" in path.parts:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            rel = path.relative_to(ROOT)
            if AXIOM_DECL.search(line):
                problems.append(f"{rel}:{lineno}: axiom declaration is not allowed")
            if DEBUG_OPTION.search(line):
                problems.append(f"{rel}:{lineno}: set_option debug.* is not allowed")
            if SORRY.search(line):
                problems.append(f"{rel}:{lineno}: sorry or admit is not allowed")
    if problems:
        fail("Source scan failed:\n" + "\n".join(problems))


def lake_build() -> None:
    proc = subprocess.run(["lake", "build"], cwd=ROOT, text=True)
    if proc.returncode != 0:
        fail("lake build failed")


def audit_axioms() -> None:
    lean = r"""
import Lean
import GantryChat

open Lean

#eval show CoreM Unit from do
  let env ← getEnv
  let mut count := 0
  for (name, info) in env.constants.toList do
    if info.isTheorem && (`GantryChat).isPrefixOf name then
      count := count + 1
      let axs ← collectAxioms name
      let rendered :=
        if axs.isEmpty then
          "none"
        else
          String.intercalate "," (axs.toList.map toString)
      IO.println s!"THEOREM {name} AXIOMS {rendered}"
  IO.println s!"COUNT {count}"
"""
    proc = run(["lake", "env", "lean", "--stdin"], input=lean)
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        fail("axiom audit failed to run")

    theorems = 0
    bad: list[str] = []
    for line in proc.stdout.splitlines():
        if line.startswith("COUNT "):
            theorems = int(line.split()[1])
            continue
        if not line.startswith("THEOREM "):
            continue
        _, name, _, axioms = line.split(" ", 3)
        if axioms == "none":
            continue
        extra = [ax for ax in axioms.split(",") if ax not in ALLOWED_AXIOMS]
        if extra:
            bad.append(f"{name}: {', '.join(extra)}")
    if theorems == 0:
        fail("axiom audit found no GantryChat theorems")
    if bad:
        fail("unexpected axioms:\n" + "\n".join(bad))
    print(f"Audited {theorems} theorems; axioms limited to {sorted(ALLOWED_AXIOMS)}")


def run_leanchecker() -> None:
    checker = None
    for candidate in ("lean4checker", "leanchecker"):
        probe = run(["lake", "env", "bash", "-lc", f"command -v {candidate}"])
        if probe.returncode == 0 and probe.stdout.strip():
            checker = candidate
            break
    if checker is None:
        fail("neither lean4checker nor leanchecker is available")
    proc = subprocess.run(
        ["lake", "env", checker, "GantryChat"],
        cwd=ROOT,
        text=True,
    )
    if proc.returncode != 0:
        fail(f"{checker} rejected GantryChat")
    print(f"{checker} accepted GantryChat")


def main() -> None:
    scan_sources()
    lake_build()
    audit_axioms()
    run_leanchecker()
    print("formal check passed")


if __name__ == "__main__":
    main()
