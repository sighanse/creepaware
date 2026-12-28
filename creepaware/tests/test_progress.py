"""Tests for progress.py: nothing in a quick run, few lines in a long one, and those of a forked try."""
from __future__ import annotations

import itertools
import time

import pytest

from creepaware._internal import progress


class Clock:
    """A clock that is set by hand."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Take the place of the real one."""
        self.now = 1000.0
        monkeypatch.setattr(time, "monotonic", lambda: self.now)


def test_lines_come_farther_and_farther_apart(monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    """An hour's run that says something every second prints few lines, none within the first seconds."""
    clock = Clock(monkeypatch)
    with progress.shown():
        for k in range(3600):
            progress.say(f"net {k}")
            clock.now += 1
    lines = capsys.readouterr().err.splitlines()
    assert lines[:4] == ["[0:10] net 10", "[0:20] net 20", "[0:30] net 30", "[0:45] net 45"]
    assert len(lines) < 25
    times = [int(line.split()[-1]) for line in lines]
    assert max(b - a for a, b in itertools.pairwise(times)) == progress.LONGEST


def test_a_new_stage_is_told_at_once_in_a_long_run(monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """Not in the first seconds, though."""
    clock = Clock(monkeypatch)
    with progress.shown():
        progress.say("early", stage=True)
        clock.now += 70
        progress.about("0.1 mm grid: ")
        progress.say("late", stage=True)
        progress.say("more")
        progress.say("later", stage=True)
    assert capsys.readouterr().err.splitlines() == ["[1:10] 0.1 mm grid: late", "[1:10] 0.1 mm grid: later"]


def test_without_a_command_nothing_is_said(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Other programs that use the API get no lines."""
    clock = Clock(monkeypatch)
    clock.now += 100
    progress.say("x", stage=True)
    assert capsys.readouterr() == ("", "")


def test_a_forked_try_leaves_its_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The last line counts, a long one is cut, and nothing is printed."""
    clock = Clock(monkeypatch)
    note = progress.new_note()
    assert progress.read(note) == ""
    with progress.shown():
        progress.leave_in(note)
        progress.about("0.1 mm grid: ")
        clock.now += 100
        progress.say("å" * 500)
        assert len(progress.read(note).encode()) <= progress.NOTE + 2
        progress.say("net 3")
    assert progress.read(note) == "0.1 mm grid: net 3"
    assert capsys.readouterr() == ("", "")
