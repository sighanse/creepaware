"""Run what GitHub can't before a release: every test with KiCad, and the random boards, some at the same time.

Usage: python .github/release_checks.py [FIRST]      # with KiCad's Python; about 25 minutes on four processors

FIRST: the number of the first random board. By default it comes from the version, so every version gets boards of its
own, and the same ones again after a fix. The output of each part is in out/release-checks/. Exit 0 when all is well.
A real board is still yours to try (RELEASING.md).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TOP = Path(__file__).resolve().parents[1]
LOGS = TOP / "out" / "release-checks"
RANDOM = {   # how many boards of each, the slowest first
    "test_random_boards": 60, "test_random_pours": 40, "test_random_rules": 200, "test_random_gaps": 200,
    "test_pours": 60, "test_air_gaps": 200, "test_nearest": 60, "test_turned_boards": 60, "test_damaged_files": 60}
MISSING = re.compile(r"^SKIPPED.*(?:pcbnew|kicad-cli|compiler|pyclipper)", re.MULTILINE)   # else a pass says little


def first_of(version: str) -> int:
    """Return the first random number of a version: 0.3.1 -> 301000."""
    major, minor, last = map(int, version.split("."))
    return (major * 10000 + minor * 100 + last) * 1000


def parts(first: int) -> dict[str, list[str]]:
    """Return the commands by name, in the order they are started."""
    python = [sys.executable, "-m"]
    return {**{name: [*python, f"creepaware.tests.{name}", str(first), str(first + many)]
               for name, many in RANDOM.items()},
            "pytest": [*python, "pytest", "-q", "-rs"],
            "ruff": ["ruff", "check", "."], "mypy": ["mypy", "creepaware"]}


def run(name: str, command: list[str]) -> bool:
    """Run one part with its output in a file; print and return whether it is well."""
    began, log = time.monotonic(), LOGS / f"{name}.txt"
    with log.open("w", encoding="utf-8") as out:
        code = subprocess.run(command, cwd=TOP, stdout=out, stderr=subprocess.STDOUT, check=False).returncode
    text = log.read_text(encoding="utf-8", errors="replace")
    why = f"exit code {code}" if code else "tests skipped that need KiCad or a compiler" if MISSING.search(text) else ""
    last = (text.strip().splitlines() or [""])[-1]
    print(f"{'FAILED' if why else 'ok':6} {name}, {time.monotonic() - began:.0f} s: {why or last}"
          + (f" ({log.relative_to(TOP)})" if why else ""), flush=True)
    return not why


def main(argv: list[str]) -> int:
    """Run all parts; return 1 when one isn't well."""
    code = (TOP / "creepaware" / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'^__version__ = "([^"]+)"', code, re.MULTILINE)
    first = int(argv[0]) if argv else first_of(version[1] if version else "")
    LOGS.mkdir(parents=True, exist_ok=True)
    print(f"random boards from number {first}")
    with ThreadPoolExecutor(max(1, (os.cpu_count() or 2) - 1)) as pool:
        well = list(pool.map(run, *zip(*parts(first).items(), strict=True)))
    print("all is well" if all(well) else f"{well.count(False)} part(s) failed: no release")
    return int(not all(well))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
