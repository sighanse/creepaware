"""Make the zip that is attached to a release: what a user needs, without the tests and the files for contributors.

Usage: python .github/release_zip.py v0.3.0 FOLDER      # from that tag or commit, never from files that lie about

The name and the folder in it have the version of the code. The whole repository is in GitHub's own source archives.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

TOP = Path(__file__).resolve().parents[1]
FOR_USERS = ("creepaware", "pictures", "logo.svg", "README.md", "MANUAL.md", "CHANGELOG.md", "CONTRIBUTING.md",
             "SECURITY.md", "LICENSE", ":(exclude)creepaware/tests")


def _git(*command: str) -> str:
    return subprocess.run(["git", "-C", str(TOP), *command], check=True, stdout=subprocess.PIPE,
                          encoding="utf-8").stdout


def make(revision: str, folder: Path) -> Path:
    """Write the zip of a tag or commit into folder and return its path."""
    code = _git("show", f"{revision}:creepaware/__init__.py")
    version = re.search(r'^__version__ = "([^"]+)"', code, re.MULTILINE)
    if version is None:
        raise ValueError(f"{revision} has no __version__")
    name = f"creepaware-{version[1]}"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder.resolve() / f"{name}.zip"
    _git("archive", "--format=zip", f"--prefix={name}/", f"--output={out}", revision, "--", *FOR_USERS)
    return out


def main(argv: list[str]) -> int:
    """Make the zip and print its path; return 2 when the tag or the folder isn't given."""
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    print(make(argv[0], Path(argv[1])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
