"""Tests for notices.py: warnings are printed, kept once each, and fail a run only when asked to."""
from __future__ import annotations

import pytest

from creepaware._internal import notices


def test_a_warning_is_printed_and_kept_once(capsys: pytest.CaptureFixture[str]) -> None:
    """The same doubt told twice is one doubt; the next run starts without it."""
    notices.start()
    notices.warn("one")
    notices.warn("two", "rules")
    notices.keep("one")
    assert capsys.readouterr().err == "warning: one\nrules: two\n"
    assert notices.told() == ["one", "two"]
    notices.start()
    assert notices.told() == []


def test_only_strict_makes_a_warning_fail(capsys: pytest.CaptureFixture[str]) -> None:
    """Without a warning --strict changes nothing; with one it says which."""
    notices.start()
    assert notices.verdict(strict=True) == []
    notices.keep("a doubt")
    assert notices.verdict(strict=False) == []
    assert capsys.readouterr().out == ""
    assert notices.verdict(strict=True) == ["warnings"]
    assert "1 warning(s)" in (said := capsys.readouterr().out)
    assert "a doubt" in said
    notices.start()
