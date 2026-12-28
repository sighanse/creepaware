"""Say now and then how far a long run is, a short line each time, so that a person or a program knows it is alive.

A line goes to stderr, such as "[1:20] routing: net 34 of 93, 2 not complete". The first comes after FIRST seconds, the
next ones farther and farther apart: a quick run says nothing, and an hour's run some tens of lines. Only the commands
switch it on (shown()); elsewhere say() does nothing. A forked process leaves its line where its parent can read it.
"""
from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from mmap import mmap

FIRST = 10.0      # s, before the first line, and between two at least
LONGEST = 300.0   # s, between two lines at most, as long as the run comes by say()
NOTE = 200        # bytes, a line left for the parent process


class _Pace:
    """When the run began, when the next line is due, and what is said before each line."""

    def __init__(self) -> None:
        self.start, self.due, self.head = time.monotonic(), FIRST, ""
        self.note: mmap | None = None   # where a forked process leaves its line instead of printing it


_pace: _Pace | None = None


@contextmanager
def shown() -> Iterator[None]:
    """Let say() print in the meantime."""
    global _pace   # one run, one clock: every module that says something shares it
    before, _pace = _pace, _Pace()
    try:
        yield
    finally:
        _pace = before


def about(head: str) -> None:
    """Put head before the lines from now on: which of several tries they are about."""
    if _pace:
        _pace.head = head


def new_note() -> mmap:
    """Return the memory a process to be forked leaves its line in."""
    return mmap(-1, NOTE)


def leave_in(note: mmap) -> None:
    """Leave every line in note from now on, for a forked process."""
    if _pace:
        _pace.note = note


def read(note: mmap) -> str:
    """Return the line a forked process has left last."""
    return note[:].partition(b"\0")[0].decode("utf-8", "replace")


def say(line: str, *, stage: bool = False) -> None:
    """Print a line when one is due; stage: a new part of the work, told at once in a run that is long already."""
    if _pace is None:
        return
    if _pace.note is not None:
        _pace.note[:] = (_pace.head + line).encode("utf-8")[:NOTE - 1].ljust(NOTE, b"\0")
        return
    now = time.monotonic() - _pace.start
    if now >= (FIRST if stage else _pace.due):
        minutes, seconds = divmod(int(now), 60)
        print(f"[{minutes}:{seconds:02}] {_pace.head}{line}", file=sys.stderr, flush=True)
        _pace.due = now + min(max(FIRST, now / 2), LONGEST)
