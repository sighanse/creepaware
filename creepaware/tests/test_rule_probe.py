"""Tests for rule_probe.py: whether KiCad takes a rule file, and which rule it stumbles over."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from creepaware._internal import rule_probe
from creepaware._internal.errors import BoardError

GOOD = """(version 1)
# a comment (with a bracket
(rule "one ) (" (condition "A.Type == 'Via'") (constraint clearance (min 1mm)))
"""
BAD = '(rule "bad unit" (constraint clearance (min 2furlong)))\n'
LAST = '(rule last (layer "Top") (constraint creepage (min 3mm)))\n'
BOARD = '(kicad_pcb (layers (0 "F.Cu" signal "Top") (2 "B.Cu" signal) (25 "Edge.Cuts" user)))'

needs_kicad = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli")


def tried(folder: Path, rules: str) -> str:
    """Return what need_accepted() says of a rule file, "" when it is content."""
    (folder / "b.kicad_dru").write_text(rules, encoding="utf-8")
    (folder / "b.kicad_pcb").write_text(BOARD, encoding="utf-8")
    try:
        rule_probe.need_accepted(folder / "b.kicad_dru", folder / "b.kicad_pcb")
    except BoardError as e:
        return str(e)
    return ""


@needs_kicad
def test_a_good_file_passes(tmp_path: Path) -> None:
    """A rule file KiCad takes, with brackets in names and comments and a layer's own name, passes."""
    assert tried(tmp_path, GOOD + LAST) == ""


@needs_kicad
@pytest.mark.parametrize(("rules", "says"), [
    (GOOD + BAD + LAST, 'rule "bad unit" (from line 4)'),
    (GOOD + LAST + BAD, 'rule "bad unit" (from line 5)'),
    (GOOD.replace("(version 1)\n", ""), "its start, which must be (version 1)"),
    (GOOD + "(rule twice (constraint clearance (min 1mm)) "
     "(constraint clearance (min 2mm)))", "rule twice (from line 4)"),
    (GOOD + "(rule odd (condition \"A.Colour == 'red'\") (constraint clearance (min 1mm)))", "rule odd (from line 4)"),
])
def test_the_rule_at_fault_is_named(tmp_path: Path, rules: str, says: str) -> None:
    """KiCad drops the whole file for one mistake: the text names the rule and its line."""
    assert f"b.kicad_dru: KiCad can't read {says}, and then ignores every rule" in tried(tmp_path, rules)


def test_without_kicad_cli_a_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                  capsys: pytest.CaptureFixture[str]) -> None:
    """Without kicad-cli nothing can be asked: a note on stderr, no stop."""
    monkeypatch.setenv("PATH", str(tmp_path))
    rule_probe._fault.cache_clear()
    assert tried(tmp_path, GOOD) == ""
    assert "kicad-cli not found" in capsys.readouterr().err
    rule_probe._fault.cache_clear()
