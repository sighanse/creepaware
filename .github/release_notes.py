"""Print a version's part of CHANGELOG.md; stop when the tag doesn't fit the code or the changelog.

Usage: python .github/release_notes.py v0.2.0
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

TOP = Path(__file__).resolve().parents[1]


def notes(tag: str, version: str, changelog: str) -> str:
    """Return the changelog's text for tag; raise ValueError when tag isn't version or has no dated, filled part."""
    if tag != f"v{version}":
        raise ValueError(f"the tag is {tag}, but __version__ is {version}")
    part = re.search(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d\d-\d\d\n(.*?)(?=^## |\Z)", changelog,
                     re.MULTILINE | re.DOTALL)
    if part is None or not part[1].strip():
        raise ValueError(f"CHANGELOG.md has no text below a line such as: ## [{version}] - 2027-01-31")
    return part[1].strip() + "\n"


def main(argv: list[str]) -> int:
    """Print the notes for the one tag in argv; return 1 when it doesn't fit, 2 when it isn't given."""
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    code = (TOP / "creepaware" / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'^__version__ = "([^"]+)"', code, re.MULTILINE)
    try:
        text = notes(argv[0], version[1] if version else "missing", (TOP / "CHANGELOG.md").read_text(encoding="utf-8"))
    except ValueError as fault:
        print(f"not fit for a release: {fault}", file=sys.stderr)
        return 1
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
