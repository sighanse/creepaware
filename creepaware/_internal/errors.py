"""What goes wrong with a board, for a program to catch and for a command to tell."""
from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager

from creepaware._internal import json_report


class BoardError(Exception):
    """A board can't be read, judged or checked; the text says why.

    Never a verdict: nothing was measured, so it must not count as a pass.
    """


@contextmanager
def as_exit(code: int) -> Iterator[None]:
    """Print a BoardError on stderr and end the program with an exit code: the decorator of a command's main().

    A JSON report, where one was asked for, gives it as the reason.
    """
    try:
        yield
    except BoardError as e:
        print(e, file=sys.stderr)
        json_report.stopped(str(e))
        raise SystemExit(code) from None
