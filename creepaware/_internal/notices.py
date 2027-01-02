"""Print what a run warns of, and keep it: for --strict and for the JSON report.

A warning is what leaves a doubt about the board or about what was measured, though the run goes on. What only informs
is printed as a note and not kept.
"""
from __future__ import annotations

import argparse
import sys

_told: dict[str, None] = {}   # of this run, in order; the same text counts once


def start() -> None:
    """Forget the warnings of an earlier run in this process."""
    _told.clear()


def keep(text: str) -> None:
    """Keep a warning that is printed elsewhere."""
    _told[text] = None


def warn(text: str, head: str = "warning") -> None:
    """Print a warning on stderr and keep it."""
    print(f"{head}: {text}", file=sys.stderr, flush=True)
    keep(text)


def told() -> list[str]:
    """Return the warnings of this run so far."""
    return list(_told)


def add_option(ap: argparse._ActionsContainer) -> None:
    """Add --strict to a command's options."""
    ap.add_argument("--strict", action="store_true", help="let any warning fail the run too, such as a rule that fits "
                    "nothing on the board")


def verdict(strict: bool) -> list[str]:
    """Return why the warnings fail the run, in the fixed words of the JSON report; empty: they don't."""
    if not strict or not _told:
        return []
    print(f"--strict: {len(_told)} warning(s) fail this run:")
    for text in _told:
        print("  " + text)
    return ["warnings"]
